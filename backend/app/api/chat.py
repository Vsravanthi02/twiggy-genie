"""Genie chat API: POST /api/chat streams Server-Sent Events. Thin: all behaviour lives in app/agent.

Authentication is the existing Bearer JWT in the Authorization header (a streaming fetch() can send it; no token ever goes in a URL).
The same token is used, server-side only, for Genie's own calls to the MCP tools on the user's behalf.
"""
import asyncio
from dataclasses import dataclass
from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.agent.conversation import ProcessedTurn
from app.agent.errors import ConversationBusy, ConversationNotFound, GenieUnavailable
from app.agent.orchestrator import GenieTurn
from app.agent.streaming import EVENT_TYPES, EventSink, now_iso, replay
from app.auth.dependencies import AuthenticationError, resolve_user_from_token
from app.database import get_session_factory
from app.schemas.chat import ChatRequest, ChatStatus, ConversationList, ConversationSummary, ConversationView, PendingView, ToolView, TranscriptMessage

router = APIRouter(prefix="/api/chat", tags=["chat"])
_bearer = HTTPBearer(auto_error=False)

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"}
SSE_DOC = {
    200: {
        "description": "A stream of Server-Sent Events. Each frame: `id: <seq>`, `event: <type>`, `data: {type, conversation_id, turn_id, seq, ts, data}`. "
                       f"Types: {', '.join(EVENT_TYPES)}. The stream always ends with a `done` event.",
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


def _runtime(request: Request):
    return request.app.state.genie


@dataclass(frozen=True)
class ChatIdentity:
    user_id: int
    token: str  # kept server-side for Genie's own MCP calls on the user's behalf; never stored, logged or sent to the model


def chat_identity(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> ChatIdentity:
    """Authenticate with the existing Bearer JWT, using a database session that is closed BEFORE the response starts.

    (FastAPI's usual get_current_user keeps its session open for the whole response. A chat turn streams for up to minutes, so that
    would hold one database connection per active chat; this holds none.)
    """
    unauthorized = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated.", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise unauthorized
    factory = getattr(request.app.state, "session_factory", None) or get_session_factory()
    with factory() as db:
        try:
            return ChatIdentity(resolve_user_from_token(db, credentials.credentials).id, credentials.credentials)
        except AuthenticationError:
            raise unauthorized from None


@router.get("/status", response_model=ChatStatus)
def chat_status(request: Request, _: ChatIdentity = Depends(chat_identity)) -> dict:
    """Whether Genie can answer right now (never includes keys or other secrets)."""
    return _runtime(request).public_status()


@router.post("", response_class=StreamingResponse, responses=SSE_DOC)
async def chat(body: ChatRequest, request: Request, identity: ChatIdentity = Depends(chat_identity)) -> StreamingResponse:
    rt = _runtime(request)
    if not rt.available:
        raise GenieUnavailable()
    settings, store = rt.settings, rt.store
    text = body.message.strip()
    if len(text) > settings.max_input_chars:
        raise HTTPException(status_code=422, detail={"code": "MESSAGE_TOO_LONG", "message": f"Messages can be at most {settings.max_input_chars} characters.", "details": {}})

    def open_conversation():
        """Find or create the conversation (restoring it from the database for its owner if needed) and look up an earlier turn with the same client_message_id.
        Runs in a worker thread: it touches the database."""
        created = False
        if body.conversation_id is None:  # a replayed FIRST message must find the conversation it already created, not make another
            found = store.find_start(identity.user_id, body.client_message_id)
            if found is None:
                found, created = store.create(identity.user_id), True
        else:
            found = store.get(identity.user_id, body.conversation_id)  # ownership is enforced here: someone else's id is simply "not found"
        earlier = found.processed.get(body.client_message_id)
        saved = None
        if earlier is None and not created and rt.repo is not None:
            saved = rt.repo.find_client_message(identity.user_id, body.client_message_id, found.id)
        return found, created, earlier, saved

    conv, is_new, prior, saved = await run_in_threadpool(open_conversation)
    if prior is not None:  # the same client message again: replay what happened, never act twice
        if prior.status != "done":
            raise ConversationBusy()
        return StreamingResponse(replay(list(prior.events)), media_type="text/event-stream", headers=SSE_HEADERS)
    if saved is not None:  # ... also after a restart: from the saved history. A turn that never finished is reported as interrupted, NEVER re-run.
        return StreamingResponse(replay(saved_events(conv.id, saved[1], saved[2])), media_type="text/event-stream", headers=SSE_HEADERS)
    if conv.busy:
        raise ConversationBusy()
    conv.busy = True  # no await between the check above and this line, so only one request per conversation can ever pass
    try:
        if is_new:
            store.remember_start(identity.user_id, body.client_message_id, conv.id)
        entry = ProcessedTurn(client_message_id=body.client_message_id, turn_id="")
        conv.remember_processed(entry)
        sink = EventSink(entry.events)
        turn = GenieTurn(rt, conv, token=identity.token, message=text, client_message_id=body.client_message_id,
                         approval=body.approval.model_dump() if body.approval else None, entry=entry, sink=sink, is_new=is_new)
        rt.spawn(turn.run())
    except BaseException:
        conv.busy = False
        raise

    async def frames():
        try:
            async for frame in sink.stream():
                yield frame
        except asyncio.CancelledError:  # the client went away: the turn finishes safely on its own (it may be mid-checkout)
            turn.turn.cancel_requested = True
            raise

    return StreamingResponse(frames(), media_type="text/event-stream", headers=SSE_HEADERS)


def saved_events(conversation_id: str, user_row, reply_row) -> list[dict]:
    """The events of an already-handled turn, rebuilt from saved history (the live event log does not survive a restart)."""
    def ev(seq, type_, **data):
        return {"type": type_, "conversation_id": conversation_id, "turn_id": user_row.turn_id, "seq": seq, "ts": now_iso(), "data": data}

    if reply_row is not None and reply_row.status in ("done", "failed"):
        out = [ev(1, "assistant_delta", text=reply_row.text)] if reply_row.text else []
        out.append(ev(len(out) + 1, "done", status="completed" if reply_row.status == "done" else "failed", approval_state="SHOPPING", final_text=reply_row.text, pending=None, replayed_from_saved_history=True))
        return out
    message = ("That request was interrupted before it finished (the server restarted), so I did not repeat it. Your cart and orders show what actually happened; "
               "please check them, then ask again if you still want it.")
    return [ev(1, "error", error={"code": "TURN_INTERRUPTED", "message": message, "details": {}}), ev(2, "done", status="failed", approval_state="SHOPPING", final_text=None, pending=None)]


def _iso(value) -> str:
    """Timestamps are stored timezone-aware (PostgreSQL returns them so; SQLite returns naive UTC): always answer with an explicit UTC offset."""
    if not hasattr(value, "isoformat"):
        return str(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _tools_of(row) -> list[ToolView] | None:
    if row.role != "assistant" or not row.tool_trace:
        return None
    out = []
    for t in row.tool_trace:
        try:
            out.append(ToolView(name=t["name"], status=t.get("status", "ok") if t.get("status") in ("ok", "error", "refused", "running") else "ok", arguments=t.get("arguments") or {},
                                duration_ms=t.get("duration_ms"), summary=t.get("summary"), error_code=t.get("error_code"), message=t.get("message"), initiated_by=t.get("initiated_by"),
                                outcome=t.get("outcome") if isinstance(t.get("outcome"), dict) else None,
                                snapshot=t.get("snapshot") if isinstance(t.get("snapshot"), dict) else None))
        except (KeyError, TypeError, ValueError):
            continue
    return out or None


@router.get("/conversations", response_model=ConversationList)
def list_conversations(request: Request, limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=10000), identity: ChatIdentity = Depends(chat_identity)) -> ConversationList:
    """The caller's saved conversations, most recently active first. Only their own: there is no way to ask for anyone else's."""
    rt = _runtime(request)
    if rt.repo is None:
        raise GenieUnavailable()
    rows, total = rt.repo.list_for_user(identity.user_id, limit, offset)
    return ConversationList(conversations=[ConversationSummary(conversation_id=r["conversation_id"], title=r["title"], created_at=_iso(r["created_at"]), updated_at=_iso(r["updated_at"]),
                                                               message_count=r["message_count"]) for r in rows], total=total, limit=limit, offset=offset)


@router.get("/conversations/{conversation_id}", response_model=ConversationView)
def get_conversation(conversation_id: str, request: Request, identity: ChatIdentity = Depends(chat_identity)) -> ConversationView:
    """The caller's own conversation: transcript plus the approval state, so a page reload can pick up where it left off."""
    rt = _runtime(request)
    if rt.store is None:
        raise GenieUnavailable()
    conv = rt.store.get(identity.user_id, conversation_id)  # restores from the database for the owner; anyone else's id is "not found"
    p = conv.pending
    if rt.repo is not None:
        stored = rt.repo.load(identity.user_id, conversation_id, message_limit=400)
        if stored is None:
            raise ConversationNotFound()
        messages = [TranscriptMessage(role=m.role, text=m.text, turn_id=m.turn_id, ts=_iso(m.created_at), kind=m.kind, status=m.status, tools=_tools_of(m)) for m in stored.messages]
        title, updated = stored.title, _iso(stored.updated_at)
    else:
        messages, title, updated = conv.transcript, conv.title, None
    return ConversationView(
        conversation_id=conv.id, approval_state=conv.state.value, title=title, updated_at=updated, restore_notice=conv.restore_notice,
        pending=None if p is None else PendingView(approval_id=p.approval_id, stage=p.stage, total=str(p.total), expires_at=p.expires_at.isoformat(), high_value=p.high_value),
        explicit_budget_inr=None if conv.explicit_budget is None else f"{conv.explicit_budget:.2f}",
        session_allergens=sorted(conv.session_allergens), messages=messages)


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, request: Request, identity: ChatIdentity = Depends(chat_identity)) -> Response:
    """Delete a saved conversation, its messages and any open approval in it. Carts and orders are NOT touched."""
    rt = _runtime(request)
    if rt.store is None:
        raise GenieUnavailable()
    rt.store.delete(identity.user_id, conversation_id)
    return Response(status_code=204)

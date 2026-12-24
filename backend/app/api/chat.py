"""Genie chat API: POST /api/chat streams Server-Sent Events. Thin: all behaviour lives in app/agent.

Authentication is the existing Bearer JWT in the Authorization header (a streaming fetch() can send it; no token ever goes in a URL).
The same token is used, server-side only, for Genie's own calls to the MCP tools on the user's behalf.
"""
import asyncio
from dataclasses import dataclass

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.agent.conversation import ProcessedTurn
from app.agent.errors import ConversationBusy, GenieUnavailable
from app.agent.orchestrator import GenieTurn
from app.agent.streaming import EVENT_TYPES, EventSink, replay
from app.auth.dependencies import AuthenticationError, resolve_user_from_token
from app.database import get_session_factory
from app.schemas.chat import ChatRequest, ChatStatus, ConversationView, PendingView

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

    is_new = False
    if body.conversation_id is None:  # a replayed FIRST message must find the conversation it already created, not make another
        conv = store.find_start(identity.user_id, body.client_message_id)
        if conv is None:
            conv, is_new = store.create(identity.user_id), True
    else:
        conv = store.get(identity.user_id, body.conversation_id)  # ownership is enforced here: someone else's id is simply "not found"

    prior = conv.processed.get(body.client_message_id)
    if prior is not None:  # the same client message again: replay what happened, never act twice
        if prior.status != "done":
            raise ConversationBusy()
        return StreamingResponse(replay(list(prior.events)), media_type="text/event-stream", headers=SSE_HEADERS)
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


@router.get("/conversations/{conversation_id}", response_model=ConversationView)
def get_conversation(conversation_id: str, request: Request, identity: ChatIdentity = Depends(chat_identity)) -> ConversationView:
    """The caller's own conversation: transcript plus the approval state, so a page reload can pick up where it left off."""
    rt = _runtime(request)
    if rt.store is None:
        raise GenieUnavailable()
    conv = rt.store.get(identity.user_id, conversation_id)
    p = conv.pending
    return ConversationView(
        conversation_id=conv.id, approval_state=conv.state.value,
        pending=None if p is None else PendingView(approval_id=p.approval_id, stage=p.stage, total=str(p.total), expires_at=p.expires_at.isoformat(), high_value=p.high_value),
        explicit_budget_inr=None if conv.explicit_budget is None else f"{conv.explicit_budget:.2f}",
        session_allergens=sorted(conv.session_allergens), messages=conv.transcript)


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: str, request: Request, identity: ChatIdentity = Depends(chat_identity)) -> Response:
    """Forget a conversation (and any pending approval in it). Carts and orders are untouched."""
    rt = _runtime(request)
    if rt.store is None:
        raise GenieUnavailable()
    rt.store.delete(identity.user_id, conversation_id)
    return Response(status_code=204)

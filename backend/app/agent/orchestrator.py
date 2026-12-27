"""One Genie turn: the custom async agent loop.

    user message
      -> record constraints the user stated (allergies, strict total budget)
      -> approval gate: if an order is awaiting approval and this message is a plain yes, place it DETERMINISTICALLY (no model involved)
      -> otherwise: model call -> proposed tool calls -> tool executor (allowlist, schema, policy) -> results back to the model -> ...
         until a final answer, a confirmation boundary (preview created: show it and STOP), or a hard limit
      -> usage and done events

The model only proposes. It never places orders, never sees tokens, and cannot create or change approval state: that is written only by
server code from real service results. Orders are placed only from `_place`, only for an approval created in an EARLIER turn.
"""
import asyncio
import json
import logging
import time

import anyio.to_thread
from datetime import datetime, timezone

from app.agent import confirmation_gate as gate
from app.agent import cart_intent, freshness, grounding
from app.agent import constraints, prompts
from app.agent.conversation import ApprovalState, Conversation, ProcessedTurn
from app.agent.errors import AgentError, GenieUnavailable
from app.agent.llm_client import LlmFunctionCall, ToolResponse
from app.agent.runtime import GenieRuntime
from app.agent.streaming import EventSink, chunk_text, now_iso
from app.agent.tool_executor import McpConnection, McpTransportError, ToolExecutor, ToolOutcome, TurnState, error_payload
from app.agent.tool_registry import McpToolMismatch, Registry, ToolKind
from app.config import get_max_cart_item_quantity
from app.services import search_diagnosis
from app.services.restaurant_service import load_user

logger = logging.getLogger("twiggy.agent")

FALLBACK_EMPTY = "Sorry, I couldn't come up with an answer to that. Could you rephrase it?"
ITERATION_LIMIT_TEXT = ("I couldn't finish that within my step limit. Nothing has been placed. Please check your cart, or ask me again in a simpler way.")


class GenieTurn:
    def __init__(self, rt: GenieRuntime, conv: Conversation, *, token: str, message: str, client_message_id: str, approval: dict | None,
                 entry: ProcessedTurn, sink: EventSink, is_new: bool):
        self.rt, self.conv, self._token = rt, conv, token
        self.message, self.client_message_id, self.approval, self.entry, self.sink, self.is_new = message, client_message_id, approval, entry, sink, is_new
        number, turn_id = conv.next_turn()
        entry.turn_id = turn_id
        self.turn = TurnState(number=number, id=turn_id, user_text=message, emit=self.emit, max_tool_calls=rt.settings.max_tool_calls_per_turn)
        self.mcp = McpConnection(rt.app, token)
        self.llm_requests = 0
        self.tokens = {"prompt": 0, "output": 0, "thoughts": 0, "total": 0}
        self.tokens_known = False
        self.llm_ms = 0
        self.started = time.monotonic()
        self.status = "completed"
        self.final_text: str | None = None
        self._turn_contents: list = []
        self.trace: list[dict] = []  # display-safe record of this turn's tool calls, saved with the assistant message

    # ------------------------------------------------------------------------------------------------ events
    def emit(self, type_: str, **data) -> None:
        self.conv.event_seq += 1
        event = {"type": type_, "conversation_id": self.conv.id, "turn_id": self.turn.id, "seq": self.conv.event_seq, "ts": now_iso(), "data": data}
        text = json.dumps(event, default=str)
        if self._token in text:  # defence in depth: the bearer token must never leave through an event
            event = json.loads(text.replace(self._token, "[redacted]"))
        self.sink.put(event)
        self._track(type_, data)

    def _track(self, type_: str, data: dict) -> None:
        if type_ == "tool_started":
            self.trace.append({"call_id": data["call_id"], "name": data["name"], "arguments": data.get("arguments", {}), "status": "running", "initiated_by": data.get("initiated_by")})
        elif type_ == "tool_completed":
            for t in self.trace:
                if t["call_id"] == data["call_id"]:
                    t.update(status="ok", duration_ms=data.get("duration_ms"), summary=data.get("summary"), digest=self.turn.digests.get(data["call_id"], ""))
                    if data.get("outcome"):
                        t["outcome"] = data["outcome"]
                    if data.get("snapshot"):
                        t["snapshot"] = data["snapshot"]  # what the cards showed, saved so the chat is redrawn exactly as it was
        elif type_ == "tool_error":
            code = data["error"]["code"]
            hit = next((t for t in self.trace if t["call_id"] == data.get("call_id")), None) if data.get("call_id") else None
            if hit is None:
                hit = {"call_id": data.get("call_id") or f"refused-{len(self.trace)}", "name": data["name"], "arguments": {}}
                self.trace.append(hit)
            hit.update(status="error" if data.get("executed") else "refused", error_code=code, message=data["error"].get("message"))

    def _say(self, text: str) -> None:
        self.final_text = text
        for piece in chunk_text(text):
            self.emit("assistant_delta", text=piece)

    # ------------------------------------------------------------------------------------------------ entry
    async def run(self) -> None:
        conv, rt = self.conv, self.rt
        try:
            if self.is_new:
                self.emit("conversation_started", model=rt.model_name())
            self._record_constraints(self.message)  # before anything runs, so the restriction is saved with the turn
            await self._persist_begin()
            self._begun = True
            await self._rebuild_context()
            async with asyncio.timeout(rt.settings.turn_timeout_seconds):
                await self._run()
        except TimeoutError:
            self._fail("TURN_TIMEOUT", "That took too long, so I stopped. Nothing further was changed; please check your cart or orders.")
        except AgentError as exc:
            if self.turn.cart_mutated and self.turn.last_cart is not None and self.final_text is None:
                self._say(prompts.render_cart_summary(self.turn.last_cart))  # what really changed, from the service, not from the model
            self._fail(exc.code, exc.message, **exc.details)
        except asyncio.CancelledError:
            self.status = "cancelled"
            self._persist_failed("CANCELLED")
            raise
        except Exception as exc:  # noqa: BLE001 - never leak internals; the type goes to the log only
            logger.error("turn failed conv=%s turn=%s error=%s", conv.id[:8], self.turn.id, type(exc).__name__)
            self._fail("INTERNAL_ERROR", "Something went wrong on my side. Nothing was placed; please check your cart and try again.")
        finally:
            await self.mcp.aclose()
            self._emit_usage()
            pending = conv.pending
            self.emit("done", status=self.status, approval_state=conv.state.value, final_text=self.final_text,
                      pending=None if pending is None else {"approval_id": pending.approval_id, "stage": pending.stage, "total": str(pending.total),
                                                              "expires_at": pending.expires_at.isoformat()})
            await self._persist_end()
            conv.restore_notice = None
            conv.busy = False
            self.entry.status = "done"
            self.sink.close()

    # ------------------------------------------------------------------------------------------------ durable history
    def _restrictions(self) -> dict:
        c = self.conv
        return {"explicit_budget": c.explicit_budget, "session_allergens": c.session_allergens, "request_diet": c.request_diet}

    def _context(self) -> dict:
        c = self.conv
        return {"seen_names": c.seen_names, "known_restaurant_ids": c.known_restaurant_ids, "known_order_ids": c.known_order_ids,
                **({"results_basis": c.results_basis} if c.results_basis is not None else {}), **({"last_search": c.last_search} if c.last_search is not None else {})}

    async def _persist_begin(self) -> None:
        """Save the user's message (as pending) and the restrictions stated so far BEFORE any tool runs. If this fails the turn is refused: nothing has happened yet."""
        repo = self.rt.repo
        if repo is None:
            return
        kind = "approval" if self.approval is not None else "message"
        text = self.message if kind == "message" else ("Approved the order preview." if self.approval["decision"] == "approve" else "Declined the order preview.")
        await anyio.to_thread.run_sync(lambda: repo.begin_turn(self.conv.id, turn_number=self.turn.number, turn_id=self.turn.id, client_message_id=self.client_message_id, text=text, kind=kind,
                                                                restrictions=self._restrictions(), context=self._context()))

    async def _persist_end(self) -> None:
        """Save the reply, the tool trace and the final state. Best effort: a failure is logged and never changes what the user was told or what was done."""
        repo = self.rt.repo
        if repo is None or not getattr(self, "_begun", False):
            return
        trace = [{k: v for k, v in t.items() if k != "call_id"} for t in self.trace][-12:]
        for t in trace:
            if len(json.dumps(t.get("arguments", {}), default=str)) > 1500:
                t["arguments"] = {"_truncated": True}
        text = self.final_text or ("" if self.status == "completed" else f"[That request could not be completed: {self.status}]")
        status = "done" if self.status == "completed" else "failed"
        try:
            await asyncio.shield(anyio.to_thread.run_sync(lambda: repo.finish_turn(
                self.conv.id, turn_number=self.turn.number, turn_id=self.turn.id, status=status, text=text, tool_trace=trace, last_state=self.conv.state.value,
                restrictions=self._restrictions(), context=self._context())))
        except BaseException as exc:  # noqa: BLE001
            logger.error("could not save turn conv=%s turn=%s error=%s", self.conv.id[:8], self.turn.id, type(exc).__name__)

    async def _rebuild_context(self) -> None:
        """After a restart the model's context is rebuilt, BOUNDED, from the saved plain text plus short tool digests (so "add the first one" still resolves).
        Provider-native messages are not stored, tool calls are NOT replayed, and an approval is never revived."""
        conv = self.conv
        rows, conv.restored_rows = conv.restored_rows, None
        if not rows:
            return
        llm = self.rt.llm()
        by_turn: dict[str, dict] = {}
        for r in rows:
            by_turn.setdefault(r.turn_id, {})[r.role] = r
        turns = []
        for tid in sorted(by_turn, key=lambda t: min(m.seq for m in by_turn[t].values())):
            u, a = by_turn[tid].get("user"), by_turn[tid].get("assistant")
            if u is None or a is None or a.status not in ("done", "failed"):
                continue
            notes = [t.get("digest") for t in (a.tool_trace or []) if t.get("digest")]
            snaps = [t["snapshot"] for t in (a.tool_trace or []) if isinstance(t, dict) and t.get("snapshot")]
            if snaps:  # "the second one" still resolves after a restart (an offer does not: it is never revived)
                conv.shown_refs, conv.shown_dishes = cart_intent.reference_list(a.text, snaps), cart_intent.shown_dishes(snaps)
            reply = a.text + (f"\n[Reference, results the tools returned earlier: {' | '.join(notes)[:1800]}]" if notes else "")
            turns.append([llm.user_content(u.text), llm.model_text_content(reply)])
        keep = max(1, self.rt.settings.max_history_messages // 2)
        conv.turns = turns[-keep:]

    def _fail(self, code: str, message: str, **details) -> None:
        self.status = "failed"
        self.emit("error", error={"code": code, "message": message, "details": details})
        self._persist_failed(code)

    def _persist_failed(self, code: str) -> None:
        """Keep the history structurally valid after a failure: a plain user/model pair, never half a tool exchange."""
        try:
            client = self.rt.llm()
            self.conv.add_turn([client.user_content(self.message), client.model_text_content(f"[That request could not be completed: {code}]")],
                               self.rt.settings.max_history_messages)
        except Exception:  # noqa: BLE001
            pass

    def _emit_usage(self) -> None:
        total_ms = int((time.monotonic() - self.started) * 1000)
        limiter = self.rt.limiter.snapshot() if self.rt.limiter else None
        tokens = {"prompt": self.tokens["prompt"], "output": self.tokens["output"], "thoughts": self.tokens["thoughts"], "total": self.tokens["total"],
                  "available": self.tokens_known}
        self.emit("usage", model=self.rt.model_name(), llm_requests=self.llm_requests, tool_calls=self.turn.tool_calls, tools=self.turn.metrics["tools"],
                  tokens=tokens, latency_ms={"total": total_ms, "llm": self.llm_ms},
                  cost={"billed": "none (free tier)", "estimated_equivalent": None},
                  confirmation_gate_rejections=self.turn.metrics["confirmation_gate_rejections"], rate_limiter=limiter)
        logger.info("turn conv=%s turn=%s status=%s llm=%d tools=%s tokens=%s ms=%d", self.conv.id[:8], self.turn.id, self.status,
                    self.llm_requests, [t["name"] for t in self.turn.metrics["tools"]], tokens if self.tokens_known else "n/a", total_ms)

    # ------------------------------------------------------------------------------------------------ turn logic
    async def _run(self) -> None:
        conv, turn = self.conv, self.turn
        text = self.message
        now = datetime.now(timezone.utc)
        if conv.restore_notice and conv.pending is None and self.approval is None and gate.classify_reply(text) is gate.Reply.APPROVE:
            # A "yes" in a chat reopened after a restart: the preview it answers is gone. Say so; the model is not asked and nothing can be placed.
            await self._finish_deterministic(text, prompts.render_restart_approval())
            return
        if self.approval is not None:
            decision = gate.decide_structured(conv, self.approval["approval_id"], self.approval["decision"], turn.number, now)
        else:
            decision = gate.decide(conv, text, turn.number, now)
        if decision.action == "place":
            await self._place()
            return
        if decision.action == "reject":
            gate.invalidate(conv, "USER_DECLINED")
            self.emit("approval_invalidated", reason="USER_DECLINED")
            await self._finish_deterministic(text, prompts.render_rejected())
            return
        if decision.action == "ask":
            turn.metrics["confirmation_gate_rejections"] += 1
            await self._finish_deterministic(text, prompts.render_ask_again(conv.pending.total, conv.pending.stage == "challenge"))
            return
        if decision.action == "invalid":
            turn.metrics["confirmation_gate_rejections"] += 1
            if decision.reason != "APPROVAL_MISMATCH" and gate.invalidate(conv, decision.reason or "INVALID"):
                self.emit("approval_invalidated", reason=decision.reason)
            await self._finish_deterministic(text, prompts.render_error(decision.reason or "NO_PENDING_APPROVAL"))
            return
        if decision.reason == "SUPERSEDED_BY_NEW_REQUEST" and gate.invalidate(conv, decision.reason):
            self.emit("approval_invalidated", reason="SUPERSEDED_BY_NEW_REQUEST")  # a yes mixed with changes never approves anything
        elif conv.pending is None and gate.classify_reply(text) is gate.Reply.APPROVE:
            turn.metrics["confirmation_gate_rejections"] += 1  # a "yes" with nothing awaiting approval: the model is told nothing special
        if gate.is_checkout_request(text):
            await self._checkout_shortcut(text)  # a plain "checkout" needs no model: it only creates a preview, and works without model quota
            return
        await self._agent_loop(text)

    async def _checkout_shortcut(self, text: str) -> None:
        """Run preview_order directly (same executor, same checks, same confirmation boundary as when the model proposes it)."""
        try:
            registry = await self.rt.registry(self.mcp)
        except (McpTransportError, McpToolMismatch):
            raise GenieUnavailable("The shopping tools are not available right now. Please try again shortly.") from None
        executor = self._executor(registry)
        async with self.rt.user_lock(self.conv.user_id):
            outcome = await executor.execute(LlmFunctionCall(name="preview_order", args={}, id=f"checkout-{self.turn.id}"))
        reply = prompts.render_preview(outcome.payload) if outcome.ok and outcome.boundary else prompts.render_checkout_error(outcome.payload)
        await self._finish_deterministic(text, reply)

    def _record_constraints(self, text: str) -> None:
        conv = self.conv
        new = constraints.extract_session_allergens(text) - conv.session_allergens
        if new:
            conv.session_allergens |= new
            self.emit("constraint_recorded", kind="allergy", added=sorted(new), session_allergens=sorted(conv.session_allergens))
        diet_action, diet = constraints.extract_requested_diet(text)
        if diet_action == "set" and diet != conv.request_diet:
            conv.request_diet = diet
            self.emit("constraint_recorded", kind="diet", diet=diet)
        elif diet_action == "clear" and conv.request_diet is not None:
            conv.request_diet = None
            self.emit("constraint_recorded", kind="diet", diet=None)
        action, amount = constraints.extract_budget(text)
        if action == "set" and amount != conv.explicit_budget:
            conv.explicit_budget = amount
            self.emit("constraint_recorded", kind="budget", amount_inr=f"{amount:.2f}", scope="total_order")
        elif action == "clear" and conv.explicit_budget is not None:
            conv.explicit_budget = None
            self.emit("constraint_recorded", kind="budget", amount_inr=None, scope="total_order")

    async def _finish_deterministic(self, user_text: str, reply: str) -> None:
        self._say(reply)
        client = self.rt.llm()
        self.conv.add_turn([client.user_content(user_text), client.model_text_content(reply)], self.rt.settings.max_history_messages)
        ts = now_iso()
        self.conv.note("user", user_text, self.turn.id, ts)
        self.conv.note("assistant", reply, self.turn.id, ts)

    def _executor(self, registry: Registry | None = None) -> ToolExecutor:
        return ToolExecutor(session_factory=self.rt.get_session_factory, conv=self.conv, turn=self.turn, mcp=self.mcp, registry=registry or Registry({}))

    # ------------------------------------------------------------------------------------------------ the model loop
    async def _agent_loop(self, text: str) -> None:
        rt, conv, turn, settings = self.rt, self.conv, self.turn, self.rt.settings
        llm = rt.llm()
        try:
            registry = await rt.registry(self.mcp)
        except (McpTransportError, McpToolMismatch):
            raise GenieUnavailable("The shopping tools are not available right now, so I can't help with ordering. Please try again shortly.") from None
        executor = self._executor(registry)
        await self._begin_freshness()
        system = prompts.SYSTEM_PROMPT + (freshness.notice(turn.basis_changes) if turn.basis_changes else "")  # guidance only: the checks below enforce it
        contents = [llm.user_content(text)]
        self._turn_contents = contents
        final: str | None = None
        rewritten = False
        fresh_checked = False
        for _ in range(settings.max_llm_calls_per_turn):
            if turn.cancel_requested:
                self.status = "cancelled"
                final = "[The request was cancelled before an answer was produced.]"
                break
            started = time.monotonic()
            result, requests = await llm.generate(system_instruction=system, contents=conv.history() + contents, tools=registry.declarations,
                                                  max_output_tokens=settings.max_output_tokens, timeout_seconds=settings.llm_timeout_seconds)
            self.llm_ms += int((time.monotonic() - started) * 1000)
            self.llm_requests += requests
            self._count_tokens(result.usage)
            contents.append(result.content if result.content is not None else llm.model_text_content(result.text or ""))
            if not result.function_calls:
                final = result.text.strip() or FALLBACK_EMPTY
                if constraints.unsupported_success_claim(final, order_status_seen=turn.order_status_seen, cancel_succeeded=turn.cancel_succeeded):
                    logger.warning("blocked an unsupported success claim conv=%s turn=%s", conv.id[:8], turn.id)
                    final = constraints.SAFE_NO_CLAIM_TEXT
                    contents[-1] = llm.model_text_content(final)
                # Phase 10.6.1: earlier results are history. A dish no longer eligible is never presented or offered, and a request that needs fresh
                # results gets them: the model is told once; if it still answers from history, the system searches again itself and answers from the data.
                check = await self._freshness_check(final, text, corrected=fresh_checked)
                if check.correction is not None:
                    fresh_checked = True
                    turn.metrics["freshness_corrections"] = turn.metrics.get("freshness_corrections", 0) + 1
                    contents.append(llm.user_content(check.correction))
                    continue
                if check.rerun:
                    final = await self._refreshed_reply(executor, text, asked=check.asked)
                    contents[-1] = llm.model_text_content(final)
                    final = self._with_explanation(final)
                    contents[-1] = llm.model_text_content(final)
                    self._say(final)
                    break
                if check.text != final:
                    final = check.text or FALLBACK_EMPTY
                    contents[-1] = llm.model_text_content(final)
                final = freshness.without_misattributed(final, freshness.restrictions(turn.profile, conv)) or final
                priced = await self._supported_prices(final, text)
                if priced != final:  # a price no named dish has was corrected from the data, or (several possible prices) its sentence left out
                    turn.metrics["price_corrections"] = turn.metrics.get("price_corrections", 0) + 1
                    final = priced or FALLBACK_EMPTY
                contents[-1] = llm.model_text_content(final)
                bad = grounding.ungrounded(final, await grounding.get_index(rt), conv.seen_names, text)
                cause = grounding.invents_a_cause(final, turn.search_log, [t["name"] for t in turn.metrics["tools"]], diagnosed=turn.empty_primary is not None and turn.empty_primary["diagnosis"].get("cause") in grounding.GROUNDED_CAUSES)
                if bad or cause:
                    turn.metrics["grounding_rewrites"] = turn.metrics.get("grounding_rewrites", 0) + 1
                    if not rewritten:  # show the model its mistake once (it costs one more model request and counts toward the step limit)
                        rewritten = True
                        contents.append(llm.user_content(grounding.correction(bad, cause)))
                        continue
                    final = grounding.drop_problem_sentences(final, bad, cause)  # still wrong after the rewrite: remove those sentences ourselves
                    contents[-1] = llm.model_text_content(final)
                final = grounding.drop_safety_relaxation(final)
                if not turn.cart_mutated:
                    final = constraints.without_cart_claims(final, refused=turn.cart_refused)  # never "I've added it" when nothing was changed
                elif constraints.unresolved_cart_failures(turn.cart_log):  # some changes worked and some did not: state exactly which, from the services
                    final = constraints.with_cart_outcome(final, turn.cart_log, turn.dish_names, turn.last_cart)
                contents[-1] = llm.model_text_content(final)
                final = self._with_explanation(final)
                contents[-1] = llm.model_text_content(final)  # what the user was told is also what the model remembers
                self._say(final)
                break
            responses, boundary_payload = await self._run_calls(executor, result.function_calls)
            contents.append(llm.tool_response_content(responses))
            if boundary_payload is not None:  # a preview exists: show it exactly, then stop. Placement needs the user's NEXT message.
                final = prompts.render_preview(boundary_payload)
                contents.append(llm.model_text_content(final))
                self._say(final)
                break
        else:
            final = prompts.render_step_limit(turn.search_log, ITERATION_LIMIT_TEXT)
            contents.append(llm.model_text_content(final))
            self._say(final)
            self.emit("error", error=error_payload("AGENT_ITERATION_LIMIT", "Genie reached its step limit for one message."))
            self.status = "failed"
        if contents and not self._ends_with_model_text(contents, llm):
            contents.append(llm.model_text_content(final or ""))
        conv.add_turn(contents, settings.max_history_messages)
        ts = now_iso()
        conv.note("user", text, turn.id, ts)
        conv.note("assistant", final or "", turn.id, ts)
        if turn.results_basis is not None:
            conv.results_basis = turn.results_basis  # the results shown from now on were produced under these restrictions
        self._remember_shown(final or "")
        await self._validate_offer()

    def _remember_shown(self, reply: str) -> None:
        """What "the second one", "it" and a "yes" will refer to in the NEXT message: the dishes this reply showed (in the order it named them), and an offer
        to add one specific dish. Only server data and Genie's own final text are used; the offer is valid for one message only."""
        conv = self.conv
        snaps = [t["snapshot"] for t in self.trace if t.get("snapshot")]
        if snaps:
            conv.shown_refs = cart_intent.reference_list(reply, snaps)
            conv.shown_dishes = cart_intent.shown_dishes(snaps)
        offer = cart_intent.detect_offer(reply, snaps, conv.shown_dishes)
        conv.offer = {**offer, "turn": self.turn.number} if offer else None

    def _with_explanation(self, model_text: str) -> str:
        """After an empty exact search for a dish, the reason (decided from the data, never by the model) and the alternatives notice come FIRST in the reply, then the model's own text.
        Phase 10.6.1: the model's own sentences that explain the restriction again (possibly naming the wrong source) are left out: the system's explanation says it once."""
        empty = self.turn.empty_primary
        if empty is None:
            return model_text
        lead = search_diagnosis.lead_text(empty["diagnosis"], related_total=empty.get("related_total"), related_term=empty.get("related_term"), city=empty.get("city"))
        if lead and model_text:
            model_text = freshness.without_restated(model_text)
        return f"{lead}\n\n{model_text}" if lead and model_text else (lead or model_text)

    # ------------------------------------------------------------------------------------------------ freshness (Phase 10.6.1)
    async def _load_profile(self) -> dict | None:
        factory = self.rt.get_session_factory()
        user_id = self.conv.user_id

        def work():
            with factory() as db:
                user = load_user(db, user_id)
                out = {"diet": user.diet, "allergens": sorted(user.allergens or []), "city": user.city}
                db.rollback()
                return out

        try:
            return await anyio.to_thread.run_sync(work)
        except Exception as exc:  # noqa: BLE001 - without the profile nothing earlier can be confirmed as eligible; the checks then fail safe
            logger.warning("could not read the profile for the freshness check conv=%s error=%s", self.conv.id[:8], type(exc).__name__)
            return None

    async def _begin_freshness(self) -> None:
        """Read the stored profile once and compare today's restrictions with the ones the conversation's earlier results were produced under."""
        conv, turn = self.conv, self.turn
        turn.profile = await self._load_profile()
        if turn.profile is None:
            return
        if conv.results_basis is not None:
            turn.basis_changes = freshness.changes(conv.results_basis, freshness.basis(turn.profile, conv))
        elif conv.restored and conv.seen_names:
            turn.basis_changes = [freshness.UNKNOWN]  # a chat saved before this check: its earlier results cannot be confirmed as current

    async def _evaluate(self, mentions: list) -> list:
        rs, factory = freshness.restrictions(self.turn.profile, self.conv), self.rt.get_session_factory()

        def work():
            with factory() as db:
                return freshness.evaluate(db, rs, mentions)

        try:
            return await anyio.to_thread.run_sync(work)
        except Exception as exc:  # noqa: BLE001 - fail safe: a dish whose eligibility cannot be read now is never presented or offered as current
            logger.warning("could not check earlier dishes conv=%s error=%s", self.conv.id[:8], type(exc).__name__)
            return [{"kind": "unverified"} for _ in mentions]

    async def _freshness_check(self, final: str, text: str, *, corrected: bool) -> freshness.Check:
        conv, turn = self.conv, self.turn
        history = freshness.is_history_question(text)
        asked = freshness.asks_fresh_search(text)
        repeat = freshness.repeats(text, conv.last_search)
        mentions = [m for m in freshness.dish_mentions(final, await grounding.get_index(self.rt)) if m.name.lower() not in turn.fresh_names]
        stale = []
        if mentions:
            stale = [(m, v) for m, v in zip(mentions, await self._evaluate(mentions)) if v is not None]
        if history:  # "what did you recommend earlier?": history may be told, labelled as history, and never offered again
            offered = [(m, v) for m, v in stale if m.offer]
            out = freshness.without(final, offered) if offered else final
            return freshness.Check(f"{out}\n\n{freshness.history_note(stale)}".strip() if stale else out)
        shown = [(m, v) for m, v in stale if m.presented]
        need_search = not turn.searched and (asked or (bool(turn.basis_changes) and repeat) or bool(shown))
        if (need_search or shown) and not corrected:
            why = (["the user asked for a fresh search"] if asked else []) + ([freshness.changed_text(turn.basis_changes)] if turn.basis_changes else [])
            why += ["some dishes in your reply no longer fit"] if shown else []
            return freshness.Check(final, correction=freshness.correction(need_search=need_search, why=why, stale=shown))
        if need_search and conv.last_search and (asked or repeat):
            if freshness.same_request(text, conv.last_search, city=(turn.profile or {}).get("city")):
                return freshness.Check(final, rerun=True, asked=asked)  # the same request again: the system runs it, with today's restrictions
            if asked:  # a NEW search was asked for and the model did not run it: earlier results are never passed off as its answer
                return freshness.Check(freshness.UNAVAILABLE_TEXT)
        if shown:
            out = freshness.without(final, shown)
            return freshness.Check(f"{out}\n\n{freshness.removed_note(shown)}".strip())
        return freshness.Check(final)

    async def _supported_prices(self, final: str, text: str) -> str:
        """Every price the reply quotes for a named dish is checked against the data (Phase 10.6.1); see freshness.with_supported_prices."""
        if not freshness._PRICE.search(final):
            return final
        mentions = freshness.dish_mentions(final, await grounding.get_index(self.rt))
        if not mentions:
            return final
        factory = self.rt.get_session_factory()

        def work():
            with factory() as db:
                return freshness.dish_prices(db, mentions)

        try:
            prices = await anyio.to_thread.run_sync(work)
        except Exception:  # noqa: BLE001 - a failed lookup leaves the reply as it is (the cards show the real prices)
            return final
        return freshness.with_supported_prices(final, mentions, prices, text, max_quantity=get_max_cart_item_quantity())

    async def _refreshed_reply(self, executor: ToolExecutor, text: str, *, asked: bool) -> str:
        """The model kept answering from earlier results: run the conversation's last search again, now, through the ordinary executor (every current limit
        applies, the cards and the trace show it like any search), and answer from what it returned."""
        conv = self.conv
        args = freshness.rerun_args(conv.last_search or {}, text, conv.explicit_budget)
        outcome = await executor.execute(LlmFunctionCall(name="search_restaurants", args=args, id=f"fresh-{self.turn.id}"), initiated_by="fallback")
        if not outcome.ok:
            return freshness.UNAVAILABLE_TEXT
        return freshness.render_refreshed(self.turn.search_log, asked=asked)

    async def _validate_offer(self) -> None:
        """An offer to add a dish is only remembered if that dish is eligible NOW (a "yes" must never add something the user can no longer have)."""
        conv = self.conv
        ids = (conv.offer or {}).get("dish_ids") or []
        if not ids:
            return
        rs, factory = freshness.restrictions(self.turn.profile, conv), self.rt.get_session_factory()

        def work():
            with factory() as db:
                return freshness.evaluate_ids(db, rs, ids)

        try:
            verdicts = await anyio.to_thread.run_sync(work)
        except Exception:  # noqa: BLE001 - when it cannot be checked, the offer is not remembered (a "yes" then gets a question, never an add)
            verdicts = {i: {"kind": "unverified"} for i in ids}
        if any(v is not None for v in verdicts.values()):
            conv.offer = None

    @staticmethod
    def _ends_with_model_text(contents: list, llm) -> bool:
        last = contents[-1]
        return getattr(last, "role", None) == "model" or (isinstance(last, dict) and last.get("role") == "model")

    def _count_tokens(self, usage) -> None:
        if usage.available:
            self.tokens_known = True
            self.tokens["prompt"] += usage.prompt_tokens or 0
            self.tokens["output"] += usage.output_tokens or 0
            self.tokens["thoughts"] += usage.thoughts_tokens or 0
            self.tokens["total"] += usage.total_tokens or 0

    async def _run_calls(self, executor: ToolExecutor, calls: list[LlmFunctionCall]) -> tuple[list[ToolResponse], dict | None]:
        """Run proposed calls ONE AT A TIME, in the model's order. A preview ends the batch: whatever follows it is not run."""
        responses: list[ToolResponse] = []
        boundary: dict | None = None
        for call in calls:
            if boundary is not None or self.turn.cancel_requested:
                skipped = {"ok": False, "error": error_payload("SKIPPED", "Not run: a confirmation step was reached or the request ended.")}
                responses.append(ToolResponse(call, skipped))
                continue
            spec = executor.registry.specs.get(call.name)
            if spec is not None and spec.kind in (ToolKind.CART_MUTATION, ToolKind.PREVIEW, ToolKind.CANCEL):
                async with self.rt.user_lock(self.conv.user_id):
                    outcome = await executor.execute(call)
            else:
                outcome = await executor.execute(call)
            responses.append(ToolResponse(call, outcome.for_model()))
            if outcome.boundary:
                boundary = outcome.payload
        return responses, boundary

    # ------------------------------------------------------------------------------------------------ deterministic placement
    async def _place(self) -> None:
        """Place the order the user just approved. The ONLY path to place_order. The confirmation id comes from server state alone."""
        conv, turn, mcp = self.conv, self.turn, self.mcp
        pending = conv.pending
        executor = self._executor()
        text = self.message or "I approve the order."
        async with self.rt.user_lock(conv.user_id):
            try:
                is_error, cart = await mcp.call("view_cart", {})
            except McpTransportError:
                await self._finish_deterministic(text, "I couldn't verify your cart just now, so nothing was placed. Please say \"yes\" again in a moment.")
                return
            if is_error or cart.get("cart_id") != pending.cart_id or cart.get("version") != pending.cart_version:
                self.emit("approval_invalidated", reason="CART_CHANGED")
                gate.invalidate(conv, "CART_CHANGED")
                await self._finish_deterministic(text, prompts.render_error("CART_CHANGED"))
                return
            problem = await executor.cart_constraint_problem()
            if problem is not None:
                self.emit("approval_invalidated", reason=problem["code"])
                gate.invalidate(conv, problem["code"])
                await self._finish_deterministic(text, "I can't place this order: " + problem["message"].split(" Ask the user")[0].split(" Remove or")[0] + " Nothing was placed.")
                return
            pending.attempted = True  # from here on this approval can never be used again, whatever happens
            conv.state = ApprovalState.PLACING_ORDER
            before = await self._count_orders(executor)
            turn.tool_calls += 1
            self.emit("tool_started", call_id=f"place-{turn.id}", name="place_order", arguments={"stage": pending.stage}, initiated_by="user_approval")
            started = time.monotonic()
            try:
                is_error, data = await mcp.call("place_order", {"confirmation_id": pending.confirmation_id})
            except McpTransportError:
                data = None
            ms = int((time.monotonic() - started) * 1000)
            turn.metrics["tools"].append({"name": "place_order", "ok": data is not None and not is_error, "ms": ms})
            if data is None:  # uncertain: ask the database what happened instead of guessing or retrying
                after = await self._count_orders(executor)
                if before is not None and after is not None and after > before:
                    data, is_error = await self._latest_order_as_result(executor), False
                if data is None:
                    self.emit("tool_error", call_id=f"place-{turn.id}", name="place_order", error=error_payload("OUTCOME_UNCERTAIN", "The result of placing the order could not be confirmed."), executed=True, uncertain=True)
                    gate.invalidate(conv, "OUTCOME_UNCERTAIN")
                    await self._finish_deterministic(text, prompts.render_uncertain())
                    return
        # ---- outcomes (outside the lock: nothing further is changed)
        if not is_error:
            order = data["order"]
            conv.known_order_ids.add(int(order["order_id"]))
            gate.mark_placed(conv)
            turn.order_status_seen = True
            self.emit("tool_completed", call_id=f"place-{turn.id}", name="place_order", ok=True, duration_ms=ms, summary=f"order {order['order_id']} placed")
            self.emit("order_placed", order=order)
            try:
                empty_cart = (await executor._read([]))[0]
                self.emit("cart_updated", cart=empty_cart, source="place_order")
            except Exception:  # noqa: BLE001 - the order is placed; a failed refresh must not hide that
                pass
            await self._finish_deterministic(text, prompts.render_placed(order))
            return
        code = data.get("code")
        if code == "HIGH_VALUE_CONFIRMATION_REQUIRED" and pending.stage == "initial":
            challenge = gate.record_challenge(conv, pending, data.get("details") or {}, turn.number)
            if challenge is not None:
                self.emit("tool_error", call_id=f"place-{turn.id}", name="place_order", error=data, executed=True, expected=True)
                self.emit("high_value_confirmation_required", approval_id=challenge.approval_id, stage="challenge", total=str(challenge.total),
                          threshold=data["details"].get("threshold"), expires_at=data["details"].get("expires_at"), currency="INR")
                await self._finish_deterministic(text, prompts.render_challenge(data["details"]))
                return
            code = "CONFIRMATION_STALE"  # the backend's challenge did not match what we sent: do not trust it
        self.emit("tool_error", call_id=f"place-{turn.id}", name="place_order", error=data, executed=True)
        self.emit("approval_invalidated", reason=code)
        gate.invalidate(conv, code)
        await self._finish_deterministic(text, prompts.render_error(code, data.get("message")))

    async def _count_orders(self, executor: ToolExecutor) -> int | None:
        try:
            ok, data, _ = await executor._run_internal(_LIST_ONE, {"limit": 1})
            return int(data["total"]) if ok else None
        except Exception:  # noqa: BLE001
            return None

    async def _latest_order_as_result(self, executor: ToolExecutor) -> dict | None:
        ok, data, _ = await executor._run_internal(_LIST_ONE, {"limit": 1})
        return {"order": data["orders"][0]} if ok and data["orders"] else None


from app.agent.tool_registry import INTERNAL_TOOLS  # noqa: E402

_LIST_ONE = next(t for t in INTERNAL_TOOLS if t.name == "list_my_orders")

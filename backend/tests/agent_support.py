"""Helpers for the Genie tests: a scripted fake model and a chat client that parses the real SSE stream.

The fake implements the same interface as GeminiLlmClient (user_content / tool_response_content / model_text_content / generate), returns
LlmResult objects shaped like the real ones (function calls with ids, usage numbers), and records every request so tests can assert what
the model was shown (for example that no token or secret ever reaches it). Nothing here touches the network or Gemini.
"""
import inspect
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.agent.llm_client import LlmFunctionCall, LlmResult, LlmUsage


@dataclass
class Say:
    text: str


@dataclass
class Calls:
    calls: list[tuple[str, dict]]
    text: str = ""


def call(name: str, **args) -> Calls:
    return Calls([(name, args)])


def calls(*pairs: tuple[str, dict], text: str = "") -> Calls:
    return Calls(list(pairs), text)


@dataclass
class Recorded:
    system_instruction: str
    contents: list
    tool_names: list[str]


class FakeLlm:
    """Scripted model. `script` items are Say / Calls, or a function(recorded) -> Say/Calls for steps that depend on earlier tool results."""

    def __init__(self, script: list | None = None, model: str = "fake-model"):
        self.model = model
        self.script: list = list(script or [])
        self.requests: list[Recorded] = []
        self.policy: Callable | None = None  # when set, decides every reply from the request alone (for concurrent turns)
        self._n = 0
        self.usage = LlmUsage(prompt_tokens=100, output_tokens=10, thoughts_tokens=None, total_tokens=110)

    def push(self, *steps) -> "FakeLlm":
        self.script.extend(steps)
        return self

    # ---- content builders (plain dicts: provider-native for this fake) ---------------------------------------------------
    def user_content(self, text: str) -> dict:
        return {"role": "user", "text": text}

    def model_text_content(self, text: str) -> dict:
        return {"role": "model", "text": text}

    def tool_response_content(self, responses) -> dict:
        return {"role": "user", "responses": [{"name": r.call.name, "id": r.call.id, "response": r.response} for r in responses]}

    async def generate(self, *, system_instruction, contents, tools, max_output_tokens, timeout_seconds) -> LlmResult:
        rec = Recorded(system_instruction, list(contents), [t.name for t in tools])
        self.requests.append(rec)
        if self.policy is not None:
            step = self.policy(rec)
        elif not self.script:
            raise AssertionError("the agent made an unexpected extra model call")
        else:
            step = self.script.pop(0)
        if callable(step):
            step = step(rec)
        if inspect.isawaitable(step):
            step = await step
        if isinstance(step, Exception):
            raise step
        if isinstance(step, Say):
            return LlmResult(text=step.text, function_calls=[], content={"role": "model", "text": step.text}, usage=self.usage, finish_reason="STOP", model=self.model)
        fcs = []
        for name, args in step.calls:
            self._n += 1
            fcs.append(LlmFunctionCall(name=name, args=args, id=f"call_{self._n}"))
        content = {"role": "model", "text": step.text, "calls": [{"name": c.name, "args": c.args, "id": c.id} for c in fcs]}
        return LlmResult(text=step.text, function_calls=fcs, content=content, usage=self.usage, finish_reason="STOP", model=self.model)


def last_tool_results(rec: Recorded) -> list[dict]:
    """The function responses in the most recent tool-response content of a recorded request."""
    for content in reversed(rec.contents):
        if isinstance(content, dict) and "responses" in content:
            return content["responses"]
    return []


def last_result(rec: Recorded, name: str) -> dict:
    for r in last_tool_results(rec):
        if r["name"] == name:
            return r["response"]
    raise AssertionError(f"no recent result for {name}")


# ------------------------------------------------------------------------------------------------ SSE client
@dataclass
class ChatResult:
    status_code: int
    events: list[dict] = field(default_factory=list)
    body: Any = None
    raw: str = ""

    @property
    def types(self) -> list[str]:
        return [e["type"] for e in self.events]

    def of(self, type_: str) -> list[dict]:
        return [e for e in self.events if e["type"] == type_]

    def data(self, type_: str) -> dict:
        found = self.of(type_)
        assert found, f"no {type_} event in {self.types}"
        return found[-1]["data"]

    @property
    def text(self) -> str:
        return "".join(e["data"]["text"] for e in self.of("assistant_delta"))

    @property
    def conversation_id(self) -> str:
        return self.events[0]["conversation_id"]

    @property
    def done(self) -> dict:
        return self.data("done")

    @property
    def approval_id(self) -> str | None:
        for e in self.events:
            if e["type"] in ("confirmation_required", "high_value_confirmation_required"):
                return e["data"]["approval_id"]
        return None


def parse_sse(raw: str) -> list[dict]:
    events = []
    for frame in raw.replace("\r\n", "\n").split("\n\n"):
        lines = [l for l in frame.split("\n") if l and not l.startswith(":")]
        data = [l[5:].lstrip() for l in lines if l.startswith("data:")]
        if data:
            events.append(json.loads("\n".join(data)))
    return events


def new_message_id() -> str:
    return "m_" + secrets.token_hex(8)


class ChatClient:
    """Talks to POST /api/chat on a real running server exactly as a browser's fetch() would."""

    def __init__(self, server, token: str):
        self.server, self.token = server, token
        self.headers = {"Authorization": f"Bearer {token}"}

    def send(self, message: str = "", *, conversation_id: str | None = None, client_message_id: str | None = None,
             approval: dict | None = None, extra: dict | None = None, timeout: float = 90.0) -> ChatResult:
        body = {"conversation_id": conversation_id, "message": message, "client_message_id": client_message_id or new_message_id()}
        if approval is not None:
            body["approval"] = approval
        body.update(extra or {})
        with httpx.Client(timeout=timeout) as http:
            with http.stream("POST", f"{self.server.base}/api/chat", json=body, headers=self.headers) as response:
                raw = "".join(response.iter_text()) if response.status_code == 200 else response.read().decode()
                if response.status_code != 200:
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        parsed = raw
                    return ChatResult(response.status_code, [], parsed, raw)
                return ChatResult(200, parse_sse(raw), None, raw)

    def get(self, path: str) -> httpx.Response:
        return httpx.get(f"{self.server.base}{path}", headers=self.headers)

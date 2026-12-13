"""LLM-backed decision maker using any OpenAI-compatible chat-completions endpoint with tool calling."""
import json
import time

import httpx

from opspilot.brains.base import Action, Brain, BrainError
from opspilot.brains.prompts import SYSTEM_PROMPT, render_context
from opspilot.nlp import truncate

RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504}


class LLMBrain(Brain):
    name = "llm"

    def __init__(self, settings, on_usage=None, client=None):
        self.settings = settings
        self.on_usage = on_usage or (lambda **_: None)
        self.client = client or httpx.Client(timeout=settings.llm_timeout_s)

    def _messages(self, ctx):
        msgs = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": render_context(ctx)}]
        for i, step in enumerate(ctx.scratchpad):
            call_id = f"call_{i}"
            msgs.append({"role": "assistant", "content": step.get("thought") or None,
                         "tool_calls": [{"id": call_id, "type": "function",
                                         "function": {"name": step["tool"],
                                                      "arguments": json.dumps(step["args"], default=str)}}]})
            payload = {"ok": step["ok"], "result": step.get("result"), "error": step.get("error")}
            msgs.append({"role": "tool", "tool_call_id": call_id,
                         "content": truncate(json.dumps(payload, default=str), 2500)})
        return msgs

    def _post(self, body, case_id):
        url = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {self.settings.llm_api_key}"}
        last_error = None
        for attempt in range(self.settings.llm_retries + 1):
            started = time.perf_counter()
            try:
                resp = self.client.post(url, json=body, headers=headers)
                latency = int((time.perf_counter() - started) * 1000)
                if resp.status_code in RETRYABLE:
                    last_error = f"HTTP {resp.status_code}"
                    self.on_usage(case_id=case_id, ok=False, latency_ms=latency, error=last_error)
                    time.sleep(min(8, 0.5 * 2 ** attempt))
                    continue
                if resp.status_code >= 400:
                    self.on_usage(case_id=case_id, ok=False, latency_ms=latency, error=f"HTTP {resp.status_code}")
                    raise BrainError(f"LLM HTTP {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                usage = data.get("usage") or {}
                self.on_usage(case_id=case_id, ok=True, latency_ms=latency,
                              prompt_tokens=usage.get("prompt_tokens", 0),
                              completion_tokens=usage.get("completion_tokens", 0))
                return data
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self.on_usage(case_id=case_id, ok=False, latency_ms=int((time.perf_counter() - started) * 1000),
                              error=last_error)
                time.sleep(min(8, 0.5 * 2 ** attempt))
        raise BrainError(f"LLM unavailable after retries: {last_error}")

    def next_action(self, ctx):
        if not self.settings.llm_api_key:
            raise BrainError("no LLM_API_KEY configured")
        body = {"model": self.settings.llm_model, "messages": self._messages(ctx),
                "tools": [t.schema() for t in ctx.tools], "tool_choice": "required", "temperature": 0.1}
        data = self._post(body, ctx.case["id"])
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError) as exc:
            raise BrainError(f"malformed LLM response: {truncate(json.dumps(data), 300)}") from exc
        calls = message.get("tool_calls") or []
        thought = (message.get("content") or "").strip()
        if not calls:
            if thought:
                return Action("reply", {"message": thought}, "model answered without a tool call")
            raise BrainError("LLM returned neither a tool call nor content")
        call = calls[0]["function"]
        try:
            args = json.loads(call.get("arguments") or "{}")
        except ValueError as exc:
            raise BrainError(f"unparseable tool arguments for {call.get('name')}") from exc
        known = {t.name for t in ctx.tools}
        if call.get("name") not in known:
            raise BrainError(f"LLM chose unavailable tool {call.get('name')}")
        return Action(call["name"], args if isinstance(args, dict) else {}, thought[:500])

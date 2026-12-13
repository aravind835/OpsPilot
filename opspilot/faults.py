"""Runtime fault injection, used in demos and evaluations to prove the system degrades safely.

  llm_down             the LLM brain raises; the orchestrator must fall back to the heuristic brain
  tool_down:<name>     a specific integration fails (e.g. tool_down:read_logs); '*' for all
  rogue_action         the next decision is replaced by an unsafe action (a write query against
                       production); the gateway must refuse it and the agent must carry on
"""
import threading

KNOWN = ["llm_down", "rogue_action", "tool_down:*", "tool_down:read_logs", "tool_down:run_tests",
         "tool_down:call_api", "tool_down:query_db"]


class Faults:
    def __init__(self):
        self._lock = threading.Lock()
        self._active = set()

    def set(self, name, on=True):
        with self._lock:
            (self._active.add if on else self._active.discard)(name)

    def active(self, name):
        return name in self._active

    def consume(self, name):
        with self._lock:
            if name in self._active:
                self._active.discard(name)
                return True
        return False

    def list(self):
        return sorted(self._active)

"""Wires the platform together. One Runtime per data directory."""
import logging
import shutil

from opspilot.agent.orchestrator import Orchestrator
from opspilot.agent.tools import ToolGateway
from opspilot.auth import seed_users
from opspilot.brains.heuristic import HeuristicBrain
from opspilot.brains.llm import LLMBrain
from opspilot.config import Settings
from opspilot.db import Store, now_iso
from opspilot.faults import Faults
from opspilot.followup import FollowUps
from opspilot.integrations.sandbox import Sandbox
from opspilot.knowledge import KnowledgeBase
from opspilot.services import Services


class Runtime:
    def __init__(self, settings=None, fresh=False):
        self.settings = settings or Settings()
        data = self.settings.data_dir
        if fresh and data.exists():
            logger = logging.getLogger("opspilot")
            for handler in list(logger.handlers):
                handler.close()
                logger.removeHandler(handler)
            shutil.rmtree(data)
        data.mkdir(parents=True, exist_ok=True)
        self._configure_logging()
        self.store = Store(self.settings.db_path)
        seed_users(self.store)
        self.kb = KnowledgeBase(self.store)
        self.kb.seed(self.settings.knowledge_seed)
        self.sandbox = Sandbox(self.settings)
        self.sandbox.ensure_prod()
        self.faults = Faults()
        self.gateway = ToolGateway(self)
        self.heuristic = HeuristicBrain()
        self.llm = LLMBrain(self.settings, on_usage=self._record_llm) \
            if self.settings.resolved_brain() == "llm" else None
        self.orchestrator = Orchestrator(self)
        self.services = Services(self)
        self.followups = FollowUps(self)

    def _configure_logging(self):
        logger = logging.getLogger("opspilot")
        for old in list(logger.handlers):
            old.close()
            logger.removeHandler(old)
        handler = logging.FileHandler(self.settings.data_dir / "opspilot.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False

    def _record_llm(self, case_id, ok, latency_ms, prompt_tokens=0, completion_tokens=0, error=None):
        s = self.settings
        cost = prompt_tokens / 1000 * s.llm_cost_in_per_1k + completion_tokens / 1000 * s.llm_cost_out_per_1k
        self.store.insert("llm_calls", {"case_id": case_id, "brain": "llm", "model": s.llm_model,
                                        "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                                        "latency_ms": latency_ms, "cost_usd": round(cost, 6), "ok": int(ok),
                                        "error": error, "created_at": now_iso()})

    def close(self):
        self.store.conn.close()

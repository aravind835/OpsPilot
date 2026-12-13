import shutil
import tempfile
import unittest
from pathlib import Path

from opspilot.config import Settings
from opspilot.runtime import Runtime


def make_runtime(**overrides):
    data_dir = Path(tempfile.mkdtemp(prefix="opspilot-test-"))
    settings = Settings(data_dir=data_dir, today="2026-12-13", brain="heuristic", **overrides)
    return Runtime(settings, fresh=True)


class RuntimeCase(unittest.TestCase):
    overrides = {}

    def setUp(self):
        self.rt = make_runtime(**self.overrides)
        self.users = {u["id"]: u for u in self.rt.store.query("SELECT * FROM users")}

    def tearDown(self):
        data_dir = self.rt.settings.data_dir
        self.rt.close()
        shutil.rmtree(data_dir, ignore_errors=True)

    # helpers
    def u(self, uid):
        return self.users[uid]

    def open(self, uid, text):
        return self.rt.orchestrator.open_case(self.u(uid), text)

    def say(self, case_id, uid, text):
        self.rt.orchestrator.post_message(case_id, self.u(uid), text)

    def state(self, case_id):
        return self.rt.store.get("cases", case_id)["state"]

    def last_agent_message(self, case_id):
        return self.rt.store.one("SELECT content FROM messages WHERE case_id = ? AND role = 'agent' ORDER BY id DESC",
                                 (case_id,))["content"]

    def pending(self, case_id, kind):
        return self.rt.store.one("SELECT * FROM approvals WHERE case_id = ? AND kind = ? AND status = 'pending'",
                                 (case_id, kind))

    def tools_used(self, case_id):
        return [r["tool"] for r in self.rt.store.query("SELECT tool FROM tool_calls WHERE case_id = ? ORDER BY id",
                                                       (case_id,))]

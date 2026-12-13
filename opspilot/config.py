import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path=ROOT / ".env"):
    """Minimal .env support: KEY=value lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()


def _env(name, default):
    return os.environ.get(name, default)


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("OPSPILOT_DATA_DIR", str(ROOT / "var"))))
    sandbox_src: Path = ROOT / "sandbox" / "collections_app"
    knowledge_seed: Path = ROOT / "knowledge_seed"

    # "auto" uses the LLM when LLM_API_KEY is set, otherwise the deterministic heuristic policy.
    brain: str = field(default_factory=lambda: _env("OPSPILOT_BRAIN", "auto"))
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "https://api.openai.com/v1"))
    llm_api_key: str = field(default_factory=lambda: _env("LLM_API_KEY", ""))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "gpt-4o-mini"))
    llm_cost_in_per_1k: float = field(default_factory=lambda: float(_env("LLM_COST_IN_PER_1K", "0.00015")))
    llm_cost_out_per_1k: float = field(default_factory=lambda: float(_env("LLM_COST_OUT_PER_1K", "0.0006")))
    llm_timeout_s: float = 60.0
    llm_retries: int = 2

    # agent budgets and guardrails
    max_steps_per_turn: int = 30
    max_fix_attempts: int = 3
    max_question_rounds: int = 3
    max_tokens_per_case: int = 250_000
    tool_timeout_s: float = 60.0
    # investigate_only: never writes code; propose_fix: may patch isolated workspaces and open PRs
    autonomy: str = field(default_factory=lambda: _env("OPSPILOT_AUTONOMY", "propose_fix"))

    # follow-up SLAs (hours)
    approval_sla_hours: float = 24.0
    reply_sla_hours: float = 48.0
    ticket_stale_hours: float = 72.0
    validation_sla_hours: float = 72.0

    demo_mode: bool = field(default_factory=lambda: _env("OPSPILOT_DEMO", "1") == "1")
    # Business "today" for resolving relative dates. Defaults to the real date.
    today: str = field(default_factory=lambda: _env("OPSPILOT_TODAY", ""))

    @property
    def db_path(self):
        return self.data_dir / "opspilot.db"

    @property
    def prod_path(self):
        """The deployed copy of the sandbox service. Only human-approved merges write here."""
        return self.data_dir / "sandbox_prod"

    @property
    def workspaces(self):
        return self.data_dir / "workspaces"

    def resolved_brain(self):
        if self.brain == "auto":
            return "llm" if self.llm_api_key else "heuristic"
        return self.brain

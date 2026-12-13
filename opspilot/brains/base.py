from dataclasses import dataclass, field


@dataclass
class Action:
    tool: str
    args: dict = field(default_factory=dict)
    thought: str = ""


class BrainError(Exception):
    """The decision-maker could not produce a valid action (outage, bad output, budget)."""


@dataclass
class AgentContext:
    case: dict
    state: dict
    trigger: dict                 # {"type": "user_message"|"event", "text"|"name", "author", "payload"}
    messages: list                # recent thread, oldest first
    scratchpad: list              # actions taken this turn: {tool, args, ok, result|error, thought}
    tools: list                   # Tool objects allowed for this turn
    kb: object
    settings: object
    today: str
    requester: dict
    prd: dict = None
    open_conflicts: list = field(default_factory=list)
    feedback_examples: list = field(default_factory=list)


class Brain:
    name = "brain"

    def next_action(self, ctx: AgentContext) -> Action:
        raise NotImplementedError

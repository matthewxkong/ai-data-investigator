from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, TypeAdapter

from app.model_tools.contracts import Clarification, Contract, Terminal, ToolName
from app.model_tools.followups import FollowUp
from app.model_tools.grounding import GroundedReport
from app.model_tools.tools import ProfileSummary, QueryHandle, SavedResult, SchemaSummary
from app.models import InvestigationStatus


class Started(Contract):
    kind: Literal["started"] = "started"
    model_name: Annotated[str, Field(max_length=128)] | None = None
    aggregate_sharing: bool = False
    follow_up: FollowUp | None = None


class ToolStarted(Contract):
    kind: Literal["tool_started"] = "tool_started"
    tool: ToolName
    query_digest: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")] | None = None


class ToolSucceeded(Contract):
    kind: Literal["tool_succeeded"] = "tool_succeeded"
    output: Annotated[SchemaSummary | ProfileSummary | QueryHandle, Field(discriminator="tool")]
    local_result: SavedResult | None = None


class Finished(Contract):
    kind: Literal["finished"] = "finished"
    outcome: Annotated[Terminal, Field(discriminator="kind")]
    evidence: tuple[UUID, ...] = Field(default=(), max_length=8)
    report: GroundedReport | None = None
    metric_context: str = Field(default="", max_length=1024)


class Stopped(Contract):
    kind: Literal["stopped"] = "stopped"
    status: Literal[InvestigationStatus.FAILED, InvestigationStatus.CANCELLED]
    code: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,48}$")]


RepairCode = Literal["sql_unknown_column", "sql_binding", "sql_conversion"]


class ToolFailed(Contract):
    kind: Literal["tool_failed"] = "tool_failed"
    code: RepairCode
    retry_number: int = Field(ge=0, le=2)


ClarificationText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)
]


class AwaitingClarification(Contract):
    kind: Literal["awaiting_clarification"] = "awaiting_clarification"
    prompt: Clarification
    remaining_steps: int = Field(ge=1, le=8)
    remaining_tokens: int = Field(ge=128, le=8192)
    remaining_seconds: float = Field(gt=0, le=120, allow_inf_nan=False)


class Clarified(Contract):
    kind: Literal["clarified"] = "clarified"
    answer: ClarificationText


Event = Annotated[
    Started
    | ToolStarted
    | ToolSucceeded
    | Finished
    | Stopped
    | ToolFailed
    | AwaitingClarification
    | Clarified,
    Field(discriminator="kind"),
]
EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(cast(Any, Event))
MAX_EVENTS = 18


class RecordedEvent(Contract):
    sequence: int = Field(ge=1, le=MAX_EVENTS)
    created_at: AwareDatetime
    event: Event

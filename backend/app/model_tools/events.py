from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, TypeAdapter

from app.model_tools.contracts import Contract, Terminal, ToolName
from app.model_tools.tools import ProfileSummary, QueryHandle, SavedResult, SchemaSummary
from app.models import InvestigationStatus


class Started(Contract):
    kind: Literal["started"] = "started"
    model_name: Annotated[str, Field(max_length=128)] | None = None
    aggregate_sharing: bool = False


class ToolStarted(Contract):
    kind: Literal["tool_started"] = "tool_started"
    tool: ToolName


class ToolSucceeded(Contract):
    kind: Literal["tool_succeeded"] = "tool_succeeded"
    output: Annotated[SchemaSummary | ProfileSummary | QueryHandle, Field(discriminator="tool")]
    local_result: SavedResult | None = None


class Finished(Contract):
    kind: Literal["finished"] = "finished"
    outcome: Annotated[Terminal, Field(discriminator="kind")]
    evidence: tuple[UUID, ...] = Field(default=(), max_length=8)


class Stopped(Contract):
    kind: Literal["stopped"] = "stopped"
    status: Literal[InvestigationStatus.FAILED, InvestigationStatus.CANCELLED]
    code: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,48}$")]


Event = Annotated[
    Started | ToolStarted | ToolSucceeded | Finished | Stopped, Field(discriminator="kind")
]
EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(cast(Any, Event))
MAX_EVENTS = 18


class RecordedEvent(Contract):
    sequence: int = Field(ge=1, le=MAX_EVENTS)
    created_at: AwareDatetime
    event: Event

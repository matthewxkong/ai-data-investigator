import asyncio
import re
import time
from collections.abc import Callable
from uuid import UUID

from app.errors import ApiError
from app.model_tools.contracts import ModelAnswer, ModelInput, ToolCall, ToolName
from app.model_tools.disclosure import AggregateDisclosure
from app.model_tools.events import Finished, Started, Stopped, ToolStarted, ToolSucceeded
from app.model_tools.providers import ModelSession
from app.model_tools.tools import AnalyticalTools, QueryHandle, ToolOutput
from app.models import InvestigationStatus
from app.repositories.events import EventRepository

TerminalEvent = Finished | Stopped
ToolFactory = Callable[[UUID, str], AnalyticalTools]
MAX_CONTEXT_BYTES = 24576


def context(
    question: str, observations: list[str], allowed: tuple[ToolName, ...], metrics: str = ""
) -> ModelInput:
    retained = list(observations)
    while True:
        request = ModelInput(
            question=question,
            observations=tuple(retained),
            allowed_tools=allowed,
            metric_context=metrics,
        )
        if not retained or len(request.model_dump_json().encode("utf-8")) <= MAX_CONTEXT_BYTES:
            return request
        retained.pop(0)


def allowed_tools(seen: set[ToolName]) -> tuple[ToolName, ...]:
    if "inspect_schema" not in seen:
        return ("inspect_schema",)
    if "profile_data" not in seen:
        return ("profile_data", "run_sql")
    return ("run_sql",)


def perform(tools: AnalyticalTools, call: ToolCall) -> tuple[ToolOutput, ToolSucceeded]:
    output = tools.dispatch(call)
    result = tools.local_result(output.result_id) if isinstance(output, QueryHandle) else None
    return output, ToolSucceeded(output=output, local_result=result)


class InvestigationAgent:
    def __init__(self, events: EventRepository, tool_factory: ToolFactory) -> None:
        self.events = events
        self.tool_factory = tool_factory

    async def run(
        self,
        run_id: UUID,
        *,
        session_id: str,
        model: ModelSession,
        disclosure: AggregateDisclosure | None = None,
        model_name: str | None = None,
    ) -> TerminalEvent:
        run = self.events.start(
            run_id,
            session_id=session_id,
            start_event=Started(model_name=model_name, aggregate_sharing=disclosure is not None),
        )
        try:
            tools = self.tool_factory(run.dataset_id, session_id)
            observations: list[str] = []
            seen: set[ToolName] = set()
            evidence: list[UUID] = []
            metrics = disclosure.metric_context if disclosure is not None else ""
            while True:
                allowed = allowed_tools(seen)
                turn = await model.step(context(run.question, observations, allowed, metrics))
                action = turn.action
                if not isinstance(action, ToolCall):
                    if isinstance(action, ModelAnswer) and disclosure is not None and not evidence:
                        raise ApiError(
                            422, "evidence_required", "An answer requires an executed aggregate."
                        )
                    terminal: TerminalEvent = Finished(
                        outcome=action,
                        evidence=tuple(evidence) if isinstance(action, ModelAnswer) else (),
                    )
                    break
                if action.name not in allowed:
                    raise ApiError(
                        422, "tool_not_allowed", "That tool is unavailable at this step."
                    )
                self.events.append(run_id, ToolStarted(tool=action.name), session_id=session_id)
                remaining = model.deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                async with asyncio.timeout(remaining):
                    output, event = await asyncio.to_thread(perform, tools, action)
                self.events.append(run_id, event, session_id=session_id)
                seen.add(action.name)
                summary = (
                    disclosure.summarize(event.local_result)
                    if disclosure is not None and event.local_result is not None
                    else None
                )
                if summary is not None:
                    evidence.append(summary.handle.result_id)
                    observations.append(summary.model_dump_json())
                else:
                    observations.append(output.model_dump_json())
        except asyncio.CancelledError:
            self.record_stop(
                run_id, session_id, Stopped(status=InvestigationStatus.CANCELLED, code="cancelled")
            )
            raise
        except TimeoutError:
            terminal = Stopped(status=InvestigationStatus.FAILED, code="tool_timeout")
        except ApiError as error:
            code = error.code if re.fullmatch(r"[a-z_]{1,48}", error.code) else "run_failed"
            terminal = Stopped(status=InvestigationStatus.FAILED, code=code)
        except Exception:
            self.record_stop(
                run_id, session_id, Stopped(status=InvestigationStatus.FAILED, code="run_failed")
            )
            raise
        if isinstance(terminal, Stopped):
            self.record_stop(run_id, session_id, terminal)
        else:
            self.events.append(run_id, terminal, session_id=session_id)
        return terminal

    def record_stop(self, run_id: UUID, session_id: str, event: Stopped) -> None:
        try:
            self.events.append(run_id, event, session_id=session_id)
        except ApiError as error:
            if error.code != "not_found":
                raise

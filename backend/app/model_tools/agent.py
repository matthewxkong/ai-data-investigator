import asyncio
import re
import time
from collections.abc import Callable
from uuid import UUID

from app.errors import ApiError
from app.model_tools.contracts import ModelInput, ToolCall, ToolName
from app.model_tools.events import Finished, Stopped, ToolStarted, ToolSucceeded
from app.model_tools.providers import ModelSession
from app.model_tools.tools import AnalyticalTools, QueryHandle, ToolOutput
from app.models import InvestigationStatus
from app.repositories.events import EventRepository

TerminalEvent = Finished | Stopped
ToolFactory = Callable[[UUID, str], AnalyticalTools]
MAX_CONTEXT_BYTES = 24576


def context(question: str, observations: list[str], allowed: tuple[ToolName, ...]) -> ModelInput:
    retained = list(observations)
    while True:
        request = ModelInput(question=question, observations=tuple(retained), allowed_tools=allowed)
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

    async def run(self, run_id: UUID, *, session_id: str, model: ModelSession) -> TerminalEvent:
        run = self.events.start(run_id, session_id=session_id)
        try:
            tools = self.tool_factory(run.dataset_id, session_id)
            observations: list[str] = []
            seen: set[ToolName] = set()
            while True:
                allowed = allowed_tools(seen)
                turn = await model.step(context(run.question, observations, allowed))
                action = turn.action
                if not isinstance(action, ToolCall):
                    terminal: TerminalEvent = Finished(outcome=action)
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

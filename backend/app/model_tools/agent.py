import asyncio
import hashlib
import re
import time
from collections.abc import Callable
from typing import cast
from uuid import UUID

from app.errors import ApiError
from app.model_tools.contracts import (
    Action,
    Clarification,
    ModelAnswer,
    ModelInput,
    QueryArguments,
    ToolCall,
    ToolName,
)
from app.model_tools.disclosure import AggregateDisclosure
from app.model_tools.events import (
    AwaitingClarification,
    Finished,
    RecordedEvent,
    RepairCode,
    Started,
    Stopped,
    ToolFailed,
    ToolStarted,
    ToolSucceeded,
)
from app.model_tools.providers import ModelSession
from app.model_tools.tools import AnalyticalTools, QueryHandle, ToolOutput
from app.models import InvestigationMetadata, InvestigationStatus
from app.repositories.events import EventRepository
from worker.policy import PolicyDenied, tokenize

TerminalEvent = Finished | Stopped | AwaitingClarification
ToolFactory = Callable[[UUID, str], AnalyticalTools]
MAX_CONTEXT_BYTES = 24576
MAX_REPAIRS = 2
REPAIR_HINTS = {
    "sql_unknown_column": "Use only safe column names or a declared sort alias.",
    "sql_binding": "Check grouping and function arguments; uploaded cells are text.",
    "sql_conversion": "Use TRY_CAST for dates and numbers; review incompatible comparisons.",
}


def ambiguity(question: str) -> Clarification | None:
    for match in re.finditer(r"\b(0?[1-9]|1[0-2])/(0?[1-9]|1[0-2])(?:/\d{2,4})?\b", question):
        first, second = map(int, match.groups())
        if first != second:
            return Clarification(
                question=f"Does {match[0]} use month/day or day/month? Please give an ISO date."
            )
    if re.fullmatch(
        r"(?:show|give|calculate|what is) (?:me )?(?:the )?totals?[?.! ]*", question.lower()
    ):
        return Clarification(question="Which measure should I total, or do you want a row count?")
    return None


def repair_observation(event: ToolFailed) -> str:
    return f"SQL repair {event.retry_number} of {MAX_REPAIRS}: {REPAIR_HINTS[event.code]}"


def query_digest(call: ToolCall) -> str | None:
    arguments = call.validated_arguments()
    if not isinstance(arguments, QueryArguments):
        return None
    try:
        tokens = tokenize(arguments.sql)
    except PolicyDenied:
        return hashlib.sha256(arguments.sql.encode("utf-8", errors="replace")).hexdigest()
    normalized = [(kind, text if kind == "string" else text.lower()) for kind, text in tokens]
    if len(normalized) > 1 and normalized[-2] == ("operator", ";"):
        normalized.pop(-2)
    return hashlib.sha256(repr(normalized).encode("utf-8", errors="replace")).hexdigest()


def context(
    question: str,
    observations: list[str],
    allowed: tuple[ToolName, ...],
    metrics: str = "",
    clarification: str = "",
) -> ModelInput:
    retained = list(observations)
    while True:
        request = ModelInput(
            question=question,
            observations=tuple(retained),
            allowed_tools=allowed,
            metric_context=metrics,
            clarification=clarification,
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


def observe(
    event: ToolSucceeded, disclosure: AggregateDisclosure | None, evidence: list[UUID]
) -> str:
    saved = event.local_result
    if disclosure is not None and saved is not None:
        summary = disclosure.summarize(saved)
        if summary is not None:
            evidence.append(saved.handle.result_id)
            return summary.model_dump_json()
        if not saved.result.rows and not saved.result.truncated:
            evidence.append(saved.handle.result_id)
            return "The query returned no matching rows. " + saved.handle.model_dump_json()
    return event.output.model_dump_json()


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
        return await self.advance(run, model, disclosure)

    async def resume(
        self,
        run_id: UUID,
        *,
        session_id: str,
        model: ModelSession,
        disclosure: AggregateDisclosure,
        model_name: str | None,
        answer: str,
    ) -> TerminalEvent:
        run, records, pending = self.events.resume(
            run_id,
            session_id=session_id,
            answer=answer,
            model_name=model_name,
        )
        model.remaining_steps = min(model.remaining_steps, pending.remaining_steps)
        model.remaining_tokens = min(model.remaining_tokens, pending.remaining_tokens)
        model.deadline = min(model.deadline, time.monotonic() + pending.remaining_seconds)
        reply = f"Clarification asked: {pending.prompt.question}\nUser reply: {answer}"
        return await self.advance(run, model, disclosure, records=records, clarification=reply)

    async def advance(
        self,
        run: InvestigationMetadata,
        model: ModelSession,
        disclosure: AggregateDisclosure | None,
        *,
        records: list[RecordedEvent] | None = None,
        clarification: str = "",
    ) -> TerminalEvent:
        run_id, session_id = run.id, run.session_id
        try:
            tools = self.tool_factory(run.dataset_id, session_id)
            observations: list[str] = []
            seen: set[ToolName] = set()
            evidence: list[UUID] = []
            attempted: set[str] = set()
            repairs = 0
            for record in records or []:
                previous = record.event
                if isinstance(previous, ToolSucceeded):
                    seen.add(previous.output.tool)
                    observations.append(observe(previous, disclosure, evidence))
                elif isinstance(previous, ToolStarted) and previous.query_digest is not None:
                    attempted.add(previous.query_digest)
                elif isinstance(previous, ToolFailed) and previous.retry_number:
                    repairs = previous.retry_number
                    observations.append(repair_observation(previous))
            metrics = disclosure.metric_context if disclosure is not None else ""
            pending = (
                ambiguity(run.question) if disclosure is not None and not clarification else None
            )
            while True:
                allowed = allowed_tools(seen)
                action: Action
                if pending is not None:
                    action = pending
                else:
                    turn = await model.step(
                        context(run.question, observations[-8:], allowed, metrics, clarification)
                    )
                    action = turn.action
                if isinstance(action, Clarification) and disclosure is not None:
                    if clarification:
                        raise ApiError(
                            422, "clarification_limit", "Only one clarification is allowed."
                        )
                    seconds = model.deadline - time.monotonic()
                    if seconds <= 0 or model.remaining_steps < 1 or model.remaining_tokens < 128:
                        raise ApiError(422, "model_budget", "No budget remains for clarification.")
                    terminal: TerminalEvent = AwaitingClarification(
                        prompt=action,
                        remaining_steps=model.remaining_steps,
                        remaining_tokens=model.remaining_tokens,
                        remaining_seconds=seconds,
                    )
                    break
                if not isinstance(action, ToolCall):
                    if isinstance(action, ModelAnswer) and disclosure is not None and not evidence:
                        raise ApiError(
                            422, "evidence_required", "An answer requires an executed aggregate."
                        )
                    terminal = Finished(
                        outcome=action,
                        evidence=tuple(evidence) if isinstance(action, ModelAnswer) else (),
                    )
                    break
                if action.name not in allowed:
                    raise ApiError(
                        422, "tool_not_allowed", "That tool is unavailable at this step."
                    )
                digest = query_digest(action)
                if digest is not None and digest in attempted:
                    raise ApiError(422, "sql_repeated", "The same query was already attempted.")
                if digest is not None:
                    attempted.add(digest)
                self.events.append(
                    run_id,
                    ToolStarted(tool=action.name, query_digest=digest),
                    session_id=session_id,
                )
                remaining = model.deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    async with asyncio.timeout(remaining):
                        _, event = await asyncio.to_thread(perform, tools, action)
                except ApiError as error:
                    if action.name != "run_sql" or error.code not in REPAIR_HINTS:
                        raise
                    exhausted = repairs >= MAX_REPAIRS
                    if not exhausted:
                        repairs += 1
                    failure = ToolFailed(
                        code=cast(RepairCode, error.code),
                        retry_number=0 if exhausted else repairs,
                    )
                    self.events.append(run_id, failure, session_id=session_id)
                    if exhausted:
                        raise ApiError(
                            422, "sql_repair_limit", "The SQL repair limit was reached."
                        ) from None
                    observations.append(repair_observation(failure))
                    continue
                self.events.append(run_id, event, session_id=session_id)
                seen.add(action.name)
                observations.append(observe(event, disclosure, evidence))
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

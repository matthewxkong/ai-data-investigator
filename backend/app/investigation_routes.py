import asyncio
from collections.abc import Coroutine
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import AwareDatetime, StrictBool

from app.charts import ChartOutput, select_chart
from app.errors import ApiError
from app.ingestion.models import ImportedDataset
from app.ingestion.routes import SESSION_ERRORS, resolve_owner
from app.model_tools.contracts import Contract
from app.model_tools.conversation import continue_from
from app.model_tools.disclosure import AggregateDisclosure
from app.model_tools.events import (
    AwaitingClarification,
    ClarificationText,
    Finished,
    RecordedEvent,
    Started,
    ToolSucceeded,
)
from app.model_tools.followups import FollowUp
from app.model_tools.grounding import Unit
from app.model_tools.tools import SavedResult
from app.models import InvestigationStatus, Question
from app.query_worker import ExecutionReceipt
from app.repositories import MetadataNotFoundError
from app.services import Services

router = APIRouter(prefix="/api/investigations", tags=["investigations"])


class CreateInvestigation(Contract):
    dataset_id: UUID
    question: Question
    share_with_model: StrictBool


RunStatus = InvestigationStatus | Literal["awaiting_clarification"]


class InvestigationSummary(Contract):
    id: UUID
    dataset_id: UUID
    question: Question
    status: RunStatus
    parent_id: UUID | None
    root_id: UUID
    turn: int
    created_at: AwareDatetime


class InvestigationResponse(InvestigationSummary):
    events: list[RecordedEvent]


class InvestigationList(Contract):
    investigations: list[InvestigationSummary]
    next_offset: int | None


class FollowUpRequest(Contract):
    question: Question
    share_with_model: StrictBool


class ClarificationReply(Contract):
    answer: ClarificationText


class EvidencePreview(Contract):
    result_id: UUID
    dataset_version: UUID
    proposed_sql: str
    execution: ExecutionReceipt | None
    columns: list[str]
    rows: list[list[str | int | float | bool | None]]
    returned_rows: int
    result_truncated: bool
    preview_truncated: bool


async def read_body(request: Request) -> bytearray:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "unsupported_media_type", "Send an application/json request.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 24 * 1024:
            raise ApiError(413, "request_too_large", "The investigation request is too large.")
        body.extend(chunk)
    return body


async def read_create(request: Request) -> CreateInvestigation:
    body = await read_body(request)
    try:
        return CreateInvestigation.model_validate_json(body)
    except ValueError:
        raise ApiError(
            422, "validation_error", "Provide a dataset ID, question, and model sharing choice."
        ) from None


def read_owned(services: Services, run_id: UUID, owner: str) -> InvestigationResponse:
    run, events = services.events.snapshot(run_id, session_id=owner)
    waiting = bool(events and isinstance(events[-1].event, AwaitingClarification))
    first = events[0].event if events else None
    follow_up = first.follow_up if isinstance(first, Started) else None
    return InvestigationResponse(
        id=run.id,
        dataset_id=run.dataset_id,
        status="awaiting_clarification" if waiting else run.status,
        question=run.question,
        parent_id=follow_up.parent_id if follow_up else None,
        root_id=follow_up.root_id if follow_up else run.id,
        turn=follow_up.turn if follow_up else 1,
        created_at=run.created_at,
        events=events,
    )


@router.post(
    "",
    status_code=201,
    responses=SESSION_ERRORS,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": CreateInvestigation.model_json_schema()}},
        },
    },
)
async def create_investigation(request: Request, response: Response) -> InvestigationResponse:
    services, grant = resolve_owner(request)
    body = await read_create(request)
    imported = services.datasets.get_import(body.dataset_id, session_id=grant.owner_id)
    if imported is None:
        raise ApiError(404, "not_found", "Dataset not found.")
    return await launch(
        services,
        imported,
        body.question,
        body.share_with_model,
        response=response,
        background=request.headers.get("prefer") == "respond-async",
    )


async def dispatch(
    services: Services,
    run_id: UUID,
    owner: str,
    work: Coroutine[Any, Any, object],
    response: Response,
    background: bool,
) -> InvestigationResponse:
    """Transfer the acquired concurrency slot to the task until it actually exits."""

    async def execute() -> None:
        try:
            await work
        finally:
            services.active_runs.pop(run_id, None)
            services.live_investigations.release()

    task = asyncio.create_task(execute())
    services.active_runs[run_id] = task
    if background:
        # Start/resume checks and the initial event precede the agent's first await.
        await asyncio.sleep(0)
        if task.done() and not task.cancelled():
            task.result()
        else:
            # The agent records failures in the event log after the response is sent.
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        response.status_code = 202
        response.headers["Preference-Applied"] = "respond-async"
    else:
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
    response.headers.update(
        {"Cache-Control": "no-store", "Location": f"/api/investigations/{run_id}"}
    )
    return read_owned(services, run_id, owner)


async def launch(
    services: Services,
    imported: ImportedDataset,
    question: str,
    consent: bool,
    *,
    response: Response,
    background: bool,
    follow_up: FollowUp | None = None,
) -> InvestigationResponse:
    if not consent:
        raise ApiError(
            422, "model_sharing_required", "Confirm model sharing to start a live investigation."
        )
    if not services.live_investigations.acquire(blocking=False):
        raise ApiError(429, "investigations_busy", "Two live investigations are already running.")
    try:
        model = services.model_session()
        try:
            run = services.investigations.create(
                session_id=imported.metadata.session_id,
                dataset_id=imported.metadata.id,
                question=question,
            )
        except MetadataNotFoundError:
            raise ApiError(404, "not_found", "Dataset not found.") from None
        disclosure = AggregateDisclosure(
            frozenset(column.safe_name for column in imported.columns),
            imported.sha256,
        )
        work = services.investigation_agent().run(
            run.id,
            session_id=imported.metadata.session_id,
            model=model,
            disclosure=disclosure,
            model_name=services.settings.model_name,
            follow_up=follow_up,
        )
    except BaseException:
        services.live_investigations.release()
        raise
    return await dispatch(
        services, run.id, imported.metadata.session_id, work, response, background
    )


@router.get("", responses=SESSION_ERRORS)
def list_investigations(
    request: Request,
    response: Response,
    dataset_id: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> InvestigationList:
    services, grant = resolve_owner(request)
    records = services.events.recent(
        session_id=grant.owner_id,
        dataset_id=dataset_id,
        limit=limit + 1,
        offset=offset,
    )
    response.headers["Cache-Control"] = "no-store"
    return InvestigationList(
        investigations=[
            InvestigationSummary(
                id=item.metadata.id,
                dataset_id=item.metadata.dataset_id,
                question=item.metadata.question,
                created_at=item.metadata.created_at,
                status="awaiting_clarification"
                if item.latest_event == "awaiting_clarification"
                else item.metadata.status,
                parent_id=item.parent_id,
                root_id=item.root_id,
                turn=item.turn,
            )
            for item in records[:limit]
        ],
        next_offset=offset + limit if len(records) > limit and offset + limit <= 10_000 else None,
    )


@router.post(
    "/{run_id}/follow-ups",
    status_code=201,
    responses=SESSION_ERRORS,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": FollowUpRequest.model_json_schema()}},
        },
    },
)
async def create_follow_up(
    run_id: UUID, request: Request, response: Response
) -> InvestigationResponse:
    services, grant = resolve_owner(request)
    parent, events = services.events.snapshot(run_id, session_id=grant.owner_id)
    payload = await read_body(request)
    try:
        body = FollowUpRequest.model_validate_json(payload)
    except ValueError:
        raise ApiError(
            422, "validation_error", "Provide a follow-up question and model sharing choice."
        ) from None
    imported = services.datasets.get_import(parent.dataset_id, session_id=grant.owner_id)
    if imported is None:
        raise ApiError(404, "not_found", "Dataset not found.")
    follow_up = continue_from(parent, events, imported)
    return await launch(
        services,
        imported,
        body.question,
        body.share_with_model,
        response=response,
        background=request.headers.get("prefer") == "respond-async",
        follow_up=follow_up,
    )


@router.get("/{run_id}", responses=SESSION_ERRORS)
def get_investigation(run_id: UUID, request: Request, response: Response) -> InvestigationResponse:
    services, grant = resolve_owner(request)
    result = read_owned(services, run_id, grant.owner_id)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/{run_id}/evidence/{result_id}", responses=SESSION_ERRORS)
def get_evidence(
    run_id: UUID, result_id: UUID, request: Request, response: Response
) -> EvidencePreview:
    services, grant = resolve_owner(request)
    _, records = services.events.snapshot(run_id, session_id=grant.owner_id)
    saved = owned_result(records, result_id)
    response.headers["Cache-Control"] = "no-store"
    return EvidencePreview(
        result_id=result_id,
        dataset_version=saved.handle.dataset_version,
        proposed_sql=saved.sql,
        execution=saved.result.execution,
        columns=saved.result.columns,
        rows=saved.result.rows[:10],
        returned_rows=len(saved.result.rows),
        result_truncated=saved.result.truncated,
        preview_truncated=len(saved.result.rows) > 10,
    )


def owned_result(records: list[RecordedEvent], result_id: UUID) -> SavedResult:
    for record in records:
        event = record.event
        if not isinstance(event, ToolSucceeded) or event.local_result is None:
            continue
        saved = event.local_result
        if saved.handle.result_id == result_id:
            return saved
    raise ApiError(404, "not_found", "Query result not found.")


@router.get("/{run_id}/evidence/{result_id}/chart", responses=SESSION_ERRORS)
def get_chart(run_id: UUID, result_id: UUID, request: Request, response: Response) -> ChartOutput:
    services, grant = resolve_owner(request)
    _, records = services.events.snapshot(run_id, session_id=grant.owner_id)
    saved = owned_result(records, result_id)
    units: dict[int, Unit] = {}
    final = records[-1].event
    if isinstance(final, Finished) and final.report is not None:
        for finding in final.report.findings:
            if (
                finding.result_id == result_id
                and finding.dataset_version == saved.handle.dataset_version
                and finding.column is not None
                and finding.unit is not None
            ):
                units[finding.column] = finding.unit
    response.headers["Cache-Control"] = "no-store"
    return select_chart(saved, units)


@router.post(
    "/{run_id}/clarification",
    responses=SESSION_ERRORS,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": ClarificationReply.model_json_schema()}},
        },
    },
)
async def answer_clarification(
    run_id: UUID, request: Request, response: Response
) -> InvestigationResponse:
    services, grant = resolve_owner(request)
    run = read_owned(services, run_id, grant.owner_id)
    if run.status != "awaiting_clarification":
        raise ApiError(409, "investigation_state", "No clarification is pending.")
    raw = await read_body(request)
    try:
        reply = ClarificationReply.model_validate_json(raw)
    except ValueError:
        raise ApiError(
            422, "validation_error", "Provide a nonempty clarification answer."
        ) from None
    imported = services.datasets.get_import(run.dataset_id, session_id=grant.owner_id)
    if imported is None:
        raise ApiError(404, "not_found", "Dataset not found.")
    if run_id in services.active_runs:
        raise ApiError(409, "investigation_state", "The investigation is already running.")
    if not services.live_investigations.acquire(blocking=False):
        raise ApiError(429, "investigations_busy", "Two live investigations are already running.")
    try:
        work = services.investigation_agent().resume(
            run_id,
            session_id=grant.owner_id,
            model=services.model_session(),
            answer=reply.answer,
            model_name=services.settings.model_name,
            disclosure=AggregateDisclosure(
                frozenset(column.safe_name for column in imported.columns),
                imported.sha256,
            ),
        )
    except BaseException:
        services.live_investigations.release()
        raise
    return await dispatch(
        services,
        run_id,
        grant.owner_id,
        work,
        response,
        request.headers.get("prefer") == "respond-async",
    )


@router.post("/{run_id}/cancel", responses=SESSION_ERRORS)
async def cancel_investigation(
    run_id: UUID, request: Request, response: Response
) -> InvestigationResponse:
    services, grant = resolve_owner(request)
    # Let a just-scheduled task enter its cancellation handler before cancelling it.
    await asyncio.sleep(0)
    run = read_owned(services, run_id, grant.owner_id)
    task = services.active_runs.get(run_id)
    if task is not None:
        if not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    elif run.status == "awaiting_clarification":
        services.events.cancel_pending(run_id, session_id=grant.owner_id)
    elif run.status != InvestigationStatus.CANCELLED:
        raise ApiError(409, "investigation_state", "This investigation cannot be cancelled.")
    response.headers["Cache-Control"] = "no-store"
    return read_owned(services, run_id, grant.owner_id)

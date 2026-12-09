from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import StrictBool

from app.errors import ApiError
from app.ingestion.routes import SESSION_ERRORS, resolve_owner
from app.model_tools.contracts import Contract
from app.model_tools.disclosure import AggregateDisclosure
from app.model_tools.events import (
    AwaitingClarification,
    ClarificationText,
    RecordedEvent,
    ToolSucceeded,
)
from app.models import InvestigationStatus, Question
from app.query_worker import ExecutionReceipt
from app.repositories import MetadataNotFoundError
from app.services import Services

router = APIRouter(prefix="/api/investigations", tags=["investigations"])


class CreateInvestigation(Contract):
    dataset_id: UUID
    question: Question
    share_with_model: StrictBool


class InvestigationResponse(Contract):
    id: UUID
    dataset_id: UUID
    status: InvestigationStatus | Literal["awaiting_clarification"]
    events: list[RecordedEvent]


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
    return InvestigationResponse(
        id=run.id,
        dataset_id=run.dataset_id,
        status="awaiting_clarification" if waiting else run.status,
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
    if not body.share_with_model:
        raise ApiError(
            422, "model_sharing_required", "Confirm model sharing to start a live investigation."
        )
    if not services.live_investigations.acquire(blocking=False):
        raise ApiError(429, "investigations_busy", "Two live investigations are already running.")
    try:
        model = services.model_session()
        try:
            run = services.investigations.create(
                session_id=grant.owner_id, dataset_id=body.dataset_id, question=body.question
            )
        except MetadataNotFoundError:
            raise ApiError(404, "not_found", "Dataset not found.") from None
        disclosure = AggregateDisclosure(
            frozenset(column.safe_name for column in imported.columns),
            imported.sha256,
        )
        await services.investigation_agent().run(
            run.id,
            session_id=grant.owner_id,
            model=model,
            disclosure=disclosure,
            model_name=services.settings.model_name,
        )
        result = read_owned(services, run.id, grant.owner_id)
        response.headers.update(
            {"Cache-Control": "no-store", "Location": f"/api/investigations/{run.id}"}
        )
        return result
    finally:
        services.live_investigations.release()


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
    for record in records:
        event = record.event
        if not isinstance(event, ToolSucceeded) or event.local_result is None:
            continue
        saved = event.local_result
        if saved.handle.result_id == result_id:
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
    raise ApiError(404, "not_found", "Query result not found.")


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
    if not services.live_investigations.acquire(blocking=False):
        raise ApiError(429, "investigations_busy", "Two live investigations are already running.")
    try:
        await services.investigation_agent().resume(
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
        result = read_owned(services, run_id, grant.owner_id)
        response.headers["Cache-Control"] = "no-store"
        return result
    finally:
        services.live_investigations.release()

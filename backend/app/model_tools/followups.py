"""Bounded, validated context from a parent investigation's cited queries."""

from collections.abc import Mapping
from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.errors import ApiError
from app.model_tools.contracts import Contract
from app.model_tools.grounding import GroundedReport
from app.model_tools.tools import SavedResult
from worker.policy import Expression, PolicyDenied, Scalar, parse_select

MAX_FOLLOWUP_TURN = 8
MAX_SCOPE_QUERIES = 3
MAX_FACTS = 6
MAX_SCOPE_BYTES = 5120


class DateBound(Contract):
    column: str
    operator: Literal["=", ">", ">=", "<", "<="]
    value: str


class PriorMeasure(Contract):
    expression: str
    parameters: tuple[Scalar, ...]
    unit: str


class PriorScope(Contract):
    measures: tuple[PriorMeasure, ...]
    groups: tuple[str, ...]
    where: str | None
    filter_parameters: tuple[Scalar, ...]
    date_bounds: tuple[DateBound, ...]
    requested_limit: int | None


class PriorFact(Contract):
    scope_index: int = Field(ge=0, lt=MAX_SCOPE_QUERIES)
    measure: str
    value: str
    unit: str


class AnalysisContext(Contract):
    scopes: tuple[PriorScope, ...] = Field(min_length=1, max_length=MAX_SCOPE_QUERIES)
    scalar_facts: tuple[PriorFact, ...] = Field(default=(), max_length=MAX_FACTS)
    omitted_scopes: bool = False


class FollowUp(Contract):
    parent_id: UUID
    root_id: UUID
    turn: int = Field(ge=2, le=MAX_FOLLOWUP_TURN)
    dataset_version: UUID
    analysis: AnalysisContext


def date_bounds(predicate: Expression, dates: frozenset[str]) -> tuple[DateBound, ...]:
    if predicate.kind != "binary":
        return ()
    left, right = predicate.children
    if predicate.value == "AND":
        return date_bounds(left, dates) + date_bounds(right, dates)
    operator = predicate.value
    if operator not in ("=", ">", ">=", "<", "<="):
        return ()
    if left.kind == "literal":
        left, right = right, left
        operator = {"=": "=", ">": "<", ">=": "<=", "<": ">", "<=": ">="}[operator]
    if left.kind == "cast" and left.value == "DATE":
        left = left.children[0]
        date_column = left.kind == "column"
    else:
        date_column = left.kind == "column" and left.value in dates
    if right.kind == "cast" and right.value == "DATE":
        right = right.children[0]
    if not date_column or right.kind != "literal" or not isinstance(right.value, str):
        return ()
    try:
        value = date.fromisoformat(right.value)
    except ValueError:
        return ()
    if value.isoformat() != right.value:
        return ()
    return (
        DateBound.model_validate(
            {"column": left.value, "operator": operator, "value": right.value}
        ),
    )


def summarize(
    report: GroundedReport,
    results: Mapping[UUID, SavedResult],
    *,
    dataset_version: UUID,
    columns: frozenset[str],
    date_columns: frozenset[str],
) -> AnalysisContext:
    scopes: list[PriorScope] = []
    facts: list[PriorFact] = []
    omitted = False
    for result_id in dict.fromkeys(item.result_id for item in report.findings):
        saved = results.get(result_id)
        findings = [item for item in report.findings if item.result_id == result_id]
        if (
            saved is None
            or saved.handle.dataset_version != dataset_version
            or any(finding.dataset_version != dataset_version for finding in findings)
        ):
            raise ApiError(
                409, "dataset_version_changed", "Start a new investigation on this version."
            )
        if len(scopes) == MAX_SCOPE_QUERIES or saved.result.truncated:
            omitted = True
            continue
        try:
            query = parse_select(saved.sql, set(columns))
        except PolicyDenied:
            omitted = True
            continue
        receipt = saved.result.execution
        if receipt is not None and query.compile() != (receipt.statement, receipt.parameters):
            omitted = True
            continue
        measures: list[PriorMeasure] = []
        for col in dict.fromkeys(item.column for item in findings if item.column is not None):
            if not 0 <= col < len(query.projections):
                raise ApiError(409, "followup_context", "Prior evidence cannot be summarized.")
            expression, _ = query.projections[col]
            values: list[Scalar] = []
            rendered = expression.render(values)
            unit = next(item.unit for item in findings if item.column == col) or "unspecified"
            measures.append(PriorMeasure(expression=rendered, parameters=tuple(values), unit=unit))
        parameters: list[Scalar] = []
        where = query.predicate.render(parameters) if query.predicate is not None else None
        scope = PriorScope(
            measures=tuple(measures),
            groups=query.groups,
            where=where,
            filter_parameters=tuple(parameters),
            date_bounds=date_bounds(query.predicate, date_columns) if query.predicate else (),
            requested_limit=query.limit,
        )
        scope_facts = [
            PriorFact(
                scope_index=len(scopes), measure=item.measure, value=item.value, unit=item.unit
            )
            for item in findings
            if not query.groups
            and item.measure is not None
            and item.value is not None
            and item.unit is not None
        ][: MAX_FACTS - len(facts)]
        candidate = AnalysisContext(
            scopes=(*scopes, scope),
            scalar_facts=(*facts, *scope_facts),
            omitted_scopes=True,
        )
        if len(candidate.model_dump_json().encode("utf-8")) > MAX_SCOPE_BYTES:
            omitted = True
            continue
        scopes.append(scope)
        facts.extend(scope_facts)
    if not scopes:
        raise ApiError(409, "followup_context", "The prior findings have no reusable query scope.")
    return AnalysisContext(scopes=tuple(scopes), scalar_facts=tuple(facts), omitted_scopes=omitted)

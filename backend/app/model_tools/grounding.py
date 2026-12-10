"""Resolve provider-selected cells to server-owned, descriptive findings."""

from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.errors import ApiError
from app.model_tools.contracts import Contract, FindingDraft
from app.model_tools.disclosure import (
    AGGREGATES,
    SALES_FIXTURE,
    AggregateDisclosure,
    AggregateObservation,
)
from app.model_tools.tools import SavedResult
from worker.policy import Expression, Select, parse_select

Unit = Literal["rows", "non-null values", "USD", "unspecified"]
Limit = Literal["non_causal", "results_omitted", "query_limit", "null_value", "unit_unspecified"]


class GroupLabel(Contract):
    column: str
    label: str | None


class Finding(Contract):
    result_id: UUID
    dataset_version: UUID
    row: int | None
    column: int | None
    measure: str | None
    value: str | None
    unit: Unit | None
    groups: tuple[GroupLabel, ...] = ()
    filtered: bool
    limitations: tuple[Limit, ...]


class GroundedReport(Contract):
    findings: Annotated[tuple[Finding, ...], Field(min_length=1, max_length=12)]
    limitations: tuple[Limit, ...]

    def render(self) -> str:
        lines = []
        for finding in self.findings:
            if finding.row is None:
                lines.append("The query returned no matching rows.")
            elif finding.value is None:
                lines.append("The query did not return a numeric value for this measure.")
            elif finding.unit == "unspecified":
                lines.append(f"Verified value: {finding.value} (unit unspecified).")
            else:
                lines.append(f"Verified value: {finding.value} {finding.unit}.")
        return (
            "\n".join(lines) + "\nThese results describe the data; they do not establish causation."
        )


def is_cast(expression: Expression, column: str, target: str) -> bool:
    return expression == Expression("cast", target, (Expression("column", column),))


def unit_for(expression: Expression, source_sha256: str) -> Unit:
    if expression.value == "COUNT":
        return "rows" if expression.children[0].kind == "star" else "non-null values"
    if source_sha256 == SALES_FIXTURE:
        measure = expression.children[0]
        if measure.kind == "binary" and measure.value == "*":
            left, right = measure.children
            if (is_cast(left, "quantity", "BIGINT") and is_cast(right, "unit_price", "MONEY")) or (
                is_cast(right, "quantity", "BIGINT") and is_cast(left, "unit_price", "MONEY")
            ):
                return "USD"
    return "unspecified"


@dataclass(frozen=True)
class EligibleEvidence:
    saved: SavedResult
    query: Select
    observation: AggregateObservation | None


def eligible(saved: SavedResult, disclosure: AggregateDisclosure) -> EligibleEvidence | None:
    if saved.result.truncated:
        return None
    observation = disclosure.summarize(saved) if saved.result.rows else None
    if saved.result.rows and observation is None:
        return None
    query = parse_select(saved.sql, set(disclosure.columns))
    return EligibleEvidence(saved, query, observation)


def invalid_reference() -> ApiError:
    return ApiError(
        422, "invalid_evidence", "Select distinct cells from executed, visible evidence."
    )


def ground(
    draft: FindingDraft,
    visible: dict[UUID, EligibleEvidence],
    *,
    source_sha256: str,
    truncated_results: bool,
) -> GroundedReport:
    findings: list[Finding] = []
    visited: set[tuple[UUID, int | None, int | None]] = set()
    for reference in draft.references:
        identity = (reference.result_id, reference.row, reference.column)
        selected = visible.get(reference.result_id)
        if identity in visited or selected is None:
            raise invalid_reference()
        visited.add(identity)
        saved, query = selected.saved, selected.query
        limits: list[Limit] = ["query_limit"] if query.limit is not None else []
        groups: tuple[GroupLabel, ...] = ()
        row_index, column_index = reference.row, reference.column
        value: str | None = None
        measure: str | None = None
        unit: Unit | None = None
        if row_index is None and column_index is None and not saved.result.rows:
            pass
        elif (
            row_index is not None
            and column_index is not None
            and row_index < len(saved.result.rows)
            and column_index < len(query.projections)
        ):
            expression, alias = query.projections[column_index]
            row = saved.result.rows[row_index]
            if expression.kind != "call" or expression.value not in AGGREGATES:
                raise invalid_reference()
            if column_index >= len(row):
                raise invalid_reference()
            labels = [
                (index, str(projected.value))
                for index, (projected, _) in enumerate(query.projections)
                if projected.kind == "column" and projected.value in query.groups
            ]
            if set(query.groups) != {name for _, name in labels}:
                raise invalid_reference()
            groups = tuple(
                GroupLabel(column=name, label=str(row[index]) if row[index] is not None else None)
                for index, name in labels
            )
            cell = row[column_index]
            value = str(cell) if cell is not None else None
            measure = alias or str(expression.value).lower()
            unit = unit_for(expression, source_sha256)
            if value is None:
                limits.append("null_value")
            if unit == "unspecified":
                limits.append("unit_unspecified")
        else:
            raise invalid_reference()
        findings.append(
            Finding(
                result_id=reference.result_id,
                dataset_version=saved.handle.dataset_version,
                row=row_index,
                column=column_index,
                measure=measure,
                value=value,
                unit=unit,
                groups=groups,
                filtered=query.predicate is not None,
                limitations=tuple(limits),
            )
        )
    report_limits: list[Limit] = ["non_causal"]
    if truncated_results:
        report_limits.append("results_omitted")
    return GroundedReport(findings=tuple(findings), limitations=tuple(report_limits))

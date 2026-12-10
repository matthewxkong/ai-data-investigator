"""Construct bounded provider observations from executed, policy-approved results."""

import re
from dataclasses import dataclass

from app.model_tools.contracts import Contract
from app.model_tools.tools import QueryHandle, SavedResult
from worker.policy import PolicyDenied, parse_select

SALES_FIXTURE = "e4beb10ca4c8156a661804aa9bf6eac588a0fc7e51e3248a0ff3cff5f8b1c0fb"
FIXTURE_METRICS = {
    SALES_FIXTURE: (
        "Synthetic sales. Each row is an order. Revenue in USD is quantity times unit_price; "
        "cast quantity to BIGINT and unit_price to DECIMAL(18,2). Region is a public fixture label."
    ),
    "f4a108b620dd37db44558aa639c8bd084cf47db9a13297a4e248c6e102883d1a": (
        "Synthetic tickets. Each row is a ticket. Unresolved means status is not 'resolved'. "
        "Priority is a public fixture label."
    ),
}
AGGREGATES = {"COUNT", "SUM", "AVG"}
DECIMAL_TEXT = re.compile(r"-?[0-9]{1,40}(?:\.[0-9]{1,40})?")


class AggregateObservation(Contract):
    handle: QueryHandle
    columns: list[str]
    rows: list[list[str | int | float | None]]


@dataclass(frozen=True)
class AggregateDisclosure:
    columns: frozenset[str]
    source_sha256: str

    @property
    def metric_context(self) -> str:
        return FIXTURE_METRICS.get(self.source_sha256, "")

    def summarize(self, saved: SavedResult) -> AggregateObservation | None:
        try:
            query = parse_select(saved.sql, set(self.columns))
        except PolicyDenied:
            return None
        result = saved.result
        if result.truncated or not 1 <= len(result.rows) <= 10 or len(query.projections) > 6:
            return None
        if query.groups and not self.metric_context:
            return None
        if not query.groups and len(result.rows) != 1:
            return None
        labels = []
        for expression, _ in query.projections:
            label = expression.kind == "column" and expression.value in query.groups
            aggregate = expression.kind == "call" and expression.value in AGGREGATES
            if not (label or aggregate):
                return None
            labels.append(label)
        if all(labels) or len(result.columns) != len(labels):
            return None
        rows: list[list[str | int | float | None]] = []
        for row in result.rows:
            if len(row) != len(labels):
                return None
            converted: list[str | int | float | None] = []
            for value, label in zip(row, labels, strict=True):
                if value is None:
                    converted.append(None)
                elif label:
                    if not isinstance(value, str) or len(value) > 48:
                        return None
                    converted.append(value)
                elif type(value) in (int, float):
                    assert isinstance(value, (int, float))
                    converted.append(value)
                elif isinstance(value, str) and DECIMAL_TEXT.fullmatch(value):
                    converted.append(value)
                else:
                    return None
            rows.append(converted)
        return AggregateObservation(
            handle=saved.handle,
            columns=[
                alias or str(expression.value).lower() for expression, alias in query.projections
            ],
            rows=rows,
        )

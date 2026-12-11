"""Chart contracts and a deterministic selector over saved evidence."""

import math
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.model_tools.contracts import Contract
from app.model_tools.grounding import Unit
from app.model_tools.tools import SavedResult
from worker.result_types import ColumnKind

MAX_POINTS = 40
MAX_LABEL = 64
MAX_SAFE_INTEGER = 2**53 - 1
Number = int | Annotated[float, Field(allow_inf_nan=False)]
TableCell = str | int | float | bool | None
Reason = Literal[
    "empty_result",
    "truncated_result",
    "point_limit",
    "column_count",
    "unsuitable_axes",
    "invalid_values",
    "duplicate_x",
    "insufficient_points",
]


class Source(Contract):
    result_id: UUID
    dataset_version: UUID
    result_truncated: bool
    requested_limit: int | None


class Axis(Contract):
    column: int = Field(ge=0, lt=12)
    label: str = Field(min_length=1, max_length=MAX_LABEL)


class CategoryAxis(Axis):
    scale: Literal["category"] = "category"


class DateAxis(Axis):
    scale: Literal["date"] = "date"


class NumericAxis(Axis):
    scale: Literal["linear"] = "linear"
    unit: Unit


class Point(Contract):
    source_row: int = Field(ge=0, lt=50)
    y: Number


class LabelPoint(Point):
    x: str = Field(min_length=1, max_length=MAX_LABEL)


class NumericPoint(Point):
    x: Number


class Output(Contract):
    schema_version: Literal[1] = 1
    source: Source


class Bar(Output):
    kind: Literal["bar"] = "bar"
    x: CategoryAxis
    y: NumericAxis
    zero_baseline: Literal[True] = True
    points: tuple[LabelPoint, ...] = Field(min_length=1, max_length=MAX_POINTS)


class Line(Output):
    kind: Literal["line"] = "line"
    x: DateAxis
    y: NumericAxis
    points: tuple[LabelPoint, ...] = Field(min_length=2, max_length=MAX_POINTS)


class Scatter(Output):
    kind: Literal["scatter"] = "scatter"
    x: NumericAxis
    y: NumericAxis
    points: tuple[NumericPoint, ...] = Field(min_length=2, max_length=MAX_POINTS)


class Table(Output):
    kind: Literal["table"] = "table"
    reason: Reason
    columns: list[str]
    rows: list[list[TableCell]] = Field(max_length=10)
    returned_rows: int
    preview_truncated: bool


ChartOutput = Annotated[Bar | Line | Scatter | Table, Field(discriminator="kind")]


def label(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_LABEL:
        return None
    if any(char in "<>" or unicodedata.category(char).startswith("C") for char in value):
        return None
    return value


def iso_day(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.isoformat() == value else None


def number(value: object, kind: ColumnKind) -> int | float | None:
    if kind == "number" and type(value) is int:
        return value if abs(value) <= MAX_SAFE_INTEGER else None
    if kind == "number" and type(value) is float:
        return value if math.isfinite(value) and abs(value) <= MAX_SAFE_INTEGER else None
    if kind != "decimal" or not isinstance(value, str):
        return None
    try:
        exact = Decimal(value)
        converted = float(exact)
    except (InvalidOperation, OverflowError, ValueError):
        return None
    if (
        not math.isfinite(converted)
        or abs(converted) > MAX_SAFE_INTEGER
        or Decimal(str(converted)) != exact
    ):
        return None
    return converted


def legacy_kind(values: list[object]) -> ColumnKind:
    if all(type(value) in (int, float) for value in values):
        return "number"
    if all(isinstance(value, str) for value in values):
        return "text"
    return "other"


def select_chart(saved: SavedResult, units: dict[int, Unit]) -> ChartOutput:
    result = saved.result
    source = Source(
        result_id=saved.handle.result_id,
        dataset_version=saved.handle.dataset_version,
        result_truncated=result.truncated,
        requested_limit=result.execution.requested_limit if result.execution is not None else None,
    )

    def table(reason: Reason) -> Table:
        return Table(
            source=source,
            reason=reason,
            columns=result.columns,
            rows=result.rows[:10],
            returned_rows=len(result.rows),
            preview_truncated=len(result.rows) > 10,
        )

    if result.truncated:
        return table("truncated_result")
    if not result.rows:
        return table("empty_result")
    if len(result.rows) > MAX_POINTS:
        return table("point_limit")
    if len(result.columns) != 2 or any(len(row) != 2 for row in result.rows):
        return table("column_count")
    names = [label(name) for name in result.columns]
    if (
        names[0] is None
        or names[1] is None
        or names[0].strip().casefold() == names[1].strip().casefold()
    ):
        return table("invalid_values")
    kinds = result.column_types or [
        legacy_kind([row[index] for row in result.rows]) for index in range(2)
    ]
    numeric = {"number", "decimal"}
    if kinds[0] in numeric and kinds[1] not in numeric:
        x_index, y_index = 1, 0
    else:
        x_index, y_index = 0, 1
    x_name, y_name = names[x_index], names[y_index]
    assert x_name is not None and y_name is not None
    x_kind, y_kind = kinds[x_index], kinds[y_index]
    if y_kind not in numeric or x_kind not in numeric | {"text", "date"}:
        return table("unsuitable_axes")
    if len(result.rows) < 2 and x_kind != "text":
        return table("insufficient_points")
    y_axis = NumericAxis(column=y_index, label=y_name, unit=units.get(y_index, "unspecified"))
    values = [number(row[y_index], y_kind) for row in result.rows]
    if x_kind in numeric:
        numeric_points = []
        for index, (row, value) in enumerate(zip(result.rows, values, strict=True)):
            x_value = number(row[x_index], x_kind)
            if value is None or x_value is None:
                return table("invalid_values")
            numeric_points.append(NumericPoint(source_row=index, x=x_value, y=value))
        return Scatter(
            source=source,
            x=NumericAxis(
                column=x_index,
                label=x_name,
                unit=units.get(x_index, "unspecified"),
            ),
            y=y_axis,
            points=tuple(numeric_points),
        )
    points = []
    used: set[str] = set()
    for index, (row, value) in enumerate(zip(result.rows, values, strict=True)):
        display = iso_day(row[x_index]) if x_kind == "date" else label(row[x_index])
        if display is None or value is None:
            return table("invalid_values")
        key = display.strip().casefold()
        if key in used:
            return table("duplicate_x")
        used.add(key)
        points.append(LabelPoint(source_row=index, x=display, y=value))
    if x_kind == "date":
        return Line(
            source=source,
            x=DateAxis(column=x_index, label=x_name),
            y=y_axis,
            points=tuple(sorted(points, key=lambda point: point.x)),
        )
    return Bar(
        source=source, x=CategoryAxis(column=x_index, label=x_name), y=y_axis, points=tuple(points)
    )

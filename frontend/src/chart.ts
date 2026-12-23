import { record, request } from "./api";
import type { Result } from "./evidence";

const fallbacks = {
  empty_result: "The query returned no rows.",
  truncated_result: "The saved result is incomplete.",
  point_limit: "Charts support up to 40 points.",
  column_count: "Charts require exactly two columns.",
  unsuitable_axes: "These columns do not form supported chart axes.",
  invalid_values: "Some labels or numbers cannot be plotted accurately.",
  duplicate_x: "The result contains repeated categories or dates.",
  insufficient_points: "This chart requires at least two points.",
};

type Axis = {
  column: number;
  label: string;
  scale: "linear" | "category" | "date";
  unit?: string;
};
type Point = { x: string | number; y: number; source_row: number };
export type Chart = {
  kind: "bar" | "line" | "scatter";
  x: Axis;
  y: Axis;
  points: Point[];
};
export type ChartResponse = Chart | { kind: "table"; message: string };

function invalid(): never {
  throw new Error("The chart does not match the saved result.");
}

function label(value: unknown): value is string {
  return (
    typeof value === "string" &&
    !!value.trim() &&
    [...value].length <= 64 &&
    !/[<>\p{C}]/u.test(value)
  );
}

function axis(value: unknown, scale: Axis["scale"], result: Result): Axis {
  if (
    !record(value) ||
    (value.column !== 0 && value.column !== 1) ||
    value.scale !== scale ||
    !label(value.label) ||
    value.label !== result.columns[value.column]
  )
    invalid();
  const base = { column: value.column, label: value.label, scale };
  if (scale !== "linear") return base;
  if (
    typeof value.unit !== "string" ||
    !["rows", "non-null values", "USD", "unspecified"].includes(value.unit)
  )
    invalid();
  return { ...base, unit: value.unit };
}

function numberMatches(point: unknown, cell: unknown): point is number {
  return (
    typeof point === "number" &&
    Math.abs(point) <= Number.MAX_SAFE_INTEGER &&
    (point === cell ||
      (typeof cell === "string" &&
        /^-?\d+(?:\.\d+)?$/.test(cell) &&
        Number(cell) === point))
  );
}

export function parseChart(value: unknown, result: Result): ChartResponse {
  if (!record(value) || value.schema_version !== 1 || !record(value.source))
    invalid();
  const { source, kind, points } = value;
  if (
    source.result_id !== result.id ||
    source.dataset_version !== result.version ||
    source.result_truncated !== result.truncated ||
    source.requested_limit !== (result.execution?.requested_limit ?? null)
  )
    invalid();
  if (kind === "table") {
    if (
      typeof value.reason !== "string" ||
      !Object.hasOwn(fallbacks, value.reason)
    )
      invalid();
    return { kind, message: fallbacks[value.reason as keyof typeof fallbacks] };
  }
  if (kind !== "bar" && kind !== "line" && kind !== "scatter") invalid();
  if (
    result.truncated ||
    result.columns.length !== 2 ||
    !Array.isArray(points) ||
    points.length !== result.rows.length ||
    points.length > 40 ||
    points.length < (kind === "bar" ? 1 : 2) ||
    (kind === "bar" && value.zero_baseline !== true)
  )
    invalid();
  const x = axis(
    value.x,
    kind === "bar" ? "category" : kind === "line" ? "date" : "linear",
    result,
  );
  const y = axis(value.y, "linear", result);
  if (x.column === y.column) invalid();
  const seen = new Set<number>();
  const categories = new Set<string>();
  let previous = "";
  const verified: Point[] = points.map((point: unknown) => {
    if (
      !record(point) ||
      typeof point.source_row !== "number" ||
      !Number.isInteger(point.source_row) ||
      seen.has(point.source_row)
    )
      invalid();
    const row = result.rows[point.source_row];
    if (!row || !numberMatches(point.y, row[y.column])) invalid();
    seen.add(point.source_row);
    const horizontal = point.x;
    if (kind === "scatter") {
      if (!numberMatches(horizontal, row[x.column])) invalid();
    } else {
      if (!label(horizontal) || horizontal !== row[x.column]) invalid();
      const key = horizontal.trim().toLowerCase();
      if (categories.has(key)) invalid();
      categories.add(key);
      if (kind === "line") {
        if (
          !/^\d{4}-\d{2}-\d{2}$/.test(horizontal) ||
          horizontal <= previous ||
          !Number.isFinite(Date.parse(horizontal)) ||
          new Date(horizontal).toISOString().slice(0, 10) !== horizontal
        )
          invalid();
        previous = horizontal;
      }
    }
    return { x: horizontal, y: point.y, source_row: point.source_row };
  });
  return { kind, x, y, points: verified };
}

export async function readChart(
  runId: string,
  result: Result,
  signal: AbortSignal,
) {
  const path =
    "/investigations/" +
    encodeURIComponent(runId) +
    "/evidence/" +
    encodeURIComponent(result.id) +
    "/chart";
  return parseChart(await request(path, signal), result);
}

export function axisTitle(axis: Axis) {
  return axis.unit
    ? axis.label +
        " (" +
        (axis.unit === "unspecified" ? "unit unspecified" : axis.unit) +
        ")"
    : axis.label;
}

export function plotData(chart: Chart) {
  const bar = chart.kind === "bar";
  return {
    type: bar ? "bar" : "scatter",
    ...(bar
      ? {}
      : { mode: chart.kind === "line" ? "lines+markers" : "markers" }),
    x: chart.points.map((p) => p.x),
    y: chart.points.map((p) => p.y),
    customdata: chart.points.map((p) => p.source_row + 1),
    hovertemplate: "%{x} · %{y}<br>Saved row %{customdata}<extra></extra>",
    marker: { color: "#087763", size: 9 },
    line: { color: "#087763", width: 3 },
  };
}

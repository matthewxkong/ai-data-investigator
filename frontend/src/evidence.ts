import { record } from "./api";

type Cell = string | boolean | number | null;
type Receipt = {
  statement: string;
  parameters: Cell[];
  where: string | null;
  where_parameter_count: number;
  requested_limit: number | null;
};
export type Result = {
  id: string;
  version: string;
  proposal: string;
  execution: Receipt | null;
  columns: string[];
  rows: Cell[][];
  truncated: boolean;
};

export type Citation = {
  result: Result;
  metricContext: string;
  row: number | null;
  column: number | null;
  measure: string | null;
  unit: string | null;
  value: string | null;
  filtered: boolean;
  groups: { column: string; label: string | null }[];
  limitations: string[];
};

function cell(value: unknown): value is Cell {
  return (
    value === null ||
    typeof value === "string" ||
    typeof value === "boolean" ||
    (typeof value === "number" &&
      Number.isFinite(value) &&
      Math.abs(value) <= Number.MAX_SAFE_INTEGER)
  );
}

function index(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function nullableText(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function strings(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function receipt(value: unknown): value is Receipt {
  return (
    record(value) &&
    typeof value.statement === "string" &&
    !!value.statement.trim() &&
    Array.isArray(value.parameters) &&
    value.parameters.every(cell) &&
    nullableText(value.where) &&
    index(value.where_parameter_count) &&
    value.where_parameter_count <= value.parameters.length &&
    (value.requested_limit === null || index(value.requested_limit))
  );
}

export function savedResult(
  event: Record<string, unknown>,
): Result | undefined {
  const saved = event.local_result;
  if (
    !record(saved) ||
    !record(saved.handle) ||
    !record(saved.result) ||
    !record(event.output)
  )
    return;
  const { handle, result, sql } = saved;
  const { columns, rows, execution, truncated } = result;
  const output = event.output;
  if (
    output.tool !== "run_sql" ||
    handle.tool !== "run_sql" ||
    typeof handle.result_id !== "string" ||
    !handle.result_id ||
    typeof handle.dataset_version !== "string" ||
    !handle.dataset_version ||
    output.result_id !== handle.result_id ||
    output.dataset_version !== handle.dataset_version ||
    typeof sql !== "string" ||
    !sql.trim() ||
    !strings(columns) ||
    !columns.length ||
    columns.length > 12 ||
    !Array.isArray(rows) ||
    rows.length > 50 ||
    !rows.every(
      (row) =>
        Array.isArray(row) && row.length === columns.length && row.every(cell),
    ) ||
    typeof truncated !== "boolean" ||
    (execution != null && !receipt(execution))
  )
    return;
  for (const descriptor of [handle, output]) {
    if (
      descriptor.returned_rows !== rows.length ||
      descriptor.column_count !== columns.length ||
      descriptor.truncated !== truncated
    )
      return;
  }
  return {
    id: handle.result_id,
    version: handle.dataset_version,
    proposal: sql,
    execution: execution ?? null,
    columns,
    rows,
    truncated,
  };
}

function group(value: unknown): value is Citation["groups"][number] {
  return (
    record(value) &&
    typeof value.column === "string" &&
    nullableText(value.label)
  );
}

function matches(value: string | null, actual: Cell) {
  if (typeof actual === "number")
    return value !== null && !!value.trim() && Number(value) === actual;
  return actual === value;
}

export function citations(
  event: Record<string, unknown>,
  results: Map<string, Result>,
): (Citation | null)[] {
  const { report, evidence } = event;
  if (
    !record(report) ||
    !Array.isArray(report.findings) ||
    !strings(report.limitations) ||
    !strings(evidence)
  )
    return [];
  const limits = report.limitations;
  return report.findings.map((finding: unknown) => {
    if (
      !record(finding) ||
      typeof finding.result_id !== "string" ||
      !evidence.includes(finding.result_id)
    )
      return null;
    const result = results.get(finding.result_id);
    if (!result || finding.dataset_version !== result.version) return null;
    const { row, column, measure, unit, value, groups, filtered, limitations } =
      finding;
    if (
      !nullableText(measure) ||
      !nullableText(unit) ||
      !nullableText(value) ||
      !Array.isArray(groups) ||
      !groups.every(group) ||
      typeof filtered !== "boolean" ||
      !strings(limitations)
    )
      return null;
    if (row === null && column === null) {
      if (result.rows.length || value !== null || result.truncated) return null;
    } else if (
      !index(row) ||
      !index(column) ||
      row >= result.rows.length ||
      column >= result.columns.length ||
      !matches(value, result.rows[row][column])
    )
      return null;
    return {
      result,
      metricContext:
        typeof event.metric_context === "string" ? event.metric_context : "",
      row,
      column,
      measure,
      unit,
      value,
      groups,
      filtered,
      limitations: [...new Set([...limits, ...limitations])],
    };
  });
}

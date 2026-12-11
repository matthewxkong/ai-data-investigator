export type Dataset = {
  id: string;
  version: string;
  name: string;
  byte_count: number;
  row_count: number;
  created_at: string;
  sha256: string;
};

type Warning = { code: string; message: string };
export type SchemaColumn = {
  original_name: string;
  safe_name: string;
  effective_type: string;
  type_source: "inferred" | "override";
  warnings: Warning[];
};

export type ProfileColumn = {
  safe_name: string;
  null_count: number;
  distinct_count: number;
  warnings: string[];
};

export type Overview = {
  dataset: Dataset;
  schema: SchemaColumn[];
  profile: ProfileColumn[];
  warnings: string[];
  duplicates: number;
};

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string,
  ) {
    super(message);
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stringArray(value: unknown): value is string[] {
  return (
    Array.isArray(value) && value.every((item) => typeof item === "string")
  );
}

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function dataset(value: unknown): value is Dataset {
  return (
    record(value) &&
    typeof value.id === "string" &&
    typeof value.version === "string" &&
    typeof value.name === "string" &&
    count(value.byte_count) &&
    count(value.row_count) &&
    typeof value.sha256 === "string" &&
    typeof value.created_at === "string" &&
    Number.isFinite(Date.parse(value.created_at))
  );
}

function schemaColumn(value: unknown): value is SchemaColumn {
  return (
    record(value) &&
    typeof value.original_name === "string" &&
    typeof value.safe_name === "string" &&
    typeof value.effective_type === "string" &&
    (value.type_source === "inferred" || value.type_source === "override") &&
    Array.isArray(value.warnings) &&
    value.warnings.every(
      (item) =>
        record(item) &&
        typeof item.code === "string" &&
        typeof item.message === "string",
    )
  );
}

function profileColumn(value: unknown): value is ProfileColumn {
  return (
    record(value) &&
    typeof value.safe_name === "string" &&
    count(value.null_count) &&
    count(value.distinct_count) &&
    stringArray(value.warnings)
  );
}

function unexpected(): ApiError {
  return new ApiError(
    "The API returned an unexpected response.",
    0,
    "invalid_response",
  );
}

async function request(
  path: string,
  signal: AbortSignal,
  init?: RequestInit,
): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      credentials: "same-origin",
      signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    });
  } catch {
    throw new ApiError(
      "Could not reach the local API. Check that the backend is running, then retry.",
      0,
      "network_error",
    );
  }
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = record(body) && record(body.error) ? body.error : null;
    throw new ApiError(
      typeof error?.message === "string"
        ? error.message
        : "The local API request failed.",
      response.status,
      typeof error?.code === "string" ? error.code : "request_error",
    );
  }
  return body;
}

export async function checkApi(signal: AbortSignal): Promise<void> {
  const body = await request("/health", signal);
  if (
    !record(body) ||
    body.status !== "ok" ||
    body.service !== "ai-data-investigator"
  ) {
    throw unexpected();
  }
}

export async function latestDataset(
  signal: AbortSignal,
): Promise<Dataset | null> {
  let body: unknown;
  try {
    body = await request("/datasets?limit=1", signal);
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status === 401 &&
      error.code === "session_required"
    ) {
      return null;
    }
    throw error;
  }
  if (!record(body) || !Array.isArray(body.datasets)) throw unexpected();
  const first: unknown = body.datasets[0];
  if (first === undefined) return null;
  if (!dataset(first)) throw unexpected();
  return first;
}

export async function uploadSample(
  csv: string,
  signal: AbortSignal,
): Promise<Dataset> {
  const body = await request("/datasets", signal, {
    method: "POST",
    headers: { "Content-Type": "text/csv", "X-Filename": "sample-sales.csv" },
    body: csv,
  });
  if (!dataset(body)) throw unexpected();
  return body;
}

export async function inspectDataset(
  selected: Dataset,
  signal: AbortSignal,
): Promise<Overview> {
  const path = `/datasets/${encodeURIComponent(selected.id)}`;
  // Both endpoints scan the same local DuckDB artifact. Avoid overlapping scans.
  const schema = await request(`${path}/schema`, signal);
  const profile = await request(`${path}/profile`, signal);
  if (
    !record(schema) ||
    !record(profile) ||
    schema.dataset_id !== selected.id ||
    profile.dataset_id !== selected.id ||
    schema.dataset_version !== selected.version ||
    profile.dataset_version !== selected.version ||
    !count(schema.schema_revision) ||
    schema.schema_revision !== profile.schema_revision ||
    schema.rows_examined !== selected.row_count ||
    profile.row_count !== selected.row_count ||
    !count(profile.duplicate_row_count) ||
    !Array.isArray(schema.columns) ||
    !schema.columns.every(schemaColumn) ||
    !Array.isArray(profile.columns) ||
    !profile.columns.every(profileColumn) ||
    !stringArray(profile.warnings)
  ) {
    throw unexpected();
  }
  const fields = new Set(schema.columns.map((column) => column.safe_name));
  const rowCount = selected.row_count;
  if (
    fields.size !== schema.columns.length ||
    profile.columns.length !== fields.size ||
    new Set(profile.columns.map((column) => column.safe_name)).size !==
      fields.size ||
    profile.duplicate_row_count > rowCount ||
    !profile.columns.every(
      (column) =>
        fields.has(column.safe_name) &&
        column.null_count <= rowCount &&
        column.distinct_count <= rowCount - column.null_count,
    )
  )
    throw unexpected();
  return {
    dataset: selected,
    schema: schema.columns,
    profile: profile.columns,
    warnings: profile.warnings,
    duplicates: profile.duplicate_row_count,
  };
}

export type Dataset = {
  id: string;
  version: string;
  name: string;
  byte_count: number;
  row_count: number;
  created_at: string;
  sha256: string;
};

export type PreviewCell = { value: string | null; truncated: boolean };
type PreviewColumn = { original_name: string; safe_name: string };
export type PreviewPage = {
  columns: PreviewColumn[];
  rows: PreviewCell[][];
  offset: number;
  next_offset: number | null;
};

export const PREVIEW_PAGE_SIZE = 10;
const DATASET_LIST_PAGE_SIZE = 100;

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

export function record(value: unknown): value is Record<string, unknown> {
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

function responseError(status: number, body: unknown): ApiError {
  const error = record(body) && record(body.error) ? body.error : null;
  return new ApiError(
    typeof error?.message === "string"
      ? error.message
      : "The local API request failed.",
    status,
    typeof error?.code === "string" ? error.code : "request_error",
  );
}

function datasetPath(selected: Dataset) {
  return `/datasets/${encodeURIComponent(selected.id)}`;
}

export async function request(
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
  if (response.status === 204) return null;
  const body: unknown = path.startsWith("/investigations")
    ? await response
        .text()
        .then((text) => JSON.parse(text, preserveLargeNumber))
        .catch(() => null)
    : await response.json().catch(() => null);
  if (!response.ok) throw responseError(response.status, body);
  return body;
}

// Keep the original numeric token for evidence that would otherwise lose integer precision.
function preserveLargeNumber(
  _key: string,
  value: unknown,
  context?: { source?: string },
) {
  if (
    typeof value === "number" &&
    Math.abs(value) > Number.MAX_SAFE_INTEGER &&
    context?.source
  ) {
    return context.source;
  }
  return value;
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

export async function listDatasets(signal: AbortSignal): Promise<Dataset[]> {
  const datasets = new Map<string, Dataset>();
  let offset = 0;
  try {
    while (true) {
      signal.throwIfAborted();
      const body = await request(
        `/datasets?limit=${DATASET_LIST_PAGE_SIZE}&offset=${offset}`,
        signal,
      );
      if (
        !record(body) ||
        !Array.isArray(body.datasets) ||
        body.datasets.length > DATASET_LIST_PAGE_SIZE ||
        !body.datasets.every(dataset)
      ) {
        throw unexpected();
      }
      for (const entry of body.datasets) {
        if (!datasets.has(entry.id)) datasets.set(entry.id, entry);
      }
      if (body.next_offset === null) return [...datasets.values()];
      if (
        body.datasets.length !== DATASET_LIST_PAGE_SIZE ||
        body.next_offset !== offset + body.datasets.length
      )
        throw unexpected();
      offset = body.next_offset;
    }
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status === 401 &&
      error.code === "session_required"
    ) {
      return [];
    }
    throw error;
  }
}

export async function uploadCsv(
  csv: File,
  signal: AbortSignal,
  onProgress: (sent: number) => void,
): Promise<Dataset> {
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/datasets");
    request.responseType = "json";
    request.timeout = 180_000;
    request.setRequestHeader("Content-Type", "text/csv");
    request.setRequestHeader("X-Filename", encodeURIComponent(csv.name));

    const cancel = () => request.abort();
    const cleanup = () => signal.removeEventListener("abort", cancel);
    request.upload.addEventListener("progress", (event) =>
      onProgress(Math.min(event.loaded, csv.size)),
    );
    request.upload.addEventListener("load", () => onProgress(csv.size));
    request.addEventListener("load", () => {
      const body: unknown = request.response;
      if (request.status !== 201) reject(responseError(request.status, body));
      else if (dataset(body)) resolve(body);
      else reject(unexpected());
    });
    request.addEventListener("error", () =>
      reject(
        new ApiError(
          "The upload connection was interrupted. Refresh to check whether the import finished.",
          0,
          "network_error",
        ),
      ),
    );
    request.addEventListener("timeout", () =>
      reject(
        new ApiError(
          "The upload timed out. Refresh to check whether the import finished.",
          0,
          "upload_timeout",
        ),
      ),
    );
    request.addEventListener("abort", () => reject(signal.reason));
    request.addEventListener("loadend", cleanup);
    signal.addEventListener("abort", cancel, { once: true });
    try {
      request.send(csv);
    } catch (error) {
      cleanup();
      reject(error);
    }
  });
}

function previewColumn(value: unknown): value is PreviewColumn {
  return (
    record(value) &&
    typeof value.original_name === "string" &&
    typeof value.safe_name === "string"
  );
}

function previewCell(value: unknown): value is PreviewCell {
  return (
    record(value) &&
    (value.value === null || typeof value.value === "string") &&
    typeof value.truncated === "boolean" &&
    (value.value !== null || value.truncated === false)
  );
}

export async function previewDataset(
  selected: Dataset,
  offset: number,
  signal: AbortSignal,
): Promise<PreviewPage> {
  const body = await request(
    `${datasetPath(selected)}/preview?limit=${PREVIEW_PAGE_SIZE}&offset=${offset}`,
    signal,
  );
  if (
    !record(body) ||
    body.dataset_id !== selected.id ||
    body.dataset_version !== selected.version ||
    body.offset !== offset ||
    body.row_count !== selected.row_count ||
    !Array.isArray(body.columns) ||
    body.columns.length === 0 ||
    !body.columns.every(previewColumn) ||
    new Set(body.columns.map((column) => column.safe_name)).size !==
      body.columns.length ||
    !Array.isArray(body.rows) ||
    body.rows.length !==
      Math.min(PREVIEW_PAGE_SIZE, Math.max(0, selected.row_count - offset))
  ) {
    throw unexpected();
  }
  const { columns, rows } = body;
  if (
    !rows.every(
      (row: unknown) =>
        Array.isArray(row) &&
        row.length === columns.length &&
        row.every(previewCell),
    )
  ) {
    throw unexpected();
  }
  const nextOffset =
    offset + rows.length < selected.row_count ? offset + rows.length : null;
  if (body.next_offset !== nextOffset) throw unexpected();
  return { columns, rows, offset, next_offset: nextOffset };
}

export async function deleteDataset(
  selected: Dataset,
  signal: AbortSignal,
): Promise<void> {
  await request(datasetPath(selected), signal, { method: "DELETE" });
}

export async function inspectDataset(
  selected: Dataset,
  signal: AbortSignal,
): Promise<Overview> {
  const path = datasetPath(selected);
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

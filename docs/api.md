# Implemented API: local ingestion and metadata

As of W07, executed November 18, 2026. The application remains version 0.0.1 while its foundation is built.

## Endpoints

See [the dataset lifecycle contract](dataset-lifecycle.md) for pagination, preview limits, and deletion retries.

| Method and path | Success | Failure behavior |
| --- | --- | --- |
| `GET /api/health` | 200; process liveness | Independent of metadata availability |
| `GET /api/ready` | 200; metadata store reachable with the complete supported schema | 503 if startup is incomplete, storage is missing/locked, or the schema is incompatible |
| `POST /api/datasets` | 201; streamed local CSV import and owned session cookie | See [ingestion contract](csv-ingestion.md) for protocol and limit errors |
| `GET /api/datasets` | 200; page of imported dataset summaries for this session | 401 for an invalid/missing session; 422 for invalid pagination |
| `GET /api/datasets/{id}` | 200; uploaded metadata for the session owner | 401 for an invalid/missing session; 404 for absent/other-session records |
| `GET /api/datasets/{id}/preview` | 200; bounded page of imported rows | Session/local guards; 429 busy; 503 unavailable artifact |
| `DELETE /api/datasets/{id}` | 204; owned dataset and associated files removed | Session/local guards; 503 `delete_pending` if physical cleanup needs a retry |
| `GET /api/datasets/{id}/schema` | 200; complete semantic schema, evidence, warnings, and effective overrides | Session/local guards; 429 busy; 503 unavailable artifact |
| `PUT /api/datasets/{id}/schema/overrides` | 200; replace/reset validated semantic overrides and increment revision | Also 409 stale revision; 422 invalid/unknown/incompatible override |
| `GET /api/datasets/{id}/profile` | 200; typed [data profile](data-profiling.md) | Session/local guards; 429 busy; 503 unavailable artifact |
| `GET /docs` | Interactive API documentation | Standard HTTP errors |
| `GET /openapi.json` | Machine-readable endpoint and error schemas | Standard HTTP errors |

Health response, unchanged from day one:

```json
{"status":"ok","service":"ai-data-investigator"}
```

Readiness response:

```json
{"status":"ready","metadata_schema_version":5}
```

Readiness checks metadata only. A successful response does not validate the CSV worker or imply a model/analytical query worker is ready. Probes read existing storage without creating replacement files. The configured SQLite timeout bounds waiting for locks. Readiness can recover after storage becomes available again; restarting with corrupt, incomplete, or incompatible storage instead fails startup.

All HTTP responses include a server-generated `X-Request-ID`. Caller-provided request identifiers do not replace it.

## Public error envelope

```json
{
  "error": {
    "code": "metadata_unavailable",
    "message": "Metadata storage is temporarily unavailable.",
    "request_id": "example-server-generated-id",
    "details": []
  }
}
```

The ID in the envelope matches the response header. The example ID above is illustrative; actual IDs are UUID hex strings.

| HTTP status | Code | Meaning |
| --- | --- | --- |
| 404 | `not_found` | Route or owned resource not found |
| 405 | `method_not_allowed` | Unsupported HTTP method; the `Allow` header is preserved |
| Other explicit HTTP errors | `http_error` | Standard status description, without arbitrary exception details |
| 422 | `validation_error` | Invalid request; details identify locations and error types, not submitted values |
| 503 | `metadata_unavailable` | Metadata storage is temporarily unavailable |
| 500 | `internal_error` | Unexpected request failure; correlate using the request ID |

Validation error details have `location`, `type`, and a generic `message`. Raw inputs, validation context, database paths, SQL, and exception messages are not returned. The application logs the request ID and exception class for contained unexpected failures rather than their raw text. Startup errors provide local configuration and recovery guidance; they are not API responses. Future streaming endpoints will need a separate policy for failures after response headers have already been sent.

## Metadata lifecycle

Constructing the app loads configuration and creates per-app service objects; it does not create metadata storage. Entering the FastAPI lifespan creates the configured data directory, serializes migration execution with `BEGIN IMMEDIATE`, validates schema history and required columns, and marks the app started. Failed migrations roll back DDL and ledger changes. Existing history is never rewritten to match a new binary.

`schema_migrations` records version, name, checksum, and application timestamp. Migration 1 creates:

- `datasets`: UUID ID and version, owning session, display name, byte/row counts, and UTC creation time.
- `investigations`: UUID ID, owning session, dataset link, question, validated status, and UTC creation/update times.
- Session/creation indexes and a composite foreign key tying each investigation to a dataset in the same session.

Repositories use parameter-bound SQL and close every connection after the operation. Reads and status updates require a session. Cross-session and absent records are indistinguishable to callers. Status values are `queued`, `running`, `completed`, `failed`, and `cancelled`; this persistence API does not yet dispatch work or enforce an agent transition graph.

Migration 2 adds hashed upload sessions and immutable import metadata (source checksum, delimiter, and column mappings). Version-1 records and migration checksums are preserved during upgrade. No dataset endpoint accepts a caller-chosen session owner ID or SQL statement.

Migration 3 adds revisioned schema overrides. Existing migration history, dataset versions, and upload sessions are preserved. Schema GET examines every row without storing a sample or changing data. PUT replaces the entire override map using `expected_revision`; an empty map resets overrides while incrementing the revision. Overrides are semantic metadata; physical columns remain VARCHAR. See [the schema contract](schema-inference.md) for types, validation, ambiguity rules, and resource boundaries.

Migration 4 adds `dataset_deletions`, a queue that retains only IDs and ownership for pending file cleanup. Deletion removes import records, override metadata, and investigation records through SQLite foreign keys. The queue entry is removed once file cleanup succeeds.

Migration 5 adds the internal [investigation event log](investigation-agent.md). Its entries, including locally retained SQL evidence, are deleted with the owning investigation.

## Verification

The test suite uses isolated temporary directories and no real credentials, model calls, or private datasets. It exercises settings precedence and secret redaction, transactional migration rollback, incompatible schemas, repository ownership, foreign keys, application recreation, concurrent startup, readiness failure/recovery, unavailable storage, generic errors, and OpenAPI response contracts.

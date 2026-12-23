# AI Data Investigator

A local-first assistant for investigating CSV data with analytical SQL, charts, and inspectable evidence.

## Product brief

The application helps an analyst understand an unfamiliar dataset, ask a question, and verify the answer. The model selects analytical tools and explains their outputs; the database computes the numbers.

Three primary user stories:

1. As an analyst, I can inspect a CSV's columns, missing values, and distributions before asking questions.
2. As an analyst, I can ask how a metric changes across categories or time and receive a chart supported by executed SQL.
3. As a reviewer, I can inspect the dataset version, query, results, and assumptions behind a finding, then refine the investigation with a follow-up.

The first demonstration will answer: **How did monthly revenue change by region?** It will use reproducible synthetic sales data with known expected results.

## Current status

W07 adds [dataset listing, paginated previews, and deletion](docs/dataset-lifecycle.md). W06 adds [deterministic data profiling](docs/data-profiling.md): exact missing/distinct/duplicate counts, numeric summaries, and bounded category frequencies through `GET /api/datasets/<id>/profile`.

The React workspace lets you upload CSVs, switch between datasets in the current browser session, page through source rows, and delete imports. The overview shows source metadata, column types, distinct and missing counts, duplicate rows, and data-quality warnings. These features require no model key.

## Run locally

Prerequisites: Git, Python 3.13, [uv](https://docs.astral.sh/uv/), and Node.js 22.12 or later within the Node 22 release line. Dependencies are recorded in `backend/uv.lock` and `frontend/package-lock.json`.

Run these commands from the checked-out repository in two terminals.

**Terminal 1 - API:**

```sh
cd backend
uv sync --locked
uv run --locked uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --reload
```

**Terminal 2 - browser interface:**

```sh
cd frontend
npm ci
npm run dev
```

Open <http://127.0.0.1:5173>. The page should report **API connected**. The API health endpoint is <http://127.0.0.1:8000/api/health> and interactive API documentation is at <http://127.0.0.1:8000/docs>.

In a fresh browser session, select **Load sales sample** to import the bundled synthetic CSV. The overview shows 13 rows, 8 columns, 10 missing cells, and 1 duplicate row.

Metadata storage is initialized on application startup. Readiness at <http://127.0.0.1:8000/api/ready> should return `{"status":"ready","metadata_schema_version":5}`. Liveness reports that the process responds; readiness checks only the metadata foundation, not a model provider or analytical worker.

## Upload a local CSV

1. In the browser, choose or drop one UTF-8 `.csv` file up to 25 MB, then select **Upload file**. The progress bar tracks the transfer, followed by an import indicator while the local API processes the file.
2. Use **Current dataset** to select an import. **Data preview** shows ten source rows at a time and labels missing and truncated cells.
3. To remove the selected import and its associated investigations, select **Delete dataset** and confirm. The workspace selects the latest remaining import.

**Cancel upload** stops the browser request. If the transfer already finished, select **Refresh** to check whether the server completed the import. Reloading the browser in the same session opens the newest import.

To upload through the API instead, run this from the repository root with the API running. On Windows use `curl.exe`. On macOS or Linux use `curl`.

```sh
curl.exe -c cookies.txt -b cookies.txt -H "Content-Type: text/csv" -H "X-Filename: sales.csv" --data-binary @fixtures/generated/sales.csv http://127.0.0.1:8000/api/datasets
```

The API accepts raw file bytes. Keep the returned session cookie to retrieve metadata with `GET /api/datasets/<id>`. The response includes dataset ID, immutable version, row/byte counts, SHA-256 of the exact source, delimiter, and original/safe column-name mappings. It does not expose storage paths or session credentials. Cookie jars are credentials; the example `cookies.txt` is ignored by Git.

Uploads accept UTF-8 with optional BOM, comma/semicolon/tab delimiters, standard CSV quoting and quoted newlines. All imported columns remain VARCHAR; blank fields become NULL. Use `?delimiter=%3B` for an explicit semicolon delimiter. Automatic detection considers comma, semicolon, and tab; ambiguous/single-column inputs fall back to comma.

Initial caps: **25,000,000 bytes, 100,000 data rows, 256 columns**, 256 characters per header, 131,072 per field, and 1,048,576 per physical line. Two imports can run concurrently per API process. The fixed-operation DuckDB child has a 256 MB database-memory budget and 45-second import timeout. Invalid inputs leave no published artifacts or metadata. See [the upload contract](docs/csv-ingestion.md) for exact behavior and recovery limits.

Uploads are for local development/test use and are disabled in production mode. Published artifacts are stored locally under the configured data directory; no model call is made. Reuse the upload session cookie to list imports with `GET /api/datasets`, preview rows with `GET /api/datasets/<id>/preview`, or remove an import with `DELETE /api/datasets/<id>`. See the [retention and deletion contract](docs/dataset-lifecycle.md).

## Ask a question in the browser

Configure the [model provider and query worker](docs/live-investigation.md), select a dataset, and open **Investigation**. Enter a question or choose an example. Review the sharing notice and opt in before sending. The conversation shows tool activity, elapsed times, clarification prompts, and answers.

Use **Cancel investigation** to stop an active or paused turn. Reopening a dataset loads its latest conversation. After a grounded answer, ask a follow-up or start a separate investigation. If a request loses its connection, reload the conversation to check its status before submitting again.

## Verify an answer

In **Answer evidence**, expand a result and select **Chart** to plot the saved rows. Use **Download PNG** for a 1200 × 720 image or **Table** to check the exact values. [Try the three chart examples](docs/evidence-charts.md#browser-demo).

Open **Answer evidence** under a completed answer and expand a finding. Follow its row link to the highlighted cell, inspect the SQL and bound values, or download the saved result as JSON. See the [sales sample walkthrough](docs/grounded-findings.md#check-the-sales-sample-in-the-browser).

## Inspect a dataset schema

Inspect an uploaded dataset with `GET /api/datasets/<id>/schema` using the same session cookie. The response explains inferred integer, decimal, boolean, date, datetime, categorical, or text types without returning raw cells. Ambiguous dates, mixed types, and leading-zero identifiers receive conservative warnings. `PUT /api/datasets/<id>/schema/overrides` replaces validated semantic overrides using an expected revision; it does not modify source data or physical types. See [schema rules and examples](docs/schema-inference.md).

## Backend configuration and persistence

Configuration works without an environment file. To customize it, copy `backend/.env.example` to `backend/.env`. Actual environment variables override the file.

| Setting | Default | Meaning |
| --- | --- | --- |
| `ADI_ENVIRONMENT` | `development` | `development`, `test`, or `production`; production disables local dataset routes |
| `ADI_DATA_DIR` | `backend/data` | Persistent application-data directory; relative values resolve against `backend/` |
| `ADI_SQLITE_TIMEOUT_SECONDS` | `5` | SQLite busy timeout, greater than zero and at most 30 seconds |
| `ADI_MODEL_API_KEY` | Unset | Optional redacted backend secret; reserved for later provider integration |
| `ADI_UPLOADS_ENABLED` | `true` | Enable local ingestion; production mode always disables it |
| `ADI_UPLOAD_MAX_BYTES` | `25000000` | Maximum source bytes; can be reduced |
| `ADI_UPLOAD_MAX_ROWS` | `100000` | Maximum nonblank data records; can be reduced |
| `ADI_UPLOAD_MAX_COLUMNS` | `256` | Maximum columns; can be reduced |
| `ADI_IMPORT_TIMEOUT_SECONDS` | `45` | DuckDB child-process timeout, at most 120 seconds |
| `ADI_UPLOAD_ALLOWED_ORIGINS` | Local ports 5173/8000 | JSON list of exact permitted browser origins for a custom local port |

The application creates `metadata.sqlite3` inside the data directory. Startup applies ordered, checksummed migrations in one transaction and preserves records across restarts. Unknown or modified migration history, missing schema tables, corrupt files, or unusable storage fail startup with an actionable message. Failed upgrades roll back; they do not reset the database. Restore a compatible backup when necessary. Never delete the database as a routine upgrade step.

Keep custom data directories and backups outside tracked source paths. Git ignores the default data directories, SQLite database/journal files, and environment files. Do not commit private data or credentials. To back up this initial SQLite setup, stop the application before copying the data directory.

Dataset and investigation repositories are Python services on `application.state.services`, with ownership-scoped reads and a composite database foreign key preventing cross-session dataset links. The API creates imported datasets and retrieves their metadata through a server-issued upload session; it does not accept caller-chosen owner IDs. The repository layer persists investigation statuses; agent orchestration and account authentication come later.

See [the API contract](docs/api.md) for endpoints, response examples, and error handling.

## Development connection troubleshooting

If the API is unavailable, the page shows a retry control. Start the backend and retry. If port 8000 is occupied, use a different backend port and set `API_PROXY_TARGET` in `frontend/.env` to that address, then restart Vite. Copy `frontend/.env.example` to `frontend/.env` as a starting point. The frontend uses relative `/api` requests and Vite proxies those requests during development. A production deployment will need its own `/api` reverse-proxy routing; `vite preview` alone does not provide the backend.

Both development servers bind to loopback. The project uses local system fonts and requires no third-party font or asset requests. The browser uses the same local API for connection status, the session's dataset list, schema inspection, and profiling.

## Checks

From `backend`:

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy app
uv run --locked pytest
```

From `frontend`:

```sh
npm run lint
npm run typecheck
npm test
npm run build
```

GitHub Actions is configured to run these checks on Windows and Linux after publication. Live model calls are not required by CI.

## Project guide

| Location | Purpose |
| --- | --- |
| `backend/app` | Settings, migrations, repositories, HTTP lifecycle, and error contracts |
| `backend/tests` | Configuration, ownership, migrations, lifecycle, and HTTP integration checks |
| `frontend/src` | Browser application and styling |
| `docs/mvp-scope.md` | User-visible behavior, release gates, and deferred work |
| `docs/architecture.md` | Components, execution boundary, and privacy decisions |
| `docs/api.md` | Implemented endpoints, errors, and metadata lifecycle |
| `docs/schema-inference.md` | Inference rules, uncertainty, and revision-controlled overrides |
| `docs/delivery-plan.md` | Complete 60-day schedule and daily work packages |
| `docs/progress.md` | Completed work and next issue |
| `.github` | CI, issue forms, and PR template |

## First investigation scenario

The first complete workflow will use a reproducible synthetic sales CSV with `order_date`, `region`, `quantity`, and `unit_price` columns. Define revenue explicitly as `quantity * unit_price`, aggregate it by calendar month and region, and compare results with fixed reference SQL. The assistant will ask for clarification when the dataset or metric definition cannot support the question. This scenario is a planned acceptance case rather than sample data included in day one.

## Data handling

Keep raw datasets and model credentials outside Git. The local product will retain uploaded files locally and disclose any schema or aggregate values sent to a model provider. Generated SQL will require an isolated worker before execution is enabled. The public demonstration will use synthetic datasets. See [architecture and privacy decisions](docs/architecture.md).

See [CONTRIBUTING](CONTRIBUTING.md) for issue, commit, PR, and review conventions.

## Synthetic datasets and reference questions

The W03 fixture toolkit provides **120 sales orders, 96 service tickets, and 72 inventory
snapshot records**, plus separate null, duplicate, and mixed-type variants. All data is
synthetic. Twelve CSV files and a hash/provenance manifest are checked in under
[`fixtures/generated`](fixtures/generated).

From `backend`, generate or verify the default fixture bundle:

```sh
uv sync --locked
uv run --locked python -m app.fixtures
uv run --locked python -m app.fixtures --check
```

Use `--seed 7 --output <directory>` for a separate reproducible bundle. Generation never
rewrites the checked-in reference answers. Ten development questions have standalone SQL
and fixed expected results, checked in DuckDB against an independent Python/Decimal oracle.
DuckDB is also used by the controlled ingestion worker; there is no analytical SQL
HTTP endpoint or model-generated SQL execution in this milestone.

See [the fixture dictionary](fixtures/README.md) for columns, units, metric definitions,
quality variants, reproducibility, and development/reserved question separation. The
public held-out manifest is an initial reserved split, not a claim of unseen-task accuracy.
See [W03 progress](docs/progress/w03.md) for this workday's implementation and evidence.
W04 was explicitly brought forward to November 13; see [W04 progress](docs/progress/w04.md).

W08 runs all ten development queries against actual imported DuckDB artifacts. From
`backend`, run `uv run --locked python -m app.baseline --check` to reproduce the
[checked-in report](evaluation/development/baseline.json). See the
[baseline contract](docs/trusted-sql-baseline.md) and [W08 progress](docs/progress/w08.md).

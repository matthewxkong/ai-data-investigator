# Bounded investigation loop

The backend agent claims an owned queued investigation and moves it to running in the same SQLite transaction that records its first event. A run can be claimed once. Each model turn either requests one tool or returns a terminal answer, clarification, or refusal. Errors and cancellation record a terminal status and a stable code.

Schema inspection comes first. After it succeeds, the model can request one profile and can run policy-approved SQL. The selected tools are advertised on each turn and the runner checks the returned choice. The model and tools share the deadline, while the model session also caps steps and output tokens. Older observations can be dropped to stay within the input limit.

The ordered event log records tool names, typed outcomes, and successful SQL with its result rows, locally in SQLite. The model receives only schema and profile summaries and query result handles. The application does not forward query rows, raw provider responses, or failed tool argument payloads. An owner can read the log through the internal repository; deleting the dataset removes the investigation and its evidence. An answer, a clarification request, and a refusal are distinct terminal events under the existing completed metadata status.

In-process cancellation is recorded, and an already running synchronous tool can finish under its own bounds without appending another event. An interrupted active run is not resumed after a process crash. A saved clarification, by contrast, can be answered after restart. The [live HTTP workflow](live-investigation.md) is opt-in and may share bounded aggregates.

From `backend`, run `uv run --locked pytest -q tests/test_investigation_agent.py`. The default test uses a scripted model and a simulated SQL worker. To verify the same run with Docker, build the [query worker image](query-worker.md) and set `ADI_TEST_QUERY_WORKER=1`. Neither path requires an API key.

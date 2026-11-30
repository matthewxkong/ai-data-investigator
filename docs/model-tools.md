# Typed model tools

The backend can open a model session with a deterministic scripted provider or an opt-in [OpenAI Responses API adapter](https://developers.openai.com/api/docs/quickstart). Both return one answer or tool request per turn. W11 provides a single-turn interface; W12 will dispatch tools automatically and record events. Application startup does not open a provider connection, and there is no model HTTP route.

Model sessions default to six turns, 2,048 total output tokens, 512 output tokens per turn, and a 30-second shared deadline. A failed turn consumes its reserved budget. Input is limited to 24 KiB per turn; the adapter rejects responses above 128 KiB. The OpenAI adapter declares strict [function schemas](https://developers.openai.com/api/docs/guides/function-calling), disables parallel calls, and requests `store: false`. It sends the user's question and any observations explicitly passed by the caller. Production retention policies are governed by the provider and account settings.

| Tool | Input | Output |
| --- | --- | --- |
| `inspect_schema` | Empty object | Dataset version, schema revision, safe column names, effective types, and warning codes |
| `profile_data` | Empty object | Dataset version, row and duplicate counts, and column missing/distinct counts |
| `run_sql` | One `sql` string | Dataset version, opaque local result ID, result dimensions, and truncation flag |

The service supplies the dataset and owner scope from the server. Model calls cannot select another dataset or pass ownership information. Schema and profile expose the first 24 columns and report the full count. Profile output omits category labels and numeric summaries. SQL passes through the [SQL policy and isolated worker](sql-policy.md), and query rows stay in the owning tool instance's local memory. Each instance can retain eight results. A result ID is scoped to that instance and no longer resolves after dataset deletion. Persistent evidence and disclosure of bounded aggregates are later milestones.

To opt in for a future live run, set `ADI_MODEL_PROVIDER=openai`, set `ADI_MODEL_NAME` to a model with Responses function calling, and put `ADI_MODEL_API_KEY` in the backend environment. Keep the key out of Git and the frontend. Tests use a fake provider or mock transport and never need an API key.

# Run a live investigation

From `backend`, build the [Linux query worker image](query-worker.md). Set `ADI_MODEL_PROVIDER=openai`, `ADI_MODEL_NAME`, and `ADI_MODEL_API_KEY` in the backend environment and start the development API. Leave the provider disabled if you only want to test locally with the fake model.

For a local PowerShell walkthrough, start from `backend`:

```powershell
$upload = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/datasets `
  -InFile ../fixtures/generated/sales.csv -ContentType text/csv -SessionVariable uploadSession
$body = @{ dataset_id = $upload.id; question = "How many sales orders are there?";
           share_with_model = $true } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/investigations `
  -Body $body -ContentType application/json -WebSession $uploadSession
$run.events | ConvertTo-Json -Depth 15
```

The request waits for the bounded run. A `201` means a record was created; inspect its status and final event to see whether it answered, declined, asked for clarification, or failed. Reload the record at `GET /api/investigations/{id}` with the same upload cookie. The final event's evidence IDs refer to earlier SQL results in that record. They link the answer to executed observations; they do not independently certify the model's wording.

Sharing consent permits the provider to receive the question, safe column names and type/count summaries, and small, complete query aggregates. For private uploads, only scalar `COUNT`, `SUM`, and `AVG` projections may be shared. Even a scalar aggregate can reveal information about a small group. Group labels are shared only for the verified public sales and ticket fixtures. Full query rows remain in the local, owner-scoped event log and are removed when the upload is deleted. This API is local development only.

Preview the five published benchmark questions with `uv run --locked python -m app.live_benchmark`. With the provider configured and the image built, add `--run-live` to permit billable calls. The runner uses only verified public fixtures in a temporary workspace. It compares the cited SQL rows with checked-in expected rows and prints the model answer for manual review. A pass on the evidence comparison does not replace that review.

## Clarify or recover

If the date in “How many orders on 03/04/2026?” could mean March 4 or April 3, the API returns `awaiting_clarification` before calling the model. A model can also ask about an unclear column, measure, or date range. Send the reply once with the same upload cookie:

```powershell
$reply = @{ answer = "I mean 2026-04-03." } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/investigations/$($run.id)/clarification" -Body $reply -ContentType application/json -WebSession $uploadSession
```

The reply and prompt are included in the consented model context. The same run ID, evidence, and remaining steps, output tokens, and active time carry forward. Time spent waiting for the reply does not count against active time. A second reply returns `409`.

If SQL uses an unknown column, incompatible function argument, or invalid conversion, the agent can request up to two revised queries within the same budget. Each failure is logged with a stable code and the model receives a fixed hint. An unchanged query, policy denial, worker outage, cancellation, or exhausted budget stops the run. A complete query with no matching rows can be cited as empty evidence.

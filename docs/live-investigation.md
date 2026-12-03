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

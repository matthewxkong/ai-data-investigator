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

The request waits for the bounded run. A `201` means a record was created; inspect its status and final event to see whether it answered, declined, asked for clarification, or failed. Reload the record at `GET /api/investigations/{id}` with the same upload cookie. Completed answers are [rendered from cited result cells](grounded-findings.md).

Sharing consent permits the provider to receive the question, safe column names and type/count summaries, and small, complete query aggregates. For private uploads, only scalar `COUNT`, `SUM`, and `AVG` projections may be shared. Even a scalar aggregate can reveal information about a small group. Group labels are shared only for the verified public sales and ticket fixtures. Full query rows remain in the local, owner-scoped event log and are removed when the upload is deleted. This API is local development only.

Preview the five published benchmark questions with `uv run --locked python -m app.live_benchmark`. With the provider configured and the image built, add `--run-live` to permit billable calls. The runner uses only verified public fixtures in a temporary workspace. It compares the cited SQL rows with checked-in expected rows and prints the model answer for manual review. A pass on the evidence comparison does not replace that review.

## Browser status and cancellation

The browser sends `Prefer: respond-async` on creation, follow-up, and clarification requests. The API returns `202` with the investigation snapshot and a `Location` header. A fast turn may already have completed or paused. Poll that location with the same session cookie while the status is `queued` or `running`. Clients that omit the preference keep the synchronous workflow above.

Send `POST /api/investigations/{id}/cancel` with the owning cookie to cancel a running turn or dismiss a pending clarification. Repeating a successful cancellation returns the canceled snapshot. A finished answer is preserved if completion wins the race. Cancellation stops the agent from taking further steps. An already dispatched worker operation may finish within its existing time limit.

The development API tracks active tasks in one process. Use a single server process for this workflow. Reloading the browser restores the latest turn and its ancestors from local history. A server restart cannot resume an interrupted task.

## Clarify or recover

If the date in “How many orders on 03/04/2026?” could mean March 4 or April 3, the API returns `awaiting_clarification` before calling the model. A model can also ask about an unclear column, measure, or date range. Send the reply once with the same upload cookie:

```powershell
$reply = @{ answer = "I mean 2026-04-03." } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/investigations/$($run.id)/clarification" -Body $reply -ContentType application/json -WebSession $uploadSession
```

The reply and prompt are included in the consented model context. The same run ID, evidence, and remaining steps, output tokens, and active time carry forward. Time spent waiting for the reply does not count against active time. A second reply returns `409`.

If SQL uses an unknown column, incompatible function argument, or invalid conversion, the agent can request up to two revised queries within the same budget. Each failure is logged with a stable code and the model receives a fixed hint. An unchanged query, policy denial, worker outage, cancellation, or exhausted budget stops the run. A complete query with no matching rows can be cited as empty evidence.

## Ask a follow-up

After a grounded answer such as “Total units in West during March,” send `{"question":"What about East?","share_with_model":true}` to `POST /api/investigations/{id}/follow-ups` with the same upload cookie. The response is a new investigation with its own events and evidence. The parent supplies the dataset; the request cannot substitute another dataset or version. A failed, paused, or ungrounded investigation cannot start a follow-up.

The child receives a snapshot of the selected parent's cited measures, grouping columns, exact filter expressions and bound values, and simple ISO date bounds. It may also receive up to six validated scalar facts, each linked to its scope. A provider can use the prior context to preserve the measure and time filter and change the region. It must run fresh SQL; a parent evidence ID cannot support a child finding. The prior context excludes previous prose, raw rows, and grouped result labels. Consent is required again because prior filter values and facts may be sent to the provider. More complex Boolean date filters remain intact in the filter expression.

Context is limited to three query scopes and 5 KiB, and oversized scopes are omitted as a whole and flagged. Each branch can be at most eight turns deep. A dataset version change invalidates prior context; start a new investigation to use the new version.

Use `GET /api/investigations?dataset_id={id}&limit=20&offset=0` for recent history. The optional dataset filter narrows the list to one owned upload. The response reports `next_offset` when another page is available. List and detail records expose `parent_id`, `root_id`, and `turn`. Details retain the full local event log; deleting the upload removes its whole history.

# Verify a finding

## Check the sales sample in the browser

1. With the [local API, worker, and provider configured](live-investigation.md), load the sales sample in a fresh session. In **Data preview**, locate the West orders numbered 0001, 0005, and 0009.
2. Ask “How many rows have region equal to West? Count every matching row.” Review the sharing notice and opt in to send the question.
3. Under **Answer evidence**, expand the finding. Check that the dataset version matches the sample and the filter selects West. Open **Executed SQL** and verify the count expression, filter, and parameter order. **Copy SQL** copies the statement with its placeholders. Bound parameters appear separately.
4. Follow the row link. The highlighted count should be 3. If the answer differs, inspect the filter and measure before relying on it. A saved result can establish what a query returned even when the query misunderstood the question.
5. Select **Download result (JSON)**. Compare the result ID, dataset version, ordered columns, and rows with the panel. The download includes the saved result and its truncation flag. Large integers and exact decimal strings retain their digits as text in browsers supporting JSON source tokens.

The panel reads the current turn's saved results without rerunning SQL. Older records may only have proposed SQL. A missing or mismatched reference shows an unavailable message. New reports retain any fixture-specific metric definitions supplied to the model.

## How citations work

In a live investigation, the model submits result IDs and zero-based row and column positions. The server accepts only distinct references to complete, visible SQL results from that run. It reads the selected cell, preserves decimal precision, and renders the answer itself. The model does not supply the number or narrative. An empty result is represented by a result ID with both coordinates set to null.

The final event's `report.findings` lists each value, its dataset version, result ID, coordinates, measure, grouping labels, and whether a filter was applied. Units are explicit: counts distinguish rows from non-null values; the verified sales revenue expression is in USD; other units are marked unspecified. SQL null is shown as unavailable, and an explicit row limit is flagged. Incomplete results are excluded from findings and flagged in the report when another result is usable. The answers are descriptive and make no claim about cause.

To verify a finding, use the same upload cookie to fetch `GET /api/investigations/{id}/evidence/{result_id}`. Compare its dataset version and the cited cell with the finding. The response has the model's SQL proposal, the worker's executed parameterized statement, all bound parameters, the `WHERE` expression, and the first ten result rows. The `WHERE` parameters are the last `where_parameter_count` entries. A preview can contain fewer rows than the result; use the full result in the investigation log if the cited row lies outside the preview. Older results remain readable but may lack an execution receipt, since those workers did not record it. Rebuild the worker image before starting new investigations.

This verifies that each reported value came from the selected SQL result. It does not establish that the SQL chose the right metric, filters, or grouping for the question; readers can inspect those details.

Append `/chart` to the evidence URL to get an [owner-scoped chart or table specification](evidence-charts.md) built from the same stored result.

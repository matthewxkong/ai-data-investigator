# Verify a finding

In a live investigation, the model submits result IDs and zero-based row and column positions. The server accepts only distinct references to complete, visible SQL results from that run. It reads the selected cell, preserves decimal precision, and renders the answer itself. The model does not supply the number or narrative. An empty result is represented by a result ID with both coordinates set to null.

The final event's `report.findings` lists each value, its dataset version, result ID, coordinates, measure, grouping labels, and whether a filter was applied. Units are explicit: counts distinguish rows from non-null values; the verified sales revenue expression is in USD; other units are marked unspecified. SQL null is shown as unavailable, and an explicit row limit is flagged. Incomplete results are excluded from findings and flagged in the report when another result is usable. The answers are descriptive and make no claim about cause.

To verify a finding, use the same upload cookie to fetch `GET /api/investigations/{id}/evidence/{result_id}`. Compare its dataset version and the cited cell with the finding. The response has the model's SQL proposal, the worker's executed parameterized statement, all bound parameters, the `WHERE` expression, and the first ten result rows. The `WHERE` parameters are the last `where_parameter_count` entries. A preview can contain fewer rows than the result; use the full result in the investigation log if the cited row lies outside the preview. Older results remain readable but may lack an execution receipt, since those workers did not record it. Rebuild the worker image before starting new investigations.

This verifies that each reported value came from the selected SQL result. It does not establish that the SQL chose the right metric, filters, or grouping for the question; readers can inspect those details.

Append `/chart` to the evidence URL to get an [owner-scoped chart or table specification](evidence-charts.md) built from the same stored result.

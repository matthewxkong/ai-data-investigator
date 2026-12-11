# Charts from saved query results

With the owning upload cookie, request `GET /api/investigations/{id}/evidence/{result_id}/chart`. The API returns one versioned specification keyed by `kind`: `bar`, `line`, `scatter`, or `table`. It reads saved evidence without running SQL again or calling a model. The response identifies the result and dataset version. Use the evidence URL without `/chart` to inspect the underlying query and rows.

| Result columns | Chart |
| --- | --- |
| One text category and one number | Bar, with a zero baseline |
| One DuckDB DATE and one number | Line, sorted by calendar date |
| Two numbers | Scatter, without joining the points |

Each axis references the actual column index. Each plotted point carries its zero-based `source_row`, even when dates are sorted. Axis units come from grounded findings for that result when known; other numeric units are marked `unspecified`. Older results lacking type metadata can chart native JSON numbers but do not reinterpret date-like or numeric-looking strings. Treat labels as text when rendering.

Charts show at most 40 points. The table fallback keeps the first ten saved rows and gives the reason: empty or truncated evidence, too many points or columns, missing or unsafe values, repeated dates or categories, unsuitable axes, or too few points. Values that cannot round-trip through a browser number also use the table. The result metadata distinguishes a clipped result, a shortened table preview, and a limit explicitly requested in SQL.

To reproduce the alpha demo, start a Linux Docker engine and run from `backend`:

```sh
docker build --tag adi-query-worker:local worker
uv run --locked python -m app.chart_demo
```

The demo loads the checked-in synthetic sales fixture and prints three specs: revenue by region, orders by day, and quantity against unit price. It runs the real query worker on temporary data and needs no API key. Linux CI runs it alongside the owner-scoped endpoint test. The frontend will render these specs in a later milestone. Publish the alpha tag after review of the stacked changes.

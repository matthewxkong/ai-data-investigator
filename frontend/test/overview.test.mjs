import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const dataset = {
  id: "id/with space",
  version: "v1",
  name: "audited.csv",
  row_count: 4,
  byte_count: 100,
  sha256: "checksum",
  created_at: "2026-02-03T00:00:00Z",
};
const revision = {
  dataset_id: dataset.id,
  dataset_version: dataset.version,
  schema_revision: 2,
};
const schema = {
  ...revision,
  rows_examined: 4,
  columns: [
    {
      original_name: "Order code",
      safe_name: "order_code",
      effective_type: "identifier",
      type_source: "override",
      warnings: [{ code: "clash", message: "Check the column." }],
    },
  ],
};
const profile = {
  ...revision,
  row_count: 4,
  duplicate_row_count: 1,
  columns: [
    {
      safe_name: "order_code",
      null_count: 2,
      distinct_count: 1,
      warnings: ["clash", "missing_values"],
    },
  ],
  warnings: ["duplicate_rows"],
};
const signal = new AbortController().signal;
let vite;
let api;
let DatasetOverview;

before(async () => {
  vite = await createServer({
    server: { middlewareMode: true, ws: false },
    appType: "custom",
  });
  api = await vite.ssrLoadModule("/src/api.ts");
  ({ DatasetOverview } = await vite.ssrLoadModule("/src/DatasetOverview.tsx"));
});
after(async () => {
  await vite?.close();
});

test("recognizes a missing session and keeps other authorization errors visible", async ({
  mock,
}) => {
  let code = "session_required";
  mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(path, "/api/datasets?limit=1");
    assert.equal(init.credentials, "same-origin");
    return Response.json(
      { error: { code, message: "Session unavailable." } },
      { status: 401 },
    );
  });
  assert.equal(await api.latestDataset(signal), null);
  code = "unauthorized";
  await assert.rejects(api.latestDataset(signal), {
    status: 401,
    code: "unauthorized",
  });
});

test("uploads the synthetic sample as a same-origin CSV request", async ({
  mock,
}) => {
  mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(path, "/api/datasets");
    assert.equal(init.method, "POST");
    assert.equal(init.credentials, "same-origin");
    assert.deepEqual(init.headers, {
      "Content-Type": "text/csv",
      "X-Filename": "sample-sales.csv",
    });
    assert.equal(init.body, "Region,Sales\nWest,1\n");
    return Response.json(dataset, { status: 201 });
  });
  assert.deepEqual(
    await api.uploadSample("Region,Sales\nWest,1\n", signal),
    dataset,
  );
});

test("loads and renders a consistent schema and profile, then rejects a changed revision", async ({
  mock,
}) => {
  let schemaRevision = 2;
  let schemaWasRead = false;
  mock.method(globalThis, "fetch", async (path) => {
    switch (path) {
      case "/api/datasets/id%2Fwith%20space/schema": {
        const response = Response.json(schema);
        const read = response.json.bind(response);
        mock.method(response, "json", async () => {
          const body = await read();
          schemaWasRead = true;
          return body;
        });
        return response;
      }
      case "/api/datasets/id%2Fwith%20space/profile":
        assert.equal(schemaWasRead, true);
        schemaWasRead = false;
        return Response.json({ ...profile, schema_revision: schemaRevision });
      default:
        assert.fail(`Unexpected request ${path}`);
    }
  });
  const overview = await api.inspectDataset(dataset, signal);
  const html = renderToStaticMarkup(
    createElement(DatasetOverview, { overview }),
  );
  assert.match(html, /audited\.csv/);
  assert.match(html, /Order code<code>order_code<\/code>/);
  assert.match(html, />Override<\/span>/);
  assert.match(html, /<dt>Missing cells<\/dt><dd>2<span>/);
  assert.match(html, /<dt>Duplicate rows<\/dt><dd>1<span>/);
  assert.match(html, /<meter[^>]+value="0.5"/);
  assert.equal(html.match(/Check the column\./g)?.length, 1);
  assert.match(html, /Some source rows are identical\./);
  assert.match(html, /Some rows have no value\./);
  assert.doesNotMatch(html, /clash|missing_values|duplicate_rows/);
  schemaRevision = 3;
  await assert.rejects(api.inspectDataset(dataset, signal), {
    code: "invalid_response",
  });
});

test("renders an empty data-quality state for a valid profile without warnings", () => {
  const overview = {
    dataset,
    schema: [{ ...schema.columns[0], warnings: [] }],
    profile: [{ ...profile.columns[0], warnings: [] }],
    warnings: [],
    duplicates: 0,
  };
  const html = renderToStaticMarkup(
    createElement(DatasetOverview, { overview }),
  );
  assert.match(html, /No warnings reported\./);
  assert.match(html, /<dt>Duplicate rows<\/dt><dd>0<span>/);
});

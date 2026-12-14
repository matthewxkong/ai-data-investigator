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
let validateCsvFile;

class FakeUpload extends EventTarget {
  upload = new EventTarget();
  headers = {};

  open(method, path) {
    this.method = method;
    this.path = path;
  }

  setRequestHeader(name, value) {
    this.headers[name] = value;
  }

  abort() {
    this.dispatchEvent(new Event("abort"));
    this.dispatchEvent(new Event("loadend"));
  }
}

before(async () => {
  vite = await createServer({
    server: { middlewareMode: true, ws: false },
    appType: "custom",
  });
  api = await vite.ssrLoadModule("/src/api.ts");
  ({ DatasetOverview } = await vite.ssrLoadModule("/src/DatasetOverview.tsx"));
  ({ validateCsvFile } = await vite.ssrLoadModule("/src/CsvUpload.tsx"));
});
after(async () => {
  await vite?.close();
});

test("recognizes a missing session and keeps other authorization errors visible", async ({
  mock,
}) => {
  let code = "session_required";
  mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(path, "/api/datasets?limit=100&offset=0");
    assert.equal(init.credentials, "same-origin");
    return Response.json(
      { error: { code, message: "Session unavailable." } },
      { status: 401 },
    );
  });
  assert.deepEqual(await api.listDatasets(signal), []);
  code = "unauthorized";
  await assert.rejects(api.listDatasets(signal), {
    status: 401,
    code: "unauthorized",
  });
});

test("lists later pages and rejects a cursor that would repeat a page", async ({
  mock,
}) => {
  let cursor = 100;
  const firstPage = Array.from({ length: 100 }, (_, index) => ({
    ...dataset,
    id: String(index),
  }));
  mock.method(globalThis, "fetch", async (url) => {
    if (url.endsWith("offset=0"))
      return Response.json({ datasets: firstPage, next_offset: cursor });
    assert.ok(url.endsWith("offset=100"));
    return Response.json({ datasets: [dataset], next_offset: null });
  });
  assert.deepEqual(await api.listDatasets(signal), [...firstPage, dataset]);
  cursor = 0;
  await assert.rejects(api.listDatasets(signal), { code: "invalid_response" });
});

test("validates local file type, name, emptiness, and size", () => {
  assert.equal(
    validateCsvFile({ name: "revenue.CSV", size: 25_000_000 }),
    undefined,
  );
  assert.match(
    validateCsvFile({ name: "revenue.xlsx", size: 12 }),
    /extension/,
  );
  assert.match(
    validateCsvFile({ name: "report/path.csv", size: 12 }),
    /filename/,
  );
  assert.match(validateCsvFile({ name: "revenue.csv", size: 0 }), /empty/);
  assert.match(
    validateCsvFile({ name: "revenue.csv", size: 25_000_001 }),
    /25 MB/,
  );
});

test("uploads raw CSV, reports bytes sent, and supports cancellation", async ({
  mock,
}) => {
  const original = Object.getOwnPropertyDescriptor(
    globalThis,
    "XMLHttpRequest",
  );
  const file = new File(["Region,Sales\nWest,1\n"], "caf\u00e9 sales.csv");
  let pending;
  class Upload extends FakeUpload {
    send(body) {
      assert.equal(this.path, "/api/datasets");
      assert.equal(this.method, "POST");
      assert.deepEqual(this.headers, {
        "Content-Type": "text/csv",
        "X-Filename": "caf%C3%A9%20sales.csv",
      });
      assert.equal(body, file);
      pending = this;
    }
  }
  Object.defineProperty(globalThis, "XMLHttpRequest", {
    configurable: true,
    value: Upload,
  });
  try {
    const report = mock.fn();
    const result = api.uploadCsv(file, signal, report);
    const progress = new Event("progress");
    Object.defineProperty(progress, "loaded", { value: 4 });
    pending.upload.dispatchEvent(progress);
    pending.upload.dispatchEvent(new Event("load"));
    pending.status = 201;
    pending.response = dataset;
    pending.dispatchEvent(new Event("load"));
    pending.dispatchEvent(new Event("loadend"));
    assert.deepEqual(await result, dataset);
    assert.deepEqual(
      report.mock.calls.map((call) => call.arguments[0]),
      [4, file.size],
    );

    const controller = new AbortController();
    const canceled = api.uploadCsv(file, controller.signal, report);
    controller.abort();
    await assert.rejects(canceled, { name: "AbortError" });

    const rejected = api.uploadCsv(file, signal, report);
    pending.status = 413;
    pending.response = {
      error: { code: "upload_too_large", message: "File too large." },
    };
    pending.dispatchEvent(new Event("load"));
    pending.dispatchEvent(new Event("loadend"));
    await assert.rejects(rejected, { status: 413, message: "File too large." });
  } finally {
    if (original) Object.defineProperty(globalThis, "XMLHttpRequest", original);
    else delete globalThis.XMLHttpRequest;
  }
});

test("validates paginated preview shapes and sends a same-origin delete", async ({
  mock,
}) => {
  const selected = { ...dataset, row_count: 12 };
  const preview = {
    dataset_id: dataset.id,
    dataset_version: dataset.version,
    columns: [{ original_name: "Order code", safe_name: "order_code" }],
    offset: 10,
    next_offset: null,
    row_count: 12,
    rows: [
      [{ value: null, truncated: false }],
      [{ value: "Long cell", truncated: true }],
    ],
  };
  mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(init.credentials, "same-origin");
    if (init.method === "DELETE") {
      assert.equal(path, "/api/datasets/id%2Fwith%20space");
      return new Response(null, { status: 204 });
    }
    assert.equal(
      path,
      "/api/datasets/id%2Fwith%20space/preview?limit=10&offset=10",
    );
    return Response.json(preview);
  });
  const page = await api.previewDataset(selected, 10, signal);
  assert.deepEqual(page.rows, preview.rows);
  assert.equal(page.next_offset, null);
  preview.dataset_version = "other";
  await assert.rejects(api.previewDataset(selected, 10, signal), {
    code: "invalid_response",
  });
  await api.deleteDataset(selected, signal);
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

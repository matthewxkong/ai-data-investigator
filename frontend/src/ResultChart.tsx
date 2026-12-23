import { useEffect, useRef, useState } from "react";
import { axisTitle, type Chart, plotData, readChart } from "./chart";
import type { Result } from "./evidence";

type Props = {
  runId: string;
  result: Result;
  onTable: (reason?: string) => void;
};

function layout(chart: Chart, limit: number | null) {
  return {
    autosize: true,
    showlegend: false,
    title: {
      text:
        chart.kind[0].toUpperCase() +
        chart.kind.slice(1) +
        " chart · " +
        chart.points.length +
        " points" +
        (limit ? " · SQL limit " + limit : ""),
      font: { size: 14 },
    },
    margin: { l: 56, r: 20, t: 54, b: 55 },
    font: { family: "Segoe UI, sans-serif", color: "#18323b" },
    xaxis: {
      title: { text: axisTitle(chart.x) },
      type: chart.x.scale,
      automargin: true,
      ...(chart.kind === "line" ? { tickformat: "%Y-%m-%d" } : {}),
      ...(chart.kind === "bar"
        ? {
            categoryorder: "array",
            categoryarray: chart.points.map((p) => p.x),
          }
        : {}),
    },
    yaxis: {
      title: { text: axisTitle(chart.y) },
      type: "linear",
      automargin: true,
      rangemode: chart.kind === "bar" ? "tozero" : "normal",
      gridcolor: "#dde8e9",
    },
  };
}

export function ResultChart({ runId, result, onTable }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const [chart, setChart] = useState<Chart>();
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState("");
  const limit = result.execution?.requested_limit ?? null;
  useEffect(() => {
    const node = host.current;
    if (!node) return;
    const controller = new AbortController();
    const { signal } = controller;
    let cleanup: (() => void) | undefined;
    async function draw(container: HTMLDivElement) {
      const spec = await readChart(runId, result, signal);
      if (signal.aborted) return;
      if (spec.kind === "table") {
        onTable(spec.message);
        return;
      }
      const { default: Plotly } = await import("plotly.js-basic-dist-min");
      if (signal.aborted) return;
      const plot = document.createElement("div");
      plot.className = "plot-canvas";
      container.appendChild(plot);
      const observer = new ResizeObserver(() => {
        if (container.clientWidth && !signal.aborted) {
          void Plotly.Plots.resize(plot).catch(() => {
            if (!signal.aborted && container.clientWidth)
              onTable("Chart resizing failed.");
          });
        }
      });
      cleanup = () => {
        observer.disconnect();
        Plotly.purge(plot);
        plot.remove();
      };
      await Plotly.newPlot(plot, [plotData(spec)], layout(spec, limit), {
        displayModeBar: false,
        displaylogo: false,
        scrollZoom: false,
        showTips: false,
      });
      if (signal.aborted) return;
      observer.observe(container);
      setChart(spec);
    }
    void draw(node).catch(() => {
      if (!signal.aborted)
        onTable("Chart unavailable. The saved table is still available.");
    });
    return () => {
      controller.abort();
      cleanup?.();
    };
  }, [runId, result, onTable, limit]);

  async function exportImage() {
    const plot = host.current?.firstElementChild;
    if (!(plot instanceof HTMLElement)) return;
    setExporting(true);
    setError("");
    try {
      const { default: Plotly } = await import("plotly.js-basic-dist-min");
      await Plotly.downloadImage(plot, {
        format: "png",
        filename: "chart-" + result.id,
        width: 1200,
        height: 720,
      });
    } catch {
      setError("PNG export failed. Try again or download the result as JSON.");
    } finally {
      setExporting(false);
    }
  }

  return (
    <div className="result-chart">
      {!chart && <p role="status">Loading chart…</p>}
      <div
        ref={host}
        role="img"
        aria-label={
          chart
            ? chart.kind +
              " chart of " +
              axisTitle(chart.y) +
              " by " +
              axisTitle(chart.x)
            : "Loading chart"
        }
      />
      {chart && (
        <>
          <p>
            {axisTitle(chart.y)} by {axisTitle(chart.x)} · {chart.points.length}{" "}
            of {result.rows.length} saved points · 40-point maximum
            {limit && " · SQL limit " + limit}
          </p>
          <button
            className="secondary"
            type="button"
            disabled={exporting}
            onClick={() => void exportImage()}
          >
            {exporting ? "Exporting…" : "Download PNG"}
          </button>
          {error && <p role="alert">{error}</p>}
        </>
      )}
    </div>
  );
}

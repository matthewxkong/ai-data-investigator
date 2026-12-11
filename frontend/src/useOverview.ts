import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  checkApi,
  inspectDataset,
  latestDataset,
  type Overview,
  uploadSample,
} from "./api";
import { sampleSales } from "./sample";

export type Connection = "checking" | "connected" | "unavailable";

type OverviewState =
  | { kind: "loading"; sample: boolean }
  | { kind: "empty" }
  | { kind: "error"; message: string }
  | { kind: "ready"; overview: Overview };

export function useOverview() {
  const [state, setState] = useState<OverviewState>({
    kind: "loading",
    sample: false,
  });
  const [connection, setConnection] = useState<Connection>("checking");
  const activeRequest = useRef<AbortController | null>(null);

  const load = useCallback(async (sample: boolean) => {
    activeRequest.current?.abort();
    const controller = new AbortController();
    activeRequest.current = controller;
    const { signal } = controller;
    setConnection("checking");
    setState({ kind: "loading", sample });

    let connected = false;
    try {
      await checkApi(signal);
      if (signal.aborted) return;
      connected = true;
      setConnection("connected");

      const dataset = sample
        ? await uploadSample(sampleSales, signal)
        : await latestDataset(signal);
      if (signal.aborted) return;
      if (!dataset) {
        setState({ kind: "empty" });
        return;
      }

      const overview = await inspectDataset(dataset, signal);
      if (!signal.aborted) setState({ kind: "ready", overview });
    } catch (error) {
      if (signal.aborted) return;
      if (!connected) setConnection("unavailable");
      setState({
        kind: "error",
        message:
          error instanceof ApiError
            ? error.message
            : "The dataset overview could not load.",
      });
    }
  }, []);

  useEffect(() => {
    void load(false);
    return () => activeRequest.current?.abort();
  }, [load]);

  return { state, connection, load };
}

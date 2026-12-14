import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  checkApi,
  type Dataset,
  deleteDataset,
  inspectDataset,
  listDatasets,
  type Overview,
  uploadCsv,
} from "./api";

type Inspection =
  | { dataset: Dataset; kind: "error"; message: string }
  | { dataset: Dataset; kind: "ready"; overview: Overview };
type Operation =
  | { kind: "upload"; name: string; sent: number; size: number }
  | { kind: "delete" };
type Notice = { message: string; error?: boolean; retryDelete?: Dataset };

function messageFor(error: unknown, fallback: string) {
  return error instanceof ApiError ? error.message : fallback;
}

export function useDatasetWorkspace() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [selectedId, select] = useState<string | null>(null);
  const [connection, setConnection] = useState<
    "checking" | "connected" | "unavailable"
  >("checking");
  const [refreshing, setRefreshing] = useState(true);
  const [listError, setListError] = useState<string>();
  const [inspection, setInspection] = useState<Inspection>();
  const [inspectionAttempt, setInspectionAttempt] = useState(0);
  const [operation, setOperation] = useState<Operation>();
  const [notice, setNotice] = useState<Notice>();
  const listRequest = useRef<AbortController | null>(null);
  const mutation = useRef<AbortController | null>(null);

  const selected =
    datasets.find((dataset) => dataset.id === selectedId) ?? datasets[0];

  const refresh = useCallback(async () => {
    if (mutation.current) return;
    listRequest.current?.abort();
    const controller = new AbortController();
    listRequest.current = controller;
    const { signal } = controller;
    setRefreshing(true);
    setListError(undefined);
    setConnection("checking");
    let connected = false;
    try {
      await checkApi(signal);
      if (signal.aborted) return;
      connected = true;
      setConnection("connected");
      const updated = await listDatasets(signal);
      if (!signal.aborted) setDatasets(updated);
    } catch (error) {
      if (signal.aborted) return;
      if (!connected) setConnection("unavailable");
      setListError(messageFor(error, "The dataset list could not load."));
    } finally {
      if (!signal.aborted) {
        listRequest.current = null;
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => {
      listRequest.current?.abort();
      const controller = mutation.current;
      mutation.current = null;
      controller?.abort();
    };
  }, [refresh]);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    const { signal } = controller;
    inspectDataset(selected, signal).then(
      (overview) => {
        if (!signal.aborted)
          setInspection({ dataset: selected, kind: "ready", overview });
      },
      (error) => {
        if (!signal.aborted)
          setInspection({
            dataset: selected,
            kind: "error",
            message: messageFor(error, "The dataset overview could not load."),
          });
      },
    );
    return () => controller.abort();
  }, [selected, inspectionAttempt]);

  function retryInspection() {
    setInspection(undefined);
    setInspectionAttempt((attempt) => attempt + 1);
  }

  async function upload(file: File) {
    if (mutation.current || listRequest.current) return false;
    const controller = new AbortController();
    mutation.current = controller;
    setNotice(undefined);
    setOperation({ kind: "upload", name: file.name, sent: 0, size: file.size });
    try {
      const imported = await uploadCsv(file, controller.signal, (sent) => {
        if (controller.signal.aborted) return;
        setOperation({
          kind: "upload",
          name: file.name,
          sent,
          size: file.size,
        });
      });
      if (controller.signal.aborted) return false;
      setDatasets((current) => [
        imported,
        ...current.filter(({ id }) => id !== imported.id),
      ]);
      select(imported.id);
      setNotice({ message: `Imported ${imported.name}.` });
      return true;
    } catch (error) {
      if (mutation.current === controller) {
        setNotice(
          controller.signal.aborted
            ? {
                message:
                  "Upload canceled. Refresh to check whether the server finished importing.",
              }
            : {
                error: true,
                message: messageFor(error, "The CSV could not be uploaded."),
              },
        );
      }
      return false;
    } finally {
      if (mutation.current === controller) {
        mutation.current = null;
        setOperation(undefined);
      }
    }
  }

  async function remove(dataset: Dataset) {
    if (mutation.current || listRequest.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setNotice(undefined);
    setOperation({ kind: "delete" });
    function removeFromList() {
      setDatasets((current) => current.filter(({ id }) => id !== dataset.id));
      select((id) => (id === dataset.id ? null : id));
      setInspection((current) =>
        current?.dataset.id === dataset.id ? undefined : current,
      );
    }
    try {
      await deleteDataset(dataset, controller.signal);
      if (controller.signal.aborted) return;
      removeFromList();
      setNotice({ message: `Deleted ${dataset.name}.` });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "delete_pending") {
        removeFromList();
        setNotice({
          error: true,
          message: error.message,
          retryDelete: dataset,
        });
      } else if (error instanceof ApiError && error.status === 404) {
        removeFromList();
        setNotice({ message: `${dataset.name} is already unavailable.` });
      } else {
        setNotice({
          error: true,
          message: messageFor(error, "The dataset could not be deleted."),
        });
      }
    } finally {
      if (mutation.current === controller) {
        mutation.current = null;
        setOperation(undefined);
      }
    }
  }

  return {
    datasets,
    selected,
    select,
    connection,
    refreshing,
    listError,
    refresh,
    inspection: inspection?.dataset === selected ? inspection : undefined,
    retryInspection,
    operation,
    notice,
    upload,
    remove,
    cancelUpload: () => mutation.current?.abort(),
  };
}

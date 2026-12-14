import { useRef } from "react";
import type { Dataset } from "./api";

const date = new Intl.DateTimeFormat(undefined, {
  dateStyle: "medium",
  timeStyle: "short",
});

type PickerProps = {
  datasets: Dataset[];
  selected: Dataset;
  busy: boolean;
  onSelect: (id: string) => void;
  onDelete: (dataset: Dataset) => void;
};

export function DatasetPicker({
  datasets,
  selected,
  busy,
  onSelect,
  onDelete,
}: PickerProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  return (
    <section
      className="panel panel-heading dataset-picker"
      aria-label="Manage session datasets"
    >
      <label>
        <span>Current dataset</span>
        <select
          value={selected.id}
          onChange={(event) => onSelect(event.currentTarget.value)}
          disabled={busy}
        >
          {datasets.map((dataset) => (
            <option key={dataset.id} value={dataset.id}>
              {dataset.name} · {date.format(new Date(dataset.created_at))} ·{" "}
              {dataset.version.slice(0, 8)}
            </option>
          ))}
        </select>
      </label>
      <button
        type="button"
        className="danger"
        disabled={busy}
        onClick={() => dialog.current?.showModal()}
      >
        Delete dataset
      </button>
      <dialog ref={dialog} aria-labelledby="delete-title">
        <h2 id="delete-title">Delete {selected.name}?</h2>
        <p>
          This permanently removes the CSV, its profile, and any investigations
          for this dataset.
        </p>
        <div className="dataset-actions">
          <button
            type="button"
            className="secondary"
            onClick={() => dialog.current?.close()}
          >
            Keep dataset
          </button>
          <button
            type="button"
            className="danger"
            onClick={() => {
              dialog.current?.close();
              onDelete(selected);
            }}
          >
            Delete permanently
          </button>
        </div>
      </dialog>
    </section>
  );
}

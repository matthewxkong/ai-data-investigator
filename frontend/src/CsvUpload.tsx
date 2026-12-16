import { useState } from "react";
import { sampleSales } from "./sample";

const MAX_UPLOAD_BYTES = 25_000_000;
const fileSize = new Intl.NumberFormat();

export function validateCsvFile(
  file: Pick<File, "name" | "size">,
): string | undefined {
  const name = file.name.trim().normalize("NFC");
  if (!name.toLowerCase().endsWith(".csv"))
    return "Choose a file with a .csv extension.";
  if (
    Array.from(name).length > 255 ||
    [...name].some(
      (character) =>
        character.charCodeAt(0) < 32 || character === "/" || character === "\\",
    )
  ) {
    return "Use a CSV filename without directory components and at most 255 characters.";
  }
  if (file.size === 0) return "The CSV is empty.";
  if (file.size > MAX_UPLOAD_BYTES)
    return "The CSV exceeds the 25 MB upload limit.";
}

type UploadProps = {
  busy: boolean;
  progress?: { name: string; sent: number; size: number };
  onUpload: (file: File) => Promise<boolean>;
  onCancel: () => void;
  showSample: boolean;
};

export function CsvUpload({
  busy,
  progress,
  onUpload,
  onCancel,
  showSample,
}: UploadProps) {
  const [file, setFile] = useState<File>();
  const [error, setError] = useState<string>();
  const [dragging, setDragging] = useState(false);

  function choose(files: FileList | null) {
    if (!files?.length) return;
    if (files.length !== 1) {
      setError("Choose one CSV at a time.");
      setFile(undefined);
      return;
    }
    const candidate = files[0];
    const issue = validateCsvFile(candidate);
    setError(issue);
    setFile(issue ? undefined : candidate);
  }

  async function submit(candidate: File) {
    setError(undefined);
    if (await onUpload(candidate)) setFile(undefined);
  }

  return (
    <section
      className="panel panel-heading upload-panel"
      aria-labelledby="upload-title"
    >
      <h2 id="upload-title">Upload CSV</h2>
      <p id="upload-hint">
        UTF-8 CSV up to 25 MB. Choose a file or drop it below.
      </p>
      <div
        className={`drop-zone${dragging ? " dragging" : ""}`}
        onDragOver={(event) => {
          if (!event.dataTransfer.types.includes("Files")) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = busy ? "none" : "copy";
          if (!busy) setDragging(true);
        }}
        onDragLeave={(event) => {
          if (
            event.relatedTarget instanceof Node &&
            event.currentTarget.contains(event.relatedTarget)
          )
            return;
          setDragging(false);
        }}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          if (!busy) choose(event.dataTransfer.files);
        }}
      >
        <label className="file-picker">
          <span>Choose CSV</span>
          <input
            type="file"
            accept=".csv,text/csv"
            disabled={busy}
            aria-describedby="upload-hint"
            onChange={(event) => {
              choose(event.currentTarget.files);
              event.currentTarget.value = "";
            }}
          />
        </label>
        {file && (
          <p role="status" className="selected-file">
            <strong>{file.name}</strong> · {fileSize.format(file.size)} bytes
          </p>
        )}
        {error && (
          <p role="alert" className="action-error">
            {error}
          </p>
        )}
      </div>
      {progress ? (
        <div className="upload-progress">
          <span role="status">
            {progress.sent === progress.size
              ? `Importing ${progress.name}…`
              : `Uploading ${progress.name}…`}
          </span>
          {progress.sent < progress.size ? (
            <progress
              aria-label="CSV upload progress"
              value={progress.sent}
              max={progress.size}
            />
          ) : (
            <progress aria-label="CSV import in progress" />
          )}
          <button type="button" className="secondary" onClick={onCancel}>
            Cancel upload
          </button>
        </div>
      ) : (
        <div className="dataset-actions">
          <button
            type="button"
            className="primary"
            disabled={busy || !file}
            onClick={() => file && void submit(file)}
          >
            Upload file
          </button>
          {showSample && (
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={() =>
                void submit(
                  new File([sampleSales], "sample-sales.csv", {
                    type: "text/csv",
                  }),
                )
              }
            >
              Load sales sample
            </button>
          )}
        </div>
      )}
    </section>
  );
}

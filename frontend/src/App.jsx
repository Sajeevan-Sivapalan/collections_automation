import { useCallback, useRef, useState } from "react";
import "./App.css";

const API_BASE = import.meta.env.VITE_API_URL || "";

async function uploadAndProcess(file) {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch(`${API_BASE}/api/upload-and-process`, {
    method: "POST",
    body: form,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data.detail;
    const msg =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((d) => d.msg).join(", ")
          : data.error || res.statusText || "Upload failed";
    throw new Error(msg);
  }
  return data;
}

function formatAmount(n) {
  if (n == null || Number.isNaN(Number(n))) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
  }).format(Number(n));
}

export default function App() {
  const inputRef = useRef(null);
  const [dragOver, setDragOver] = useState(false);
  const [file, setFile] = useState(null);
  const [phase, setPhase] = useState("idle");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  const pickFile = useCallback((f) => {
    if (!f) return;
    const name = f.name.toLowerCase();
    if (!name.endsWith(".xlsx") && !name.endsWith(".xls")) {
      setError("Please upload an Excel file (.xlsx or .xls).");
      setPhase("error");
      return;
    }
    setFile(f);
    setError(null);
    setResult(null);
    setPhase("idle");
  }, []);

  const onDrop = useCallback(
    (e) => {
      e.preventDefault();
      setDragOver(false);
      pickFile(e.dataTransfer?.files?.[0]);
    },
    [pickFile]
  );

  const submit = async () => {
    if (!file) return;
    setPhase("uploading");
    setError(null);
    setResult(null);
    try {
      const data = await uploadAndProcess(file);
      if (data.status === "failed") {
        throw new Error(data.error || data.message || "Preprocessing failed");
      }
      setResult(data);
      setPhase("done");
    } catch (err) {
      setError(err.message || String(err));
      setPhase("error");
    }
  };

  const reset = () => {
    setFile(null);
    setResult(null);
    setError(null);
    setPhase("idle");
    if (inputRef.current) inputRef.current.value = "";
  };

  return (
    <div className="page">
      <div className="bg-grid" aria-hidden />
      <div className="bg-orb bg-orb-a" aria-hidden />
      <div className="bg-orb bg-orb-b" aria-hidden />

      <header className="hero">
        <p className="eyebrow">Accounts Receivable</p>
        <h1>
          Collections <em>upload</em>
        </h1>
        <p className="subtitle">
          Upload your AR Excel extract and run the full collections pipeline:
          preprocess, Gemini classification, and reminder emails (TEST_MODE writes drafts).
        </p>
      </header>

      <main className="card">
        <div
          className={`dropzone ${dragOver ? "dropzone--active" : ""} ${file ? "dropzone--has-file" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={onDrop}
          onClick={() => inputRef.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") inputRef.current?.click();
          }}
        >
          <input
            ref={inputRef}
            type="file"
            accept=".xlsx,.xls"
            className="dropzone-input"
            onChange={(e) => pickFile(e.target.files?.[0])}
          />
          <div className="dropzone-icon">
            <svg width="48" height="48" viewBox="0 0 24 24" fill="none" aria-hidden>
              <path
                d="M12 16V4m0 0l-4 4m4-4l4 4M4 17v2a2 2 0 002 2h12a2 2 0 002-2v-2"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </div>
          {file ? (
            <>
              <p className="dropzone-title">{file.name}</p>
              <p className="dropzone-hint">
                {(file.size / 1024).toFixed(1)} KB · click to replace
              </p>
            </>
          ) : (
            <>
              <p className="dropzone-title">Drop your Excel file here</p>
              <p className="dropzone-hint">
                or click to browse · .xlsx / .xls · sheet AR_Data
              </p>
            </>
          )}
        </div>

        <div className="actions">
          <button
            type="button"
            className="btn btn-primary"
            disabled={!file || phase === "uploading"}
            onClick={submit}
          >
            {phase === "uploading" ? (
              <>
                <span className="spinner" aria-hidden />
                Running pipeline…
              </>
            ) : (
              "Upload & run pipeline"
            )}
          </button>
          {(file || result || error) && phase !== "uploading" && (
            <button type="button" className="btn btn-ghost" onClick={reset}>
              Clear
            </button>
          )}
        </div>

        {phase === "error" && error && (
          <div className="alert alert-error" role="alert">
            <strong>Something went wrong</strong>
            <p>{error}</p>
          </div>
        )}

        {phase === "done" && result && (
          <section className="result" aria-live="polite">
            <div className="alert alert-success">
              <strong>{result.message}</strong>
              <p className="meta">
                Upload ID: <code>{result.upload_id}</code>
              </p>
            </div>

            {result.stats && (
              <div className="stats">
                <div className="stat">
                  <span className="stat-value">{result.stats.rows_eligible}</span>
                  <span className="stat-label">Eligible invoices</span>
                </div>
                {result.buckets && (
                  <div className="stat">
                    <span className="stat-value">
                      {(result.buckets.initial ?? 0) +
                        (result.buckets.first ?? 0) +
                        (result.buckets.second ?? 0) +
                        (result.buckets.third ?? 0) +
                        (result.buckets.escalation ?? 0)}
                    </span>
                    <span className="stat-label">In reminder queues</span>
                  </div>
                )}
              </div>
            )}

            {result.buckets && (
              <ul className="bucket-list">
                <li>Initial (4d): {result.buckets.initial}</li>
                <li>1st (6d): {result.buckets.first}</li>
                <li>2nd (8d): {result.buckets.second}</li>
                <li>3rd (10d): {result.buckets.third}</li>
                <li>Escalation (&gt;10d): {result.buckets.escalation}</li>
                <li>Ignored this run: {result.buckets.ignored}</li>
              </ul>
            )}

            {result.pipeline?.action_counts &&
              Object.keys(result.pipeline.action_counts).length > 0 && (
                <ul className="bucket-list">
                  <li>
                    <strong>Pipeline outcomes</strong> (run{" "}
                    <code>{result.pipeline.pipeline_run_id?.slice(0, 8)}…</code>)
                  </li>
                  {Object.entries(result.pipeline.action_counts).map(([action, count]) => (
                    <li key={action}>
                      {action}: {count}
                    </li>
                  ))}
                </ul>
              )}

            {result.csv_files?.length > 0 && (
              <p className="csv-note">
                Wrote {result.csv_files.length} files under <code>outputs/</code> including{" "}
                <code>action_log.csv</code>.
              </p>
            )}

            {result.preview?.length > 0 && (
              <div className="preview-wrap">
                <h3>Preview (first rows)</h3>
                <div className="table-scroll">
                  <table className="preview-table">
                    <thead>
                      <tr>
                        <th>Invoice</th>
                        <th>Customer</th>
                        <th>Amount</th>
                        <th>Due</th>
                        <th>Aging</th>
                      </tr>
                    </thead>
                    <tbody>
                      {result.preview.map((row, i) => (
                        <tr key={row.document_number || i}>
                          <td>{row.document_number}</td>
                          <td>{row.customer_name}</td>
                          <td>{formatAmount(row.invoice_amount)}</td>
                          <td>{row.due_date}</td>
                          <td>{row.aging_days}d</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </section>
        )}
      </main>

      <footer className="footer">
        <span>Upload →</span> <code>uploads/</code>
        <span> · bucket CSVs →</span> <code>outputs/</code>
        <span> · full pipeline (action log) →</span> <code>python main.py</code>
      </footer>
    </div>
  );
}

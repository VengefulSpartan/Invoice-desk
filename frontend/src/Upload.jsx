import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

export default function Upload({ ai, onClose, onDone }) {
  const dialog = useRef(null);
  const [samples, setSamples] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { dialog.current.showModal(); api("/samples").then(setSamples).catch((e) => setError(e.message)); }, []);

  async function send(path, form) {
    setBusy(true);
    setError("");
    try { onDone((await api(path, { method: "POST", form })).id); } catch (e) { setError(e.message); setBusy(false); }
  }
  function sendFile(file) {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    send("/invoices", form);
  }

  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="upload-title">
      <h2 id="upload-title">Add an invoice</h2>
      {ai !== "on" && <p className="hint">{ai === "off" ? "AI reading is off in this copy" : "The AI budget for today is used up"}, so only digital PDFs in familiar layouts can be read well.</p>}
      <h3>Try a sample</h3>
      <div className="samples">
        {samples.map((s) => <button key={s.file} className="button quiet" disabled={busy} onClick={() => send(`/samples/${s.file}`)}>{s.label}</button>)}
      </div>
      <h3>Or use your own file</h3>
      <label className={`drop ${busy ? "busy" : ""}`} onDragOver={(e) => e.preventDefault()} onDrop={(e) => { e.preventDefault(); if (!busy) sendFile(e.dataTransfer.files[0]); }}>
        <input type="file" accept=".pdf,.png,.jpg,.jpeg" disabled={busy} onChange={(e) => { sendFile(e.target.files[0]); e.target.value = ""; }} />
        <span>{busy ? "Uploading…" : "Choose a file or drop it here"}</span>
        <small>PDF, PNG or JPG, up to 3 MB and 3 pages</small>
      </label>
      <p className="note">This is a public demo, so please do not upload real invoices. {ai === "on" && "Files are sent to Google Gemini for reading. "}Uploads are deleted automatically within a few days.</p>
      {error && <p className="error" role="alert">{error}</p>}
      <button className="link" onClick={() => dialog.current.close()}>Close</button>
    </dialog>
  );
}

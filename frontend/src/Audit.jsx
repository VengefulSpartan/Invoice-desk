import { useEffect, useState } from "react";
import { api } from "./api.js";

const describe = {
  received: (d) => `received ${d.file}`,
  read: (d) => `read the invoice with ${d.reader === "gemini" ? "Gemini" : "text rules"}`,
  "could not read": (d) => `could not read the invoice: ${d.reason}`,
  "asked to read again": () => "asked to read it again",
  corrected: (d) => `changed ${d.field.replace(/^lines\.(\d+)\.(.*)/, (_, i, f) => `line ${Number(i) + 1} ${f}`).replaceAll("_", " ")} from ${d.before ?? "nothing"} to ${d.after ?? "nothing"}`,
  accepted: (d) => `accepted "${d.problem}": ${d.reason}`,
  approved: () => "approved it",
  rejected: (d) => `rejected it: ${d.reason}`,
  "asked supplier": () => "asked the supplier about it",
  exported: (d) => `exported it as ${d.reference}`,
};

export default function Audit() {
  const [log, setLog] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => { api("/audit").then(setLog).catch((e) => setError(e.message)); }, []);
  if (!log) return <p className="message" role={error ? "alert" : "status"}>{error || "Loading activity…"}</p>;
  return (
    <section className="audit">
      <a className="back" href="#/">All invoices</a>
      <h1>Activity log</h1>
      <p className={log.intact ? "intact" : "error"}>{log.intact ? "Checked: no entry has been changed or removed." : "Warning: an entry has been changed or removed."}</p>
      <p className="note">Each entry carries a fingerprint of the one before it, so a later edit shows up here.</p>
      <ol>
        {log.rows.map((r) => (
          <li key={r.id}>
            <time dateTime={r.at}>{new Date(r.at).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })}</time>
            <span><strong>{r.actor}</strong> {describe[r.action]?.(r.detail) ?? r.action}{r.invoice_id && <> · <a href={`#/${r.invoice_id}`}>#{r.invoice_id}</a></>}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

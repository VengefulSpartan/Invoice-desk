import { useState } from "react";
import { money, STATUS } from "./api.js";

const FILTERS = { open: ["reading", "failed", "review", "waiting"], ready: ["ready"], done: ["approved", "exported", "rejected"] };
const NAMES = { open: "To resolve", ready: "Ready", done: "Done", all: "All" };

export default function Queue({ invoices, selected }) {
  const [filter, setFilter] = useState("open");
  const [problem, setProblem] = useState("");
  const inFilter = (i, f) => f === "all" || FILTERS[f].includes(i.status);
  const kinds = [...new Map(invoices.flatMap((i) => i.problems).map((p) => [p.code, p.title.replace(/^Line \d+ /, "Line ")])).entries()]
    .sort((a, b) => a[1].localeCompare(b[1]));
  const shown = invoices.filter((i) => inFilter(i, filter) && (!problem || i.problems.some((p) => p.code === problem)));
  const atRisk = invoices.filter((i) => inFilter(i, "open")).reduce((sum, i) => sum + Number(i.impact), 0);

  return (
    <aside className="queue" aria-label="Invoices">
      <p className="risk"><strong>{money(atRisk)}</strong> at risk in open problems</p>
      <div className="tabs" role="group" aria-label="Filter by progress">
        {Object.keys(NAMES).map((f) => (
          <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}>{NAMES[f]} <span>{invoices.filter((i) => inFilter(i, f)).length}</span></button>
        ))}
      </div>
      <label className="problem-filter">Problem
        <select value={problem} onChange={(e) => setProblem(e.target.value)}>
          <option value="">Any</option>
          {kinds.map(([code, title]) => <option key={code} value={code}>{title}</option>)}
        </select>
      </label>
      <ul>
        {shown.map((i) => (
          <li key={i.id}>
            <a href={`#/${i.id}`} aria-current={i.id === selected ? "page" : undefined}>
              <span className="who">{i.supplier ?? (i.status === "reading" ? "New invoice" : "Unknown supplier")}</span>
              <span className="amount">{money(i.total)}</span>
              <span className="ref">#{i.id} · {i.number ?? (["reading", "failed"].includes(i.status) ? i.filename : "no number")}</span>
              <span className={`state ${i.status}`}>
                {i.status === "review" ? i.problems[0]?.title + (i.problems.length > 1 ? ` +${i.problems.length - 1}` : "") : STATUS[i.status]}
              </span>
            </a>
          </li>
        ))}
        {!shown.length && <li className="empty">No invoices here.</li>}
      </ul>
    </aside>
  );
}

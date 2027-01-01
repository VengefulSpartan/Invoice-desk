import { useCallback, useEffect, useState } from "react";
import { api, day, money, STATUS } from "./api.js";

const HEADER = [["supplier_name", "Supplier"], ["supplier_gstin", "GSTIN"], ["invoice_number", "Invoice number"], ["invoice_date", "Invoice date", day],
  ["po_number", "Purchase order"], ["bank_account", "Pay to account"], ["subtotal", "Before GST", money], ["tax_total", "GST", money], ["total", "Total", money]];
const COLUMNS = [["description", "Item"], ["quantity", "Qty"], ["unit_price", "Price", money], ["gst_rate", "GST %"], ["amount", "Amount", money]];
const READERS = { gemini: "Read by Gemini", rules: "Read by text rules (no AI)", sample: "Sample data, filled in beforehand" };

export default function Invoice({ id, status, role, onChange }) {
  const [inv, setInv] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [focus, setFocus] = useState(null); // the field being pointed at, highlighted on the document
  const [email, setEmail] = useState(null);

  const load = useCallback(() => api(`/invoices/${id}`).then(setInv), [id]);
  useEffect(() => { load().catch((e) => setError(e.message)); }, [load, status]);

  // Run one action, then show the fresh state. Returns true if it worked.
  async function act(path, body) {
    setBusy(true);
    setError("");
    let ok = true;
    try { await api(`/invoices/${id}/${path}`, { method: "POST", body: body ?? {} }); } catch (e) { ok = false; setError(e.message); }
    try { await Promise.all([load(), onChange()]); } catch (e) { setError(e.message); }
    setBusy(false);
    return ok;
  }
  async function draftEmail() {
    setBusy(true);
    setError("");
    try { setEmail(await api(`/invoices/${id}/email`)); } catch (e) { setError(e.message); }
    setBusy(false);
  }

  if (!inv) return <p className="message" role={error ? "alert" : "status"}>{error || "Loading invoice…"}</p>;
  if (!inv.reader) return <Unread inv={inv} failed={inv.status === "failed" || status === "failed"} error={error} busy={busy} onRetry={() => act("read-again")} />;
  const isOpen = ["review", "ready", "waiting"].includes(inv.status);
  const open = inv.problems.filter((p) => !p.accepted_by);
  const accepted = inv.problems.filter((p) => p.accepted_by);

  return (
    <article className="invoice">
      <header>
        <a className="back" href="#/">All invoices</a>
        <h1>{inv.data.supplier_name ?? "Unknown supplier"}</h1>
        <p><span className={`state ${inv.status}`}>{STATUS[inv.status]}</span> #{inv.id} · {inv.data.invoice_number ?? "no number"} · <strong>{money(inv.data.total)}</strong></p>
        <div className="actions">
          {isOpen && <button className="button" disabled={busy || inv.status !== "ready"} onClick={() => act("approve")}>Approve</button>}
          {inv.status === "approved" && <button className="button" disabled={busy} onClick={() => act("export")}>Export to accounts</button>}
          {isOpen && open.length > 0 && <button className="button quiet" disabled={busy} onClick={draftEmail}>Draft email to supplier</button>}
          {isOpen && <WithReason label="Reject" verb="Reject invoice" busy={busy} onSubmit={(reason) => act("reject", { reason })} />}
        </div>
        {isOpen && open.length > 0 && <p className="hint">Resolve {open.length === 1 ? "the open problem" : `all ${open.length} open problems`} to approve this invoice.</p>}
        {error && <p className="error" role="alert">{error}</p>}
      </header>

      <div className="columns">
        <Document inv={inv} open={open} focus={focus} />
        <div className="details">
          <section>
            <h2>{open.length ? `${open.length} open problem${open.length > 1 ? "s" : ""}` : "No open problems"}</h2>
            {!inv.problems.length && <p>It matches the purchase order, the delivery record and the supplier's details.</p>}
            {[...open, ...accepted].map((p) => (
              <div key={p.id} className={`problem ${p.severity} ${p.accepted_by ? "accepted" : ""}`} onMouseEnter={() => setFocus(p.field)} onMouseLeave={() => setFocus(null)}>
                <h3>{p.title}{Number(p.impact) > 0 && <span>{money(p.impact)}</span>}</h3>
                <p>{p.detail}</p>
                {p.accepted_by
                  ? <p className="fix">Accepted by {p.accepted_by}: {p.accepted_reason}</p>
                  : <>
                    <p className="fix"><strong>Suggested:</strong> {p.suggestion}</p>
                    {isOpen && (p.can_accept
                      ? p.needs_manager && role !== "manager"
                        ? <p className="note">A manager can accept this.</p>
                        : <WithReason label="Accept anyway" verb="Accept" busy={busy} onSubmit={(reason) => act(`problems/${p.id}/accept`, { reason })} />
                      : <p className="note">Correct the value or reject the invoice.</p>)}
                  </>}
              </div>
            ))}
          </section>

          {email && <Email email={email} busy={busy} onClose={() => setEmail(null)} onSent={inv.status === "review" ? async () => { if (await act("wait")) setEmail(null); } : null} />}

          <section>
            <h2>What the invoice says</h2>
            <p className="note">{READERS[inv.reader]}{isOpen && ". Select a value to correct it."}</p>
            <dl className="fields">
              {HEADER.map(([name, label, show]) => (
                <div key={name} onMouseEnter={() => setFocus(name)} onMouseLeave={() => setFocus(null)}>
                  <dt>{label}</dt>
                  <dd><Value label={label} value={inv.data[name]} original={inv.read_data[name]} show={show} date={name === "invoice_date"} editable={isOpen && !busy}
                    bad={open.some((p) => p.field === name)} onSave={(value) => act("correct", { field: name, value })} /></dd>
                </div>
              ))}
            </dl>
            <div className="scroll">
              <table>
                <thead><tr>{COLUMNS.map(([k, label]) => <th key={k} scope="col">{label}</th>)}</tr></thead>
                <tbody>
                  {inv.data.lines.map((line, i) => (
                    <tr key={i} className={open.some((p) => p.field === `lines.${i}`) ? "bad" : ""} onMouseEnter={() => setFocus(`lines.${i}`)} onMouseLeave={() => setFocus(null)}>
                      {COLUMNS.map(([k, label, show]) => (
                        <td key={k}><Value label={`${label}, line ${i + 1}`} value={line[k]} original={inv.read_data.lines[i]?.[k]} show={show} editable={isOpen && !busy}
                          onSave={(value) => act("correct", { field: `lines.${i}.${k}`, value })} /></td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {isOpen && <div><button className="button quiet small" disabled={busy} onClick={() => act("correct", { field: `lines.${inv.data.lines.length}.description`, value: "New item" })}>Add a line</button></div>}
          </section>
          {inv.order && <Order order={inv.order} />}
          {inv.voucher && <Voucher voucher={inv.voucher} />}
        </div>
      </div>
    </article>
  );
}

function Unread({ inv, failed, error, busy, onRetry }) {
  return (
    <article className="invoice">
      <header>
        <a className="back" href="#/">All invoices</a>
        <h1>{failed ? "This invoice could not be read" : "Reading the invoice…"}</h1>
        <p role="status">{failed ? inv.read_error ?? "It took too long." : "This usually takes a few seconds. You can carry on with other invoices."}</p>
        {failed && <div className="actions"><button className="button" disabled={busy} onClick={onRetry}>Try again</button></div>}
        {error && <p className="error" role="alert">{error}</p>}
      </header>
      <div className="columns"><Document inv={inv} open={[]} /></div>
    </article>
  );
}

function Document({ inv, open, focus }) {
  const flagged = new Set(open.map((p) => p.field));
  return (
    <figure className="document">
      <div>
        <img src={`/api/invoices/${inv.id}/preview.png`} alt={`Picture of the invoice from ${inv.data.supplier_name ?? "an unknown supplier"}`} />
        {Object.entries(inv.boxes).filter(([f]) => flagged.has(f) || f === focus).map(([f, b]) => (
          <span key={f} className={`box ${flagged.has(f) ? "bad" : ""} ${f === focus ? "focus" : ""}`}
            style={{ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` }} />
        ))}
      </div>
      <figcaption>{inv.filename}{inv.reader && !Object.keys(inv.boxes).length && ". Highlights are not available for pictures."}</figcaption>
    </figure>
  );
}

/** A value that turns into a text box when it is selected. */
function Value({ label, value, original, show = (v) => v ?? "–", date, bad, editable, onSave }) {
  const [draft, setDraft] = useState(null);
  const changed = String(value ?? "") !== String(original ?? "");
  const text = <>{show(value)}{changed && <small title={`The reader returned ${original ?? "nothing"}`}> corrected</small>}</>;
  if (draft === null) {
    return editable
      ? <button className={`value ${bad ? "bad" : ""}`} aria-label={`Correct ${label}: ${show(value)}`} onClick={() => setDraft(value ?? "")}>{text}</button>
      : <span className={bad ? "bad" : ""}>{text}</span>;
  }
  return (
    <form className="edit" onSubmit={async (e) => { e.preventDefault(); if (draft === String(value ?? "") || await onSave(draft)) setDraft(null); }}
      onKeyDown={(e) => e.key === "Escape" && setDraft(null)}>
      <input autoFocus type={date ? "date" : "text"} aria-label={label} value={draft} onChange={(e) => setDraft(e.target.value)} />
      <button className="button small">Save</button>
      <button type="button" className="link" onClick={() => setDraft(null)}>Cancel</button>
    </form>
  );
}

function WithReason({ label, verb, busy, onSubmit }) {
  const [reason, setReason] = useState(null);
  if (reason === null) return <button className="button quiet small" disabled={busy} onClick={() => setReason("")}>{label}</button>;
  return (
    <form className="edit reason" onSubmit={async (e) => { e.preventDefault(); if (await onSubmit(reason)) setReason(null); }}>
      <input autoFocus required minLength={3} maxLength={300} aria-label="Reason" placeholder="Reason, kept in the activity log" value={reason} onChange={(e) => setReason(e.target.value)} />
      <button className="button small" disabled={busy}>{verb}</button>
      <button type="button" className="link" onClick={() => setReason(null)}>Cancel</button>
    </form>
  );
}

function Email({ email, busy, onSent, onClose }) {
  const [copied, setCopied] = useState("");
  async function copy() {
    try { await navigator.clipboard.writeText(email.body); setCopied("Copied"); } catch { setCopied("Select the text and copy it"); }
  }
  return (
    <section className="email">
      <h2>Draft email</h2>
      <p className="note">To {email.to ?? "supplier (not on file)"} · {email.subject}. {email.writer === "gemini" ? "Written by Gemini, so please check it." : "Written from a template."} The app does not send it.</p>
      <pre>{email.body}</pre>
      <div className="actions">
        <button className="button small" onClick={copy}>{copied || "Copy text"}</button>
        {onSent && <button className="button quiet small" disabled={busy} onClick={onSent}>I sent it, wait for a reply</button>}
        <button className="link" onClick={onClose}>Close</button>
      </div>
    </section>
  );
}

function Order({ order }) {
  return (
    <section>
      <h2>What we ordered and received</h2>
      <p className="note">{order.number} with {order.supplier_name}, {day(order.ordered_on)}. {order.approved_by ? `Approved by ${order.approved_by}.` : "Not approved."}</p>
      <div className="scroll">
        <table>
          <thead><tr><th scope="col">Item</th><th scope="col">Ordered</th><th scope="col">Received</th><th scope="col">Agreed price</th><th scope="col">GST %</th></tr></thead>
          <tbody>{order.lines.map((l) => <tr key={l.item_code}><td>{l.description}</td><td>{l.quantity}</td><td>{l.received}</td><td>{money(l.unit_price)}</td><td>{l.gst_rate}</td></tr>)}</tbody>
        </table>
      </div>
    </section>
  );
}

function Voucher({ voucher }) {
  return (
    <section>
      <h2>Posted to accounts as {voucher.reference}</h2>
      <div className="scroll">
        <table>
          <thead><tr><th scope="col">Account</th><th scope="col">Debit</th><th scope="col">Credit</th></tr></thead>
          <tbody>{voucher.entries.map((e) => <tr key={e.account}><td>{e.account}</td><td>{e.debit ? money(e.debit) : ""}</td><td>{e.credit ? money(e.credit) : ""}</td></tr>)}</tbody>
        </table>
      </div>
      <p className="note">Download everything exported so far: <a href="/api/export?format=csv">CSV</a> or <a href="/api/export" target="_blank">JSON</a></p>
    </section>
  );
}

import { useCallback, useEffect, useState } from "react";
import { api, setRole } from "./api.js";
import Audit from "./Audit.jsx";
import Chat from "./Chat.jsx";
import Invoice from "./Invoice.jsx";
import Queue from "./Queue.jsx";
import Upload from "./Upload.jsx";

// The address after # decides what is shown: #/12 is invoice 12, #/log is the activity log.
const readPage = () => location.hash.replace("#/", "");

export default function App() {
  const [session, setSession] = useState(null);
  const [invoices, setInvoices] = useState([]);
  const [page, setPage] = useState(readPage);
  const [role, changeRole] = useState("clerk");
  const [panel, setPanel] = useState(null); // "upload", "chat" or null
  const [error, setError] = useState("");

  const refresh = useCallback(async () => setInvoices(await api("/invoices")), []);

  useEffect(() => {
    const onHash = () => setPage(readPage());
    addEventListener("hashchange", onHash);
    api("/session", { method: "POST" }).then(async (s) => { setSession(s); await refresh(); }).catch((e) => setError(e.message));
    return () => removeEventListener("hashchange", onHash);
  }, [refresh]);

  // Bills are read in the background, so look again every two seconds until all are done.
  const reading = invoices.some((i) => i.status === "reading");
  useEffect(() => {
    if (!reading) return;
    const timer = setInterval(() => refresh().catch(() => {}), 2000);
    return () => clearInterval(timer);
  }, [reading, refresh]);

  function pickRole(r) { setRole(r); changeRole(r); }

  async function startAgain() {
    try {
      await api("/session?fresh=true", { method: "POST" });
      location.hash = "";
      location.reload();
    } catch (e) { setError(e.message); }
  }

  if (error && !session) return <main className="message"><h1>Invoice Desk</h1><p role="alert">{error}</p></main>;
  if (!session) return <main className="message"><p>Setting up your demo workspace…</p></main>;

  const id = Number(page) || null;
  return (
    <div className={`app ${page ? "has-page" : ""}`}>
      <header className="top">
        <a className="brand" href="#/"><img src="/icon.svg" alt="" width="28" height="28" />Invoice Desk</a>
        <p className="demo-note">Demo. All companies and invoices are made up. <button className="link" onClick={startAgain}>Start again</button></p>
        <fieldset className="roles">
          <legend>Acting as</legend>
          {["clerk", "manager"].map((r) => (
            <label key={r}><input type="radio" name="role" checked={role === r} onChange={() => pickRole(r)} /><span>{r === "clerk" ? "Clerk" : "Manager"}</span></label>
          ))}
        </fieldset>
        <nav>
          <a className="button quiet" href="#/log">Activity log</a>
          <button className="button quiet" aria-expanded={panel === "chat"} onClick={() => setPanel(panel === "chat" ? null : "chat")}>Ask</button>
          <button className="button" onClick={() => setPanel("upload")}>Add invoice</button>
        </nav>
      </header>
      {error && <p className="error bar" role="alert">{error}</p>}
      <Queue invoices={invoices} selected={id} />
      <main className="page">
        {page === "log" ? <Audit /> : id ? <Invoice key={id} id={id} status={invoices.find((i) => i.id === id)?.status} role={role} onChange={refresh} /> : <Welcome invoices={invoices} />}
      </main>
      {panel === "upload" && <Upload ai={session.ai} onClose={() => setPanel(null)} onDone={async (newId) => { setPanel(null); await refresh(); location.hash = `#/${newId}`; }} />}
      {panel === "chat" && <Chat ai={session.ai} current={id} onClose={() => setPanel(null)} />}
    </div>
  );
}

function Welcome({ invoices }) {
  const story = (code) => invoices.find((i) => i.problems.some((p) => p.code === code));
  const picks = [["BANK_CHANGED", "A supplier's bank account has changed"], ["PRICE_TOO_HIGH", "A price is higher than agreed"], ["DUPLICATE", "The same bill has arrived twice"]]
    .map(([code, label]) => [story(code), label]).filter(([i]) => i);
  return (
    <section className="welcome">
      <h1>Find what is wrong with an invoice before you pay it</h1>
      <p>Each invoice is compared with its purchase order, the delivery record and the supplier's details. Pick one from the list, or start with one of these:</p>
      <ul>{picks.map(([i, label]) => <li key={i.id}><a href={`#/${i.id}`}>{label}</a></li>)}</ul>
    </section>
  );
}

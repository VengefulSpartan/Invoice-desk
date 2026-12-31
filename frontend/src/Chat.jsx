import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

export default function Chat({ ai, current, onClose }) {
  const [messages, setMessages] = useState([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "nearest" }); }, [messages, busy]);

  async function ask(question) {
    if (!question.trim() || busy) return;
    setText("");
    setBusy(true);
    setMessages((m) => [...m, { from: "you", body: question }]);
    try {
      const { reply } = await api("/chat", { method: "POST", body: { question } });
      setMessages((m) => [...m, { from: "assistant", body: reply }]);
    } catch (e) { setMessages((m) => [...m, { from: "error", body: e.message }]); }
    setBusy(false);
  }
  const ideas = [current ? `What is wrong with #${current}?` : "Which invoices need a manager?", "How much is waiting for approval?", "Which suppliers have problems?"];

  return (
    <aside className="chat" aria-label="Ask about your invoices">
      <header><h2>Ask about your invoices</h2><button className="link" onClick={onClose}>Close</button></header>
      <div className="messages" aria-live="polite">
        {ai !== "on" && <p className="hint">{ai === "off" ? "The chat needs AI, which is off in this copy." : "The AI budget for today is used up. The chat will be back tomorrow."} The checks and suggestions still work.</p>}
        {ai === "on" && !messages.length && <><p className="note">It can look things up, but it cannot approve or change anything.</p>
          {ideas.map((q) => <button key={q} className="button quiet small" onClick={() => ask(q)}>{q}</button>)}</>}
        {messages.map((m, i) => <p key={i} className={`bubble ${m.from}`}>{m.body}</p>)}
        {busy && <p className="note">Looking it up…</p>}
        <div ref={end} />
      </div>
      <form onSubmit={(e) => { e.preventDefault(); ask(text); }}>
        <input aria-label="Your question" placeholder="Ask a question" maxLength={500} value={text} disabled={ai !== "on"} onChange={(e) => setText(e.target.value)} />
        <button className="button small" disabled={busy || ai !== "on"}>Send</button>
      </form>
    </aside>
  );
}

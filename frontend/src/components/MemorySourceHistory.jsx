import React, { useEffect, useState } from "react";
import axios from "axios";
import MemoryHistorySearch, { HISTORY_CHANGED } from "./MemoryHistorySearch";
import { ControlField, DisclosurePanel } from "./ui/UiControls";

const API = "/api/memory-versions";
const PAGE = 10;
const periods = [
  [-1, "Until I delete them"], [7, "7 days"], [30, "30 days"], [90, "90 days"],
  [365, "1 year"], [1095, "3 years"], [1825, "5 years"], [0, "Off"],
];
const errorMessage = (error, fallback) =>
  typeof error?.response?.data?.detail === "string" ? error.response.data.detail : fallback;

export function MemoryHistoryPolicy() {
  const [open, setOpen] = useState(false);
  const [saved, setSaved] = useState(null);
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    if (!open) return;
    let current = true;
    setMessage("");
    setSaved(null);
    axios.get(API + "/policy").then(({ data }) => {
      if (current) { setSaved(data.days); setDraft(data.days); }
    }).catch((err) => {
      if (current) setMessage(errorMessage(err, "Could not load source history settings."));
    });
    return () => { current = false; };
  }, [open, revision]);
  const save = async () => {
    const prunes = draft !== -1 && (saved === -1 || draft < saved);
    if (prunes && !window.confirm(draft === 0
      ? "Delete all saved wording versions on this device and turn history off?"
      : `Permanently delete wording versions older than ${periods.find(([days]) => days === draft)[1]} on this device?`)) return;
    setBusy(true);
    try {
      const { data } = await axios.put(API + "/policy", { days: draft });
      setSaved(data.days);
      setDraft(data.days);
      setMessage("Source history settings saved.");
      window.dispatchEvent(new Event(HISTORY_CHANGED));
    } catch (err) { setMessage(errorMessage(err, "Could not save source history settings.")); }
    finally { setBusy(false); }
  };
  return (
    <DisclosurePanel title="Source history retention" open={open} onToggle={setOpen}>
      {saved !== null && <ControlField label="Keep wording versions on this device"
        hint="Applies to the original wording and later corrections for all memories.">
        <select value={draft} onChange={(event) => setDraft(Number(event.target.value))} disabled={busy}>
          {periods.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </ControlField>}
      {saved !== null && <button type="button" className="chip" disabled={busy || draft === saved} onClick={save}>Save retention</button>}
      {saved === null && message && <button type="button" className="chip" onClick={() => setRevision(revision + 1)}>Retry settings</button>}
      <div role="status">{message || (open && saved === null ? "Loading settings…" : "")}</div>
    </DisclosurePanel>
  );
}

export function MemoryHistoryTools({ onSelectSource, sourceRevision }) {
  const [open, setOpen] = useState(false);
  return <DisclosurePanel title="Memory history" className="memory-history-tools" open={open} onToggle={setOpen}>
    {open && <>
      <MemoryHistorySearch sourceRevision={sourceRevision} onSelectSource={(key) => {
        setOpen(false);
        onSelectSource(key);
      }} />
      <MemoryHistoryPolicy />
    </>}
  </DisclosurePanel>;
}

export default function MemorySourceHistory({ memoryKey, updatedAt, onSelectSource }) {
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(0);
  const [result, setResult] = useState(null);
  const [revision, setRevision] = useState(0);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) { setResult(null); return; }
    let current = true;
    setResult(null);
    setMessage("");
    axios.get(API, { params: { key: memoryKey, offset: page * PAGE, limit: PAGE } }).then(({ data }) => {
      if (!current) return;
      if (page && page * PAGE >= data.total) setPage(Math.max(0, Math.ceil(data.total / PAGE) - 1));
      else setResult(data);
    }).catch((err) => {
      if (current) setMessage(errorMessage(err, "Could not load this memory’s source history."));
    });
    return () => { current = false; };
  }, [open, memoryKey, updatedAt, revision, page]);
  useEffect(() => {
    const invalidate = () => { setResult(null); setRevision((v) => v + 1); };
    window.addEventListener(HISTORY_CHANGED, invalidate);
    return () => window.removeEventListener(HISTORY_CHANGED, invalidate);
  }, []);
  const remove = async (id) => {
    if (!window.confirm(id
      ? "Permanently delete this saved version?"
      : "Permanently delete all saved versions of this memory? Its current value will remain available.")) return;
    setBusy(true);
    try {
      await axios.delete(API, { params: { key: memoryKey, ...(id ? { version_id: id } : {}) } });
      window.dispatchEvent(new Event(HISTORY_CHANGED));
    } catch (err) { setMessage(errorMessage(err, "Could not delete source history.")); }
    finally { setBusy(false); }
  };
  return (
    <DisclosurePanel title="Source wording history" open={open} onToggle={setOpen}>
      {open && <MemoryHistorySearch memoryKey={memoryKey} sourceRevision={updatedAt} onSelectSource={onSelectSource} />}
      {message && <div role="alert">{message} <button type="button" className="chip" onClick={() => setRevision((v) => v + 1)}>Reload history</button></div>}
      {!result && !message && open && <p role="status">Loading versions…</p>}
      {result && (result.total === 0 ? <p>{result.days === 0 ? "Source history is off on this device." : "No retained source versions. History starts with wording saved on this device."}</p> :
        <>
          <p>{result.total} saved {result.total === 1 ? "version" : "versions"} · newest first</p>
          <ol className="memory-source-versions" start={page * PAGE + 1}>
            {result.versions.map((row) => <li key={row.id}>
              <time dateTime={new Date(row.saved_at * 1000).toISOString()}>{new Date(row.saved_at * 1000).toLocaleString()}</time>
              {row.origin === "original" && <span> · Original wording</span>}
              {row.origin === "previously_stored" && <span> · Previous stored value</span>}
              <pre>{row.restricted ? "Secret wording is hidden." : row.locked ? "This version’s local encryption key is unavailable." :
                typeof row.value === "string" ? row.value : JSON.stringify(row.value, null, 2)}</pre>
              <button type="button" className="chip" disabled={busy} onClick={() => remove(row.id)}>Delete this version</button>
            </li>)}
          </ol>
          {result.total > PAGE && <nav className="memory-history-pages" aria-label="Source history pages">
            <button type="button" className="chip" disabled={!page || busy} onClick={() => setPage(page - 1)}>Previous versions page</button>
            <button type="button" className="chip" disabled={(page + 1) * PAGE >= result.total || busy} onClick={() => setPage(page + 1)}>Next versions page</button>
          </nav>}
          <button type="button" className="chip" disabled={busy} onClick={() => remove(null)}>Delete history for this memory</button>
        </>)}
    </DisclosurePanel>
  );
}

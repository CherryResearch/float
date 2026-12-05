import React, { useEffect, useRef, useState } from "react";
import axios from "axios";
import EvidenceDate from "./EvidenceDate";
import { ControlField } from "./ui/UiControls";

export const HISTORY_CHANGED = "float-memory-source-history-changed";

function HistoryMatch({ row, onSelectSource }) {
  const observed = row.kind === "superseded";
  const date = row.saved_at != null ? new Date(row.saved_at * 1000) : null;
  return <li>
    <strong>{observed ? "Past observation" : "Private wording version"}</strong>
    {onSelectSource && <button type="button" className="memory-key-link"
      aria-label={`Open memory ${row.key}`} onClick={() => onSelectSource(row.key)}>{row.key}</button>}
    {observed ? <>
      <p>{[row.subject, row.relation, row.target].filter(Boolean).join(" · ")}</p>
      <p>{row.previous}{row.previous_from && <> from <EvidenceDate value={row.previous_from} /></>}
        {row.superseded_on && <> · Superseded <EvidenceDate value={row.superseded_on} /></>}</p>
    </> : <p>
      {row.origin === "original" ? "Original wording" : row.origin === "previously_stored" ? "Previous stored value" : "Saved wording"}
      {date && <> · <time dateTime={date.toISOString()}>{date.toLocaleString()}</time></>}
    </p>}
    <pre>{typeof row.value === "string" ? row.value : JSON.stringify(row.value, null, 2)}</pre>
  </li>;
}

export default function MemoryHistorySearch({ memoryKey, onSelectSource, sourceRevision }) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(null);
  const clearResults = () => {
    pending.current?.abort();
    setPage(null);
    setBusy(false);
    setError("");
  };
  useEffect(() => {
    clearResults();
    window.addEventListener(HISTORY_CHANGED, clearResults);
    return () => {
      pending.current?.abort();
      window.removeEventListener(HISTORY_CHANGED, clearResults);
    };
  }, [memoryKey, sourceRevision]);
  const search = async (cursor = null) => {
    const phrase = query.trim();
    if (!phrase) return;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    if (!cursor) setPage(null);
    setBusy(true);
    setError("");
    try {
      const { data } = await axios.post("/api/memory-versions/search", {
        query: phrase, ...(memoryKey ? { key: memoryKey } : {}), ...(cursor ? { cursor } : {}),
      }, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setPage((before) => ({
        rows: cursor ? [...(before?.rows || []), ...data.results] : data.results,
        cursor: data.next_cursor,
        limited: Boolean(data.chain_limited || (cursor && before?.limited)),
      }));
    } catch (err) {
      if (!controller.signal.aborted) {
        const detail = err?.response?.data?.detail;
        setError(typeof detail === "string" ? detail : "Could not search memory history. Try again.");
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  };
  const scope = memoryKey ? "Search this memory’s history" : "Search across memory history";
  return <div className="memory-history-search">
    <form role="search" aria-label={scope} onSubmit={(event) => { event.preventDefault(); search(); }}>
      <ControlField label={scope} hint="Find text in past observations and private wording saved on this device.">
        <input type="search" maxLength={200} value={query} autoComplete="off" onChange={(event) => {
          clearResults();
          setQuery(event.target.value);
        }} />
      </ControlField>
      <button type="submit" className="chip memory-chip" disabled={busy || !query.trim()}>Search history</button>
    </form>
    {error && <p role="alert">{error}</p>}
    {(busy || page) && <p role="status">{busy ? "Searching history…" : page.rows.length
      ? `${page.rows.length} ${page.rows.length === 1 ? "match" : "matches"}${page.cursor || page.limited ? " so far" : ""}.`
      : page.cursor || page.limited ? "No matches in this part of the history." : "No matching history."}</p>}
    {page?.limited && <p>Some earlier linked sources still need checking. Open a matching source to continue from there, or search across memory history in Filters.</p>}
    {page?.rows.length > 0 && <ol className="memory-source-versions memory-history-matches" aria-label="Matching history">
      {page.rows.map((row, index) => <HistoryMatch key={`${row.kind}-${row.key}-${row.version_id ?? index}`}
        row={row} onSelectSource={row.key === memoryKey ? undefined : onSelectSource} />)}
    </ol>}
    {page?.cursor && <button type="button" className="chip memory-chip" disabled={busy}
      onClick={() => search(page.cursor)}>Continue searching</button>}
  </div>;
}

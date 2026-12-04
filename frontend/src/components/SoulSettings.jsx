import { useEffect, useState } from "react";
import axios from "axios";
import { ControlField, DisclosurePanel } from "./ui/UiControls";

function VersionHistory({ versions, current, currentText, disabled, onRestore }) {
  const [selected, setSelected] = useState("");
  const [preview, setPreview] = useState(null);
  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    axios.get(`/api/soul/revisions/${selected}`, { signal: controller.signal })
      .then(({ data }) => {
        if (!controller.signal.aborted) setPreview({ text: data.text });
      })
      .catch(() => {
        if (!controller.signal.aborted) setPreview({ error: "Could not load this version." });
      });
    return () => controller.abort();
  }, [selected]);
  const source = versions.find((version) => String(version.revision) === selected)?.source;

  return (
    <details className="advanced-block mt-sm">
      <summary>Version history</summary>
      {versions.length === 0 ? <p>No saved versions.</p> : (
        <>
          <ControlField label="Saved version">
            <select value={selected} onChange={(event) => {
              setPreview(null);
              setSelected(event.target.value);
            }}>
              <option value="">Choose a version</option>
              {versions.map(({ revision, author, created_at }) => (
                <option key={revision} value={revision}>
                  {revision} · {author === "float" ? "Float" : "You"} · {new Date(created_at).toLocaleString()}
                  {revision === current ? " (current)" : ""}
                </option>
              ))}
            </select>
          </ControlField>
          {selected && !preview && <p role="status">Loading version…</p>}
          {preview?.error && <p role="alert">{preview.error}</p>}
          {preview && !preview.error && (
            <>
              {source && <p>Source <code>{source}</code></p>}
              <ControlField label="Saved self notes">
                <textarea className="message-field" rows={4} readOnly value={preview.text} />
              </ControlField>
              <button type="button" className="icon-btn"
                disabled={disabled || preview.text === currentText}
                onClick={() => onRestore(Number(selected))}>Restore this text</button>
            </>
          )}
        </>
      )}
    </details>
  );
}

function SoulEditor() {
  const [head, setHead] = useState(null);
  const [draft, setDraft] = useState({});
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [conflict, setConflict] = useState(false);
  const [needsRefresh, setNeedsRefresh] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setBusy(true);
    axios.get("/api/soul", { signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        if (!Number.isInteger(data?.revision) || !Array.isArray(data.revisions)) {
          throw new Error("Self settings unavailable");
        }
        setHead(data);
        setNeedsRefresh(false);
        setError("");
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setNeedsRefresh(true);
        setError(err.response?.status === 403
          ? "Open Settings on the host device to manage Float’s self notes."
          : "Could not load the latest self notes.");
      })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [reload]);

  const fields = { ...head, ...draft };
  const dirty = Object.keys(draft).length > 0;
  const tooLong = Array.from(fields.text || "").length > 4000;
  function edit(key, value) {
    setStatus("");
    setDraft((old) => {
      const next = { ...old, [key]: value };
      if (head[key] === value) delete next[key];
      return next;
    });
  }
  async function save(changes) {
    setBusy(true);
    setError("");
    setStatus("");
    try {
      const { data } = await axios.patch("/api/soul", { expected_revision: head.revision, ...changes });
      setHead(data);
      setDraft({});
      setConflict(false);
      setStatus("Saved.");
    } catch (err) {
      if (err.response?.status === 409) {
        setConflict(true);
        setNeedsRefresh(true);
        setError("A newer version was saved. Load it to compare your changes.");
      } else {
        setError("Could not save these changes. Your edits are still here.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {!head && busy && <p role="status">Loading self notes…</p>}
      {error && <p role="alert">{error}</p>}
      {needsRefresh && (
        <button type="button" className="icon-btn" disabled={busy}
          onClick={() => setReload((key) => key + 1)}>Load latest version</button>
      )}
      {head && (
        <>
          <ControlField label="Let Float write and revise its self notes"
            hint={fields.enabled && "Changes follow your tool approval setting."}>
            <input type="checkbox" checked={fields.enabled} disabled={busy}
              onChange={(e) => edit("enabled", e.target.checked)} />
          </ControlField>
          <ControlField label="Include a short excerpt in my chats"
            hint={fields.local_only
              ? "When on, your local chat model can receive up to 600 characters."
              : "When on, your selected local or hosted chat model can receive up to 600 characters."}>
            <input type="checkbox" checked={fields.use_in_chat} disabled={busy}
              onChange={(e) => edit("use_in_chat", e.target.checked)} />
          </ControlField>
          {fields.use_in_chat && (
            <ControlField label="Use only with local models"
              hint={fields.local_only && "A chat that uses a local-only excerpt stays on local models."}>
              <input type="checkbox" checked={Boolean(fields.local_only)} disabled={busy}
                onChange={(e) => edit("local_only", e.target.checked)} />
            </ControlField>
          )}
          {conflict && !needsRefresh && (
            <div role="status">
              <p>Version {head.revision} is now current. Review it before saving your edits.</p>
              <p>Writing is {head.enabled ? "on" : "off"}. Chat excerpts are {head.use_in_chat
                ? (head.local_only ? "limited to local models" : "on for local and hosted models") : "off"}.</p>
              <ControlField label="Latest saved text">
                <textarea className="message-field" rows={4} readOnly value={head.text} />
              </ControlField>
            </div>
          )}
          <ControlField label="Float’s self notes (soul.md)">
            <textarea className="message-field" rows={6}
              value={fields.text} disabled={busy} aria-invalid={tooLong}
              onChange={(e) => edit("text", e.target.value)} />
          </ControlField>
          {tooLong && <p role="alert">Self notes can contain up to 4,000 characters.</p>}
          <button type="button" className="icon-btn" disabled={!dirty || busy || needsRefresh || tooLong}
            onClick={() => save(draft)}>Save changes</button>
          {dirty && (
            <button type="button" className="icon-btn" disabled={busy}
              onClick={() => { setDraft({}); setConflict(false); setStatus(""); }}>
              Discard edits
            </button>
          )}
          {status && <p role="status">{status}</p>}
          <VersionHistory versions={head.revisions} current={head.revision} currentText={head.text}
            disabled={busy || dirty || needsRefresh} onRestore={(revision) => save({ restore_revision: revision })} />
        </>
      )}
    </>
  );
}

export default function SoulSettings() {
  const [visited, setVisited] = useState(false);
  return (
    <section className="settings-section" aria-label="Self">
      <DisclosurePanel title="Self" summary="Float’s observations about its own habits and changing views."
        onToggle={(open) => { if (open) setVisited(true); }}>
        {visited && <SoulEditor />}
      </DisclosurePanel>
    </section>
  );
}

import React, { useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import "../styles/KnowledgeViewer.css";
import FilterBar from "./FilterBar";
import { DisclosurePanel } from "./ui/UiControls";
import MemoryConsolidationPanel from "./MemoryConsolidationPanel";
import MemorySourceHistory, { MemoryHistoryTools } from "./MemorySourceHistory";
import {
  buildGraphContext,
  buildMemorySearchText,
  getMemoryFilterTimestamp,
  normalizeDateBoundary,
  normalizeMemorySearchText,
  serializeMemoryValue,
} from "../utils/memoryPanel";
import {
  MEMORY_SENSITIVITY_OPTIONS,
  getSensitivityTooltip,
} from "../utils/privacyLevels";

const toLocal = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : "-");
const toLocalDate = (ts) => (ts ? new Date(ts * 1000).toLocaleDateString() : "-");
const lifecycleLabels = {
  evergreen: "Keep indefinitely",
  reviewable: "Review periodically",
  prunable: "Expire on a date",
};
const toLocalInput = (seconds) => {
  if (!seconds) return "";
  const date = new Date(seconds * 1000);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
const inputTimestamp = (text, original) => {
  if (text === toLocalInput(original)) return original ?? null;
  return text ? new Date(text).getTime() / 1000 : null;
};
const isMemorized = (row) => Boolean(row?.vectorize || row?.vectorized_at);
const recallSelection = {
  superseded: ["Superseded", "A newer reviewed observation supersedes this source. Chat skips it during automatic recall."],
  pending: ["Held for review", "This observation is held from automatic recall while its relationship to the confirmed source is under review."],
  future: ["Future observation", "This observation has a future date. Chat holds it from automatic recall."],
  unavailable: ["Recall paused", "Float could not verify whether this source is current. Chat holds it from automatic recall."],
};

const MemoryEditor = ({ item, onClose, onSave }) => {
  const [keyText, setKeyText] = useState(item?.key || "");
  const creating = !item?.key;
  const canEditValue = !(item?.encrypted || item?.decrypt_error);
  const [format, setFormat] = useState(
    creating || typeof item.value === "string" ? "text" : "json",
  );
  const [valueText, setValueText] = useState(() => {
    if (!canEditValue || creating) return "";
    return format === "text" ? item.value : JSON.stringify(item.value, null, 2);
  });
  const [importance, setImportance] = useState(item?.importance ?? 1.0);
  const [importanceFloor, setImportanceFloor] = useState(
    item?.importance_floor ?? "",
  );
  const [pinned, setPinned] = useState(!!item?.pinned);
  const [lifecycle, setLifecycle] = useState(item?.lifecycle || "evergreen");
  const [review, setReview] = useState(toLocalInput(item?.review_at));
  const [expiry, setExpiry] = useState(toLocalInput(item?.decay_at));
  const tracksExpiry = lifecycle === "prunable" ||
    (lifecycle === "reviewable" && lifecycle === item?.lifecycle && Boolean(item?.decay_at));
  const [sensitivity, setSensitivity] = useState(item?.sensitivity || "");
  const [hint, setHint] = useState(item?.hint || "");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  const handleSave = async () => {
    const nextKey = keyText.trim();
    if (!nextKey) {
      setError("Enter a memory key.");
      return;
    }
    if (!canEditValue) return;
    let parsedValue = valueText;
    if (format === "json") {
      try {
        parsedValue = JSON.parse(valueText);
      } catch {
        setError("Enter valid JSON or choose plain text.");
        return;
      }
    } else if (creating && !valueText.trim()) {
      setError("Enter a memory value.");
      return;
    }
    const payload = { value: parsedValue };
    if (creating) payload.create_only = true;
    if (importance !== (item?.importance ?? 1)) payload.importance = importance;
    const floorValue = importanceFloor === "" ? null : Number(importanceFloor);
    if (floorValue !== (item?.importance_floor ?? null)) payload.importance_floor = floorValue;
    if (pinned !== Boolean(item?.pinned)) payload.pinned = pinned;
    if (sensitivity && sensitivity !== item?.sensitivity) payload.sensitivity = sensitivity;
    if (hint !== (item?.hint || "")) payload.hint = hint;
    const scheduleChanged = creating || lifecycle !== item.lifecycle ||
      review !== toLocalInput(item.review_at) || expiry !== toLocalInput(item.decay_at);
    if (scheduleChanged) {
      const reviewAt = inputTimestamp(review, item?.review_at);
      const decayAt = inputTimestamp(expiry, item?.decay_at);
      if (lifecycle === "reviewable" && !reviewAt) {
        setError("Choose a review date.");
        return;
      }
      if ((lifecycle === "prunable" && !decayAt) ||
          (tracksExpiry && reviewAt && decayAt && reviewAt > decayAt)) {
        setError("Choose an expiry at or after the review date.");
        return;
      }
      payload.lifecycle = lifecycle;
      if (lifecycle !== "evergreen") {
        payload.review_at = reviewAt || decayAt;
        if (item?.occurs_at) payload.occurs_at = item.occurs_at;
      }
      if (tracksExpiry) payload.decay_at = decayAt;
    }
    setError("");
    setSaving(true);
    try {
      const ok = await onSave(payload, nextKey);
      if (ok !== false) onClose();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : creating && err?.response?.status === 409
        ? "That key already exists. Choose a different key or edit the existing memory."
        : "Could not save this memory. Your edits are still here.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="memory-editor-overlay"
      role="presentation"
      onClick={() => {
        if (!saving) onClose();
      }}
    >
      <div
        className="memory-editor"
        role="dialog"
        aria-label={creating ? "Add memory" : "Edit memory"}
        aria-modal="true"
        style={{ maxHeight: "100%", overflowY: "auto" }}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="memory-editor-header">
          <div>
            <p className="memory-editor-label">Memory key</p>
            <input
              type="text"
              aria-label="Memory key"
              className="memory-editor-key"
              value={keyText}
              onChange={(e) => setKeyText(e.target.value)}
              placeholder="memory key"
              disabled={saving}
            />
            {!creating && <p className="memory-editor-meta">
              Created {toLocal(item?.created_at)} | Updated {toLocal(item?.updated_at)}{" "}
              | Last accessed {toLocal(item?.last_accessed)}
            </p>}
          </div>
          <button
            type="button"
            className="memory-editor-close"
            aria-label="Close memory editor"
            onClick={onClose}
            disabled={saving}
          >
            &times;
          </button>
        </header>

        {item?.decrypt_error && (
          <div className="memory-editor-alert" role="alert">
            Unlock this memory before editing.
          </div>
        )}

        <div className="memory-editor-grid">
          <label className="memory-field">
            <span>Importance</span>
            <input
              type="number"
              step={0.1}
              min={0}
              max={999}
              value={importance}
              onChange={(e) => setImportance(parseFloat(e.target.value || "0"))}
            />
          </label>
          <label className="memory-field">
            <span>Floor</span>
            <input
              type="number"
              step={0.1}
              min={0}
              value={importanceFloor}
              onChange={(e) => setImportanceFloor(e.target.value)}
              placeholder="importance floor"
            />
          </label>
          <label className="memory-field">
            <span title={getSensitivityTooltip(sensitivity)}>Sensitivity</span>
            <select
              value={sensitivity}
              onChange={(e) => setSensitivity(e.target.value)}
              title={getSensitivityTooltip(sensitivity)}
            >
              {creating && <option value="">Automatic</option>}
              {MEMORY_SENSITIVITY_OPTIONS.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </label>
          <label className="memory-field">
            <span>Hint</span>
            <input
              type="text"
              value={hint}
              onChange={(e) => setHint(e.target.value)}
              placeholder="short context hint"
            />
          </label>
          <label className="memory-field">
            <span>Retention</span>
            <select value={lifecycle} onChange={(e) => setLifecycle(e.target.value)}>
              {Object.entries(lifecycleLabels).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </select>
          </label>
          {lifecycle !== "evergreen" && (
            <label className="memory-field">
              <span>Review date</span>
              <input type="datetime-local" value={review} onChange={(e) => setReview(e.target.value)} />
            </label>
          )}
          {tracksExpiry && (
            <label className="memory-field">
              <span>Expiry date</span>
              <input type="datetime-local" value={expiry} onChange={(e) => setExpiry(e.target.value)} />
            </label>
          )}
          <div className="memory-toggles">
            <label>
              <input
                type="checkbox"
                checked={pinned}
                onChange={(e) => setPinned(!!e.target.checked)}
              />
              pinned
            </label>
          </div>
        </div>

        <label className="memory-field">
          <span>Value format</span>
          <select value={format} onChange={(e) => setFormat(e.target.value)} disabled={!canEditValue}>
            <option value="text">Plain text</option>
            <option value="json">JSON</option>
          </select>
        </label>
        <label className="memory-field memory-value-field">
          <span>Value</span>
          <textarea
            rows={5}
            value={valueText}
            onChange={(e) => setValueText(e.target.value)}
            disabled={!canEditValue}
            placeholder={canEditValue ? "" : "Value hidden"}
          />
        </label>

        {error && <p className="memory-editor-alert" role="alert">{error}</p>}
        <div className="memory-editor-actions">
          <button type="button" className="ghost" onClick={onClose} disabled={saving}>
            Cancel
          </button>
          <button type="button" onClick={handleSave} disabled={saving || !canEditValue}>
            {saving ? "Saving..." : "Save"}
          </button>
        </div>
      </div>
    </div>
  );
};

const MemoryTab = ({ focusKey = null, onOpenReview, onReturnToReview }) => {
  const [items, setItems] = useState([]);
  const [filter, setFilter] = useState("");
  const [editing, setEditing] = useState(null);
  const [selectedKey, setSelectedKey] = useState(null);
  const [ragBusy, setRagBusy] = useState(false);
  const [ragStatus, setRagStatus] = useState(null);
  const [sensFilter, setSensFilter] = useState(""); // empty = all
  const [memorizedFilter, setMemorizedFilter] = useState("");
  const [retentionFilter, setRetentionFilter] = useState("");
  const [dateField, setDateField] = useState("updated_at");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [sortBy, setSortBy] = useState("updated_at");
  const [sortDir, setSortDir] = useState("desc");
  const [showFilters, setShowFilters] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [loadState, setLoadState] = useState("loading");
  const loadRequest = useRef(0);
  const [graphContexts, setGraphContexts] = useState({});
  const [graphExpandedKey, setGraphExpandedKey] = useState("");
  const [graphBusy, setGraphBusy] = useState(false);
  const [graphError, setGraphError] = useState("");
  const filterBarRef = useRef(null);
  const [filterBarHeight, setFilterBarHeight] = useState(0);

  const load = async (includeArchived = showArchived) => {
    const requestId = ++loadRequest.current;
    try {
      const res = await axios.get("/api/memory", {
        params: {
          detailed: true,
          include_archived: !!includeArchived,
        },
      });
      if (requestId !== loadRequest.current) return;
      const rows = (res.data?.items || []).map((it) => ({
        key: it.key,
        value: it.value,
        importance: it.importance ?? 1.0,
        created_at: it.created_at,
        updated_at: it.updated_at,
        last_accessed: it.last_accessed_at ?? it.last_accessed,
        lifecycle: it.lifecycle || (it.end_time ? "prunable" : it.evergreen === false ? "reviewable" : "evergreen"),
        occurs_at: it.occurs_at ?? null,
        review_at: it.review_at ?? it.end_time ?? null,
        decay_at: it.decay_at ?? null,
        archived: Boolean(it.archived ?? it.pruned_at),
        sensitivity: (it.sensitivity || "mundane").toLowerCase(),
        hint: it.hint || "",
        pinned: !!it.pinned,
        importance_floor: typeof it.importance_floor === 'number' ? it.importance_floor : null,
        vectorize: !!it.vectorize,
        vectorized_at: it.vectorized_at ?? null,
        rag_excluded: !!it.rag_excluded,
        recallSelection: recallSelection[it.recall_selection] || null,
        rag_doc_id: it.rag_doc_id ?? null,
        encrypted: !!it.encrypted,
        decrypt_error: !!it.decrypt_error,
      }));
      setItems(rows);
      setLoadState("ready");
      setGraphContexts({});
      setGraphExpandedKey("");
      setGraphError("");
    } catch {
      if (requestId === loadRequest.current) setLoadState("failed");
    }
  };

  useEffect(() => {
    const refresh = () => load(showArchived || Boolean(focusKey));
    refresh();
    window.addEventListener("float-memory-review-closed", refresh);
    return () => window.removeEventListener("float-memory-review-closed", refresh);
  }, [showArchived, focusKey]);

  const returningToReview = Boolean(onReturnToReview);
  useEffect(() => {
    setSelectedKey(focusKey ? String(focusKey) : null);
    if (focusKey && !returningToReview) {
      setFilter(String(focusKey));
      setShowArchived(true);
    }
  }, [focusKey, returningToReview]);

  useEffect(() => {
    const measure = () => {
      const height = filterBarRef.current?.offsetHeight || 0;
      setFilterBarHeight(height);
    };
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);

  useEffect(() => {
    if (!selectedKey) return undefined;
    const onKeyDown = (e) => {
      if (e.key !== "Escape" || editing) return;
      setSelectedKey(null);
      onReturnToReview?.();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedKey, editing, onReturnToReview]);

  useEffect(() => {
    setGraphExpandedKey("");
    setGraphError("");
  }, [selectedKey]);

  const filtered = useMemo(() => {
    const q = normalizeMemorySearchText(filter);
    let rows = showArchived ? items : items.filter((r) => !r.archived);
    const fromTs = normalizeDateBoundary(dateFrom, "start");
    const toTs = normalizeDateBoundary(dateTo, "end");
    if (q) rows = rows.filter((r) => buildMemorySearchText(r).includes(q));
    if (retentionFilter === "due") {
      rows = rows.filter((row) => !row.archived && row.review_at && row.review_at <= Date.now() / 1000);
    } else if (retentionFilter) {
      rows = rows.filter((row) => row.lifecycle === retentionFilter);
    }
    if (sensFilter) rows = rows.filter((r) => r.sensitivity === sensFilter);
    if (memorizedFilter === "memorized") {
      rows = rows.filter((r) => isMemorized(r));
    } else if (memorizedFilter === "unmemorized") {
      rows = rows.filter((r) => !isMemorized(r));
    }
    if (fromTs != null || toTs != null) {
      rows = rows.filter((r) => {
        const ts = getMemoryFilterTimestamp(r, dateField);
        if (ts == null) return false;
        if (fromTs != null && ts < fromTs) return false;
        if (toTs != null && ts > toTs) return false;
        return true;
      });
    }
    // sort
    const dir = sortDir === "asc" ? 1 : -1;
    const keyMap = {
      key: (r) => r.key,
      importance: (r) => Number(r.importance || 0),
      importance_floor: (r) => (r.importance_floor ?? -Infinity),
      pinned: (r) => (r.pinned ? 1 : 0),
      created_at: (r) => Number(r.created_at || 0),
      updated_at: (r) => Number(r.updated_at || 0),
      sensitivity: (r) => r.sensitivity || "mundane",
    };
    const getter = keyMap[sortBy] || keyMap.updated_at;
    rows = [...rows].sort((a, b) => {
      const av = getter(a);
      const bv = getter(b);
      if (av === bv) return 0;
      return av > bv ? dir : -dir;
    });
    return rows;
  }, [
    dateField,
    dateFrom,
    dateTo,
    filter,
    memorizedFilter,
    retentionFilter,
    sensFilter,
    sortBy,
    sortDir,
    items,
    showArchived,
  ]);

  const selected = useMemo(() => {
    if (!selectedKey) return null;
    return items.find((row) => row.key === selectedKey) || null;
  }, [items, selectedKey]);

  const selectedGraphContext = useMemo(() => {
    if (!selected) return null;
    return graphContexts[selected.key] || null;
  }, [graphContexts, selected]);

  useEffect(() => {
    if (!selectedKey) return undefined;
    const timer = window.setTimeout(() => {
      const rawKey = String(selectedKey);
      const escapedKey =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(rawKey)
          : rawKey.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
      const row = document.querySelector(`[data-memory-key="${escapedKey}"]`);
      if (row && typeof row.scrollIntoView === "function") {
        row.scrollIntoView({ block: "center", behavior: "smooth" });
      }
    }, 30);
    return () => window.clearTimeout(timer);
  }, [selectedKey, filtered.length]);

  const activeFilters = [sensFilter, memorizedFilter, retentionFilter, dateFrom, dateTo].filter(Boolean).length;

  const excludeAllCount = useMemo(() => {
    return filtered.filter((row) => isMemorized(row) && !row.rag_excluded).length;
  }, [filtered]);

  const valuePreview = (row) => {
    if (!row) return "";
    if (row.sensitivity === "secret" && (row.encrypted || row.decrypt_error)) {
      return "(secret value hidden)";
    }
    try {
      const raw = serializeMemoryValue(row);
      const compact = String(raw || "").replace(/\s+/g, " ").trim();
      if (compact.length <= 220) return compact;
      return `${compact.slice(0, 217)}...`;
    } catch {
      return String(row.value ?? "");
    }
  };

  const renameKey = async (currentKey, nextKey) => {
    const trimmed = String(nextKey || "").trim();
    if (!trimmed) {
      alert("Memory key is required");
      return false;
    }
    if (trimmed === currentKey) return true;
    try {
      const response = await axios.post(`/api/memory/${encodeURIComponent(currentKey)}/rename`, {
        new_key: trimmed,
      });
      if (response.data?.retrieval_warning) setRagStatus({ status: response.data.retrieval_warning });
      setSelectedKey((prev) => (prev === currentKey ? trimmed : prev));
      return true;
    } catch (err) {
      const status = err?.response?.status;
      if (status === 409) {
        alert(err?.response?.data?.detail || "That memory key already exists.");
      } else if (status === 404) {
        alert("Memory not found.");
      } else {
        alert("Rename failed");
      }
      return false;
    }
  };

  const remove = async (key) => {
    const ok = window.confirm(
      `Permanently delete "${key}", its saved wording history and its search index entry?`,
    );
    if (!ok) return;
    try {
      await axios.delete(`/api/memory/${encodeURIComponent(key)}`);
      await load();
      setSelectedKey((prev) => (prev === key ? null : prev));
    } catch {
      alert("Delete failed");
    }
  };

  const setArchivedForKey = async (key, archived) => {
    try {
      const response = await axios.post(`/api/memory/${encodeURIComponent(key)}/archive`, {
        archived: !!archived,
      });
      await load();
      setRagStatus({ status: response.data?.retrieval_warning || (archived ? "Memory archived." : "Memory restored.") });
      if (archived && !showArchived) {
        setSelectedKey((prev) => (prev === key ? null : prev));
      }
    } catch (err) {
      console.error("archive failed", err);
      alert("Archive failed");
    }
  };

  const setMemorizedForKey = async (key, nextValue) => {
    if (!key) return;
    setRagBusy(true);
    setRagStatus(null);
    try {
      const res = await axios.post(
        `/api/memory/${encodeURIComponent(key)}/memorize`,
        { value: !!nextValue },
      );
      setRagStatus(res.data || null);
      await load();
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setRagStatus({ status: typeof detail === "string" ? detail : "Could not update the search index." });
      await load();
    } finally {
      setRagBusy(false);
    }
  };

  const setExcludedForKey = async (key, nextValue) => {
    if (!key) return;
    setRagBusy(true);
    setRagStatus(null);
    try {
      const res = await axios.post(
        `/api/memory/${encodeURIComponent(key)}/exclude`,
        { value: !!nextValue },
      );
      setRagStatus(res.data || null);
      await load();
    } catch (err) {
      console.error("exclude failed", err);
      alert("Exclude failed");
    } finally {
      setRagBusy(false);
    }
  };

  const loadGraphContext = async (key) => {
    if (!key) return;
    setGraphExpandedKey(key);
    if (graphContexts[key]) {
      setGraphError("");
      return;
    }
    setGraphBusy(true);
    setGraphError("");
    try {
      const res = await axios.get("/api/memory/graph", {
        params: {
          limit: Math.min(Math.max(items.length || 0, 72), 240),
          include_archived: true,
          focus_key: key,
        },
      });
      const context = buildGraphContext(res?.data?.graph || null, key);
      setGraphContexts((current) => ({
        ...current,
        [key]: context,
      }));
    } catch (err) {
      console.error("graph context load failed", err);
      setGraphError("Unable to load graph context.");
    } finally {
      setGraphBusy(false);
    }
  };

  const rehydrateRag = async () => {
    setRagBusy(true);
    setRagStatus(null);
    try {
      const res = await axios.post("/api/memory/rag/rehydrate", {
        allow_protected: false,
        allow_secret: false,
        include_archived: false,
        dry_run: false,
      });
      setRagStatus(res.data || null);
      await load();
    } catch (err) {
      console.error("rehydrate failed", err);
      alert("RAG rehydrate failed");
    } finally {
      setRagBusy(false);
    }
  };

  const excludeAllFiltered = async () => {
    const targets = filtered.filter((row) => isMemorized(row) && !row.rag_excluded);
    if (!targets.length) return;
    const ok = window.confirm(
      `Exclude ${targets.length} memories from default retrieval?\n\nThey stay stored + memorized, but will no longer appear in automatic RAG.`,
    );
    if (!ok) return;

    // NOTE: This loops per-key because the backend has no bulk endpoint yet.
    setRagBusy(true);
    setRagStatus(null);
    try {
      let updated = 0;
      let failed = 0;
      for (const row of targets) {
        try {
          await axios.post(`/api/memory/${encodeURIComponent(row.key)}/exclude`, {
            value: true,
          });
          updated += 1;
        } catch (err) {
          failed += 1;
          console.error("exclude failed", err);
        }
      }
      setRagStatus({
        status: failed ? `excluded ${updated} (failed ${failed})` : `excluded ${updated}`,
      });
      await load();
    } catch (err) {
      console.error("exclude all failed", err);
      alert("Exclude all failed");
    } finally {
      setRagBusy(false);
    }
  };

  return (
    <div
      className="memory-panel"
      style={{
        "--knowledge-filter-height": filterBarHeight ? `${filterBarHeight}px` : undefined,
      }}
    >
      <div ref={filterBarRef}>
        <FilterBar
          searchPlaceholder="Filter by key or value"
          searchValue={filter}
          onSearch={setFilter}
          right={
            <div className="memory-controls">
              <button
                type="button"
                className="chip memory-chip"
                onClick={() => setEditing({})}
              >
                Add memory
              </button>
              <MemoryConsolidationPanel onOpenReview={onOpenReview} onSelectSource={setSelectedKey} />
              <button type="button" className="chip memory-chip"
                aria-expanded={showFilters} aria-controls="memory-filters"
                onClick={() => setShowFilters((open) => !open)}>
                Filters{activeFilters ? ` (${activeFilters})` : ""}
              </button>
              <label className="memory-toggle">
                <input
                  type="checkbox"
                  checked={showArchived}
                  onChange={(e) => setShowArchived(!!e.target.checked)}
                />
                show archived
              </label>
              {ragStatus && !selected && (
                <span className="status-note" role="status">
                  {typeof ragStatus.reindexed === "number"
                    ? `memorized ${ragStatus.reindexed}`
                    : ragStatus.status || "updated"}
                </span>
              )}
            </div>
          }
        >
          {showFilters && <div className="memory-filter-row" id="memory-filters">
            <label className="memory-filter-label memory-mobile-sort">
              Sort by
              <select value={sortBy} onChange={(e) => setSortBy(e.target.value)}>
                <option value="updated_at">Updated</option>
                <option value="key">Key</option>
                <option value="sensitivity">Sensitivity</option>
                <option value="created_at">Created</option>
              </select>
            </label>
            <label className="memory-filter-label memory-mobile-sort">
              Sort order
              <select value={sortDir} onChange={(e) => setSortDir(e.target.value)}>
                <option value="asc">Ascending</option>
                <option value="desc">Descending</option>
              </select>
            </label>
            <label className="memory-filter-label">
              <span title="Filter by the stored sensitivity label. Protected and secret stay local by default.">
                sensitivity
              </span>
              <select value={sensFilter} onChange={(e) => setSensFilter(e.target.value)}>
                <option value="">all</option>
                {MEMORY_SENSITIVITY_OPTIONS.map((s) => (
                  <option key={s} value={s}>{s}</option>
                ))}
              </select>
            </label>
            <label className="memory-filter-label">
              search index
              <select
                value={memorizedFilter}
                onChange={(e) => setMemorizedFilter(e.target.value)}
              >
                <option value="">all</option>
                <option value="memorized">yes</option>
                <option value="unmemorized">no</option>
              </select>
            </label>
            <label className="memory-filter-label">
              retention
              <select value={retentionFilter} onChange={(e) => setRetentionFilter(e.target.value)}>
                <option value="">all</option>
                <option value="due">Review due</option>
                {Object.entries(lifecycleLabels).map(([value, label]) => (
                  <option key={value} value={value}>{label}</option>
                ))}
              </select>
            </label>
            <label className="memory-filter-label">
              date field
              <select value={dateField} onChange={(e) => setDateField(e.target.value)}>
                <option value="updated_at">updated</option>
                <option value="created_at">created</option>
                <option value="last_accessed">accessed</option>
                <option value="review_at">review due</option>
                <option value="decay_at">expiry</option>
              </select>
            </label>
            <label className="memory-filter-label memory-filter-date">
              from
              <input
                type="date"
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
              />
            </label>
            <label className="memory-filter-label memory-filter-date">
              to
              <input
                type="date"
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
              />
            </label>
              <button
                type="button"
                className="chip memory-chip"
                onClick={rehydrateRag}
                disabled={ragBusy}
                title="Index all eligible memories for semantic search"
              >
                {ragBusy ? "working..." : "Index all eligible"}
              </button>
              <button
                type="button"
                className="chip memory-chip"
                onClick={excludeAllFiltered}
                disabled={ragBusy || excludeAllCount === 0}
                title="Exclude all memorized memories in the current filter from default retrieval (keeps them stored + memorized)"
              >
                Exclude filtered
              </button>
              <MemoryHistoryTools onSelectSource={setSelectedKey} sourceRevision={items} />
          </div>}
        </FilterBar>
      </div>

      <div className="memory-table-pane">
        <table className="memory-table">
        <thead>
          <tr>
            <th onClick={() => { setSortBy('key'); setSortDir(sortBy==='key' && sortDir==='asc' ? 'desc':'asc'); }} style={{cursor:'pointer'}}>key</th>
            <th onClick={() => { setSortBy('sensitivity'); setSortDir(sortBy==='sensitivity' && sortDir==='asc' ? 'desc':'asc'); }} style={{cursor:'pointer'}}>sensitivity</th>
            <th onClick={() => { setSortBy('created_at'); setSortDir(sortBy==='created_at' && sortDir==='asc' ? 'desc':'asc'); }} style={{cursor:'pointer'}}>created</th>
            <th>value</th>
            <th>actions</th>
          </tr>
        </thead>
        <tbody>
          {loadState === "failed" ? (
            <tr><td colSpan={5} role="alert">Could not load memories. <button type="button" onClick={() => load()}>Retry</button></td></tr>
          ) : !filtered.length && (
            <tr><td colSpan={5} role="status">{loadState === "loading" ? "Loading memories…" : items.length ? "No memories match these filters." : "No memories to show."}</td></tr>
          )}
          {filtered.map((row) => (
            <tr
              key={row.key}
              data-memory-key={row.key}
              className={selectedKey === row.key ? "selected" : ""}
              onClick={() => setSelectedKey((prev) => (prev === row.key ? null : row.key))}
            >
              <td>
                <button type="button" className="memory-key-link" aria-label={`View details for ${row.key}`} onClick={(e) => { e.stopPropagation(); setSelectedKey(row.key); }}>
                  {row.key}
                </button>
                {row.archived ? " · Archived" : row.review_at && row.review_at <= Date.now() / 1000 ? " · Review due" : ""}
                {row.recallSelection && <small className="status-note" title={row.recallSelection[1]}> · {row.recallSelection[0]}</small>}
              </td>
              <td title={getSensitivityTooltip(row.sensitivity)}>
                <span className={`sens-badge sens-${row.sensitivity}`}>{row.sensitivity}</span>
                {row.hint && <span className="hint-badge" title={`hint: ${row.hint}`}>?</span>}
                {isMemorized(row) && (
                  <span className="memory-status-badge" title="In the search index">
                    indexed
                  </span>
                )}
                {row.rag_excluded && (
                  <span className="memory-status-badge" title="Excluded from default retrieval">
                    excluded
                  </span>
                )}
              </td>
              <td title={row.created_at ? toLocal(row.created_at) : undefined}>{toLocalDate(row.created_at)}</td>
              <td className="memory-value-cell" title={valuePreview(row)}>
                {row.sensitivity === 'secret' && (row.encrypted || row.decrypt_error) ? (
                  <span title={row.hint ? `hint: ${row.hint}` : 'secret value redacted'}>••• (secret)</span>
                ) : (
                  <span>{valuePreview(row)}</span>
                )}
              </td>
              <td>
                <div className="memory-actions">
                  <button
                    type="button"
                    className="chip memory-chip"
                    title="Edit: update this memory"
                    onClick={(e) => {
                      e.stopPropagation();
                      setEditing(row);
                    }}
                  >
                    Edit
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
        </table>
      </div>

      {selected ? (
        <div
          className="memory-details-overlay"
          role="presentation"
          onClick={() => { setSelectedKey(null); onReturnToReview?.(); }}
        >
          <aside
            className="memory-details-pane floating"
            role="dialog"
            aria-label="Selected memory details"
            onClick={(e) => e.stopPropagation()}
          >
            <header className="memory-details-header">
              <div>
                <p className="memory-editor-label">Selected memory</p>
                <h3 className="memory-editor-title">{selected.key}</h3>
              </div>
              {onReturnToReview && (
                <button type="button" className="chip memory-chip" onClick={() => {
                  setSelectedKey(null);
                  onReturnToReview();
                }}>Back to review</button>
              )}
              <button
                type="button"
                className="memory-details-close"
                aria-label="Close memory details"
                onClick={() => { setSelectedKey(null); onReturnToReview?.(); }}
              >
                &times;
              </button>
            </header>

            <div className="memory-details-value">
              <p className="memory-editor-label">{selected.recallSelection ? "Saved source" : "Current value"}</p>
              {selected.recallSelection && <p className="status-note">{selected.recallSelection[1]}</p>}
              {selected.sensitivity === "secret" && (selected.encrypted || selected.decrypt_error) ? (
                <p className="status-note">
                  Secret value hidden{selected.hint ? ` (hint: ${selected.hint})` : ""}.
                </p>
              ) : (
                <pre>{typeof selected.value === "string" ? selected.value : JSON.stringify(selected.value, null, 2)}</pre>
              )}
            </div>

            <div className="memory-details-actions">
              <button
                type="button"
                className="chip memory-chip"
                title="Edit: update value + metadata"
                onClick={() => setEditing(selected)}
              >
                Edit
              </button>
              <button
                type="button"
                className="chip memory-chip"
                disabled={ragBusy || selected.archived}
                onClick={() => setMemorizedForKey(selected.key, !isMemorized(selected))}
                title={
                  isMemorized(selected)
                    ? "Remove from search index and keep the saved memory"
                    : "Add the saved memory to semantic search"
                }
              >
                {isMemorized(selected) ? "Remove from index" : "Index for recall"}
              </button>
              <button
                type="button"
                className="chip memory-chip"
                disabled={!isMemorized(selected) || ragBusy}
                onClick={() => setExcludedForKey(selected.key, !selected.rag_excluded)}
                title={
                  selected.rag_excluded
                    ? "Include: allow retrieval again"
                    : "Exclude: keep memorized but omit from default retrieval"
                }
              >
                {selected.rag_excluded ? "Allow in chat" : "Exclude from chat"}
              </button>
              <button
                type="button"
                className="chip memory-chip"
                title={
                  selected.archived
                    ? "Restore to active memory and reapply previous indexing settings"
                    : "Archive: hide from default view + retrieval"
                }
                onClick={() => setArchivedForKey(selected.key, !selected.archived)}
              >
                {selected.archived ? "Unarchive" : "Archive"}
              </button>
              <button
                type="button"
                className="chip memory-chip"
                onClick={() => {
                  if (graphExpandedKey === selected.key) {
                    setGraphExpandedKey("");
                    setGraphError("");
                    return;
                  }
                  loadGraphContext(selected.key);
                }}
                disabled={graphBusy && graphExpandedKey === selected.key}
                title="Append inferred graph context for this memory only when needed"
              >
                {graphBusy && graphExpandedKey === selected.key
                  ? "Loading..."
                  : graphExpandedKey === selected.key
                    ? "Hide graph"
                    : "Graph info"}
              </button>
              <button
                type="button"
                className="chip memory-chip"
                title="Delete: remove from memory store and delete vectors"
                onClick={() => remove(selected.key)}
              >
                Delete
              </button>
            </div>

            <div className="memory-details-section">
              <MemorySourceHistory key={selected.key} memoryKey={selected.key} updatedAt={selected.updated_at}
                onSelectSource={setSelectedKey} />
            </div>

            {ragStatus?.status && <p role="status">{ragStatus.status}</p>}
            <DisclosurePanel title="Retention, recall and timestamps">
            <dl className="memory-detail-grid">
              <div>
                <dt>Search index</dt>
                <dd>{isMemorized(selected) ? "Indexed" : "Off"}</dd>
              </div>
              <div>
                <dt>Automatic recall</dt>
                <dd>{selected.archived ? "Archived" : selected.rag_excluded ? "Excluded" : selected.recallSelection?.[0] || "Allowed by this memory"}</dd>
              </div>
              <div>
                <dt title="Archived memories are hidden from default retrieval">archived</dt>
                <dd>{selected.archived ? "yes" : "no"}</dd>
              </div>
              <div>
                <dt title={getSensitivityTooltip(selected.sensitivity)}>sensitivity</dt>
                <dd title={getSensitivityTooltip(selected.sensitivity)}>{selected.sensitivity}</dd>
              </div>
              <div>
                <dt title="Higher importance increases retrieval priority">importance</dt>
                <dd>{Number(selected.importance || 0).toFixed(2)}</dd>
              </div>
              <div>
                <dt title="Minimum importance used for ranking">floor</dt>
                <dd>
                  {selected.importance_floor != null
                    ? Number(selected.importance_floor).toFixed(2)
                    : "-"}
                </dd>
              </div>
              <div>
                <dt title="Prioritize this memory in retrieval">pinned</dt>
                <dd>{selected.pinned ? "yes" : "no"}</dd>
              </div>
              <div>
                <dt>Retention</dt>
                <dd>{lifecycleLabels[selected.lifecycle] || selected.lifecycle}</dd>
              </div>
              <div>
                <dt>Review due</dt>
                <dd>{toLocal(selected.review_at)}</dd>
              </div>
              <div>
                <dt>Expires</dt>
                <dd>{toLocal(selected.decay_at)}</dd>
              </div>
              <div>
                <dt title="Created timestamp (local)">created</dt>
                <dd>{selected.created_at ? toLocal(selected.created_at) : "-"}</dd>
              </div>
              <div>
                <dt title="Last update timestamp (local)">updated</dt>
                <dd>{selected.updated_at ? toLocal(selected.updated_at) : "-"}</dd>
              </div>
              <div>
                <dt title="Last accessed timestamp (local)">accessed</dt>
                <dd>{selected.last_accessed ? toLocal(selected.last_accessed) : "-"}</dd>
              </div>
              <div>
                <dt title="Last time this was memorized into RAG">memorized at</dt>
                <dd>{selected.vectorized_at ? toLocal(selected.vectorized_at) : "-"}</dd>
              </div>
            </dl>

            </DisclosurePanel>
            <div className="memory-details-section">
              <div className="memory-section-header">
                <p className="memory-editor-label">graph context</p>
                <span className="status-note">
                  {graphExpandedKey === selected.key
                    ? "inferred from current memory graph"
                    : "append only when needed"}
                </span>
              </div>
              {graphExpandedKey !== selected.key ? (
                <p className="status-note">
                  Load graph info to inspect explicit anchors and nearby semantic links
                  for this memory without opening the visualization tab.
                </p>
              ) : graphBusy ? (
                <p className="status-note">Loading graph context...</p>
              ) : graphError ? (
                <p className="status-note warn">{graphError}</p>
              ) : !selectedGraphContext?.selectedNode ? (
                <p className="status-note">
                  No graph node was built for this memory in the current projection.
                </p>
              ) : (
                <>
                  <div className="memory-graph-summary">
                    <span className="memory-status-badge">
                      anchors {selectedGraphContext.anchors.length}
                    </span>
                    <span className="memory-status-badge">
                      threads {selectedGraphContext.threads.length}
                    </span>
                    <span className="memory-status-badge">
                      neighbors {selectedGraphContext.neighbors.length}
                    </span>
                    <span className="memory-status-badge">
                      signal {selectedGraphContext.metadata.signal_mode || "hybrid"}
                    </span>
                  </div>

                  <div className="memory-graph-block">
                    <p className="memory-editor-label">thread context</p>
                    {selectedGraphContext.threads.length ? (
                      <ul className="memory-graph-list">
                        {selectedGraphContext.threads.map((thread) => (
                          <li key={thread.id}>
                            <strong>{thread.label}</strong>
                            <span>
                              items {thread.itemCount || 0}
                              {thread.conversationCount
                                ? ` | conversations ${thread.conversationCount}`
                                : ""}
                            </span>
                            {thread.viaConversations?.length ? (
                              <small>
                                via {thread.viaConversations.join(", ")}
                                {thread.latestDate ? ` | latest ${thread.latestDate}` : ""}
                              </small>
                            ) : thread.latestDate ? (
                              <small>latest {thread.latestDate}</small>
                            ) : null}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="status-note">
                        No current thread summary rows reference this memory&apos;s
                        conversation anchors.
                      </p>
                    )}
                  </div>

                  <div className="memory-graph-block">
                    <p className="memory-editor-label">explicit anchors</p>
                    {selectedGraphContext.anchors.length ? (
                      <ul className="memory-graph-list">
                        {selectedGraphContext.anchors.map((anchor) => (
                          <li key={anchor.id}>
                            <strong>{anchor.label}</strong>
                            <span>{anchor.category}</span>
                            {anchor.refValue && anchor.refValue !== anchor.label ? (
                              <small>{anchor.refValue}</small>
                            ) : null}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="status-note">
                        No explicit anchors were inferred from this memory’s current
                        fields.
                      </p>
                    )}
                  </div>

                  <div className="memory-graph-block">
                    <p className="memory-editor-label">semantic neighbors</p>
                    {selectedGraphContext.neighbors.length ? (
                      <ul className="memory-graph-list">
                        {selectedGraphContext.neighbors.map((neighbor) => (
                          <li key={neighbor.id}>
                            <strong>{neighbor.label}</strong>
                            <span>
                              weight {neighbor.weight.toFixed(2)} | {neighbor.sensitivity}
                              {neighbor.memorized ? " | memorized" : ""}
                            </span>
                            {neighbor.sharedExplicitCount > 0 ? (
                              <small>
                                shared anchors {neighbor.sharedExplicitCount} | token overlap{" "}
                                {neighbor.tokenOverlap.toFixed(2)}
                              </small>
                            ) : (
                              <small>token overlap {neighbor.tokenOverlap.toFixed(2)}</small>
                            )}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p className="status-note">
                        No semantic neighbors crossed the current graph threshold.
                      </p>
                    )}
                  </div>
                </>
              )}
            </div>
          </aside>
        </div>
      ) : null}

      {editing && (
        <MemoryEditor
          item={editing}
          onClose={() => setEditing(null)}
          onSave={async (payload, nextKey) => {
            if (editing.key && nextKey !== editing.key) {
              const renamed = await renameKey(editing.key, nextKey);
              if (!renamed) return false;
              setEditing((current) => current && { ...current, key: nextKey });
            }
            await axios.post(`/api/memory/${encodeURIComponent(nextKey)}`, payload);
            await load();
            return true;
          }}
        />
      )}
    </div>
  );
};

export default MemoryTab;

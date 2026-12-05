import React, { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import StateInspector from "./StateInspector";

/**
 * Normalize rag matches to a predictable shape so they can be rendered safely.
 */
export const normalizeRagMatches = (rawMatches) => {
  if (!Array.isArray(rawMatches)) return [];
  return rawMatches
    .map((entry, index) => {
      if (!entry || typeof entry !== "object") return null;
      const meta =
        entry.metadata && typeof entry.metadata === "object"
          ? { ...entry.metadata }
          : {};
      const textVal =
        typeof entry.text === "string"
          ? entry.text.replace(/\s+/g, " ").trim()
          : "";
      const cleanedSource =
        typeof entry.source === "string" && entry.source.trim()
          ? entry.source.trim()
          : typeof meta.source === "string" && meta.source.trim()
            ? meta.source.trim()
            : "";
      const cleanedId =
        typeof entry.id === "string" && entry.id.trim()
          ? entry.id.trim()
          : typeof meta.id === "string" && meta.id.trim()
            ? meta.id.trim()
            : null;
      const legacyKey = cleanedSource.startsWith("memory:")
        ? cleanedSource.slice("memory:".length).split("#chunk:")[0]
        : (meta.kind === "memory" || meta.type === "memory") ? meta.key : null;
      const sourceKey = [entry.source_ref?.key, meta.memory_key, legacyKey]
        .find((key) => typeof key === "string" && key.trim());
      const scoreVal =
        typeof entry.score === "number" && Number.isFinite(entry.score)
          ? entry.score
          : typeof meta.score === "number" && Number.isFinite(meta.score)
            ? meta.score
            : null;
      const urlCandidate =
        typeof entry.url === "string" && entry.url.trim()
          ? entry.url.trim()
          : typeof meta.url === "string" && meta.url.trim()
            ? meta.url.trim()
            : typeof meta.href === "string" && meta.href.trim()
              ? meta.href.trim()
              : null;
      return {
        id: cleanedId,
        source: cleanedSource || (sourceKey ? `memory:${sourceKey}` : `Source ${index + 1}`),
        source_ref: sourceKey ? { key: sourceKey } : null,
        text: textVal,
        score: scoreVal,
        url: urlCandidate,
        metadata: meta,
      };
    })
    .filter(Boolean);
};

const RagContextPanel = ({
  matches,
  status,
  defaultOpen = false,
  onToggle = null,
  className = "",
}) => {
  const normalized = useMemo(
    () => normalizeRagMatches(matches),
    [matches],
  );
  const [expanded, setExpanded] = useState(
    () => (defaultOpen ? true : false),
  );
  const navigate = useNavigate();

  if (normalized.length === 0) {
    if (status === "unavailable") {
      return <p className="rag-context" role="status">Saved context search was unavailable for this reply.</p>;
    }
    return null;
  }

  const toggleExpanded = () =>
    setExpanded((value) => {
      const next = !value;
      if (typeof onToggle === "function") {
        onToggle(next);
      }
      return next;
    });

  return (
    <div
      className={`rag-context${expanded ? " open" : ""}${
        className ? ` ${className}` : ""
      }`}
    >
      <button
        type="button"
        className="rag-toggle"
        aria-expanded={expanded}
        onClick={toggleExpanded}
      >
        <span className="rag-toggle-label">
          Retrieved context ({normalized.length})
        </span>
        <span className="rag-toggle-chevron" aria-hidden="true">
          {expanded ? "▾" : "▸"}
        </span>
      </button>
      {expanded && (
        <ul className="rag-context-list">
          {normalized.map((match, idx) => {
            const snippet =
              typeof match.text === "string" && match.text.length > 400
                ? `${match.text.slice(0, 397)}…`
                : match.text;
            const safeUrl =
              typeof match.url === "string" &&
              match.url.trim() &&
              (/^https?:\/\//i.test(match.url) || match.url.startsWith("/"))
                ? match.url
                : null;
            const similarity =
              typeof match.score === "number" && Number.isFinite(match.score)
                ? Math.max(0, Math.min(1, match.score))
                : null;
            const embeddingModel =
              match.metadata && typeof match.metadata.embedding_model === "string"
                ? match.metadata.embedding_model
                : null;
            const memoryKey = match.source_ref?.key;
            const via = match.metadata?.retrieved_via;
            const graphMatch = via === "graph";
            const lexicalMatch = via === "lexical";
            const fromTimeline = via === "reviewed_timeline" || via === "supporting_source";
            const scoreLabel = graphMatch ? "graph match" : lexicalMatch ? "word match" : "sim";
            const scoreTitle = graphMatch ? "Match to a graph name or relationship linked to this memory"
              : lexicalMatch ? "Word overlap score after chat ranking"
              : ["Similarity (1 = exact match, 0 = unrelated)", embeddingModel && `Embedding: ${embeddingModel}`]
                .filter(Boolean).join(". ");
            const eventId =
              (match.metadata && match.metadata.event_id) || null;
            const inspectorRows = [
              { label: "Source", value: match.source || `doc-${idx + 1}` },
              {
                label: "Reason",
                value:
                  fromTimeline
                    ? "supporting source for a reviewed, dated relationship"
                    : graphMatch
                    ? "A graph name or relationship matched the question and linked to this memory."
                    : lexicalMatch
                    ? "matched words in the query to the indexed source"
                    : similarity !== null
                    ? `retrieved by similarity ${similarity.toFixed(2)}`
                    : "retrieved by chat context search",
              },
              { label: "Embedding", value: lexicalMatch || graphMatch ? null : embeddingModel },
              { label: "Memory key", value: memoryKey },
              ...(match.metadata?.reviewed_current ? [{ label: "Source selection", value: "This is the current source for the reviewed relationship." }] : []),
              ...(match.metadata?.reviewed_timing ? [{ label: "Timing", value: "Selected using the reviewed dates for this question." }] : []),
              { label: "Evidence", value: match.id ? `id ${match.id}` : "" },
              { label: "Next", value: "Open in Knowledge to inspect or edit this source." },
            ];
            const openKnowledge = () => {
              if (memoryKey) {
                navigate(`/knowledge?tab=memory&key=${encodeURIComponent(memoryKey)}`);
                return;
              }
              if (eventId) {
                navigate(`/knowledge?tab=calendar&event_id=${encodeURIComponent(String(eventId))}`);
                return;
              }
              if (match.id) {
                navigate(`/knowledge?tab=documents&id=${encodeURIComponent(match.id)}`);
                return;
              }
              navigate("/knowledge?tab=documents");
            };
            return (
              <li key={match.id || idx} className="rag-context-item">
                <div className="rag-context-meta">
                  <button
                    type="button"
                    className="rag-source rag-source-link"
                    onClick={openKnowledge}
                    title="View in Knowledge browser"
                  >
                    {match.source || `doc-${idx + 1}`}
                  </button>
                  {similarity !== null && (
                    <span
                      className="rag-score"
                      title={scoreTitle}
                    >
                      {scoreLabel} {similarity.toFixed(2)}
                    </span>
                  )}
                  {match.id && (
                    <span className="rag-id" title="Document identifier">
                      #{match.id}
                    </span>
                  )}
                  {safeUrl && (
                    <a
                      className="rag-link"
                      href={safeUrl}
                      target="_blank"
                      rel="noreferrer"
                    >
                      open file
                    </a>
                  )}
                  {(memoryKey || eventId || match.id) && (
                    <button
                      type="button"
                      className="rag-link rag-view"
                      onClick={openKnowledge}
                      title="Open this match in Knowledge"
                    >
                      view
                    </button>
                  )}
                  <StateInspector
                    title="Why this context was attached"
                    summary="Float added this source from the retrieval pass for this chat turn."
                    rows={inspectorRows}
                    ariaLabel={`Explain retrieved context ${idx + 1}`}
                  />
                </div>
                {snippet && <p className="rag-snippet">{snippet}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};

export default RagContextPanel;

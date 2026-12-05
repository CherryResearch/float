import React, { useEffect, useId, useRef, useState } from "react";
import Dialog from "@mui/material/Dialog";
import DialogContent from "@mui/material/DialogContent";
import axios from "axios";
import EvidenceDate from "./EvidenceDate";
import { DisclosurePanel } from "./ui/UiControls";
import "../styles/MemoryConsolidation.css";

const ROOT = "/api/memory-consolidation";
const PAGE_SIZE = 8;
const views = {
  pending: { label: "Review queue", empty: "No suggestions waiting for review." },
  accepted: { label: "Working graph", empty: "No reviewed relationships yet." },
  dismissed: { label: "Dismissed", empty: "No dismissed suggestions." },
};
const jobLabels = {
  idle: "Ready to check memories",
  running: "Checking memories",
  awaiting_review: "Waiting for your review",
  complete: "Check complete",
  paused: "Check paused",
  budget_reached: "Check budget reached",
  error: "Check interrupted",
};

function requestError(error) {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : "Could not reach memory review. Try refreshing.";
}

function SourceKey({ sourceKey, onSelectSource }) {
  return onSelectSource ? (
    <button type="button" className="memory-review-source-key"
      onClick={(event) => onSelectSource(sourceKey, event.currentTarget)}>{sourceKey}</button>
  ) : <span>{sourceKey}</span>;
}

function SourcePreviews({ previews, onSelectSource }) {
  return (
    <dl>{previews.map(({ key, preview }) => (
      <React.Fragment key={key}>
        <dt><SourceKey sourceKey={key} onSelectSource={onSelectSource} /></dt>
        <dd>{preview || "Empty source"}</dd>
      </React.Fragment>
    ))}</dl>
  );
}

const isTemporalRecheck = (item) => item.kind === "temporal" && item.predicate === "needs_review";

function reviewedRelationshipLabel({ subject, changes = [] }) {
  const target = changes[0]?.target;
  const sharedTarget = target && changes.every((change) => change.target === target);
  return [subject, sharedTarget ? target : "Dated relationships"].filter(Boolean).join(" · ");
}

function EvidenceKeys({ keys, onSelectSource }) {
  if (!keys?.length) return null;
  return (
    <ul className="memory-review-citations" aria-label="Supporting memories">
      {keys.map((key) => <li key={key}><SourceKey sourceKey={key} onSelectSource={onSelectSource} /></li>)}
    </ul>
  );
}

function DatedValue({ label, value, date, basis, keys, onSelectSource }) {
  return (
    <div className="memory-review-dated-value">
      <dt>{label}{date && <> · {basis === "recorded" && "saved "}<EvidenceDate value={date} /></>}</dt>
      <dd>
        <strong>{value}</strong>
        <EvidenceKeys keys={keys} onSelectSource={onSelectSource} />
      </dd>
    </div>
  );
}

function TemporalChanges({ item, onSelectSource, acknowledged }) {
  const { changes = [], review_on: reviewOn, review_evidence_keys: reviewKeys, uncertainty } = item.temporal;
  return (
    <div className="memory-review-temporal">
      {!acknowledged && changes.map((change) => {
        const hasPrevious = Boolean(change.previous);
        return (
          <section key={JSON.stringify([change.relation, change.target, change.effective_from, change.value])}>
            <h5>{change.relation}{change.target && <> · {change.target}</>}</h5>
            <dl className="memory-review-comparison">
              {hasPrevious && <DatedValue label="Earlier" value={change.previous}
                date={change.previous_from} basis={change.previous_date_basis}
                keys={change.previous_evidence_keys} onSelectSource={onSelectSource} />}
              <DatedValue label={hasPrevious ? "Later" : "Observation"} value={change.value}
                date={change.effective_from} basis={change.date_basis}
                keys={change.evidence_keys} onSelectSource={onSelectSource} />
            </dl>
          </section>
        );
      })}
      {reviewOn && <div className="memory-review-recheck">
        <strong>{isTemporalRecheck(item) ? "Scheduled review" : `Recheck ${reviewOn.length === 7 ? "in" : "on"}`} <EvidenceDate value={reviewOn} /></strong>
        <EvidenceKeys keys={reviewKeys} onSelectSource={onSelectSource} />
      </div>}
      {!acknowledged && uncertainty?.length > 0 && <div className="memory-review-open-questions">
        <h5>Still unclear</h5>
        <ul>{uncertainty.map((text) => <li key={text}>{text}</li>)}</ul>
      </div>}
      {item.source_previews.length > 0 && <DisclosurePanel title={`Source excerpts (${item.source_previews.length})`}>
        <SourcePreviews previews={item.source_previews} onSelectSource={onSelectSource} />
      </DisclosurePanel>}
    </div>
  );
}

function ReviewWorkspace({ active, onSelectSource }) {
  const [view, setView] = useState("pending");
  const [offset, setOffset] = useState(0);
  const [filterDraft, setFilterDraft] = useState("");
  const [graphFilter, setGraphFilter] = useState("");
  const [revision, setRevision] = useState(0);
  const [page, setPage] = useState(null);
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    let timer;
    async function refresh() {
      try {
        const params = { limit: PAGE_SIZE, offset };
        if (view !== "accepted") params.status = view;
        else if (graphFilter) params.q = graphFilter;
        const [jobResponse, pageResponse] = await Promise.all([
          axios.get(`${ROOT}/job`, options),
          axios.get(`${ROOT}/${view === "accepted" ? "graph" : "review"}`, { ...options, params }),
        ]);
        if (controller.signal.aborted) return;
        const current = jobResponse.data;
        const result = pageResponse.data;
        setJob(current);
        setError("");
        if (offset > 0 && offset >= result.total) {
          setOffset(Math.floor(Math.max(0, result.total - 1) / PAGE_SIZE) * PAGE_SIZE);
          return;
        }
        setPage({ items: result.edges ?? result.proposals, total: result.total });
        if (current.state === "running" ||
            (current.state === "awaiting_review" && view === "pending" && !result.total)) {
          timer = setTimeout(refresh, 5000);
        }
      } catch (problem) {
        if (!controller.signal.aborted) {
          setError(requestError(problem));
          setPage(null);
        }
      }
    }
    refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [active, view, offset, revision, graphFilter]);

  const changeView = (next) => {
    if (next === view) return;
    setView(next);
    setOffset(0);
    setPage(null);
    setNotice("");
  };

  const changePage = (next) => {
    setOffset(next);
    setPage(null);
  };

  const applyFilter = (value) => {
    const next = value.trim();
    setFilterDraft(next);
    if (next === graphFilter) return;
    setOffset(0);
    setPage(null);
    setGraphFilter(next);
  };

  const review = async (item, decision) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload = item.revision ? { decision, revision: item.revision } : { decision };
      await axios.post(`${ROOT}/review/${encodeURIComponent(item.id)}`, payload);
      setNotice({
        accept: item.acknowledgment_only ? "Review recorded. The confirmed source is unchanged."
          : isTemporalRecheck(item) ? "Relationship review recorded." : "Added to the working graph.",
        dismiss: "Suggestion dismissed.", reopen: "Returned to the review queue.",
      }[decision]);
      setRevision((value) => value + 1);
    } catch (problem) {
      if (problem?.response?.status === 409 || problem?.response?.status === 404) {
        setNotice("This suggestion changed. The list has been refreshed.");
        setRevision((value) => value + 1);
      } else {
        setError(requestError(problem));
      }
    } finally {
      setBusy(false);
    }
  };

  const control = async (action) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const url = action === "start" ? `${ROOT}/job` : `${ROOT}/job/${encodeURIComponent(job.id)}/${action}`;
      const response = await axios.post(url);
      setJob(response.data);
      setRevision((value) => value + 1);
    } catch (problem) {
      setError(requestError(problem));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="memory-review-workspace">
      {job && (
        <div className="memory-review-job">
          <div>
            <strong>{jobLabels[job.state] ?? job.state}</strong>
            {job.id && <small>{job.origin === "review_date" && !job.scanned
              ? "A relationship reached its review date."
              : <>Pass {job.pass_number} · {job.eligible ?? job.scanned} eligible of {job.scanned} source checks · {job.proposed} suggested</>}</small>}
          </div>
          {(job.state === "idle" || job.state === "complete") &&
            <button type="button" disabled={busy} onClick={() => control("start")}>Check memories</button>}
          {(job.state === "running" || job.state === "awaiting_review") &&
            <button type="button" disabled={busy} onClick={() => control("pause")}>Pause check</button>}
          {["paused", "budget_reached", "error"].includes(job.state) &&
            <button type="button" disabled={busy} onClick={() => control("resume")}>Resume check</button>}
        </div>
      )}
      <div className="memory-review-nav" role="group" aria-label="Review views">
        {Object.entries(views).map(([id, entry]) => (
          <button type="button" key={id} aria-pressed={view === id} disabled={busy} onClick={() => changeView(id)}>{entry.label}</button>
        ))}
        <button type="button" className="memory-review-refresh" disabled={busy} onClick={() => setRevision((value) => value + 1)}>Refresh</button>
      </div>
      {view === "accepted" && (
        <form className="memory-review-filter" role="search" aria-label="Search working graph"
          onSubmit={(event) => { event.preventDefault(); applyFilter(filterDraft); }}>
          <label>
            Tag or source key starts with
            <input type="search" value={filterDraft} maxLength={200}
              onChange={(event) => setFilterDraft(event.target.value)} />
          </label>
          <button type="submit">Search graph</button>
          {graphFilter && <button type="button" onClick={() => applyFilter("")}>Clear search</button>}
        </form>
      )}
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {!page && !error && <p role="status">Loading memory review…</p>}
      {page && !page.items.length && <p>{view === "accepted" && graphFilter
        ? `No reviewed relationships match “${graphFilter}”.` : views[view].empty}</p>}
      {page?.items.map((item) => {
        const recheck = isTemporalRecheck(item);
        const reviewed = view === "accepted" && item.temporal;
        const acknowledged = reviewed && recheck;
        const title = acknowledged ? "Relationship review completed" : reviewed ? reviewedRelationshipLabel(item.temporal) : item.label;
        const qualifier = reviewed && !recheck ? null : item.temporal?.subject || item.tag;
        const reviewedDate = reviewed && item.reviewed_at ? new Date(item.reviewed_at * 1000) : null;
        return <article className="memory-review-suggestion" key={item.id} aria-label={title}>
          <h4>{title}{qualifier ? ` · ${qualifier}` : ""}</h4>
          {reviewedDate && <p>Reviewed <time dateTime={reviewedDate.toISOString()}>
            {reviewedDate.toLocaleDateString(undefined, { dateStyle: "medium" })}</time></p>}
          {!reviewed && <p>{item.reason}</p>}
          {item.temporal ? <TemporalChanges item={item} onSelectSource={onSelectSource}
            acknowledged={acknowledged} />
            : <SourcePreviews previews={item.source_previews} onSelectSource={onSelectSource} />}
          <div className="memory-review-decisions">
            {view === "pending" ? <>
              <button type="button" disabled={busy} onClick={() => review(item,"accept")}>{recheck || item.acknowledgment_only ? "Mark reviewed" : "Accept"}</button>
              <button type="button" disabled={busy} onClick={() => review(item,"dismiss")}>Dismiss</button>
            </> : <button type="button" disabled={busy} onClick={() => review(item,"reopen")}>Return to review</button>}
          </div>
        </article>;
      })}
      {page && page.total > PAGE_SIZE && (
        <div className="memory-review-pagination" aria-label="Review pagination">
          <button type="button" disabled={busy || offset === 0} onClick={() => changePage(offset - PAGE_SIZE)}>Previous</button>
          <span>{offset + 1}–{Math.min(offset + PAGE_SIZE, page.total)} of {page.total}</span>
          <button type="button" disabled={busy || offset + PAGE_SIZE >= page.total} onClick={() => changePage(offset + PAGE_SIZE)}>Next</button>
        </div>
      )}
    </div>
  );
}

export function MemoryReviewDialog({ open, onClose, onSelectSource }) {
  const id = useId();
  const sourceButton = useRef(null);
  const closeButton = useRef(null);
  const openSource = onSelectSource && ((key, button) => {
    sourceButton.current = button;
    onSelectSource(key);
  });
  return (
    <Dialog open={open} onClose={onClose} keepMounted maxWidth={false}
      transitionDuration={0} className="memory-review-dialog"
      PaperProps={{ "aria-modal": true }}
      aria-labelledby={id + "-title"} aria-describedby={id + "-description"}
      TransitionProps={{ onExited: () => window.dispatchEvent(new Event("float-memory-review-closed")), onEntered: () => {
        const target = sourceButton.current;
        (target?.isConnected ? target : closeButton.current)?.focus();
        sourceButton.current = null;
      } }}>
      <header className="memory-review-header">
        <div>
          <h2 id={id + "-title"}>Memory review</h2>
          <p id={id + "-description"}>Review suggested changes and the memories that support them.</p>
        </div>
        <button type="button" className="memory-review-close" aria-label="Close memory review"
          ref={closeButton} onClick={onClose}>Close</button>
      </header>
      <DialogContent className="memory-review-content">
        <ReviewWorkspace active={open} onSelectSource={openSource} />
      </DialogContent>
    </Dialog>
  );
}

export default function MemoryConsolidationPanel({ onOpenReview, onSelectSource }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button type="button" className="chip memory-chip" aria-haspopup="dialog"
        onClick={() => onOpenReview ? onOpenReview() : setOpen(true)}>
        Review memories
      </button>
      {!onOpenReview && (
        <MemoryReviewDialog open={open} onClose={() => setOpen(false)} onSelectSource={
          onSelectSource && ((key) => {
            setOpen(false);
            onSelectSource(key);
          })
        } />
      )}
    </>
  );
}

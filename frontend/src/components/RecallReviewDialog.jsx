import React, { useCallback, useEffect, useRef, useState } from "react";
import Button from "@mui/material/Button";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";

export function useRecallReview(sessionId) {
  const [review, setReview] = useState(null);
  const pending = useRef(null);
  const epoch = useRef(0);

  const decide = useCallback((decision) => {
    const resolve = pending.current;
    pending.current = null;
    setReview(null);
    resolve?.(decision);
  }, []);

  const dismiss = useCallback(() => {
    epoch.current += 1;
    decide(null);
  }, [decide]);
  useEffect(() => dismiss, [sessionId, dismiss]);

  const withRecallReview = useCallback(async (payload, post) => {
    const started = epoch.current;
    let request = payload;
    while (true) {
      let detail;
      try {
        const result = await post(request);
        if (result?.status !== 409 || result.error?.code !== "recall_review_required") {
          return result;
        }
        detail = result.error;
      } catch (error) {
        detail = error?.response?.data?.detail;
        if (error?.response?.status !== 409 || detail?.code !== "recall_review_required") throw error;
      }
      // A late preview belongs to the conversation and request that produced it.
      let decision;
      if (started === epoch.current) {
        decision = await new Promise((resolve) => {
          pending.current = resolve;
          setReview(detail);
        });
      }
      if (!decision || started !== epoch.current) {
        throw Object.assign(new Error("Recall review cancelled"), {
          code: "USER_CANCELLED",
          recallReviewCancelled: true,
        });
      }
      request = {
        ...payload,
        message_id: detail.message_id || payload.message_id,
        recall_review: { id: detail.review_id, decision },
      };
    }
  }, []);

  return { review, decide, dismiss, withRecallReview };
}

export default function RecallReviewDialog({ review, decide }) {
  if (!review) return null;
  return (
    <Dialog open onClose={() => decide(null)} aria-labelledby="recall-review-title" fullWidth maxWidth="sm">
      <DialogTitle id="recall-review-title">Include these sources in your message?</DialogTitle>
      <DialogContent dividers>
        {review.sources.map((source, index) => (
          <section key={index}>
            <strong>{source.label}</strong>
            <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{source.snippet}</p>
          </section>
        ))}
      </DialogContent>
      <DialogActions sx={{ flexWrap: "wrap" }}>
        <Button onClick={() => decide(null)}>Cancel send</Button>
        <Button onClick={() => decide("omit")}>Send without sources</Button>
        <Button variant="contained" onClick={() => decide("include")}>Include sources and send</Button>
      </DialogActions>
    </Dialog>
  );
}

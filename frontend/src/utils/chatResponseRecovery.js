import axios from "axios";
import { isFinalToolContinuation } from "./toolContinuations";

// A lost HTTP response must not cause the same turn or its tools to run again.
// Read the already-reserved message while the original request is still pending.
export const waitForChatResponse = (
  request,
  {
    readConversation, messageId, signal, matchesAttempt, pollMs = 30000,
    maxWaitMs = 30 * 60 * 1000, recoverTransportErrors = false,
    recoveryPollMs = 3000, recoveryWaitMs = 90000,
  },
) => new Promise((resolve, reject) => {
  let settled = false;
  let pollTimer;
  let deadlineTimer;
  let recoveryTimer;
  let checking = false;
  let requestError;
  let recoveringDelivery = false;
  const finish = (callback, value) => {
    if (settled) return;
    settled = true;
    clearTimeout(pollTimer);
    clearTimeout(deadlineTimer);
    clearTimeout(recoveryTimer);
    signal?.removeEventListener("abort", onAbort);
    callback(value);
  };
  const onAbort = () => {
    const error = new Error("Generation cancelled");
    error.code = "ERR_CANCELED";
    finish(reject, error);
  };
  const unknownOutcome = () => {
    const error = new Error("Float stopped waiting for the response. The request may still be running; check the saved conversation before sending it again.");
    error.code = "REQUEST_OUTCOME_UNKNOWN";
    if (requestError) error.cause = requestError;
    finish(reject, error);
  };
  const checkSavedMessage = async () => {
    if (settled || checking) return;
    checking = true;
    try {
      const data = await readConversation();
      if (settled) return;
      const message = data?.messages?.find((entry) => entry?.id === messageId);
      const metadata = message?.metadata || {};
      const status = String(metadata.status || "").toLowerCase();
      const matchingAttempt = !matchesAttempt || matchesAttempt(metadata);
      // Older provider failures were saved without a completion timestamp.
      // Continuation partial receipts also omit it, but carry an exact attempt.
      const finished = status === "error" || (
        (Boolean(metadata.timing?.completed_at) ||
          (matchesAttempt && matchingAttempt && metadata.tool_continued === true)) &&
        ["complete", "completed", "cancelled", "canceled", "timeout", "partial"].includes(status)
      );
      const awaitingTools = status === "pending" && metadata.tool_response_pending &&
        message?.tools?.some((tool) => tool?.id || tool?.request_id);
      if ((finished || awaitingTools) && matchingAttempt) {
        finish(resolve, {
          message: message.text || "",
          thought: Array.isArray(message.thoughts) ? message.thoughts.join("") : "",
          tools_used: message.tools || [],
          metadata: { ...metadata, recovered_from_conversation: true },
        });
        return;
      }
    } catch {
      // A temporary read failure is not evidence that the original request failed.
    } finally {
      checking = false;
    }
    if (requestError && !recoveringDelivery) finish(reject, requestError);
    else if (!settled) pollTimer = setTimeout(checkSavedMessage, recoveringDelivery ? recoveryPollMs : pollMs);
  };
  Promise.resolve(request).then(
    (value) => finish(resolve, value),
    (error) => {
      if (settled) return;
      const cancelled = error?.code === "ERR_CANCELED" || error?.name === "CanceledError" || signal?.aborted;
      if (cancelled) {
        finish(reject, error);
        return;
      }
      requestError = error;
      const status = error?.response?.status;
      recoveringDelivery = recoverTransportErrors && (!error?.response || status === 408 || status >= 500);
      if (recoveringDelivery || (matchesAttempt && error?.response)) {
        // The route may have saved the failed attempt before returning an HTTP error.
        clearTimeout(pollTimer);
        if (recoveringDelivery) recoveryTimer = setTimeout(unknownOutcome, recoveryWaitMs);
        void checkSavedMessage();
      } else {
        finish(reject, error);
      }
    },
  );
  signal?.addEventListener("abort", onAbort, { once: true });
  if (signal?.aborted) {
    onAbort();
    return;
  }
  pollTimer = setTimeout(checkSavedMessage, pollMs);
  // These deadlines release the UI wait without aborting or replaying provider work.
  deadlineTimer = setTimeout(unknownOutcome, maxWaitMs);
});

// A continuation reuses its message ID. Recover its newer exact-batch receipt,
// or an authoritative final receipt already covering all requested results.
export const postToolContinuation = (payload, previousMetadata = {}, { signal } = {}) => {
  const previousAttempt = previousMetadata?.tool_continuation_attempt
    ?? previousMetadata?.tool_continuation_rounds ?? 0;
  const expectedIds = payload.retry_failed_continuation_attempt && previousMetadata?.tool_continue_request_ids?.length
    ? previousMetadata.tool_continue_request_ids
    : (payload.tools || []).map((tool) => tool.id || tool.request_id);
  return waitForChatResponse(
    axios.post("/api/chat/continue", payload, ...(signal ? [{ signal }] : [])).then((res) => res.data),
    {
      messageId: payload.message_id,
      signal,
      recoverTransportErrors: true,
      readConversation: async () => (await axios.get(
        `/api/conversations/${encodeURIComponent(payload.session_id)}`, { timeout: 15000, ...(signal ? { signal } : {}) },
      )).data,
      matchesAttempt: (metadata) => {
        const ids = metadata.tool_continue_request_ids;
        const attempt = metadata.tool_continuation_attempt;
        const finalReceipt = isFinalToolContinuation(metadata) && !metadata.tool_response_pending;
        const coveredIds = metadata.tool_continue_evidence_request_ids || ids;
        if (finalReceipt && !payload.retry_failed_continuation_attempt && attempt >= previousAttempt &&
          expectedIds.length > 0 && Array.isArray(coveredIds) && expectedIds.every((id) => coveredIds.includes(id))) return true;
        return attempt > previousAttempt && Array.isArray(ids) &&
          ids.length === expectedIds.length && expectedIds.every((id) => ids.includes(id));
      },
    },
  );
};

export const stableValue = (value) => {
  if (
    value === null ||
    typeof value === "string" ||
    typeof value === "number" ||
    typeof value === "boolean"
  ) {
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => stableValue(item));
  }
  if (value && typeof value === "object") {
    return Object.keys(value)
      .sort()
      .reduce((acc, key) => {
        acc[key] = stableValue(value[key]);
        return acc;
      }, {});
  }
  return String(value);
};

const fnv1a = (input) => {
  let hash = 0x811c9dc5;
  const text = String(input || "");
  for (const char of text) {
    hash ^= char.codePointAt(0);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(16).padStart(8, "0");
};

// Keep signature aliases aligned with backend/app/tool_names.py. Aliases are
// accepted for compatibility but never appear as duplicate model tools.
const TOOL_NAME_ALIASES = {
  camera: "camera.capture",
  "memory.read": "recall",
  "memory.recall": "recall",
  "memory.search": "recall",
  "memory.store": "remember",
  "memory.write": "remember",
  "memory.remember": "remember",
  "open.url": "computer.navigate",
  "browser.open": "computer.navigate",
  shell: "shell.exec",
  patch: "patch.apply",
  mcp: "mcp.call",
  writefile: "write_file",
  readfile: "read_file",
  listdir: "list_dir",
  tool: "help",
  tools: "help",
};

const canonicalToolName = (value) => {
  const name = typeof value === "string" ? value.trim() : "";
  return TOOL_NAME_ALIASES[name] || name;
};

export const failedToolContinuationAttempt = (metadata = {}) => {
  const attempt = metadata?.tool_continuation_attempt ?? metadata?.tool_continuation_rounds;
  const emptyAnswer = metadata?.status === "partial" &&
    metadata.empty_tool_continuation === true &&
    metadata.continuation_stop_reason === "empty_after_tool_results";
  if (
    (metadata?.status !== "error" && !emptyAnswer) || !metadata.tool_continued ||
    !Number.isInteger(attempt) || attempt < 1 ||
    !(metadata.tool_continue_signature_sha256 || metadata.tool_continue_signature)
  ) return null;
  return attempt;
};

export const isSuccessfulToolContinuation = (metadata = {}) =>
  ["complete", "completed"].includes(String(metadata.status || "").trim().toLowerCase()) &&
  !metadata.error && !metadata.empty_response &&
  !metadata.unresolved_tool_loop && !metadata.tool_response_pending;

export const isFinalToolContinuation = (metadata = {}) =>
  ["complete", "completed"].includes(String(metadata?.status || "").trim().toLowerCase()) &&
  (metadata?.tool_continuation_final_answer === true || (
    // Older completed tool answers predate the explicit final marker.
    metadata?.tool_continuation_final_answer !== false &&
    metadata?.tool_continued === true && isSuccessfulToolContinuation(metadata) &&
    !metadata.inline_tool_continuation_pending && !metadata.tool_result_continuation_pending &&
    !metadata.empty_tool_continuation && !metadata.output_truncated &&
    !metadata.tool_result_text_retry_failed && !metadata.continuation_stop_reason &&
    !metadata.tool_free_turn_failed && !metadata.continuation_superseded &&
    !metadata.tool_continuation_limit_reached &&
    !["tool_call", "tool_calls", "function_call", "function_calls", "requires_action"].includes(
      String(metadata.finish_reason || metadata.stop_reason || "").trim().toLowerCase(),
    )
  ));

const continuationAttempt = (metadata) => {
  const attempt = metadata?.tool_continuation_attempt ?? metadata?.tool_continuation_rounds;
  return Number.isInteger(attempt) && attempt > 0 ? attempt : null;
};

export const shouldApplyToolContinuationResponse = (
  currentMetadata = {},
  responseMetadata = {},
  requestMetadata = {},
) => {
  const currentAttempt = continuationAttempt(currentMetadata);
  const responseAttempt = continuationAttempt(responseMetadata);
  const requestAttempt = continuationAttempt(requestMetadata);
  // Different tool batches can finish out of order across the UI coordinators.
  if (currentAttempt !== null) {
    if (responseAttempt !== null && responseAttempt < currentAttempt) return false;
    if (responseAttempt === null && currentAttempt > (requestAttempt ?? 0)) return false;
  }
  return !isFinalToolContinuation(currentMetadata) || isFinalToolContinuation(responseMetadata);
};

export const toolContinuationResponseMetadata = (metadata = {}) => {
  if (isSuccessfulToolContinuation(metadata)) {
    // A completed follow-up supersedes failure flags from the previous attempt.
    return {
      continuation_stop_reason: null,
      tool_answer_empty_reason: null,
      empty_tool_continuation: false,
      unresolved_tool_loop: false,
      tool_continuation_limit_reached: false,
      tool_result_text_retry_failed: false,
      tool_response_pending: false,
      inline_tool_continuation_pending: false,
      tool_result_continuation_pending: false,
      ...metadata,
    };
  }
  if (!metadata.error && metadata.status !== "error") return metadata;
  return {
    ...metadata,
    status: "error",
    tool_response_pending: false,
    inline_tool_continuation_pending: false,
    tool_result_continuation_pending: false,
  };
};

export const toolContinuationFailureNotice = (message, tools) => {
  const metadata = message?.metadata;
  if (metadata?.tool_continuation_delivery_failed) {
    return "Float didn’t receive the model follow-up. Check the saved reply before trying again.";
  }
  if (!metadata?.tool_continued || metadata.status !== "error") return "";
  const recallSucceeded = tools.length > 0 && tools.every((tool) =>
    canonicalToolName(tool.name) === "recall" &&
    ["invoked", "ok", "success", "complete", "completed"].includes(tool.status) &&
    tool.result != null && tool.result?.ok !== false &&
    !["error", "failed", "denied"].includes(tool.result?.status),
  );
  if (metadata.category === "connection_error") {
    return recallSucceeded
      ? "Recall succeeded. Float couldn’t reach the model to finish the reply."
      : "Float couldn’t reach the model to finish the reply after the tool results arrived.";
  }
  return recallSucceeded
    ? "Recall succeeded. The model follow-up failed."
    : "The model follow-up failed after the tool results arrived.";
};

export const markToolContinuationDeliveryFailed = (state, sessionId, messageId, requestMetadata) => {
  if (state.sessionId !== sessionId || !Array.isArray(state.conversation)) return state;
  return {
    ...state,
    conversation: state.conversation.map((message) => {
      if (message?.id !== messageId || isFinalToolContinuation(message.metadata)) return message;
      if (requestMetadata && (continuationAttempt(message.metadata) ?? 0) > (continuationAttempt(requestMetadata) ?? 0)) return message;
      if (!message.metadata?.tool_response_pending &&
        (!requestMetadata || ["complete", "completed", "cancelled", "canceled"].includes(message.metadata?.status))) return message;
      return {
        ...message,
        metadata: { ...message.metadata, tool_continuation_delivery_failed: true },
      };
    }),
  };
};

export const buildToolContinuationSignature = (tools, options = {}) => {
  const includeIds = options?.includeIds !== false;
  const normalized = (Array.isArray(tools) ? tools : [])
    .filter((tool) => tool && typeof tool === "object")
    .map((tool) => ({
      ...(includeIds
        ? {
            id:
              tool.id !== null && typeof tool.id !== "undefined"
                ? String(tool.id)
                : tool.request_id !== null && typeof tool.request_id !== "undefined"
                  ? String(tool.request_id)
                  : null,
          }
        : {}),
      name:
        typeof tool.name === "string"
          ? canonicalToolName(tool.name)
          : typeof tool.tool === "string"
            ? canonicalToolName(tool.tool)
            : "",
      status: typeof tool.status === "string" ? tool.status.trim().toLowerCase() : "",
      args:
        tool.args && typeof tool.args === "object" && !Array.isArray(tool.args)
          ? stableValue(tool.args)
          : {},
      result: Object.prototype.hasOwnProperty.call(tool, "result")
        ? stableValue(tool.result)
        : null,
    }))
    .filter((tool) => (includeIds ? tool.id || tool.name : tool.name));
  if (!normalized.length) return "";
  try {
    return fnv1a(JSON.stringify(stableValue(normalized)));
  } catch {
    return "";
  }
};

const activeToolContinuationLocks = new Set();

export const TOOL_CONTINUATION_ATTEMPT_RESET_EVENT =
  "float:tool-continuation-attempt-reset";

export const announceToolContinuationAttemptReset = ({
  sessionId,
  messageId,
} = {}) => {
  const normalizedMessageId = String(messageId || "").trim();
  if (
    !normalizedMessageId ||
    typeof window === "undefined" ||
    typeof window.dispatchEvent !== "function" ||
    typeof CustomEvent !== "function"
  ) {
    return false;
  }
  window.dispatchEvent(
    new CustomEvent(TOOL_CONTINUATION_ATTEMPT_RESET_EVENT, {
      detail: {
        sessionId: String(sessionId || "").trim(),
        messageId: normalizedMessageId,
      },
    }),
  );
  return true;
};

export const buildToolContinuationLockKey = ({
  sessionId,
  messageId,
  tools,
} = {}) => {
  const sessionPart = String(sessionId || "").trim() || "default";
  const messagePart = String(messageId || "").trim();
  const exactSignature = buildToolContinuationSignature(tools);
  if (!messagePart || !exactSignature) return "";
  return `${sessionPart}:${messagePart}:${exactSignature}`;
};

export const acquireToolContinuationLock = (key) => {
  const normalized = String(key || "").trim();
  if (!normalized) return false;
  if (activeToolContinuationLocks.has(normalized)) return false;
  activeToolContinuationLocks.add(normalized);
  return true;
};

export const releaseToolContinuationLock = (key) => {
  const normalized = String(key || "").trim();
  if (!normalized) return;
  activeToolContinuationLocks.delete(normalized);
};

export const hasMatchingToolContinuationSignature = (
  metadata,
  tools,
  options = {},
) => {
  if (!metadata || typeof metadata !== "object" || metadata.unresolved_tool_loop) {
    return false;
  }
  const includeIds = options?.includeIds !== false;
  const metadataKey =
    typeof options?.metadataKey === "string" && options.metadataKey.trim()
      ? options.metadataKey.trim()
      : includeIds
        ? "tool_continue_signature"
        : "tool_continue_semantic_signature";
  const current = buildToolContinuationSignature(tools, { includeIds });
  const saved =
    typeof metadata[metadataKey] === "string"
      ? metadata[metadataKey].trim().toLowerCase()
      : "";
  return Boolean(current && saved && current === saved);
};

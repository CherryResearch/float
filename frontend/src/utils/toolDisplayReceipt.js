const countLine = /^(?:[-*]\s*)?(?:[\w.-]{1,64}:\s*)?(?:count\s*[:=]\s*\d+|\d+\s+(?:items?|results?|outputs?|entries|files?))[.!]?$/i;
const summaryHeader = /^(?:completed tool outcomes:|tool results:|I couldn't finish the continuation from tool results\.|I stopped the tool continuation to prevent a runaway loop\. Review the completed results or start a new turn\.)$/i;

export function displayedAnswerKind(text) {
  if (!text) return "empty";
  if (text.length > 4096) return "text";
  const lines = text.split(/\n/).map((line) => line.trim()).filter((line) => line && !summaryHeader.test(line));
  return lines.length && lines.every((line) => countLine.test(line)) ? "count_only" : "text";
}

const privateFlags = ["private", "private_memory_history", "no_store", "no-store", "graph_local_only",
  "withheld", "hidden", "redacted", "encrypted"];
const privateRecord = (record) => privateFlags.some((key) => record[key]) ||
  record.private_memory_answer != null || ["cache_control", "cache-control", "Cache-Control"].some(
    (key) => String(record[key] || "").toLowerCase().includes("no-store"),
  ) ||
  !["", "default", "public"].includes(String(record.privacy_mode || "").toLowerCase()) ||
  !["", "public", "mundane", "personal"].includes(String(record.sensitivity || "").toLowerCase());

// Tool receipts and the paired user turn can each carry a no-store policy.
export function mayObserve(...nodes) {
  let remaining = 4096;
  while (nodes.length) {
    const node = nodes.pop();
    if (!node || typeof node !== "object") continue;
    if (privateRecord(node)) return false;
    for (const key in node) {
      if (!Object.hasOwn(node, key)) continue;
      if (--remaining < 0) return false;
      if (node[key] && typeof node[key] === "object") nodes.push(node[key]);
    }
  }
  return true;
}

export function displayReceiptStatus(message, tools) {
  const meta = message.metadata || {};
  if (tools.some((tool) => tool.name === "search_memory_history")) return null;
  if (!tools.length && !meta.tool_continued) return null;
  if (meta.tool_continuation_delivery_failed) return "error";
  switch (meta.status) {
    case "complete": case "completed": return "complete";
    case "partial": case "error": case "pending": return meta.status;
    case "cancelled": case "canceled": return "stopped";
    default: return !meta.status && meta.tool_response_pending ? "pending" : null;
  }
}

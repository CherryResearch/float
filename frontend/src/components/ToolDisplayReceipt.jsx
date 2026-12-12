import { useEffect } from "react";
import axios from "axios";

import { displayedAnswerKind, mayObserve } from "../utils/toolDisplayReceipt";

const badgeNames = new Map([
  ["partial", "partial"], ["error", "error"], ["tool done", "tool_done"],
  ["using tool", "using_tool"], ["token cap", "token_cap"], ["stopped", "stopped"],
]);

// Observe the last answer phase (or its badge when empty) after React commits it.
// The cache belongs to this open chat and retains only its last content-free receipt.
export default function ToolDisplayReceipt({ rows, cache, sessionId, messageId, status, toolCount, turn, userTurn }) {
  useEffect(() => {
    const row = rows.current[messageId];
    if (!row || !sessionId || !messageId || typeof IntersectionObserver !== "function" || !mayObserve(turn, userTurn)) return undefined;
    const body = row.querySelector(":scope > .markdown-body[data-tool-answer-body], :scope > .tool-continuation-phase-stack > .tool-continuation-phase:last-child > .markdown-body");
    // Mixed UI and media have no reliable text-only measure. Skip them.
    if (!body || body.querySelector(".inline-tool-placeholder, button, [role=button], [hidden], [aria-hidden=true], input, details, img, svg, video, audio, canvas, iframe, style, script, .katex")) return undefined;
    const badge = row.querySelector(":scope > .message-meta > .message-status-chip");
    const target = body.textContent?.trim() ? body : (badge || row);
    let intersects = false;
    let active = true;
    function report() {
      if (!active || !intersects || document.visibilityState !== "visible" || !target.isConnected) return;
      const text = (body.innerText ?? body.textContent ?? "").trim();
      const payload = {
        session_id: sessionId, message_id: messageId, status, badge: badgeNames.get(badge?.textContent) || "none",
        answer_kind: displayedAnswerKind(text), answer_chars: Math.min(text.length, 1000000),
        tool_count: Math.min(toolCount, 256),
      };
      // A changing length on its own can be a token stream. Report shape transitions.
      const signature = JSON.stringify([messageId, status, payload.badge, payload.answer_kind, payload.tool_count]);
      if (cache.signature === signature) return;
      payload.observation = cache.messageId === messageId ? "display_changed" : "first_display";
      Object.assign(cache, { messageId, signature });
      // Diagnostics are best effort. A failed POST must never affect the reply or retry a tool.
      void axios.post("/api/chat/tool-display-receipt", payload, { timeout: 3000 }).catch(() => {});
    }
    const observer = new IntersectionObserver((entries) => {
      let latest;
      for (const entry of entries) {
        if (entry.target === target && (!latest || entry.time >= latest.time)) latest = entry;
      }
      if (!latest) return;
      intersects = latest.isIntersecting && latest.intersectionRect.width > 0 && latest.intersectionRect.height > 0;
      report();
    }, { threshold: [0, 1e-9] }); // Also notify when edge contact becomes positive area.
    function refreshVisibility() {
      // Returning to the tab can change its scroll position. Request a fresh intersection.
      intersects = false;
      observer.unobserve(target);
      if (document.visibilityState === "visible") observer.observe(target);
    }
    observer.observe(target);
    document.addEventListener("visibilitychange", refreshVisibility);
    return () => {
      active = false;
      observer.disconnect();
      document.removeEventListener("visibilitychange", refreshVisibility);
    };
  }, [rows, cache, sessionId, messageId, status, toolCount, turn, userTurn]);
  return null;
}

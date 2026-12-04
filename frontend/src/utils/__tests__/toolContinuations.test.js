import { describe, expect, it } from "vitest";

import {
  buildToolContinuationLockKey,
  buildToolContinuationSignature,
  failedToolContinuationAttempt,
  hasMatchingToolContinuationSignature,
  isFinalToolContinuation,
  markToolContinuationDeliveryFailed,
  shouldApplyToolContinuationResponse,
  toolContinuationResponseMetadata,
} from "../toolContinuations";

describe("tool continuation signatures", () => {
  it("marks unknown delivery before pending metadata arrives while preserving newer receipts", () => {
    const message = { id: "m", role: "ai", text: "Requested tools." };
    const state = { sessionId: "s", conversation: [message] };
    expect(markToolContinuationDeliveryFailed(state, "s", "m", {}).conversation[0].metadata.tool_continuation_delivery_failed).toBe(true);
    for (const metadata of [
      { status: "complete", tool_continuation_final_answer: true, tool_response_pending: true },
      { status: "pending", tool_continuation_attempt: 3, tool_response_pending: true },
      { status: "cancelled" },
    ]) {
      const saved = { ...message, metadata };
      expect(markToolContinuationDeliveryFailed({ ...state, conversation: [saved] }, "s", "m", { tool_continuation_attempt: 2 }).conversation[0]).toBe(saved);
    }
  });

  it("stops automatic work only for a completed final answer", () => {
    expect(isFinalToolContinuation({ status: "complete", tool_continuation_final_answer: true, tool_response_pending: true })).toBe(true);
    expect(isFinalToolContinuation({ status: "partial", tool_continuation_final_answer: true })).toBe(false);
    expect(isFinalToolContinuation({ status: "complete" })).toBe(false);
  });

  it("protects legacy ordinary completed tool answers without blocking unfinished tool rounds", () => {
    const completed = { status: "complete", tool_continued: true, tool_continuation_attempt: 4 };
    expect(isFinalToolContinuation(completed)).toBe(true);
    expect(isFinalToolContinuation({ ...completed, status: "completed" })).toBe(true);
    for (const override of [
      { status: "pending" }, { status: "partial" }, { tool_continued: false },
      { tool_response_pending: true }, { inline_tool_continuation_pending: true },
      { tool_result_continuation_pending: true }, { error: "Provider error" },
      { empty_response: true }, { empty_tool_continuation: true }, { unresolved_tool_loop: true },
      { output_truncated: true }, { tool_result_text_retry_failed: true },
      { continuation_stop_reason: "empty_after_tool_results" },
      { tool_continuation_final_answer: false }, { tool_free_turn_failed: true },
      { continuation_superseded: true }, { tool_continuation_limit_reached: true },
      ...["tool_call", "tool_calls", "function_call", "function_calls", "requires_action"].flatMap((reason) => [
        { finish_reason: reason }, { stop_reason: reason },
      ]),
    ]) expect(isFinalToolContinuation({ ...completed, ...override })).toBe(false);
    for (const attempt of [4, 5]) {
      expect(shouldApplyToolContinuationResponse(completed, {
        status: "partial", tool_continued: true, tool_continuation_attempt: attempt,
        continuation_stop_reason: "empty_after_tool_results",
      })).toBe(false);
    }
    expect(shouldApplyToolContinuationResponse(completed, completed)).toBe(true);
  });

  it("rejects older attempts and protects the final answer from late round-limit responses", () => {
    const current = { status: "complete", tool_continuation_attempt: 12, tool_continuation_final_answer: true };
    for (const attempt of [11, 12, 13]) {
      expect(shouldApplyToolContinuationResponse(current, {
        status: "partial", tool_continuation_attempt: attempt,
        continuation_stop_reason: "tool_continuation_round_limit",
      })).toBe(false);
    }
    expect(shouldApplyToolContinuationResponse(current, current)).toBe(true);
    expect(shouldApplyToolContinuationResponse({ tool_continuation_attempt: 12 }, { tool_continuation_attempt: 11 })).toBe(false);
    expect(shouldApplyToolContinuationResponse({ tool_continuation_rounds: 12 }, { tool_continuation_rounds: 11 })).toBe(false);
    expect(shouldApplyToolContinuationResponse({ tool_continuation_attempt: 12 }, {}, { tool_continuation_attempt: 11 })).toBe(false);
    expect(shouldApplyToolContinuationResponse({ tool_continuation_attempt: 12 }, {}, { tool_continuation_attempt: 12 })).toBe(true);
    expect(shouldApplyToolContinuationResponse({}, {})).toBe(true);
  });

  it("accepts the next round and a successful explicit partial retry", () => {
    expect(shouldApplyToolContinuationResponse(
      { status: "pending", tool_continuation_attempt: 10 },
      { status: "pending", tool_continuation_attempt: 11 },
    )).toBe(true);
    expect(shouldApplyToolContinuationResponse(
      { status: "partial", tool_continuation_attempt: 8, tool_continuation_final_answer: true },
      { status: "complete", tool_continuation_attempt: 9, tool_continuation_final_answer: true },
    )).toBe(true);
  });

  const baseTool = {
    name: "remember",
    status: "invoked",
    args: { key: "reddit_video_check", value: "same value" },
    result: { status: "invoked", ok: true, message: null, data: "ok" },
  };

  it("keeps the default signature sensitive to request ids", () => {
    const sigA = buildToolContinuationSignature([{ ...baseTool, id: "tool-a" }]);
    const sigB = buildToolContinuationSignature([{ ...baseTool, id: "tool-b" }]);
    expect(sigA).not.toBe(sigB);
  });

  it("matches only the exact saved request signature by default", () => {
    const metadata = {
      tool_continue_signature: buildToolContinuationSignature([
        { ...baseTool, id: "tool-a" },
      ]),
    };

    expect(
      hasMatchingToolContinuationSignature(metadata, [
        { ...baseTool, id: "tool-a" },
      ]),
    ).toBe(true);
    expect(
      hasMatchingToolContinuationSignature(metadata, [
        { ...baseTool, id: "tool-b" },
      ]),
    ).toBe(false);
  });

  it("keeps semantic signatures diagnostic-only when ids differ", () => {
    const metadata = {
      tool_continue_semantic_signature: buildToolContinuationSignature(
        [{ ...baseTool, id: "tool-a" }],
        { includeIds: false },
      ),
    };

    expect(
      hasMatchingToolContinuationSignature(
        metadata,
        [{ ...baseTool, id: "tool-b" }],
        { includeIds: false },
      ),
    ).toBe(true);
    expect(
      hasMatchingToolContinuationSignature(metadata, [
        { ...baseTool, id: "tool-b" },
      ]),
    ).toBe(false);
  });

  it("keys continuation locks by the exact request ids", () => {
    const shared = {
      sessionId: "session-a",
      messageId: "message-a",
    };
    const first = buildToolContinuationLockKey({
      ...shared,
      tools: [{ ...baseTool, id: "tool-a" }],
    });
    const repeated = buildToolContinuationLockKey({
      ...shared,
      tools: [{ ...baseTool, id: "tool-a" }],
    });
    const distinct = buildToolContinuationLockKey({
      ...shared,
      tools: [{ ...baseTool, id: "tool-b" }],
    });

    expect(repeated).toBe(first);
    expect(distinct).not.toBe(first);
  });

  it("canonicalizes compatibility aliases before signing", () => {
    const legacy = buildToolContinuationSignature([
      { ...baseTool, id: "tool-a", name: "memory.read" },
    ]);
    const canonical = buildToolContinuationSignature([
      { ...baseTool, id: "tool-a", name: "recall" },
    ]);

    expect(legacy).toBe(canonical);
  });

  it("matches the backend canonical signature contract", () => {
    expect(
      buildToolContinuationSignature([
        {
          id: "tool-a",
          name: "memory.read",
          status: "invoked",
          args: { key: "tea" },
          result: { data: "oolong" },
        },
      ]),
    ).toBe("d62bd50f");
  });

  it("clears stale continuation failures only for an authoritative completed follow-up", () => {
    expect(toolContinuationResponseMetadata({ status: "complete", tool_continuation_attempt: 9 })).toMatchObject({
      status: "complete", tool_continuation_attempt: 9,
      continuation_stop_reason: null, empty_tool_continuation: false,
      tool_answer_empty_reason: null,
      unresolved_tool_loop: false, tool_continuation_limit_reached: false,
      tool_result_text_retry_failed: false,
      tool_response_pending: false, inline_tool_continuation_pending: false,
      tool_result_continuation_pending: false,
    });
    for (const metadata of [
      { status: "partial", unresolved_tool_loop: true },
      { status: "complete", unresolved_tool_loop: true },
      { status: "complete", empty_response: true },
      { status: "pending", tool_response_pending: true },
    ]) {
      expect(toolContinuationResponseMetadata(metadata)).toEqual(metadata);
    }
    expect(toolContinuationResponseMetadata({ status: "error", error: "Provider unavailable" })).toMatchObject({
      status: "error", error: "Provider unavailable", tool_response_pending: false,
    });
  });

  it("offers explicit retries for saved empty-answer failures but not generic partial replies", () => {
    const metadata = {
      status: "partial", tool_continued: true, tool_continuation_attempt: 8,
      tool_continue_signature: "saved-signature", empty_tool_continuation: true,
      continuation_stop_reason: "empty_after_tool_results",
    };
    expect(failedToolContinuationAttempt(metadata)).toBe(8);
    expect(failedToolContinuationAttempt({ ...metadata, status: "error" })).toBe(8);
    for (const override of [
      { status: "complete" }, { tool_continued: false },
      { tool_continuation_attempt: 0 }, { tool_continue_signature: "" },
      { empty_tool_continuation: false }, { continuation_stop_reason: undefined },
      { continuation_stop_reason: "tool_continuation_round_limit" },
      { continuation_stop_reason: "superseded" },
      { continuation_stop_reason: "max_output_tokens" },
    ]) {
      expect(failedToolContinuationAttempt({ ...metadata, ...override })).toBeNull();
    }
  });
});

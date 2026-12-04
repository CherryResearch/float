import { afterEach, describe, expect, it, vi } from "vitest";
import axios from "axios";
import { postToolContinuation, waitForChatResponse } from "../chatResponseRecovery";

describe("chat response delivery recovery", () => {
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  it("recovers a disconnected continuation through failed reads and stale receipts without another POST", async () => {
    vi.useFakeTimers();
    const saved = (attempt, ids, text = "saved answer", status = "complete") => ({ data: { messages: [{ id: "m", text,
      metadata: { status, tool_continued: true, tool_continuation_attempt: attempt, tool_continue_request_ids: ids },
    }] } });
    const post = vi.spyOn(axios, "post").mockRejectedValue(new Error("Network Error"));
    const get = vi.spyOn(axios, "get")
      .mockRejectedValueOnce(new Error("Still offline"))
      .mockResolvedValueOnce(saved(4, ["r"], "Previous partial reply", "partial"))
      .mockResolvedValueOnce(saved(5, ["different"]))
      .mockResolvedValueOnce(saved(5, ["r"]));
    const receive = vi.fn();
    const pending = postToolContinuation({ session_id: "a/b", message_id: "m", tools: [{ id: "r" }] },
      { tool_continuation_attempt: 4 }).then(receive);
    await vi.advanceTimersByTimeAsync(6000);
    expect(receive).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(3000);
    await pending;
    expect(receive).toHaveBeenCalledWith(expect.objectContaining({ message: "saved answer",
      metadata: expect.objectContaining({ recovered_from_conversation: true, tool_continuation_attempt: 5 }) }));
    expect(get).toHaveBeenCalledTimes(4);
    expect(get).toHaveBeenCalledWith("/api/conversations/a%2Fb", { timeout: 15000 });
    expect(post).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("recovers a saved partial continuation without a completion timestamp", async () => {
    const post = vi.spyOn(axios, "post").mockRejectedValue({ response: { status: 503 } });
    vi.spyOn(axios, "get").mockResolvedValue({ data: { messages: [{ id: "m", text: "Saved partial reply",
      metadata: { status: "partial", tool_continued: true, tool_continuation_attempt: 2,
        tool_continue_request_ids: ["r"], continuation_stop_reason: "empty_after_tool_results" },
    }] } });
    await expect(postToolContinuation({ session_id: "s", message_id: "m", tools: [{ id: "r" }] },
      { tool_continuation_attempt: 1 })).resolves.toMatchObject({ message: "Saved partial reply", metadata: { status: "partial" } });
    expect(post).toHaveBeenCalledOnce();
  });

  it.each([true, false])("recovers the canonical same-attempt final receipt (explicit %s) only when all requested tools are covered", async (explicitFinal) => {
    vi.useFakeTimers();
    vi.spyOn(axios, "post").mockRejectedValue(new Error("Network Error"));
    const receipt = (ids) => ({ data: { messages: [{ id: "m", text: "Final answer", metadata: {
      status: "complete", tool_continued: true, tool_continuation_attempt: 12,
      ...(explicitFinal ? { tool_continuation_final_answer: true } : {}), tool_continue_request_ids: ["first"],
      tool_continue_evidence_request_ids: ids,
    } }] } });
    vi.spyOn(axios, "get").mockResolvedValueOnce(receipt(["first"])).mockResolvedValueOnce(receipt(["first", "last"]));
    const receive = vi.fn();
    const pending = postToolContinuation({ session_id: "s", message_id: "m", tools: [{ id: "last" }] },
      { tool_continuation_attempt: 12 }).then(receive);
    await vi.advanceTimersByTimeAsync(0);
    expect(receive).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(3000);
    await pending;
    expect(receive).toHaveBeenCalledWith(expect.objectContaining({ message: "Final answer" }));
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reports unknown delivery after a bounded grace period without resending", async () => {
    vi.useFakeTimers();
    const error = new Error("Network Error");
    const post = vi.spyOn(axios, "post").mockRejectedValue(error);
    vi.spyOn(axios, "get").mockResolvedValue({ data: { messages: [] } });
    const pending = postToolContinuation({ session_id: "s", message_id: "m", tools: [{ id: "r" }] }).catch((reason) => reason);
    await vi.advanceTimersByTimeAsync(90000);
    expect(await pending).toMatchObject({ code: "REQUEST_OUTCOME_UNKNOWN", cause: error });
    expect(post).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps definitive HTTP rejections prompt when no saved receipt exists", async () => {
    const error = { response: { status: 409 } };
    vi.spyOn(axios, "post").mockRejectedValue(error);
    const get = vi.spyOn(axios, "get").mockResolvedValue({ data: { messages: [] } });
    await expect(postToolContinuation({ session_id: "s", message_id: "m", tools: [{ id: "r" }] })).rejects.toBe(error);
    expect(get).toHaveBeenCalledOnce();
  });

  it("cancels disconnected recovery and ignores a saved read arriving afterward", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    let finishRead;
    const post = vi.spyOn(axios, "post").mockRejectedValue(new Error("Network Error"));
    const get = vi.spyOn(axios, "get").mockImplementation(() => new Promise((resolve) => { finishRead = resolve; }));
    const pending = postToolContinuation({ session_id: "s", message_id: "m", tools: [{ id: "r" }] }, {},
      { signal: controller.signal }).catch((reason) => reason);
    await vi.advanceTimersByTimeAsync(0);
    controller.abort();
    expect((await pending).code).toBe("ERR_CANCELED");
    finishRead({ data: { messages: [{ id: "m", text: "Too late", metadata: { status: "error", tool_continuation_attempt: 1, tool_continue_request_ids: ["r"] } }] } });
    await vi.advanceTimersByTimeAsync(90000);
    expect(post).toHaveBeenCalledOnce();
    expect(get).toHaveBeenCalledOnce();
    expect(get.mock.calls[0][1].signal).toBe(controller.signal);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("does not overlap saved reads when transport fails during an existing poll", async () => {
    vi.useFakeTimers();
    let failRequest;
    let finishRead;
    const request = new Promise((_resolve, reject) => { failRequest = reject; });
    const readConversation = vi.fn().mockImplementationOnce(() => new Promise((resolve) => { finishRead = resolve; }))
      .mockResolvedValue({ messages: [{ id: "m", text: "Recovered", metadata: { status: "error" } }] });
    const pending = waitForChatResponse(request, { messageId: "m", readConversation,
      pollMs: 1000, recoverTransportErrors: true, recoveryPollMs: 1000 });
    await vi.advanceTimersByTimeAsync(1000);
    failRequest(new Error("Network Error"));
    await vi.advanceTimersByTimeAsync(0);
    expect(readConversation).toHaveBeenCalledOnce();
    finishRead({ messages: [] });
    await vi.advanceTimersByTimeAsync(1000);
    await expect(pending).resolves.toMatchObject({ message: "Recovered" });
    expect(readConversation).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("ignores a late HTTP result after recovering the saved receipt", async () => {
    vi.useFakeTimers();
    let finishRequest;
    const receive = vi.fn();
    const pending = waitForChatResponse(new Promise((resolve) => { finishRequest = resolve; }), {
      messageId: "m", pollMs: 1000,
      readConversation: async () => ({ messages: [{ id: "m", text: "Saved answer", metadata: { status: "complete", timing: { completed_at: 1 } } }] }),
    }).then(receive);
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
    finishRequest({ message: "Obsolete HTTP answer" });
    await vi.advanceTimersByTimeAsync(0);
    expect(receive).toHaveBeenCalledOnce();
    expect(receive).toHaveBeenCalledWith(expect.objectContaining({ message: "Saved answer" }));
    expect(vi.getTimerCount()).toBe(0);
  });

  it("recovers only the submitted message after authoritative persistence, without resending", async () => {
    vi.useFakeTimers();
    const readConversation = vi.fn()
      .mockResolvedValueOnce({ messages: [{
        id: "m", text: "intermediate",
        metadata: { status: "complete", tool_response_pending: true },
        tools: [{ id: "old-call", status: "invoked" }],
      }] })
      .mockResolvedValueOnce({ messages: [{ id: "other", text: "unrelated", metadata: { status: "complete", timing: { completed_at: "now" } } }] })
      .mockResolvedValueOnce({ messages: [{ id: "m", text: "answer", metadata: { status: "complete", timing: { completed_at: "now" } } }] });
    const receive = vi.fn();
    const pending = waitForChatResponse(new Promise(() => {}), {
      readConversation, messageId: "m", pollMs: 1000, maxWaitMs: 10000,
    }).then(receive);
    await vi.advanceTimersByTimeAsync(2000);
    expect(receive).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    await pending;
    expect(receive).toHaveBeenCalledWith(expect.objectContaining({ message: "answer" }));
    expect(readConversation).toHaveBeenCalledTimes(3);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("recovers a saved provider error on the first poll even when its completion time is missing", async () => {
    vi.useFakeTimers();
    const metadata = {
      status: "error",
      error: "Connection closed",
      attempts: 2,
      timing: { continuation_started_at: 100 },
      tool_result_continuation_pending: true,
    };
    const tools = [{ id: "call-1", name: "recall", status: "invoked", result: "saved" }];
    const readConversation = vi.fn().mockResolvedValue({
      messages: [{ id: "m", text: "Provider connection failed", metadata, tools }],
    });
    const pending = waitForChatResponse(new Promise(() => {}), {
      readConversation, messageId: "m", pollMs: 1000,
    });

    await vi.advanceTimersByTimeAsync(1000);
    expect(vi.getTimerCount()).toBe(0);
    await expect(pending).resolves.toMatchObject({
      message: "Provider connection failed",
      tools_used: tools,
      metadata: { status: "error", error: "Connection closed", attempts: 2, recovered_from_conversation: true },
    });
    expect(readConversation).toHaveBeenCalledOnce();
  });

  it("settles a stalled retry only when its own saved tool attempt finishes", async () => {
    vi.useFakeTimers();
    const previous = {
      status: "error", tool_continuation_attempt: 1, tool_continue_request_ids: ["recall-1"],
    };
    const saved = (metadata) => ({ data: { messages: [{ id: "m", text: "Connection closed", metadata }] } });
    const post = vi.spyOn(axios, "post").mockReturnValue(new Promise(() => {}));
    const get = vi.spyOn(axios, "get")
      .mockResolvedValueOnce(saved(previous))
      .mockResolvedValueOnce(saved({ ...previous, tool_continuation_attempt: 2, tool_continue_request_ids: ["other"] }))
      .mockResolvedValueOnce(saved({ ...previous, tool_continuation_attempt: 2 }));
    try {
      const received = vi.fn();
      const retry = postToolContinuation({
        session_id: "s", message_id: "m", retry_failed_continuation_attempt: 1, tools: [{ id: "recall-1" }],
      }, previous).then(received);
      await vi.advanceTimersByTimeAsync(60000);
      expect(received).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(30000);
      await retry;
      expect(received).toHaveBeenCalledWith(expect.objectContaining({ metadata: expect.objectContaining({ status: "error", tool_continuation_attempt: 2 }) }));
      expect(post).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      get.mockRestore();
      post.mockRestore();
    }
  });

  it("shows the saved failed attempt immediately when the continuation route returns an error", async () => {
    const post = vi.spyOn(axios, "post").mockRejectedValue({ response: { status: 500 } });
    const get = vi.spyOn(axios, "get").mockResolvedValue({ data: { messages: [{
      id: "m", text: "Could not finish", metadata: {
        status: "error", tool_continuation_attempt: 1, tool_continue_request_ids: ["r"],
      },
    }] } });
    try {
      await expect(postToolContinuation({ session_id: "s", message_id: "m", tools: [{ id: "r" }] }))
        .resolves.toMatchObject({ message: "Could not finish", metadata: { status: "error" } });
      expect(post).toHaveBeenCalledOnce();
      expect(get).toHaveBeenCalledOnce();
    } finally {
      get.mockRestore();
      post.mockRestore();
    }
  });

  it("keeps waiting through slow generation and distinguishes unknown outcome from cancellation", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const readConversation = vi.fn().mockResolvedValue({ messages: [{ id: "m", metadata: { status: "generating" } }] });
    const pending = waitForChatResponse(new Promise(() => {}), {
      readConversation, messageId: "m", signal: controller.signal, pollMs: 1000, maxWaitMs: 10000,
    }).catch((error) => error);
    await vi.advanceTimersByTimeAsync(10000);
    expect((await pending).code).toBe("REQUEST_OUTCOME_UNKNOWN");
    expect(controller.signal.aborted).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("returns the original response promptly and removes recovery timers", async () => {
    vi.useFakeTimers();
    const readConversation = vi.fn();
    const result = await waitForChatResponse(Promise.resolve({ message: "done" }), {
      readConversation, messageId: "m",
    });
    expect(result.message).toBe("done");
    expect(readConversation).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("recovers actionable recorded proposals even though generation is awaiting review", async () => {
    vi.useFakeTimers();
    const pending = waitForChatResponse(new Promise(() => {}), {
      messageId: "m", pollMs: 1000,
      readConversation: async () => ({ messages: [{ id: "m", text: "Requested tools", metadata: { status: "pending", tool_response_pending: true }, tools: [{ id: "tool-1", name: "recall", status: "proposed" }] }] }),
    });
    await vi.advanceTimersByTimeAsync(1000);
    expect((await pending).tools_used[0].id).toBe("tool-1");
    expect(vi.getTimerCount()).toBe(0);
  });
});

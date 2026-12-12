import React from "react";
import { vi } from "vitest";
import { render, waitFor, act } from "@testing-library/react";

const mockState = {
  backendMode: "api",
  apiStatus: "online",
  approvalLevel: "auto",
  apiModel: "test-model",
  sessionId: "sess-1",
  conversation: [
    { role: "ai", id: "msg-1", text: "Requested tools.", tools: [] },
  ],
  history: [],
  devMode: false,
};

const setStateMock = vi.fn();

vi.mock("/src/main.jsx", () => ({
  GlobalContext: (() => {
    const React = require("react");
    return React.createContext({ state: mockState, setState: setStateMock });
  })(),
}));

vi.mock("/src/components/Chat.jsx", () => ({ default: () => null }));
vi.mock("/src/components/HistorySidebar.jsx", () => ({ default: () => null }));
vi.mock("/src/components/AgentConsole.jsx", () => ({ default: () => null }));
vi.mock("/src/components/Settings.jsx", () => ({ default: () => null }));
vi.mock("/src/components/KnowledgeViewer.jsx", () => ({ default: () => null }));
vi.mock("/src/components/DevPanel.jsx", () => ({ default: () => null }));
vi.mock("/src/components/TopBar.jsx", () => ({ default: () => null }));
vi.mock("/src/components/DownloadTray.jsx", () => ({ default: () => null }));
vi.mock("/src/components/Notifications.jsx", () => ({ default: () => null }));
vi.mock("/src/components/ErrorBoundary.jsx", () => ({
  default: ({ children }) => children,
}));
vi.mock("/src/components/NotFound.jsx", () => ({ default: () => null }));

const axiosMocks = vi.hoisted(() => ({
  post: vi.fn(),
  get: vi.fn(),
}));

vi.mock("axios", () => ({
  default: axiosMocks,
}));

const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
};

describe("Full Auto tool loop", () => {
  const wsInstances = [];
  const OriginalWebSocket = globalThis.WebSocket;

  class MockWebSocket {
    constructor(url) {
      this.url = url;
      wsInstances.push(this);
      setTimeout(() => this.onopen?.(), 0);
    }
    close() {
      this.onclose?.({ wasClean: true });
    }
    emit(data) {
      this.onmessage?.({ data: JSON.stringify(data) });
    }
  }

  beforeEach(() => {
    mockState.backendMode = "api";
    delete mockState.temperature;
    delete mockState.transformerModel;
    wsInstances.length = 0;
    setStateMock.mockClear();
    axiosMocks.post.mockReset();
    axiosMocks.get.mockReset();
    mockState.conversation = [
      { role: "ai", id: "msg-1", text: "Requested tools.", tools: [] },
    ];
    globalThis.WebSocket = MockWebSocket;
  });

  afterEach(() => {
    vi.useRealTimers();
    globalThis.WebSocket = OriginalWebSocket;
  });

  test("keeps distinct approval requests separate and rejects another session's events", async () => {
    axiosMocks.get.mockResolvedValue({ data: { agents: [] } });
    axiosMocks.post.mockResolvedValue({ data: {} });
    const { default: App } = await import("../App");
    const { GlobalContext } = await import("../../main");
    let current;
    let update;
    function Harness() {
      const [state, setState] = React.useState({ ...mockState, approvalLevel: "all" });
      current = state;
      update = setState;
      return <GlobalContext.Provider value={{ state, setState }}><App /></GlobalContext.Provider>;
    }
    render(<Harness />);
    await waitFor(() => expect(wsInstances.length).toBeGreaterThan(0));
    const ws = wsInstances.at(-1);
    const proposal = { type: "tool", name: "recall", args: { query: "same query" }, status: "proposed", message_id: "msg-1" };
    await act(async () => {
      ws.emit({ ...proposal, session_id: "other-session", id: "wrong-tool" });
      ws.emit({ type: "content", session_id: "other-session", message_id: "msg-1", content: "wrong text" });
      ws.emit({ type: "thought", session_id: "other-session", message_id: "msg-1", content: "wrong summary" });
    });
    expect(current.conversation[0].tools).toEqual([]);
    expect(current.conversation[0].text).toBe("Requested tools.");
    expect(current.conversation[0].thoughts || []).toEqual([]);
    await act(async () => {
      ws.emit({ type: "content", session_id: "sess-1", message_id: "msg-1", content: " First chunk." });
      ws.emit({ type: "content", session_id: "sess-1", message_id: "msg-1", content: " Second chunk." });
    });
    expect(current.conversation[0].text).toBe("Requested tools. First chunk. Second chunk.");
    await act(async () => {
      ws.emit({ ...proposal, session_id: "sess-1", id: "first-tool" });
      ws.emit({ ...proposal, session_id: "sess-1", id: "second-tool" });
    });
    expect(current.conversation[0].tools.map((tool) => tool.request_id)).toEqual(["first-tool", "second-tool"]);
    expect(axiosMocks.post.mock.calls.filter(([url]) => url === "/api/tools/decision")).toHaveLength(0);
    act(() => update((previous) => ({ ...previous, conversation: previous.conversation.map((message) => ({ ...message, metadata: { status: "complete" } })) })));
    await act(async () => ws.emit({ type: "content", session_id: "sess-1", message_id: "msg-1", content: " Late duplicate." }));
    expect(current.conversation[0].text).toBe("Requested tools. First chunk. Second chunk.");
  });

  test("retries auto-continue after an in-flight continue finishes", async () => {
    mockState.backendMode = "server";
    mockState.transformerModel = "inkling-2-mini";
    mockState.temperature = 0.35;
    const firstContinue = deferred();
    let continueCalls = 0;

    axiosMocks.get.mockResolvedValue({ data: { agents: [] } });
    axiosMocks.post.mockImplementation((url) => {
      if (url === "/api/tools/decision") {
        return Promise.resolve({
          data: {
            status: "invoked",
            result: { status: "invoked", ok: true, message: null, data: { ok: true } },
          },
        });
      }
      if (url === "/api/chat/continue") {
        continueCalls += 1;
        if (continueCalls === 1) return firstContinue.promise;
        return Promise.resolve({ data: { message: "done", metadata: {}, tools_used: [] } });
      }
      return Promise.resolve({ data: {} });
    });

    const { default: App } = await import("../App");
    render(<App />);

    await waitFor(() => expect(wsInstances.length).toBeGreaterThan(0));
    const ws = wsInstances[0];
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    await act(async () => {
      ws.emit({
        type: "tool",
        id: "tool-a",
        name: "search",
        args: { q: "a" },
        status: "proposed",
        session_id: "sess-1",
        message_id: "msg-1",
        chain_id: "msg-1",
      });
      ws.emit({
        type: "tool",
        id: "tool-a",
        name: "search",
        args: { q: "a" },
        status: "invoked",
        result: { status: "invoked", ok: true, message: null, data: { ok: "a" } },
        session_id: "sess-1",
        message_id: "msg-1",
        chain_id: "msg-1",
      });
    });

    await waitFor(() =>
      expect(axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1),
    );
    expect(axiosMocks.post.mock.calls.find(([url]) => url === "/api/chat/continue")[1]).toMatchObject({
      mode: "server", model: "inkling-2-mini", temperature: 0.35,
    });

    await act(async () => {
      ws.emit({
        type: "tool",
        id: "tool-b",
        name: "search",
        args: { q: "b" },
        status: "proposed",
        session_id: "sess-1",
        message_id: "msg-1",
        chain_id: "msg-1",
      });
      ws.emit({
        type: "tool",
        id: "tool-b",
        name: "search",
        args: { q: "b" },
        status: "invoked",
        result: { status: "invoked", ok: true, message: null, data: { ok: "b" } },
        session_id: "sess-1",
        message_id: "msg-1",
        chain_id: "msg-1",
      });
    });

    await act(async () => {
      firstContinue.resolve({ data: { message: "step 1", metadata: {}, tools_used: [] } });
    });

    await waitFor(() =>
      expect(axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(2),
    );
  });

  test.each(["final response", "legacy final response", "older subset response"])("stops queued continuation after the %s for nine of eleven tools", async (scenario) => {
    const pending = deferred();
    axiosMocks.get.mockResolvedValue({ data: { agents: [] } });
    axiosMocks.post.mockImplementation((url) => url === "/api/chat/continue"
      ? pending.promise : Promise.resolve({ data: {} }));
    const { default: App } = await import("../App");
    const { GlobalContext } = await import("../../main");
    let current;
    let update;
    function Harness() {
      const [state, setState] = React.useState({ ...mockState, conversation: [{
        ...mockState.conversation[0], metadata: { status: "pending", tool_continuation_attempt: 10 },
      }] });
      current = state;
      update = setState;
      return <GlobalContext.Provider value={{ state, setState }}><App /></GlobalContext.Provider>;
    }
    render(<Harness />);
    await waitFor(() => expect(wsInstances.length).toBeGreaterThan(0));
    const ws = wsInstances.at(-1);
    const tools = Array.from({ length: 11 }, (_, index) => ({
      type: "tool", id: `race-tool-${index}`, name: "recall", args: { query: `note ${index}` },
      session_id: "sess-1", message_id: "msg-1", server_auto_decide: true,
    }));
    const emitBatch = (batch) => {
      batch.forEach((tool) => ws.emit({ ...tool, status: "proposed" }));
      batch.forEach((tool) => ws.emit({ ...tool, status: "invoked", result: { ok: true, data: tool.id } }));
    };
    await act(async () => emitBatch(tools.slice(0, 9)));
    const requests = () => axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue");
    await waitFor(() => expect(requests()).toHaveLength(1));
    expect(requests()[0][1].tools.map((tool) => tool.id)).toEqual(tools.slice(0, 9).map((tool) => tool.id));
    await act(async () => emitBatch(tools.slice(9)));
    expect(current.conversation[0].tools).toHaveLength(11);
    const finalMetadata = {
      status: "complete", tool_continuation_attempt: 12, tool_continued: true,
      ...(scenario === "legacy final response" ? {} : { tool_continuation_final_answer: true }),
      tool_continue_request_ids: tools.map((tool) => tool.id), tool_response_pending: false,
    };
    if (scenario === "older subset response") {
      act(() => update((previous) => ({ ...previous,
        conversation: [{ ...previous.conversation[0], text: "Final answer from all eleven results.", metadata: finalMetadata }],
        history: [{ role: "ai", text: "Final answer from all eleven results." }],
      })));
    }
    await act(async () => pending.resolve({ data: {
      message: scenario !== "older subset response" ? "Final answer from all eleven results." : "Obsolete round limit warning.",
      metadata: scenario !== "older subset response" ? finalMetadata : {
        status: "partial", tool_continuation_attempt: 11,
        continuation_stop_reason: "tool_continuation_round_limit",
        tool_continue_request_ids: tools.slice(0, 9).map((tool) => tool.id),
      },
    } }));
    expect(current.conversation[0].text).toContain("Final answer from all eleven results.");
    expect(current.conversation[0].text).not.toContain("Obsolete");
    expect(current.conversation[0].metadata).toMatchObject(finalMetadata);
    expect(current.conversation[0].tools).toHaveLength(11);
    expect(current.history.at(-1).text).not.toContain("Obsolete");
    expect(requests()).toHaveLength(1);
    await act(async () => emitBatch(tools.slice(9)));
    expect(requests()).toHaveLength(1);
  });

  test.each([true, false])("does not resend unknown delivery with pending metadata %s", async (withPendingMetadata) => {
    vi.useFakeTimers();
    axiosMocks.get.mockResolvedValue({ data: {} });
    axiosMocks.post.mockImplementation((url) => url === "/api/chat/continue"
      ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: {} }));
    const { default: App } = await import("../App");
    const { GlobalContext } = await import("../../main");
    let current;
    function Harness() {
      const [state, setState] = React.useState({ ...mockState, conversation: [{
        ...mockState.conversation[0], metadata: withPendingMetadata ? { status: "pending", tool_response_pending: true } : {},
      }] });
      current = state;
      return <GlobalContext.Provider value={{ state, setState }}><App /></GlobalContext.Provider>;
    }
    render(<Harness />);
    const ws = wsInstances.at(-1);
    const tool = { type: "tool", id: "lost-result", name: "recall", args: { query: "note" },
      session_id: "sess-1", message_id: "msg-1", server_auto_decide: true };
    await act(async () => {
      ws.emit({ ...tool, status: "proposed" });
      ws.emit({ ...tool, status: "invoked", result: { ok: true } });
      await vi.advanceTimersByTimeAsync(90000);
    });
    const requests = () => axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue");
    expect(requests()).toHaveLength(1);
    expect(current.conversation[0].metadata.tool_continuation_delivery_failed).toBe(true);
    await act(async () => {
      ws.emit({ ...tool, status: "invoked", result: { ok: true } });
      await vi.advanceTimersByTimeAsync(90000);
    });
    expect(requests()).toHaveLength(1);
  });

  test("tracks server-owned auto decisions without posting a duplicate accept", async () => {
    axiosMocks.get.mockResolvedValue({ data: { agents: [] } });
    axiosMocks.post.mockResolvedValue({
      data: { message: "done", metadata: {}, tools_used: [] },
    });

    const { default: App } = await import("../App");
    render(<App />);

    await waitFor(() => expect(wsInstances.length).toBeGreaterThan(0));
    const ws = wsInstances[0];
    await act(async () => {
      ws.emit({
        type: "tool",
        id: "private-history",
        name: "search_memory_history",
        status: "proposed",
        session_id: "sess-1",
        message_id: "private-message",
        server_auto_decide: false,
        manual_review_required: true,
      });
      ws.emit({
        type: "tool",
        id: "tool-server-owned",
        name: "remember",
        args: { key: "one", value: "once" },
        status: "proposed",
        server_auto_decide: true,
        session_id: "sess-1",
        message_id: "msg-1",
        chain_id: "msg-1",
      });
      ws.emit({
        type: "tool",
        id: "tool-server-owned",
        name: "remember",
        args: { key: "one", value: "once" },
        status: "invoked",
        result: { status: "invoked", ok: true, data: "ok" },
        session_id: "sess-1",
        message_id: "msg-1",
        chain_id: "msg-1",
      });
    });

    await waitFor(() =>
      expect(
        axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue"),
      ).toHaveLength(1),
    );
    expect(
      axiosMocks.post.mock.calls.filter(([url]) => url === "/api/tools/decision"),
    ).toHaveLength(0);
  });

  test("does not auto-continue the same semantic tool batch twice when request ids change", async () => {
    axiosMocks.get.mockResolvedValue({ data: { agents: [] } });
    axiosMocks.post.mockImplementation((url) => {
      if (url === "/api/tools/decision") {
        return Promise.resolve({
          data: {
            status: "invoked",
            result: { status: "invoked", ok: true, message: null, data: { ok: true } },
          },
        });
      }
      if (url === "/api/chat/continue") {
        return Promise.resolve({ data: { message: "done", metadata: {}, tools_used: [] } });
      }
      return Promise.resolve({ data: {} });
    });

    const { default: App } = await import("../App");
    render(<App />);

    await waitFor(() => expect(wsInstances.length).toBeGreaterThan(0));
    const ws = wsInstances[0];
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    const emitResolvedTool = async (id) => {
      await act(async () => {
        ws.emit({
          type: "tool",
          id,
          name: "remember",
          args: { key: "reddit_video_check", value: "same value" },
          status: "proposed",
          session_id: "sess-1",
          message_id: "msg-1",
          chain_id: "msg-1",
        });
        ws.emit({
          type: "tool",
          id,
          name: "remember",
          args: { key: "reddit_video_check", value: "same value" },
          status: "invoked",
          result: { status: "invoked", ok: true, message: null, data: "ok" },
          session_id: "sess-1",
          message_id: "msg-1",
          chain_id: "msg-1",
        });
      });
    };

    await emitResolvedTool("tool-a");

    await waitFor(() =>
      expect(
        axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue"),
      ).toHaveLength(1),
    );

    await emitResolvedTool("tool-b");

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });

    expect(
      axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue"),
    ).toHaveLength(1);
  });

  test("allows the same semantic batch in a new regeneration attempt", async () => {
    axiosMocks.get.mockResolvedValue({ data: { agents: [] } });
    axiosMocks.post.mockResolvedValue({
      data: { message: "done", metadata: {}, tools_used: [] },
    });

    const { default: App } = await import("../App");
    const {
      announceToolContinuationAttemptReset,
      buildToolContinuationSignature,
    } = await import(
      "../../utils/toolContinuations"
    );
    render(<App />);

    await waitFor(() => expect(wsInstances.length).toBeGreaterThan(0));
    const ws = wsInstances[0];
    const emitResolvedRemember = async (id) => {
      await act(async () => {
        ws.emit({
          type: "tool",
          id,
          name: "remember",
          args: { key: "photo.owl", value: "same value" },
          status: "proposed",
          server_auto_decide: true,
          session_id: "sess-1",
          message_id: "msg-1",
          chain_id: "msg-1",
        });
        ws.emit({
          type: "tool",
          id,
          name: "remember",
          args: { key: "photo.owl", value: "same value" },
          status: "invoked",
          result: { status: "invoked", ok: true, data: "ok" },
          session_id: "sess-1",
          message_id: "msg-1",
          chain_id: "msg-1",
        });
      });
    };

    await emitResolvedRemember("attempt-one-tool");
    await waitFor(() =>
      expect(
        axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue"),
      ).toHaveLength(1),
    );

    const staleBatch = [
      {
        id: "attempt-two-tool",
        name: "remember",
        args: { key: "photo.owl", value: "same value" },
        status: "invoked",
        result: { status: "invoked", ok: true, data: "ok" },
      },
    ];
    mockState.conversation[0].metadata = {
      tool_continue_signature: buildToolContinuationSignature(staleBatch),
      tool_continue_semantic_signature: buildToolContinuationSignature(staleBatch, {
        includeIds: false,
      }),
    };

    act(() => {
      announceToolContinuationAttemptReset({
        sessionId: "sess-1",
        messageId: "msg-1",
      });
    });
    await emitResolvedRemember("attempt-two-tool");

    await waitFor(() =>
      expect(
        axiosMocks.post.mock.calls.filter(([url]) => url === "/api/chat/continue"),
      ).toHaveLength(2),
    );
  });
});

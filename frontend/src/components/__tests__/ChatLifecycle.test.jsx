import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
vi.mock("../../main", () => ({ GlobalContext: require("react").createContext({}) }));
import { GlobalContext } from "../../main";
import Chat from "../Chat";
import HistorySidebar from "../HistorySidebar";
import AgentConsole from "../AgentConsole";
import usePrivateHistoryAnswer from "../../hooks/usePrivateHistoryAnswer";

describe("Chat request lifecycle", () => {
  afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); localStorage.clear(); });
  const base = { conversation: [], history: [], sessionId: "a", backendMode: "api", apiStatus: "online", apiModel: "slow-model", approvalLevel: "all" };
  const renderStatefulChat = (initialState = base, sidebar = null) => {
    let current;
    let update;
    let selectedMessage;
    function Harness() {
      const [state, setState] = React.useState(initialState);
      const [activeMessageId, setActiveMessageId] = React.useState(null);
      const privateReply = usePrivateHistoryAnswer(state.sessionId);
      current = state;
      update = setState;
      selectedMessage = activeMessageId;
      return <GlobalContext.Provider value={{ state, setState }}>{sidebar}<Chat activeMessageId={activeMessageId} setActiveMessageId={setActiveMessageId}
        privateAnswer={privateReply.answer} receivePrivateAnswer={privateReply.receiveFor} dismissPrivateAnswer={privateReply.dismiss} /></GlobalContext.Provider>;
    }
    render(<MemoryRouter><Harness /></MemoryRouter>);
    return {
      state: () => current,
      selected: () => selectedMessage,
      navigate: (next) => act(() => update(next)),
      send: (text) => {
        fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
        fireEvent.click(screen.getAllByRole("button", { name: /send message/i })[0]);
      },
    };
  };

  const preview = (payload, id = "first") => Object.assign(new Error("Recall review required"), {
    response: { status: 409, data: { detail: {
      code: "recall_review_required", review_id: id, message_id: payload.message_id,
      sources: [{ label: "Field notes", snippet: `Selected evidence ${id}` }],
    } } },
  });

  it.each([["api", "omit"], ["server", "include"]])("reviews retrieved sources before sending through %s", async (backendMode, decision) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const calls = [];
    vi.spyOn(axios, "post").mockImplementation(async (url, payload) => {
      if (url !== "/api/chat") return { data: {} };
      calls.push(payload);
      if (!payload.recall_review) throw preview(payload);
      if (decision === "include" && payload.recall_review.id === "first") throw preview(payload, "revised");
      return { data: { message: "Reviewed answer", tools_used: [], metadata: { status: "complete" } } };
    });
    const view = renderStatefulChat({ ...base, backendMode, transformerModel: "local-model" });
    view.send("Find my field notes");
    await screen.findByText("Selected evidence first");
    expect(calls).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: decision === "omit" ? "Send without sources" : "Include sources and send" }));
    if (decision === "include") {
      await screen.findByText("Selected evidence revised");
      fireEvent.click(screen.getByRole("button", { name: "Include sources and send" }));
    }
    await screen.findByText("Reviewed answer");
    expect(calls.slice(1)).toEqual((decision === "include" ? ["first", "revised"] : ["first"]).map((id) => ({
      ...calls[0], recall_review: { id, decision },
    })));
    expect(view.state().conversation.map((entry) => entry.role)).toEqual(["user", "ai"]);
  });

  it("restores the draft when the owner cancels recall review", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation(async (url, payload) => {
      if (url === "/api/chat") throw preview(payload);
      return { data: {} };
    });
    const view = renderStatefulChat();
    view.send("Keep my question");
    fireEvent.click(await screen.findByRole("button", { name: "Cancel send" }));
    await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue("Keep my question"));
    expect(view.state().conversation).toEqual([]);
    expect(view.state().history).toEqual([]);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat")).toHaveLength(1);
  });

  it("dismisses the previous conversation's recall review when switching chats", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation(async (url, payload) => {
      if (url === "/api/chat") throw preview(payload);
      return { data: {} };
    });
    const view = renderStatefulChat();
    view.send("First conversation");
    await screen.findByText("Selected evidence first");
    view.navigate({ ...base, sessionId: "b" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(view.state().history).toEqual([]);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat")).toHaveLength(1);
  });

  it("keeps approval attention visible when detailed tools are console-only", () => {
    const onOpenConsole = vi.fn();
    const state = { ...base, toolDisplayMode: "console", conversation: [{ id: "m", role: "ai", text: "Requested recall", tools: [{ id: "t", name: "recall", status: "proposed", args: { query: "test" } }] }] };
    render(<MemoryRouter><GlobalContext.Provider value={{ state, setState: vi.fn() }}><Chat onOpenConsole={onOpenConsole} /></GlobalContext.Provider></MemoryRouter>);
    expect(screen.getByText("Approval needed: recall")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Review in Agent Console" }));
    expect(onOpenConsole).toHaveBeenCalledWith({ chainId: "m", toolId: "t" });
  });

  it("opens the matching compact console card from the in-chat review link", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockResolvedValue({ data: {} });
    const tool = { id: "review-tool", name: "recall", status: "proposed", args: { query: "review this query" } };
    const state = { ...base, toolDisplayMode: "console", conversation: [{ id: "review-message", role: "ai", text: "Requested recall", tools: [tool] }] };
    const agents = [{ id: "review-agent", label: "recall", status: "pending", session_id: "a", events: [{ ...tool, type: "tool", message_id: "review-message", session_id: "a" }] }];
    function Harness() {
      const [focus, setFocus] = React.useState(null);
      return <GlobalContext.Provider value={{ state, setState: vi.fn() }}>
        <Chat onOpenConsole={setFocus} />
        <AgentConsole collapsed={false} agents={agents} focus={focus} backendReady />
      </GlobalContext.Provider>;
    }
    const { container } = render(<MemoryRouter><Harness /></MemoryRouter>);
    const card = () => container.querySelector('[data-agent-id="review-agent"]');
    await waitFor(() => expect(card()).toHaveClass("compact"));
    fireEvent.click(screen.getByRole("button", { name: "Review in Agent Console" }));
    await waitFor(() => expect(card()).not.toHaveClass("compact"));
    const row = card().querySelector('[data-tool-id="review-tool"]');
    expect(row).not.toBeNull();
    expect(row.querySelector(".agent-activity-body")).not.toBeNull();
    expect(row.querySelector("button.tool-action-btn.accept")).toBeEnabled();
    expect(row.querySelector("button.tool-action-btn.deny")).toBeEnabled();
    expect(post.mock.calls.filter(([url]) => url === "/api/tools/decision")).toHaveLength(0);
  });

  it.each(["resolve", "reject"])("does not apply a late %s to a different conversation", async (outcome) => {
    let finish;
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/chat"
      ? new Promise((resolve, reject) => { finish = outcome === "resolve" ? resolve : reject; })
      : Promise.resolve({ data: {} }));
    vi.spyOn(console, "error").mockImplementation(() => {});
    let update;
    let current;
    const active = vi.fn();
    function Harness() {
      const [state, setState] = React.useState(base);
      update = setState;
      current = state;
      return <GlobalContext.Provider value={{ state, setState }}><Chat setActiveMessageId={active} /></GlobalContext.Provider>;
    }
    render(<MemoryRouter><Harness /></MemoryRouter>);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "hello" } });
    fireEvent.click(screen.getAllByRole("button", { name: /send message/i })[0]);
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    act(() => update({ ...base, sessionId: "b" }));
    await act(async () => finish(outcome === "resolve"
      ? { data: { message: "old answer", metadata: { status: "complete" } } }
      : new Error("old failure")));
    expect(current.sessionId).toBe("b");
    expect(current.conversation).toEqual([]);
    expect(current.history).toEqual([]);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat")).toHaveLength(1);
    expect(screen.queryByText(/old answer|old failure/)).not.toBeInTheDocument();
  });

  it.each([
    ["complete", "resolve"], ["pending", "resolve"],
    ["complete", "reject"], ["pending", "reject"],
  ])("preserves canonical %s state when an old HTTP request settles by %s after reopening or continuation", async (status, outcome) => {
    let finish;
    let messageId;
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url, payload) => {
      if (url !== "/api/chat") return Promise.resolve({ data: {} });
      messageId = payload.message_id;
      return new Promise((resolve, reject) => { finish = outcome === "resolve" ? resolve : reject; });
    });
    const view = renderStatefulChat();
    view.send("hello");
    await waitFor(() => expect(messageId).toBeTruthy());
    if (status === "complete") view.navigate({ ...base, sessionId: "b" });
    const saved = {
      ...base,
      conversation: [
        { id: `${messageId}:user`, role: "user", text: "hello" },
        { id: messageId, role: "ai", text: "Saved completed answer", metadata: {
          status,
          timing: status === "complete" ? { completed_at: 123 } : { continuation_started_at: 123 },
        } },
      ],
      history: [{ role: "user", text: "hello" }, { role: "ai", text: "Saved completed answer" }],
    };
    view.navigate(saved);
    const writesBefore = post.mock.calls.filter(([url]) => url === "/api/history").length;
    await act(async () => finish(outcome === "resolve"
      ? { data: { message: "Old transport answer", metadata: { status: "complete" } } }
      : new Error("Old transport failure")));
    expect(view.state().conversation).toEqual(saved.conversation);
    expect(view.state().history).toEqual(saved.history);
    expect(post.mock.calls.filter(([url]) => url === "/api/history")).toHaveLength(writesBefore);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat")).toHaveLength(1);
    expect(screen.queryByText("Old transport failure")).not.toBeInTheDocument();
  });

  it.each(["b", "a"])("does not clear %s's newer error when A's stopped regeneration rejects late", async (destination) => {
    let rejectRegeneration;
    let regenerationSignal;
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    vi.spyOn(axios, "post").mockImplementation((url, payload, config) => {
      if (url !== "/api/chat") return Promise.resolve({ data: {} });
      if (payload.regenerate) {
        regenerationSignal = config.signal;
        return new Promise((_resolve, reject) => { rejectRegeneration = reject; });
      }
      return Promise.reject(new Error("Current B failure"));
    });
    const view = renderStatefulChat({ ...base, backendMode: "server", transformerModel: "local-model", conversation: [
      { id: "saved:user", role: "user", text: "hello" },
      { id: "saved", role: "ai", text: "Previous answer", metadata: { status: "complete", mode: "server", model: "local-model" } },
    ] });
    fireEvent.click(screen.getByLabelText("Regenerate response"));
    await waitFor(() => expect(rejectRegeneration).toBeTypeOf("function"));
    fireEvent.click(screen.getByRole("button", { name: /stop generation/i }));
    expect(regenerationSignal.aborted).toBe(true);
    view.navigate({ ...base, sessionId: "b" });
    if (destination === "a") view.navigate({ ...base });
    view.send("message b");
    await waitFor(() => expect(screen.getAllByText("Current B failure").length).toBeGreaterThan(0));
    const bBefore = view.state();
    await act(async () => rejectRegeneration(Object.assign(new Error("cancelled"), { code: "ERR_CANCELED" })));
    expect(screen.getAllByText("Current B failure").length).toBeGreaterThan(0);
    expect(view.state()).toEqual(bBefore);
  });

  const savedTurn = (mode, status, text = "Original answer") => ({
    ...base,
    backendMode: mode,
    transformerModel: "server-model",
    conversation: [
      { id: "owned:user", role: "user", text: "hello" },
      { id: "owned", role: "ai", text, metadata: { status, mode, model: "slow-model", timing: { completed_at: 200 }, ...(status === "partial" ? { unresolved_tool_loop: true } : {}) } },
    ],
    history: [{ role: "user", text: "hello" }, { role: "ai", text }],
  });

  it.each(["api", "server"])("keeps the saved answer when recall review cancels a %s regeneration", async (mode) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation(async (url, payload) => {
      if (url === "/api/chat") throw preview(payload);
      return { data: {} };
    });
    const original = savedTurn(mode, "complete");
    const view = renderStatefulChat(original);
    fireEvent.click(screen.getByLabelText("Regenerate response"));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel send" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(view.state().conversation).toEqual(original.conversation);
    expect(view.state().history).toEqual(original.history);
    const calls = post.mock.calls.filter(([url]) => url === "/api/chat");
    expect(calls).toHaveLength(1);
    expect(calls[0][1]).toMatchObject({ message_id: "owned", regenerate: true });
  });

  const savedRecall = {
    id: "recall-1", name: "recall", status: "invoked",
    args: { query: "weekly notes" }, result: { ok: true, data: ["fixture"] },
  };

  it("reopens a saved tool answer from history without repeating the work", async ({ onTestFinished }) => {
    onTestFinished(() => sessionStorage.removeItem("float:conv-loaded:handoff"));
    const answer = "The handoff is due on Friday.";
    const messages = [
      { id: "turn:user", role: "user", text: "When is the handoff?" },
      { id: "turn", role: "ai", text: answer, tools: [savedRecall], metadata: {
        status: "complete", tool_continued: true, tool_continuation_final_answer: true,
        tool_response_pending: true, tool_result_continuation_pending: true,
      } },
    ];
    const conversations = [{ name: "handoff", display_name: "Weekly notes", message_count: 2 }];
    vi.spyOn(axios, "get").mockImplementation(async (url) => {
      if (url === "/api/conversations") return { data: { conversations } };
      if (url === "/api/conversations/handoff") return { data: { messages } };
      return { data: {} };
    });
    const post = vi.spyOn(axios, "post").mockResolvedValue({ data: {} });

    renderStatefulChat(base, <HistorySidebar collapsed={false} onToggle={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Weekly notes" }));

    expect(await screen.findByText(answer)).toBeVisible();
    expect(screen.queryByText(/^(tool done|using tool|partial)$/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /continue generating/i })).toBeNull();
    const replay = ["/api/chat", "/api/chat/continue", "/api/tools/decision", "/api/tools/invoke"];
    expect(post.mock.calls.filter(([url]) => replay.includes(url))).toHaveLength(0);
  });

  const providerFailure = {
    message: "Float could not connect to the model provider.",
    metadata: {
      status: "error", category: "connection_error", error: "connection refused",
      tool_continued: true, tool_continuation_rounds: 1, tool_continue_signature: "saved-signature",
      tool_result_continuation_pending: true,
    },
  };

  it("clears prior final receipt metadata when explicitly regenerating a tool answer", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    vi.spyOn(axios, "post").mockImplementation((url) => Promise.resolve({ data: url === "/api/chat"
      ? { message: "Regenerated answer", metadata: { status: "complete" } } : {} }));
    const initial = savedTurn("api", "complete", "Prior tool answer");
    initial.conversation[1].tools = [savedRecall];
    Object.assign(initial.conversation[1].metadata, { tool_continued: true, tool_continuation_final_answer: true,
      tool_continue_evidence_request_ids: [savedRecall.id], tool_continuation_attempt: 4 });
    const view = renderStatefulChat(initial);
    fireEvent.click(screen.getByLabelText("Regenerate response"));
    await waitFor(() => expect(view.state().conversation[1].text).toBe("Regenerated answer"));
    expect(view.state().conversation[1].metadata).not.toHaveProperty("tool_continuation_final_answer");
    expect(view.state().conversation[1].metadata).not.toHaveProperty("tool_continue_evidence_request_ids");
    expect(view.state().conversation[1].tools).toEqual([]);
  });

  it.each([true, false].flatMap((explicitFinal) => [11, 12, 13].map((attempt) => [explicitFinal, attempt])))("keeps an eleven-tool final answer (explicit %s) when a visible nine-tool request returns stale attempt %s", async (explicitFinal, attempt) => {
    let finish;
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/chat/continue"
      ? new Promise((resolve) => { finish = resolve; }) : Promise.resolve({ data: {} }));
    const tools = Array.from({ length: 11 }, (_, index) => ({ ...savedRecall, id: `race-${index}`, args: { query: `note ${index}` } }));
    const initial = savedTurn("api", "pending", "Requested tools.");
    initial.conversation[1].tools = tools.slice(0, 9);
    initial.conversation[1].metadata = { status: "pending", tool_continuation_attempt: 10,
      tool_result_continuation_pending: true, tool_response_pending: true };
    const view = renderStatefulChat(initial);
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    expect(post.mock.calls.find(([url]) => url === "/api/chat/continue")[1].tools).toHaveLength(9);
    const finalMetadata = { status: "complete", tool_continuation_attempt: 12,
      tool_continued: true, ...(explicitFinal ? { tool_continuation_final_answer: true } : {}),
      tool_continue_request_ids: tools.map((tool) => tool.id) };
    const canonical = { ...initial, conversation: [initial.conversation[0], {
      ...initial.conversation[1], text: "Final eleven-tool answer", tools, metadata: finalMetadata,
    }], history: [{ role: "ai", text: "Final eleven-tool answer" }] };
    // Keep the request visible: a different coordinator delivers the final answer.
    view.navigate(canonical);
    expect(view.selected()).toBe("owned");
    await act(async () => finish({ data: { message: "Obsolete subset warning", metadata: {
      status: "partial", tool_continuation_attempt: attempt,
      continuation_stop_reason: "tool_continuation_round_limit",
      tool_continue_request_ids: tools.slice(0, 9).map((tool) => tool.id),
    } } }));
    expect(view.state().conversation).toEqual(canonical.conversation);
    expect(view.state().history).toEqual(canonical.history);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1);
    expect(screen.queryByText("Obsolete subset warning")).toBeNull();
  });

  it("does not automatically continue a final answer with stale pending flags", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockResolvedValue({ data: {} });
    const initial = savedTurn("api", "complete");
    initial.conversation[1].tools = [savedRecall];
    Object.assign(initial.conversation[1].metadata, {
      tool_continuation_final_answer: true, tool_response_pending: true,
      tool_result_continuation_pending: true,
    });
    renderStatefulChat(initial);
    await act(async () => {});
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
  });

  it("recovers a partial reply from saved results without retaining its failed step", async () => {
    const failure = "I couldn't finish the continuation from tool results.";
    const earlierStep = "Found the saved field notes.";
    const answer = "The notes describe a steady collaborative approach.";
    const failedTool = {
      id: "recall-2", name: "recall", status: "error", args: { key: "missing-note" },
      result: { ok: false, status: "error", message: "Memory not found." },
    };
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockResolvedValue({ data: {
      message: answer, metadata: { status: "complete", tool_continuation_attempt: 9 },
    } });
    const initial = savedTurn("server", "partial", failure);
    initial.conversation[1].tools = [savedRecall, failedTool];
    initial.conversation[1].metadata = {
      ...initial.conversation[1].metadata, tool_continued: true,
      tool_continuation_attempt: 8, tool_continuation_rounds: 8,
      tool_continue_signature: "saved-partial-signature",
      continuation_stop_reason: "empty_after_tool_results", empty_tool_continuation: true,
      tool_response_pending: true, tool_result_continuation_pending: true,
      inline_tool_continuation_pending: true,
      tool_continuation_phases: [{ text: earlierStep }, { text: failure }],
    };
    const view = renderStatefulChat(initial);
    expect(screen.getByText(failure)).toBeVisible();
    expect(screen.queryByLabelText("Continue generating")).toBeNull();
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Retry reply" }));
    expect(await screen.findByText(answer)).toBeVisible();
    expect(screen.getByText(earlierStep)).toBeVisible();
    expect(screen.queryByText(failure)).toBeNull();
    expect(screen.queryByLabelText("Continue generating")).toBeNull();
    expect(view.state().conversation).toHaveLength(2);
    expect(view.state().conversation[1].text).toBe(answer);
    expect(view.state().conversation[1].metadata).toMatchObject({
      status: "complete", empty_tool_continuation: false, unresolved_tool_loop: false,
      continuation_stop_reason: null,
      tool_response_pending: false, tool_result_continuation_pending: false,
      inline_tool_continuation_pending: false,
    });
    const requests = post.mock.calls.filter(([url]) => url === "/api/chat/continue");
    expect(requests).toHaveLength(1);
    expect(requests[0][1]).toMatchObject({
      session_id: "a", message_id: "owned", retry_failed_continuation_attempt: 8,
      tools: [{ id: savedRecall.id }, { id: failedTool.id }],
    });
    expect(post.mock.calls.some(([url]) => url === "/api/tools/invoke" || url === "/api/chat")).toBe(false);
  });

  it.each(["saved", "just received"])("retries the %s failed model reply once with the saved recall results", async (source) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    let finishRetry;
    const post = vi.spyOn(axios, "post").mockImplementation((url, payload) => {
      if (url !== "/api/chat/continue") return Promise.resolve({ data: {} });
      if (!payload.retry_failed_continuation_attempt) return Promise.resolve({ data: providerFailure });
      return new Promise((resolve) => { finishRetry = resolve; });
    });
    const initial = savedTurn("api", "pending", "Requested recall");
    const message = initial.conversation[1];
    message.tools = [savedRecall];
    if (source === "saved") {
      message.text = providerFailure.message;
      message.metadata = { ...providerFailure.metadata };
    } else {
      message.metadata = { status: "pending", tool_result_continuation_pending: true, tool_response_pending: true };
    }
    const view = renderStatefulChat(initial);
    expect(await screen.findByText("Recall succeeded. Float couldn’t reach the model to finish the reply.")).toBeVisible();
    expect(document.querySelector(".spinner")).toBeNull();
    const retry = screen.getByRole("button", { name: "Retry reply" });
    fireEvent.click(retry);
    expect(retry).toBeDisabled();
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue").at(-1)[1]).toMatchObject({
      session_id: "a", message_id: "owned", retry_failed_continuation_attempt: 1, tools: [{ id: savedRecall.id }],
    });
    await act(async () => finishRetry({ data: { message: "Found it.", metadata: { status: "complete", tool_continuation_rounds: 1, tool_continuation_attempt: 2 } } }));
    expect(view.state().conversation[1].text).toBe("Found it.");
    expect(view.state().conversation[1].tools).toMatchObject([savedRecall]);
    expect(view.state().conversation[1].metadata).not.toHaveProperty("error");
    expect(view.state().history.at(-1).text).toBe("Found it.");
    expect(screen.queryByText(providerFailure.message)).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry reply" })).toBeNull();
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(source === "saved" ? 1 : 2);
    expect(post.mock.calls.some(([url]) => url === "/api/tools/invoke" || url === "/api/chat")).toBe(false);
  });

  it("stops automatic continuation when lost delivery remains unknown after recovery", async () => {
    vi.useFakeTimers();
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/chat/continue"
      ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: {} }));
    const initial = savedTurn("api", "pending", "Requested recall");
    initial.conversation[1].tools = [savedRecall];
    initial.conversation[1].metadata = { status: "pending", tool_result_continuation_pending: true, tool_response_pending: true };
    renderStatefulChat(initial);
    await act(async () => vi.advanceTimersByTimeAsync(90000));
    expect(screen.getByText(/Float didn’t receive the model follow-up/)).toBeVisible();
    expect(document.querySelector(".spinner")).toBeNull();
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1);
  });

  it.each([false, true])("recovers lost continuation delivery with conversation switch %s", async (switchConversation) => {
    let finishRead;
    vi.spyOn(axios, "get").mockImplementation((url) => url === "/api/conversations/a"
      ? new Promise((resolve) => { finishRead = resolve; }) : Promise.resolve({ data: {} }));
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/chat/continue"
      ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: {} }));
    const initial = savedTurn("api", "pending", "Requested recall");
    initial.conversation[1].tools = [savedRecall];
    initial.conversation[1].metadata = { status: "pending", tool_result_continuation_pending: true, tool_response_pending: true };
    const view = renderStatefulChat(initial);
    await waitFor(() => expect(finishRead).toBeTypeOf("function"));
    const other = { ...base, sessionId: "b", conversation: [{ id: "b-answer", role: "ai", text: "Other chat" }], history: [] };
    if (switchConversation) view.navigate(other);
    await act(async () => finishRead({ data: { messages: [{ id: "owned", text: "Recovered saved answer", tools: [savedRecall], metadata: {
      status: "complete", tool_continued: true, tool_continuation_attempt: 1,
      tool_continue_request_ids: [savedRecall.id], tool_continuation_final_answer: true,
    } }] } }));
    if (switchConversation) {
      expect(view.state().conversation).toEqual(other.conversation);
      expect(view.state().history).toEqual(other.history);
    } else {
      expect(view.state().conversation[1].text).toContain("Recovered saved answer");
      expect(view.state().conversation[1].metadata).toMatchObject({ status: "complete", recovered_from_conversation: true, tool_continuation_delivery_failed: false });
      expect(screen.queryByText(/Float didn’t receive the model follow-up/)).toBeNull();
    }
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1);
    expect(post.mock.calls.some(([url]) => url === "/api/tools/invoke" || url === "/api/chat")).toBe(false);
  });

  it("Stop cancels continuation recovery without restarting tools or displaying a late saved answer", async () => {
    let finishRead;
    vi.spyOn(axios, "get").mockImplementation((url) => url === "/api/conversations/a"
      ? new Promise((resolve) => { finishRead = resolve; }) : Promise.resolve({ data: {} }));
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/chat/continue"
      ? Promise.reject(new Error("Network Error")) : Promise.resolve({ data: {} }));
    const initial = savedTurn("api", "pending", "Requested recall");
    initial.conversation[1].tools = [savedRecall];
    initial.conversation[1].metadata = { status: "pending", tool_result_continuation_pending: true, tool_response_pending: true };
    const view = renderStatefulChat(initial);
    await waitFor(() => expect(finishRead).toBeTypeOf("function"));
    const signal = post.mock.calls.find(([url]) => url === "/api/chat/continue")[2].signal;
    fireEvent.click(screen.getByRole("button", { name: /stop generation/i }));
    expect(signal.aborted).toBe(true);
    await act(async () => finishRead({ data: { messages: [{ id: "owned", text: "Late answer", metadata: {
      status: "complete", tool_continued: true, tool_continuation_attempt: 1, tool_continue_request_ids: [savedRecall.id],
    } }] } }));
    expect(view.state().conversation[1].metadata).toMatchObject({ status: "cancelled", tool_response_pending: false, tool_result_continuation_pending: false });
    expect(view.state().conversation[1].metadata.tool_continuation_delivery_failed).not.toBe(true);
    expect(view.state().conversation[1].text).not.toContain("Late answer");
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1);
  });

  it("shows a private continuation in this tab while saving only its notice", async () => {
    const privateText = "Our 2011 fixture used the copper notebook.";
    const notice = "Private memory history was reviewed on this device.";
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => Promise.resolve({ data:
      url === "/api/chat/continue" ? {
        message: notice, private_memory_answer: privateText, metadata: { status: "complete" },
      } : {},
    }));
    const view = renderStatefulChat(savedTurn("server", "partial"));
    fireEvent.click(screen.getByLabelText("Continue generating"));
    expect(await screen.findByText(privateText)).toBeVisible();
    expect(view.state().conversation[1].text).toContain(notice);
    expect(JSON.stringify(view.state())).not.toContain(privateText);
    expect(localStorage.getItem("history")).toContain(notice);
    expect(JSON.stringify(localStorage)).not.toContain(privateText);
    expect(JSON.stringify(post.mock.calls)).not.toContain(privateText);
    const saved = view.state();
    view.navigate({ ...base, sessionId: "b" });
    view.navigate(saved);
    expect(screen.queryByText(privateText)).toBeNull();
    expect(view.state().conversation[1].text).toContain(notice);
  });

  it.each(["regenerate", "continue"].flatMap((action) =>
    ["api", "server"].flatMap((mode) => ["resolve", "reject"].map((outcome) => [action, mode, outcome])),
  ))("keeps the reopened saved turn after late %s %s %s", async (action, mode, outcome) => {
    let settle;
    vi.spyOn(console, "error").mockImplementation(() => {});
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const endpoint = action === "regenerate" ? "/api/chat" : "/api/chat/continue";
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === endpoint
      ? new Promise((resolve, reject) => { settle = outcome === "resolve" ? resolve : reject; })
      : Promise.resolve({ data: {} }));
    const initial = savedTurn(mode, action === "regenerate" ? "complete" : "partial");
    const view = renderStatefulChat(initial);
    fireEvent.click(screen.getByLabelText(action === "regenerate" ? "Regenerate response" : "Continue generating"));
    await waitFor(() => expect(settle).toBeTypeOf("function"));
    view.navigate({ ...base, sessionId: "b" });
    // Legacy records can share a completion timestamp; changed saved text still wins.
    const canonical = savedTurn(mode, "complete", "Newer canonical answer");
    view.navigate(canonical);
    const writesBefore = post.mock.calls.filter(([url]) => url === "/api/history").length;
    await act(async () => settle(outcome === "resolve"
      ? { data: { message: "Obsolete answer", metadata: { status: "complete", timing: { completed_at: 100 }, warning: "Obsolete warning" } } }
      : new Error("Obsolete failure")));
    expect(view.state().conversation).toEqual(canonical.conversation);
    expect(view.state().history).toEqual(canonical.history);
    expect(post.mock.calls.filter(([url]) => url === "/api/history")).toHaveLength(writesBefore);
    expect(screen.queryAllByText("Obsolete warning")).toHaveLength(0);
    expect(screen.queryAllByText("Obsolete failure")).toHaveLength(0);
  });

  it.each(["regenerate", "continue"].flatMap((action) => ["api", "server"].map((mode) => [action, mode])))("accepts the same pending %s %s turn after reopening", async (action, mode) => {
      let finish;
      vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
      const endpoint = action === "regenerate" ? "/api/chat" : "/api/chat/continue";
      const post = vi.spyOn(axios, "post").mockImplementation((url) => url === endpoint
        ? new Promise((resolve) => { finish = resolve; })
        : Promise.resolve({ data: {} }));
      const initial = savedTurn(mode, action === "regenerate" ? "complete" : "partial");
      const view = renderStatefulChat(initial);
      fireEvent.click(screen.getByLabelText(action === "regenerate" ? "Regenerate response" : "Continue generating"));
      await waitFor(() => expect(finish).toBeTypeOf("function"));
      view.navigate({ ...base, sessionId: "b" });
      view.navigate({ ...initial, conversation: initial.conversation.map((message) => message.role === "ai"
        ? { ...message, metadata: { ...message.metadata, status: "generating", timing: {} } } : message) });
      await act(async () => finish({ data: { message: "Fresh background answer", metadata: { status: "complete", timing: { completed_at: 300 } } } }));
      expect(view.state().conversation[1].text).toContain("Fresh background answer");
      expect(view.state().conversation[1].metadata.timing.completed_at).toBe(300);
      expect(view.state().history.at(-1).text).toBe(view.state().conversation[1].text);
      expect(post.mock.calls.filter(([url]) => url === endpoint)).toHaveLength(1);
    });

  it.each(["api", "server"].flatMap((mode) => [false, true].map((duplicate) => [mode, duplicate])))("preserves the in-flight %s tool continuation after reopening; duplicate click %s", async (mode, duplicate) => {
    let finish;
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/chat/continue"
      ? new Promise((resolve) => { finish = resolve; })
      : Promise.resolve({ data: {} }));
    const initial = savedTurn(mode, "partial");
    initial.conversation[1].tools = [{ id: "lock-tool", name: "tool_info", args: { name: "read_file" }, status: "complete", result: { schema: "ok" } }];
    const view = renderStatefulChat(initial);
    fireEvent.click(screen.getByLabelText("Continue generating"));
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    view.navigate({ ...base, sessionId: "b" });
    view.navigate({ ...initial, conversation: initial.conversation.map((message) => message.role === "ai"
      ? { ...message, metadata: { ...message.metadata, status: "generating", timing: {} } } : message) });
    if (duplicate) fireEvent.click(screen.getByLabelText("Continue generating"));
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1);
    await act(async () => finish({ data: { message: "Fresh legitimate answer", metadata: { status: "complete", timing: { completed_at: 300 } } } }));
    expect(view.state().conversation[1].text).toContain("Fresh legitimate answer");
    expect(view.state().conversation[1].metadata.timing.completed_at).toBe(300);
    expect(view.state().history.at(-1).text).toBe(view.state().conversation[1].text);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1);
  });

  it("keeps B's request and selected model active when A finishes late", async () => {
    const requests = [];
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    vi.spyOn(axios, "post").mockImplementation((url, payload, config) => url === "/api/chat"
      ? new Promise((resolve) => requests.push({ resolve, payload, signal: config.signal }))
      : Promise.resolve({ data: {} }));
    const view = renderStatefulChat();
    view.send("message a");
    await waitFor(() => expect(requests).toHaveLength(1));
    view.navigate({ ...base, sessionId: "b", apiModel: "new-model" });
    view.send("message b");
    await waitFor(() => expect(requests).toHaveLength(2));
    expect(requests.map(({ payload }) => payload.model)).toEqual(["slow-model", "new-model"]);
    await act(async () => requests[0].resolve({ data: { message: "answer a", metadata: { status: "complete" } } }));
    expect(view.selected()).toBe(requests[1].payload.message_id);
    expect(screen.getByRole("button", { name: /stop generation/i })).toBeEnabled();
    expect(requests[1].signal.aborted).toBe(false);
    await act(async () => requests[1].resolve({ data: { message: "answer b", metadata: { status: "complete" } } }));
    expect(view.state().history).toEqual([{ role: "user", text: "message b" }, { role: "ai", text: "answer b" }]);
    expect(view.state().conversation.some((entry) => entry.text === "answer a")).toBe(false);
  });

  it("Stop aborts the actual transport signal and leaves one cancelled response", async () => {
    let requestSignal;
    const onAbort = vi.fn();
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url, _payload, config) => {
      if (url !== "/api/chat") return Promise.resolve({ data: {} });
      requestSignal = config.signal;
      return new Promise((_resolve, reject) => {
        requestSignal.addEventListener("abort", () => {
          onAbort();
          const error = new Error("cancelled");
          error.code = "ERR_CANCELED";
          reject(error);
        }, { once: true });
      });
    });
    const view = renderStatefulChat();
    view.send("hello");
    await waitFor(() => expect(requestSignal).toBeDefined());
    expect(requestSignal.aborted).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: /stop generation/i }));
    expect(requestSignal.aborted).toBe(true);
    expect(requestSignal.reason).toBe("user_cancelled");
    expect(onAbort).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(view.state().conversation[1].metadata.status).toBe("cancelled"));
    expect(view.state().conversation).toHaveLength(2);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /stop generation/i })).not.toBeInTheDocument();
  });
});

import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
vi.mock("../../main", () => ({ GlobalContext: require("react").createContext({}) }));
import { GlobalContext } from "../../main";
import Chat from "../Chat";

const deferred = () => {
  let resolve;
  let reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const base = {
  sessionId: "approval-chat", backendMode: "server", transformerModel: "test-model",
  apiStatus: "online", approvalLevel: "all", toolDisplayMode: "inline", history: [],
};
const proposal = (id, name) => ({ id, name, status: "proposed", args: { query: id } });
const turn = (tools) => ({
  id: "approval-turn", role: "ai", text: "Let me check those tools.", tools,
  metadata: { status: "pending", tool_response_pending: true },
});
const renderChat = (tools, metadata = {}) => {
  let current;
  let update;
  function Harness() {
    const message = turn(tools);
    message.metadata = { ...message.metadata, ...metadata };
    const [state, setState] = React.useState({ ...base, conversation: [message] });
    const [activeMessageId, setActiveMessageId] = React.useState(null);
    current = state;
    update = setState;
    return <GlobalContext.Provider value={{ state, setState }}>
      <Chat activeMessageId={activeMessageId} setActiveMessageId={setActiveMessageId} />
    </GlobalContext.Provider>;
  }
  render(<MemoryRouter><Harness /></MemoryRouter>);
  return {
    state: () => current,
    update: (value) => act(() => update(value)),
    send: (text) => {
      fireEvent.change(screen.getByRole("textbox"), { target: { value: text } });
      fireEvent.click(screen.getAllByRole("button", { name: /send message/i })[0]);
    },
  };
};

describe("Chat tool decision lifecycle", () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

  it.each(["forward", "reverse", "together"].flatMap((order) => [false, true].map((inline) => [order, inline])))("continues once when approvals finish %s with inline metadata %s", async (order, inline) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const decisions = { first: deferred(), second: deferred() };
    const post = vi.spyOn(axios, "post").mockImplementation((url, payload) => {
      if (url === "/api/tools/decision") return decisions[payload.request_id].promise;
      return Promise.resolve({ data: { message: "Both tools checked.", metadata: { status: "complete" } } });
    });
    const tools = [proposal("first", "recall"), proposal("second", "tool_info")];
    const view = renderChat(tools, inline ? {
      inline_tool_payloads: tools.map((tool) => JSON.stringify({ tool: tool.name, params: tool.args })),
    } : {});
    fireEvent.click(screen.getByTitle("Approve and run recall"));
    fireEvent.click(screen.getByTitle("Approve and run tool_info"));
    const finish = (id) => decisions[id].resolve({ data: { status: "invoked", result: `${id} result` } });
    if (order === "together") {
      await act(async () => { finish("first"); finish("second"); });
    } else {
      await act(async () => finish(order === "forward" ? "first" : "second"));
      expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
      await act(async () => finish(order === "forward" ? "second" : "first"));
    }
    await waitFor(() => expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1));
    expect(post.mock.calls.find(([url]) => url === "/api/chat/continue")[1].tools).toMatchObject([
      { id: "first", result: "first result" }, { id: "second", result: "second result" },
    ]);
    expect(view.state().conversation[0].text).toContain("Both tools checked.");
  });

  it.each([false, true])("keeps a newer turn in the same chat when an old approval finishes (new turn complete: %s)", async (completed) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const decision = deferred();
    const newerRequest = deferred();
    const post = vi.spyOn(axios, "post").mockImplementation((url) => {
      if (url === "/api/tools/decision") return decision.promise;
      if (url === "/api/chat") return newerRequest.promise;
      return Promise.resolve({ data: { message: "Old continuation" } });
    });
    const view = renderChat([proposal("first", "recall")]);
    fireEvent.click(screen.getByTitle("Approve and run recall"));
    view.send("New question");
    await waitFor(() => expect(post.mock.calls.some(([url]) => url === "/api/chat")).toBe(true));
    const newSignal = post.mock.calls.find(([url]) => url === "/api/chat")[2].signal;
    if (completed) await act(async () => newerRequest.resolve({ data: { message: "New answer", metadata: { status: "complete" } } }));
    await act(async () => decision.resolve({ data: { status: "invoked", result: "old result" } }));
    expect(newSignal.aborted).toBe(false);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
    expect(view.state().conversation[0].tools[0].result).toBe("old result");
    if (!completed) await act(async () => newerRequest.resolve({ data: { message: "New answer", metadata: { status: "complete" } } }));
    expect(view.state().conversation.at(-1).text).toBe("New answer");
  });

  it.each(["denied", "error"])("continues with a %s outcome alongside a successful tool", async (status) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => Promise.resolve({ data: url === "/api/tools/decision"
      ? { status }
      : { message: "The second tool could not run.", metadata: { status: "complete" } } }));
    renderChat([{ ...proposal("first", "recall"), status: "invoked", result: "first result" }, proposal("second", "tool_info")]);
    fireEvent.click(screen.getByTitle(status === "denied" ? "Deny tool_info" : "Approve and run tool_info"));
    await waitFor(() => expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(1));
    expect(post.mock.calls.find(([url]) => url === "/api/chat/continue")[1].tools).toMatchObject([
      { id: "first", result: "first result" }, { id: "second", status, result: { status, ok: false } },
    ]);
  });

  it("does not restore an old approved tool after its turn was regenerated", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const decision = deferred();
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/tools/decision"
      ? decision.promise : Promise.resolve({ data: {} }));
    const view = renderChat([proposal("first", "recall")]);
    fireEvent.click(screen.getByTitle("Approve and run recall"));
    view.update((prev) => ({ ...prev, conversation: [{ ...turn([]), text: "Regenerated answer.", metadata: { status: "complete" } }] }));
    await act(async () => decision.resolve({ data: { status: "invoked", result: "old result" } }));
    expect(view.state().conversation[0].tools).toEqual([]);
    expect(view.state().conversation[0].text).toBe("Regenerated answer.");
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
  });

  it("uses updated generation controls for an approved continuation", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const post = vi.spyOn(axios, "post").mockImplementation((url) => Promise.resolve({ data: url === "/api/tools/decision"
      ? { status: "invoked", result: "result" }
      : { message: "Checked.", metadata: { status: "complete" } } }));
    const view = renderChat([proposal("first", "recall")]);
    view.update((prev) => ({ ...prev, temperature: 0.25, thinkingMode: "high", outputTokenMode: "65536" }));
    fireEvent.click(screen.getByTitle("Approve and run recall"));
    await waitFor(() => expect(post.mock.calls.some(([url]) => url === "/api/chat/continue")).toBe(true));
    expect(post.mock.calls.find(([url]) => url === "/api/chat/continue")[1]).toMatchObject({
      temperature: 0.25, thinking: "high", max_output_tokens: 65536,
    });
  });

  it("does not restart a continuation already completed by a streaming update", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    const decision = deferred();
    const post = vi.spyOn(axios, "post").mockImplementation((url) => url === "/api/tools/decision"
      ? decision.promise : Promise.resolve({ data: {} }));
    const tool = proposal("first", "recall");
    const view = renderChat([tool]);
    fireEvent.click(screen.getByTitle("Approve and run recall"));
    view.update((prev) => ({ ...prev, conversation: [{ ...turn([{ ...tool, status: "invoked", result: "result" }]),
      text: "Streamed final answer.", metadata: { status: "complete", tool_continued: true, tool_continuation_final_answer: true },
    }] }));
    await act(async () => decision.resolve({ data: { status: "invoked", result: "result" } }));
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
    expect(view.state().conversation[0].text).toBe("Streamed final answer.");
  });

  it.each(["resolve", "reject"])("ignores an approval's late %s after switching chats", async (outcome) => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    vi.spyOn(console, "error").mockImplementation(() => {});
    const decision = deferred();
    const newerRequest = deferred();
    const post = vi.spyOn(axios, "post").mockImplementation((url) => {
      if (url === "/api/tools/decision") return decision.promise;
      if (url === "/api/chat") return newerRequest.promise;
      return Promise.resolve({ data: { message: "Old continuation" } });
    });
    const view = renderChat([proposal("first", "recall")]);
    fireEvent.click(screen.getByTitle("Approve and run recall"));
    view.update({ ...base, sessionId: "new-chat", conversation: [] });
    view.send("New question");
    await waitFor(() => expect(post.mock.calls.some(([url]) => url === "/api/chat")).toBe(true));
    const newSignal = post.mock.calls.find(([url]) => url === "/api/chat")[2].signal;
    await act(async () => outcome === "resolve"
      ? decision.resolve({ data: { status: "invoked", result: "old result" } })
      : decision.reject(new Error("Old approval failed")));
    expect(newSignal.aborted).toBe(false);
    expect(post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
    expect(screen.queryByText(/Old approval failed/)).not.toBeInTheDocument();
    await act(async () => newerRequest.resolve({ data: { message: "New answer", metadata: { status: "complete" } } }));
    expect(view.state().conversation.at(-1).text).toBe("New answer");
  });
});

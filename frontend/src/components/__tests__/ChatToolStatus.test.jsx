import React from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
vi.mock("../../main", () => ({ GlobalContext: require("react").createContext({}) }));
import { GlobalContext } from "../../main";
import Chat from "../Chat";

const renderToolTurn = (metadata, text = "Completed tool outcomes:\n- list_dir: 4 items") => {
  const state = {
    sessionId: "synthetic-status", backendMode: "server", transformerModel: "test-model",
    apiStatus: "online", approvalLevel: "all", history: [],
    conversation: [{ id: "tool-status", role: "ai", text, metadata, tools: [{
      id: "list-request", name: "list_dir", args: { path: "." }, status: "invoked",
      result: { ok: true, data: ["one", "two", "three", "four"] },
    }] }],
  };
  function Harness() {
    const [current, setState] = React.useState(state);
    return <GlobalContext.Provider value={{ state: current, setState }}><Chat /></GlobalContext.Provider>;
  }
  return render(<MemoryRouter><Harness /></MemoryRouter>);
};

describe("Chat tool completion status", () => {
  beforeEach(() => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    vi.spyOn(axios, "post").mockResolvedValue({ data: {} });
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

  it.each([
    ["tool_continuation_round_limit", { tool_continuation_limit_reached: true }, /continuation limit/i],
    ["newer_conversation_turn", { continuation_superseded: true }, /newer message/i],
  ])("marks a stopped %s tool turn partial without offering an unsafe retry", (reason, extra, title) => {
    renderToolTurn({
      status: "partial", tool_continued: true, tool_response_pending: null,
      inline_tool_continuation_pending: null, tool_result_continuation_pending: null,
      continuation_stop_reason: reason, ...extra,
    });
    expect(document.querySelector(".message-status-chip")).toHaveTextContent("partial");
    expect(document.querySelector(".message-status-chip")).toHaveAttribute("title", expect.stringMatching(title));
    expect(screen.queryByRole("button", { name: /continue generating/i })).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalledWith("/api/chat/continue", expect.anything(), expect.anything());
  });

  it("does not show waiting-for-tools status on an authoritative final reply with stale pending flags", () => {
    renderToolTurn({
      status: "complete", tool_continued: true, tool_continuation_final_answer: true,
      tool_response_pending: true,
    }, "The four entries are one, two, three, and four.");
    expect(document.querySelector(".message-status-chip")).toBeNull();
    expect(screen.queryByRole("button", { name: /continue generating/i })).not.toBeInTheDocument();
  });

  it("still shows a completed tool batch waiting for its answer", () => {
    renderToolTurn({ status: "pending", tool_response_pending: true }, "Tool results:\n- list_dir: 4 items");
    expect(document.querySelector(".message-status-chip")).toHaveTextContent("tool done");
    expect(screen.getByRole("button", { name: /continue generating/i })).toBeInTheDocument();
  });

  it.each(["count=4", "workspace/notes/; workspace/profile.txt"])("marks the empty-follow-up summary '%s' partial and retries only the saved reply", async (summary) => {
    axios.post.mockImplementation((url) => Promise.resolve({ data: url === "/api/chat/continue"
      ? { message: "The entries are one, two, three, and four.", metadata: { status: "complete", tool_continuation_attempt: 2 } }
      : {} }));
    renderToolTurn({
      status: "partial", tool_continued: true, unresolved_tool_loop: true,
      empty_tool_continuation: true, continuation_stop_reason: "empty_after_tool_results",
      tool_continuation_attempt: 1, tool_continue_signature: "synthetic-signature",
      tool_result_text_retry: true, retry_without_tools: true, tool_response_pending: null,
      tool_continuation_final_answer: false,
    }, `I couldn't finish the continuation from tool results.\n\n- list_dir: ${summary}`);
    expect(document.querySelector(".message-status-chip")).toHaveTextContent("partial");
    expect(axios.post.mock.calls.filter(([url]) => url === "/api/chat/continue")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Retry reply" }));
    await screen.findByText("The entries are one, two, three, and four.");
    await waitFor(() => expect(document.querySelector(".message-status-chip")).toBeNull());
    const requests = axios.post.mock.calls.filter(([url]) => url === "/api/chat/continue");
    expect(requests).toHaveLength(1);
    expect(requests[0][1]).toMatchObject({
      session_id: "synthetic-status", message_id: "tool-status",
      retry_failed_continuation_attempt: 1, tools: [{ id: "list-request" }],
    });
    expect(axios.post.mock.calls.some(([url]) => url === "/api/tools/invoke" || url === "/api/tools/decision" || url === "/api/chat")).toBe(false);
  });
});

import React from "react";
import { act, cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import axios from "axios";
vi.mock("../../main", () => ({ GlobalContext: require("react").createContext({}) }));
import { GlobalContext } from "../../main";
import Chat from "../Chat";
import { displayedAnswerKind } from "../../utils/toolDisplayReceipt";

const url = "/api/chat/tool-display-receipt";
const props = { sessionId: "test-session", backendMode: "server", transformerModel: "test-model", history: [] };
const tool = { id: "req", name: "list_dir", status: "invoked", args: { path: "secret-arg" },
  result: { ok: true, data: ["secret-file"] } };
const message = (metadata, text = "Some answer", tools = [tool]) => ({
  id: "turn", role: "ai", text, metadata, tools, thoughts: ["secret thought"],
});
const tree = (conversation, other = {}) => <MemoryRouter>
  <GlobalContext.Provider value={{ state: { ...props, conversation, ...other }, setState: () => {} }}>
    <Chat />
  </GlobalContext.Provider>
</MemoryRouter>;

describe("tool reply display receipts", () => {
  let observers, visibility;
  const receipts = () => axios.post.mock.calls.filter(([route]) => route === url).map(([, data]) => data);
  const intersections = (...samples) => act(() => {
    for (const o of observers) if (o.target) o.callback(samples.map(([visible, width, height], index) => ({
      time: index, target: o.target, isIntersecting: visible, intersectionRect: { width, height },
    })));
  });
  const expose = (visible = true) => intersections([visible, 50, 20]);
  beforeEach(() => {
    observers = new Set();
    visibility = "visible";
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
    vi.stubGlobal("IntersectionObserver", class {
      constructor(callback) { this.callback = callback; observers.add(this); }
      observe(target) { this.target = target; }
      unobserve() { this.target = null; }
      disconnect() { observers.delete(this); }
    });
    vi.spyOn(axios, "post").mockResolvedValue({ data: {} });
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
  });
  afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); localStorage.clear(); });

  it("reports the latest committed answer phase and chip once, only when on screen in the foreground", () => {
    const old = { ...message({ status: "complete", tool_continued: true }), id: "older" };
    const partial = message({
      status: "partial", tool_continued: true, tool_prelude_text: "secret prelude",
      tool_continuation_phases: [{ text: "intermediate step" }, { text: "**2** results" }],
    });
    const view = render(tree([old, partial]));
    expect(receipts()).toEqual([]);
    expose(false);
    expect(receipts()).toEqual([]);
    visibility = "hidden";
    expose();
    expect(receipts()).toEqual([]);
    visibility = "visible";
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    expect(receipts()).toEqual([]);
    expose();
    const first = { session_id: "test-session", message_id: "turn", status: "partial", badge: "partial",
      answer_kind: "count_only", answer_chars: 9, tool_count: 1, observation: "first_display" };
    expect(receipts()).toEqual([first]);
    view.rerender(tree([old, { ...partial }]));
    expose();
    expect(receipts()).toEqual([first]);

    const final = message({ status: "complete", tool_continued: true, tool_continuation_final_answer: true }, "Use **blue**.");
    view.rerender(tree([old, final]));
    expose();
    const last = { ...first, status: "complete", badge: "none", answer_kind: "text",
      answer_chars: 9, observation: "display_changed" };
    expect(receipts()).toEqual([first, last]);
    view.unmount();
    render(tree([old, final]));
    expose();
    expect(receipts()[2]).toEqual({ ...last, observation: "first_display" });
  });

  it.each([
    message({ status: "streaming" }),
    message({ status: "complete" }, "ordinary reply", []),
    message({ status: "partial", no_store: true }),
    message({ status: "complete", "cache-control": "no-store" }),
    message({ status: "complete", headers: { "Cache-Control": "private, No-Store" } }),
    message({ status: "complete", tool_continued: true, private_memory_history: true }),
    message({ status: "pending" }, "private turn", [{ ...tool, name: "search_memory_history" }]),
    message({ status: "complete" }, "private result", [{ ...tool, result: { data: { no_store: true } } }]),
    message({ status: "complete" }, "protected", [{ ...tool, result: { data: { hits: [{ metadata: { sensitivity: "protected" } }] } } }]),
    message({ status: "complete" }, "graph only", [{ ...tool, result: { data: { graph_local_only: true } } }]),
    message({ status: "complete" }, "diagram.png"),
    message({ status: "complete" }, "Choose <button>Copy output</button>"),
  ])("does not report an ineligible turn", (turn) => {
    render(tree([turn]));
    expose();
    expect(receipts()).toEqual([]);
  });

  it.each(["user", "human"])("skips a tool turn whose paired %s message is private", (role) => {
    render(tree([{ role, text: "fixture", metadata: { sensitivity: "secret" } }, message({ status: "complete" })]));
    expose();
    expect(receipts()).toEqual([]);
  });

  it("does not report individual chunks when only the length of pending text changes", () => {
    const pending = { status: "pending", tool_response_pending: true };
    const view = render(tree([message(pending, "One")]));
    expose();
    view.rerender(tree([message(pending, "One two three")]));
    expose();
    expect(receipts()).toHaveLength(1);
  });

  it("uses the newest observation and requires positive area even for an empty reply's badge", () => {
    render(tree([message({ status: "partial", tool_continued: true }, "")]));
    expect([...observers].some((o) => o.target?.classList.contains("message-status-chip"))).toBe(true);
    intersections([true, 8, 8], [false, 0, 0]);
    intersections([true, 0, 8]);
    intersections([true, 8, 0]);
    expect(receipts()).toEqual([]);
    intersections([false, 0, 0], [true, 1, 1]);
    expect(receipts()).toHaveLength(1);
    expect(receipts()[0]).toMatchObject({ answer_kind: "empty", badge: "partial" });
  });

  it("preserves pending and empty states and tolerates a failed receipt", async () => {
    axios.post.mockImplementation((path) => path === url ? Promise.reject(new Error("offline")) : Promise.resolve({ data: {} }));
    render(tree([message({ status: "pending", tool_response_pending: true }, "")]));
    expose();
    await waitFor(() => expect(receipts()).toHaveLength(1));
    expect(receipts()[0]).toMatchObject({ status: "pending", badge: "tool_done", answer_kind: "empty", answer_chars: 0 });
    expose();
    expect(receipts()).toHaveLength(1);
  });

  it("only classifies bare result counts and recognized fallback lines", () => {
    expect(displayedAnswerKind("Completed tool outcomes:\nlist_dir: count=4\nrecall: 3 items")).toBe("count_only");
    expect(displayedAnswerKind("I couldn't finish the continuation from tool results.\n- list_dir: count=2")).toBe("count_only");
    expect(displayedAnswerKind("list_dir: count=2\nThe file you asked for is notes.md")).toBe("text");
    expect(displayedAnswerKind("2 results came from notes.md")).toBe("text");
  });
});

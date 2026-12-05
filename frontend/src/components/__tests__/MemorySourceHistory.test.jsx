import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
import MemorySourceHistory, { MemoryHistoryPolicy, MemoryHistoryTools } from "../MemorySourceHistory";

const api = "/api/memory-versions";
const open = (title) => fireEvent.click(screen.getByText(title).closest("summary"));

describe("private memory source history", () => {
  beforeEach(() => vi.restoreAllMocks());

  it("opens only the selected memory's originals and deletes a version or its history independently", async () => {
    const key = "reading room";
    let versions = [
      { id: "two", saved_at: 1740000002, value: "Use Birch." },
      { id: "one", saved_at: 1740000001, origin: "original", value: "Use Cedar." },
    ];
    const get = vi.spyOn(axios, "get").mockImplementation(async () => ({
      data: { days: 30, total: versions.length, versions },
    }));
    const remove = vi.spyOn(axios, "delete").mockImplementation(async (_url, { params }) => {
      versions = versions.filter((row) => params.version_id && params.version_id !== row.id);
      return { data: {} };
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<MemorySourceHistory memoryKey={key} updatedAt={1740000002} />);
    expect(get).not.toHaveBeenCalled();
    open("Source wording history");
    expect(await screen.findByText("Use Cedar.")).toBeVisible();
    expect(get).toHaveBeenCalledWith(api, { params: { key, offset: 0, limit: 10 } });
    const original = within(screen.getByText("Use Cedar.").closest("li"));
    expect(original.getByText(/Original wording/)).toBeVisible();
    fireEvent.click(original.getByRole("button", { name: "Delete this version" }));
    expect(remove).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(original.getByRole("button", { name: "Delete this version" }));
    await screen.findByText(/1 saved version/);
    expect(remove).toHaveBeenNthCalledWith(1, api, { params: { key, version_id: "one" } });
    expect(screen.queryByText("Use Cedar.")).not.toBeInTheDocument();
    expect(screen.getByText("Use Birch.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Delete history for this memory" }));
    expect(confirm).toHaveBeenLastCalledWith(expect.stringContaining("current value"));
    await screen.findByText(/No retained source versions/i);
    expect(remove).toHaveBeenNthCalledWith(2, api, { params: { key } });
    expect(remove).toHaveBeenCalledTimes(2);
  });

  it("browses wording one page at a time on request", async () => {
    const versions = Array.from({ length: 31 }, (_, i) => ({
      id: String(i), origin: "as_entered", saved_at: 1740000000 - i * 86400, value: `Wording ${i}`,
    }));
    const get = vi.spyOn(axios, "get").mockImplementation(async (_url, { params }) => ({
      data: { days: -1, total: versions.length, versions: versions.slice(params.offset, params.offset + 10) },
    }));
    render(<MemorySourceHistory memoryKey="studio" updatedAt={1740000000} />);
    open("Source wording history");
    fireEvent.click(await screen.findByRole("button", { name: "Next versions page" }));
    expect(await screen.findByText("Wording 10")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Previous versions page" }));
    expect(await screen.findByText("Wording 0")).toBeVisible();
    expect(get.mock.calls.map(([, config]) => config.params.offset)).toEqual([0, 10, 0]);
  });

  it("searches one memory only on submission and separates dated observations from private wording", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { days: -1, total: 0, versions: [] } });
    const post = vi.spyOn(axios, "post")
      .mockResolvedValueOnce({ data: { results: [], next_cursor: "next" } })
      .mockResolvedValueOnce({ data: { results: [
        { kind: "superseded", key: "former studio", subject: "Mira", relation: "Employment", target: "Alder",
          previous: "Active", previous_from: "2014-05", superseded_on: "2026-09", value: "Mira worked at Alder." },
        { kind: "version", key: "studio", version_id: 4, origin: "original",
          saved_at: 1412791200, value: "Alder studio, next to the market." },
      ], next_cursor: null } });
    const selectSource = vi.fn();
    render(<MemorySourceHistory memoryKey="studio" updatedAt={1740000000} onSelectSource={selectSource} />);
    open("Source wording history");
    const field = await screen.findByRole("searchbox", { name: "Search this memory’s history" });
    fireEvent.change(field, { target: { value: "  Alder  " } });
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Search history" }));
    expect(await screen.findByText("No matches in this part of the history.")).toBeVisible();
    expect(post.mock.calls[0].slice(0, 2)).toEqual([api + "/search", { query: "Alder", key: "studio" }]);
    fireEvent.click(screen.getByRole("button", { name: "Continue searching" }));
    const past = within((await screen.findByText("Past observation")).closest("li"));
    expect(past.getByText("Mira worked at Alder.")).toBeVisible();
    fireEvent.click(past.getByRole("button", { name: "Open memory former studio" }));
    expect(selectSource).toHaveBeenCalledWith("former studio");
    expect(past.getByText("May 2014")).toHaveAttribute("datetime", "2014-05");
    expect(past.getByText("September 2026")).toHaveAttribute("datetime", "2026-09");
    const wording = within(screen.getByText("Private wording version").closest("li"));
    expect(wording.getByText(/Original wording/)).toBeVisible();
    expect(wording.getByText("Alder studio, next to the market.")).toBeVisible();
    expect(post.mock.calls[1][1]).toEqual({ query: "Alder", key: "studio", cursor: "next" });
    expect(screen.queryByRole("button", { name: "Continue searching" })).toBeNull();
    fireEvent.change(field, { target: { value: "new phrase" } });
    expect(screen.queryByRole("list", { name: "Matching history" })).toBeNull();
    expect(post).toHaveBeenCalledTimes(2);
  });

  it("opens a source from deliberate cross-memory search and clears its results on close", async () => {
    const select = vi.fn();
    const post = vi.spyOn(axios, "post").mockResolvedValue({ data: { results: [
      { kind: "version", key: "old program", value: "Cedar MDS", origin: "as_entered", version_id: 1 },
    ], next_cursor: null } });
    render(<MemoryHistoryTools onSelectSource={select} />);
    expect(screen.queryByRole("searchbox")).toBeNull();
    open("Memory history");
    const field = await screen.findByRole("searchbox", { name: "Search across memory history" });
    fireEvent.change(field, { target: { value: "Cedar" } });
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Search history" }));
    fireEvent.click(await screen.findByRole("button", { name: "Open memory old program" }));
    expect(select).toHaveBeenCalledWith("old program");
    expect(post.mock.calls[0][1]).toEqual({ query: "Cedar" });
    expect(screen.queryByText("Cedar MDS")).toBeNull();
  });

  it("reports remaining linked sources when a scoped search reaches its limit", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { days: -1, total: 0, versions: [] } });
    vi.spyOn(axios, "post").mockResolvedValue({ data: { results: [], next_cursor: null, chain_limited: true } });
    render(<MemorySourceHistory memoryKey="later" updatedAt={1740000000} />);
    open("Source wording history");
    fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "earlier evidence" } });
    fireEvent.click(screen.getByRole("button", { name: "Search history" }));
    expect(await screen.findByText("No matches in this part of the history.")).toBeVisible();
    expect(screen.getByText(/Some earlier linked sources still need checking/)).toBeVisible();
    expect(screen.queryByText("No matching history.")).toBeNull();
  });

  it("keeps an in-flight search from redisplaying erased wording", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { days: -1, total: 1,
      versions: [{ id: 1, saved_at: 1740000000, value: "Earlier wording." }] } });
    vi.spyOn(axios, "delete").mockResolvedValue({ data: { deleted: 1 } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    let complete;
    const post = vi.spyOn(axios, "post").mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
    render(<MemorySourceHistory memoryKey="studio" updatedAt={1740000000} />);
    open("Source wording history");
    fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "Earlier" } });
    fireEvent.click(screen.getByRole("button", { name: "Search history" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete this version" }));
    await waitFor(() => expect(post.mock.calls[0][2].signal.aborted).toBe(true));
    await act(async () => complete({ data: { results: [
      { kind: "version", key: "studio", value: "Erased search result" },
    ], next_cursor: null } }));
    expect(screen.queryByText("Erased search result")).toBeNull();
  });

  it("requires confirmation when shortening retention, including disabling history", async () => {
    const get = vi.spyOn(axios, "get").mockResolvedValue({ data: { days: 30 } });
    const put = vi.spyOn(axios, "put").mockImplementation(async (_url, data) => ({ data }));
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<MemoryHistoryPolicy />);
    expect(get).not.toHaveBeenCalled();
    open("Source history retention");
    const period = await screen.findByLabelText("Keep wording versions on this device");
    const save = screen.getByRole("button", { name: "Save retention" });
    expect(period).toHaveValue("30");
    fireEvent.change(period, { target: { value: "7" } });
    fireEvent.click(save);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("older"));
    expect(put).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(save);
    await waitFor(() => expect(period).toBeEnabled());
    expect(save).toBeDisabled();
    expect(put).toHaveBeenLastCalledWith(api + "/policy", { days: 7 });
    fireEvent.change(period, { target: { value: "-1" } });
    fireEvent.click(save);
    await waitFor(() => expect(period).toBeEnabled());
    expect(confirm).toHaveBeenCalledTimes(2);
    fireEvent.change(period, { target: { value: "0" } });
    fireEvent.click(save);
    expect(confirm).toHaveBeenLastCalledWith(expect.stringContaining("turn history off"));
    await waitFor(() => expect(put).toHaveBeenLastCalledWith(api + "/policy", { days: 0 }));
  });

  it("loads indefinite retention and saves a multi-year policy only after the user confirms", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { days: -1 } });
    const put = vi.spyOn(axios, "put").mockImplementation(async (_url, data) => ({ data }));
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<MemoryHistoryPolicy />);
    open("Source history retention");
    const period = await screen.findByRole("combobox", { name: "Keep wording versions on this device" });
    expect(period).toHaveDisplayValue("Until I delete them");
    expect(within(period).getByRole("option", { name: "3 years" })).toHaveValue("1095");
    const save = screen.getByRole("button", { name: "Save retention" });
    expect(save).toBeDisabled();
    fireEvent.change(period, { target: { value: "1825" } });
    fireEvent.click(save);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("older than 5 years"));
    expect(put).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(save);
    await waitFor(() => expect(save).toBeDisabled());
    expect(put).toHaveBeenCalledWith(api + "/policy", { days: 1825 });
  });

  it("keeps restricted or locked text out of the rendered history", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({
      data: {
        days: 30, total: 2,
        versions: [
          { id: "restricted", saved_at: 1740000002, restricted: true, value: "private fixture" },
          { id: "locked", saved_at: 1740000001, locked: true, value: "ciphertext fixture" },
        ],
      },
    });
    render(<MemorySourceHistory memoryKey="restricted fixture" updatedAt={1740000002} />);
    open("Source wording history");
    expect(await screen.findByText("Secret wording is hidden.")).toBeVisible();
    expect(screen.getByText(/local encryption key is unavailable/)).toBeVisible();
    expect(screen.queryByText("private fixture")).not.toBeInTheDocument();
    expect(screen.queryByText("ciphertext fixture")).not.toBeInTheDocument();
  });
});

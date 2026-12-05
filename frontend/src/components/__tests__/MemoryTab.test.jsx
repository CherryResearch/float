import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axios from "axios";

vi.mock("../FilterBar", () => ({
  default: ({ children, onSearch, right, searchPlaceholder, searchValue }) => (
    <div>
      <input
        aria-label="Filter memory"
        placeholder={searchPlaceholder}
        value={searchValue}
        onChange={(event) => onSearch(event.target.value)}
      />
      {right}
      {children}
    </div>
  ),
}));

import MemoryTab from "../MemoryTab";

describe("MemoryTab", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(window, "alert").mockImplementation(() => {});
  });

  it("reloads with archived items when requested and surfaces last accessed details", async () => {
    const activeItem = {
      key: "active-note",
      value: "active value",
      importance: 1,
      created_at: 1710000000,
      updated_at: 1710001800,
      last_accessed_at: 1710002400,
      sensitivity: "mundane",
      vectorize: false,
    };
    const archivedItem = {
      key: "archived-note",
      value: "archived value",
      importance: 1,
      created_at: 1710000000,
      updated_at: 1710003000,
      last_accessed_at: 1710003600,
      sensitivity: "mundane",
      pruned_at: 1710004200,
      vectorize: false,
    };

    vi.spyOn(axios, "get").mockImplementation((url, config = {}) => {
      if (url === "/api/memory") {
        const includeArchived = Boolean(config?.params?.include_archived);
        return Promise.resolve({
          data: {
            items: includeArchived ? [activeItem, archivedItem] : [activeItem],
          },
        });
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    render(<MemoryTab />);

    expect(await screen.findByText("active-note")).toBeInTheDocument();
    expect(screen.queryByText("archived-note")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("checkbox", { name: /show archived/i }));

    await waitFor(() => {
      expect(axios.get).toHaveBeenCalledWith("/api/memory", {
        params: {
          detailed: true,
          include_archived: true,
        },
      });
    });

    fireEvent.click(await screen.findByText("archived-note"));

    expect(screen.getByRole("button", { name: /unarchive/i })).toBeInTheDocument();
    fireEvent.click(screen.getByText("Retention, recall and timestamps"));
    expect(
      screen.getByText(new Date(archivedItem.last_accessed_at * 1000).toLocaleString()),
    ).toBeInTheDocument();
  });

  it("matches search terms across underscore and dash separated keys", async () => {
    vi.spyOn(axios, "get").mockImplementation((url) => {
      if (url === "/api/memory") {
        return Promise.resolve({
          data: {
            items: [
              {
                key: "tea_party-story",
                value: "Stories and menu ideas",
                importance: 1,
                created_at: 1710000000,
                updated_at: 1710001800,
                sensitivity: "mundane",
                vectorize: false,
              },
            ],
          },
        });
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });

    render(<MemoryTab />);

    expect(await screen.findByText("tea_party-story")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Filter memory"), {
      target: { value: "tea party story" },
    });

    expect(screen.getByText("tea_party-story")).toBeInTheDocument();
  });

  it("explains held sources in the existing table and the selected memory", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { items: [
      { key: "may-job", value: "Works at Rowan.", recall_selection: "superseded" },
      { key: "unconfirmed", value: "Possible move.", recall_selection: "pending" },
      { key: "current-job", value: "On leave from Rowan." },
    ] } });
    render(<MemoryTab />);
    const may = await screen.findByRole("button", { name: "View details for may-job" });
    expect(within(may.closest("tr")).getByText(/Superseded/)).toBeVisible();
    const current = screen.getByRole("button", { name: "View details for current-job" });
    expect(within(current.closest("tr")).queryByText(/Superseded|Held for review/)).toBeNull();
    expect(screen.getByText(/Held for review/)).toBeVisible();
    fireEvent.click(may);
    const details = within(screen.getByRole("dialog", { name: "Selected memory details" }));
    expect(details.getByText("Saved source")).toBeVisible();
    expect(details.getByText(/A newer reviewed observation supersedes this source/)).toBeVisible();
    fireEvent.click(details.getByText("Retention, recall and timestamps"));
    expect(details.getByText("Superseded")).toBeVisible();
  });

  it("keeps the table first and restores its filters after navigating back from review evidence", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { items: [{ key: "room", value: "Birch" }] } });
    const openReview = vi.fn();
    const returnToReview = vi.fn();
    const { rerender } = render(<MemoryTab onOpenReview={openReview} />);
    await screen.findByRole("button", { name: "View details for room" });
    expect(screen.queryByText("Memory history")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByText("Memory history").closest("summary"));
    expect(await screen.findByRole("searchbox", { name: "Search across memory history" })).toBeVisible();
    expect(screen.getByText("Source history retention")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.change(screen.getByLabelText("Filter memory"), { target: { value: "Birch" } });
    fireEvent.click(screen.getByRole("button", { name: "Review memories" }));
    expect(openReview).toHaveBeenCalledOnce();
    rerender(<MemoryTab focusKey="room" onOpenReview={openReview} onReturnToReview={returnToReview} />);
    const details = within(await screen.findByRole("dialog", { name: "Selected memory details" }));
    fireEvent.click(details.getByRole("button", { name: "Back to review" }));
    expect(returnToReview).toHaveBeenCalledOnce();
    rerender(<MemoryTab onOpenReview={openReview} />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Filter memory")).toHaveValue("Birch");
  });

  it("shows the specific rename conflict and then reports a partial retrieval update", async () => {
    const row = { key: "room", value: "Birch" };
    vi.spyOn(axios, "get").mockResolvedValue({ data: { items: [row] } });
    const conflict = "A retrieval update is already in progress.";
    const warning = "Renamed, but the search index needs refreshing.";
    vi.spyOn(axios, "post")
      .mockRejectedValueOnce({ response: { status: 409, data: { detail: conflict } } })
      .mockResolvedValueOnce({ data: { retrieval_warning: warning } })
      .mockResolvedValueOnce({ data: {} });
    render(<MemoryTab onOpenReview={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const editor = within(screen.getByRole("dialog", { name: "Edit memory" }));
    fireEvent.change(editor.getByLabelText("Memory key"), { target: { value: "workshop" } });
    fireEvent.click(editor.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(window.alert).toHaveBeenCalledWith(conflict));
    fireEvent.click(editor.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(warning)).toBeInTheDocument();
  });

  it("shows the durable source change when search-index cleanup is offline", async () => {
    const row = { key: "room", value: "Birch", vectorize: true };
    vi.spyOn(axios, "get").mockImplementation(async () => ({ data: { items: [{ ...row }] } }));
    const warning = "Recall disabled. The index cleanup needs retrying.";
    vi.spyOn(axios, "post").mockImplementation(async () => {
      row.vectorize = false;
      throw { response: { status: 503, data: { detail: warning } } };
    });
    render(<MemoryTab onOpenReview={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "View details for room" }));
    const details = within(screen.getByRole("dialog", { name: "Selected memory details" }));
    fireEvent.click(details.getByRole("button", { name: "Remove from index" }));
    expect(await details.findByText(warning)).toBeInTheDocument();
    expect(await details.findByRole("button", { name: "Index for recall" })).toBeInTheDocument();
  });

  it("edits text without resubmitting the retention policy or privacy classification", async () => {
    const row = {
      key: "reading room",
      value: "Use Cedar.",
      lifecycle: "prunable",
      review_at: 1924992001.75,
      decay_at: 1925078400.25,
      sensitivity: "personal",
    };
    vi.spyOn(axios, "get").mockResolvedValue({ data: { items: [row] } });
    vi.spyOn(axios, "post").mockImplementation(async (_url, payload) => {
      Object.assign(row, payload);
      return { data: row };
    });
    render(<MemoryTab />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const dialog = within(screen.getByRole("dialog", { name: "Edit memory" }));
    expect(dialog.getByLabelText("Retention")).toHaveValue("prunable");
    expect(dialog.getByLabelText("Review date").value).not.toEqual("");
    fireEvent.change(dialog.getByLabelText("Value"), { target: { value: "Use Birch." } });
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith(
      "/api/memory/reading%20room", { value: "Use Birch." },
    ));
    await screen.findByText("Use Birch.");
    fireEvent.click(screen.getByRole("button", { name: "View details for reading room" }));
    const details = within(screen.getByRole("dialog", { name: "Selected memory details" }));
    fireEvent.click(details.getByText("Retention, recall and timestamps"));
    expect(details.getByText("Expire on a date")).toBeInTheDocument();
    expect(details.getByText(new Date(row.decay_at * 1000).toLocaleString())).toBeInTheDocument();
  });

  it("creates a JSON memory through the shared editor and retains the draft on a key conflict", async () => {
    vi.spyOn(axios, "get").mockResolvedValue({ data: { items: [] } });
    vi.spyOn(axios, "post").mockRejectedValueOnce({ response: { status: 409 } })
      .mockResolvedValue({ data: {} });
    render(<MemoryTab />);
    fireEvent.click(screen.getByRole("button", { name: "Add memory" }));
    const dialog = within(screen.getByRole("dialog", { name: "Add memory" }));
    fireEvent.change(dialog.getByLabelText("Memory key"), { target: { value: "draft" } });
    fireEvent.change(dialog.getByLabelText("Value format"), { target: { value: "json" } });
    fireEvent.change(dialog.getByLabelText("Value"), { target: { value: '{"room":"Birch"}' } });
    fireEvent.change(dialog.getByLabelText("Retention"), { target: { value: "prunable" } });
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    expect(dialog.getByRole("alert")).toHaveTextContent("Choose an expiry");
    const localExpiry = "2031-04-02T15:21";
    fireEvent.change(dialog.getByLabelText("Expiry date"), { target: { value: localExpiry } });
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(dialog.getByRole("alert")).toHaveTextContent("already exists"));
    fireEvent.change(dialog.getByLabelText("Memory key"), { target: { value: "new" } });
    fireEvent.click(dialog.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const seconds = new Date(localExpiry).getTime() / 1000;
    expect(axios.post).toHaveBeenLastCalledWith("/api/memory/new", {
      create_only: true, value: { room: "Birch" }, lifecycle: "prunable", review_at: seconds, decay_at: seconds,
    });
  });
});

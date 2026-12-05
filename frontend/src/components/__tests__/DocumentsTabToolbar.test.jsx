import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
import DocumentsTab from "../DocumentsTab";

vi.mock("../MediaViewer", () => ({ default: () => null }));

describe("DocumentsTab toolbar", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    vi.spyOn(axios, "get").mockImplementation((url) => {
      if (url === "/api/knowledge/list") {
        return Promise.resolve({ data: {
          ids: ["a", "z"],
          metadatas: [
            { title: "Alpha note", source: "data/files/workspace/alpha.md", relative_path: "workspace/alpha.md" },
            { title: "Zebra note", source: "data/files/workspace/zebra.md", relative_path: "workspace/zebra.md", archived: true },
          ],
        } });
      }
      if (url === "/api/attachments") return Promise.resolve({ data: { attachments: [] } });
      if (url === "/api/knowledge/query") return Promise.resolve({ data: { matches: [] } });
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
  });

  const renderTab = () => render(<MemoryRouter><DocumentsTab /></MemoryRouter>);

  it("finds and opens a Float workspace file through the ordinary document controls", async () => {
    const indexedGet = axios.get.getMockImplementation();
    axios.get.mockImplementation((url, options) => {
      if (url !== "/api/documents/workspace") return indexedGet(url, options);
      return Promise.resolve({ data: options.params.path
        ? { text: "A narrow crop.", truncated: false }
        : { files: ["drafts/crop.md"], truncated: false } });
    });
    renderTab();
    const location = screen.getByLabelText("Location");
    expect(Array.from(location.options, (option) => option.text)).toEqual(["Document library", "Workspace folder"]);
    expect(location).toHaveValue("library");
    expect(axios.get).not.toHaveBeenCalledWith("/api/documents/workspace", expect.anything());
    expect(screen.queryByRole("button", { name: "crop.md" })).not.toBeInTheDocument();
    fireEvent.change(location, { target: { value: "workspace" } });
    expect(screen.queryByLabelText("Source")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "crop" } });
    fireEvent.click(await screen.findByRole("button", { name: "crop.md" }));
    expect(await screen.findByText("A narrow crop.")).toBeVisible();
    expect(screen.getByRole("heading", { name: "crop.md" })).toBeVisible();
    expect(axios.get).toHaveBeenCalledWith("/api/documents/workspace", { params: { path: "drafts/crop.md" } });
    expect(screen.queryByRole("button", { name: "delete" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /edit text/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.getByLabelText("Search documents")).toHaveValue("crop");
    expect(screen.getByText("workspace/drafts/crop.md")).toBeVisible();
  });

  it("uses recorded notes, uploads and downloads without guessing who wrote other files", async () => {
    const originalGet = axios.get.getMockImplementation();
    axios.get.mockImplementation((url, options) => url === "/api/knowledge/list"
      ? Promise.resolve({ data: {
        ids: ["note", "upload", "download", "unknown", "quick", "captured"],
        metadatas: [
          { title: "Travel plans", kind: "note" },
          { title: "Receipts", origin: "upload", relative_path: "workspace/receipts.txt" },
          { title: "Timetable", kind: "note", relative_path: "downloaded/timetable.txt" },
          { title: "Legacy file", relative_path: "workspace/legacy.md" },
          { title: "Trip idea", kind: "idea", origin: "quick_note" },
          { title: "Captured image", origin: "captured", relative_path: "uploads/image.png" },
        ],
      } }) : originalGet(url, options));
    renderTab();
    await screen.findByRole("button", { name: "Legacy file" });
    expect(screen.getByText("Top level")).toBeVisible();
    fireEvent.click(screen.getByText("Filters"));
    const sourcePicker = screen.getByLabelText("Source");
    expect(Array.from(sourcePicker.options, (option) => option.text)).toEqual(["All sources", "Notes", "Uploads", "Downloads"]);
    for (const [source, titles] of [
      ["note", ["Travel plans", "Trip idea"]], ["upload", ["Receipts"]], ["download", ["Timetable"]],
    ]) {
      fireEvent.change(sourcePicker, { target: { value: source } });
      expect(screen.getByLabelText("Location")).toHaveValue("library");
      expect(Array.from(document.querySelectorAll(".documents-doc-title"), (row) => row.textContent).sort()).toEqual(titles.sort());
    }
  });

  it("keeps the active settings visible and applies search, archive, and sort with Filters closed", async () => {
    renderTab();
    await screen.findByRole("button", { name: /Alpha note/ });
    const filters = screen.getByText("Filters").closest("details");
    expect(filters).not.toHaveAttribute("open");
    expect(screen.getByLabelText("Search documents")).toBeVisible();

    fireEvent.click(screen.getByText("Filters"));
    fireEvent.change(screen.getByLabelText("Layout"), { target: { value: "list" } });
    fireEvent.change(screen.getByLabelText("Sort documents"), { target: { value: "title:desc" } });
    fireEvent.click(screen.getByLabelText("Archived documents"));
    fireEvent.click(screen.getByText("Filters"));

    expect(filters).not.toHaveAttribute("open");
    expect(filters.querySelector("summary")).toHaveTextContent("Title, Z to A · Archived documents");
    const rows = within(screen.getByRole("table")).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("Zebra note");
    expect(rows[2]).toHaveTextContent("Alpha note");

    fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "Alpha" } });
    expect(screen.queryByText("Zebra note")).not.toBeInTheDocument();
    expect(screen.getByText("Alpha note")).toBeVisible();

    fireEvent.click(screen.getByText("Filters"));
    expect(screen.getByLabelText("Archived documents")).toBeChecked();
    expect(screen.getByLabelText("Sort documents")).toHaveValue("title:desc");
  });

  it("preserves image retrieval parameters behind clearly labelled search controls", async () => {
    renderTab();
    fireEvent.click(screen.getByText("Filters"));
    fireEvent.change(screen.getByLabelText("Search method"), { target: { value: "semantic" } });
    fireEvent.change(screen.getByLabelText("Search content"), { target: { value: "clip" } });
    fireEvent.click(screen.getByText("Filters"));
    fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "sunset over water" } });

    await waitFor(() => expect(axios.get).toHaveBeenCalledWith("/api/knowledge/query", {
      params: { q: "sunset over water", k: 8, mode: "clip" },
    }));
    expect(screen.getByText("Filters").closest("summary")).toHaveTextContent("Meaning and images · Images");
  });

  it("opens the chosen add flow and dismisses the menu with Escape or an outside press", async () => {
    renderTab();
    const add = screen.getByText("Add").closest("summary");
    const openAdd = () => {
      fireEvent.click(add);
      // Native toggle is dispatched after the browser applies the open state.
      fireEvent(add.closest("details"), new Event("toggle"));
    };
    openAdd();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(add.closest("details")).not.toHaveAttribute("open"));
    expect(add).toHaveFocus();

    openAdd();
    fireEvent.pointerDown(screen.getByLabelText("Search documents"));
    await waitFor(() => expect(add.closest("details")).not.toHaveAttribute("open"));

    openAdd();
    fireEvent.click(screen.getByRole("button", { name: /Quick note/ }));
    expect(screen.getByRole("heading", { name: "Quick note" })).toBeVisible();
    expect(add.closest("details")).not.toHaveAttribute("open");
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    const post = vi.spyOn(axios, "post").mockResolvedValue({ data: { id: "idea" } });
    fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "idea" } });
    fireEvent.change(screen.getByLabelText("Content"), { target: { value: "Take the early train" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/api/knowledge/text", expect.objectContaining({
      kind: "idea", metadata: { origin: "quick_note" },
    })));
  });
});

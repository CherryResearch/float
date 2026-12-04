import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import "@testing-library/jest-dom";
import axios from "axios";

vi.mock("../FilterBar", () => ({
  default: ({ children, onSearch, searchPlaceholder, searchValue }) => (
    <div>
      <input
        aria-label="Search documents"
        placeholder={searchPlaceholder}
        value={searchValue}
        onChange={(event) => onSearch(event.target.value)}
      />
      {children}
    </div>
  ),
}));

vi.mock("../MediaViewer", () => ({
  default: () => <div data-testid="media-viewer" />,
}));

import DocumentsTab from "../DocumentsTab";

describe("DocumentsTab CSV editing", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  async function openTabularDocument(text, filename = "metrics.csv") {
    vi.spyOn(axios, "get").mockImplementation((url) => {
      if (url === "/api/knowledge/list") {
        return Promise.resolve({
          data: {
            ids: ["doc-csv"],
            metadatas: [
              {
                source: `data/files/workspace/${filename}`,
                relative_path: `workspace/${filename}`,
                filename,
                kind: "document",
              },
            ],
          },
        });
      }
      if (url === "/api/attachments") {
        return Promise.resolve({ data: { attachments: [] } });
      }
      if (url === "/api/knowledge/doc-csv") {
        return Promise.resolve({
          data: {
            documents: [text],
          },
        });
      }
      return Promise.reject(new Error(`Unexpected GET ${url}`));
    });
    vi.spyOn(axios, "put").mockResolvedValue({ data: { status: "saved" } });

    render(
      <MemoryRouter>
        <DocumentsTab />
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: (name) => name.includes(filename) }));

    expect(await screen.findByText("Tabular document")).toBeInTheDocument();
  }

  async function openCsvEditor(text) {
    await openTabularDocument(text);
    fireEvent.click(screen.getByRole("button", { name: /edit csv/i }));
  }

  it.each(["tsv", "tab"])("preserves tabs in a .%s file with comma-rich fields", async (extension) => {
    const text = "name\tnotes, tags, labels, codes\nalpha\tone, two, three, four";
    await openTabularDocument(text, `metrics.${extension}`);
    expect(await screen.findByText(/tab-delimited.*2 columns/i)).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "one, two, three, four" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /edit csv/i }));
    fireEvent.change(screen.getByDisplayValue("alpha"), { target: { value: "beta" } });
    fireEvent.click(screen.getByRole("button", { name: /save csv/i }));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith("/api/knowledge/doc-csv", {
      text: "name\tnotes, tags, labels, codes\nbeta\tone, two, three, four",
    }));
  });

  it("keeps the chosen header mode when a cell is edited", async () => {
    await openCsvEditor("name,score\nalpha,1");
    const headerToggle = screen.getByRole("checkbox", { name: /first row is header/i });
    fireEvent.click(headerToggle);
    fireEvent.change(screen.getByDisplayValue("alpha"), { target: { value: "beta" } });
    expect(headerToggle).not.toBeChecked();
    expect(screen.getByRole("columnheader", { name: "column 1" })).toBeInTheDocument();
  });

  it("supports in-app CSV table editing and persists the updated raw text", async () => {
    await openCsvEditor("name,score\nalpha,1");

    const editorGroup = screen.getByRole("group", { name: /csv editor mode/i });
    expect(within(editorGroup).getByRole("button", { name: /table/i })).toBeInTheDocument();

    fireEvent.change(screen.getByDisplayValue("1"), {
      target: { value: "2" },
    });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /save csv/i }));
    });

    await waitFor(() => {
      expect(axios.put).toHaveBeenCalledWith("/api/knowledge/doc-csv", {
        text: "name,score\nalpha,2",
      });
    });
  });

  it("keeps newly added and cleared rows in a one-column CSV", async () => {
    await openCsvEditor("name\nalpha");

    fireEvent.click(screen.getByRole("button", { name: /add row/i }));
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("textbox")).toHaveLength(3);
    fireEvent.change(within(table).getByDisplayValue("alpha"), { target: { value: "" } });
    expect(within(table).getAllByRole("textbox")).toHaveLength(3);

    fireEvent.click(screen.getByRole("button", { name: /save csv/i }));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith("/api/knowledge/doc-csv", {
      text: 'name\n""\n""',
    }));
  });
});

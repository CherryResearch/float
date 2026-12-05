import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
import SoulSettings from "../SoulSettings";

const empty = { enabled: true, use_in_chat: true, local_only: false, text: "", revision: 0, revisions: [] };
const notes = () => screen.getByLabelText("Float’s self notes (soul.md)");
const useInChat = () => screen.getByLabelText("Include a short excerpt in my chats");
const authorshipLabel = "Let Float write and revise its self notes";
const save = () => screen.getByRole("button", { name: "Save changes" });
function openEditor() {
  render(<SoulSettings />);
  expect(axios.get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Self", { exact: true }));
}

afterEach(() => vi.restoreAllMocks());

it.each([
  ["chat excerpts", "use_in_chat"],
  ["self-authorship", "enabled"],
])("shows both defaults and lets the owner turn off %s independently", async (_, field) => {
  vi.spyOn(axios, "get").mockResolvedValue({ data: empty });
  const changed = { ...empty, [field]: false, revision: 1 };
  const patch = vi.spyOn(axios, "patch").mockResolvedValue({ data: changed });
  openEditor();
  const author = await screen.findByLabelText(authorshipLabel);
  expect(notes()).toHaveValue("");
  expect(author).toBeChecked();
  expect(useInChat()).toBeChecked();
  expect(screen.getByLabelText("Use only with local models")).not.toBeChecked();
  expect(useInChat()).toHaveAccessibleDescription(/local or hosted chat model can receive up to 600 characters/);
  fireEvent.click(field === "enabled" ? author : useInChat());
  fireEvent.click(save());
  await screen.findByText("Saved.");
  expect(patch).toHaveBeenCalledWith("/api/soul", { expected_revision: 0, [field]: false });
  expect(author.checked).toBe(changed.enabled);
  expect(useInChat().checked).toBe(changed.use_in_chat);
});

it("retains a saved local-only preference when chat excerpts are turned back on", async () => {
  const prior = { ...empty, use_in_chat: false, local_only: true, revision: 4 };
  vi.spyOn(axios, "get").mockResolvedValue({ data: prior });
  const patch = vi.spyOn(axios, "patch").mockResolvedValue({ data: { ...prior, use_in_chat: true, revision: 5 } });
  openEditor();
  await screen.findByLabelText(authorshipLabel);
  expect(screen.queryByLabelText("Use only with local models")).not.toBeInTheDocument();
  fireEvent.click(useInChat());
  expect(screen.getByLabelText("Use only with local models")).toBeChecked();
  expect(screen.getByLabelText("Use only with local models")).toHaveAccessibleDescription(/stays on local models/);
  expect(useInChat()).toHaveAccessibleDescription(/local chat model can receive up to 600 characters/);
  fireEvent.click(save());
  await screen.findByText("Saved.");
  expect(patch).toHaveBeenCalledWith("/api/soul", { expected_revision: 4, use_in_chat: true });
});

it("restricts excerpts to local models without changing the writing preference", async () => {
  vi.spyOn(axios, "get").mockResolvedValue({ data: empty });
  const patch = vi.spyOn(axios, "patch").mockResolvedValue({ data: { ...empty, local_only: true, revision: 1 } });
  openEditor();
  fireEvent.click(await screen.findByLabelText("Use only with local models"));
  fireEvent.click(save());
  await screen.findByText("Saved.");
  expect(patch).toHaveBeenCalledWith("/api/soul", { expected_revision: 0, local_only: true });
  expect(useInChat()).toBeChecked();
  expect(screen.getByLabelText(authorshipLabel)).toBeChecked();
});

it("keeps the owner's draft after a conflict and shows the latest text before retry", async () => {
  const newer = { ...empty, enabled: true, revision: 2, text: "Float's new thought" };
  vi.spyOn(axios, "get")
    .mockResolvedValueOnce({ data: { ...empty, enabled: false, revision: 1, text: "Original" } })
    .mockResolvedValueOnce({ data: newer });
  const patch = vi.spyOn(axios, "patch")
    .mockRejectedValueOnce({ response: { status: 409 } })
    .mockResolvedValueOnce({ data: { ...newer, revision: 3, text: "My draft" } });
  openEditor();
  await screen.findByDisplayValue("Original");
  fireEvent.change(notes(), { target: { value: "My draft" } });
  fireEvent.click(save());
  fireEvent.click(await screen.findByRole("button", { name: "Load latest version" }));
  await screen.findByDisplayValue("Float's new thought");
  expect(notes()).toHaveValue("My draft");
  expect(screen.getByLabelText(authorshipLabel)).toBeChecked();
  fireEvent.click(save());
  await screen.findByText("Saved.");
  expect(patch).toHaveBeenLastCalledWith("/api/soul", { expected_revision: 2, text: "My draft" });
});

it("previews a historical version and protects pending edits before restoring its text", async () => {
  const head = {
    ...empty, text: "Current", revision: 2,
    revisions: [{ revision: 1, author: "float", created_at: "2026-11-27T04:00:00Z", source: "chat-7" }],
  };
  const get = vi.spyOn(axios, "get").mockImplementation(async (url) => ({
    data: url === "/api/soul" ? head : { text: "Original" },
  }));
  const patch = vi.spyOn(axios, "patch").mockResolvedValue({ data: { ...head, revision: 3, text: "Original" } });
  openEditor();
  await screen.findByDisplayValue("Current");
  fireEvent.click(screen.getByText("Version history"));
  fireEvent.change(screen.getByLabelText("Saved version"), { target: { value: "1" } });
  await screen.findByDisplayValue("Original");
  expect(get).toHaveBeenCalledWith("/api/soul/revisions/1", expect.anything());
  expect(screen.getByText("chat-7")).toBeVisible();
  const restore = screen.getByRole("button", { name: "Restore this text" });
  fireEvent.change(notes(), { target: { value: "Working copy" } });
  expect(restore).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Discard edits" }));
  fireEvent.click(restore);
  await screen.findByText("Saved.");
  expect(patch).toHaveBeenCalledWith("/api/soul", { expected_revision: 2, restore_revision: 1 });
  expect(notes()).toHaveValue("Original");
  expect(restore).toBeDisabled();
});

it("counts Unicode code points against the note limit", async () => {
  vi.spyOn(axios, "get").mockResolvedValue({ data: empty });
  openEditor();
  await screen.findByLabelText("Float’s self notes (soul.md)");
  const text = "🌿".repeat(4000);
  fireEvent.change(notes(), { target: { value: text } });
  expect(save()).toBeEnabled();
  fireEvent.change(notes(), { target: { value: text + "!" } });
  expect(save()).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("4,000");
});

it("shows the host-device message when the owner route denies access", async () => {
  vi.spyOn(axios, "get").mockRejectedValue({ response: { status: 403 } });
  openEditor();
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("host device"));
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
});

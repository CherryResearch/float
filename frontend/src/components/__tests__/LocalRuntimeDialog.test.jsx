import React, { useState } from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom";
import axios from "axios";
import LocalRuntimeDialog from "../LocalRuntimeDialog";

vi.mock("axios");

const gib = 1024 ** 3;
const snapshot = {
  provider: "maya", supported: true, reachable: true,
  model: "inkling-2-mini", model_label: "Inkling 2 Mini", loaded: true,
  context_length: 32768, context: { min: 4096, max: 262144, reload: null },
  defaults: { temperature: 1, reasoning_effort: "high" },
  resources: { gpu: [{ used_bytes: 10 * gib, total_bytes: 16 * gib }], system: { used_bytes: 32 * gib, total_bytes: 64 * gib } },
  capabilities: { load_unload: true, context_length: true, sampling: false },
};

const Harness = ({ serverUrl = "http://127.0.0.1:18000/v1", initialState = {}, ...props }) => {
  const [state, setState] = useState({ backendMode: "server", transformerModel: "inkling-2-mini", thinkingMode: "auto", outputTokenMode: "auto", temperature: null, ...initialState });
  return <><LocalRuntimeDialog serverUrl={state.serverUrl ?? serverUrl} presetId={state.serverPresetId} state={state} setState={setState}
    fallback={<div>Generic runtime controls</div>} {...props} /><output data-testid="preferences">{JSON.stringify(state)}</output></>;
};

const openSettings = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Open runtime settings" }));
  return screen.findByRole("dialog", { name: "Float Runtime" });
};

describe("LocalRuntimeDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    axios.get.mockResolvedValue({ data: snapshot });
    axios.post.mockResolvedValue({ data: snapshot });
  });

  it("shows model, status and actual resources in a compact card before opening controls", async () => {
    render(<Harness />);
    const card = await screen.findByRole("region", { name: "Float Runtime" });
    expect(within(card).getByText("Inkling 2 Mini")).toBeVisible();
    expect(within(card).getByText("ready")).toBeVisible();
    expect(within(card).getByRole("meter", { name: "VRAM" })).toHaveAttribute("aria-valuetext", "10.0 / 16.0 GiB; 63% used");
    expect(within(card).getByRole("meter", { name: "System RAM" })).toHaveAttribute("aria-valuenow", "50");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    const dialog = await openSettings();
    expect(within(dialog).getByLabelText("Context tokens")).toHaveValue(32768);
    expect(within(dialog).getByLabelText("Temperature")).toHaveAttribute("placeholder", "Server default (1)");
  });

  it("offers generic settings for unsupported and remote endpoints without Maya controls", async () => {
    const view = render(<Harness serverUrl="https://example.com/v1" />);
    expect(axios.get).not.toHaveBeenCalled();
    const dialog = await openSettings();
    expect(within(dialog).getByText("Generic runtime controls")).toBeVisible();
    expect(within(dialog).queryByRole("button", { name: "Unload model" })).not.toBeInTheDocument();
    expect(within(dialog).queryByLabelText("Context tokens")).not.toBeInTheDocument();
    axios.get.mockResolvedValue({ data: { supported: false, reachable: true } });
    view.rerender(<Harness serverUrl="http://localhost:9999/v1" />);
    await waitFor(() => expect(axios.get).toHaveBeenCalled());
    expect(within(dialog).getByText("Generic runtime controls")).toBeVisible();
    expect(within(dialog).getByLabelText("Engine or endpoint")).toBeEnabled();
  });

  it("updates Float request preferences without changing Maya shared defaults", async () => {
    render(<Harness />);
    const dialog = await openSettings();
    fireEvent.change(within(dialog).getByLabelText("Temperature"), { target: { value: "0.5" } });
    fireEvent.change(within(dialog).getByLabelText("Thinking"), { target: { value: "low" } });
    fireEvent.change(within(dialog).getByLabelText("Response limit"), { target: { value: "4096" } });
    expect(JSON.parse(screen.getByTestId("preferences").textContent)).toMatchObject({ temperature: 0.5, thinkingMode: "low", outputTokenMode: "4096" });
    fireEvent.change(within(dialog).getByLabelText("Temperature"), { target: { value: "" } });
    expect(JSON.parse(screen.getByTestId("preferences").textContent).temperature).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it("requires explicit confirmation before a shared context reload", async () => {
    render(<Harness />);
    const dialog = await openSettings();
    fireEvent.change(within(dialog).getByLabelText("Context tokens"), { target: { value: "16384" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Apply context" }));
    expect(axios.post).not.toHaveBeenCalled();
    const confirmation = screen.getByRole("alertdialog", { name: "Confirm shared runtime change" });
    expect(confirmation).toHaveTextContent("every app connected");
    fireEvent.click(within(confirmation).getByRole("button", { name: "Confirm reload" }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith("/api/llm/maya/context", { server_url: "http://127.0.0.1:18000/v1", model: "inkling-2-mini", context_length: 16384 }, { timeout: 250000 }));
  });

  it("keeps unload cancellable and reports missing telemetry honestly", async () => {
    axios.get.mockResolvedValue({ data: { ...snapshot, resources: {} } });
    render(<Harness />);
    const dialog = await openSettings();
    expect(within(dialog).getAllByText("not reported")).toHaveLength(2);
    fireEvent.click(within(dialog).getByRole("button", { name: "Unload model" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(axios.post).not.toHaveBeenCalled();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("disables shared changes after a failed status refresh until retry succeeds", async () => {
    render(<Harness />);
    const dialog = await openSettings();
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Refresh status" })).toBeEnabled());
    axios.get.mockRejectedValueOnce(new Error("Connection lost"));
    fireEvent.click(within(dialog).getByRole("button", { name: "Refresh status" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Connection lost");
    expect(within(dialog).getByRole("button", { name: "Unload model" })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Refresh status" }));
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Unload model" })).toBeEnabled());
  });

  it("keeps the popup open with stale identity when Maya can no longer be verified", async () => {
    render(<Harness />);
    const dialog = await openSettings();
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Refresh status" })).toBeEnabled());
    axios.get.mockResolvedValueOnce({ data: { supported: false, reachable: false, last_error: "Maya is unavailable" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Refresh status" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Maya is unavailable");
    expect(dialog).toBeVisible();
    expect(within(dialog).getByText(/Last known values/)).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "Unload model" })).toBeDisabled();
  });

  it("closes on Escape and returns focus to the settings button", async () => {
    render(<Harness />);
    const trigger = await screen.findByRole("button", { name: "Open runtime settings" });
    trigger.focus();
    const dialog = await openSettings();
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(trigger).toHaveFocus();
  });

  it.each([[false, "stopped"], [null, "unknown"]])("distinguishes engine state %s from intentional unload", async (loaded, status) => {
    axios.get.mockResolvedValue({ data: { ...snapshot, loaded, status, last_error: "Model state needs attention", capabilities: { load_unload: false, context_length: false } } });
    render(<Harness />);
    const card = await screen.findByRole("region", { name: "Float Runtime" });
    expect(within(card).getByText(status)).toBeVisible();
    const dialog = await openSettings();
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Model state needs attention");
    expect(within(dialog).queryByRole("button", { name: "Load model" })).not.toBeInTheDocument();
  });

  it("resets endpoint-scoped action state after switching server", async () => {
    const view = render(<Harness />);
    const dialog = await openSettings();
    fireEvent.click(within(dialog).getByRole("button", { name: "Unload model" }));
    axios.post.mockReturnValue(new Promise(() => {}));
    fireEvent.click(screen.getByRole("button", { name: "Confirm unload" }));
    view.rerender(<Harness serverUrl="http://127.0.0.1:18001/v1" />);
    const nextDialog = screen.getByRole("dialog", { name: "Float Runtime" });
    await within(nextDialog).findByRole("button", { name: "Unload model" });
    expect(within(nextDialog).getByRole("button", { name: "Unload model" })).toBeEnabled();
  });

  it("does not submit out-of-range context or repeated clicks", async () => {
    render(<Harness />);
    const dialog = await openSettings();
    fireEvent.change(within(dialog).getByLabelText("Context tokens"), { target: { value: "500000" } });
    expect(within(dialog).getByRole("button", { name: "Apply context" })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Unload model" }));
    axios.post.mockReturnValue(new Promise(() => {}));
    const confirm = screen.getByRole("button", { name: "Confirm unload" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it("switches Maya to another endpoint and back with scoped models and persistent Float preferences", async () => {
    const presets = [
      { id: "maya", name: "Maya (Inkling)", provider: "maya", base_url: "http://127.0.0.1:18000/v1" },
      { id: "studio", name: "Studio", provider: "openai-compatible", base_url: "http://localhost:1234/v1" },
    ];
    axios.get.mockImplementation((_url, options) => Promise.resolve({ data: options.params.server_url === presets[0].base_url
      ? snapshot : { supported: false, reachable: true } }));
    const SwitchingHarness = () => {
      const [state, setState] = useState({ backendMode: "server", serverUrl: presets[0].base_url,
        serverPresetId: "maya", serverPresets: presets, transformerModel: "inkling-2-mini",
        temperature: null, thinkingMode: "auto", outputTokenMode: "auto" });
      const models = state.serverPresetId === "maya" ? ["inkling-2-mini"] : ["studio-chat", "studio-small"];
      return <><LocalRuntimeDialog state={state} setState={setState} serverUrl={state.serverUrl} presetId={state.serverPresetId}
        runtimeSnapshot={{ reachable: true, models, loaded_model: models[0] }} />
        <output data-testid="preferences">{JSON.stringify(state)}</output></>;
    };
    render(<SwitchingHarness />);
    const dialog = await openSettings();
    const state = () => JSON.parse(screen.getByTestId("preferences").textContent);
    fireEvent.change(within(dialog).getByLabelText("Temperature"), { target: { value: "0.4" } });
    fireEvent.change(within(dialog).getByLabelText("Thinking"), { target: { value: "low" } });
    fireEvent.change(within(dialog).getByLabelText("Response limit"), { target: { value: "8192" } });
    fireEvent.change(within(dialog).getByLabelText("Engine or endpoint"), { target: { value: "server:studio" } });
    await waitFor(() => expect(state()).toMatchObject({ serverPresetId: "studio", transformerModel: "" }));
    await waitFor(() => expect(within(dialog).queryByLabelText("Context tokens")).not.toBeInTheDocument());
    expect(within(dialog).queryByRole("option", { name: "inkling-2-mini" })).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Request model"), { target: { value: "studio-small" } });
    await waitFor(() => expect(state().transformerModel).toBe("studio-small"));
    expect(axios.post).toHaveBeenCalledWith("/api/settings", { transformer_model: "studio-small" });
    fireEvent.change(within(dialog).getByLabelText("Engine or endpoint"), { target: { value: "server:maya" } });
    await waitFor(() => expect(state()).toMatchObject({ serverPresetId: "maya", transformerModel: "" }));
    expect(await within(dialog).findByLabelText("Context tokens")).toHaveValue(32768);
    expect(within(dialog).queryByRole("option", { name: "studio-small" })).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Request model"), { target: { value: "inkling-2-mini" } });
    await waitFor(() => expect(state()).toMatchObject({ transformerModel: "inkling-2-mini", temperature: 0.4, thinkingMode: "low", outputTokenMode: "8192" }));
    expect(axios.post.mock.calls.every(([url]) => url === "/api/settings")).toBe(true);
  });

  it("retains the active endpoint when saving a switch fails", async () => {
    render(<Harness initialState={{ serverUrl: "http://127.0.0.1:18000/v1", serverPresetId: "maya", serverPresets: [
      { id: "maya", name: "Maya", provider: "maya", base_url: "http://127.0.0.1:18000/v1" },
      { id: "other", name: "Other", base_url: "http://localhost:8000/v1" },
    ] }} />);
    const dialog = await openSettings();
    axios.post.mockRejectedValueOnce(new Error("offline"));
    fireEvent.change(within(dialog).getByLabelText("Engine or endpoint"), { target: { value: "server:other" } });
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("previous selection is still active");
    expect(within(dialog).getByLabelText("Engine or endpoint")).toHaveValue("server:maya");
    expect(JSON.parse(screen.getByTestId("preferences").textContent).serverPresetId).toBe("maya");
  });

  it("deduplicates equivalent endpoints while retaining distinct credential profiles", async () => {
    render(<Harness initialState={{ serverPresetId: "custom-maya", serverPresets: [
      { id: "maya", name: "Maya built-in", provider: "maya", builtin: true, base_url: "http://127.0.0.1:18000/v1" },
      { id: "custom-maya", name: "My Maya", provider: "openai-compatible", base_url: "http://127.0.0.1:18000/v1/" },
      { id: "private-maya", name: "Credential profile", provider: "openai-compatible", base_url: "http://127.0.0.1:18000/v1", api_key_env: "CUSTOM_KEY" },
      { id: "key-a", name: "Saved key A", base_url: "http://localhost:9000/v1", api_key_set: true },
      { id: "key-b", name: "Saved key B", base_url: "http://localhost:9000/v1", api_key_set: true },
    ] }} />);
    const dialog = await openSettings();
    expect(within(dialog).getByRole("option", { name: "My Maya" })).toBeInTheDocument();
    expect(within(dialog).queryByRole("option", { name: "Maya built-in" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("option", { name: "Credential profile" })).toBeInTheDocument();
    expect(within(dialog).getByRole("option", { name: "Saved key A" })).toBeInTheDocument();
    expect(within(dialog).getByRole("option", { name: "Saved key B" })).toBeInTheDocument();
  });

  it("shows cloud and direct local settings without probing or exposing Maya management", async () => {
    render(<Harness initialState={{ backendMode: "api", apiModel: "cloud-model", apiModels: ["cloud-model"] }} />);
    const dialog = await openSettings();
    expect(axios.get).not.toHaveBeenCalled();
    expect(within(dialog).queryByLabelText("Temperature")).not.toBeInTheDocument();
    expect(within(dialog).getByLabelText("Request model")).toHaveValue("cloud-model");
    fireEvent.change(within(dialog).getByLabelText("Engine or endpoint"), { target: { value: "local:direct" } });
    await waitFor(() => expect(within(dialog).getByLabelText("Engine or endpoint")).toHaveValue("local:direct"));
    expect(JSON.parse(screen.getByTestId("preferences").textContent).backendMode).toBe("api");
    expect(axios.post).not.toHaveBeenCalled();
    expect(within(dialog).getByLabelText("Request model")).toHaveValue("");
    expect(within(dialog).queryByRole("button", { name: "Unload model" })).not.toBeInTheDocument();
    expect(axios.get).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByLabelText("Custom model ID"), { target: { value: "my-local-model" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Use model ID", hidden: true }));
    await waitFor(() => expect(JSON.parse(screen.getByTestId("preferences").textContent)).toMatchObject({ backendMode: "local", localModel: "my-local-model", transformerModel: "my-local-model" }));
    expect(axios.post).toHaveBeenCalledWith("/api/settings", { mode: "local", transformer_model: "my-local-model" });
  });

  it("uses labeled Float host RAM for a local endpoint with missing engine telemetry", async () => {
    axios.get.mockResolvedValue({ data: { ...snapshot, resources: { gpu: snapshot.resources.gpu } } });
    render(<Harness hostMemory={{ system: { total_bytes: 64 * gib, available_bytes: 24 * gib } }} />);
    const card = screen.getByRole("region", { name: "Float Runtime" });
    const meter = await within(card).findByRole("meter", { name: "Float host RAM" });
    expect(meter).toHaveAttribute("aria-valuetext", "40.0 / 64.0 GiB; 63% used");
    const dialog = await openSettings();
    expect(within(dialog).getByRole("meter", { name: "Float host RAM" })).toBeVisible();
    expect(within(dialog).getByText(/Host RAM is measured on the computer running Float/)).toBeVisible();
  });

  it("does not show Float host memory as a remote server's RAM", async () => {
    render(<Harness serverUrl="https://remote.example/v1" hostMemory={{ system: { total_bytes: 64 * gib, used_bytes: 40 * gib } }}
      runtimeSnapshot={{ reachable: true, models: ["remote-chat"] }} />);
    const card = screen.getByRole("region", { name: "Float Runtime" });
    expect(within(card).getByText("Server RAM")).toBeVisible();
    expect(within(card).queryByRole("meter")).not.toBeInTheDocument();
    expect(within(card).queryByText("Float host RAM")).not.toBeInTheDocument();
    expect(within(card).queryByText("40.0 / 64.0 GiB")).not.toBeInTheDocument();
    const dialog = await openSettings();
    expect(within(dialog).queryByRole("meter")).not.toBeInTheDocument();
  });

  it("shows actual remote resource totals when that endpoint reports them", () => {
    render(<Harness serverUrl="https://remote.example/v1" hostMemory={{ system: { total_bytes: 64 * gib, used_bytes: 40 * gib } }}
      runtimeSnapshot={{ reachable: true, models: ["remote-chat"], resources: { system: { total_bytes: 128 * gib, used_bytes: 32 * gib } } }} />);
    const card = screen.getByRole("region", { name: "Float Runtime" });
    expect(within(card).getByRole("meter", { name: "Server RAM" })).toHaveAttribute("aria-valuetext", "32.0 / 128.0 GiB; 25% used");
    expect(within(card).queryByText("Float host RAM")).not.toBeInTheDocument();
  });
});

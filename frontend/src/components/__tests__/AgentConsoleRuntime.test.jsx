import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom";
import axios from "axios";

vi.mock("axios");
vi.mock("../../main", () => ({ GlobalContext: React.createContext({}) }));
import { GlobalContext } from "../../main";
import AgentConsole from "../AgentConsole";

const renderConsole = (initialState) => {
  const Harness = () => {
    const [state, setState] = React.useState({ backendMode: "api", apiModel: "cloud-chat", apiStatus: "online", ...initialState });
    return <MemoryRouter><GlobalContext.Provider value={{ state, setState }}>
      <AgentConsole backendReady collapsed={false} agents={[]} />
      <output data-testid="state">{JSON.stringify(state)}</output>
    </GlobalContext.Provider></MemoryRouter>;
  };
  return render(<Harness />);
};

describe("Float Runtime card integration", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    axios.post.mockResolvedValue({ data: {} });
    axios.get.mockResolvedValue({ data: {} });
  });

  it("keeps the cloud card compact and places existing runtime details in the settings popup", async () => {
    renderConsole({});
    const card = screen.getByRole("region", { name: "Float Runtime" });
    expect(within(card).getByText("cloud-chat")).toBeVisible();
    expect(within(card).getByText("Cloud API")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Expand runtime details" })).not.toBeInTheDocument();
    fireEvent.click(within(card).getByRole("button", { name: "Open runtime settings" }));
    const dialog = await screen.findByRole("dialog", { name: "Float Runtime" });
    expect(within(dialog).getByLabelText("Engine or endpoint")).toHaveValue("api");
    fireEvent.click(within(dialog).getByRole("button", { name: "Expand runtime details" }));
    expect(within(dialog).getByText("Context budget")).toBeVisible();
    expect(axios.get.mock.calls.some(([url]) => url === "/api/llm/maya/status")).toBe(false);
  });

  it("retains provider inventory and respects unavailable management capabilities inside the popup", async () => {
    const provider = { provider: "lmstudio", installed: true, server_running: true, model_loaded: true,
      loaded_model: "studio-chat", effective_model_id: "studio-chat", base_url: "http://localhost:1234/v1",
      capabilities: { start_stop: false, load_unload: false, context_length: false, logs_stream: false },
    };
    axios.get.mockImplementation((url) => Promise.resolve({ data:
      url === "/api/llm/provider/models" || url === "/api/llm/provider/status" ? { models: ["studio-chat", "studio-small"], runtime: provider }
        : url === "/api/llm/local-status" ? { runtime: { ...provider, mode: "local" } }
          : url === "/api/agents/resources" ? { resources: [], host_memory: { system: { used_bytes: 8 * 1024 ** 3, total_bytes: 32 * 1024 ** 3 } } } : {},
    }));
    renderConsole({ backendMode: "local", localModel: "lmstudio", transformerModel: "" });
    const card = screen.getByRole("region", { name: "Float Runtime" });
    expect(await within(card).findByText("studio-chat")).toBeVisible();
    expect(await within(card).findByRole("meter", { name: "Float host RAM" })).toHaveAttribute("aria-valuenow", "25");
    expect(screen.queryByTitle("Provider target model")).not.toBeInTheDocument();
    fireEvent.click(within(card).getByRole("button", { name: "Open runtime settings" }));
    const dialog = await screen.findByRole("dialog", { name: "Float Runtime" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Expand runtime details" }));
    const models = within(dialog).getByTitle("Provider target model");
    expect(models).toHaveValue("studio-chat");
    for (const name of ["start", "stop", "load", "unload"]) expect(within(dialog).queryByRole("button", { name })).not.toBeInTheDocument();
    expect(within(dialog).queryByTitle("Optional context length for load requests")).not.toBeInTheDocument();
    fireEvent.change(models, { target: { value: "studio-small" } });
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith("/api/settings", { local_provider_preferred_model: "studio-small" }));
    expect(axios.post.mock.calls.every(([url]) => url === "/api/settings")).toBe(true);
  });
});

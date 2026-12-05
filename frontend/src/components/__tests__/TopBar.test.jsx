import React from "react";
import { vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import "@testing-library/jest-dom";

const axiosMocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}));

vi.mock("axios", () => ({
  default: axiosMocks,
}));

vi.mock("../../main", () => {
  const React = require("react");
  return {
    GlobalContext: React.createContext({
      state: {},
      setState: () => {},
    }),
  };
});

import { GlobalContext } from "../../main";
import TopBar from "../TopBar";
import { resolveRequestModelForMode } from "../../utils/modelUtils";

const originalFetch = global.fetch;

const baseState = {
  backendMode: "local",
  apiStatus: "online",
  apiProviderStatus: "online",
  approvalLevel: "all",
  apiModel: "gpt-5",
  localModel: "lmstudio",
  transformerModel: "gpt-oss-20b",
  sessionName: "Test Session",
  theme: "dark",
  wsStatus: "online",
  wsLastEventAt: null,
  wsLastError: "",
  wsLastErrorAt: null,
  apiModels: [],
  devices: [],
  defaultDevice: null,
  inferenceDevice: null,
  registeredLocalModels: [],
  serverUrl: "",
};

const renderTopBar = (stateOverrides = {}) => {
  const setState = vi.fn();
  const state = { ...baseState, ...stateOverrides };
  render(
    <MemoryRouter>
      <GlobalContext.Provider value={{ state, setState }}>
        <TopBar />
      </GlobalContext.Provider>
    </MemoryRouter>,
  );
  return { setState, state };
};

const profiles = [
  { id: "tinker", name: "Tinker / Inkling", provider: "tinker", base_url: "https://tinker.example/v1", api_key_env: "TINKER_API_KEY", api_key_set: true },
  { id: "lm-studio-local", name: "LM Studio", provider: "lmstudio", base_url: "http://127.0.0.1:1234/v1" },
];

const renderStatefulTopBar = (overrides = {}) => {
  let current;
  function Harness() {
    const [state, setState] = React.useState({ ...baseState, backendMode: "api", serverPresets: profiles,
      devices: [{ id: "cpu" }], defaultDevice: { id: "cpu" }, ...overrides });
    current = state;
    return <GlobalContext.Provider value={{ state, setState }}><TopBar /></GlobalContext.Provider>;
  }
  render(<MemoryRouter><Harness /></MemoryRouter>);
  return () => current;
};

describe("TopBar local runtime entries", () => {
  beforeEach(() => {
    axiosMocks.get.mockReset();
    axiosMocks.post.mockReset();
    global.fetch = vi.fn();
    axiosMocks.get.mockImplementation((url) => {
      if (url === "/api/settings") {
        return Promise.resolve({ data: { devices: [], default_device: null } });
      }
      if (url === "/api/models/registered") {
        return Promise.resolve({ data: { models: [] } });
      }
      if (url === "/api/transformers/models") {
        return Promise.resolve({ data: { models: ["gemma-4-26B-A4B-it"] } });
      }
      if (url === "/api/llm/server/models") {
        return Promise.resolve({
          data: {
            models: ["gpt-oss-20b"],
            loaded_model: "gpt-oss-20b",
            reachable: true,
          },
        });
      }
      if (url === "/api/llm/provider/models") {
        return Promise.resolve({
          data: {
            models: ["gpt-oss-20b"],
            runtime: {
              installed: true,
              server_running: true,
              model_loaded: false,
              preferred_model: "gpt-oss-20b",
            },
          },
        });
      }
      if (url === "/api/llm/provider/status") {
        return Promise.resolve({
          data: {
            runtime: {
              installed: true,
              server_running: true,
              model_loaded: false,
              preferred_model: "gpt-oss-20b",
            },
          },
        });
      }
      if (typeof url === "string" && url.startsWith("/api/models/verify/")) {
        return Promise.resolve({ data: { exists: false, verified: false } });
      }
      return Promise.resolve({ data: {} });
    });
    if (typeof window.matchMedia !== "function") {
      window.matchMedia = vi.fn().mockReturnValue({
        matches: false,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
      });
    }
  });

  afterEach(() => {
    vi.useRealTimers();
    if (originalFetch) {
      global.fetch = originalFetch;
    } else {
      delete global.fetch;
    }
  });

  it("moves the wider server runtime selector into the menu on a narrow desktop rail", async () => {
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1004);
    try {
      renderTopBar({ backendMode: "server", serverUrl: "http://127.0.0.1:1234" });
      const toggle = screen.getByRole("button", { name: "Toggle inference controls" });
      expect(toggle).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(toggle);
      expect(await screen.findByRole("combobox", { name: "Backend mode" })).toBeVisible();
      expect(screen.getByRole("combobox", { name: "Model" })).toBeVisible();
    } finally {
      width.mockRestore();
    }
  });

  it("keeps model feedback visible when it moves desktop controls into the menu", async () => {
    const width = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1114);
    try {
      renderTopBar({ backendMode: "server", serverUrl: "http://127.0.0.1:1234", transformerModel: "missing-model" });
      expect(await screen.findByRole("status", { name: /Requested model missing-model is not reported/ })).toBeVisible();
      expect(screen.getByRole("button", { name: "Toggle inference controls" })).toHaveAttribute("aria-expanded", "true");
    } finally {
      width.mockRestore();
    }
  });

  it("switches directly between API, TML, and LM Studio without carrying a server model", async () => {
    axiosMocks.post.mockResolvedValue({ data: { status: "success" } });
    const originalGet = axiosMocks.get.getMockImplementation();
    axiosMocks.get.mockImplementation((url, config) => url === "/api/llm/server/models"
      ? Promise.resolve({ data: { models: [config.params.preset_id === "tinker" ? "inkling-model" : "studio-model"],
        loaded_model: config.params.preset_id === "tinker" ? "inkling-model" : "studio-model", reachable: true } })
      : originalGet(url, config));
    const current = renderStatefulTopBar({ transformerModel: "stale-model" });
    const runtime = screen.getByRole("combobox", { name: "Backend mode" });
    expect(screen.getByRole("option", { name: "API" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /TML.*Tinker/ })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "LM Studio" })).toBeInTheDocument();
    fireEvent.change(runtime, { target: { value: "server:tinker" } });
    await waitFor(() => expect(current().serverPresetId).toBe("tinker"));
    expect(axiosMocks.post).toHaveBeenCalledWith("/api/settings", {
      mode: "server", server_url: profiles[0].base_url, server_preset_id: "tinker", transformer_model: "",
    });
    await waitFor(() => expect(current().transformerModel).toBe("inkling-model"));
    expect(resolveRequestModelForMode(current())).toBe("inkling-model");
    fireEvent.change(screen.getByRole("combobox", { name: "Model" }), { target: { value: "inkling-model" } });
    await waitFor(() => expect(current().transformerModel).toBe("inkling-model"));
    fireEvent.change(runtime, { target: { value: "server:lm-studio-local" } });
    await waitFor(() => expect(current().transformerModel).toBe("studio-model"));
    expect(current().serverPresetId).toBe("lm-studio-local");
    expect(screen.queryByLabelText("Server/LAN URL")).toBeNull();
    fireEvent.change(runtime, { target: { value: "api" } });
    await waitFor(() => expect(current().backendMode).toBe("api"));
    expect(current().apiModel).toBe("gpt-5");
    expect(JSON.stringify(axiosMocks.post.mock.calls)).not.toContain("api_key");
  });

  it("keeps the confirmed runtime when saving a switch fails and exposes the failure", async () => {
    axiosMocks.post.mockRejectedValue(new Error("offline"));
    const current = renderStatefulTopBar();
    fireEvent.change(screen.getByRole("combobox", { name: "Backend mode" }), { target: { value: "server:tinker" } });
    expect(screen.getByRole("combobox", { name: "Backend mode" })).toBeDisabled();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not confirm the runtime switch");
    expect(current().backendMode).toBe("api");
    expect(current().transformerModel).toBe(baseState.transformerModel);
    expect(screen.getByRole("combobox", { name: "Backend mode" })).toHaveValue("api");
    expect(screen.getByRole("combobox", { name: "Backend mode" })).not.toBeDisabled();
  });

  it("opens custom endpoint editing from an active preset and clears its profile identity", async () => {
    axiosMocks.post.mockResolvedValue({ data: { status: "success" } });
    const current = renderStatefulTopBar({ backendMode: "server", serverPresetId: "tinker", serverUrl: profiles[0].base_url });
    fireEvent.change(screen.getByRole("combobox", { name: "Backend mode" }), { target: { value: "server" } });
    expect(await screen.findByLabelText("Server/LAN URL")).toHaveValue(profiles[0].base_url);
    expect(current().serverPresetId).toBe("");
    const input = screen.getByLabelText("Server/LAN URL");
    fireEvent.change(input, { target: { value: "http://custom.example/v1" } });
    fireEvent.blur(input);
    await waitFor(() => expect(current().serverUrl).toBe("http://custom.example/v1"));
    expect(screen.getByRole("combobox", { name: "Backend mode" })).toHaveValue("server");
  });

  it("reports failure to save a confirmed default instead of pretending a concrete model was selected", async () => {
    axiosMocks.post.mockRejectedValue(new Error("offline"));
    const current = renderStatefulTopBar({ backendMode: "server", serverPresetId: "lm-studio-local",
      serverUrl: profiles[1].base_url, transformerModel: "" });
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not save the server's reported model");
    expect(current().transformerModel).toBe("");
    expect(axiosMocks.post.mock.calls.filter(([url]) => url === "/api/settings")).toHaveLength(1);
  });

  it("ignores an old endpoint inventory after switching profiles", async () => {
    let finishOld;
    axiosMocks.post.mockResolvedValue({ data: { status: "success" } });
    const originalGet = axiosMocks.get.getMockImplementation();
    axiosMocks.get.mockImplementation((url, config) => {
      if (url !== "/api/llm/server/models") return originalGet(url, config);
      if (config.params.preset_id === "tinker") return new Promise((resolve) => { finishOld = resolve; });
      return Promise.resolve({ data: { models: ["studio-model"], loaded_model: "studio-model", reachable: true } });
    });
    const current = renderStatefulTopBar({ backendMode: "server", serverUrl: profiles[0].base_url, serverPresetId: "tinker", transformerModel: "old-model" });
    await waitFor(() => expect(finishOld).toBeTypeOf("function"));
    fireEvent.change(screen.getByRole("combobox", { name: "Backend mode" }), { target: { value: "server:lm-studio-local" } });
    await waitFor(() => expect(current().serverLoadedModel).toBe("studio-model"));
    await act(async () => finishOld({ data: { models: ["obsolete-model"], loaded_model: "obsolete-model", reachable: true } }));
    expect(current().serverLoadedModel).toBe("studio-model");
    await waitFor(() => expect(current().transformerModel).toBe("studio-model"));
    expect(screen.queryByRole("option", { name: /obsolete-model/ })).toBeNull();
  });

  it("leaves an explicit model selected when the endpoint cannot report inventory", async () => {
    const originalGet = axiosMocks.get.getMockImplementation();
    axiosMocks.get.mockImplementation((url, config) => url === "/api/llm/server/models"
      ? Promise.resolve({ data: { models: [], reachable: true } }) : originalGet(url, config));
    const current = renderStatefulTopBar({ backendMode: "server", serverUrl: profiles[1].base_url,
      serverPresetId: profiles[1].id, transformerModel: "explicit-model" });
    await waitFor(() => expect(axiosMocks.get).toHaveBeenCalledWith("/api/llm/server/models", {
      params: { server_url: profiles[1].base_url, preset_id: profiles[1].id },
    }));
    expect(current().transformerModel).toBe("explicit-model");
    expect(screen.queryByRole("status", { name: /not reported by this endpoint/ })).toBeNull();
  });

  it("changes theme only when activated and names the destination theme", () => {
    vi.useFakeTimers();
    const { setState, state } = renderTopBar({ theme: "dark" });
    const themeButton = screen.getByRole("button", { name: "Switch to light theme" });

    expect(themeButton).toHaveAttribute("title", "Switch to light theme");
    fireEvent.mouseEnter(themeButton);
    act(() => {
      vi.advanceTimersByTime(1000);
    });

    const hasThemeChange = () =>
      setState.mock.calls.some(([updater]) => {
        const candidate = typeof updater === "function" ? updater(state) : updater;
        return candidate?.theme !== state.theme;
      });
    expect(hasThemeChange()).toBe(false);

    fireEvent.click(themeButton);
    expect(hasThemeChange()).toBe(true);
  });

  it.each([
    ["all", "Review all", "high", "High risk only"],
    ["high", "High risk only", "auto", "Full auto"],
    ["auto", "Full auto", "all", "Review all"],
  ])(
    "cycles the icon-only %s approval mode (%s)",
    (level, label, nextLevel, nextLabel) => {
      const { setState, state } = renderTopBar({ approvalLevel: level });
      const approvalButton = screen.getByRole("button", {
        name: `Approval mode: ${label}`,
      });

      expect(approvalButton).toHaveTextContent(/^$/);
      expect(approvalButton.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
      expect(approvalButton).toHaveAttribute(
        "title",
        `Approval mode: ${label}. Activate to switch to ${nextLabel}.`,
      );

      fireEvent.click(approvalButton);
      expect(
        setState.mock.calls.some(([updater]) => {
          const candidate = typeof updater === "function" ? updater(state) : updater;
          return candidate?.approvalLevel === nextLevel;
        }),
      ).toBe(true);
    },
  );

  it("shows local runtime markers in the local model select", async () => {
    renderTopBar({ localModel: "lmstudio" });

    expect((await screen.findAllByRole("combobox")).length).toBeGreaterThan(0);
    expect(screen.getByRole("option", { name: "local/lmstudio" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "local/ollama" })).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "local/openai-compatible" }),
    ).toBeInTheDocument();
  });

  it("clears carried-over history when starting a new chat session", async () => {
    const { setState } = renderTopBar({
      history: [{ role: "user", text: "stale question" }],
      conversation: [{ role: "user", text: "stale question" }],
      conversationTrimMeta: { truncated: true },
    });

    await act(async () => {
      fireEvent.doubleClick(screen.getByRole("tab", { name: "chat" }));
    });

    const previousState = {
      ...baseState,
      history: [{ role: "user", text: "stale question" }],
      conversation: [{ role: "user", text: "stale question" }],
      conversationTrimMeta: { truncated: true },
    };
    const nextState = setState.mock.calls
      .map(([updater]) =>
        typeof updater === "function" ? updater(previousState) : updater,
      )
      .find(
        (candidate) =>
          candidate &&
          Array.isArray(candidate.conversation) &&
          candidate.conversation.length === 0 &&
          Array.isArray(candidate.history) &&
          candidate.history.length === 0 &&
          /^sess-\d+$/.test(String(candidate.sessionId || "")),
      );
    expect(nextState).toBeTruthy();
    expect(nextState.conversation).toEqual([]);
    expect(nextState.history).toEqual([]);
    expect(nextState.sessionId).toMatch(/^sess-\d+$/);
  });

  it("checks provider runtime status endpoint when local runtime marker is selected", async () => {
    renderTopBar({ localModel: "lmstudio" });

    await waitFor(() => {
      expect(axiosMocks.get).toHaveBeenCalledWith("/api/llm/provider/models", {
        params: { provider: "lmstudio" },
      });
    });
  });

  it("polls provider snapshots so local status catches up after a model loads", async () => {
    let providerModelPolls = 0;
    let providerStatusPolls = 0;
    const intervalCallbacks = [];
    vi.spyOn(window, "setInterval").mockImplementation((callback, delay) => {
      if (delay === 60000) {
        intervalCallbacks.push(callback);
      }
      return 1;
    });
    vi.spyOn(window, "clearInterval").mockImplementation(() => {});
    axiosMocks.get.mockImplementation((url) => {
      if (url === "/api/settings") {
        return Promise.resolve({ data: { devices: [], default_device: null } });
      }
      if (url === "/api/models/registered") {
        return Promise.resolve({ data: { models: [] } });
      }
      if (url === "/api/transformers/models") {
        return Promise.resolve({ data: { models: ["gemma4:e4b"] } });
      }
      if (url === "/api/llm/provider/models") {
        providerModelPolls += 1;
        return Promise.resolve({
          data: {
            models: ["gemma4:e4b"],
            runtime: {
              installed: true,
              server_running: true,
              model_loaded: false,
              preferred_model: "gemma4:e4b",
            },
          },
        });
      }
      if (url === "/api/llm/provider/status") {
        providerStatusPolls += 1;
        return Promise.resolve({
          data: {
            runtime:
              providerStatusPolls < 1
                ? {
                    installed: true,
                    server_running: true,
                    model_loaded: false,
                    preferred_model: "gemma4:e4b",
                  }
                : {
                    installed: true,
                    server_running: true,
                    model_loaded: true,
                    loaded_model: "gemma4:e4b",
                    effective_model_id: "gemma4:e4b",
                  },
          },
        });
      }
      if (typeof url === "string" && url.startsWith("/api/models/verify/")) {
        return Promise.resolve({ data: { exists: false, verified: false } });
      }
      return Promise.resolve({ data: {} });
    });

    renderTopBar({ localModel: "ollama" });

    await waitFor(() => {
      expect(providerModelPolls).toBe(1);
    });
    expect(screen.getByLabelText("Backend status")).toHaveAttribute(
      "title",
      "Local (on-device): degraded",
    );
    expect(intervalCallbacks).toHaveLength(1);

    await act(async () => {
      intervalCallbacks[0]();
    });

    await waitFor(() => {
      expect(providerStatusPolls).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getByLabelText("Backend status")).toHaveAttribute(
      "title",
      "Local (on-device): ready",
    );
  });

  it("persists local provider when selecting a runtime marker", async () => {
    renderTopBar({ localModel: "lmstudio" });

    const select = await screen.findByRole("combobox", { name: "Model" });
    fireEvent.change(select, { target: { value: "ollama" } });

    await waitFor(() => {
      expect(axiosMocks.post).toHaveBeenCalledWith("/api/settings", {
        local_provider: "ollama",
        transformer_model: "",
      });
    });
  });

  it("persists backend mode changes instead of only updating local state", async () => {
    renderTopBar({
      backendMode: "api",
      apiModel: "gpt-5",
      localModel: "lmstudio",
    });

    fireEvent.change(screen.getByRole("combobox", { name: "Backend mode" }), { target: { value: "local" } });

    await waitFor(() => {
      expect(axiosMocks.post).toHaveBeenCalledWith("/api/settings", {
        mode: "local",
        local_provider: "lmstudio",
        transformer_model: "",
      });
    });
  });

  it("keeps server model selection visible and probes model inventory endpoints", async () => {
    renderTopBar({
      backendMode: "server",
      localModel: "lmstudio",
      transformerModel: "gpt-oss-20b",
      serverUrl: "http://127.0.0.1:1234",
    });

    const serverUrlInput = screen.getByLabelText("Server/LAN URL");
    expect(serverUrlInput).toHaveValue("http://127.0.0.1:1234");
    const backendModeButton = screen.getByRole("combobox", { name: "Backend mode" });
    expect(
      serverUrlInput.compareDocumentPosition(backendModeButton) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const valueSetter = Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      "value",
    ).set;
    act(() => {
      valueSetter.call(serverUrlInput, "http://127.0.0.1:1234/v1");
    });
    fireEvent.blur(serverUrlInput);
    await waitFor(() => {
      expect(axiosMocks.post).toHaveBeenCalledWith("/api/settings", {
        server_url: "http://127.0.0.1:1234/v1",
        server_preset_id: "",
        transformer_model: "",
      });
    });

    const select = await screen.findByRole("combobox", { name: "Model" });
    expect(select).toHaveDisplayValue("\u25cf gpt-oss-20b");

    fireEvent.change(select, { target: { value: "Llama-3.1-8B" } });

    await waitFor(() => {
      expect(axiosMocks.post).toHaveBeenCalledWith("/api/settings", {
        transformer_model: "Llama-3.1-8B",
      });
    });
    await waitFor(() => {
      expect(axiosMocks.get).toHaveBeenCalledWith("/api/llm/server/models", {
        params: { server_url: "http://127.0.0.1:1234" },
      });
    });
    expect(
      screen.getByRole("option", { name: "gemma-4-26B-A4B-it" }),
    ).toBeInTheDocument();
  });

  it("surfaces the Grok trust warning from Server/LAN", () => {
    renderTopBar({
      backendMode: "server",
      transformerModel: "grok-4",
      serverUrl: "https://api.x.ai/v1",
    });

    expect(
      screen.getByLabelText("This model may not be trustworthy."),
    ).toHaveAttribute("href", "/settings");
  });

  it("adopts and persists a confirmed loaded model when server default is active", async () => {
    axiosMocks.get.mockImplementation((url) => {
      if (url === "/api/settings") {
        return Promise.resolve({ data: { devices: [], default_device: null } });
      }
      if (url === "/api/models/registered") {
        return Promise.resolve({ data: { models: [] } });
      }
      if (url === "/api/transformers/models") {
        return Promise.resolve({ data: { models: [] } });
      }
      if (url === "/api/llm/server/models") {
        return Promise.resolve({
          data: {
            models: ["gemma-4-26B-A4B-it"],
            loaded_model: "gemma-4-26B-A4B-it",
            reachable: true,
          },
        });
      }
      return Promise.resolve({ data: {} });
    });
    const { setState, state } = renderTopBar({
      backendMode: "server",
      transformerModel: "",
      serverUrl: "http://127.0.0.1:1234",
    });

    expect(
      await screen.findByRole("option", { name: "\u25cf gemma-4-26B-A4B-it" }),
    ).toBeInTheDocument();
    await waitFor(() => expect(axiosMocks.post).toHaveBeenCalledWith("/api/settings", { transformer_model: "gemma-4-26B-A4B-it" }));
    expect(setState.mock.calls.some(([update]) => typeof update === "function" && update(state).transformerModel === "gemma-4-26B-A4B-it")).toBe(true);
  });

  it("does not replace an explicit server model just because inventory differs", async () => {
    axiosMocks.get.mockImplementation((url) => {
      if (url === "/api/settings") {
        return Promise.resolve({ data: { devices: [], default_device: null } });
      }
      if (url === "/api/models/registered") {
        return Promise.resolve({ data: { models: [] } });
      }
      if (url === "/api/transformers/models") {
        return Promise.resolve({ data: { models: [] } });
      }
      if (url === "/api/llm/server/models") {
        return Promise.resolve({
          data: {
            models: ["google/gemma-4-12b"],
            loaded_model: "google/gemma-4-12b",
            reachable: true,
          },
        });
      }
      return Promise.resolve({ data: {} });
    });
    const { setState, state } = renderTopBar({
      backendMode: "server",
      transformerModel: "gpt-oss-20b",
      serverUrl: "http://127.0.0.1:1234",
    });

    expect(
      await screen.findByRole("option", { name: "\u25cf google/gemma-4-12b" }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(axiosMocks.get).toHaveBeenCalledWith("/api/llm/server/models", {
        params: { server_url: "http://127.0.0.1:1234" },
      });
    });
    const replacementCall = setState.mock.calls.find(([arg]) => {
      if (typeof arg !== "function") return false;
      return arg(state).transformerModel === "google/gemma-4-12b";
    });
    expect(replacementCall).toBeUndefined();
    expect(screen.getByRole("status", { name: /Requested model gpt-oss-20b is not reported/ })).toBeInTheDocument();
  });
});

import { describe, expect, it } from "vitest";
import {
  formatTokenLimit,
  normalizeCustomOutputTokens,
  normalizeOutputTokenMode,
  normalizeTemperature,
  outputTokenPayload,
  resolveModelCapabilities,
  resolveRuntimeContextWindow,
  selectedOutputTokenLimit,
  temperaturePayload,
} from "../generationLimits";

describe("generation limits", () => {
  it("preserves zero temperature and omits unset or invalid overrides", () => {
    expect(temperaturePayload(0)).toEqual({ temperature: 0 });
    expect(temperaturePayload("0.8")).toEqual({ temperature: 0.8 });
    for (const value of [null, undefined, "", "auto", NaN, Infinity, -1, 2.1, true]) {
      expect(normalizeTemperature(value)).toBeNull();
      expect(temperaturePayload(value)).toEqual({});
    }
  });
  it("omits an output limit in auto mode", () => {
    expect(normalizeOutputTokenMode("provider")).toBe("auto");
    expect(selectedOutputTokenLimit("auto", 32768)).toBeNull();
    expect(outputTokenPayload("auto", 32768)).toEqual({});
  });

  it("supports large presets and bounded custom values", () => {
    expect(outputTokenPayload("262144", 1)).toEqual({
      max_output_tokens: 262144,
    });
    expect(normalizeCustomOutputTokens("9999999")).toBe(2_000_000);
    expect(outputTokenPayload("custom", "75000")).toEqual({
      max_output_tokens: 75000,
    });
  });

  it("resolves provider-reported model capabilities", () => {
    expect(
      resolveModelCapabilities(
        [
          {
            id: "thinkingmachines/Inkling",
            max_context_length: 65536,
            max_output_tokens: 32768,
            source: "tinker-sdk",
          },
        ],
        "thinkingmachines/Inkling",
      ),
    ).toEqual({
      id: "thinkingmachines/Inkling",
      maxContextLength: 65536,
      maxOutputTokens: 32768,
      contextWindowSource: "",
      source: "tinker-sdk",
      kind: "",
    });
    expect(formatTokenLimit(65536)).toBe("64K");
    expect(formatTokenLimit(1048576)).toBe("1M");
  });

  it("uses the tokenizer setting only for direct local inference", () => {
    const state = { backendMode: "local", localModel: "transformer-model", maxContextLength: 2048 };
    expect(resolveRuntimeContextWindow(state)).toEqual({ tokens: 2048, source: "Local tokenizer setting" });
    const managed = { ...state, localModel: "lmstudio" };
    const runtime = { provider: "lmstudio", model_loaded: true, context_length: 8192 };
    expect(resolveRuntimeContextWindow(managed).tokens).toBeNull();
    expect(resolveRuntimeContextWindow(managed, { providerRuntime: runtime }).tokens).toBe(8192);
    expect(resolveRuntimeContextWindow(managed, { providerRuntime: { ...runtime, provider: "ollama" } }).tokens).toBeNull();
  });

  it("preserves exact reported context values independent of the custom output limit", () => {
    const state = {
      backendMode: "api",
      apiModel: "selected",
      apiModelCatalog: [{ id: "selected", context_window: "4194304" }],
    };
    expect(resolveRuntimeContextWindow(state).tokens).toBe(4194304);
    expect(formatTokenLimit(4194304)).toBe("4M");
    expect(resolveModelCapabilities([{ id: "selected", context_window: "128K" }], "selected").maxContextLength).toBeNull();
  });

  it("uses the selected server model when several are available", () => {
    const state = { backendMode: "server", transformerModel: "selected", maxContextLength: 2048 };
    const serverRuntime = {
      loaded_model: "other",
      models: ["other", "selected"],
      model_details: [{ id: "other", context_window: 4096 }, { id: "selected", context_window: 65536 }],
    };
    expect(resolveRuntimeContextWindow(state, { serverRuntime }).tokens).toBe(65536);
  });
});

import axios from "axios";
import { isLocalRuntimeEntry, normalizeModelId } from "./modelUtils";
import { normalizeServerPresets } from "./serverPresets";

export const runtimeEngineLabel = (provider) => ({
  lmstudio: "LM Studio",
  ollama: "Ollama",
  "custom-openai-compatible": "Custom local provider",
}[provider] || provider);

export const localSettingsPayload = (selection) => {
  const value = typeof selection === "string" ? selection.trim() : "";
  if (!value) return {};
  return isLocalRuntimeEntry(value)
    ? { local_provider: normalizeModelId(value), transformer_model: "" }
    : { transformer_model: value };
};

const emptyServerInventory = { serverModelDetails: [], serverInventorySource: "", serverLoadedModel: "" };

export const runtimeServerPresets = (state) => {
  const presets = normalizeServerPresets(state.serverPresets);
  const selected = state.serverPresetId;
  const result = new Map();
  for (const preset of presets) {
    const transport = ["maya", "openai-compatible"].includes(preset.provider) ? "openai-compatible" : preset.provider;
    let endpoint = preset.base_url.replace(/\/+$/, "");
    try { endpoint = new URL(endpoint).toString().replace(/\/+$/, ""); } catch { /* Keep unconfigured entries available in Settings. */ }
    // The API masks saved keys, so different keyed profiles cannot be proven
    // equivalent. URL paths also remain case-sensitive.
    const credentialIdentity = preset.api_key_set || !endpoint ? preset.id : "";
    const key = JSON.stringify([endpoint, transport, preset.api_key_env, credentialIdentity]);
    const previous = result.get(key);
    if (!previous || preset.id === selected || (previous.id !== selected && !preset.builtin && previous.builtin)) result.set(key, preset);
  }
  return [...result.values()];
};

// Both runtime pickers use the same settings transaction. A model from one
// endpoint must never silently become the request model for another endpoint.
export const runtimeSelectionChange = (state, selection) => {
  const preset = normalizeServerPresets(state.serverPresets).find((entry) => `server:${entry.id}` === selection);
  const localSelection = selection.startsWith("local:") ? selection.slice(6) : null;
  const mode = preset ? "server" : localSelection !== null ? "local" : selection;
  if (!["api", "local", "server"].includes(mode)) return null;
  const endpointChanged = mode === "server" && Boolean(preset) &&
    (preset.id !== state.serverPresetId || preset.base_url !== state.serverUrl);
  const payload = { mode };
  const patch = { backendMode: mode };
  if (mode === "api" && state.apiModel) payload.openai_model = state.apiModel;
  if (mode === "local") {
    const model = localSelection === "direct"
      ? isLocalRuntimeEntry(state.localModel) ? "" : state.localModel || ""
      : localSelection ?? state.localModel ?? "";
    if (localSelection === "direct" && !model) return null;
    Object.assign(payload, localSettingsPayload(model));
    if (!model || isLocalRuntimeEntry(model)) payload.transformer_model = "";
    if (localSelection !== null) patch.localModel = model;
  }
  if (mode === "server") {
    payload.server_url = preset?.base_url || state.serverUrl || "";
    payload.server_preset_id = preset?.id || "";
    Object.assign(patch, { serverUrl: payload.server_url, serverPresetId: payload.server_preset_id });
    if (endpointChanged || state.backendMode === "local") payload.transformer_model = "";
    if (endpointChanged) Object.assign(patch, emptyServerInventory);
  }
  if (Object.hasOwn(payload, "transformer_model")) patch.transformerModel = payload.transformer_model;
  return { payload, patch, endpointChanged };
};

export const runtimeModelChange = (mode, value) => ({
  payload: mode === "api" ? { openai_model: value }
    : mode === "local" ? localSettingsPayload(value) : { transformer_model: value },
  patch: mode === "api" ? { apiModel: value } : mode === "local"
    ? { localModel: value, transformerModel: isLocalRuntimeEntry(value) ? "" : value }
    : { transformerModel: value },
});

export const runtimeEndpointChange = (value) => ({
  payload: { server_url: value, server_preset_id: "", transformer_model: "" },
  patch: { serverUrl: value, serverPresetId: "", transformerModel: "", ...emptyServerInventory },
});

export const persistRuntimeSettings = async (payload, patch, setState) => {
  await axios.post("/api/settings", payload);
  setState((previous) => ({ ...previous, ...(typeof patch === "function" ? patch(previous) : patch), runtimeSelectionTouchedAt: Date.now() }));
};

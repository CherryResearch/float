import React, { useEffect, useRef, useState } from "react";
import { ControlField } from "./ui/UiControls";
import { DEFAULT_API_MODELS, LOCAL_RUNTIME_ENTRIES, buildModelGroups, formatApiModelLabel, isLocalRuntimeEntry } from "../utils/modelUtils";
import { selectedServerPreset, serverTrustWarning } from "../utils/serverPresets";
import { persistRuntimeSettings, runtimeSelectionChange, runtimeModelChange, runtimeEndpointChange, runtimeServerPresets, runtimeEngineLabel } from "../utils/runtimeSelection";

const strings = (values) => [...new Set((values || []).filter((value) => typeof value === "string" && value.trim()))];

const RuntimeSelectionFields = ({ state, setState, backendReady, serverModels = [], loadedModel = "", disabled = false, onPendingChange }) => {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [endpointDraft, setEndpointDraft] = useState(state.serverUrl || "");
  const [customModel, setCustomModel] = useState("");
  const [choosingDirect, setChoosingDirect] = useState(false);
  const pendingRef = useRef(false);
  useEffect(() => setEndpointDraft(state.serverUrl || ""), [state.serverUrl]);
  useEffect(() => setChoosingDirect(false), [state.backendMode, state.serverUrl, state.localModel]);
  const mode = choosingDirect ? "local" : state.backendMode || "api";
  const presets = runtimeServerPresets(state);
  // An explicit Custom selection stays custom even when its URL matches a preset.
  const preset = state.serverPresetId ? selectedServerPreset({ server_presets: presets, server_preset_id: state.serverPresetId }) : null;
  const provider = !choosingDirect && mode === "local" && isLocalRuntimeEntry(state.localModel) ? state.localModel : "";
  const selection = mode === "server" ? preset ? `server:${preset.id}` : "server"
    : mode === "local" ? `local:${provider || "direct"}` : "api";
  const currentModel = choosingDirect ? "" : mode === "api" ? state.apiModel || "" : mode === "local" ? state.localModel || "" : state.transformerModel || "";
  const groups = buildModelGroups({ defaults: DEFAULT_API_MODELS, discovered: state.apiModels, current: state.apiModel });
  const reportedModels = strings(serverModels);
  const localModels = (state.registeredLocalModels || []).filter((entry) => entry?.exists !== false && ["transformer", "other"].includes(entry?.model_type || "other")).map((entry) => entry.alias);
  const models = mode === "api" ? strings([...groups.defaults, ...groups.extras])
    : mode === "server" ? strings([...reportedModels, loadedModel, currentModel]) : strings([...localModels, currentModel]);
  const locked = !backendReady || disabled || pending;
  const warning = mode === "server" ? serverTrustWarning({ server_url: state.serverUrl, transformer_model: state.transformerModel, server_presets: presets, server_preset_id: state.serverPresetId }) : "";

  const persist = async (change) => {
    if (!change || locked || pendingRef.current) return;
    pendingRef.current = true;
    setPending(true);
    onPendingChange?.(true);
    setError("");
    try {
      await persistRuntimeSettings(change.payload, change.patch, setState);
      setCustomModel("");
      setChoosingDirect(false);
    } catch {
      setError("Could not save the runtime selection. Your previous selection is still active.");
    } finally {
      pendingRef.current = false;
      setPending(false);
      onPendingChange?.(false);
    }
  };

  const validEndpoint = (() => {
    try { const url = new URL(endpointDraft.trim()); return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password; }
    catch { return false; }
  })();

  const changeEngine = (selection) => {
    if (selection === "local:direct" && (!state.localModel || isLocalRuntimeEntry(state.localModel))) {
      setChoosingDirect(true);
      return;
    }
    setChoosingDirect(false);
    void persist(runtimeSelectionChange(state, selection));
  };
  const changeModel = (value) => {
    if (choosingDirect) {
      if (value) void persist({ payload: { mode: "local", transformer_model: value }, patch: { backendMode: "local", localModel: value, transformerModel: value } });
    } else void persist(runtimeModelChange(mode, value));
  };

  return <>
    <fieldset className="local-runtime-fields local-runtime-selection">
      <legend>Inference engine</legend>
      <ControlField label="Engine or endpoint">
        <select value={selection} disabled={locked} onChange={(event) => changeEngine(event.target.value)}>
          <option value="api">Cloud API</option>
          <option value="local:direct">Float local model</option>
          {LOCAL_RUNTIME_ENTRIES.map((entry) => <option key={entry} value={`local:${entry}`}>{runtimeEngineLabel(entry)}{entry !== "custom-openai-compatible" ? " provider" : ""}</option>)}
          {presets.map((entry) => <option key={entry.id} value={`server:${entry.id}`} disabled={!entry.base_url}>{entry.name}</option>)}
          <option value="server">Custom server endpoint</option>
        </select>
      </ControlField>
      {choosingDirect ? <p className="local-runtime-note">Choose a local model to activate this engine. Your current engine stays active until the model is selected.</p> : null}
      {mode === "server" && !preset ? <>
        <ControlField label="Endpoint URL"><input type="url" value={endpointDraft} disabled={locked} placeholder="http://localhost:8000/v1" onChange={(event) => setEndpointDraft(event.target.value)} /></ControlField>
        <button type="button" disabled={locked || !validEndpoint || endpointDraft.trim() === state.serverUrl} onClick={() => void persist(runtimeEndpointChange(endpointDraft.trim()))}>Apply endpoint</button>
      </> : null}
      {!provider ? <ControlField label="Request model">
        <select value={currentModel} disabled={locked} onChange={(event) => changeModel(event.target.value)}>
          <option value="">{mode === "server" ? loadedModel ? `Server default · ${loadedModel}` : "Server default (not reported)" : "Choose model"}</option>
          {models.map((model) => <option key={model} value={model}>
            {mode === "api" ? formatApiModelLabel(model, { aliases: state.apiModelAliases, availableModels: state.apiModels, catalog: state.apiModelCatalog }) || model
              : `${model}${mode === "server" && !reportedModels.includes(model) && model !== loadedModel ? " (not reported)" : ""}`}
          </option>)}
        </select>
      </ControlField> : null}
      {mode !== "api" && !provider ? <details className="local-runtime-custom-model"><summary>Specify a model ID</summary>
        <ControlField label="Custom model ID"><input value={customModel} disabled={locked} onChange={(event) => setCustomModel(event.target.value)} /></ControlField>
        <button type="button" disabled={locked || !customModel.trim()} onClick={() => changeModel(customModel.trim())}>Use model ID</button>
      </details> : null}
      <a href="/settings">Configure engines and credentials</a>
    </fieldset>
    {pending ? <p className="local-runtime-note" role="status">Saving runtime selection…</p> : null}
    {error ? <p className="local-runtime-warning" role="alert">{error}</p> : null}
    {warning ? <p className="local-runtime-warning">{warning}</p> : null}
  </>;
};

export default RuntimeSelectionFields;

import React, { useCallback, useEffect, useRef, useState } from "react";
import Dialog from "@mui/material/Dialog";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import { ControlField } from "./ui/UiControls";
import RuntimeSelectionFields from "./RuntimeSelectionFields";
import { isLocalRuntimeEntry } from "../utils/modelUtils";
import { selectedServerPreset } from "../utils/serverPresets";
import { persistRuntimeSettings, runtimeModelChange, runtimeEngineLabel } from "../utils/runtimeSelection";
import { resolveRuntimePanelContract } from "../utils/runtimePanelContract";
import {
  MAX_CUSTOM_OUTPUT_TOKENS,
  OUTPUT_TOKEN_PRESETS,
  formatTokenLimit,
  normalizeOutputTokenMode,
  selectedOutputTokenLimit,
} from "../utils/generationLimits";
import { normalizeThinkingMode } from "../utils/reasoningEffort";
import {
  changeMayaRuntime,
  formatRuntimeMemory,
  isLocalRuntimeUrl,
  readMayaRuntime,
} from "../utils/mayaRuntime";
import "../styles/LocalRuntimeDialog.css";

const errorText = (error) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : error?.message || "Could not reach the inference engine.";
};

const memoryUsed = (system) => system?.used_bytes ??
  (Number.isFinite(system?.total_bytes) && Number.isFinite(system?.available_bytes) ? system.total_bytes - system.available_bytes : undefined);

const MemoryIndicator = ({ label, used, total, kind }) => {
  const value = formatRuntimeMemory(used, total);
  const available = value !== "not reported";
  const percent = available ? Math.min(100, Math.max(0, Math.round(100 * used / total))) : null;
  return <div className={`local-runtime-memory local-runtime-memory--${kind}`}>
    <div className="local-runtime-memory-label"><span>{label}</span><strong>{value}</strong></div>
    {available ? <div className="local-runtime-memory-track" role="meter" aria-label={label}
      aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent} aria-valuetext={`${value}; ${percent}% used`}>
      <span style={{ width: `${percent}%` }} />
    </div> : <span className="local-runtime-memory-missing">No telemetry</span>}
  </div>;
};

const LocalRuntimeDialog = ({
  serverUrl,
  presetId = "",
  backendReady = true,
  state,
  setState,
  fallback,
  onRuntimeChanged,
  runtimeSnapshot = {},
  runtimeLoading = false,
  runtimeError = "",
  contextLength,
  contextBudget,
  retrieval,
  hostMemory,
}) => {
  const [runtime, setRuntime] = useState(null);
  const [open, setOpen] = useState(false);
  const [checking, setChecking] = useState(false);
  const [selectionPending, setSelectionPending] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [confirmation, setConfirmation] = useState(null);
  const [contextDraft, setContextDraft] = useState("");
  const [contextDirty, setContextDirty] = useState(false);
  const [temperatureDraft, setTemperatureDraft] = useState("");
  const requestRef = useRef(0);
  const actionRef = useRef(false);
  const actionVersionRef = useRef(0);
  const verifiedRef = useRef(false);
  const endpointRef = useRef(serverUrl);
  endpointRef.current = serverUrl;
  const mode = state.backendMode || "server";
  const localProvider = mode === "local" && isLocalRuntimeEntry(state.localModel) ? state.localModel : "";
  const eligible = mode === "server" && backendReady && isLocalRuntimeUrl(serverUrl);

  const refresh = useCallback(async () => {
    if (!eligible) return;
    const request = ++requestRef.current;
    setChecking(true);
    try {
      const next = await readMayaRuntime(serverUrl, presetId);
      if (request !== requestRef.current) return;
      if (next?.supported) {
        verifiedRef.current = true;
        setRuntime({ ...next, stale: false });
        setError("");
      } else {
        setRuntime((previous) => previous?.supported
          ? { ...previous, reachable: false, stale: true }
          : next);
        setError(verifiedRef.current ? next?.last_error || "The engine could not be verified. Refresh before changing its runtime." : "");
      }
    } catch (failure) {
      if (request === requestRef.current) {
        setRuntime((previous) => previous ? { ...previous, reachable: false, stale: true } : previous);
        if (verifiedRef.current) setError(errorText(failure));
      }
    } finally {
      if (request === requestRef.current) setChecking(false);
    }
  }, [eligible, presetId, serverUrl]);

  useEffect(() => {
    setRuntime(null);
    verifiedRef.current = false;
    setError("");
    setNotice("");
    setConfirmation(null);
    setContextDirty(false);
    setBusy("");
    actionRef.current = false;
    actionVersionRef.current += 1;
    if (eligible) void refresh();
    return () => { requestRef.current += 1; };
  }, [eligible, refresh]);

  useEffect(() => {
    if (!eligible) return undefined;
    const timer = window.setInterval(() => {
      if (!actionRef.current && document.visibilityState !== "hidden") void refresh();
    }, open ? 15000 : 60000);
    return () => window.clearInterval(timer);
  }, [eligible, open, refresh]);

  useEffect(() => {
    if (!contextDirty) setContextDraft(runtime?.context_length ? String(runtime.context_length) : "");
  }, [contextDirty, runtime?.context_length]);

  useEffect(() => {
    setTemperatureDraft(state.temperature == null ? "" : String(state.temperature));
  }, [state.temperature]);

  const supported = eligible && runtime?.supported === true;
  const activeRuntime = supported ? runtime : runtimeSnapshot || {};
  const contract = resolveRuntimePanelContract({
    mode, apiStatus: state.apiStatus, apiProviderStatus: state.apiProviderStatus, apiModel: state.apiModel,
    serverUrl, transformerModel: state.transformerModel, serverRuntime: runtimeSnapshot,
    serverLoading: runtimeLoading, serverError: runtimeError,
    localRuntimeKind: localProvider ? "provider" : "direct", localModel: state.localModel,
    providerRuntime: localProvider ? runtimeSnapshot : undefined, runtime: runtimeSnapshot,
    localLoading: runtimeLoading, localError: runtimeError,
  });
  const activePreset = selectedServerPreset({ server_presets: state.serverPresets, server_preset_id: presetId, server_url: serverUrl });
  const engine = supported ? "Maya" : mode === "api" ? "Cloud API" : mode === "local"
    ? localProvider ? runtimeEngineLabel(localProvider) : "Float local model"
    : activePreset?.name || "OpenAI-compatible server";
  const activeReload = supported && ["waiting", "running"].includes(runtime.context?.reload?.state);
  const available = supported && runtime.reachable === true && !runtime.stale && !error;
  const controlsBlocked = !available || selectionPending || Boolean(busy) || Boolean(activeRuntime.busy) || activeReload;
  const availability = !supported ? !backendReady ? "unavailable" : contract.availability : error || !runtime.reachable
    ? "unreachable"
    : activeReload ? "reloading" : runtime.busy ? "busy"
      : runtime.status === "stopped" ? "stopped" : runtime.loaded == null ? "unknown"
        : runtime.loaded ? "ready" : "unloaded";
  const resources = activeRuntime.resources || activeRuntime.memory || {};
  const gpu = resources.gpu?.[0];
  const localTarget = mode === "server" ? isLocalRuntimeUrl(serverUrl)
    : mode === "local" && (!localProvider || isLocalRuntimeUrl(activeRuntime.base_url));
  const usingHostMemory = localTarget && formatRuntimeMemory(memoryUsed(resources.system), resources.system?.total_bytes) === "not reported" && Boolean(hostMemory?.system);
  const system = usingHostMemory ? hostMemory.system : resources.system;
  const systemUsed = memoryUsed(system);
  const ramLabel = usingHostMemory ? "Float host RAM" : mode === "server" && !localTarget ? "Server RAM" : "System RAM";
  const memoryIndicators = <>
    <MemoryIndicator label="VRAM" used={gpu?.used_bytes} total={gpu?.total_bytes} kind="vram" />
    <MemoryIndicator label={ramLabel} used={systemUsed} total={system?.total_bytes} kind="ram" />
  </>;
  const model = supported ? runtime.model || "" : contract.model || "";
  const modelLabel = supported ? runtime.model_label || model : model || "No model selected";
  const effectiveContext = supported ? runtime.context_length : activeRuntime.context_length || contextLength;
  const outputMode = normalizeOutputTokenMode(state.outputTokenMode);
  const outputLimit = selectedOutputTokenLimit(outputMode, state.customOutputTokens);
  const thinkingMode = normalizeThinkingMode(state.thinkingMode);
  const customThinking = !["auto", "none", "low", "medium", "high"].includes(thinkingMode);
  const contextValue = Number(contextDraft);
  const validContext = Number.isSafeInteger(contextValue) &&
    contextValue >= (runtime?.context?.min || 1) &&
    contextValue <= (runtime?.context?.max || Number.MAX_SAFE_INTEGER);
  const updatePreference = (key, value) => setState((previous) => ({ ...previous, [key]: value }));
  const closeDialog = () => { setOpen(false); setConfirmation(null); };

  const performAction = async () => {
    if (!confirmation || controlsBlocked || actionRef.current) return;
    const action = confirmation;
    const endpoint = serverUrl;
    const actionVersion = ++actionVersionRef.current;
    actionRef.current = true;
    requestRef.current += 1;
    setBusy(action.action);
    setError("");
    setNotice("");
    setConfirmation(null);
    try {
      const next = await changeMayaRuntime(action.action, endpoint, presetId, action.values);
      if (endpointRef.current !== endpoint) return;
      if (next?.supported) setRuntime(next);
      setContextDirty(false);
      setNotice(action.action === "context" ? "Context change requested. Maya will report when reloading finishes." :
        action.action === "unload" ? "Model unload requested." : "Model load requested.");
      await refresh();
      onRuntimeChanged?.();
    } catch (failure) {
      if (endpointRef.current === endpoint) setError(errorText(failure));
    } finally {
      if (actionVersionRef.current === actionVersion) {
        actionRef.current = false;
        if (endpointRef.current === endpoint) setBusy("");
      }
    }
  };

  const selectModel = async () => {
    if (!model || busy || !available) return;
    const endpoint = serverUrl;
    setBusy("select");
    setError("");
    try {
      const change = runtimeModelChange("server", model);
      await persistRuntimeSettings(change.payload, (previous) => previous.serverUrl === endpoint || !previous.serverUrl ? change.patch : {}, setState);
      if (endpointRef.current !== endpoint) return;
      setNotice("Float will use this model for new messages.");
    } catch (failure) {
      if (endpointRef.current === endpoint) setError(errorText(failure));
    } finally {
      if (endpointRef.current === endpoint) setBusy("");
    }
  };

  return (
    <>
      <section className="local-runtime-card agent-runtime-panel" aria-label="Float Runtime">
        <div className="local-runtime-card-top">
          <h3>Float Runtime</h3>
          <span className="local-runtime-state" data-state={availability}>{availability}</span>
          <button type="button" onClick={() => { setOpen(true); void refresh(); }} aria-label="Open runtime settings">Settings</button>
        </div>
        <strong className="local-runtime-model" title={modelLabel}>{modelLabel}</strong>
        <div className="local-runtime-engine" title={serverUrl || engine}>{engine}</div>
        <div className="local-runtime-card-meta">
          {runtime?.stale && supported ? <span>Last known:</span> : null}
          {effectiveContext ? <span>{formatTokenLimit(effectiveContext)} context</span> : null}
          {contextBudget ? <span title={contextBudget.tooltip}>Budget {contextBudget.pipValue}</span> : null}
          {retrieval?.id ? <span title={retrieval.phaseLabel}>Retrieval {retrieval.status || "active"}</span> : null}
        </div>
        {mode !== "api" ? <div className="local-runtime-card-memory">{memoryIndicators}</div> : null}
        {error ? <p className="local-runtime-warning">Status unavailable. Open Settings to retry.</p> : null}
      </section>
      <Dialog open={open} onClose={closeDialog} maxWidth="sm" fullWidth
        aria-labelledby="local-runtime-title" PaperProps={{ className: "local-runtime-dialog" }}>
        <DialogTitle id="local-runtime-heading" className="local-runtime-dialog-title">
          <span id="local-runtime-title">Float Runtime</span>
          <button type="button" onClick={closeDialog} aria-label="Close runtime settings">Close</button>
        </DialogTitle>
        <DialogContent>
          <div className="local-runtime-identity">
            <strong>{modelLabel}</strong>
            <span>{engine} · {availability}{mode === "server" && serverUrl ? ` · ${serverUrl}` : ""}</span>
          </div>
          <RuntimeSelectionFields state={state} setState={setState} backendReady={backendReady} disabled={Boolean(busy) || activeReload} onPendingChange={setSelectionPending}
            serverModels={runtimeSnapshot.models || (supported && model ? [model] : [])} loadedModel={runtimeSnapshot.loaded_model || (supported && runtime.loaded ? model : "")} />
          <div className="local-runtime-actions">
            <button type="button" onClick={() => { void refresh(); onRuntimeChanged?.(); }} disabled={!backendReady || checking || Boolean(busy)}>{checking ? "Checking…" : "Refresh status"}</button>
            {supported && runtime.capabilities?.load_unload ? (
              <button type="button" disabled={controlsBlocked} onClick={() => setConfirmation({
                action: runtime.loaded ? "unload" : "load", values: { model },
                text: runtime.loaded ? "Unload this model from Maya? Other apps using this server will lose access until it is loaded again." : "Load this model in Maya? This uses shared GPU and system memory.",
              })}>{busy === "load" ? "Loading…" : busy === "unload" ? "Unloading…" : runtime.loaded ? "Unload model" : "Load model"}</button>
            ) : null}
            {supported && model && state.transformerModel !== model ? <button type="button" disabled={controlsBlocked} onClick={() => void selectModel()}>Use this model in Float</button> : null}
          </div>
          {supported && model && state.transformerModel !== model ? <p className="local-runtime-note">Float currently requests {state.transformerModel || "the server default"}.</p> : null}
          {mode !== "api" ? <><div className="local-runtime-resources">{memoryIndicators}</div>
          <p className="local-runtime-note">{supported && runtime.stale ? "Last known values. " : ""}Overall memory use, including other apps.{usingHostMemory ? " Host RAM is measured on the computer running Float." : ""}</p></> : null}
          <fieldset className="local-runtime-fields">
            <legend>Next Float messages</legend>
            {mode === "server" ? <ControlField label="Temperature">
              <input type="number" min="0" max="2" step="0.05" placeholder={`Server default${activeRuntime.defaults?.temperature != null ? ` (${activeRuntime.defaults.temperature})` : ""}`}
                value={temperatureDraft} onChange={(event) => {
                  const value = event.target.value;
                  setTemperatureDraft(value);
                  if (value === "") updatePreference("temperature", null);
                  else if (Number.isFinite(Number(value)) && Number(value) >= 0 && Number(value) <= 2) updatePreference("temperature", Number(value));
                }} onBlur={() => setTemperatureDraft(state.temperature == null ? "" : String(state.temperature))} />
            </ControlField> : null}
            <ControlField label="Thinking">
              <select value={thinkingMode} onChange={(event) => updatePreference("thinkingMode", event.target.value)}>
                <option value="auto">Server default</option>
                {customThinking ? <option value={thinkingMode}>{thinkingMode} (current)</option> : null}
                {["none", "low", "medium", "high"].map((value) => <option key={value} value={value}>{value}</option>)}
              </select>
            </ControlField>
            <ControlField label="Response limit">
              <select value={outputMode} onChange={(event) => updatePreference("outputTokenMode", event.target.value)}>
                <option value="auto">Server default</option>
                {OUTPUT_TOKEN_PRESETS.map((preset) => <option key={preset.id} value={preset.id}>{preset.label} tokens</option>)}
                <option value="custom">Custom</option>
              </select>
            </ControlField>
            {outputMode === "custom" ? <ControlField label="Custom response tokens">
              <input type="number" min="1" max={MAX_CUSTOM_OUTPUT_TOKENS} step="1" value={state.customOutputTokens || 32768}
                onChange={(event) => {
                  const value = Number(event.target.value);
                  if (Number.isSafeInteger(value) && value > 0 && value <= MAX_CUSTOM_OUTPUT_TOKENS) updatePreference("customOutputTokens", value);
                }} />
            </ControlField> : null}
          </fieldset>
          <p className="local-runtime-note">These preferences apply to Float requests when supported by the selected model. Shared engine defaults stay the same.</p>
          {outputLimit && effectiveContext && outputLimit >= effectiveContext ? <p className="local-runtime-warning" role="status">The response limit must leave room for your prompt within the {formatTokenLimit(effectiveContext)} context.</p> : null}
          {supported && runtime.capabilities?.context_length ? <fieldset className="local-runtime-fields local-runtime-context">
            <legend>Shared model context</legend>
            <ControlField label="Context tokens">
              <input type="number" min={runtime.context?.min || 1} max={runtime.context?.max || undefined} step="1" value={contextDraft}
                onChange={(event) => { setContextDirty(true); setContextDraft(event.target.value); }} />
            </ControlField>
            <button type="button" disabled={controlsBlocked || !validContext || contextValue === runtime.context_length}
              onClick={() => setConfirmation({ action: "context", values: { model, context_length: contextValue }, text: `Reload Maya with ${contextValue.toLocaleString()} context tokens? This affects every app connected to this server and may take a few minutes.` })}>Apply context</button>
            <p className="local-runtime-note">Changing context reloads the model for every connected app. Larger sizes need more memory.</p>
          </fieldset> : null}
          {confirmation ? <div className="local-runtime-confirm" role="alertdialog" aria-label="Confirm shared runtime change">
            <p>{confirmation.text}</p>
            <div className="local-runtime-actions"><button type="button" disabled={controlsBlocked} onClick={() => void performAction()}>Confirm {confirmation.action === "context" ? "reload" : confirmation.action}</button>
              <button type="button" onClick={() => setConfirmation(null)}>Cancel</button></div>
          </div> : null}
          {!supported && fallback ? <div className="local-runtime-engine-details">{fallback}</div> : null}
          {supported && !runtime.capabilities?.context_length && !runtime.capabilities?.load_unload ? <p className="local-runtime-note">This engine has no available model management controls.</p> : null}
          {busy || activeReload ? <p role="status" className="local-runtime-note">{activeReload ? "Maya is reloading the model…" : "Waiting for the engine…"}</p> : null}
          {notice ? <p role="status" className="local-runtime-note">{notice}</p> : null}
          {error || activeRuntime.last_error ? <p role="alert" className="local-runtime-warning">{error || activeRuntime.last_error}</p> : null}
        </DialogContent>
      </Dialog>
    </>
  );
};

export default LocalRuntimeDialog;

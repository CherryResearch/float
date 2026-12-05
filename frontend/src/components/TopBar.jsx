import React, { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import GppGoodOutlined from "@mui/icons-material/GppGoodOutlined";
import GppMaybeOutlined from "@mui/icons-material/GppMaybeOutlined";
import LockOpenOutlined from "@mui/icons-material/LockOpenOutlined";
import AppBar from "@mui/material/AppBar";
import Toolbar from "@mui/material/Toolbar";
import Tabs from "@mui/material/Tabs";
import Tab from "@mui/material/Tab";
import { Link, useLocation } from "react-router-dom";
import axios from "axios";
import { GlobalContext } from "../main";
import {
  buildModelGroups,
  DEFAULT_API_MODELS,
  formatApiModelLabel,
  formatLocalRuntimeLabel,
  isLocalRuntimeEntry,
  LOCAL_RUNTIME_ENTRIES,
  normalizeModelId,
  resolveConcreteModelSelection,
  resolveLocalCatalogModelId,
  resolveModelForMode,
  SUGGESTED_SERVER_MODELS,
  SUGGESTED_LOCAL_MODELS,
} from "../utils/modelUtils";
import { normalizeServerPresets, selectedServerPreset, serverTrustWarning } from "../utils/serverPresets";
import { providerRuntimeHasChatModel } from "../utils/providerRuntime";
import { IconAction } from "./ui/UiControls";
import "../styles/TopBar.css";

const suggestedLangModels = SUGGESTED_LOCAL_MODELS;
const suggestedServerModels = SUGGESTED_SERVER_MODELS;
const mobileTopbarQuery =
  "(max-width: 600px), (orientation: portrait) and (max-width: 900px), (orientation: landscape) and (max-width: 1000px) and (max-height: 600px)";
// Server mode needs room for an additional URL field and a possible warning.
const INLINE_CONTROLS_MIN_WIDTH = 900;
const INLINE_SERVER_CONTROLS_MIN_WIDTH = 1100;
const EMPTY_GLOBAL_STATE = Object.freeze({});
const NOOP_SET_STATE = () => {};
const LOCAL_PROVIDER_STATUS_POLL_MS = 60000;
const MODEL_AVAILABLE_PIP = "\u25cf";
const APPROVAL_LEVEL_OPTIONS = Object.freeze([
  { value: "all", label: "Review all", Icon: GppGoodOutlined },
  { value: "high", label: "High risk only", Icon: GppMaybeOutlined },
  { value: "auto", label: "Full auto", Icon: LockOpenOutlined },
]);

const fireAndForget = (request) => {
  if (request && typeof request.catch === "function") {
    request.catch(() => {});
  }
};

const buildLocalSettingsPayload = (selection) => {
  const value = typeof selection === "string" ? selection.trim() : "";
  if (!value) {
    return {};
  }
  if (isLocalRuntimeEntry(value)) {
    return { local_provider: normalizeModelId(value), transformer_model: "" };
  }
  return { transformer_model: value };
};

const formatRelativeTime = (timestamp) => {
  if (timestamp == null) return null;
  const diff = Date.now() - timestamp;
  if (!Number.isFinite(diff)) return null;
  if (diff < 0) return "in future";
  const seconds = Math.floor(diff / 1000);
  if (seconds <= 1) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
};

const formatClockTime = (timestamp) => {
  if (timestamp == null) return null;
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
};

const resolveProviderRuntimeHealth = (runtime) => {
  const loadedModel =
    typeof runtime?.loaded_model === "string" ? runtime.loaded_model.trim() : "";
  const effectiveModel =
    typeof runtime?.effective_model_id === "string"
      ? runtime.effective_model_id.trim()
      : typeof runtime?.effective_model === "string"
        ? runtime.effective_model.trim()
        : "";
  const preferredModel =
    typeof runtime?.preferred_model === "string" ? runtime.preferred_model.trim() : "";
  if (providerRuntimeHasChatModel(runtime)) {
    return "online";
  }
  if (runtime?.server_running || runtime?.installed || loadedModel || effectiveModel || preferredModel) {
    return "degraded";
  }
  return "offline";
};

const generateDefaultSessionName = (timestamp = Date.now()) => {
  const date = new Date(timestamp);
  const pad = (n) => String(n).padStart(2, "0");
  return `New Chat ${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(
    date.getDate(),
  )} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
};

const TopBar = () => {
  const globalContext = useContext(GlobalContext);
  const state = globalContext?.state || EMPTY_GLOBAL_STATE;
  const setState =
    typeof globalContext?.setState === "function"
      ? globalContext.setState
      : NOOP_SET_STATE;
  const activeServerTrustWarning =
    state.backendMode === "server"
      ? serverTrustWarning({
          server_url: state.serverUrl,
          transformer_model: state.transformerModel,
        })
      : "";
  const location = useLocation();
  const currentTab = location.pathname.startsWith("/settings")
    || location.pathname.startsWith("/work-history")
    ? "/settings"
    : location.pathname.startsWith("/knowledge")
      ? "/knowledge"
      : "/";

  const [serverStatus, setServerStatus] = useState("offline"); // offline | loading | online
  const [serverInventoryModels, setServerInventoryModels] = useState([]);
  const [serverLoadedModel, setServerLoadedModel] = useState("");
  const [serverInventoryIdentity, setServerInventoryIdentity] = useState("");
  const [runtimeSwitchPending, setRuntimeSwitchPending] = useState(false);
  const [runtimeSwitchError, setRuntimeSwitchError] = useState("");
  const runtimeSwitchRef = useRef(false);
  const adoptedServerModelRef = useRef("");
  const [customEndpointEditing, setCustomEndpointEditing] = useState(false);
  const [serverUrlDraft, setServerUrlDraft] = useState(state.serverUrl || "");
  useEffect(() => setServerUrlDraft(state.serverUrl || ""), [state.serverUrl]);
  const serverPresets = normalizeServerPresets(state.serverPresets);
  const activeServerPreset = customEndpointEditing ? null : selectedServerPreset({
    server_presets: serverPresets, server_preset_id: state.serverPresetId, server_url: state.serverUrl,
  });
  const runtimeSelection = state.backendMode === "server" && activeServerPreset
    ? `server:${activeServerPreset.id}` : state.backendMode || "api";
  const [localStatus, setLocalStatus] = useState("offline"); // offline | loading | online | degraded
  const [availableLocalModels, setAvailableLocalModels] = useState([]);
  const topbarRef = useRef(null);
  const [topbarLayout, setTopbarLayout] = useState("inline");
  const [isCompactControlsOpen, setIsCompactControlsOpen] = useState(false);
  const isCompactTopbar = topbarLayout !== "inline";
  const showCompactControls = isCompactTopbar && isCompactControlsOpen;

  const apiModelsAvailable = useMemo(
    () => (Array.isArray(state.apiModels) ? state.apiModels : []),
    [state.apiModels],
  );
  const apiModelAliases =
    state.apiModelAliases && typeof state.apiModelAliases === "object"
      ? state.apiModelAliases
      : {};
  const apiModelCatalog = Array.isArray(state.apiModelCatalog)
    ? state.apiModelCatalog
    : [];
  const apiModelsAvailableSet = useMemo(
    () => new Set(apiModelsAvailable),
    [apiModelsAvailable],
  );
  const apiModelGroups = useMemo(
    () =>
      buildModelGroups({
        defaults: DEFAULT_API_MODELS,
        discovered: apiModelsAvailable,
        current: state.apiModel,
      }),
    [apiModelsAvailable, state.apiModel],
  );
  const registeredTransformerAliases = useMemo(() => {
    const entries = Array.isArray(state.registeredLocalModels)
      ? state.registeredLocalModels
      : [];
    const aliases = entries
      .map((entry) => {
        const alias = typeof entry?.alias === "string" ? entry.alias.trim() : "";
        if (!alias) return null;
        if (entry?.exists === false) return null;
        const modelType = String(entry?.model_type || "other").toLowerCase();
        if (modelType !== "transformer" && modelType !== "other") return null;
        return alias;
      })
      .filter(Boolean);
    return Array.from(new Set(aliases));
  }, [state.registeredLocalModels]);
  const availableLocalModelSet = useMemo(
    () =>
      new Set(
        [
          ...availableLocalModels,
          ...registeredTransformerAliases,
        ].filter((model) => typeof model === "string" && model.trim()),
      ),
    [availableLocalModels, registeredTransformerAliases],
  );
  const serverInventoryModelSet = useMemo(
    () =>
      new Set(
        serverInventoryModels.filter(
          (model) => typeof model === "string" && model.trim(),
        ).map(normalizeModelId),
      ),
    [serverInventoryModels],
  );
  const localModelOptions = useMemo(() => {
    const base = [
      ...registeredTransformerAliases,
      ...availableLocalModels,
      ...(Array.isArray(suggestedLangModels) ? suggestedLangModels : []),
      ...(Array.isArray(LOCAL_RUNTIME_ENTRIES) ? LOCAL_RUNTIME_ENTRIES : []),
    ];
    const deduped = Array.from(new Set(base));
    const current = state.localModel;
    if (current && !deduped.includes(current)) {
      return [current, ...deduped];
    }
    return deduped;
  }, [state.localModel, registeredTransformerAliases, availableLocalModels]);
  const serverModelOptions = useMemo(() => {
    const base = [
      ...serverInventoryModels,
      ...registeredTransformerAliases,
      ...(Array.isArray(suggestedServerModels) ? suggestedServerModels : []),
    ];
    const deduped = Array.from(new Set(base));
    const current = resolveConcreteModelSelection(state.transformerModel);
    if (current && !deduped.includes(current)) {
      return [current, ...deduped];
    }
    return deduped;
  }, [
    state.transformerModel,
    registeredTransformerAliases,
    serverInventoryModels,
  ]);
  const configuredLocalSelection =
    typeof state.localModel === "string" ? state.localModel.trim() : "";
  const currentServerModel = resolveConcreteModelSelection(state.transformerModel);
  const serverModelWarning = state.backendMode !== "server" ? ""
    : currentServerModel && serverInventoryModels.length && !serverInventoryModelSet.has(normalizeModelId(currentServerModel))
      ? `Requested model ${currentServerModel} is not reported by this endpoint.${serverLoadedModel ? ` The server reports ${serverLoadedModel} loaded.` : ""}`
      : currentServerModel && serverLoadedModel && normalizeModelId(currentServerModel) !== normalizeModelId(serverLoadedModel)
        ? `Requested model: ${currentServerModel}. The server reports ${serverLoadedModel} loaded; it may switch models for this request.`
        : !currentServerModel && serverStatus === "online" && !serverLoadedModel
          ? "This endpoint does not report its default model. Choose a model to make the request explicit."
          : "";
  // Keep centered navigation clear of the wider runtime picker and its feedback.
  const inlineControlsMinWidth =
    (state.backendMode === "server" ? INLINE_SERVER_CONTROLS_MIN_WIDTH : INLINE_CONTROLS_MIN_WIDTH)
    + (serverModelWarning ? 180 : 0)
    + (runtimeSwitchError ? 480 : runtimeSwitchPending ? 160 : 0);
  const selectedModelValue =
    state.backendMode === "server"
      ? currentServerModel
      : state.backendMode === "local" ? configuredLocalSelection
      : resolveModelForMode({
          backendMode: state.backendMode,
          apiModel: state.apiModel,
          transformerModel: state.transformerModel,
          localModel: state.localModel,
        });

  const persistRuntimeSelection = useCallback(async (payload, patch, errorMessage) => {
    if (runtimeSwitchRef.current) return false;
    runtimeSwitchRef.current = true;
    setRuntimeSwitchPending(true);
    setRuntimeSwitchError("");
    try {
      await axios.post("/api/settings", payload);
      setState((prev) => ({ ...prev, ...(typeof patch === "function" ? patch(prev) : patch), runtimeSelectionTouchedAt: Date.now() }));
      return true;
    } catch {
      setRuntimeSwitchError(errorMessage);
      return false;
    } finally {
      runtimeSwitchRef.current = false;
      setRuntimeSwitchPending(false);
    }
  }, [setState]);

  const setBackendMode = async (selection) => {
    if (runtimeSwitchRef.current) return;
    const preset = serverPresets.find((entry) => `server:${entry.id}` === selection);
    const mode = preset ? "server" : selection;
    if (!["api", "local", "server"].includes(mode)) return;
    const endpointChanged = mode === "server" && Boolean(preset) &&
      (preset.id !== state.serverPresetId || preset.base_url !== state.serverUrl);
    const payload = { mode };
    if (mode === "api") {
      if (state.apiModel) {
        payload.openai_model = state.apiModel;
      }
    } else if (mode === "local") {
      Object.assign(payload, buildLocalSettingsPayload(configuredLocalSelection));
      if (!configuredLocalSelection || isLocalRuntimeEntry(configuredLocalSelection)) payload.transformer_model = "";
    } else if (mode === "server") {
      payload.server_url = preset?.base_url || state.serverUrl || "";
      payload.server_preset_id = preset?.id || "";
      if (endpointChanged || state.backendMode === "local") payload.transformer_model = "";
    }
    const switched = await persistRuntimeSelection(payload, {
        backendMode: mode,
        ...(mode === "server" ? { serverUrl: payload.server_url, serverPresetId: payload.server_preset_id } : {}),
        ...(Object.prototype.hasOwnProperty.call(payload, "transformer_model") ? { transformerModel: payload.transformer_model } : {}),
        ...(endpointChanged ? { serverModelDetails: [], serverInventorySource: "", serverLoadedModel: "" } : {}),
      }, "Could not confirm the runtime switch. Check the connection and retry.");
    if (switched) {
      setCustomEndpointEditing(selection === "server");
      if (endpointChanged) {
        setServerInventoryModels([]);
        setServerLoadedModel("");
      }
    }
  };

  const approvalModeIndex = APPROVAL_LEVEL_OPTIONS.findIndex(
    (option) => option.value === state.approvalLevel,
  );
  const approvalMode =
    APPROVAL_LEVEL_OPTIONS[approvalModeIndex] || APPROVAL_LEVEL_OPTIONS[0];
  const ApprovalIcon = approvalMode.Icon;
  const nextApprovalMode =
    APPROVAL_LEVEL_OPTIONS[
      approvalModeIndex < 0 ? 0 : (approvalModeIndex + 1) % APPROVAL_LEVEL_OPTIONS.length
    ];

  const toggleApprovalMode = () => {
    setState((prev) => ({ ...prev, approvalLevel: nextApprovalMode.value }));
  };

  const toggleTheme = () => {
    setState((prev) => ({
      ...prev,
      theme: prev.theme === "dark" ? "light" : "dark",
    }));
  };

  const renderThemeToggle = () => {
    const actionLabel =
      state.theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
    return (
      <button
        type="button"
        className="topbar-theme-toggle"
        onClick={toggleTheme}
        aria-label={actionLabel}
        title={actionLabel}
      >
      {state.theme === "dark" ? (
        // Moon icon (show current state)
        <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <path d="M21 12.79A9 9 0 1111.21 3 7 7 0 0021 12.79z" />
        </svg>
      ) : (
        // Sun icon (show current state)
        <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <path d="M6.76 4.84l-1.8-1.79-1.41 1.41 1.79 1.8 1.42-1.42zm10.45 12.02l1.79 1.8 1.41-1.41-1.8-1.79-1.4 1.4zM12 4V1h-0v3h0zm0 19v-3h0v3h0zM4 12H1v0h3v0zm19 0h-3v0h3v0zM6.76 19.16l-1.42 1.42-1.79-1.8 1.41-1.41 1.8 1.79zM17.24 4.84l1.4-1.4 1.8 1.79-1.41 1.41-1.79-1.8zM12 7a5 5 0 100 10 5 5 0 000-10z" />
        </svg>
      )}
      </button>
    );
  };

  const renderPrimaryControls = () => (
    <>
      <Link
        to="/settings"
        className="status-indicator"
        title={statusIndicatorTitle}
        aria-label="Backend status"
      >
        <span className={`status-dot ${statusDotClass}`} aria-hidden="true" />
      </Link>
      <Link
        to="/settings"
        className="status-indicator"
        title={wsStatusTitle}
        aria-label={wsStatusTitle}
      >
        <span
          className={`status-dot ${
            state.wsStatus === "online"
              ? "ok"
              : state.wsStatus === "loading"
                ? "warn"
                : "err"
          }`}
          aria-hidden="true"
        />
      </Link>
      {state.backendMode === "server" && !activeServerPreset && (
        <input
          className="server-ip-input"
          type="text"
          inputMode="url"
          placeholder="server/lan url"
          value={serverUrlDraft}
          disabled={runtimeSwitchPending}
          onChange={(event) => setServerUrlDraft(event.target.value)}
          onBlur={(event) => {
            const value = (event.currentTarget.value || "").trim();
            if (value === state.serverUrl && !state.serverPresetId) return;
            void persistRuntimeSelection({ server_url: value, server_preset_id: "", transformer_model: "" },
              { serverUrl: value, serverPresetId: "", transformerModel: "", serverModelDetails: [], serverLoadedModel: "", serverInventorySource: "" },
              "Could not confirm the endpoint change. Check the connection and retry.");
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.currentTarget.blur();
            }
          }}
          title="Server/LAN URL"
          aria-label="Server/LAN URL"
        />
      )}
      {activeServerTrustWarning && (
        <Link
          to="/settings"
          className="status-indicator"
          title={activeServerTrustWarning}
          aria-label={activeServerTrustWarning}
        >
          <span className="status-dot warn" aria-hidden="true" />
        </Link>
      )}
      <select
        className="runtime-select"
        value={runtimeSelection}
        onChange={(event) => setBackendMode(event.target.value)}
        disabled={runtimeSwitchPending}
        aria-label="Backend mode"
        title="Choose runtime"
      >
        <option value="api">API</option>
        <option value="local">Local (on-device)</option>
        {serverPresets.map((preset) => <option key={preset.id} value={`server:${preset.id}`} disabled={!preset.base_url}>
          {preset.provider === "tinker" ? `TML · ${preset.name}` : preset.name}
        </option>)}
        <option value="server">Server / custom endpoint</option>
      </select>
      <select
        className="model-select"
        value={selectedModelValue}
        onChange={handleModelChange}
        disabled={runtimeSwitchPending}
        aria-label="Model"
        title={serverModelWarning || "Select model"}
      >
        {state.backendMode === "api" ? (
          <>
            <optgroup label={apiModelGroups.source === "discovered" ? "available" : "defaults"}>
              {apiModelGroups.defaults.map((m) => {
                const disabled =
                  apiModelsAvailableSet.size > 0 && !apiModelsAvailableSet.has(m);
                const displayLabel = formatApiModelLabel(m, {
                  aliases: apiModelAliases,
                  availableModels: apiModelsAvailable,
                  catalog: apiModelCatalog,
                });
                const label = disabled
                  ? `${displayLabel || m} (unavailable)`
                  : displayLabel || m;
                return (
                  <option key={m} value={m} disabled={disabled}>
                    {label}
                  </option>
                );
              })}
            </optgroup>
            {apiModelGroups.extras.length > 0 && (
              <optgroup
                label="current selection"
              >
                {apiModelGroups.extras.map((m) => (
                  <option key={m} value={m}>
                    {formatApiModelLabel(m, {
                      aliases: apiModelAliases,
                      availableModels: apiModelsAvailable,
                      catalog: apiModelCatalog,
                    }) || m}
                  </option>
                ))}
              </optgroup>
            )}
          </>
        ) : (
          <>
            {state.backendMode === "server" && (
              <option value="">{serverLoadedModel ? `server default · ${serverLoadedModel}` : "server default (unreported)"}</option>
            )}
            {state.backendMode === "local" && !configuredLocalSelection && <option value="">Choose local model</option>}
            {(state.backendMode === "server" ? serverModelOptions : localModelOptions).map(
              (m) => {
                const displayLabel =
                  state.backendMode === "local" && isLocalRuntimeEntry(m)
                    ? formatLocalRuntimeLabel(m)
                    : m;
                const available =
                  state.backendMode === "server"
                    ? serverInventoryModelSet.has(normalizeModelId(m))
                    : availableLocalModelSet.has(m) && !isLocalRuntimeEntry(m);
                return (
                  <option key={m} value={m}>
                    {available ? `${MODEL_AVAILABLE_PIP} ${displayLabel}` : displayLabel}
                  </option>
                );
              },
            )}
          </>
        )}
      </select>
      {serverModelWarning && <span className="runtime-model-warning" role="status" title={serverModelWarning} aria-label={serverModelWarning}>
        <span className="status-dot warn" aria-hidden="true" /> Check model
      </span>}
      {runtimeSwitchPending && <span className="runtime-selection-message" role="status">Switching…</span>}
      {runtimeSwitchError && <span className="runtime-selection-message" role="alert">{runtimeSwitchError}</span>}
    </>
  );

  const renderApprovalToggle = () => (
    <IconAction
      className="approval-chip"
      onClick={toggleApprovalMode}
      label={`Approval mode: ${approvalMode.label}`}
      tooltip={`Approval mode: ${approvalMode.label}. Activate to switch to ${nextApprovalMode.label}.`}
    >
      <ApprovalIcon />
    </IconAction>
  );

  const startNewChatSession = () => {
    const timestamp = Date.now();
    const newId = `sess-${timestamp}`;
    setState((prev) => ({
      ...prev,
      conversation: [],
      conversationTrimMeta: null,
      history: [],
      sessionId: newId,
      sessionName: generateDefaultSessionName(timestamp),
    }));
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("float:new-chat"));
    }
  };

  const handleModelChange = async (e) => {
    const value = e.target.value;
    if (runtimeSwitchRef.current) return;
    const mode = state.backendMode;
    const payload = mode === "api" ? { openai_model: value }
      : mode === "local" ? buildLocalSettingsPayload(value) : { transformer_model: value };
    const patch = mode === "api" ? { apiModel: value } : mode === "local"
      ? { localModel: value, transformerModel: isLocalRuntimeEntry(value) ? "" : value }
      : { transformerModel: value };
    if (mode === "server" && !value) adoptedServerModelRef.current = "";
    await persistRuntimeSelection(payload, patch, "Could not confirm the model change. Check the connection and retry.");
  };

  // derive a status color for the status dot
  const normalizedApiStatus = useMemo(() => {
    if (state.backendMode !== "api") return state.apiStatus || "loading";
    const provider = state.apiProviderStatus;
    if (!provider || ["online", "bypassed", "unknown"].includes(provider)) {
      return state.apiStatus || "loading";
    }
    if (state.apiStatus === "offline") return "offline";
    return "degraded";
  }, [state.backendMode, state.apiStatus, state.apiProviderStatus]);

  const statusForMode = useMemo(() => {
    if (state.backendMode === "api") return normalizedApiStatus;
    if (state.backendMode === "server") return serverStatus;
    return localStatus;
  }, [state.backendMode, normalizedApiStatus, serverStatus, localStatus]);

  const displayDeviceName = useMemo(() => {
    const list = Array.isArray(state.devices) ? state.devices : [];
    if (state.inferenceDevice) {
      const match = list.find(
        (device) =>
          device &&
          (device.id === state.inferenceDevice ||
            device.name === state.inferenceDevice),
      );
      if (match) {
        return match.name || match.id || "";
      }
    }
    if (state.defaultDevice && typeof state.defaultDevice === "object") {
      return state.defaultDevice.name || state.defaultDevice.id || "";
    }
    return "";
  }, [state.devices, state.inferenceDevice, state.defaultDevice]);

  const friendlyLocalStatus = localStatus === "online" ? "ready" : localStatus;

  const providerNote = useMemo(() => {
    const value = (state.apiProviderStatus || "").toLowerCase();
    if (!value || ["online", "bypassed", "unknown"].includes(value)) return "";
    if (value === "unconfigured") return "provider missing key";
    if (value === "unauthorized") return "provider unauthorized";
    if (value === "unreachable") return "provider unreachable";
    if (value === "offline") return "provider offline";
    if (value === "error") return "provider error";
    return `provider ${value}`;
  }, [state.apiProviderStatus]);

  const statusIndicatorTitle = useMemo(() => {
    if (state.backendMode === "api") {
      const extra = providerNote ? ` (${providerNote})` : "";
      return `Cloud API: ${normalizedApiStatus}${extra}`;
    }
    if (state.backendMode === "server") {
      return `Server/LAN: ${serverStatus}`;
    }
    const suffix = displayDeviceName ? ` (${displayDeviceName})` : "";
    return `Local (on-device): ${friendlyLocalStatus}${suffix}`;
  }, [
    state.backendMode,
    normalizedApiStatus,
    providerNote,
    serverStatus,
    friendlyLocalStatus,
    displayDeviceName,
  ]);

  const wsStatusTitle = useMemo(() => {
    const parts = [`WS: ${state.wsStatus}`];
    const lastEventAgo = formatRelativeTime(state.wsLastEventAt);
    const lastEventClock = formatClockTime(state.wsLastEventAt);
    if (lastEventAgo) {
      parts.push(
        `last event ${lastEventClock ? `${lastEventAgo} (${lastEventClock})` : lastEventAgo}`,
      );
    }
    if (state.wsLastError) {
      const errAgo = formatRelativeTime(state.wsLastErrorAt);
      const errClock = formatClockTime(state.wsLastErrorAt);
      const when =
        errAgo && errClock
          ? `${errAgo} (${errClock})`
          : errAgo || errClock || "";
      const truncatedError =
        state.wsLastError.length > 160
          ? `${state.wsLastError.slice(0, 157)}...`
          : state.wsLastError;
      parts.push(`error${when ? ` ${when}` : ""}: ${truncatedError}`);
    }
    return parts.join(" \u2022 ");
  }, [state.wsStatus, state.wsLastEventAt, state.wsLastError, state.wsLastErrorAt]);

  const statusDotClass =
    statusForMode === "online"
      ? "ok"
      : statusForMode === "loading" || statusForMode === "degraded"
      ? "warn"
      : "err";

  useEffect(() => {
    let canceled = false;
    const shouldFetchDevices =
      !(Array.isArray(state.devices) && state.devices.length > 0) ||
      !state.defaultDevice;
    if (!shouldFetchDevices) {
      return undefined;
    }
    const fetchDevices = async () => {
      try {
        const resp = await axios.get("/api/settings");
        if (canceled) return;
        const data = resp.data || {};
        const devices = Array.isArray(data.devices) ? data.devices : null;
        const defaultDevice = data.default_device || null;
        if (!devices && !defaultDevice) return;
        setState((prev) => ({
          ...prev,
          devices: devices || prev.devices || [],
          defaultDevice: defaultDevice || prev.defaultDevice || null,
          inferenceDevice:
            data.inference_device ||
            prev.inferenceDevice ||
            (defaultDevice
              ? defaultDevice.id || defaultDevice.name
              : prev.inferenceDevice),
        }));
      } catch {
        // Ignore device detection failures; tooltip will omit device name.
      }
    };
    fetchDevices();
    return () => {
      canceled = true;
    };
  }, [state.devices, state.defaultDevice, setState]);

  // Load registered aliases once so Local/Server dropdowns include custom entries.
  useEffect(() => {
    let canceled = false;
    const fetchRegistered = async () => {
      try {
        const response = await axios.get("/api/models/registered");
        if (canceled) return;
        const entries = Array.isArray(response?.data?.models)
          ? response.data.models
          : [];
        setState((prev) => ({ ...prev, registeredLocalModels: entries }));
      } catch {
        // Ignore fetch failures; TopBar will keep the last known options.
      }
    };
    fetchRegistered();
    return () => {
      canceled = true;
    };
  }, [setState]);

  // Load local transformer inventory once so downloaded/registered models surface in the picker.
  useEffect(() => {
    let canceled = false;
    const fetchAvailableLocalModels = async () => {
      try {
        const response = await axios.get("/api/transformers/models");
        if (canceled) return;
        const models = Array.isArray(response?.data?.models)
          ? response.data.models
          : [];
        setAvailableLocalModels(models);
      } catch {
        if (!canceled) {
          setAvailableLocalModels([]);
        }
      }
    };
    fetchAvailableLocalModels();
    return () => {
      canceled = true;
    };
  }, []);

  // Probe server/LAN model inventory through the backend to avoid browser CORS gaps.
  useEffect(() => {
    let aborted = false;
    setServerInventoryModels([]);
    setServerLoadedModel("");
    setServerInventoryIdentity("");
    setState((prev) => !prev.serverLoadedModel && !prev.serverModelDetails?.length && !prev.serverInventorySource ? prev : ({
      ...prev, serverLoadedModel: "", serverModelDetails: [], serverInventorySource: "",
    }));
    const check = async () => {
      if (!state.serverUrl) {
        setServerStatus("offline");
        setServerInventoryModels([]);
        setServerLoadedModel("");
        setState((prev) => ({
          ...prev,
          serverModelDetails: [],
          serverInventorySource: "",
          serverLoadedModel: "",
        }));
        return;
      }
      try {
        setServerStatus("loading");
        const response = await axios.get("/api/llm/server/models", {
          params: { server_url: state.serverUrl, ...(state.serverPresetId ? { preset_id: state.serverPresetId } : {}) },
        });
        if (aborted) return;
        const models = Array.isArray(response?.data?.models)
          ? response.data.models
          : [];
        const loadedModel =
          typeof response?.data?.loaded_model === "string"
            ? response.data.loaded_model.trim()
            : "";
        const modelDetails = Array.isArray(response?.data?.model_details)
          ? response.data.model_details
          : [];
        const inventorySource =
          typeof response?.data?.inventory_source === "string"
            ? response.data.inventory_source.trim()
            : "";
        setServerInventoryModels(models);
        setServerLoadedModel(loadedModel);
        setServerInventoryIdentity(JSON.stringify([state.serverUrl, state.serverPresetId || ""]));
        setState((prev) => prev.backendMode !== "server" || prev.serverUrl !== state.serverUrl || prev.serverPresetId !== state.serverPresetId ? prev : ({
          ...prev,
          serverModelDetails: modelDetails,
          serverInventorySource: inventorySource,
          serverLoadedModel: loadedModel,
        }));
        setServerStatus(response?.data?.reachable || models.length ? "online" : "offline");
      } catch {
        if (!aborted) {
          setServerStatus("offline");
          setServerInventoryModels([]);
          setServerLoadedModel("");
          setState((prev) => ({
            ...prev,
            serverModelDetails: [],
            serverInventorySource: "",
            serverLoadedModel: "",
          }));
        }
      }
    };
    if (state.backendMode === "server") {
      check();
    } else {
      setServerInventoryModels([]);
      setServerLoadedModel("");
    }
    return () => {
      aborted = true;
    };
  }, [state.backendMode, state.serverUrl, state.serverPresetId, setState]);

  useEffect(() => {
    if (state.backendMode !== "server" || currentServerModel || !serverLoadedModel || runtimeSwitchPending ||
      serverInventoryIdentity !== JSON.stringify([state.serverUrl, state.serverPresetId || ""])) return;
    const identity = `${state.serverUrl}|${state.serverPresetId || ""}|${serverLoadedModel}`;
    if (adoptedServerModelRef.current === identity) return;
    adoptedServerModelRef.current = identity;
    // Send a confirmed concrete model even when the endpoint rejects an empty model.
    void persistRuntimeSelection({ transformer_model: serverLoadedModel }, (prev) =>
      prev.backendMode === "server" && prev.serverUrl === state.serverUrl && prev.serverPresetId === state.serverPresetId &&
      !resolveConcreteModelSelection(prev.transformerModel) ? { transformerModel: serverLoadedModel } : {},
    "Could not save the server's reported model. Choose a model before sending.");
  }, [state.backendMode, state.serverUrl, state.serverPresetId, currentServerModel, serverLoadedModel, serverInventoryIdentity, runtimeSwitchPending, persistRuntimeSelection]);

  // Resolve local model readiness by checking backend for model presence
  useEffect(() => {
    let canceled = false;
    let pollId = null;
    let isInitialCheck = true;
    const checkLocal = async () => {
      const modelName = state.localModel;
      if (!modelName) {
        setLocalStatus("offline");
        return;
      }
      try {
        if (isInitialCheck) {
          setLocalStatus("loading");
        }
        if (isLocalRuntimeEntry(modelName)) {
          const providerResp = await axios.get(
            isInitialCheck ? "/api/llm/provider/models" : "/api/llm/provider/status",
            {
              params: isInitialCheck
                ? { provider: normalizeModelId(modelName) }
                : { provider: normalizeModelId(modelName), quick: true },
            },
          );
          const runtime =
            providerResp?.data?.runtime && typeof providerResp.data.runtime === "object"
              ? providerResp.data.runtime
              : {};
          if (canceled) return;
          setLocalStatus(resolveProviderRuntimeHealth(runtime));
          isInitialCheck = false;
          return;
        }
        const catalogModel = resolveLocalCatalogModelId(modelName);
        const resp = await axios.get(
          `/api/models/verify/${encodeURIComponent(catalogModel)}`,
        );
        if (canceled) return;
        const data = resp.data || {};
        if (data.verified) {
          setLocalStatus("online");
        } else if (data.exists) {
          setLocalStatus("degraded");
        } else {
          setLocalStatus("offline");
        }
        isInitialCheck = false;
      } catch {
        if (!canceled) setLocalStatus("offline");
      } finally {
        isInitialCheck = false;
      }
    };
    if (state.backendMode === "local") {
      checkLocal();
      if (isLocalRuntimeEntry(state.localModel)) {
        pollId = window.setInterval(() => {
          checkLocal();
        }, LOCAL_PROVIDER_STATUS_POLL_MS);
      }
    } else {
      setLocalStatus("offline");
    }
    return () => {
      canceled = true;
      if (pollId) {
        window.clearInterval(pollId);
      }
    };
  }, [state.backendMode, state.localModel]);

  useLayoutEffect(() => {
    const topbar = topbarRef.current;
    const mobile = window.matchMedia?.(mobileTopbarQuery);
    const updateLayout = () => {
      if (mobile?.matches) {
        setTopbarLayout("mobile");
      } else {
        const width = topbar.clientWidth;
        setTopbarLayout(width > 0 && width < inlineControlsMinWidth ? "compact" : "inline");
      }
    };
    updateLayout();
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(updateLayout) : null;
    observer?.observe(topbar);
    mobile?.addEventListener?.("change", updateLayout);
    return () => {
      observer?.disconnect();
      mobile?.removeEventListener?.("change", updateLayout);
    };
  }, [inlineControlsMinWidth]);

  useEffect(() => {
    setIsCompactControlsOpen(false);
  }, [isCompactTopbar, location.pathname]);

  useEffect(() => {
    // Feedback must stay visible when it moves the controls into the menu.
    if (isCompactTopbar && (serverModelWarning || runtimeSwitchPending || runtimeSwitchError)) {
      setIsCompactControlsOpen(true);
    }
  }, [isCompactTopbar, serverModelWarning, runtimeSwitchPending, runtimeSwitchError]);

  return (
    <AppBar
      position="fixed"
      color="transparent"
      elevation={0}
      className="topbar-appbar"
      sx={{ zIndex: showCompactControls ? "var(--layer-popover)" : "var(--layer-header)" }}
    >
      <Toolbar className="topbar-toolbar">
        <div className="topbar-inner topbar-content center-rail" ref={topbarRef}>
          <span className="session-name" title={state.sessionName}>{state.sessionName}</span>
          <Tabs
            value={currentTab}
            textColor="inherit"
            className="topbar-tabs"
            variant="scrollable"
            scrollButtons="auto"
            allowScrollButtonsMobile
            aria-label="Main navigation"
          >
            <Tab
              label="chat"
              value="/"
              component={Link}
              to="/"
              disableRipple
              onDoubleClick={startNewChatSession}
            />
            <Tab
              label="knowledge"
              value="/knowledge"
              component={Link}
              to="/knowledge"
              disableRipple
            />
            <Tab
              label="settings"
              value="/settings"
              component={Link}
              to="/settings"
              disableRipple
            />
          </Tabs>
          <div className="topbar-actions">
            {isCompactTopbar ? (
              <button
                type="button"
                className={`topbar-theme-toggle topbar-compact-menu-toggle${isCompactControlsOpen ? " open" : ""}`}
                onClick={() => setIsCompactControlsOpen((prev) => !prev)}
                aria-label="Toggle inference controls"
                aria-expanded={isCompactControlsOpen}
                aria-controls="topbar-compact-controls"
                title="Toggle inference controls"
              >
                <span className="topbar-compact-menu-icon" aria-hidden="true">&#9662;</span>
              </button>
            ) : renderPrimaryControls()}
            {topbarLayout !== "mobile" && renderApprovalToggle()}
            {renderThemeToggle()}
          </div>
        </div>
      </Toolbar>
      {showCompactControls ? (
        <div className="topbar-compact-controls-wrap">
          <div
            id="topbar-compact-controls"
            className="topbar-compact-controls-popover"
          >
            <div className="topbar-compact-controls-row">
              {renderPrimaryControls()}
              {topbarLayout === "mobile" && renderApprovalToggle()}
            </div>
          </div>
        </div>
      ) : null}
    </AppBar>
  );
};

export default TopBar;

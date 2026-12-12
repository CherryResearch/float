import React, {
  createContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import "./style.css"; // Global styles
import "./styles/theme.css";
import axios from "axios";
import { ensureServiceWorker } from "./utils/push";
import { normalizeSpeakerVolume } from "./utils/liveVoiceSession";
import { useUserSettingsSync } from "./hooks/useUserSettingsSync";
import {
  clearMissingConversationHydrationState,
  createConversationHydrationGate,
  getConversationHydrationRetryDelay,
  hasUnacknowledgedClientOutboxTurn,
  mergeCanonicalConversationWithLocalChanges,
  shouldResumeMissingConversationAutosave,
} from "./utils/conversationPersistence";
import {
  CONVERSATION_WINDOW_STORAGE_KEY,
  debugLog,
  getConversationTrimMeta,
  trimConversationMessagesForDom,
} from "./utils/proxy";
import { buildHistoryFromConversation } from "./utils/conversationHistory";
import { shouldRefreshProviderModels } from "./utils/providerProbe";
import { normalizeServerPresets } from "./utils/serverPresets";
import { isGptOssModel, isLocalRuntimeEntry } from "./utils/modelUtils";
import ReactDOM from "react-dom/client";
import App from "./components/App"; // Clean import path
import { ThemeProvider, createTheme } from "@mui/material/styles";
import CssBaseline from "@mui/material/CssBaseline";
import {
  applyVisualTheme,
  DEFAULT_VISUAL_THEME,
  getMuiPaletteOptions,
  normalizeVisualTheme,
  registerCustomThemes,
} from "./theme";
import {
  normalizeToolDisplayMode,
  normalizeToolLinkBehavior,
} from "./utils/toolDisplayModes";
import { normalizeThinkingMode } from "./utils/reasoningEffort";
import {
  normalizeCustomOutputTokens,
  normalizeOutputTokenMode,
  normalizeTemperature,
} from "./utils/generationLimits";

// Generate a default conversation name like "New Chat 2024-05-01 13:37"
const generateDefaultName = (timestamp = Date.now()) => {
  const date = new Date(timestamp);
  const pad = (n) => String(n).padStart(2, "0");
  return `New Chat ${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(
    date.getDate(),
  )} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
};

// Derive a default name from a session id if it follows the `sess-<ts>` pattern
const defaultNameFromId = (id) => {
  const match = /^sess-(\d+)$/.exec(id || "");
  if (match) {
    return generateDefaultName(parseInt(match[1], 10));
  }
  return generateDefaultName();
};

const parseStoredInt = (value) => {
  if (value == null || value === "") return null;
  const parsed = parseInt(value, 10);
  return Number.isNaN(parsed) ? null : parsed;
};

const parseStoredConversationWindow = (value) => {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value);
    return parsed && typeof parsed === "object" && parsed.truncated ? parsed : null;
  } catch {
    return null;
  }
};

const parseStoredConversation = (value, storedWindow = null) => {
  if (!value) return { messages: [], trimMeta: null };
  try {
    const parsed = JSON.parse(value);
    if (!Array.isArray(parsed)) return { messages: [], trimMeta: null };
    const trimmed = trimConversationMessagesForDom(parsed, { source: "localStorage" });
    return {
      messages: trimmed.messages,
      trimMeta: storedWindow || trimmed.meta,
    };
  } catch {
    return { messages: [], trimMeta: null };
  }
};

const parseStoredJsonArray = (value) => {
  if (!value) return [];
  try {
    const parsed = JSON.parse(value);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
};

const parseStoredThemes = (value) => {
  if (!value) return [];
  try {
    const parsed = JSON.parse(value);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
};

const normalizeBackendMode = (value) => {
  const raw = String(value || "").trim().toLowerCase();
  if (raw === "local-cloud" || raw === "cloud") return "server";
  if (raw === "local-small" || raw === "local-static") return "local";
  if (raw === "local" || raw === "server" || raw === "api") return raw;
  return "api";
};

const RUNTIME_SELECTION_PROTECTION_MS = 6000;

const normalizeHarmonyFormatMode = (value, fallback = "auto") => {
  const raw = String(value || "").trim().toLowerCase();
  if (raw === "auto" || raw === "enabled" || raw === "disabled") return raw;
  if (raw === "true" || raw === "1" || raw === "yes" || raw === "on") {
    return "enabled";
  }
  if (raw === "false" || raw === "0" || raw === "no" || raw === "off") {
    return "disabled";
  }
  return fallback === "enabled" || fallback === "disabled" ? fallback : "auto";
};

const isHarmonyPreferred = (...models) => {
  try {
    return models
      .filter(Boolean)
      .map((model) => String(model).toLowerCase())
      .some((m) => isGptOssModel(m));
  } catch {
    return false;
  }
};

const resolveHarmonyFormat = (mode, ...models) => {
  const normalized = normalizeHarmonyFormatMode(mode);
  if (normalized === "disabled") return false;
  if (normalized === "enabled") return true;
  return isHarmonyPreferred(...models);
};

const applyBackendRuntimeSelection = (prev, data = {}) => {
  const runtimeTouchedAt = Number(prev.runtimeSelectionTouchedAt || 0);
  if (
    runtimeTouchedAt > 0 &&
    Date.now() - runtimeTouchedAt < RUNTIME_SELECTION_PROTECTION_MS
  ) {
    return prev;
  }
  const next = { ...prev };
  let changed = false;
  const nextBackendMode = normalizeBackendMode(data.mode || prev.backendMode);
  if (nextBackendMode !== prev.backendMode) {
    next.backendMode = nextBackendMode;
    changed = true;
  }
  const incomingApiModel =
    typeof data.model === "string" && data.model.trim() ? data.model.trim() : "";
  if (incomingApiModel && incomingApiModel !== prev.apiModel) {
    next.apiModel = incomingApiModel;
    changed = true;
  }
  if (typeof data.server_url === "string" && data.server_url !== prev.serverUrl) {
    next.serverUrl = data.server_url;
    changed = true;
  }
  if (typeof data.server_preset_id === "string" && data.server_preset_id !== prev.serverPresetId) {
    next.serverPresetId = data.server_preset_id;
    changed = true;
  }
  const incomingTransformer =
    typeof data.transformer_model === "string" ? data.transformer_model.trim() : "";
  if (nextBackendMode === "local" && isLocalRuntimeEntry(data.local_provider) &&
    (!incomingTransformer || isLocalRuntimeEntry(incomingTransformer))) {
    const provider = data.local_provider.trim().toLowerCase();
    if (prev.localModel !== provider || prev.transformerModel !== "") {
      next.localModel = provider;
      next.transformerModel = "";
      changed = true;
    }
  } else if (nextBackendMode === "local" && incomingTransformer) {
    if (incomingTransformer !== prev.localModel) {
      next.localModel = incomingTransformer;
      changed = true;
    }
    if (
      !isLocalRuntimeEntry(incomingTransformer) &&
      incomingTransformer !== prev.transformerModel
    ) {
      next.transformerModel = incomingTransformer;
      changed = true;
    }
  } else if (
    nextBackendMode === "server" &&
    typeof data.transformer_model === "string" &&
    !isLocalRuntimeEntry(incomingTransformer) &&
    incomingTransformer !== prev.transformerModel
  ) {
    next.transformerModel = incomingTransformer;
    changed = true;
  }
  return changed ? next : prev;
};

// Create a Context for the global state
export const GlobalContext = createContext();

// Create a Provider component
export const GlobalProvider = ({ children }) => {
  const [state, setState] = useState(() => {
    const storedConversation = localStorage.getItem("conversation");
    const storedConversationWindow = parseStoredConversationWindow(
      localStorage.getItem(CONVERSATION_WINDOW_STORAGE_KEY),
    );
    const storedConversationSnapshot = parseStoredConversation(
      storedConversation,
      storedConversationWindow,
    );
    const storedSessionId = localStorage.getItem("sessionId");
    const storedLevel = localStorage.getItem("approvalLevel") || "all";
    const storedTheme = localStorage.getItem("theme") || "light";
    const storedCustomThemes = parseStoredThemes(localStorage.getItem("customThemes"));
    registerCustomThemes(storedCustomThemes);
    const storedVisualTheme = normalizeVisualTheme(
      localStorage.getItem("visualTheme") || DEFAULT_VISUAL_THEME,
    );
    const storedBackendModeRaw =
      localStorage.getItem("backendMode") || "api";
    const storedBackendMode = normalizeBackendMode(storedBackendModeRaw);
    const storedApiModel = localStorage.getItem("apiModel") || "chat-latest";
    const storedLocalModel =
      localStorage.getItem("localModel") || "";
    const storedTransformerModel =
      localStorage.getItem("transformerModel") || "";
    const storedStaticModel =
      localStorage.getItem("staticModel") || "gpt-5.4-mini";
    const storedHarmonyFormatRaw = localStorage.getItem("harmonyFormat");
    const storedHarmonyModeRaw = localStorage.getItem("harmonyFormatMode");
    const legacyHarmonyTouched = localStorage.getItem("harmonyTouched") === "true";
    const storedHarmonyFormatMode = normalizeHarmonyFormatMode(
      storedHarmonyModeRaw ||
        (legacyHarmonyTouched
          ? storedHarmonyFormatRaw === "false"
            ? "disabled"
            : "enabled"
          : "auto"),
    );
    const storedServerUrl = localStorage.getItem("serverUrl") || "";
    const storedSttModel = localStorage.getItem("sttModel") || "whisper-1";
    const storedTtsModel = localStorage.getItem("ttsModel") || "tts-1";
    const storedVoiceModel = localStorage.getItem("voiceModel") || "alloy";
    const storedLiveTranscriptEnabledRaw = localStorage.getItem(
      "liveTranscriptEnabled",
    );
    const storedLiveTranscriptEnabled =
      storedLiveTranscriptEnabledRaw == null
        ? true
        : storedLiveTranscriptEnabledRaw === "true";
    const storedLiveCameraDefaultEnabledRaw = localStorage.getItem(
      "liveCameraDefaultEnabled",
    );
    const storedLiveCameraDefaultEnabled =
      storedLiveCameraDefaultEnabledRaw === "true";
    const storedWorkflowProfile =
      localStorage.getItem("workflowProfile") || "default";
    const storedCaptureRetentionDays =
      parseStoredInt(localStorage.getItem("captureRetentionDays")) ?? 7;
    const storedCaptureDefaultSensitivity =
      localStorage.getItem("captureDefaultSensitivity") || "personal";
    const storedCaptureAllowModelRawImageAccessRaw = localStorage.getItem(
      "captureAllowModelRawImageAccess",
    );
    const storedCaptureAllowModelRawImageAccess =
      storedCaptureAllowModelRawImageAccessRaw == null
        ? true
        : storedCaptureAllowModelRawImageAccessRaw === "true";
    const storedCaptureAllowSummaryFallbackRaw = localStorage.getItem(
      "captureAllowSummaryFallback",
    );
    const storedCaptureAllowSummaryFallback =
      storedCaptureAllowSummaryFallbackRaw == null
        ? true
        : storedCaptureAllowSummaryFallbackRaw === "true";
    const storedEnabledWorkflowModules = parseStoredJsonArray(
      localStorage.getItem("enabledWorkflowModules"),
    );
    const storedUserTimezone = localStorage.getItem("userTimezone") || "";
    const storedPreferredMicDeviceId =
      localStorage.getItem("preferredMicDeviceId") || "";
    const storedPreferredCameraDeviceId =
      localStorage.getItem("preferredCameraDeviceId") || "";
    const storedMicInputGain =
      parseFloat(localStorage.getItem("micInputGain") || "1") || 1;
    const storedOutputVolume = normalizeSpeakerVolume(localStorage.getItem("outputVolume"));
    const storedVisionModel =
      localStorage.getItem("visionModel") || "google/paligemma2-3b-pt-224";
    const storedMaxContextLength =
      parseInt(localStorage.getItem("maxContextLength") || "2048", 10);
    const storedKvCache = localStorage.getItem("kvCache") !== "false";
    const storedRamSwap = localStorage.getItem("ramSwap") === "true";
    const storedWsLastEventAt = parseStoredInt(localStorage.getItem("wsLastEventAt"));
    const storedWsLastErrorAt = parseStoredInt(localStorage.getItem("wsLastErrorAt"));
    const storedWsLastError = localStorage.getItem("wsLastError") || "";
    const storedRequestTimeoutSec = parseStoredInt(localStorage.getItem("requestTimeoutSec"));
    const storedStreamIdleTimeoutSec = parseStoredInt(localStorage.getItem("streamIdleTimeoutSec"));
    const storedToolDisplayMode = normalizeToolDisplayMode(
      localStorage.getItem("toolDisplayMode"),
    );
    const storedToolLinkBehavior = normalizeToolLinkBehavior(
      localStorage.getItem("toolLinkBehavior"),
    );
    const storedThinkingMode = normalizeThinkingMode(
      localStorage.getItem("thinkingMode"),
    );
    const storedOutputTokenMode = normalizeOutputTokenMode(
      localStorage.getItem("outputTokenMode"),
    );
    const storedCustomOutputTokens = normalizeCustomOutputTokens(
      localStorage.getItem("customOutputTokens"),
    );
    const storedTextRagEnabled = localStorage.getItem("textRagEnabled") !== "false";
    const storedVisionRagEnabled = localStorage.getItem("visionRagEnabled") !== "false";
    const storedRagEmbeddingModel =
      localStorage.getItem("ragEmbeddingModel") || "local:all-MiniLM-L6-v2";
    const storedRagClipModel = localStorage.getItem("ragClipModel") || "ViT-B-32";
    const initialSessionId = storedSessionId || `sess-${Date.now()}`;
    const storedSessionName = localStorage.getItem("sessionName");

    const initialHarmonyFormat = resolveHarmonyFormat(
      storedHarmonyFormatMode,
      storedTransformerModel,
      storedApiModel,
    );

    const initialHistory = buildHistoryFromConversation(
      storedConversationSnapshot.messages,
    );

    return {
      context: null, // Initial state for model context
      conversation: storedConversationSnapshot.messages,
      conversationTrimMeta: storedConversationSnapshot.trimMeta,
      history: initialHistory,
      sessionId: initialSessionId,
      sessionName: storedSessionName || defaultNameFromId(initialSessionId),
      approvalLevel: storedLevel,
      theme: storedTheme,
      visualTheme: storedVisualTheme,
      backendMode: storedBackendMode,
      apiModel: storedApiModel,
      apiModels: [],
      apiModelAliases: {},
      apiModelCatalog: [],
      apiModelsUpdatedAt: null,
      registeredLocalModels: [],
      serverModelDetails: [],
      serverInventorySource: "",
      serverLoadedModel: "",
      serverPresets: [],
      serverPresetId: "",
      localModel: storedLocalModel,
      transformerModel: storedTransformerModel,
      staticModel: storedStaticModel,
      harmonyFormat: initialHarmonyFormat,
      harmonyFormatMode: storedHarmonyFormatMode,
      serverUrl: storedServerUrl,
      sttModel: storedSttModel,
      ttsModel: storedTtsModel,
      voiceModel: storedVoiceModel,
      liveTranscriptEnabled: storedLiveTranscriptEnabled,
      liveCameraDefaultEnabled: storedLiveCameraDefaultEnabled,
      workflowProfile: storedWorkflowProfile,
      captureRetentionDays: storedCaptureRetentionDays,
      captureDefaultSensitivity: storedCaptureDefaultSensitivity,
      captureAllowModelRawImageAccess: storedCaptureAllowModelRawImageAccess,
      captureAllowSummaryFallback: storedCaptureAllowSummaryFallback,
      enabledWorkflowModules: storedEnabledWorkflowModules,
      userTimezone: storedUserTimezone,
      preferredMicDeviceId: storedPreferredMicDeviceId,
      preferredCameraDeviceId: storedPreferredCameraDeviceId,
      micInputGain: Math.min(2, Math.max(0.25, storedMicInputGain)),
      outputVolume: storedOutputVolume,
      visionModel: storedVisionModel,
      maxContextLength: storedMaxContextLength,
      kvCache: storedKvCache,
      ramSwap: storedRamSwap,
      devMode: false,
      apiStatus: "loading",
      apiProviderStatus: "unknown",
      wsStatus: "offline", // WebSocket status for thought stream
      wsLastEventAt: storedWsLastEventAt,
      wsLastError: storedWsLastError,
      wsLastErrorAt: storedWsLastErrorAt,
      devices: [],
      defaultDevice: null,
      inferenceDevice: null,
      cudaDiagnostics: null,
      calendarEvents: [],
      selectedCalendarDate: new Date(),
      requestTimeoutSec: storedRequestTimeoutSec ?? 30,
      streamIdleTimeoutSec: storedStreamIdleTimeoutSec ?? 120,
      thinkingMode: storedThinkingMode,
      temperature: normalizeTemperature(localStorage.getItem("temperature")),
      outputTokenMode: storedOutputTokenMode,
      customOutputTokens: storedCustomOutputTokens,
      textRagEnabled: storedTextRagEnabled,
      visionRagEnabled: storedVisionRagEnabled,
      ragEmbeddingModel: storedRagEmbeddingModel,
      ragClipModel: storedRagClipModel,
      toolDisplayMode: storedToolDisplayMode,
      toolLinkBehavior: storedToolLinkBehavior,
      customThemes: storedCustomThemes,
      runtimeSelectionTouchedAt: null,
    };
  });
  const initialConversationSessionIdRef = useRef(state.sessionId);
  const initialConversationHydrationBaselineRef = useRef(state.conversation);
  const conversationHydrationGateRef = useRef(null);
  if (conversationHydrationGateRef.current === null) {
    conversationHydrationGateRef.current = createConversationHydrationGate(
      state.sessionId,
    );
  }
  const [conversationHydrationRevision, setConversationHydrationRevision] =
    useState(0);
  const [conversationHydrationRetry, setConversationHydrationRetry] = useState(0);
  useUserSettingsSync(state, setState);
  const apiProbeStateRef = useRef({
    apiModelsUpdatedAt: null,
    apiProviderStatus: "unknown",
    apiModel: state.apiModel,
  });

  useEffect(() => {
    apiProbeStateRef.current = {
      apiModelsUpdatedAt: state.apiModelsUpdatedAt,
      apiProviderStatus: state.apiProviderStatus,
      apiModel: state.apiModel,
    };
  }, [state.apiModel, state.apiModelsUpdatedAt, state.apiProviderStatus]);

  // Check API health and update status
  useEffect(() => {
    const updateApiState = (status, providerStatus, models, aliases, catalog) => {
      setState((prev) => {
        const hasModelsUpdate = Array.isArray(models);
        const nextModels = hasModelsUpdate ? models : prev.apiModels;
        const nextModelsUpdatedAt = hasModelsUpdate ? Date.now() : prev.apiModelsUpdatedAt;
        const nextAliases =
          aliases && typeof aliases === "object" && !Array.isArray(aliases)
            ? aliases
            : prev.apiModelAliases;
        const nextCatalog = Array.isArray(catalog)
          ? catalog
          : prev.apiModelCatalog;
        return {
          ...prev,
          apiStatus: status,
          apiProviderStatus: providerStatus,
          ...(hasModelsUpdate
            ? {
                apiModels: nextModels,
                apiModelAliases: nextAliases,
                apiModelCatalog: nextCatalog,
                apiModelsUpdatedAt: nextModelsUpdatedAt,
              }
            : {}),
        };
      });
    };

    const classifyProviderStatus = (error) => {
      if (!error || !error.response) return "offline";
      const status = error.response.status;
      const data = error.response.data;
      const detail =
        typeof data === "string"
          ? data
          : (data && (data.detail || data.message)) || "";
      const detailLower = String(detail).toLowerCase();
      if (status === 400 && detailLower.includes("api key")) return "unconfigured";
      if (status === 401 || status === 403) return "unauthorized";
      if (status === 404) return "unreachable";
      if (status >= 500) return "offline";
      return "error";
    };

    if (state.backendMode !== "api") {
      updateApiState("online", "bypassed");
      return;
    }

    let attempts = 0;
    let timeoutId;
    const maxAttempts = 5;
    const offlineRetryMs = 30000;
    const onlinePollMs = 5 * 60 * 1000;

    const checkApi = async () => {
      try {
        const res = await axios.get("/api/health");
        if (res.data && res.data.status === "healthy") {
          const probeState = apiProbeStateRef.current;
          let providerStatus = probeState.apiProviderStatus ?? "online";
          let apiModels = null;
          let apiModelAliases = null;
          let apiModelCatalog = null;
          if (shouldRefreshProviderModels(probeState)) {
            try {
              const r = await axios.get("/api/openai/models", {
                params: { selected_model: probeState.apiModel || undefined },
              });
              const models = Array.isArray(r?.data?.selectable_models)
                ? r.data.selectable_models
                : r?.data?.models;
              const aliases = r?.data?.model_aliases;
              const catalog = r?.data?.catalog;
              providerStatus = "online";
              apiModels = Array.isArray(models) ? models : [];
              apiModelAliases =
                aliases && typeof aliases === "object" && !Array.isArray(aliases)
                  ? aliases
                  : {};
              apiModelCatalog = Array.isArray(catalog) ? catalog : [];
            } catch (providerErr) {
              providerStatus = classifyProviderStatus(providerErr);
            }
          }
          updateApiState(
            "online",
            providerStatus,
            apiModels,
            apiModelAliases,
            apiModelCatalog,
          );
          attempts = 0;
          timeoutId = setTimeout(checkApi, onlinePollMs);
          return;
        }
        throw new Error("API unhealthy");
      } catch (err) {
        attempts += 1;
        if (err && err.code === "ECONNREFUSED") {
          debugLog("API connection refused");
        }
        const delay = Math.min(1000 * 2 ** Math.max(attempts - 1, 0), 30000);
        if (attempts >= maxAttempts) {
          updateApiState("offline", "offline");
          attempts = 0; // reset so the next scheduled probe gets the full backoff window
          timeoutId = setTimeout(checkApi, offlineRetryMs);
          return;
        }
        updateApiState("loading", "unknown");
        timeoutId = setTimeout(checkApi, delay);
      }
    };

    checkApi();
    return () => {
      if (timeoutId) {
        clearTimeout(timeoutId);
      }
    };
  }, [state.backendMode, setState]);

  // Pre-register the service worker (push registration will still require a user gesture later)
  useEffect(() => {
    ensureServiceWorker();
  }, []);

  useEffect(() => {
    localStorage.setItem("conversation", JSON.stringify(state.conversation));
    if (state.conversationTrimMeta?.truncated) {
      localStorage.setItem(
        CONVERSATION_WINDOW_STORAGE_KEY,
        JSON.stringify(state.conversationTrimMeta),
      );
    } else {
      localStorage.removeItem(CONVERSATION_WINDOW_STORAGE_KEY);
    }
  }, [state.conversation, state.conversationTrimMeta]);

  // The transcript restored from localStorage is only a fast visual cache. On a
  // reload, read the active server conversation before allowing that cache to
  // autosave, or an old tab can restore messages removed by a server-side edit.
  useEffect(() => {
    if (state.apiStatus !== "online" || !state.sessionId) return undefined;

    const sessionId = String(state.sessionId).trim();
    const gate = conversationHydrationGateRef.current;
    if (sessionId !== initialConversationSessionIdRef.current) {
      gate.bypass(sessionId);
      setConversationHydrationRevision((value) => value + 1);
      return undefined;
    }

    let cancelled = false;
    let retryTimer = null;
    const request = gate.begin(sessionId);
    const hydrationBaseline = Array.isArray(
      initialConversationHydrationBaselineRef.current,
    )
      ? initialConversationHydrationBaselineRef.current
      : [];
    axios
      .get(`/api/conversations/${encodeURIComponent(sessionId)}`)
      .then((res) => {
        if (cancelled || !gate.acknowledge(request)) return;
        const loadedMessages = Array.isArray(res?.data?.messages)
          ? res.data.messages
          : [];
        const conversationTrimMeta = getConversationTrimMeta(res?.data);
        setState((prev) => {
          if (prev.sessionId !== sessionId) return prev;
          const conversation = mergeCanonicalConversationWithLocalChanges(
            loadedMessages,
            hydrationBaseline,
            prev.conversation,
          );
          return {
            ...prev,
            conversation,
            conversationTrimMeta,
            history: buildHistoryFromConversation(conversation),
          };
        });
        setConversationHydrationRevision((value) => value + 1);
      })
      .catch((err) => {
        if (cancelled) return;
        if (err?.response?.status === 404) {
          if (!gate.markMissing(request)) return;
          setState((prev) => {
            const cleared = clearMissingConversationHydrationState(prev, sessionId);
            if (cleared === prev) return prev;
            const conversation = mergeCanonicalConversationWithLocalChanges(
              [],
              hydrationBaseline,
              prev.conversation,
            );
            return {
              ...cleared,
              conversation,
              history: buildHistoryFromConversation(conversation),
            };
          });
          setConversationHydrationRevision((value) => value + 1);
          return;
        }
        if (!gate.fail(request)) return;
        console.error("Failed to hydrate active conversation", err);
        const retryDelay = getConversationHydrationRetryDelay(
          conversationHydrationRetry,
        );
        if (retryDelay !== null) {
          retryTimer = setTimeout(() => {
            setConversationHydrationRetry((value) => value + 1);
          }, retryDelay);
        }
      });

    return () => {
      cancelled = true;
      if (retryTimer !== null) clearTimeout(retryTimer);
    };
  }, [conversationHydrationRetry, state.apiStatus, state.sessionId]);

  // Persist conversation to server storage
  useEffect(() => {
    const gate = conversationHydrationGateRef.current;
    if (!gate.canPersist(state.sessionId)) {
      if (
        shouldResumeMissingConversationAutosave({
          hydration: gate.snapshot(),
          sessionId: state.sessionId,
          messages: state.conversation,
        })
      ) {
        gate.bypass(state.sessionId);
      } else {
        return;
      }
    }
    // Pending rows are an optimistic UI outbox. /chat owns the authoritative
    // user/assistant pair; saving it here first creates a duplicate-id race when
    // a steering message waits behind an older turn.
    if (hasUnacknowledgedClientOutboxTurn(state.conversation)) return;
    if (
      state.apiStatus === "online" &&
      state.sessionId
    ) {
      if (typeof sessionStorage !== "undefined") {
        try {
          const key = `float:conv-loaded:${state.sessionId}`;
          const snapshot = sessionStorage.getItem(key);
          if (snapshot) {
            const current = JSON.stringify(state.conversation || []);
            if (snapshot === current) {
              sessionStorage.removeItem(key);
              return;
            }
          }
        } catch (err) {
          void err;
        }
      }
      const clientWindow = state.conversationTrimMeta?.truncated
        ? state.conversationTrimMeta
        : null;
      axios
        .post(`/api/conversations/${state.sessionId}`, {
          name: state.sessionName,
          session_id: state.sessionId,
          messages: state.conversation,
          ...(clientWindow ? { client_window: clientWindow } : {}),
        })
        .catch((err) => console.error("Failed to save conversation", err));
    }
  }, [
    state.conversation,
    state.sessionId,
    state.sessionName,
    state.apiStatus,
    state.conversationTrimMeta,
    conversationHydrationRevision,
  ]);

  useEffect(() => {
    localStorage.setItem("history", JSON.stringify(state.history));
  }, [state.history]);

  useEffect(() => {
    if (state.sessionId) {
      localStorage.setItem("sessionId", state.sessionId);
    }
  }, [state.sessionId]);

  useEffect(() => {
    if (state.sessionName) {
      localStorage.setItem("sessionName", state.sessionName);
    }
  }, [state.sessionName]);

  useEffect(() => {
    localStorage.setItem("approvalLevel", state.approvalLevel);
  }, [state.approvalLevel]);

  useEffect(() => {
    localStorage.setItem("theme", state.theme);
    document.body.classList.toggle("dark-mode", state.theme === "dark");
  }, [state.theme]);

  useEffect(() => {
    // Keep a saved custom theme id while its catalog is still loading.
    localStorage.setItem("visualTheme", state.visualTheme || DEFAULT_VISUAL_THEME);
  }, [state.visualTheme]);

  useEffect(() => {
    localStorage.setItem(
      "customThemes",
      JSON.stringify(Array.isArray(state.customThemes) ? state.customThemes : []),
    );
  }, [state.customThemes]);

  useEffect(() => {
    if (state.toolDisplayMode) {
      localStorage.setItem("toolDisplayMode", state.toolDisplayMode);
    } else {
      localStorage.removeItem("toolDisplayMode");
    }
  }, [state.toolDisplayMode]);

  useEffect(() => {
    if (state.toolLinkBehavior) {
      localStorage.setItem("toolLinkBehavior", state.toolLinkBehavior);
    } else {
      localStorage.removeItem("toolLinkBehavior");
    }
  }, [state.toolLinkBehavior]);

  useEffect(() => {
    localStorage.setItem("backendMode", state.backendMode);
  }, [state.backendMode]);

  useEffect(() => {
    localStorage.setItem("apiModel", state.apiModel);
  }, [state.apiModel]);

  useEffect(() => {
    localStorage.setItem("localModel", state.localModel);
  }, [state.localModel]);

  useEffect(() => {
    localStorage.setItem("transformerModel", state.transformerModel);
  }, [state.transformerModel]);

  // Derive the compatibility boolean from the backend tri-state mode.
  useEffect(() => {
    const nextHarmonyFormat = resolveHarmonyFormat(
      state.harmonyFormatMode,
      state.transformerModel,
      state.apiModel,
    );
    if (nextHarmonyFormat !== state.harmonyFormat) {
      setState((prev) => ({ ...prev, harmonyFormat: nextHarmonyFormat }));
    }
  }, [
    state.harmonyFormatMode,
    state.transformerModel,
    state.apiModel,
    state.harmonyFormat,
  ]);

  useEffect(() => {
    localStorage.setItem("staticModel", state.staticModel);
  }, [state.staticModel]);

  useEffect(() => {
    localStorage.setItem("harmonyFormat", String(state.harmonyFormat));
  }, [state.harmonyFormat]);

  useEffect(() => {
    localStorage.setItem(
      "harmonyFormatMode",
      normalizeHarmonyFormatMode(state.harmonyFormatMode),
    );
    localStorage.removeItem("harmonyTouched");
  }, [state.harmonyFormatMode]);

  useEffect(() => {
    localStorage.setItem("serverUrl", state.serverUrl);
  }, [state.serverUrl]);

  useEffect(() => {
    localStorage.setItem("sttModel", state.sttModel);
  }, [state.sttModel]);

  useEffect(() => {
    localStorage.setItem("ttsModel", state.ttsModel);
  }, [state.ttsModel]);

  useEffect(() => {
    localStorage.setItem("voiceModel", state.voiceModel);
  }, [state.voiceModel]);

  useEffect(() => {
    localStorage.setItem(
      "liveTranscriptEnabled",
      String(state.liveTranscriptEnabled !== false),
    );
  }, [state.liveTranscriptEnabled]);

  useEffect(() => {
    localStorage.setItem(
      "liveCameraDefaultEnabled",
      String(state.liveCameraDefaultEnabled === true),
    );
  }, [state.liveCameraDefaultEnabled]);

  useEffect(() => {
    localStorage.setItem("workflowProfile", String(state.workflowProfile || "default"));
  }, [state.workflowProfile]);

  useEffect(() => {
    localStorage.setItem(
      "captureRetentionDays",
      String(Math.max(0, Number(state.captureRetentionDays) || 0)),
    );
  }, [state.captureRetentionDays]);

  useEffect(() => {
    localStorage.setItem(
      "captureDefaultSensitivity",
      String(state.captureDefaultSensitivity || "personal"),
    );
  }, [state.captureDefaultSensitivity]);

  useEffect(() => {
    localStorage.setItem(
      "captureAllowModelRawImageAccess",
      String(state.captureAllowModelRawImageAccess !== false),
    );
  }, [state.captureAllowModelRawImageAccess]);

  useEffect(() => {
    localStorage.setItem(
      "captureAllowSummaryFallback",
      String(state.captureAllowSummaryFallback !== false),
    );
  }, [state.captureAllowSummaryFallback]);

  useEffect(() => {
    localStorage.setItem(
      "enabledWorkflowModules",
      JSON.stringify(
        Array.isArray(state.enabledWorkflowModules) ? state.enabledWorkflowModules : [],
      ),
    );
  }, [state.enabledWorkflowModules]);

  useEffect(() => {
    if (state.userTimezone) {
      localStorage.setItem("userTimezone", state.userTimezone);
    } else {
      localStorage.removeItem("userTimezone");
    }
  }, [state.userTimezone]);

  useEffect(() => {
    localStorage.setItem(
      "preferredMicDeviceId",
      String(state.preferredMicDeviceId || ""),
    );
  }, [state.preferredMicDeviceId]);

  useEffect(() => {
    localStorage.setItem(
      "preferredCameraDeviceId",
      String(state.preferredCameraDeviceId || ""),
    );
  }, [state.preferredCameraDeviceId]);

  useEffect(() => {
    localStorage.setItem(
      "micInputGain",
      String(
        Math.min(2, Math.max(0.25, Number(state.micInputGain) || 1)),
      ),
    );
  }, [state.micInputGain]);

  useEffect(() => {
    localStorage.setItem(
      "outputVolume",
      String(normalizeSpeakerVolume(state.outputVolume)),
    );
  }, [state.outputVolume]);

  useEffect(() => {
    localStorage.setItem("visionModel", state.visionModel);
  }, [state.visionModel]);

  useEffect(() => {
    localStorage.setItem("maxContextLength", String(state.maxContextLength));
  }, [state.maxContextLength]);

  useEffect(() => {
    localStorage.setItem("kvCache", String(state.kvCache));
  }, [state.kvCache]);

  useEffect(() => {
    localStorage.setItem("ramSwap", String(state.ramSwap));
  }, [state.ramSwap]);

  useEffect(() => {
    localStorage.setItem("thinkingMode", String(state.thinkingMode || "auto"));
  }, [state.thinkingMode]);

  useEffect(() => {
    const temperature = normalizeTemperature(state.temperature);
    if (temperature == null) localStorage.removeItem("temperature");
    else localStorage.setItem("temperature", String(temperature));
  }, [state.temperature]);

  useEffect(() => {
    localStorage.setItem(
      "outputTokenMode",
      normalizeOutputTokenMode(state.outputTokenMode),
    );
  }, [state.outputTokenMode]);

  useEffect(() => {
    localStorage.setItem(
      "customOutputTokens",
      String(normalizeCustomOutputTokens(state.customOutputTokens)),
    );
  }, [state.customOutputTokens]);

  useEffect(() => {
    localStorage.setItem("textRagEnabled", String(state.textRagEnabled !== false));
  }, [state.textRagEnabled]);

  useEffect(() => {
    localStorage.setItem("visionRagEnabled", String(state.visionRagEnabled !== false));
  }, [state.visionRagEnabled]);

  useEffect(() => {
    localStorage.setItem(
      "ragEmbeddingModel",
      String(state.ragEmbeddingModel || "local:all-MiniLM-L6-v2"),
    );
  }, [state.ragEmbeddingModel]);

  useEffect(() => {
    localStorage.setItem("ragClipModel", String(state.ragClipModel || "ViT-B-32"));
  }, [state.ragClipModel]);

  useEffect(() => {
    if (state.wsLastEventAt != null) {
      localStorage.setItem("wsLastEventAt", String(state.wsLastEventAt));
    } else {
      localStorage.removeItem("wsLastEventAt");
    }
  }, [state.wsLastEventAt]);

  useEffect(() => {
    if (state.wsLastError) {
      localStorage.setItem("wsLastError", state.wsLastError);
    } else {
      localStorage.removeItem("wsLastError");
    }
  }, [state.wsLastError]);

  useEffect(() => {
    if (state.wsLastErrorAt != null) {
      localStorage.setItem("wsLastErrorAt", String(state.wsLastErrorAt));
    } else {
      localStorage.removeItem("wsLastErrorAt");
    }
  }, [state.wsLastErrorAt]);

  useEffect(() => {
    const value = state.requestTimeoutSec;
    if (Number.isFinite(value) && value > 0) {
      localStorage.setItem("requestTimeoutSec", String(value));
    } else {
      localStorage.removeItem("requestTimeoutSec");
    }
  }, [state.requestTimeoutSec]);

  useEffect(() => {
    const value = state.streamIdleTimeoutSec;
    if (Number.isFinite(value) && value > 0) {
      localStorage.setItem("streamIdleTimeoutSec", String(value));
    } else {
      localStorage.removeItem("streamIdleTimeoutSec");
    }
  }, [state.streamIdleTimeoutSec]);

  const settingsSyncReady =
    state.backendMode !== "api" ||
    state.apiStatus === "online" ||
    state.apiStatus === "bypassed";

  useEffect(() => {
    let cancelled = false;
    if (!settingsSyncReady) {
      return () => {
        cancelled = true;
      };
    }
    axios
      .get("/api/settings")
      .then((res) => {
        if (cancelled) return;
        const data = res.data || {};
        setState((prev) => {
          const next = { ...prev };
          let changed = false;
          const runtimeSelection = applyBackendRuntimeSelection(prev, data);
          if (runtimeSelection !== prev) {
            Object.assign(next, runtimeSelection);
            changed = true;
          }
          if (Array.isArray(data.server_presets)) {
            const presets = normalizeServerPresets(data.server_presets);
            if (JSON.stringify(presets) !== JSON.stringify(prev.serverPresets)) {
              next.serverPresets = presets;
              changed = true;
            }
          }
          const incomingHarmonyMode = normalizeHarmonyFormatMode(
            data.harmony_format_mode ??
              (typeof data.harmony_format === "boolean"
                ? data.harmony_format
                  ? "enabled"
                  : "disabled"
                : prev.harmonyFormatMode),
            prev.harmonyFormatMode,
          );
          if (incomingHarmonyMode !== prev.harmonyFormatMode) {
            next.harmonyFormatMode = incomingHarmonyMode;
            next.harmonyFormat = resolveHarmonyFormat(
              incomingHarmonyMode,
              next.transformerModel,
              next.apiModel,
            );
            changed = true;
          }
          if (typeof data.dev_mode !== "undefined" && Boolean(data.dev_mode) !== prev.devMode) {
            next.devMode = Boolean(data.dev_mode);
            changed = true;
          }
          const timeoutCandidate =
            data.request_timeout ??
            data.llm_request_timeout ??
            data.timeout;
          const timeoutSec = Number(timeoutCandidate);
          if (Number.isFinite(timeoutSec) && timeoutSec > 0 && timeoutSec !== prev.requestTimeoutSec) {
            next.requestTimeoutSec = timeoutSec;
            changed = true;
          }
          const streamIdleSec = Number(data.stream_idle_timeout);
          if (Number.isFinite(streamIdleSec) && streamIdleSec > 0 && streamIdleSec !== prev.streamIdleTimeoutSec) {
            next.streamIdleTimeoutSec = streamIdleSec;
            changed = true;
          }
          return changed ? next : prev;
        });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [settingsSyncReady, state.apiStatus]);

  const muiTheme = useMemo(
    () => {
      registerCustomThemes(Array.isArray(state.customThemes) ? state.customThemes : []);
      return createTheme({
        palette: getMuiPaletteOptions(state.visualTheme, state.theme),
        typography: { fontFamily: "var(--font-stack)" },
        components: {
          MuiModal: { styleOverrides: { root: { zIndex: "var(--layer-modal)" } } },
          MuiMenu: { styleOverrides: { root: { zIndex: "calc(var(--layer-modal) + 1)" } } },
          MuiTooltip: { styleOverrides: { popper: { zIndex: "var(--layer-tooltip)" } } },
          MuiSnackbar: { styleOverrides: { root: { zIndex: "var(--layer-notification)" } } },
        },
      });
    },
    [state.theme, state.visualTheme, state.customThemes],
  );

  useLayoutEffect(() => {
    const root = document.documentElement;
    applyVisualTheme(root, state.visualTheme, state.theme);
  }, [state.theme, state.visualTheme, state.customThemes]);

  return (
    <GlobalContext.Provider value={{ state, setState }}>
      <ThemeProvider theme={muiTheme}>
        <CssBaseline />
        {children}
      </ThemeProvider>
    </GlobalContext.Provider>
  );
};

const rootElement = document.getElementById("root");

if (rootElement) {
  const rootState =
    window.__FLOAT_REACT_ROOT__?.element === rootElement
      ? window.__FLOAT_REACT_ROOT__
      : {
          element: rootElement,
          root: ReactDOM.createRoot(rootElement),
        };
  window.__FLOAT_REACT_ROOT__ = rootState;
  rootState.root.render(
    <React.StrictMode>
      <GlobalProvider>
        <App />
      </GlobalProvider>
    </React.StrictMode>,
  );
}

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { useNavigate } from "react-router-dom";
import Tooltip from "@mui/material/Tooltip";
import CsvTableEditor from "./CsvTableEditor";
import CsvTablePreview from "./CsvTablePreview";
import MarkdownPreview from "./MarkdownPreview";
import MediaViewer from "./MediaViewer";
import useWorkspaceFiles from "../hooks/useWorkspaceFiles";
import { ControlField, DisclosurePanel } from "./ui/UiControls";
import { TABULAR_DOC_EXTENSIONS } from "../utils/csvPreview";
import {
  EDITABLE_TEXT_DOC_EXTENSIONS,
  getDocumentExtension,
  MARKDOWN_DOC_EXTENSIONS,
} from "../utils/documentFormats";
import { safeAttachmentSourceUrl } from "../utils/attachmentProvenance";

const DOC_SEARCH_MODES = {
  CATALOG: "catalog",
  SEMANTIC: "semantic",
};

const DOC_SEARCH_OPTIONS = [
  [DOC_SEARCH_MODES.CATALOG, "Names and paths"],
  [DOC_SEARCH_MODES.SEMANTIC, "Meaning and images"],
];
const DOC_RETRIEVAL_OPTIONS = [
  ["hybrid", "Text and images"],
  ["clip", "Images"],
  ["text", "Text"],
];
const DOC_LAYOUT_OPTIONS = [["folders", "Folders"], ["list", "List"]];
const DOC_SOURCES = [
  ["library", "All sources"], ["note", "Notes"], ["upload", "Uploads"], ["download", "Downloads"],
];
const DOC_SORT_OPTIONS = [
  ["id:asc", "ID, ascending"],
  ["id:desc", "ID, descending"],
  ["title:asc", "Title, A to Z"],
  ["title:desc", "Title, Z to A"],
  ["folder:asc", "Folder, A to Z"],
  ["folder:desc", "Folder, Z to A"],
];
const DOC_ADD_ACTIONS = [
  { key: "file", label: "Upload file", hint: "Choose a file from your device." },
  { key: "folder", label: "Import folder", hint: "Add files from a folder in Float's data/files." },
  { key: "note", label: "Quick note", hint: "Write or paste text." },
];

const ATTACHMENT_FOLDER_ASSIGNMENTS_STORAGE_KEY =
  "documentsAttachmentFolderAssignments";
const ATTACHMENT_FOLDER_ORDER_STORAGE_KEY = "documentsAttachmentFolderOrder";
const ATTACHMENT_FOLDER_ALL = "__all__";
const ATTACHMENT_FOLDER_UNSORTED = "__unsorted__";

const DOC_IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "gif", "svg", "webp"]);
const DOC_VIDEO_EXTENSIONS = new Set(["mp4", "webm"]);
const DOC_AUDIO_EXTENSIONS = new Set(["mp3", "wav"]);
const TEXT_NOTE_DOC_KINDS = new Set(["note", "text", "markdown"]);

const formatBytes = (value) => {
  if (typeof value !== "number" || Number.isNaN(value)) return "";
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let size = value;
  let unitIndex = -1;
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024;
    unitIndex += 1;
  }
  return `${size.toFixed(size >= 10 ? 0 : 1)} ${units[Math.max(unitIndex, 0)]}`;
};

const formatTimestamp = (value) => {
  if (!value) return "";
  try {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleString();
  } catch {
    return "";
  }
};

export const buildAttachmentViewerItems = (items = []) =>
  items.map((att) => ({
    src: att.url,
    alt: att.filename || att.content_hash,
    label: att.display_name || att.filename || att.content_hash,
    filename: att.filename || "",
    displayName: att.display_name || "",
    folder: att.folder || "",
    sourceUrl: att.source_url || "",
    sourceUrlRecordedAt: att.source_url_recorded_at || "",
    retrievalUrl: att.url || "",
    size: typeof att.size === "number" ? att.size : null,
    uploadedAt: att.uploaded_at || null,
    contentHash: att.content_hash || null,
    caption: att.caption || "",
    captionModel: att.caption_model || "",
    captionStatus: att.caption_status || "",
    captionGeneratedAt: att.caption_generated_at || "",
    captionUpdatedAt: att.caption_updated_at || "",
    captionRecordedAt: att.caption_recorded_at || "",
    placeholderCaption: att.placeholder_caption === true,
    origin: att.origin || "",
    sourceSyncLabel: att.source_sync_label || "",
    sourceSyncNamespace: att.source_sync_namespace || "",
    relativePath: att.relative_path || "",
    captureSource: att.capture_source || "",
    indexStatus: att.index_status || "",
    indexWarning: att.index_warning || "",
    indexedAt: att.indexed_at || "",
    embeddingModel: att.embedding_model || "",
    embeddingDim:
      typeof att.embedding_dim === "number" && Number.isFinite(att.embedding_dim)
        ? att.embedding_dim
        : null,
    clipIndexedAt: att.clip_indexed_at || "",
  }));

export const describeAttachmentCard = (attachment, folderLabel) => {
  const att = attachment && typeof attachment === "object" ? attachment : {};
  const label = att.display_name || att.filename || att.content_hash || "";
  const cleanupPending =
    att.content_available === false
    || String(att.deletion_status || "").trim().toLowerCase() === "cleanup_pending";
  const isCaptionUnavailable =
    att.placeholder_caption === true
    || String(att.caption_status || "").trim().toLowerCase() === "placeholder";
  const captionText =
    !isCaptionUnavailable && typeof att.caption === "string" ? att.caption.trim() : "";
  const pathLabel = stripDataFilesPrefix(att.relative_path || "");
  const secondaryMeta = [
    att.display_name && att.filename && att.display_name !== att.filename
      ? `file ${att.filename}`
      : "",
    att.size ? formatBytes(att.size) : "",
    att.uploaded_at ? formatTimestamp(att.uploaded_at) : "",
    att.capture_source ? `${att.origin || "capture"}:${att.capture_source}` : "",
    att.source_sync_label ? `from ${att.source_sync_label}` : "",
    !att.capture_source && att.origin ? att.origin : "",
    pathLabel || "",
  ].filter(Boolean);
  const badges = [
    cleanupPending
      ? {
          key: "cleanup",
          label: "cleanup pending",
          title: "Stored bytes were removed, but retrieval or metadata cleanup must be retried.",
          tooltip: "The saved file is gone. Retry cleanup to remove the remaining retrieval or metadata record.",
          className:
            "attachment-badge attachment-badge--placeholder attachment-badge--interactive",
        }
      : null,
    {
      key: "folder",
      label: folderLabel,
      title: `folder: ${folderLabel}`,
      className: "attachment-badge",
    },
    att.origin
      ? {
          key: "origin",
          label: att.origin,
          title: att.relative_path || att.origin,
          className: "attachment-badge attachment-badge--origin",
        }
      : null,
    att.source_sync_label
      ? {
          key: "source",
          label: `from ${att.source_sync_label}`,
          title: att.source_sync_namespace
            ? `synced from ${att.source_sync_label} (${att.source_sync_namespace})`
            : `synced from ${att.source_sync_label}`,
          className: "attachment-badge attachment-badge--source",
        }
      : null,
    att.index_status && !cleanupPending
      ? {
          key: "index",
          label: att.index_status,
          title: [
            `index: ${att.index_status}`,
            att.embedding_model ? `model: ${att.embedding_model}` : "",
            att.indexed_at ? `indexed: ${formatTimestamp(att.indexed_at)}` : "",
            att.index_warning ? `warning: ${att.index_warning}` : "",
          ].filter(Boolean).join(" | "),
          className: "attachment-badge attachment-badge--status",
        }
      : null,
    att.caption_status && !isCaptionUnavailable && !cleanupPending
      ? {
          key: "caption",
          label: captionStatusPresentation(att.caption_status),
          title: [
            captionStatusPresentation(att.caption_status),
            att.caption_model ? `model: ${att.caption_model}` : "",
            att.caption_recorded_at ? `date: ${formatTimestamp(att.caption_recorded_at)}` : "",
          ].filter(Boolean).join(" | "),
          className: "attachment-badge attachment-badge--status",
        }
      : null,
    isCaptionUnavailable && !cleanupPending
      ? {
          key: "placeholder",
          label: "caption unavailable",
          title: "Caption unavailable",
          tooltip:
            String(att.index_status || "").trim().toLowerCase() === "indexed"
              ? "No readable caption was generated. CLIP image retrieval is indexed separately and can still find this image."
              : "No readable caption was generated. Captioning and CLIP image retrieval are separate; check the retrieval status alongside this badge.",
          className:
            "attachment-badge attachment-badge--placeholder attachment-badge--interactive",
        }
      : null,
  ].filter(Boolean);
  return { label, captionText, secondaryMeta, badges };
};

const captionStatusPresentation = (statusValue) => {
  const status = String(statusValue || "").trim().toLowerCase();
  const labels = {
    generated: "auto caption",
    manual: "manual caption",
    pending: "caption pending",
    missing: "caption missing",
    error: "caption failed",
    disabled: "captioning off",
    unavailable: "caption unavailable",
  };
  return labels[status] || (status ? `caption ${status}` : "");
};

const normalizePath = (value) => {
  if (typeof value !== "string") return "";
  return value.replace(/\\/g, "/").trim();
};

const stripDataFilesPrefix = (value) => {
  if (!value) return "";
  const normalized = normalizePath(value);
  const lower = normalized.toLowerCase();
  const candidates = ["data/files/", "/data/files/", "files/"];
  for (const token of candidates) {
    const idx = lower.lastIndexOf(token);
    if (idx !== -1) {
      return normalized.slice(idx + token.length);
    }
  }
  return normalized;
};

const isLikelyAbsolutePath = (value) => {
  const normalized = normalizePath(value);
  if (!normalized) return false;
  return /^[a-z]:\//i.test(normalized) || normalized.startsWith("/") || normalized.startsWith("//");
};

const appearsUnderDataFiles = (value) => {
  const lower = normalizePath(value).toLowerCase();
  return lower.includes("/data/files/") || lower.startsWith("data/files/") || lower.startsWith("files/");
};

const splitFolderPath = (path) => {
  if (!path) return [];
  return String(path)
    .split("/")
    .map((segment) => segment.trim())
    .filter(Boolean);
};

const getDocRelativePath = (meta) => {
  if (!meta || typeof meta !== "object") return "";
  const candidate = meta.relative_path || meta.source || meta.filename || "";
  const normalized = normalizePath(candidate);
  if (!normalized || normalized.includes("://")) return "";
  const stripped = stripDataFilesPrefix(normalized);
  return stripped.replace(/^\/+/, "");
};

const getDocFolderPath = (meta) => {
  const rel = getDocRelativePath(meta);
  if (!rel) return "";
  const parts = rel.split("/").filter(Boolean);
  if (parts.length <= 1) return "";
  return parts.slice(0, -1).join("/");
};

function documentOrigin(meta) {
  const origin = String(meta?.origin || "").trim().toLowerCase();
  if (origin) return origin === "quick_note" ? "note" : origin;
  // Older managed files can carry their acquisition folder instead of an origin.
  const folder = normalizePath(meta?.relative_path).split("/")[0].toLowerCase();
  if (folder === "downloaded") return "download";
  if (folder === "uploads") return "upload";
  return meta?.kind === "note" ? "note" : "";
}

const getDocBaseName = (meta) => {
  const rel = getDocRelativePath(meta);
  if (rel) {
    const parts = rel.split("/").filter(Boolean);
    if (parts.length) return parts[parts.length - 1];
  }
  const source = normalizePath(meta?.source || "");
  if (source && !source.includes("://")) {
    const parts = source.split("/").filter(Boolean);
    if (parts.length) return parts[parts.length - 1];
  }
  return meta?.title || meta?.filename || "";
};

const getSafeUiUrl = (value) => {
  if (typeof value !== "string") return "";
  const trimmed = value.trim();
  if (!trimmed) return "";
  if (trimmed.startsWith("/") || /^https?:\/\//i.test(trimmed)) return trimmed;
  return "";
};

const getDocOpenUrl = (doc) => {
  if (!doc || typeof doc !== "object" || doc.workspacePath) return "";
  const meta = doc.meta && typeof doc.meta === "object" ? doc.meta : {};
  const directUrl = getSafeUiUrl(meta.url);
  if (directUrl) return directUrl;
  const sourceUrl = getSafeUiUrl(meta.source);
  if (sourceUrl) return sourceUrl;
  if (doc.id && classifyDocSource(meta).isFilesystem) {
    return `/api/knowledge/file/${encodeURIComponent(String(doc.id))}`;
  }
  return "";
};

const getDocPreviewKind = (doc) => {
  if (!doc || typeof doc !== "object") return "other";
  const meta = doc.meta && typeof doc.meta === "object" ? doc.meta : {};
  const candidates = [
    getDocOpenUrl(doc),
    meta.relative_path,
    meta.source,
    doc.baseName,
    meta.filename,
    meta.title,
  ];
  let ext = "";
  for (const candidate of candidates) {
    ext = getDocumentExtension(candidate);
    if (ext) break;
  }
  if (!ext) return "other";
  if (DOC_IMAGE_EXTENSIONS.has(ext)) return "image";
  if (ext === "pdf") return "pdf";
  if (DOC_VIDEO_EXTENSIONS.has(ext)) return "video";
  if (DOC_AUDIO_EXTENSIONS.has(ext)) return "audio";
  return "other";
};

const getDocExtension = (doc, allowedExtensions) => {
  if (!doc || typeof doc !== "object") return "";
  const meta = doc.meta && typeof doc.meta === "object" ? doc.meta : {};
  const candidates = [
    getDocOpenUrl(doc),
    meta.relative_path,
    meta.source,
    doc.baseName,
    meta.filename,
    meta.title,
  ];
  for (const candidate of candidates) {
    const extension = getDocumentExtension(candidate);
    if (extension && (!allowedExtensions || allowedExtensions.has(extension))) return extension;
  }
  return "";
};

const isMarkdownDoc = (doc) => {
  if (!doc || typeof doc !== "object") return false;
  const meta = doc.meta && typeof doc.meta === "object" ? doc.meta : {};
  const extension = getDocExtension(doc);
  const kind = String(meta.kind || meta.type || "").trim().toLowerCase();
  return MARKDOWN_DOC_EXTENSIONS.has(extension) || (!extension && kind === "markdown");
};

const tabularExtension = (doc) => getDocExtension(doc, TABULAR_DOC_EXTENSIONS);

const describeDocEditingProfile = (doc) => {
  if (doc?.workspacePath) {
    return { editable: false, formatLabel: "Workspace file", helperText: "" };
  }
  if (!doc || typeof doc !== "object") {
    return {
      editable: false,
      formatLabel: "Document",
      editButtonLabel: "Edit text",
      saveButtonLabel: "Save text",
      helperText: "Inline editing is limited to plain text and markdown files.",
    };
  }
  const meta = doc.meta && typeof doc.meta === "object" ? doc.meta : {};
  const extension = getDocExtension(doc);
  const kind = String(meta.kind || meta.type || "").trim().toLowerCase();
  const isMarkdown = isMarkdownDoc(doc);
  const isEditableText =
    EDITABLE_TEXT_DOC_EXTENSIONS.has(extension) ||
    (!extension && TEXT_NOTE_DOC_KINDS.has(kind));
  if (isEditableText) {
    const isNote = !extension && kind === "note";
    return {
      editable: true,
      formatLabel: isMarkdown ? "Markdown document" : isNote ? "Plain text note" : "Plain text document",
      editButtonLabel: isMarkdown ? "Edit markdown" : "Edit text",
      saveButtonLabel: isMarkdown ? "Save markdown" : "Save text",
      helperText: isMarkdown
        ? "Inline editing is enabled for markdown files."
        : "Inline editing is enabled for plain text content.",
    };
  }
  if (tabularExtension(doc)) {
    return {
      editable: true,
      formatLabel: "Tabular document",
      editButtonLabel: "Edit CSV",
      saveButtonLabel: "Save CSV",
      helperText: "Inline editing is enabled for CSV-like workspace files.",
    };
  }
  const previewKind = getDocPreviewKind(doc);
  if (previewKind === "pdf") {
    return {
      editable: false,
      formatLabel: "PDF document",
      editButtonLabel: "Edit text",
      saveButtonLabel: "Save text",
      helperText: "PDF files are view-only here. Open the source file to edit them externally.",
    };
  }
  if (previewKind === "image" || previewKind === "video" || previewKind === "audio") {
    return {
      editable: false,
      formatLabel: "Media document",
      editButtonLabel: "Edit text",
      saveButtonLabel: "Save text",
      helperText: "Media files are view-only here. Open the source file to edit them externally.",
    };
  }
  const extensionLabel = extension ? extension.toUpperCase() : "Document";
  return {
    editable: false,
    formatLabel: extension ? `${extensionLabel} file` : "Document",
    editButtonLabel: "Edit text",
    saveButtonLabel: "Save text",
    helperText: "Inline editing is limited to plain text and markdown files. Open the source file to edit this type.",
  };
};

const attachmentKeyOf = (attachment) => {
  if (!attachment || typeof attachment !== "object") return "";
  const key = attachment.content_hash || attachment.hash || attachment.filename || "";
  return String(key || "").trim();
};

const normalizeAttachmentFolderName = (value) => {
  if (typeof value !== "string") return "";
  return value.replace(/\s+/g, " ").trim().slice(0, 80);
};

const getAttachmentSourceFolderName = (attachment) => {
  if (!attachment || typeof attachment !== "object") return "";
  const sourceLabel =
    attachment.source_sync_label || attachment.source_sync_namespace || "";
  return normalizeAttachmentFolderName(String(sourceLabel || ""));
};

const classifyDocSource = (meta) => {
  const kind = String(meta?.kind || meta?.type || "").trim().toLowerCase();
  const source = normalizePath(meta?.source || "");
  const relativePath = getDocRelativePath(meta);
  const sourceLower = source.toLowerCase();
  const isMemory = kind === "memory" || sourceLower.startsWith("memory:");
  const isFilesystem = Boolean(relativePath) || appearsUnderDataFiles(source);
  const isExternal = !isMemory && !!source && isLikelyAbsolutePath(source) && !appearsUnderDataFiles(source);
  const isDerived =
    kind === "image_caption" || kind === "image_embedding" || meta?.derived === true;
  return {
    isMemory,
    isFilesystem,
    isExternal,
    isDerived,
  };
};

const normalizeFocusValue = (value) => {
  if (typeof value !== "string") return "";
  const stripped = stripDataFilesPrefix(value);
  return normalizePath(stripped).toLowerCase();
};

export const resolveFocusedDoc = (docs = [], focusId = "") => {
  const normalizedFocus = normalizeFocusValue(String(focusId || ""));
  if (!normalizedFocus) return null;
  const rows = Array.isArray(docs) ? docs : [];
  const exact = rows.find((doc) => {
    const meta = doc?.meta && typeof doc.meta === "object" ? doc.meta : {};
    const candidates = [
      String(doc?.id || ""),
      getDocRelativePath(meta),
      meta.source || "",
      meta.relative_path || "",
      getDocBaseName(meta),
      meta.title || "",
    ]
      .map((candidate) => normalizeFocusValue(String(candidate || "")))
      .filter(Boolean);
    return candidates.includes(normalizedFocus);
  });
  if (exact) return exact;
  return (
    rows.find((doc) => {
      const meta = doc?.meta && typeof doc.meta === "object" ? doc.meta : {};
      const relativePath = normalizeFocusValue(getDocRelativePath(meta));
      if (!relativePath) return false;
      return (
        relativePath.endsWith(`/${normalizedFocus}`) ||
        normalizedFocus.endsWith(`/${relativePath}`)
      );
    }) || null
  );
};

const DocumentsTab = ({ focusId = null }) => {
  const navigate = useNavigate();
  const [docs, setDocs] = useState([]);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchMode, setSearchMode] = useState(DOC_SEARCH_MODES.CATALOG);
  const [documentView, setDocumentView] = useState("library");
  const inWorkspace = documentView === "workspace";
  const workspace = useWorkspaceFiles(inWorkspace, searchQuery.trim());
  const [sortBy, setSortBy] = useState("id");
  const [sortDir, setSortDir] = useState("asc");
  const [docViewMode, setDocViewMode] = useState("folders");
  const [collapsedDocFolders, setCollapsedDocFolders] = useState(() => new Set());
  const [showArchived, setShowArchived] = useState(false);
  const [showMemoryItems, setShowMemoryItems] = useState(false);
  const [showExternalItems, setShowExternalItems] = useState(false);
  const [showDerivedItems, setShowDerivedItems] = useState(false);
  const [actionStatus, setActionStatus] = useState("");
  const [activeActionModal, setActiveActionModal] = useState(null);
  const [addMenuOpen, setAddMenuOpen] = useState(false);
  const [docsInfoOpen, setDocsInfoOpen] = useState(false);

  const [uploadFile, setUploadFile] = useState(null);
  const [uploadPreview, setUploadPreview] = useState(null);
  const [uploadStatus, setUploadStatus] = useState("");

  const [textSource, setTextSource] = useState("");
  const [textKind, setTextKind] = useState("note");
  const [textBody, setTextBody] = useState("");
  const [textStatus, setTextStatus] = useState("");

  const [ingestFolderPath, setIngestFolderPath] = useState("workspace");
  const [ingestRecursive, setIngestRecursive] = useState(true);
  const [ingestLimit, setIngestLimit] = useState("");
  const [ingestExtensions, setIngestExtensions] = useState("txt,md,pdf,csv,json");
  const [ingestBusy, setIngestBusy] = useState(false);
  const [ingestResult, setIngestResult] = useState(null);

  const [ragStatus, setRagStatus] = useState(null);

  const [semanticMode, setSemanticMode] = useState("hybrid");
  const [semanticLoading, setSemanticLoading] = useState(false);
  const [semanticError, setSemanticError] = useState("");
  const [semanticWarnings, setSemanticWarnings] = useState([]);
  const [semanticMatches, setSemanticMatches] = useState([]);
  const visibleSemanticMatches = useMemo(() => {
    if (showArchived) return semanticMatches;
    return semanticMatches.filter((match) => {
      const meta =
        match &&
        typeof match === "object" &&
        match.metadata &&
        typeof match.metadata === "object"
          ? match.metadata
          : {};
      return meta.archived !== true;
    });
  }, [semanticMatches, showArchived]);

  const [attachments, setAttachments] = useState([]);
  const [attachmentsLoaded, setAttachmentsLoaded] = useState(false);
  const [attachmentsLoading, setAttachmentsLoading] = useState(false);
  const [attachmentsError, setAttachmentsError] = useState("");
  const [attachmentQuery, setAttachmentQuery] = useState("");
  const [attachmentsIndexBusy, setAttachmentsIndexBusy] = useState(false);
  const [attachmentsIndexStatus, setAttachmentsIndexStatus] = useState(null);
  const [attachmentFolderAssignments, setAttachmentFolderAssignments] = useState(() => {
    if (typeof localStorage === "undefined") return {};
    try {
      const raw = localStorage.getItem(ATTACHMENT_FOLDER_ASSIGNMENTS_STORAGE_KEY);
      if (!raw) return {};
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return {};
      const normalized = {};
      Object.entries(parsed).forEach(([key, folderName]) => {
        const safeKey = String(key || "").trim();
        const safeFolder = normalizeAttachmentFolderName(String(folderName || ""));
        if (!safeKey || !safeFolder) return;
        normalized[safeKey] = safeFolder;
      });
      return normalized;
    } catch {
      return {};
    }
  });
  const [attachmentFolderOrder, setAttachmentFolderOrder] = useState(() => {
    if (typeof localStorage === "undefined") return [];
    try {
      const raw = localStorage.getItem(ATTACHMENT_FOLDER_ORDER_STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      const seen = new Set();
      return parsed
        .map((name) => normalizeAttachmentFolderName(String(name || "")))
        .filter((name) => {
          if (!name || seen.has(name)) return false;
          seen.add(name);
          return true;
        });
    } catch {
      return [];
    }
  });
  const [activeAttachmentFolder, setActiveAttachmentFolder] = useState(
    ATTACHMENT_FOLDER_ALL,
  );
  const [newAttachmentFolderName, setNewAttachmentFolderName] = useState("");
  const [attachmentDragHash, setAttachmentDragHash] = useState("");
  const [dragOverAttachmentFolder, setDragOverAttachmentFolder] = useState("");
  const [draggingFolderName, setDraggingFolderName] = useState("");
  const [attachmentEditor, setAttachmentEditor] = useState(null);
  const [attachmentActionBusy, setAttachmentActionBusy] = useState("");
  const mediaViewerRefs = useRef(new Map());
  const [activeDoc, setActiveDoc] = useState(null);
  const [activeDocMode, setActiveDocMode] = useState("view");
  const [activeDocBody, setActiveDocBody] = useState("");
  const [activeDocDraft, setActiveDocDraft] = useState(null);
  const editorBody = activeDocDraft ?? activeDocBody;
  const [activeDocEditorSurface, setActiveDocEditorSurface] = useState("text");
  const [activeDocLoading, setActiveDocLoading] = useState(false);
  const [activeDocSaving, setActiveDocSaving] = useState(false);
  const [activeDocError, setActiveDocError] = useState("");
  const docRequest = useRef(0);
  const docsInfoButtonRef = useRef(null);
  const docsInfoPanelRef = useRef(null);
  const addMenuRef = useRef(null);
  const focusedDocRef = useRef("");

  useEffect(() => {
    if (!addMenuOpen) return undefined;
    const closeOnOutside = (event) => {
      if (!addMenuRef.current?.contains(event.target)) setAddMenuOpen(false);
    };
    const closeOnEscape = (event) => {
      if (event.key !== "Escape") return;
      setAddMenuOpen(false);
      addMenuRef.current?.querySelector("summary")?.focus();
    };
    document.addEventListener("pointerdown", closeOnOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOnOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [addMenuOpen]);

  const clearUploadState = useCallback(() => {
    if (uploadPreview) {
      try {
        URL.revokeObjectURL(uploadPreview);
      } catch {
        // ignore object URL cleanup errors
      }
    }
    setUploadFile(null);
    setUploadPreview(null);
    setUploadStatus("");
  }, [uploadPreview]);

  const loadDocs = useCallback(async () => {
    try {
      const res = await axios.get("/api/knowledge/list");
      const ids = res.data?.ids || [];
      const metas = res.data?.metadatas || [];
      const list = ids.map((id, i) => ({ id, meta: metas[i] || {} }));
      setDocs(list);
    } catch {
      // ignore
    }
  }, []);

  const loadAttachments = useCallback(async () => {
    try {
      setAttachmentsLoading(true);
      setAttachmentsError("");
      const res = await axios.get("/api/attachments");
      setAttachments(res.data?.attachments || []);
      setAttachmentsLoaded(true);
    } catch (err) {
      console.error("load attachments failed", err);
      setAttachmentsError("Failed to load files");
    } finally {
      setAttachmentsLoading(false);
    }
  }, []);
  const loadRagStatus = useCallback(async () => {
    try {
      const res = await axios.get("/api/rag/status");
      setRagStatus(res.data || null);
    } catch {
      setRagStatus(null);
    }
  }, []);

  const loadDocBody = useCallback(async (doc, mode = "view") => {
    if (!doc?.id) return;
    const request = ++docRequest.current;
    const profile = describeDocEditingProfile(doc);
    const nextMode = mode === "edit" && profile.editable ? "edit" : "view";
    setActiveDoc(doc);
    setActiveDocMode(nextMode);
    setActiveDocEditorSurface(nextMode === "edit" && tabularExtension(doc) ? "table" : "text");
    setActiveDocError(mode === "edit" && !profile.editable ? profile.helperText : "");
    setActiveDocLoading(true);
    setActiveDocDraft(null);
    setActiveDocBody("");
    try {
      const res = doc.workspacePath
        ? await axios.get("/api/documents/workspace", { params: { path: doc.workspacePath } })
        : await axios.get(`/api/knowledge/${encodeURIComponent(String(doc.id))}`);
      if (request !== docRequest.current) return;
      setActiveDocBody(String((doc.workspacePath ? res.data?.text : res.data?.documents?.[0]) || ""));
      if (doc.workspacePath && res.data?.truncated) setActiveDoc({ ...doc, truncated: true });
    } catch (err) {
      if (request !== docRequest.current) return;
      const detail = err.response?.data?.detail;
      setActiveDocError(typeof detail === "string" ? detail : "Failed to load document content.");
    } finally {
      if (request === docRequest.current) setActiveDocLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDocs();
  }, [loadDocs]);

  useEffect(() => {
    loadAttachments();
  }, [loadAttachments]);

  useEffect(() => {
    if (typeof localStorage === "undefined") return;
    try {
      localStorage.setItem(
        ATTACHMENT_FOLDER_ASSIGNMENTS_STORAGE_KEY,
        JSON.stringify(attachmentFolderAssignments),
      );
    } catch {
      // ignore persistence errors
    }
  }, [attachmentFolderAssignments]);

  useEffect(() => {
    if (typeof localStorage === "undefined") return;
    try {
      localStorage.setItem(
        ATTACHMENT_FOLDER_ORDER_STORAGE_KEY,
        JSON.stringify(attachmentFolderOrder),
      );
    } catch {
      // ignore persistence errors
    }
  }, [attachmentFolderOrder]);

  useEffect(() => {
    if (!attachmentsLoaded) return;
    const validKeys = new Set(attachments.map((att) => attachmentKeyOf(att)).filter(Boolean));
    const authoritativeKeys = new Set(
      attachments
        .filter((att) => Object.prototype.hasOwnProperty.call(att || {}, "folder"))
        .map((att) => attachmentKeyOf(att))
        .filter(Boolean),
    );
    setAttachmentFolderAssignments((prev) => {
      let changed = false;
      const next = {};
      Object.entries(prev).forEach(([key, folderName]) => {
        if (!validKeys.has(key) || authoritativeKeys.has(key)) {
          changed = true;
          return;
        }
        next[key] = folderName;
      });
      return changed ? next : prev;
    });
  }, [attachments, attachmentsLoaded]);

  useEffect(() => {
    if (!docsInfoOpen || ragStatus) return;
    loadRagStatus();
  }, [docsInfoOpen, loadRagStatus, ragStatus]);

  useEffect(() => {
    if (!docsInfoOpen) return undefined;
    const handlePointerDown = (event) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (docsInfoPanelRef.current?.contains(target)) return;
      if (docsInfoButtonRef.current?.contains(target)) return;
      setDocsInfoOpen(false);
    };
    const handleKeyDown = (event) => {
      if (event.key === "Escape") {
        setDocsInfoOpen(false);
      }
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [docsInfoOpen]);

  useEffect(() => {
    if (!focusId) return;
    setDocumentView("library");
    setSearchMode(DOC_SEARCH_MODES.CATALOG);
    setSearchQuery(String(focusId));
  }, [focusId]);

  useEffect(
    () => () => {
      if (uploadPreview) {
        try {
          URL.revokeObjectURL(uploadPreview);
        } catch {
          // ignore
        }
      }
    },
    [uploadPreview],
  );

  const onUploadChange = (event) => {
    const selected = event.target.files?.[0];
    if (!selected) return;
    if (uploadPreview) {
      try {
        URL.revokeObjectURL(uploadPreview);
      } catch {
        // ignore
      }
    }
    setUploadFile(selected);
    setUploadPreview(URL.createObjectURL(selected));
    setUploadStatus("");
  };

  const uploadDocument = useCallback(async () => {
    if (!uploadFile) return;
    const formData = new FormData();
    formData.append("file", uploadFile);
    setUploadStatus("ingesting");
    try {
      await axios.post("/api/knowledge/upload", formData, {
        headers: { "Content-Type": "multipart/form-data" },
      });
      setUploadStatus("ingested");
      setDocumentView((previous) => previous === "library" ? previous : "upload");
      await loadDocs();
      setActionStatus("File ingested into knowledge.");
      clearUploadState();
      setActiveActionModal(null);
    } catch (err) {
      console.error("upload failed", err);
      setUploadStatus("error");
      setActionStatus("File ingest failed.");
    }
  }, [clearUploadState, loadDocs, uploadFile]);

  const saveTextDoc = useCallback(async () => {
    const body = textBody.trim();
    if (!body) {
      setTextStatus("missing");
      return;
    }
    setTextStatus("saving");
    try {
      await axios.post("/api/knowledge/text", {
        text: body,
        source: textSource.trim() || undefined,
        kind: textKind.trim() || undefined,
        metadata: { origin: "quick_note" },
      });
      setTextStatus("saved");
      setDocumentView((previous) => previous === "library" ? previous : "note");
      setTextBody("");
      setTextSource("");
      await loadDocs();
      setActionStatus("Quick note saved.");
      setActiveActionModal(null);
    } catch (err) {
      console.error("save text doc failed", err);
      setTextStatus("error");
    }
  }, [loadDocs, textBody, textKind, textSource]);

  const openKnowledge = useCallback(
    (match) => {
      const meta =
        match && typeof match === "object" && match.metadata && typeof match.metadata === "object"
          ? match.metadata
          : {};
      const memoryKey = meta.key || meta.memory_key;
      const eventId = meta.event_id;
      if (memoryKey) {
        navigate(`/knowledge?tab=memory&key=${encodeURIComponent(String(memoryKey))}`);
        return;
      }
      if (eventId) {
        navigate(`/knowledge?tab=calendar&event_id=${encodeURIComponent(String(eventId))}`);
        return;
      }
      if (match?.id) {
        navigate(`/knowledge?tab=documents&id=${encodeURIComponent(String(match.id))}`);
        return;
      }
      navigate("/knowledge?tab=documents");
    },
    [navigate],
  );

  const toggleExclude = useCallback(async (match) => {
    if (!match?.id && !match?.metadata) return;
    const meta =
      match.metadata && typeof match.metadata === "object" ? match.metadata : {};
    const memoryKey = meta.key || meta.memory_key;
    const nextValue = !(meta.rag_excluded || meta.excluded);
    try {
      if (memoryKey) {
        await axios.post(`/api/memory/${encodeURIComponent(String(memoryKey))}/exclude`, {
          value: nextValue,
        });
      } else if (match.id) {
        await axios.put(`/api/knowledge/${encodeURIComponent(String(match.id))}`, {
          metadata: { rag_excluded: nextValue },
        });
      }
    } catch (err) {
      console.error("exclude toggle failed", err);
    }
  }, []);

  const runSemanticSearch = useCallback(async (term, mode) => {
    const query = String(term || "").trim();
    if (!query) {
      setSemanticMatches([]);
      setSemanticWarnings([]);
      setSemanticError("");
      return;
    }
    setSemanticLoading(true);
    setSemanticError("");
    try {
      const res = await axios.get("/api/knowledge/query", {
        params: { q: query, k: 8, mode: mode || "hybrid" },
      });
      const matches = Array.isArray(res.data?.matches) ? res.data.matches : [];
      setSemanticMatches(matches.filter((m) => m && typeof m === "object"));
      setSemanticWarnings(Array.isArray(res.data?.warnings) ? res.data.warnings : []);
    } catch (err) {
      console.error("semantic search failed", err);
      setSemanticError("Search failed. Check backend logs.");
    } finally {
      setSemanticLoading(false);
    }
  }, []);

  useEffect(() => {
    if (searchMode !== DOC_SEARCH_MODES.SEMANTIC) {
      setSemanticMatches([]);
      setSemanticWarnings([]);
      setSemanticError("");
      setSemanticLoading(false);
      return;
    }
    const term = searchQuery.trim();
    if (!term) {
      setSemanticMatches([]);
      setSemanticWarnings([]);
      setSemanticError("");
      return;
    }
    const timer = window.setTimeout(() => {
      runSemanticSearch(term, semanticMode);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [runSemanticSearch, searchMode, searchQuery, semanticMode]);

  const reindexUploads = useCallback(async () => {
    setAttachmentsIndexBusy(true);
    setAttachmentsIndexStatus(null);
    try {
      const captionStatusResponse = await axios.get("/api/attachments/caption/status");
      const captionStatus = captionStatusResponse.data || {};
      if (captionStatus.engine === "cloud") {
        const imageCount = attachments.filter((attachment) =>
          String(attachment?.content_type || "").toLowerCase().startsWith("image/"),
        ).length;
        const confirmed = window.confirm(
          `Refresh image retrieval for ${imageCount} saved image${imageCount === 1 ? "" : "s"}? `
            + "Your saved caption setting is Cloud/provider, so eligible image bytes may be sent "
            + "to the configured API provider.",
        );
        if (!confirmed) {
          setAttachmentsIndexStatus({ cancelled: true });
          return;
        }
      }
      const res = await axios.post("/api/attachments/rag/rehydrate", {
        dry_run: false,
      });
      setAttachmentsIndexStatus(res.data || null);
      await loadAttachments();
    } catch (err) {
      console.error("attachments reindex failed", err);
      setAttachmentsIndexStatus({
        error:
          err?.config?.url === "/api/attachments/caption/status"
            ? "caption_status_unavailable"
            : "rehydrate_failed",
      });
    } finally {
      setAttachmentsIndexBusy(false);
    }
  }, [attachments, loadAttachments]);

  const openSystemUri = useCallback((uriValue) => {
    if (typeof uriValue !== "string" || !uriValue.trim()) return false;
    const uri = uriValue.trim();
    try {
      const win = window.open(uri, "_blank", "noopener,noreferrer");
      return Boolean(win);
    } catch {
      // Fall through to anchor click fallback.
    }
    try {
      const anchor = document.createElement("a");
      anchor.href = uri;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      return true;
    } catch {
      return false;
    }
  }, []);

  const revealKnowledgeDoc = useCallback(async (doc) => {
    if (!doc?.id) return;
    setActionStatus("");
    try {
      const res = await axios.get(`/api/knowledge/reveal/${encodeURIComponent(String(doc.id))}`);
      const payload = res.data || {};
      const path = typeof payload.path === "string" ? payload.path : "";
      const opened =
        payload.opened === true || openSystemUri(String(payload.open_uri || ""));
      setActionStatus(opened ? "Opened file location." : `Location: ${path}`);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setActionStatus(
        typeof detail === "string" && detail
          ? `Open location failed: ${detail}`
          : "Open location failed.",
      );
    }
  }, [openSystemUri]);

  const revealAttachment = useCallback(async (attachment) => {
    if (!attachment?.content_hash) return;
    setActionStatus("");
    try {
      const res = await axios.get(
        `/api/attachments/reveal/${encodeURIComponent(String(attachment.content_hash))}`,
        {
          params: attachment?.filename ? { filename: attachment.filename } : {},
        },
      );
      const payload = res.data || {};
      const path = typeof payload.path === "string" ? payload.path : "";
      const opened =
        payload.opened === true || openSystemUri(String(payload.open_uri || ""));
      setActionStatus(opened ? "Opened file location." : `Location: ${path}`);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setActionStatus(
        typeof detail === "string" && detail ? `Reveal failed: ${detail}` : "Reveal failed.",
      );
    }
  }, [openSystemUri]);

  const replaceAttachment = useCallback((contentHash, descriptor) => {
    const safeHash = String(contentHash || "").trim();
    if (!safeHash || !descriptor || typeof descriptor !== "object") return;
    setAttachments((prev) =>
      prev.map((attachment) =>
        attachmentKeyOf(attachment) === safeHash
          ? { ...attachment, ...descriptor, content_hash: safeHash }
          : attachment,
      ),
    );
  }, []);

  const mirrorAttachmentFolder = useCallback((attachmentKey, folderName) => {
    const safeKey = String(attachmentKey || "").trim();
    if (!safeKey) return;
    const normalizedFolder = normalizeAttachmentFolderName(String(folderName || ""));
    if (!normalizedFolder || normalizedFolder === ATTACHMENT_FOLDER_UNSORTED) {
      setAttachmentFolderAssignments((prev) => {
        if (!(safeKey in prev)) return prev;
        const next = { ...prev };
        delete next[safeKey];
        return next;
      });
      return;
    }
    setAttachmentFolderAssignments((prev) => {
      if (prev[safeKey] === normalizedFolder) return prev;
      return { ...prev, [safeKey]: normalizedFolder };
    });
    setAttachmentFolderOrder((prev) =>
      prev.includes(normalizedFolder) ? prev : [...prev, normalizedFolder],
    );
  }, []);

  const patchAttachmentMetadata = useCallback(
    async (attachment, updates, actionLabel) => {
      const contentHash = attachmentKeyOf(attachment);
      if (!contentHash) return null;
      setAttachmentActionBusy(contentHash);
      setActionStatus("");
      try {
        const response = await axios.patch(
          `/api/attachments/${encodeURIComponent(contentHash)}/metadata`,
          updates,
        );
        const descriptor = response.data?.attachment || {};
        replaceAttachment(contentHash, descriptor);
        if (Object.prototype.hasOwnProperty.call(updates, "folder")) {
          mirrorAttachmentFolder(contentHash, descriptor.folder || updates.folder || "");
        }
        setActionStatus(`${actionLabel} saved.`);
        return { ...attachment, ...descriptor };
      } catch (err) {
        const status = err?.response?.status;
        if (
          Object.prototype.hasOwnProperty.call(updates, "folder")
          && (status === 404 || status === 405)
        ) {
          mirrorAttachmentFolder(contentHash, updates.folder || "");
          setActionStatus(
            "Folder saved in this browser; update Float to sync gallery organization across devices.",
          );
          return { ...attachment, folder: updates.folder || "" };
        }
        const detail = err?.response?.data?.detail;
        setActionStatus(
          typeof detail === "string" && detail
            ? `${actionLabel} failed: ${detail}`
            : `${actionLabel} failed.`,
        );
        return null;
      } finally {
        setAttachmentActionBusy("");
      }
    },
    [mirrorAttachmentFolder, replaceAttachment],
  );

  const getAttachmentFolderFor = useCallback(
    (attachment) => {
      const hasPersistedFolder = Boolean(
        attachment && Object.prototype.hasOwnProperty.call(attachment, "folder"),
      );
      const persistedFolder = normalizeAttachmentFolderName(
        String(attachment?.folder || ""),
      );
      if (persistedFolder) return persistedFolder;
      // An explicitly empty backend folder is authoritative. The browser mirror
      // only exists for older backends that do not return the field at all.
      if (hasPersistedFolder) return ATTACHMENT_FOLDER_UNSORTED;
      const key = attachmentKeyOf(attachment);
      if (key) {
        const folderName = normalizeAttachmentFolderName(
          String(attachmentFolderAssignments[key] || ""),
        );
        if (folderName) return folderName;
      }
      const sourceFolder = getAttachmentSourceFolderName(attachment);
      return sourceFolder || ATTACHMENT_FOLDER_UNSORTED;
    },
    [attachmentFolderAssignments],
  );

  const createAttachmentFolder = useCallback(() => {
    const folderName = normalizeAttachmentFolderName(newAttachmentFolderName);
    if (!folderName) return;
    setAttachmentFolderOrder((prev) => (prev.includes(folderName) ? prev : [...prev, folderName]));
    setActiveAttachmentFolder(folderName);
    setNewAttachmentFolderName("");
    setActionStatus(`Gallery folder ready: ${folderName}`);
  }, [newAttachmentFolderName]);

  const assignAttachmentToFolder = useCallback(async (attachmentKey, folderName) => {
    const safeKey = String(attachmentKey || "").trim();
    if (!safeKey) return;
    const normalizedFolder = normalizeAttachmentFolderName(String(folderName || ""));
    const attachment = attachments.find((item) => attachmentKeyOf(item) === safeKey);
    if (!attachment) return;
    const folder =
      !normalizedFolder || normalizedFolder === ATTACHMENT_FOLDER_UNSORTED
        ? null
        : normalizedFolder;
    const updated = await patchAttachmentMetadata(
      attachment,
      { folder },
      "Gallery folder",
    );
    if (updated) {
      mirrorAttachmentFolder(safeKey, folder || "");
    }
    return updated;
  }, [attachments, mirrorAttachmentFolder, patchAttachmentMetadata]);

  const beginAttachmentEditor = useCallback((attachment, mode) => {
    const key = attachmentKeyOf(attachment);
    if (!key) return;
    setAttachmentEditor({
      key,
      mode,
      draft:
        mode === "rename"
          ? String(attachment.display_name || "")
          : mode === "source"
            ? String(attachment.source_url || "")
          : normalizeAttachmentFolderName(String(attachment.folder || ""))
            || ATTACHMENT_FOLDER_UNSORTED,
    });
  }, []);

  const saveAttachmentEditor = useCallback(async () => {
    if (!attachmentEditor?.key) return;
    const attachment = attachments.find(
      (item) => attachmentKeyOf(item) === attachmentEditor.key,
    );
    if (!attachment) return;
    let updated = null;
    if (attachmentEditor.mode === "rename") {
      updated = await patchAttachmentMetadata(
        attachment,
        { display_name: String(attachmentEditor.draft || "").trim() || null },
        "Display name",
      );
    } else if (attachmentEditor.mode === "move") {
      updated = await assignAttachmentToFolder(
        attachmentEditor.key,
        attachmentEditor.draft,
      );
    } else if (attachmentEditor.mode === "source") {
      const rawSourceUrl = String(attachmentEditor.draft || "").trim();
      const sourceUrl = safeAttachmentSourceUrl(rawSourceUrl);
      if (rawSourceUrl && !sourceUrl) {
        setActionStatus(
          "Recorded sources must be http(s) URLs without embedded or signed credentials.",
        );
        return;
      }
      updated = await patchAttachmentMetadata(
        attachment,
        { source_url: sourceUrl || null },
        "Source provenance",
      );
    }
    if (updated) setAttachmentEditor(null);
  }, [assignAttachmentToFolder, attachmentEditor, attachments, patchAttachmentMetadata]);

  const deleteAttachment = useCallback(async (attachment) => {
    const contentHash = attachmentKeyOf(attachment);
    if (!contentHash) return;
    const displayName = attachment.display_name || attachment.filename || contentHash;
    const cleanupPending =
      attachment.content_available === false
      || String(attachment.deletion_status || "").trim().toLowerCase() === "cleanup_pending";
    const confirmed = window.confirm(
      cleanupPending
        ? `Retry cleanup for ${displayName}? The stored file is already gone; this removes the remaining retrieval and metadata records.`
        : `Delete ${displayName}? This removes the stored file, its caption, and its retrieval records. This cannot be undone.`,
    );
    if (!confirmed) return;
    setAttachmentActionBusy(contentHash);
    setActionStatus("");
    try {
      await axios.delete(`/api/attachments/${encodeURIComponent(contentHash)}`);
      setAttachments((prev) =>
        prev.filter((item) => attachmentKeyOf(item) !== contentHash),
      );
      mirrorAttachmentFolder(contentHash, "");
      setAttachmentEditor((prev) => (prev?.key === contentHash ? null : prev));
      setActionStatus(
        cleanupPending
          ? `Finished cleanup for ${displayName}.`
          : `Deleted ${displayName} and its retrieval records.`,
      );
    } catch (err) {
      const detail = err?.response?.data?.detail;
      if (detail && typeof detail === "object" && detail.status === "partial") {
        const cleanupFailed = Array.isArray(detail.cleanup_failed)
          ? detail.cleanup_failed.filter(Boolean)
          : [];
        if (detail.content_deleted === true) {
          setAttachments((prev) => prev.map((item) => (
            attachmentKeyOf(item) === contentHash
              ? {
                  ...item,
                  content_available: false,
                  deletion_status: "cleanup_pending",
                  cleanup_failed: cleanupFailed,
                  url: "",
                  relative_path: "",
                }
              : item
          )));
          setAttachmentEditor((prev) => (prev?.key === contentHash ? null : prev));
        }
        const failedLabel = cleanupFailed.length
          ? ` (${cleanupFailed.join(", ")})`
          : "";
        setActionStatus(
          `${detail.message || "Attachment cleanup is incomplete"}${failedLabel}. Retry cleanup from this card.`,
        );
        return;
      }
      setActionStatus(
        typeof detail === "string" && detail
          ? `Delete failed: ${detail}`
          : detail && typeof detail === "object" && detail.message
            ? `Delete failed: ${detail.message}`
          : "Delete failed.",
      );
    } finally {
      setAttachmentActionBusy("");
    }
  }, [mirrorAttachmentFolder]);

  const handleViewerAttachmentChange = useCallback(
    (descriptor) => {
      const contentHash = attachmentKeyOf(descriptor);
      if (!contentHash) return;
      replaceAttachment(contentHash, descriptor);
      if (Object.prototype.hasOwnProperty.call(descriptor, "folder")) {
        mirrorAttachmentFolder(contentHash, descriptor.folder || "");
      }
    },
    [mirrorAttachmentFolder, replaceAttachment],
  );

  const handleAttachmentDragStart = useCallback((event, attachment) => {
    const key = attachmentKeyOf(attachment);
    if (!key) return;
    setAttachmentDragHash(key);
    setDraggingFolderName("");
    if (event?.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", key);
    }
  }, []);

  const clearAttachmentDragState = useCallback(() => {
    setAttachmentDragHash("");
    setDragOverAttachmentFolder("");
  }, []);

  const handleFolderChipDragStart = useCallback((event, folderName) => {
    if (
      !folderName
      || folderName === ATTACHMENT_FOLDER_ALL
      || folderName === ATTACHMENT_FOLDER_UNSORTED
    ) {
      return;
    }
    setDraggingFolderName(folderName);
    setAttachmentDragHash("");
    if (event?.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", folderName);
    }
  }, []);

  const clearFolderDragState = useCallback(() => {
    setDraggingFolderName("");
    setDragOverAttachmentFolder("");
  }, []);

  const handleFolderDragOver = useCallback(
    (event, folderName) => {
      if (!attachmentDragHash && !draggingFolderName) return;
      event.preventDefault();
      if (dragOverAttachmentFolder !== folderName) {
        setDragOverAttachmentFolder(folderName);
      }
    },
    [attachmentDragHash, dragOverAttachmentFolder, draggingFolderName],
  );

  const handleFolderDragLeave = useCallback(
    (event, folderName) => {
      const nextTarget = event.relatedTarget;
      if (nextTarget && event.currentTarget?.contains(nextTarget)) return;
      if (dragOverAttachmentFolder === folderName) {
        setDragOverAttachmentFolder("");
      }
    },
    [dragOverAttachmentFolder],
  );

  const handleFolderDrop = useCallback(
    (event, folderName) => {
      event.preventDefault();
      const targetFolder =
        folderName === ATTACHMENT_FOLDER_ALL ? ATTACHMENT_FOLDER_UNSORTED : folderName;

      if (draggingFolderName) {
        const safeTarget = normalizeAttachmentFolderName(String(targetFolder || ""));
        if (
          safeTarget
          && safeTarget !== ATTACHMENT_FOLDER_UNSORTED
          && safeTarget !== draggingFolderName
        ) {
          setAttachmentFolderOrder((prev) => {
            const fromIndex = prev.indexOf(draggingFolderName);
            const toIndex = prev.indexOf(safeTarget);
            if (fromIndex < 0 || toIndex < 0) return prev;
            const next = [...prev];
            const [moved] = next.splice(fromIndex, 1);
            next.splice(toIndex, 0, moved);
            return next;
          });
        }
        clearFolderDragState();
        return;
      }

      const sourceKey = attachmentDragHash || event.dataTransfer?.getData("text/plain") || "";
      const safeKey = String(sourceKey || "").trim();
      if (!safeKey) {
        setDragOverAttachmentFolder("");
        return;
      }
      assignAttachmentToFolder(safeKey, targetFolder);
      clearAttachmentDragState();
    },
    [
      assignAttachmentToFolder,
      attachmentDragHash,
      clearAttachmentDragState,
      clearFolderDragState,
      draggingFolderName,
    ],
  );

  const openDocFile = useCallback(
    (doc) => {
      const url = getDocOpenUrl(doc);
      if (url) {
        window.open(url, "_blank", "noopener,noreferrer");
        setActionStatus("Opened file preview.");
        return;
      }
      revealKnowledgeDoc(doc);
    },
    [revealKnowledgeDoc],
  );

  const ingestFolder = useCallback(async () => {
    setIngestBusy(true);
    setIngestResult(null);
    setActionStatus("");
    try {
      const parsedLimit = Number.parseInt(ingestLimit, 10);
      const limit =
        Number.isFinite(parsedLimit) && parsedLimit > 0 ? parsedLimit : undefined;
      const extensions = ingestExtensions
        .split(",")
        .map((token) => token.trim())
        .filter(Boolean);
      const payload = {
        path: ingestFolderPath.trim() || "workspace",
        recursive: !!ingestRecursive,
      };
      if (limit) payload.limit = limit;
      if (extensions.length) payload.extensions = extensions;
      const res = await axios.post("/api/knowledge/ingest-folder", payload);
      setIngestResult(res.data || null);
      setDocumentView("library");
      await loadDocs();
      setActionStatus("Folder ingest completed.");
      setActiveActionModal(null);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      setActionStatus(
        typeof detail === "string" && detail
          ? `Folder ingest failed: ${detail}`
          : "Folder ingest failed.",
      );
    } finally {
      setIngestBusy(false);
    }
  }, [ingestExtensions, ingestFolderPath, ingestLimit, ingestRecursive, loadDocs]);

  const filteredDocs = useMemo(() => {
    let rows = inWorkspace ? workspace?.docs || [] : docs.map((d) => {
      const meta = d?.meta && typeof d.meta === "object" ? d.meta : {};
      const folderPath = getDocFolderPath(meta);
      const baseName = getDocBaseName(meta);
      const sourceInfo = classifyDocSource(meta);
      return {
        ...d,
        meta,
        folderPath,
        baseName,
        ...sourceInfo,
      };
    });
    if (!inWorkspace && documentView !== "library") {
      rows = rows.filter((d) => documentOrigin(d.meta) === documentView);
    }
    if (!showMemoryItems) rows = rows.filter((d) => !d.isMemory);
    if (!showExternalItems) rows = rows.filter((d) => !d.isExternal);
    if (!showDerivedItems) rows = rows.filter((d) => !d.isDerived);
    if (!showArchived) rows = rows.filter((d) => d?.meta?.archived !== true);

    const query =
      searchMode === DOC_SEARCH_MODES.CATALOG ? searchQuery.trim().toLowerCase() : "";
    if (query) {
      rows = rows.filter((d) => {
        const id = String(d.id || "").toLowerCase();
        const title = String(d.meta?.title || d.baseName || "").toLowerCase();
        const source = String(d.meta?.source || "").toLowerCase();
        const folder = String(d.folderPath || "").toLowerCase();
        return (
          id.includes(query) ||
          title.includes(query) ||
          source.includes(query) ||
          folder.includes(query)
        );
      });
    }
    const direction = sortDir === "asc" ? 1 : -1;
    const getter =
      sortBy === "title"
        ? (d) => String(d.meta?.title || d.baseName || "")
        : sortBy === "folder"
          ? (d) => String(d.folderPath || "")
          : (d) => String(d.id || "");
    rows = [...rows].sort((a, b) => {
      const av = getter(a);
      const bv = getter(b);
      const cmp = av.localeCompare(bv, undefined, { numeric: true, sensitivity: "base" });
      if (cmp !== 0) return cmp * direction;
      return String(a.id || "").localeCompare(String(b.id || "")) * direction;
    });
    return rows;
  }, [
    docs,
    inWorkspace,
    workspace,
    documentView,
    searchMode,
    searchQuery,
    showArchived,
    showDerivedItems,
    showExternalItems,
    showMemoryItems,
    sortBy,
    sortDir,
  ]);

  useEffect(() => {
    const focusKey = String(focusId || "").trim();
    if (documentView !== "library" || !focusKey || !filteredDocs.length) return;
    const matchedDoc = resolveFocusedDoc(filteredDocs, focusKey);
    if (!matchedDoc?.id) return;
    if (focusedDocRef.current === `${focusKey}:${matchedDoc.id}`) return;
    focusedDocRef.current = `${focusKey}:${matchedDoc.id}`;
    loadDocBody(matchedDoc, "view");
  }, [documentView, filteredDocs, focusId, loadDocBody]);

  const hiddenCounts = useMemo(() => {
    let memory = 0;
    let external = 0;
    let derived = 0;
    docs.forEach((d) => {
      const meta = d?.meta && typeof d.meta === "object" ? d.meta : {};
      const flags = classifyDocSource(meta);
      if (flags.isMemory) memory += 1;
      if (flags.isExternal) external += 1;
      if (flags.isDerived) derived += 1;
    });
    return { memory, external, derived };
  }, [docs]);

  const folderTree = useMemo(() => {
    const createNode = (name, path) => ({
      name,
      path,
      documents: [],
      children: new Map(),
      sortKey: 0,
      totalCount: 0,
    });
    const root = createNode("", "");
    filteredDocs.forEach((doc, index) => {
      const segments = splitFolderPath(doc.folderPath);
      if (!segments.length) {
        root.documents.push({ doc, index });
        root.sortKey = Math.max(root.sortKey, index);
        return;
      }
      let node = root;
      segments.forEach((segment) => {
        const childPath = node.path ? `${node.path}/${segment}` : segment;
        if (!node.children.has(segment)) {
          node.children.set(segment, createNode(segment, childPath));
        }
        node = node.children.get(segment);
        node.sortKey = Math.max(node.sortKey, index);
      });
      node.documents.push({ doc, index });
    });

    const finalize = (node) => {
      node.documents.sort((a, b) => a.index - b.index);
      const children = Array.from(node.children.values());
      children.forEach(finalize);
      node.totalCount =
        node.documents.length +
        children.reduce((sum, child) => sum + (child.totalCount || 0), 0);
      const childMax = children.reduce(
        (max, child) => Math.max(max, child.sortKey || 0),
        0,
      );
      node.sortKey = Math.max(node.sortKey || 0, childMax);
      node.childList = children.sort(
        (a, b) => (b.sortKey || 0) - (a.sortKey || 0) || a.name.localeCompare(b.name),
      );
      return node;
    };

    return finalize(root);
  }, [filteredDocs]);

  const toggleDocFolder = useCallback((path) => {
    setCollapsedDocFolders((prev) => {
      const next = new Set(prev);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  }, []);

  const closeDocInspector = useCallback(() => {
    if (activeDocSaving) return;
    docRequest.current += 1;
    setActiveDoc(null);
    setActiveDocDraft(null);
    setActiveDocBody("");
    setActiveDocError("");
    setActiveDocMode("view");
    setActiveDocEditorSurface("text");
  }, [activeDocSaving]);

  const openDoc = useCallback(
    async (doc) => {
      await loadDocBody(doc, "view");
    },
    [loadDocBody],
  );

  const editDoc = useCallback(
    async (doc) => {
      await loadDocBody(doc, "edit");
    },
    [loadDocBody],
  );

  const saveActiveDoc = useCallback(async () => {
    if (!activeDoc?.id) return;
    const request = docRequest.current;
    const profile = describeDocEditingProfile(activeDoc);
    if (!profile.editable) {
      setActiveDocMode("view");
      setActiveDocError(profile.helperText);
      return;
    }
    setActiveDocSaving(true);
    setActiveDocError("");
    try {
      await axios.put(`/api/knowledge/${encodeURIComponent(String(activeDoc.id))}`, {
        text: editorBody,
      });
      await loadDocs();
      if (request !== docRequest.current) return;
      setActiveDocBody(editorBody);
      setActiveDocDraft(null);
      setActiveDocMode("view");
    } catch {
      if (request === docRequest.current) setActiveDocError("Save failed. Check backend logs.");
    } finally {
      setActiveDocSaving(false);
    }
  }, [activeDoc, editorBody, loadDocs]);

  const deleteDoc = useCallback(
    async (doc) => {
      if (!doc?.id) return;
      if (!window.confirm("Delete document?")) return;
      try {
        await axios.delete(`/api/knowledge/${encodeURIComponent(String(doc.id))}`);
        loadDocs();
        if (activeDoc?.id === doc.id) closeDocInspector();
      } catch {
        alert("Delete failed.");
      }
    },
    [activeDoc?.id, closeDocInspector, loadDocs],
  );

  const sortedAttachments = useMemo(() => {
    return attachments.filter((a) => documentView === "library" || documentOrigin(a) === documentView).sort((a, b) => {
      const aTime = a.uploaded_at ? new Date(a.uploaded_at).getTime() : 0;
      const bTime = b.uploaded_at ? new Date(b.uploaded_at).getTime() : 0;
      if (aTime !== bTime) return bTime - aTime;
      return (b.size || 0) - (a.size || 0);
    });
  }, [attachments, documentView]);

  const attachmentFolders = useMemo(() => {
    const seen = new Set();
    const ordered = [];
    const pushFolder = (folderName) => {
      const safeFolder = normalizeAttachmentFolderName(String(folderName || ""));
      if (
        !safeFolder
        || safeFolder === ATTACHMENT_FOLDER_ALL
        || safeFolder === ATTACHMENT_FOLDER_UNSORTED
        || seen.has(safeFolder)
      ) {
        return;
      }
      seen.add(safeFolder);
      ordered.push(safeFolder);
    };
    attachmentFolderOrder.forEach((folderName) => {
      pushFolder(folderName);
    });
    Object.values(attachmentFolderAssignments).forEach((folderName) => {
      pushFolder(folderName);
    });
    sortedAttachments.forEach((attachment) => pushFolder(getAttachmentFolderFor(attachment)));
    return ordered;
  }, [
    attachmentFolderAssignments,
    attachmentFolderOrder,
    getAttachmentFolderFor,
    sortedAttachments,
  ]);

  useEffect(() => {
    if (
      activeAttachmentFolder !== ATTACHMENT_FOLDER_ALL
      && activeAttachmentFolder !== ATTACHMENT_FOLDER_UNSORTED
      && !attachmentFolders.includes(activeAttachmentFolder)
    ) {
      setActiveAttachmentFolder(ATTACHMENT_FOLDER_ALL);
    }
  }, [activeAttachmentFolder, attachmentFolders]);

  const attachmentFolderCounts = useMemo(() => {
    const counts = {
      [ATTACHMENT_FOLDER_ALL]: sortedAttachments.length,
      [ATTACHMENT_FOLDER_UNSORTED]: 0,
    };
    attachmentFolders.forEach((folderName) => {
      counts[folderName] = 0;
    });
    sortedAttachments.forEach((att) => {
      const folderName = getAttachmentFolderFor(att);
      counts[folderName] = (counts[folderName] || 0) + 1;
    });
    return counts;
  }, [attachmentFolders, getAttachmentFolderFor, sortedAttachments]);

  const searchedAttachments = useMemo(() => {
    const term = (documentView === "library" ? attachmentQuery : searchQuery).trim().toLowerCase();
    if (!term) return sortedAttachments;
    return sortedAttachments.filter((att) => {
      const name = (att.filename || "").toLowerCase();
      const displayName = String(att.display_name || "").toLowerCase();
      const hash = (att.content_hash || "").toLowerCase();
      const sourceLabel = String(att.source_sync_label || att.source_sync_namespace || "").toLowerCase();
      const sourceUrl = String(att.source_url || "").toLowerCase();
      const relativePath = String(att.relative_path || "").toLowerCase();
      const folder = String(att.folder || "").toLowerCase();
      return (
        name.includes(term)
        || displayName.includes(term)
        || hash.includes(term)
        || sourceLabel.includes(term)
        || sourceUrl.includes(term)
        || relativePath.includes(term)
        || folder.includes(term)
      );
    });
  }, [sortedAttachments, attachmentQuery, documentView, searchQuery]);

  const filteredAttachments = useMemo(() => {
    if (activeAttachmentFolder === ATTACHMENT_FOLDER_ALL) return searchedAttachments;
    return searchedAttachments.filter((att) => {
      const folderName = getAttachmentFolderFor(att);
      if (activeAttachmentFolder === ATTACHMENT_FOLDER_UNSORTED) {
        return folderName === ATTACHMENT_FOLDER_UNSORTED;
      }
      return folderName === activeAttachmentFolder;
    });
  }, [activeAttachmentFolder, getAttachmentFolderFor, searchedAttachments]);

  const viewableAttachments = useMemo(
    () => filteredAttachments.filter(
      (attachment) => attachment.content_available !== false && Boolean(attachment.url),
    ),
    [filteredAttachments],
  );
  const attachmentViewerItems = useMemo(
    () => buildAttachmentViewerItems(viewableAttachments),
    [viewableAttachments],
  );
  const attachmentViewerIndexByKey = useMemo(
    () => new Map(
      viewableAttachments.map((attachment, index) => [attachmentKeyOf(attachment), index]),
    ),
    [viewableAttachments],
  );

  const docCountLabel = useMemo(() => {
    const count = filteredDocs.length;
    if (!count) return "No documents in the current view.";
    return `${count} document${count === 1 ? "" : "s"} in current view`;
  }, [filteredDocs.length]);

  const ragUpdatedLabel = ragStatus?.last_modified
    ? formatTimestamp(ragStatus.last_modified)
    : null;
  const docsSummaryTooltip = useMemo(() => {
    const lines = [
      "The library contains indexed documents and saved attachments.",
      "Folder imports start in data/files/workspace.",
    ];
    if (hiddenCounts.memory > 0 && !showMemoryItems) {
      lines.push(`Hidden memory items: ${hiddenCounts.memory}`);
    }
    if (hiddenCounts.external > 0 && !showExternalItems) {
      lines.push(`Hidden external-path items: ${hiddenCounts.external}`);
    }
    if (hiddenCounts.derived > 0 && !showDerivedItems) {
      lines.push(`Hidden derived items: ${hiddenCounts.derived}`);
    }
    if (ragStatus?.backend) {
      lines.push(`Backend: ${ragStatus.backend}`);
    }
    if (ragStatus?.aux_models?.text_embeddings) {
      const textEmbeddings = ragStatus.aux_models.text_embeddings;
      lines.push(
        `Text embeddings: ${textEmbeddings.state || "unknown"} (${textEmbeddings.model || "default"})`,
      );
    }
    if (ragStatus?.aux_models?.clip_embeddings) {
      const clipEmbeddings = ragStatus.aux_models.clip_embeddings;
      lines.push(
        `CLIP embeddings: ${clipEmbeddings.state || "unknown"} (${clipEmbeddings.model || "default"})`,
      );
    }
    if (ragUpdatedLabel) {
      lines.push(`Updated: ${ragUpdatedLabel}`);
    }
    if (!ragStatus) {
      lines.push("Backend details load when you open this info panel.");
    }
    if (actionStatus) {
      lines.push(`Last action: ${actionStatus}`);
    }
    return lines.join("\n");
  }, [
    actionStatus,
    hiddenCounts.derived,
    hiddenCounts.external,
    hiddenCounts.memory,
    ragStatus,
    ragStatus?.backend,
    ragUpdatedLabel,
    showDerivedItems,
    showExternalItems,
    showMemoryItems,
  ]);
  const activeDocOpenUrl = useMemo(() => getDocOpenUrl(activeDoc), [activeDoc]);
  const activeDocPreviewKind = useMemo(() => getDocPreviewKind(activeDoc), [activeDoc]);
  const activeTabularExtension = activeDoc?.workspacePath ? "" : tabularExtension(activeDoc);
  const activeDocIsTabular = Boolean(activeTabularExtension);
  const tableDelimiter = ["tsv", "tab"].includes(activeTabularExtension) ? "\t" : undefined;
  const activeDocIsMarkdown = useMemo(() => !activeDoc?.workspacePath && isMarkdownDoc(activeDoc), [activeDoc]);
  const activeDocProfile = useMemo(() => describeDocEditingProfile(activeDoc), [activeDoc]);
  const canPreviewActiveDoc =
    Boolean(activeDocOpenUrl) && activeDocPreviewKind !== "other";

  const closeActionModal = () => {
    setActiveActionModal(null);
    setUploadStatus("");
    setTextStatus("");
    setIngestResult(null);
    clearUploadState();
  };

  const renderActionModalBody = () => {
    if (activeActionModal === "file") {
      return (
        <>
          <h3>Upload file</h3>
          <div className="history-modal-body">
            <label className="history-modal-field">
              <span>File</span>
              <input type="file" onChange={onUploadChange} />
            </label>
            {uploadFile && (
              <div className="history-modal-helper">
                {uploadFile.name} ({formatBytes(uploadFile.size)})
              </div>
            )}
            {uploadPreview && (
              <div className="preview">
                <MediaViewer src={uploadPreview} showLink={false} file={uploadFile} />
              </div>
            )}
            {uploadStatus === "error" && (
              <div className="status-note warn">Upload failed. Try again.</div>
            )}
          </div>
          <div className="history-modal-actions">
            <button type="button" onClick={closeActionModal}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={uploadDocument}
              disabled={!uploadFile || uploadStatus === "ingesting"}
            >
              {uploadStatus === "ingesting" ? "Uploading..." : "Upload"}
            </button>
          </div>
        </>
      );
    }
    if (activeActionModal === "folder") {
      return (
        <>
          <h3>Import folder</h3>
          <div className="history-modal-body">
            <label className="history-modal-field">
              <span>Folder path (under data/files)</span>
              <input
                type="text"
                value={ingestFolderPath}
                onChange={(event) => setIngestFolderPath(event.target.value)}
                placeholder="workspace"
              />
            </label>
            <label className="history-modal-field">
              <span>Extensions</span>
              <input
                type="text"
                value={ingestExtensions}
                onChange={(event) => setIngestExtensions(event.target.value)}
                placeholder="txt,md,pdf,csv,json"
              />
            </label>
            <label className="history-modal-field">
              <span>Limit (optional)</span>
              <input
                type="number"
                min="1"
                value={ingestLimit}
                onChange={(event) => setIngestLimit(event.target.value)}
                placeholder="0 = no limit"
              />
            </label>
            <label className="history-modal-field">
              <span>
                <input
                  type="checkbox"
                  checked={ingestRecursive}
                  onChange={(event) => setIngestRecursive(!!event.target.checked)}
                />{" "}
                Include subfolders
              </span>
            </label>
            {ingestResult ? (
              <div className="status-note">
                ingested {ingestResult.count || 0}
                {typeof ingestResult.skipped?.length === "number"
                  ? ` | skipped ${ingestResult.skipped.length}`
                  : ""}
                {typeof ingestResult.errors?.length === "number"
                  ? ` | errors ${ingestResult.errors.length}`
                  : ""}
              </div>
            ) : null}
          </div>
          <div className="history-modal-actions">
            <button type="button" onClick={closeActionModal}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={ingestFolder}
              disabled={ingestBusy || !ingestFolderPath.trim()}
            >
              {ingestBusy ? "Importing..." : "Import"}
            </button>
          </div>
        </>
      );
    }
    if (activeActionModal === "note") {
      return (
        <>
          <h3>Quick note</h3>
          <div className="history-modal-body">
            <label className="history-modal-field">
              <span>Source / title</span>
              <input
                type="text"
                value={textSource}
                onChange={(event) => setTextSource(event.target.value)}
                placeholder="meeting-notes"
              />
            </label>
            <label className="history-modal-field">
              <span>Kind</span>
              <input
                type="text"
                value={textKind}
                onChange={(event) => setTextKind(event.target.value)}
                placeholder="note"
              />
            </label>
            <label className="history-modal-field">
              <span>Content</span>
              <textarea
                rows={5}
                value={textBody}
                onChange={(event) => setTextBody(event.target.value)}
                placeholder="Paste text to store and retrieve later."
              />
            </label>
            {textStatus === "missing" && (
              <div className="status-note warn">Enter text before saving.</div>
            )}
            {textStatus === "error" && (
              <div className="status-note warn">Save failed. Check logs.</div>
            )}
          </div>
          <div className="history-modal-actions">
            <button type="button" onClick={closeActionModal}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={saveTextDoc}
              disabled={textStatus === "saving" || !textBody.trim()}
            >
              {textStatus === "saving" ? "Saving..." : "Save"}
            </button>
          </div>
        </>
      );
    }
    return null;
  };

  const sourceFilters = [
    { label: "Archived documents", checked: showArchived, onChange: setShowArchived },
    { label: "Memories", checked: showMemoryItems, onChange: setShowMemoryItems },
    { label: "External paths", checked: showExternalItems, onChange: setShowExternalItems },
    { label: "Generated captions", checked: showDerivedItems, onChange: setShowDerivedItems },
  ];
  const changeDocumentView = (view) => {
    setDocumentView(view);
    if (view === "workspace") setSearchQuery((query) => query.slice(0, 256));
    setSearchMode(DOC_SEARCH_MODES.CATALOG);
    closeDocInspector();
    setActiveAttachmentFolder(ATTACHMENT_FOLDER_ALL);
  };
  const sortValue = `${sortBy}:${sortDir}`;
  const filterSummary = [
    documentView !== "library" && DOC_SOURCES.find(([value]) => value === documentView)?.[1],
    DOC_SEARCH_OPTIONS.find(([value]) => value === searchMode)?.[1],
    searchMode === DOC_SEARCH_MODES.SEMANTIC
      ? DOC_RETRIEVAL_OPTIONS.find(([value]) => value === semanticMode)?.[1]
      : null,
    DOC_LAYOUT_OPTIONS.find(([value]) => value === docViewMode)?.[1],
    DOC_SORT_OPTIONS.find(([value]) => value === sortValue)?.[1],
    ...sourceFilters.filter((filter) => !inWorkspace && filter.checked).map((filter) => filter.label),
  ].filter(Boolean).join(" · ");
  const filterFields = [
    ...(!inWorkspace ? [{ label: "Source", value: documentView, onChange: changeDocumentView, options: DOC_SOURCES, disabled: activeDocSaving }] : []),
    ...(documentView === "library" ? [{ label: "Search method", value: searchMode, onChange: setSearchMode, options: DOC_SEARCH_OPTIONS }] : []),
    ...(searchMode === DOC_SEARCH_MODES.SEMANTIC ? [{
      label: "Search content", value: semanticMode, onChange: setSemanticMode, options: DOC_RETRIEVAL_OPTIONS,
    }] : []),
    { label: "Layout", value: docViewMode, onChange: setDocViewMode, options: DOC_LAYOUT_OPTIONS },
    {
      label: "Sort documents", value: sortValue, options: DOC_SORT_OPTIONS,
      onChange: (value) => {
        const [nextSort, nextDirection] = value.split(":");
        setSortBy(nextSort);
        setSortDir(nextDirection);
      },
    },
  ];

  return (
    <div className="documents-tab">
      <section className="documents-toolbar" aria-label="Document controls">
        <div className="documents-toolbar-main">
          <ControlField label="Location">
            <select value={inWorkspace ? "workspace" : "library"} disabled={activeDocSaving}
              onChange={(event) => changeDocumentView(event.target.value)}>
              <option value="library">Document library</option>
              <option value="workspace">Workspace folder</option>
            </select>
          </ControlField>
          <ControlField label="Search documents" className="documents-search-field">
            <input
              type="search"
              maxLength={inWorkspace ? 256 : undefined}
              placeholder={inWorkspace ? "Search by filename or folder" : searchMode === DOC_SEARCH_MODES.SEMANTIC
                ? "Describe text or an image to find"
                : "Search by title, ID, source, or folder"}
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value)}
            />
          </ControlField>
          {!inWorkspace && <div ref={addMenuRef} className="documents-add-menu">
            <DisclosurePanel title="Add" open={addMenuOpen} onToggle={setAddMenuOpen}>
              {DOC_ADD_ACTIONS.map((action) => (
                <button
                  type="button"
                  key={action.key}
                  onClick={() => {
                    setAddMenuOpen(false);
                    setActiveActionModal(action.key);
                  }}
                >
                  <span>{action.label}</span>
                  <span className="documents-add-hint">{action.hint}</span>
                </button>
              ))}
            </DisclosurePanel>
          </div>}
        </div>
        <DisclosurePanel title="Filters" summary={filterSummary} className="documents-filters">
          <div className="documents-filter-grid">
            {filterFields.map((field) => (
              <ControlField key={field.label} label={field.label}>
                <select value={field.value} disabled={field.disabled} onChange={(event) => field.onChange(event.target.value)}>
                  {field.options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </ControlField>
            ))}
          </div>
          {!inWorkspace && <fieldset className="documents-source-filters">
            <legend>Also show</legend>
            {sourceFilters.map((filter) => (
              <ControlField key={filter.label} label={filter.label}>
                <input
                  type="checkbox"
                  checked={filter.checked}
                  onChange={(event) => filter.onChange(event.target.checked)}
                />
              </ControlField>
            ))}
          </fieldset>}
        </DisclosurePanel>
      </section>

      {!inWorkspace && <section className="docs-summary">
        <div className="docs-summary-head">
          <p title={docsSummaryTooltip}>{docCountLabel}</p>
          <button
            ref={docsInfoButtonRef}
            type="button"
            className={`docs-summary-help${docsInfoOpen ? " is-open" : ""}`}
            title={docsSummaryTooltip}
            aria-expanded={docsInfoOpen}
            onClick={() => {
              setDocsInfoOpen((prev) => {
                const next = !prev;
                if (!prev && !ragStatus) {
                  loadRagStatus();
                }
                return next;
              });
            }}
          >
            Details
          </button>
        </div>
        {docsInfoOpen ? (
          <div ref={docsInfoPanelRef} className="docs-summary-popover" role="note">
            <p>{docCountLabel}</p>
            {ragStatus ? (
              <p className="status-note">
                backend: {ragStatus.backend || "local"}
                {ragUpdatedLabel ? ` | updated ${ragUpdatedLabel}` : ""}
              </p>
            ) : (
              <p className="status-note">Loading backend details...</p>
            )}
            <p className="status-note" style={{ whiteSpace: "pre-line" }}>
              {docsSummaryTooltip}
            </p>
          </div>
        ) : null}
      </section>}
      {inWorkspace && workspace?.truncated && <p className="status-note">Showing 100 files. Narrow the search to find more.</p>}
      {actionStatus ? <p className="status-note">{actionStatus}</p> : null}

      {searchMode === DOC_SEARCH_MODES.SEMANTIC && (
        <section className="text-ingest-panel" style={{ marginTop: 4 }}>
          <h3>Semantic results</h3>
          {semanticWarnings.length ? (
            <div className="status-note warn" role="note">
              {semanticWarnings.join(", ")}
            </div>
          ) : null}
          {semanticError ? <div className="status-note warn">{semanticError}</div> : null}
          {semanticLoading ? (
            <div className="status-note">Searching...</div>
          ) : searchQuery.trim() && visibleSemanticMatches.length === 0 ? (
            <div className="status-note">No matches.</div>
          ) : null}
          {visibleSemanticMatches.length ? (
            <table style={{ marginTop: 10 }}>
              <thead>
                <tr>
                  <th>score</th>
                  <th>source</th>
                  <th>kind</th>
                  <th>preview</th>
                  <th>actions</th>
                </tr>
              </thead>
              <tbody>
                {visibleSemanticMatches.map((match) => {
                  const meta =
                    match.metadata && typeof match.metadata === "object" ? match.metadata : {};
                  const previewText =
                    typeof match.text === "string"
                      ? match.text.replace(/\s+/g, " ").trim()
                      : "";
                  const preview =
                    previewText.length > 180 ? `${previewText.slice(0, 177)}...` : previewText;
                  const kind = meta.kind || meta.type || "document";
                  const excluded = !!(meta.rag_excluded || meta.excluded);
                  const score =
                    typeof match.score === "number" && Number.isFinite(match.score)
                      ? match.score
                      : null;
                  const safeUrl =
                    typeof meta.url === "string" &&
                    (meta.url.startsWith("/") || /^https?:\/\//i.test(meta.url))
                      ? meta.url
                      : null;
                  return (
                    <tr key={match.id || meta.source || preview}>
                      <td>{score === null ? "-" : score.toFixed(3)}</td>
                      <td>{meta.source || match.id || "-"}</td>
                      <td>{kind}</td>
                      <td title={previewText}>{preview || "-"}</td>
                      <td>
                        <button type="button" onClick={() => openKnowledge(match)} title="View in Knowledge">
                          view
                        </button>
                        <button
                          type="button"
                          onClick={async () => {
                            await toggleExclude(match);
                            await runSemanticSearch(searchQuery, semanticMode);
                            loadDocs();
                          }}
                          title={
                            excluded
                              ? "Include: allow retrieval again"
                              : "Exclude: keep stored but omit from retrieval"
                          }
                        >
                          {excluded ? "include" : "exclude"}
                        </button>
                        {safeUrl && (
                          <a href={safeUrl} target="_blank" rel="noreferrer" style={{ marginLeft: 8 }}>
                            open file
                          </a>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          ) : null}
        </section>
      )}

      {activeDoc ? (
        <section className="doc-inspector-panel" aria-live="polite">
          <div className="doc-inspector-header">
            <div className="doc-inspector-title-wrap">
              <h3>{activeDoc.meta?.title || activeDoc.baseName || activeDoc.id}</h3>
              <p>{activeDoc.meta?.source || activeDoc.baseName || activeDoc.id}</p>
              <div className="doc-inspector-format-row">
                <span
                  className={`doc-inspector-format-badge${activeDocProfile.editable ? " is-editable" : " is-read-only"}`}
                >
                  {activeDocProfile.formatLabel}
                </span>
                <span className="doc-inspector-format-help">{activeDocProfile.helperText}</span>
              </div>
            </div>
            <div className="doc-inspector-actions">
              {activeDocOpenUrl ? (
                <button
                  type="button"
                  onClick={() => openDocFile(activeDoc)}
                  title="Open file in a new tab"
                >
                  Open file
                </button>
              ) : null}
              {activeDoc?.isFilesystem ? (
                <button
                  type="button"
                  onClick={() => revealKnowledgeDoc(activeDoc)}
                  title="Reveal file in your OS file browser"
                >
                  Open location
                </button>
              ) : null}
              {activeDocProfile.editable && activeDocMode === "view" ? (
                <button
                  type="button"
                  onClick={() => {
                    setActiveDocMode("edit");
                    setActiveDocEditorSurface(activeDocIsTabular ? "table" : "text");
                  }}
                  title={activeDocProfile.editButtonLabel}
                >
                  {activeDocProfile.editButtonLabel}
                </button>
              ) : null}
              {activeDocProfile.editable && activeDocMode === "edit" ? (
                <>
                  {activeDocIsTabular ? (
                    <div className="doc-inspector-editor-toggle" role="group" aria-label="CSV editor mode">
                      <button
                        type="button"
                        className={activeDocEditorSurface === "table" ? "active" : ""}
                        onClick={() => setActiveDocEditorSurface("table")}
                        disabled={activeDocSaving}
                      >
                        Table
                      </button>
                      <button
                        type="button"
                        className={activeDocEditorSurface === "text" ? "active" : ""}
                        onClick={() => setActiveDocEditorSurface("text")}
                        disabled={activeDocSaving}
                      >
                        Raw text
                      </button>
                    </div>
                  ) : null}
                  <button
                    type="button"
                    onClick={saveActiveDoc}
                    disabled={activeDocSaving || activeDocLoading}
                    title={activeDocProfile.saveButtonLabel}
                  >
                    {activeDocSaving ? "Saving..." : activeDocProfile.saveButtonLabel}
                  </button>
                  <button
                    type="button"
                    className="ghost"
                    onClick={() => {
                      setActiveDocDraft(null);
                      setActiveDocError("");
                      setActiveDocMode("view");
                      setActiveDocEditorSurface("text");
                    }}
                    disabled={activeDocSaving}
                  >
                    Cancel edit
                  </button>
                </>
              ) : null}
              <button
                type="button"
                className="ghost"
                onClick={closeDocInspector}
                disabled={activeDocSaving}
                title="Close inspector"
              >
                Close
              </button>
            </div>
          </div>
          {activeDocError ? <div className="status-note warn">{activeDocError}</div> : null}
          {activeDocLoading ? (
            <div className="status-note">Loading document...</div>
          ) : activeDocMode === "edit" ? (
            activeDocIsTabular && activeDocEditorSurface === "table" ? (
              <CsvTableEditor
                key={activeDoc.id}
                text={editorBody}
                delimiter={tableDelimiter}
                onChange={setActiveDocDraft}
                disabled={activeDocSaving}
              />
            ) : (
              <textarea
                className="doc-inspector-editor"
                rows={10}
                value={editorBody}
                onChange={(event) => setActiveDocDraft(event.target.value)}
                disabled={activeDocSaving}
              />
            )
          ) : (
            <>
              {canPreviewActiveDoc ? (
                <div className="doc-inspector-preview">
                  <MediaViewer
                    src={activeDocOpenUrl}
                    alt={activeDoc.meta?.title || activeDoc.baseName || activeDoc.id}
                    showLink={false}
                  />
                </div>
              ) : null}
              {activeDocBody ? (
                activeDocIsTabular ? (
                  <CsvTablePreview text={activeDocBody} delimiter={tableDelimiter} />
                ) : activeDocIsMarkdown ? (
                  <MarkdownPreview text={activeDocBody} />
                ) : (
                  <pre className="doc-inspector-body">{activeDocBody}</pre>
                )
              ) : !activeDocError && (
                <div className="status-note">
                  {canPreviewActiveDoc
                    ? "Preview available above. Text body is empty."
                    : "(empty document)"}
                </div>
              )}
              {activeDoc.truncated && <p className="status-note">Preview limited to the first 16 KiB.</p>}
            </>
          )}
        </section>
      ) : null}

      {filteredDocs.length ? (
        docViewMode === "folders" ? (
          <div className="documents-folder-tree">
            {renderFolderNode(folderTree, 0, true)}
          </div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>id</th>
                <th>title</th>
                <th>source</th>
                <th>folder</th>
                <th>kind</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {filteredDocs.map((d) => (
                <tr key={d.id}>
                  <td>{d.id}</td>
                  <td>{d.meta?.title || d.baseName || ""}</td>
                  <td>{d.meta?.source || "-"}</td>
                  <td>{d.folderPath || "-"}</td>
                  <td>
                    {d.meta?.kind
                      || (Array.isArray(d.meta?.tags)
                        ? d.meta.tags.join(", ")
                        : "-")}
                  </td>
                  <td>
                    <button type="button" onClick={() => openDoc(d)} title="Open document inspector">
                      inspect
                    </button>
                    {describeDocEditingProfile(d).editable ? (
                      <button type="button" onClick={() => editDoc(d)} title="Edit document text">
                        edit text
                      </button>
                    ) : null}
                    {getDocOpenUrl(d) ? (
                      <button type="button" onClick={() => openDocFile(d)} title="Open file in new tab">
                        open file
                      </button>
                    ) : null}
                    {d.isFilesystem ? (
                      <button
                        type="button"
                        onClick={() => revealKnowledgeDoc(d)}
                        title="Reveal file in your OS file browser"
                      >
                        open location
                      </button>
                    ) : null}
                    {!d.workspacePath && <button type="button" onClick={() => deleteDoc(d)} title="Delete document">
                      delete
                    </button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )
      ) : inWorkspace && !workspace ? <p role="status">Loading workspace files…</p>
        : inWorkspace && workspace.error ? <p role="alert">{workspace.error}</p> : (
        <div className="status-note">No documents match this view.</div>
      )}

      {!inWorkspace && documentView !== "note" && <section className="attachments-panel">
        <div className="attachments-header">
          <h3>files</h3>
          <div className="attachments-controls">
            {documentView === "library" && <input
              type="search"
              placeholder="Search files"
              value={attachmentQuery}
              onChange={(event) => setAttachmentQuery(event.target.value)}
            />}
            <button
              type="button"
              onClick={loadAttachments}
              disabled={attachmentsLoading}
              title="Reload files"
            >
              {attachmentsLoading ? "refreshing..." : "refresh"}
            </button>
            <button
              type="button"
              onClick={reindexUploads}
              disabled={attachmentsIndexBusy}
              title="Rebuild image retrieval and generate missing captions using the saved caption setting"
            >
              {attachmentsIndexBusy ? "refreshing index..." : "refresh image index"}
            </button>
          </div>
        </div>
        {attachmentsIndexStatus ? (
          <div className="status-note">
            {typeof attachmentsIndexStatus.reindexed === "number"
              ? [
                  `refreshed ${attachmentsIndexStatus.reindexed} image${attachmentsIndexStatus.reindexed === 1 ? "" : "s"}`,
                  typeof attachmentsIndexStatus.captions_generated === "number"
                    ? `generated ${attachmentsIndexStatus.captions_generated} caption${attachmentsIndexStatus.captions_generated === 1 ? "" : "s"}`
                    : null,
                  typeof attachmentsIndexStatus.captions_unavailable === "number" &&
                  attachmentsIndexStatus.captions_unavailable > 0
                    ? `${attachmentsIndexStatus.captions_unavailable} caption${attachmentsIndexStatus.captions_unavailable === 1 ? "" : "s"} unavailable`
                    : null,
                  typeof attachmentsIndexStatus.failed === "number" &&
                  attachmentsIndexStatus.failed > 0
                    ? `${attachmentsIndexStatus.failed} failed`
                    : null,
                ]
                  .filter(Boolean)
                  .join("; ")
              : attachmentsIndexStatus.cancelled
                ? "Refresh cancelled; no images were sent."
                : attachmentsIndexStatus.error === "caption_status_unavailable"
                  ? "Could not verify the saved caption setting, so no images were processed."
                  : attachmentsIndexStatus.error || "updated"}
          </div>
        ) : null}
        {attachmentsError && <div className="attachments-error">{attachmentsError}</div>}
        <div className="attachments-folders">
          <div className="attachments-folder-create">
            <input
              type="text"
              placeholder="New gallery folder"
              value={newAttachmentFolderName}
              onChange={(event) => setNewAttachmentFolderName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  createAttachmentFolder();
                }
              }}
            />
            <button
              type="button"
              onClick={createAttachmentFolder}
              title="Create a folder for grouping files"
            >
              add folder
            </button>
          </div>
          <div className="attachments-folder-chips">
            {[ATTACHMENT_FOLDER_ALL, ATTACHMENT_FOLDER_UNSORTED, ...attachmentFolders].map(
              (folderName) => {
                const isSpecial =
                  folderName === ATTACHMENT_FOLDER_ALL
                  || folderName === ATTACHMENT_FOLDER_UNSORTED;
                const isActive = activeAttachmentFolder === folderName;
                const isDragOver =
                  dragOverAttachmentFolder === folderName
                  && Boolean(attachmentDragHash || draggingFolderName);
                const label =
                  folderName === ATTACHMENT_FOLDER_ALL
                    ? "all"
                    : folderName === ATTACHMENT_FOLDER_UNSORTED
                      ? "unsorted"
                      : folderName;
                const count = attachmentFolderCounts[folderName] || 0;
                return (
                  <button
                    key={`attachment-folder-${folderName}`}
                    type="button"
                    className={`attachments-folder-chip${isActive ? " active" : ""}${isDragOver ? " drag-over" : ""}`}
                    onClick={() => setActiveAttachmentFolder(folderName)}
                    draggable={!isSpecial}
                    onDragStart={(event) => handleFolderChipDragStart(event, folderName)}
                    onDragEnd={clearFolderDragState}
                    onDragOver={(event) => handleFolderDragOver(event, folderName)}
                    onDragLeave={(event) => handleFolderDragLeave(event, folderName)}
                    onDrop={(event) => handleFolderDrop(event, folderName)}
                    title={
                      isSpecial
                        ? `Show ${label} files`
                        : "Drop images here to assign folder. Drag folder chips to reorder."
                    }
                  >
                    <span>{label}</span>
                    <span className="attachments-folder-count">{count}</span>
                  </button>
                );
              },
            )}
          </div>
        </div>
        {filteredAttachments.length ? (
          <div className="attachments-grid">
            {filteredAttachments.map((att, idx) => {
              const label = att.display_name || att.filename || att.content_hash;
              const assignmentKey = attachmentKeyOf(att);
              const key = assignmentKey || `att-${idx}`;
              const folderName = getAttachmentFolderFor(att);
              const folderLabel =
                folderName === ATTACHMENT_FOLDER_UNSORTED ? "unsorted" : folderName;
              const card = describeAttachmentCard(att, folderLabel);
              const sourceUrl = safeAttachmentSourceUrl(att.source_url);
              const cleanupPending =
                att.content_available === false
                || String(att.deletion_status || "").trim().toLowerCase() === "cleanup_pending";
              const isImage =
                String(att.content_type || "").toLowerCase().startsWith("image/")
                || DOC_IMAGE_EXTENSIONS.has(getDocumentExtension(att.filename || att.url));
              const editorOpen = attachmentEditor?.key === assignmentKey;
              const busy = attachmentActionBusy === assignmentKey;
              const viewerIndex = attachmentViewerIndexByKey.get(assignmentKey);
              return (
                <div
                  key={key}
                  className={`attachments-card${attachmentDragHash === key ? " is-dragging" : ""}`}
                  draggable={Boolean(assignmentKey) && !cleanupPending}
                  onDragStart={(event) => handleAttachmentDragStart(event, att)}
                  onDragEnd={clearAttachmentDragState}
                >
                  {cleanupPending ? (
                    <div className="attachment-cleanup-state" role="status">
                      <strong>Stored file removed</strong>
                      <span>
                        {Array.isArray(att.cleanup_failed) && att.cleanup_failed.length
                          ? `Cleanup still needs: ${att.cleanup_failed.join(", ")}.`
                          : "Retrieval or metadata cleanup still needs a retry."}
                      </span>
                    </div>
                  ) : (
                    <MediaViewer
                      ref={(handle) => {
                        if (!assignmentKey) return;
                        if (handle) mediaViewerRefs.current.set(assignmentKey, handle);
                        else mediaViewerRefs.current.delete(assignmentKey);
                      }}
                      src={att.url}
                      alt={label}
                      showLink={false}
                      contextItems={attachmentViewerItems}
                      contextIndex={viewerIndex ?? 0}
                      onAttachmentChange={handleViewerAttachmentChange}
                    />
                  )}
                  <div className="attachment-meta">
                    <div className="attachment-topline">
                      <span className="attachment-name" title={card.label}>
                        {card.label}
                      </span>
                      <div className="attachment-topline-meta">
                        <div className="attachment-badges">
                          {card.badges.map((badge) =>
                            badge.tooltip ? (
                              <Tooltip
                                key={badge.key}
                                title={badge.tooltip}
                                placement="top"
                                arrow
                                enterTouchDelay={0}
                                leaveTouchDelay={4000}
                              >
                                <button
                                  type="button"
                                  className={badge.className}
                                  aria-label={`${badge.label}. ${badge.tooltip}`}
                                >
                                  {badge.label}
                                </button>
                              </Tooltip>
                            ) : (
                              <span
                                key={badge.key}
                                className={badge.className}
                                title={badge.title}
                              >
                                {badge.label}
                              </span>
                            ),
                          )}
                        </div>
                        <details className="attachment-action-menu">
                          <summary
                            aria-label={`Actions for ${card.label}`}
                            title={`Open actions for ${card.label}`}
                          >
                            actions
                          </summary>
                          <div className="attachment-action-popover">
                            {!cleanupPending ? (
                              <>
                              <button
                                type="button"
                                onClick={(event) => {
                                  mediaViewerRefs.current.get(assignmentKey)?.open();
                                  event.currentTarget.closest("details")?.removeAttribute("open");
                                }}
                              >
                                open viewer
                              </button>
                              {isImage ? (
                                <button
                                  type="button"
                                  onClick={(event) => {
                                    mediaViewerRefs.current.get(assignmentKey)?.editCaption();
                                    event.currentTarget.closest("details")?.removeAttribute("open");
                                  }}
                                  title="Write a manual caption or retry automatic captioning"
                                >
                                  edit caption
                                </button>
                              ) : null}
                              <button
                                type="button"
                                onClick={(event) => {
                                  beginAttachmentEditor(att, "rename");
                                  event.currentTarget.closest("details")?.removeAttribute("open");
                                }}
                                title="Change the gallery label without renaming the stored file"
                              >
                                rename display label
                              </button>
                              <button
                                type="button"
                                onClick={(event) => {
                                  beginAttachmentEditor(att, "move");
                                  event.currentTarget.closest("details")?.removeAttribute("open");
                                }}
                                title="Choose a logical gallery folder without moving the stored file"
                              >
                                move to folder
                              </button>
                              <button
                                type="button"
                                onClick={(event) => {
                                  beginAttachmentEditor(att, "source");
                                  event.currentTarget.closest("details")?.removeAttribute("open");
                                }}
                                title="Record or clear a web source reference without changing Float's saved copy; the page may change later"
                              >
                                edit source provenance
                              </button>
                              <button
                                type="button"
                                onClick={(event) => {
                                  window.open(att.url, "_blank", "noopener,noreferrer");
                                  setActionStatus("Opened Float retrieval copy.");
                                  event.currentTarget.closest("details")?.removeAttribute("open");
                                }}
                              >
                                open Float copy
                              </button>
                              <button
                                type="button"
                                onClick={(event) => {
                                  revealAttachment(att);
                                  event.currentTarget.closest("details")?.removeAttribute("open");
                                }}
                                title="Reveal the durable stored copy in your OS file browser"
                              >
                                reveal stored file
                              </button>
                              </>
                            ) : null}
                            <button
                              type="button"
                              className="attachment-action-danger"
                              onClick={(event) => {
                                deleteAttachment(att);
                                event.currentTarget.closest("details")?.removeAttribute("open");
                              }}
                              disabled={busy}
                              title={cleanupPending
                                ? "Retry removal of the remaining retrieval and metadata records"
                                : "Delete the attachment blob, caption, and retrieval records"}
                            >
                              {busy
                                ? "deleting..."
                                : cleanupPending
                                  ? "retry cleanup"
                                  : "delete attachment + retrieval"}
                            </button>
                          </div>
                        </details>
                      </div>
                    </div>
                    {card.captionText ? (
                      <div className="attachment-caption-line" title={card.captionText}>
                        <span className="attachment-caption-text">{card.captionText}</span>
                      </div>
                    ) : null}
                    {card.secondaryMeta.length ? (
                      <div className="attachment-secondary-line" title={card.secondaryMeta.join(" | ")}>
                        {card.secondaryMeta.join(" • ")}
                      </div>
                    ) : (
                      <div className="attachment-secondary-line attachment-secondary-line--empty" />
                    )}
                    {sourceUrl && !cleanupPending ? (
                      <div className="attachment-location-links" aria-label="Attachment locations">
                        <a
                          href={sourceUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          title={
                            att.source_url_recorded_at
                              ? `Web source recorded ${formatTimestamp(att.source_url_recorded_at)}; it may have changed since import`
                              : "Recorded web source; it may have changed since import"
                          }
                        >
                          recorded source
                        </a>
                        <span aria-hidden="true">|</span>
                        <a
                          href={att.url}
                          target="_blank"
                          rel="noopener noreferrer"
                          title="Open Float's current API retrieval copy"
                        >
                          Float copy
                        </a>
                      </div>
                    ) : null}
                    {editorOpen && !cleanupPending ? (
                      <form
                        className="attachment-inline-editor"
                        aria-label={
                          attachmentEditor.mode === "rename"
                            ? `Rename ${card.label}`
                            : attachmentEditor.mode === "source"
                              ? `Edit source provenance for ${card.label}`
                              : `Move ${card.label}`
                        }
                        onSubmit={(event) => {
                          event.preventDefault();
                          saveAttachmentEditor();
                        }}
                      >
                        <label>
                          {attachmentEditor.mode === "rename"
                            ? "Display label"
                            : attachmentEditor.mode === "source"
                              ? "Recorded source URL"
                              : "Gallery folder"}
                          {attachmentEditor.mode === "rename" ? (
                            <input
                              type="text"
                              value={attachmentEditor.draft}
                              placeholder={att.filename || "Original filename"}
                              autoFocus
                              onChange={(event) =>
                                setAttachmentEditor((prev) => ({
                                  ...prev,
                                  draft: event.target.value,
                                }))
                              }
                            />
                          ) : attachmentEditor.mode === "source" ? (
                            <input
                              type="url"
                              value={attachmentEditor.draft}
                              placeholder="https://example.com/original-page"
                              autoFocus
                              onChange={(event) =>
                                setAttachmentEditor((prev) => ({
                                  ...prev,
                                  draft: event.target.value,
                                }))
                              }
                            />
                          ) : (
                            <select
                              value={attachmentEditor.draft}
                              autoFocus
                              onChange={(event) =>
                                setAttachmentEditor((prev) => ({
                                  ...prev,
                                  draft: event.target.value,
                                }))
                              }
                            >
                              <option value={ATTACHMENT_FOLDER_UNSORTED}>unsorted</option>
                              {attachmentFolders.map((name) => (
                                <option key={`move-${assignmentKey}-${name}`} value={name}>
                                  {name}
                                </option>
                              ))}
                            </select>
                          )}
                        </label>
                        <div className="attachment-inline-editor-actions">
                          <button type="submit" disabled={busy}>
                            {busy ? "saving..." : "save"}
                          </button>
                          <button
                            type="button"
                            onClick={() => setAttachmentEditor(null)}
                            disabled={busy}
                          >
                            cancel
                          </button>
                        </div>
                        <p>
                          {attachmentEditor.mode === "rename"
                            ? `Original filename remains ${att.filename || "unchanged"}.`
                            : attachmentEditor.mode === "source"
                              ? "This is passive provenance, not Float's saved copy. Clear the field to remove it."
                              : "Gallery folders organize the view; they do not move the stored file."}
                        </p>
                      </form>
                    ) : null}
                  </div>
                </div>
              );
            })}
          </div>
        ) : !attachmentsLoading ? (
          <div className="attachments-empty">
            {documentView !== "library" ? "No files match this source."
              : attachmentQuery.trim() || activeAttachmentFolder !== ATTACHMENT_FOLDER_ALL
                ? "No files match this view."
                : "No files yet."}
          </div>
        ) : (
          <div className="attachments-loading">Loading files...</div>
        )}
      </section>}

      {activeActionModal && (
        <div className="history-modal-overlay documents-modal-overlay" onClick={closeActionModal}>
          <div className="history-modal documents-action-modal" onClick={(event) => event.stopPropagation()}>
            {renderActionModalBody()}
          </div>
        </div>
      )}
    </div>
  );

  function renderDocRow(doc, depth) {
    const displayTitle = doc.meta?.title || doc.baseName || doc.id;
    const source = doc.meta?.source || doc.baseName || "-";
    const kind =
      doc.meta?.kind
        || (Array.isArray(doc.meta?.tags) ? doc.meta.tags.join(", ") : "-");
    return (
      <div
        key={`doc-${doc.id}`}
        className="documents-doc-row"
        style={depth ? { paddingLeft: depth * 14 } : undefined}
      >
        <div className="documents-doc-main">
          <button
            type="button"
            className="documents-doc-title"
            onClick={() => openDoc(doc)}
            title={displayTitle}
          >
            {displayTitle}
          </button>
          <span className="documents-doc-source" title={source}>
            {source}
          </span>
        </div>
        <div className="documents-doc-meta">
          <span className="documents-doc-kind">{kind}</span>
          <div className="documents-doc-actions">
            <button type="button" onClick={() => openDoc(doc)} title="Open document inspector">
              inspect
            </button>
            {describeDocEditingProfile(doc).editable ? (
              <button type="button" onClick={() => editDoc(doc)} title="Edit document text">
                edit text
              </button>
            ) : null}
            {getDocOpenUrl(doc) ? (
              <button type="button" onClick={() => openDocFile(doc)} title="Open file in new tab">
                open file
              </button>
            ) : null}
            {doc.isFilesystem ? (
              <button
                type="button"
                onClick={() => revealKnowledgeDoc(doc)}
                title="Reveal file in your OS file browser"
              >
                open location
              </button>
            ) : null}
            {!doc.workspacePath && <button type="button" onClick={() => deleteDoc(doc)} title="Delete document">
              delete
            </button>}
          </div>
        </div>
      </div>
    );
  }

  function renderFolderNode(node, depth, isRoot = false) {
    const key = isRoot ? "__root__" : node.path;
    const collapsed = collapsedDocFolders.has(key);
    const isTopLevelFolder = !isRoot && !node.path.includes("/");
    const shouldCollapseTopLevelScaffold =
      isTopLevelFolder &&
      node.documents.length === 0 &&
      (node.childList || []).length === 1;
    if (shouldCollapseTopLevelScaffold) {
      const [collapsedChild] = node.childList || [];
      return collapsedChild ? renderFolderNode(collapsedChild, depth) : null;
    }
    const childList = node.childList || [];
    const hasDocuments = node.documents.length > 0;
    const hasChildren = childList.length > 0;
    if (isRoot && !hasDocuments && !hasChildren) return null;
    const label = isRoot ? "Top level" : node.name;
    const count = isRoot ? node.documents.length : node.totalCount || node.documents.length;
    const shouldRenderRow = !isRoot || hasDocuments;
    const shouldShowChildren = !collapsed || !shouldRenderRow;
    return (
      <div key={`folder-${key || "root"}`} className="documents-folder-node">
        {shouldRenderRow ? (
          <button
            type="button"
            className={`documents-folder-row${collapsed ? " collapsed" : ""}`}
            style={{ paddingLeft: Math.max(depth * 14, 0) }}
            onClick={() => toggleDocFolder(key)}
            aria-expanded={!collapsed}
            title={!isRoot ? node.path : undefined}
          >
            <span className="documents-folder-caret" aria-hidden="true">
              {collapsed ? ">" : "v"}
            </span>
            <span className="documents-folder-name">{label}</span>
            <span className="documents-folder-count">{count}</span>
          </button>
        ) : null}
        {shouldShowChildren && (
          <div className="documents-folder-children">
            {hasDocuments ? node.documents.map(({ doc }) => renderDocRow(doc, depth + 1)) : null}
            {childList.map((child) => renderFolderNode(child, depth + 1))}
          </div>
        )}
      </div>
    );
  }
};

export default DocumentsTab;

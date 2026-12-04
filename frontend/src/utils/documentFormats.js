export const PLAIN_TEXT_DOC_EXTENSIONS = new Set(["txt", "text"]);
export const MARKDOWN_DOC_EXTENSIONS = new Set([
  "md",
  "markdown",
  "mdown",
  "mkd",
]);
export const EDITABLE_TEXT_DOC_EXTENSIONS = new Set([
  ...PLAIN_TEXT_DOC_EXTENSIONS,
  ...MARKDOWN_DOC_EXTENSIONS,
]);

export const getDocumentExtension = (value) => {
  if (typeof value !== "string") return "";
  const source = value.trim();
  let path = source.split(/[?#]/, 1)[0];
  if (/^(?:https?:)?\/\//i.test(source)) {
    try {
      path = new URL(source, "https://localhost").pathname;
    } catch {
      return "";
    }
  }
  const name = path.split(/[\\/]/).pop();
  const dot = name.lastIndexOf(".");
  if (dot < 0 || dot === name.length - 1) return "";
  return name.slice(dot + 1).toLowerCase();
};

import { expect, it } from "vitest";
import { getDocumentExtension } from "../documentFormats";

it.each([
  ["https://files.example.test/download/123?format=.pdf", ""],
  ["https://files.example.test", ""],
  ["//files.example.test/releases.v2/README", ""],
  ["notes.v2\\drafts\\README", ""],
  ["notes.v2/drafts/", ""],
  ["https://files.example.test/releases.v2/Guide.PDF?version=2#page=3", "pdf"],
  ["notes.v2\\drafts\\work.md", "md"],
])("detects the filename extension in %s", (source, expected) => {
  expect(getDocumentExtension(source)).toBe(expected);
});

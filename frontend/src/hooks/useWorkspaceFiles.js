import { useEffect, useState } from "react";
import axios from "axios";

export default function useWorkspaceFiles(enabled, query) {
  const [listing, setListing] = useState(null);
  useEffect(() => {
    setListing(null);
    if (!enabled) return undefined;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const { data } = await axios.get("/api/documents/workspace", {
          params: { q: query }, signal: controller.signal,
        });
        if (!controller.signal.aborted) {
          const docs = data.files.map((path) => {
            const parts = path.split("/");
            const baseName = parts.pop();
            const source = `workspace/${path}`;
            return {
              id: source, workspacePath: path, baseName, folderPath: parts.join("/"),
              meta: { source, kind: "file" },
            };
          });
          setListing({ query, docs, truncated: data.truncated });
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          const detail = err.response?.data?.detail;
          setListing({ query, docs: [], error: typeof detail === "string" ? detail : "Could not load the workspace." });
        }
      }
    }, query ? 250 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [enabled, query]);
  return enabled && listing?.query === query ? listing : null;
}

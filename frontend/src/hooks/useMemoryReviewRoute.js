import { useLocation, useNavigate } from "react-router-dom";

export const MEMORY_REVIEW_URL = "/knowledge?tab=memory&review=consolidation";

export default function useMemoryReviewRoute() {
  const location = useLocation();
  const navigate = useNavigate();
  const params = new URLSearchParams(location.search);
  const open = params.get("review") === "consolidation";

  function setReviewParam(show, options) {
    const next = new URLSearchParams(location.search);
    if (show) next.set("review", "consolidation");
    else next.delete("review");
    navigate({ pathname: location.pathname, search: next.toString(), hash: location.hash }, options);
  }

  function openReview() {
    if (!open) setReviewParam(true, { state: { ...location.state, openedMemoryReview: true } });
  }

  function closeReview() {
    if (location.state?.openedMemoryReview) navigate(-1);
    else setReviewParam(false, { replace: true, state: location.state });
  }

  function selectSource(key) {
    const query = new URLSearchParams({ tab: "memory", key, returnTo: "memory-review" });
    navigate({ pathname: "/knowledge", search: query.toString() }, { state: { fromMemoryReview: true } });
  }

  function returnToReview() {
    if (location.state?.fromMemoryReview) navigate(-1);
    else navigate(MEMORY_REVIEW_URL, { replace: true });
  }

  function handleReviewLink(event) {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.altKey) return;
    const anchor = event.target.closest?.("a[href]");
    if (!anchor || anchor.hasAttribute("download") || (anchor.target && anchor.target !== "_self")) return;
    if (anchor.origin !== window.location.origin || anchor.pathname !== "/knowledge") return;
    const target = new URLSearchParams(anchor.search);
    if (target.get("tab") !== "memory" || target.get("review") !== "consolidation" || target.has("key")) return;
    // A link in rendered Markdown or the console opens over its originating view.
    event.preventDefault();
    event.stopPropagation();
    openReview();
  }

  return { open, openReview, closeReview, selectSource, returnToReview, handleReviewLink };
}

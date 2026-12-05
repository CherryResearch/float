import React from "react";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import useMemoryReviewRoute from "../../hooks/useMemoryReviewRoute";

const queue = "/knowledge?tab=memory&review=consolidation";

function Surface() {
  const review = useMemoryReviewRoute();
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <div onClickCapture={review.handleReviewLink}>
      <output>{location.pathname + location.search + location.hash}</output>
      {location.pathname === "/" && <textarea aria-label="Chat draft" />}
      <a href={queue}>Review memories</a>
      {review.open && <>
        <button onClick={review.closeReview}>Close review</button>
        <button onClick={() => review.selectSource("desk & room")}>Inspect source</button>
      </>}
      {location.search.includes("returnTo=") && <button onClick={review.returnToReview}>Back to review</button>}
      <button onClick={() => navigate(-1)}>Browser back</button>
    </div>
  );
}

function openAt(path) {
  render(<MemoryRouter initialEntries={[path]}><Surface /></MemoryRouter>);
}

afterEach(cleanup);
describe("Memory review links", () => {
  it("opens over the active conversation, preserves the draft, and respects browser Back", () => {
    openAt("/?session=atlas#message");
    const draft = screen.getByRole("textbox");
    fireEvent.change(draft, { target: { value: "My unfinished question" } });
    fireEvent.click(screen.getByRole("link"));
    expect(screen.getByRole("status")).toHaveTextContent("/?session=atlas&review=consolidation#message");
    expect(screen.getByRole("textbox")).toBe(draft);
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    expect(screen.getByRole("status")).toHaveTextContent("/?session=atlas#message");
    expect(draft).toHaveValue("My unfinished question");
    expect(screen.queryByRole("button", { name: "Close review" })).toBeNull();
  });

  it("opens from a fresh link, returns from an encoded source key, then closes on Memory", () => {
    openAt(queue);
    fireEvent.click(screen.getByRole("button", { name: "Inspect source" }));
    expect(screen.getByRole("status")).toHaveTextContent("key=desk+%26+room&returnTo=memory-review");
    fireEvent.click(screen.getByRole("button", { name: "Back to review" }));
    expect(screen.getByRole("status")).toHaveTextContent(queue);
    fireEvent.click(screen.getByRole("button", { name: "Close review" }));
    expect(screen.getByRole("status").textContent).toBe("/knowledge?tab=memory");
  });
});

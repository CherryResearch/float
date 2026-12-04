import React from "react";
import { render, fireEvent, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import { MemoryRouter } from "react-router-dom";

import RagContextPanel, { normalizeRagMatches } from "../RagContextPanel";

describe("normalizeRagMatches", () => {
  it("returns sanitized entries with sensible fallbacks", () => {
    const result = normalizeRagMatches([
      {
        id: "  doc-1  ",
        text: "  Alpha   beta ",
        source: " notes ",
        score: 0.9876,
      },
      {
        metadata: { source: "ref", id: "meta-1" },
      },
    ]);
    expect(result).toHaveLength(2);
    expect(result[0]).toMatchObject({
      id: "doc-1",
      text: "Alpha beta",
      source: "notes",
      score: 0.9876,
    });
    expect(result[1]).toMatchObject({
      id: "meta-1",
      source: "ref",
    });
  });

  it("handles non-arrays gracefully", () => {
    expect(normalizeRagMatches(null)).toEqual([]);
    expect(normalizeRagMatches(undefined)).toEqual([]);
  });

  it("keeps document keys distinct from memory references", () => {
    const [document, memory] = normalizeRagMatches([
      { id: "doc-4", metadata: { key: "page-4", source: "report.pdf" } },
      { metadata: { source: "memory:Case-ID#chunk:2" } },
    ]);
    expect(document.source_ref).toBeNull();
    expect(memory.source_ref).toEqual({ key: "Case-ID" });
    expect(memory.id).toBeNull();
  });
});

describe("RagContextPanel", () => {
  const sampleMatches = [
    {
      id: "one",
      source: "notes",
      text: "Alpha entry",
      score: 0.52,
      metadata: { embedding_model: "local:all-MiniLM-L6-v2" },
    },
    { id: "two", source: "kb", text: "Bravo entry", score: 0.12 },
  ];

  it("renders matches and toggles visibility", () => {
    render(
      <MemoryRouter>
        <RagContextPanel matches={sampleMatches} defaultOpen />
      </MemoryRouter>,
    );
    expect(
      screen.getByRole("button", { name: /^Retrieved context/i }),
    ).toBeInTheDocument();
    expect(screen.getByText("Alpha entry")).toBeInTheDocument();
    const score = screen.getByText(/sim 0.52/i);
    expect(score).toHaveAttribute(
      "title",
      expect.stringContaining("Embedding: local:all-MiniLM-L6-v2"),
    );
    const toggle = screen.getByRole("button", { name: /^Retrieved context/i });
    fireEvent.click(toggle);
    expect(screen.queryByText("Alpha entry")).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(screen.getByText("Bravo entry")).toBeInTheDocument();
  });

  it("omits rendering when no matches are provided", () => {
    const { container } = render(
      <MemoryRouter>
        <RagContextPanel matches={[]} />
      </MemoryRouter>,
    );
    expect(container.firstChild).toBeNull();
  });

  it("identifies the current source for a reviewed relationship", () => {
    const matches = [{
      id: "memory:accepted",
      text: "The September observation",
      metadata: { memory_key: "accepted", reviewed_current: true },
    }];
    render(<MemoryRouter><RagContextPanel matches={matches} defaultOpen /></MemoryRouter>);
    fireEvent.click(screen.getByRole("button", { name: "Explain retrieved context 1" }));
    expect(screen.getByText("This is the current source for the reviewed relationship.")).toBeVisible();
    expect(screen.queryByText(/^sim \d/)).toBeNull();
  });

  it("distinguishes an unavailable search from an empty result", () => {
    const { rerender } = render(
      <MemoryRouter><RagContextPanel matches={[]} status="unavailable" /></MemoryRouter>,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Saved context search was unavailable");
    rerender(<MemoryRouter><RagContextPanel matches={[]} status="empty" /></MemoryRouter>);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("explains when a graph relationship led to the saved wording", () => {
    const matches = [{
      text: "Use the amber case.", score: 0.91, source_ref: { key: "kit-note" },
      metadata: { retrieved_via: "graph" },
    }];
    render(<MemoryRouter><RagContextPanel matches={matches} defaultOpen /></MemoryRouter>);
    expect(screen.getByText("graph match 0.91")).toBeVisible();
    expect(screen.queryByTitle("Document identifier")).toBeNull();
    expect(screen.getByRole("button", { name: "memory:kit-note" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Explain retrieved context 1" }));
    expect(screen.getByText("A graph name or relationship matched the question and linked to this memory.")).toBeVisible();
    expect(screen.getByText("kit-note")).toBeVisible();
  });
});

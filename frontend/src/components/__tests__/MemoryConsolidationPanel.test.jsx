import React from "react";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axios from "axios";
import { afterEach, describe, expect, it, vi } from "vitest";
import MemoryConsolidationPanel, { MemoryReviewDialog } from "../MemoryConsolidationPanel";

const root = "/api/memory-consolidation";
const source = {
  id: "s1", kind: "tag", status: "pending", label: "Add a working tag",
  reason: "The source names this category and has no tags.", tag: "project",
  source_keys: ["desk"],
  source_previews: [{ key: "desk", preview: "Project Atlas uses a walnut desktop." }],
};
const idle = { state: "idle" };
const running = { id: "job-one", state: "running", pass_number: 1, proposed: 1, scanned: 1 };
const timeline = {
  id: "role-update", kind: "temporal", label: "Update dated roles", revision: "current-evidence",
  reason: "The dated memories give a later status for the same job.",
  source_previews: [
    { key: "may-job", preview: "As of May 2026, Mira works at Alder Studio." },
    { key: "sept-leave", preview: "As of September 2026, Mira is on leave from Alder Studio to attend Cedar MDS." },
    { key: "program-end", preview: "The Cedar MDS program ends in July 2027." },
  ],
  temporal: {
    subject: "Mira",
    changes: [
      { relation: "Employment", target: "Alder Studio", previous: "Active", value: "On leave",
        previous_from: "2026-05", previous_evidence_keys: ["may-job"],
        effective_from: "2026-09", evidence_keys: ["sept-leave"] },
      { relation: "Study", target: "Cedar MDS", value: "Student",
        effective_from: "2026-09", evidence_keys: ["sept-leave"] },
    ],
    review_on: "2027-07", review_evidence_keys: ["program-end"], uncertainty: [],
  },
};

function openWorkspace(props = {}) {
  render(<MemoryConsolidationPanel {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Review memories" }));
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("Memory consolidation", () => {
  it("opens the shared dialog from the toolbar and returns keyboard focus on Escape", async () => {
    const load = vi.spyOn(axios, "get").mockImplementation(async (url) => ({
      data: url === root + "/job" ? idle : { proposals: [], total: 0 },
    }));
    function GlobalReview() {
      const [open, setOpen] = React.useState(false);
      return <>
        <MemoryConsolidationPanel onOpenReview={() => setOpen(true)} />
        <MemoryReviewDialog open={open} onClose={() => setOpen(false)} />
      </>;
    }
    render(<GlobalReview />);
    const launcher = screen.getByRole("button", { name: "Review memories" });
    expect(load).not.toHaveBeenCalled();
    launcher.focus();
    fireEvent.click(launcher);
    const dialog = await screen.findByRole("dialog", { name: "Memory review" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    await screen.findByText("No suggestions waiting for review.");
    fireEvent.keyDown(dialog, { key: "Escape", code: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(launcher).toHaveFocus();
  });

  it("stays idle until opened, shows the original source and can undo an accepted edge", async () => {
    let state = "pending";
    const load = vi.spyOn(axios, "get").mockImplementation(async (url, options) => {
      if (url === root + "/job") return { data: idle };
      if (url === root + "/graph") return { data: { edges: state === "accepted" ? [source] : [], total: state === "accepted" ? 1 : 0 } };
      const proposals = options.params.status === state ? [source] : [];
      return { data: { proposals, total: proposals.length } };
    });
    const change = vi.spyOn(axios, "post").mockImplementation(async (_, { decision }) => {
      state = decision === "accept" ? "accepted" : "pending";
      return { data: { proposal: { ...source, status: state } } };
    });
    const select = vi.fn();
    render(<MemoryConsolidationPanel onSelectSource={select} />);
    expect(load).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Review memories" }));
    expect(await screen.findByText(source.source_previews[0].preview)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "desk" }));
    expect(select).toHaveBeenCalledWith("desk");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Review memories" }));
    fireEvent.click(await screen.findByRole("button", { name: "Accept" }));
    expect(await screen.findByText("No suggestions waiting for review.")).toBeInTheDocument();
    expect(change).toHaveBeenCalledWith(root + "/review/s1", { decision: "accept" });
    fireEvent.click(screen.getByRole("button", { name: "Working graph" }));
    fireEvent.click(await screen.findByRole("button", { name: "Return to review" }));
    expect(await screen.findByText("No reviewed relationships yet.")).toBeInTheDocument();
    expect(change).toHaveBeenCalledWith(root + "/review/s1", { decision: "reopen" });
  });

  it("shows the supporting memory for each dated value and keeps a month-only review date after approval", async () => {
    let accepted = false;
    vi.spyOn(axios, "get").mockImplementation(async (url) => ({
      data: url === root + "/job" ? idle : url === root + "/graph"
        ? { edges: accepted ? [{ ...timeline, reviewed_at: 1740000000 }] : [], total: Number(accepted) }
        : { proposals: accepted ? [] : [timeline], total: Number(!accepted) },
    }));
    const decide = vi.spyOn(axios, "post").mockImplementation(async (_, { decision }) => {
      accepted = decision === "accept";
      return { data: {} };
    });
    const select = vi.fn();
    openWorkspace({ onSelectSource: select });
    const proposal = await screen.findByRole("article", { name: timeline.label });
    const employer = within(proposal).getByRole("heading", { name: "Employment · Alder Studio" }).closest("section");
    const earlier = within(employer).getByText("Active").closest("dd");
    const later = within(employer).getByText("On leave").closest("dd");
    expect(within(earlier).getByRole("button", { name: "may-job" })).toBeVisible();
    expect(within(later).getByRole("button", { name: "sept-leave" })).toBeVisible();
    expect(within(earlier).queryByRole("button", { name: "sept-leave" })).toBeNull();
    expect(within(proposal).getByText("July 2027")).toHaveAttribute("datetime", "2027-07");
    expect(within(proposal).getByText("July 2027").parentElement).toHaveTextContent("Recheck in July 2027");
    expect(within(proposal).getByText(timeline.source_previews[0].preview)).not.toBeVisible();
    fireEvent.click(within(proposal).getByText("Source excerpts (3)"));
    expect(within(proposal).getByText(timeline.source_previews[0].preview)).toBeVisible();
    fireEvent.click(within(later).getByRole("button", { name: "sept-leave" }));
    expect(select).toHaveBeenCalledWith("sept-leave");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    fireEvent.click(await screen.findByRole("button", { name: "Review memories" }));
    fireEvent.click(await screen.findByRole("button", { name: "Accept" }));
    await screen.findByText("No suggestions waiting for review.");
    expect(decide).toHaveBeenCalledWith(root + "/review/role-update", { decision: "accept", revision: "current-evidence" });
    fireEvent.click(screen.getByRole("button", { name: "Working graph" }));
    expect(await screen.findByText("Student")).toBeVisible();
    expect(screen.getByRole("article", { name: "Mira · Dated relationships" })).toBeVisible();
    expect(screen.queryByText(timeline.reason)).toBeNull();
    expect(screen.getByText(/^Reviewed$/)).toBeVisible();
    expect(screen.getByText("July 2027")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Return to review" }));
    await screen.findByText("No reviewed relationships yet.");
    expect(accepted).toBe(false);
  });

  it("presents unresolved questions and preserves the precision of a dated source", async () => {
    const entry = {
      ...timeline, temporal: { subject: "Mira", changes: [
        { relation: "Study", target: "Cedar MDS", value: "Enrolled", effective_from: "2026-09-05", date_basis: "recorded",
          evidence_keys: ["program-start"] },
      ], uncertainty: ["The current job status is unknown."] },
      source_previews: [{ key: "program-start", preview: "Mira is enrolled in Cedar MDS." }],
    };
    vi.spyOn(axios, "get").mockImplementation(async (url) => ({
      data: url === root + "/job" ? idle : { proposals: [entry], total: 1 },
    }));
    openWorkspace();
    const proposal = await screen.findByRole("article");
    expect(within(proposal).getByText("September 5, 2026")).toHaveAttribute("datetime", "2026-09-05");
    expect(within(proposal).getByText("September 5, 2026").parentElement).toHaveTextContent("saved September 5, 2026");
    expect(within(proposal).getByText(entry.temporal.uncertainty[0])).toBeVisible();
    expect(within(proposal).queryByText(/Earlier|Recheck in/)).toBeNull();
  });

  it("records a scheduled recheck as a review with its own receipt", async () => {
    let reviewed = false;
    const due = { ...timeline, label: "Recheck relationships", predicate: "needs_review" };
    vi.spyOn(axios, "get").mockImplementation(async (url) => ({
      data: url === root + "/job"
        ? { id: "date-check", state: "awaiting_review", origin: "review_date", scanned: 0 }
        : url === root + "/graph" ? { edges: [due], total: 1 }
        : { proposals: reviewed ? [] : [due], total: Number(!reviewed) },
    }));
    vi.spyOn(axios, "post").mockImplementation(async () => { reviewed = true; return { data: {} }; });
    openWorkspace();
    await screen.findByText("A relationship reached its review date.");
    fireEvent.click(screen.getByRole("button", { name: "Mark reviewed" }));
    await screen.findByText("Relationship review recorded.");
    fireEvent.click(screen.getByRole("button", { name: "Working graph" }));
    const receipt = await screen.findByRole("article", { name: "Relationship review completed" });
    expect(within(receipt).getByText("July 2027")).toBeVisible();
    expect(within(receipt).queryByText("On leave")).toBeNull();
    expect(within(receipt).getByRole("button", { name: "Return to review" })).toBeEnabled();
  });

  it("acknowledges a conflicting observation without presenting it as a graph change", async () => {
    const conflict = { ...source, kind: "review", predicate: "needs_review",
      label: "Clarify conflicting observations", acknowledgment_only: true };
    vi.spyOn(axios, "get").mockImplementation(async (url) => ({
      data: url === root + "/job" ? idle : { proposals: [conflict], total: 1 },
    }));
    vi.spyOn(axios, "post").mockResolvedValue({ data: {} });
    openWorkspace();
    const card = await screen.findByRole("article", { name: conflict.label });
    fireEvent.click(within(card).getByRole("button", { name: "Mark reviewed" }));
    expect(await screen.findByText("Review recorded. The confirmed source is unchanged.")).toBeVisible();
  });

  it("refreshes a stale decision and paginates the dismissed list", async () => {
    let changed = false;
    const load = vi.spyOn(axios, "get").mockImplementation(async (url, { params }) => {
      if (url === root + "/job") return { data: idle };
      if (params.status === "dismissed") {
        return { data: { proposals: [source], total: 12 } };
      }
      return { data: { proposals: changed ? [] : [source], total: changed ? 0 : 1 } };
    });
    vi.spyOn(axios, "post").mockImplementation(async () => {
      changed = true;
      throw Object.assign(new Error(), { response: { status: 409 } });
    });
    openWorkspace();
    fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
    expect(await screen.findByText("No suggestions waiting for review.")).toBeInTheDocument();
    expect(screen.getByText(/suggestion changed/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Dismissed" }));
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await waitFor(() => expect(load).toHaveBeenCalledWith(root + "/review", expect.objectContaining({
      params: { status: "dismissed", offset: 8, limit: 8 },
    })));
  });

  it("starts, pauses and resumes the same durable job", async () => {
    let job = idle;
    vi.spyOn(axios, "get").mockImplementation(async (url) => ({
      data: url === root + "/job" ? job : { proposals: [], total: 0 },
    }));
    const control = vi.spyOn(axios, "post").mockImplementation(async (url) => {
      job = { ...running, state: url.endsWith("/pause") ? "paused" : "running" };
      return { data: job };
    });
    openWorkspace();
    fireEvent.click(await screen.findByRole("button", { name: "Check memories" }));
    fireEvent.click(await screen.findByRole("button", { name: "Pause check" }));
    fireEvent.click(await screen.findByRole("button", { name: "Resume check" }));
    await waitFor(() => expect(control.mock.calls.map(([url]) => url)).toEqual([
      root + "/job", root + "/job/job-one/pause", root + "/job/job-one/resume",
    ]));
  });

  it("searches the working graph across pages by approved tag or source key", async () => {
    const load = vi.spyOn(axios, "get").mockImplementation(async (url, { params }) => {
      if (url === root + "/job") return { data: idle };
      if (url === root + "/graph") {
        return { data: params.q ? { edges: [], total: 0 } : { edges: [source], total: 12 } };
      }
      return { data: { proposals: [], total: 0 } };
    });
    openWorkspace();
    fireEvent.click(await screen.findByRole("button", { name: "Working graph" }));
    fireEvent.click(await screen.findByRole("button", { name: "Next" }));
    await screen.findByText("9–12 of 12");
    fireEvent.change(screen.getByRole("searchbox", { name: "Tag or source key starts with" }), { target: { value: "craft_" } });
    fireEvent.click(screen.getByRole("button", { name: "Search graph" }));
    expect(await screen.findByText("No reviewed relationships match “craft_”.")).toBeInTheDocument();
    expect(load).toHaveBeenCalledWith(root + "/graph", expect.objectContaining({
      params: { limit: 8, offset: 0, q: "craft_" },
    }));
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(await screen.findByText("1–8 of 12")).toBeInTheDocument();
  });
});

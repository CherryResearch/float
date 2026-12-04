import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import "@testing-library/jest-dom";
import { vi } from "vitest";

const axiosMocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}));

vi.mock("axios", () => ({
  default: axiosMocks,
}));

import ModelJobsPanel from "../ModelJobsPanel";

describe("ModelJobsPanel", () => {
  beforeEach(() => {
    axiosMocks.get.mockReset();
    axiosMocks.post.mockReset();
  });

  it("renders model jobs and pauses a running job", async () => {
    axiosMocks.get
      .mockResolvedValueOnce({
        data: {
          jobs: [
            {
              id: "job-1",
              model: "gpt-oss-20b",
              status: "running",
              downloaded: 50,
              total: 100,
              percent: 0.5,
              path: "D:/models/gpt-oss-20b",
              updated_at: 1700000000,
            },
          ],
        },
      })
      .mockResolvedValueOnce({
        data: {
          jobs: [
            {
              id: "job-1",
              model: "gpt-oss-20b",
              status: "paused",
              downloaded: 50,
              total: 100,
              percent: 0.5,
              path: "D:/models/gpt-oss-20b",
              updated_at: 1700000001,
            },
          ],
        },
      });
    axiosMocks.post.mockResolvedValue({ data: { job: { id: "job-1", status: "paused" } } });

    render(<ModelJobsPanel />);

    expect(await screen.findByText("gpt-oss-20b")).toBeInTheDocument();
    expect(screen.getByText(/50%/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Pause" }));

    await waitFor(() => {
      expect(axiosMocks.post).toHaveBeenCalledWith("/api/models/jobs/job-1/pause");
    });
    await waitFor(() => {
      expect(screen.getByText("paused")).toBeInTheDocument();
    });
  });

  it("renders Gemma 4 local download jobs", async () => {
    axiosMocks.get.mockResolvedValueOnce({
      data: {
        jobs: [
          {
            id: "job-gemma",
            model: "gemma-4-E2B-it",
            status: "running",
            downloaded: 25,
            total: 100,
            percent: 0.25,
            path: "D:/models/gemma-4-E2B-it",
            updated_at: 1700000002,
          },
        ],
      },
    });

    render(<ModelJobsPanel />);

    expect(await screen.findByText("gemma-4-E2B-it")).toBeInTheDocument();
    expect(screen.getByText(/25%/i)).toBeInTheDocument();
  });

  it("keeps a paused job when a refresh started before the pause finishes late", async () => {
    const running = { id: "job-1", model: "test-model", status: "running" };
    let finishOldRefresh;
    axiosMocks.get
      .mockResolvedValueOnce({ data: { jobs: [running] } })
      .mockReturnValueOnce(new Promise((resolve) => { finishOldRefresh = resolve; }))
      .mockResolvedValueOnce({ data: { jobs: [{ ...running, status: "paused" }] } });
    axiosMocks.post.mockResolvedValueOnce({ data: {} });
    render(<ModelJobsPanel />);

    await screen.findByText("running");
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    fireEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(await screen.findByText("paused")).toBeInTheDocument();
    await act(async () => { finishOldRefresh({ data: { jobs: [running] } }); });
    expect(screen.getByRole("button", { name: "Resume" })).toBeInTheDocument();
  });
});

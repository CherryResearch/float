import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, waitFor, within } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axios from "axios";

vi.mock("axios", () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
  },
}));

import DownloadTray from "../DownloadTray";

class MockBroadcastChannel {
  static channels = new Set();
  static messages = [];

  constructor(name) {
    this.name = name;
    this.onmessage = null;
    MockBroadcastChannel.channels.add(this);
  }

  postMessage(message) {
    MockBroadcastChannel.messages.push(message);
    if (MockBroadcastChannel.messages.length > 12) {
      throw new Error("Download broadcasts did not settle");
    }
    for (const peer of MockBroadcastChannel.channels) {
      if (peer !== this && peer.name === this.name) {
        peer.onmessage?.({ data: structuredClone(message) });
      }
    }
  }

  close() {
    MockBroadcastChannel.channels.delete(this);
  }
}

class MockMutationObserver {
  constructor(callback) {
    this.callback = callback;
  }

  observe() {}

  disconnect() {}
}

describe("DownloadTray", () => {
  beforeEach(() => {
    localStorage.clear();
    MockBroadcastChannel.messages = [];
    vi.clearAllMocks();
    localStorage.setItem("downloadTrayExpanded", "true");
    Object.defineProperty(globalThis, "BroadcastChannel", {
      value: MockBroadcastChannel,
      configurable: true,
    });
    Object.defineProperty(globalThis, "MutationObserver", {
      value: MockMutationObserver,
      configurable: true,
    });
  });

  afterEach(() => {
    cleanup();
    MockBroadcastChannel.channels.clear();
    vi.useRealTimers();
    localStorage.clear();
    document.body.innerHTML = "";
  });

  it("settles on mount, receives a new Settings job, and sends a local change to the other tray once", () => {
    const first = within(render(<DownloadTray />).container);
    const second = within(render(<DownloadTray />).container);
    expect(MockBroadcastChannel.messages).toHaveLength(0);

    const sender = new BroadcastChannel("model-download");
    const job = { id: "new-job", model: "Example model", status: "completed" };
    // Settings persists the new list before notifying every open tray.
    act(() => {
      localStorage.setItem("modelDownloadJobs", JSON.stringify([job]));
      sender.postMessage({ type: "jobs:update", payload: [job] });
    });
    expect(first.getByText(job.model)).toBeInTheDocument();
    expect(second.getByText(job.model)).toBeInTheDocument();
    expect(MockBroadcastChannel.messages).toHaveLength(1);

    fireEvent.click(first.getByRole("button", { name: "Clear Completed" }));
    expect(first.getByText("No active downloads.")).toBeInTheDocument();
    expect(second.getByText("No active downloads.")).toBeInTheDocument();
    expect(JSON.parse(localStorage.getItem("modelDownloadJobs"))).toEqual([]);
    expect(MockBroadcastChannel.messages).toHaveLength(2);

    // Late delivery of an older snapshot must not resurrect the cleared job.
    act(() => sender.postMessage({ type: "jobs:update", payload: [job] }));
    expect(first.queryByText(job.model)).toBeNull();
    expect(second.queryByText(job.model)).toBeNull();
    expect(MockBroadcastChannel.messages).toHaveLength(3);
    sender.close();
  });

  it("preserves a concurrently added job and publishes progress only when a poll changes it", async () => {
    vi.useFakeTimers();
    const running = {
      id: "download", model: "Example model", status: "running",
      downloaded: 10, total: 100, percent: 0.1,
    };
    localStorage.setItem("modelDownloadJobs", JSON.stringify([running]));
    render(<DownloadTray />);
    let finishPoll;
    axios.get.mockImplementationOnce(() => new Promise((resolve) => { finishPoll = resolve; }));
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(axios.get).toHaveBeenCalledWith("/api/models/jobs/download");

    const added = { id: "second", model: "Other model", status: "completed" };
    localStorage.setItem("modelDownloadJobs", JSON.stringify([added, running]));
    const progress = { data: { downloaded: 20, total: 100, percent: 0.2 } };
    await act(async () => { finishPoll(progress); });
    expect(JSON.parse(localStorage.getItem("modelDownloadJobs"))).toEqual([
      added, { ...running, downloaded: 20, percent: 0.2 },
    ]);
    expect(MockBroadcastChannel.messages).toHaveLength(1);

    axios.get.mockResolvedValue(progress);
    await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
    expect(axios.get).toHaveBeenCalledTimes(2);
    expect(MockBroadcastChannel.messages).toHaveLength(1);
  });

  it("marks the tray as composer-aware when the full input bubble is present", async () => {
    const marker = document.createElement("div");
    marker.className = "input-box";
    document.body.appendChild(marker);

    render(<DownloadTray />);

    await waitFor(() =>
      expect(document.querySelector(".download-tray.with-input-box")).toBeInTheDocument(),
    );
  });

  it("shows one row when a restart returns a job already in the tray", async () => {
    const stale = { id: "old", model: "Example", status: "unknown" };
    const active = { id: "active", model: "Example", status: "running" };
    const other = { id: "other", model: "Other", status: "completed" };
    localStorage.setItem("modelDownloadJobs", JSON.stringify([stale, active, other]));
    axios.post.mockResolvedValueOnce({ data: { job: active, downloaded: 20, total: 100, percent: 0.2 } });
    const tray = within(render(<DownloadTray />).container);
    await act(async () => { fireEvent.click(tray.getByTitle("Restart")); });
    expect(tray.getAllByText("Example")).toHaveLength(1);
    expect(JSON.parse(localStorage.getItem("modelDownloadJobs"))).toEqual([
      { ...active, downloaded: 20, total: 100, percent: 0.2 }, other,
    ]);
  });

  it("shows the newest snapshot of a job duplicated by a previous restart", () => {
    localStorage.setItem("modelDownloadJobs", JSON.stringify([
      { id: "one", model: "Example", status: "completed", percent: 1 },
      { id: "one", model: "Example", status: "running", percent: 0.2 },
    ]));
    const tray = within(render(<DownloadTray />).container);
    expect(tray.getAllByText("Example")).toHaveLength(1);
    expect(tray.queryByTitle("Pause")).not.toBeInTheDocument();
    expect(tray.getByRole("button", { name: "Clear Completed" })).toBeEnabled();
  });

  it.each([["Pause", "running"], ["Resume", "paused"], ["Cancel", "running"]])(
    "shows a failed %s command across progress updates until the retry succeeds",
    async (command, status) => {
      vi.useFakeTimers();
      const job = { id: "active", model: "Example", status };
      localStorage.setItem("modelDownloadJobs", JSON.stringify([job]));
      axios.post.mockRejectedValueOnce({ response: { status: 503, data: { detail: "Worker unavailable" } } });
      axios.get.mockResolvedValue({ data: { job: { ...job, error: null }, downloaded: 30 } });
      const tray = within(render(<DownloadTray />).container);
      await act(async () => { fireEvent.click(tray.getByTitle(command)); });
      expect(tray.getByRole("alert")).toHaveTextContent("Worker unavailable");
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      expect(tray.getByRole("alert")).toHaveTextContent("Worker unavailable");
      axios.post.mockResolvedValueOnce({ data: {} });
      await act(async () => { fireEvent.click(tray.getByTitle(command)); });
      expect(tray.queryByRole("alert")).not.toBeInTheDocument();
    },
  );

  it("marks the tray separately when only the collapsed chat button is visible", async () => {
    const marker = document.createElement("button");
    marker.className = "open-entry-btn";
    document.body.appendChild(marker);

    render(<DownloadTray />);

    await waitFor(() =>
      expect(
        document.querySelector(".download-tray.with-entry-button"),
      ).toBeInTheDocument(),
    );
  });
});

import React, { useState } from "react";
import "@testing-library/jest-dom/vitest";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import axios from "axios";
import { GlobalContext } from "../../main";
import Chat from "../Chat";

vi.mock("../../main", async () => ({ GlobalContext: (await import("react")).createContext(null) }));
const rooms = vi.hoisted(() => ({ current: null }));
vi.mock("livekit-client", () => ({
  RoomEvent: { TrackSubscribed: "subscribed", TrackUnsubscribed: "unsubscribed", Disconnected: "disconnected", ActiveSpeakersChanged: "speakers" },
  Room: class {
    constructor() {
      rooms.current = this;
      this.listeners = {};
      this.connect = vi.fn(() => new Promise((resolve) => { this.joined = resolve; }));
      this.disconnect = vi.fn();
      this.localParticipant = { publishTrack: vi.fn() };
    }
    on(event, listener) { this.listeners[event] = listener; }
  },
}));

let mic, getUserMedia, oldDevices, protocol;
let stateSnapshot;
function chat(initialConversation = [], initialVolume = 1) {
  function Harness() {
    const [state, setState] = useState({
      sessionId: "voice-fixture", conversation: initialConversation, history: [], backendMode: "api", outputVolume: initialVolume,
    });
    stateSnapshot = state;
    return (
      <GlobalContext.Provider value={{ state, setState }}>
        <MemoryRouter><Chat thoughts={[]} setActiveMessageId={() => {}} /></MemoryRouter>
      </GlobalContext.Provider>
    );
  }
  return render(<Harness />);
}
const start = () => fireEvent.click(screen.getByRole("button", { name: /start live voice/i }));
const stop = () => fireEvent.click(screen.getByRole("button", { name: /stop live voice/i }));
beforeEach(() => {
  protocol = "livekit";
  rooms.current = null;
  mic = { stop: vi.fn() };
  getUserMedia = vi.fn().mockResolvedValue({ getTracks: () => [mic], getAudioTracks: () => [mic] });
  oldDevices = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia } });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
  vi.spyOn(axios, "post").mockImplementation(async (url) => {
    if (url === "/api/voice/connect") return { data: { protocol, provider: protocol, url: "wss://room.test", token: "room-key" } };
    if (url === "/api/voice/live/offer") return { data: { sdp: "answer", session_id: "live_42" } };
    return { data: {} };
  });
});
afterEach(() => {
  cleanup();
  if (oldDevices) Object.defineProperty(navigator, "mediaDevices", oldDevices);
  else delete navigator.mediaDevices;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("plays room audio published during join and releases every remote element and the mic on disconnect", async () => {
  chat([], 0);
  start();
  await waitFor(() => expect(rooms.current?.connect).toHaveBeenCalled());
  const room = rooms.current;
  const remote = () => ({
    kind: "audio", attach: vi.fn(() => document.createElement("audio")), detach: vi.fn(),
  });
  const first = remote(), second = remote();
  act(() => {
    room.listeners.subscribed(first);
    room.listeners.subscribed(second);
    room.listeners.subscribed(first);
    room.joined();
  });
  await waitFor(() => expect(room.localParticipant.publishTrack).toHaveBeenCalledWith(mic));
  expect(first.attach).toHaveBeenCalledOnce();
  expect(first.attach.mock.results[0].value.volume).toBe(0);
  expect(document.body.contains(first.attach.mock.results[0].value)).toBe(true);
  act(() => room.listeners.unsubscribed(first));
  expect(document.body.contains(first.attach.mock.results[0].value)).toBe(false);
  act(() => room.listeners.disconnected());
  expect(second.detach).toHaveBeenCalledOnce();
  expect(document.body.contains(second.attach.mock.results[0].value)).toBe(false);
  expect(mic.stop).toHaveBeenCalled();
});

it("cleans up a late room join after Stop without reopening the microphone", async () => {
  chat();
  start();
  await waitFor(() => expect(rooms.current?.connect).toHaveBeenCalled());
  stop();
  const room = rooms.current;
  expect(room.disconnect).toHaveBeenCalled();
  await act(async () => room.joined());
  expect(getUserMedia).not.toHaveBeenCalled();
  expect(room.localParticipant.publishTrack).not.toHaveBeenCalled();
  expect(room.disconnect).toHaveBeenCalledTimes(2);
});

it("rejects an unknown protocol with room-shaped credentials before recording", async () => {
  protocol = "unavailable";
  chat();
  start();
  await screen.findByText("Live streaming mode failed");
  expect(getUserMedia).not.toHaveBeenCalled();
  expect(rooms.current).toBeNull();
});

it("cancels a GPT-Live permission prompt on page hide and ignores its late grant after unmount", async () => {
  protocol = "openai-live";
  vi.stubGlobal("RTCPeerConnection", class {});
  let grant;
  getUserMedia.mockReturnValueOnce(new Promise((resolve) => { grant = resolve; }));
  const view = chat();
  start();
  await waitFor(() => expect(getUserMedia).toHaveBeenCalledOnce());
  act(() => window.dispatchEvent(new Event("pagehide")));
  expect(screen.getByRole("button", { name: /start live voice/i })).toBeInTheDocument();
  view.unmount();
  await act(async () => grant({ getTracks: () => [mic] }));
  expect(mic.stop).toHaveBeenCalledOnce();
  expect(axios.post.mock.calls.some(([url]) => url === "/api/voice/live/offer")).toBe(false);
});

it("negotiates GPT-Live via Float, carries both speakers into Chat history, and redisplays the saved messages", async () => {
  protocol = "openai-live";
  const channel = Object.assign(new EventTarget(), { send: vi.fn(), close: vi.fn(), readyState: "open" });
  const receive = (payload) => channel.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(payload) }));
  let peer;
  vi.stubGlobal("RTCPeerConnection", class {
    constructor() { peer = this; this.iceGatheringState = "complete"; this.setRemoteDescription = vi.fn(); }
    addTrack() {}
    createDataChannel() { return channel; }
    async createOffer() { return { type: "offer", sdp: "offer" }; }
    async setLocalDescription(offer) { this.localDescription = offer; }
    close() {}
  });
  const view = chat();
  start();
  await waitFor(() => expect(peer?.setRemoteDescription).toHaveBeenCalledWith({ type: "answer", sdp: "answer" }));
  expect(axios.post).toHaveBeenCalledWith("/api/voice/live/offer", { sdp: "offer" }, expect.objectContaining({ signal: expect.any(AbortSignal) }));
  act(() => {
    receive({ type: "session.started", session: { id: "live_42" } });
    receive({ type: "session.input_transcript.delta", delta: "Hello Float.", start_ms: 0, end_ms: 250 });
    receive({ type: "session.output_transcript.delta", delta: "Hello there.", start_ms: 230, end_ms: 600 });
  });
  stop();
  expect(mic.stop).toHaveBeenCalled();
  expect(channel.send).toHaveBeenCalledWith(JSON.stringify({ type: "session.close" }));
  act(() => receive({ type: "session.closed" }));
  const saved = JSON.parse(JSON.stringify(stateSnapshot.conversation));
  expect(stateSnapshot.history).toEqual([{ role: "user", text: "Hello Float." }, { role: "ai", text: "Hello there." }]);
  expect(saved.every((entry) => entry.metadata.live_stream.session_id === "live_42")).toBe(true);
  view.unmount();
  chat(saved);
  expect(screen.getByText("Hello Float.")).toBeInTheDocument();
  expect(screen.getByText("Hello there.")).toBeInTheDocument();
});

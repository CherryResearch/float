import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import axios from "axios";
import Chat from "../Chat";
import { GlobalContext } from "../../main";

vi.mock("../../main", async () => {
  const { createContext } = await import("react");
  return { GlobalContext: createContext(null) };
});

const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
};

const makeMic = () => {
  const track = { stop: vi.fn() };
  return { track, stream: { getTracks: () => [track], getAudioTracks: () => [track] } };
};

const clickVoice = (label) => fireEvent.click(screen.getByRole("button", { name: label }));
const liveStatus = () => document.querySelector(".live-transcript-status")?.textContent;

function renderChat(overrides = {}) {
  function ChatView() {
    const [state, setState] = React.useState({
      sessionId: "voice-test", conversation: [], history: [], backendMode: "api", ...overrides,
    });
    return (
      <GlobalContext.Provider value={{ state, setState }}>
        <Chat thoughts={[]} setActiveMessageId={() => {}} />
      </GlobalContext.Provider>
    );
  }
  return render(<MemoryRouter><ChatView /></MemoryRouter>);
}

describe("Chat Realtime voice", () => {
  let getUserMedia;
  let channel;
  let mediaDevicesDescriptor;

  beforeEach(() => {
    mediaDevicesDescriptor = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
    getUserMedia = vi.fn().mockResolvedValue(makeMic().stream);
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
    channel = new EventTarget();
    channel.readyState = "open";
    channel.send = vi.fn();
    channel.close = vi.fn();
    vi.stubGlobal("RTCPeerConnection", class {
      addTransceiver() { return { sender: {} }; }
      addTrack() {}
      createDataChannel() { return channel; }
      async createOffer() { return { sdp: "offer" }; }
      async setLocalDescription() {}
      async setRemoteDescription() {}
      close() {}
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, text: async () => "answer" }));
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    vi.spyOn(axios, "get").mockResolvedValue({ data: {} });
    vi.spyOn(axios, "post").mockImplementation(async (url) => ({
      data: url === "/api/voice/connect"
        ? { provider: "openai-realtime", client_secret: "fixture", url: "https://example.test/calls" }
        : {},
    }));
  });

  afterEach(() => {
    cleanup();
    if (mediaDevicesDescriptor) Object.defineProperty(navigator, "mediaDevices", mediaDevicesDescriptor);
    else delete navigator.mediaDevices;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("releases a late microphone grant without affecting the replacement session", async () => {
    const firstGrant = deferred();
    const first = makeMic();
    const second = makeMic();
    getUserMedia.mockReturnValueOnce(firstGrant.promise).mockResolvedValueOnce(second.stream);
    renderChat();
    clickVoice("Start live voice");
    await waitFor(() => expect(getUserMedia).toHaveBeenCalledTimes(1));
    clickVoice("Stop live voice");
    clickVoice("Start live voice");
    await waitFor(() => expect(liveStatus()).toBe("live"));

    await act(async () => firstGrant.resolve(first.stream));
    expect(first.track.stop).toHaveBeenCalledTimes(1);
    expect(second.track.stop).not.toHaveBeenCalled();
    expect(liveStatus()).toBe("live");
    clickVoice("Stop live voice");
    expect(second.track.stop).toHaveBeenCalledTimes(1);
    expect(first.track.stop).toHaveBeenCalledTimes(1);
  });

  it("releases the source and audio context when stopped during audio context startup", async () => {
    const resumed = deferred();
    const mic = makeMic();
    const context = {
      state: "suspended",
      resume: vi.fn(() => resumed.promise),
      close: vi.fn().mockResolvedValue(undefined),
      createMediaStreamSource: vi.fn(),
    };
    getUserMedia.mockResolvedValueOnce(mic.stream);
    vi.stubGlobal("AudioContext", class { constructor() { return context; } });
    renderChat();
    clickVoice("Start live voice");
    await waitFor(() => expect(context.resume).toHaveBeenCalledOnce());
    clickVoice("Stop live voice");
    expect(mic.track.stop).toHaveBeenCalledOnce();
    expect(context.close).toHaveBeenCalledOnce();
    await act(async () => resumed.resolve());
    expect(context.createMediaStreamSource).not.toHaveBeenCalled();
    expect(liveStatus()).toBeUndefined();
  });

  it.each([
    ["completed", { transcript: "  " }],
    ["failed", { error: { message: "Transcription unavailable" } }],
  ])("accepts fresh speech after transcription %s with no usable text", async (event, detail) => {
    const emit = (type, item_id, fields = {}) => {
      const data = JSON.stringify({ type, item_id, ...fields });
      channel.dispatchEvent(new MessageEvent("message", { data }));
    };
    const replyRequests = () => channel.send.mock.calls.filter(
      ([json]) => JSON.parse(json).type === "response.create",
    );
    renderChat();
    clickVoice("Start live voice");
    await waitFor(() => expect(liveStatus()).toBe("live"));

    act(() => {
      emit("input_audio_buffer.speech_started", "first");
      emit("input_audio_buffer.speech_stopped", "first");
      emit("input_audio_buffer.committed", "first");
      emit(`conversation.item.input_audio_transcription.${event}`, "first", detail);
    });
    expect(liveStatus()).toMatch(/speak again/i);
    expect(replyRequests()).toHaveLength(0);

    act(() => {
      emit("input_audio_buffer.speech_started", "second");
      emit("input_audio_buffer.speech_stopped", "second");
      emit("input_audio_buffer.committed", "second");
      emit("conversation.item.input_audio_transcription.failed", "first");
    });
    expect(liveStatus()).toBe("transcribing");
    act(() => {
      emit("conversation.item.input_audio_transcription.completed", "second", { transcript: "Hello" });
      emit("conversation.item.input_audio_transcription.failed", "second");
    });
    expect(liveStatus()).toBe("thinking");
    expect(replyRequests()).toHaveLength(1);
  });

  it("sends a recorded local transcript to the selected Chat model while live mode is unavailable", async () => {
    const mic = makeMic();
    getUserMedia.mockResolvedValueOnce(mic.stream);
    vi.stubGlobal("MediaRecorder", class {
      constructor(stream) { this.stream = stream; }
      start() { this.state = "recording"; }
      stop() {
        this.state = "inactive";
        this.ondataavailable({ data: new Blob(["test audio"], { type: "audio/webm" }) });
        this.onstop();
      }
    });
    const transcript = "What color is the test card?";
    const reply = "The test card is teal.";
    axios.post.mockImplementation(async (url) => {
      if (url === "/api/voice/transcribe") return { data: { text: transcript } };
      if (url === "/api/chat") return { data: { message: reply } };
      if (url === "/api/voice/connect") throw new Error("Live provider unavailable");
      return { data: {} };
    });
    renderChat({
      backendMode: "local",
      localModel: "gemma-4-E2B-it",
      sttModel: "local:whisper-small",
      apiStatus: "offline",
    });
    clickVoice("Record voice message");
    fireEvent.click(await screen.findByRole("button", { name: /stop.*voice message/i }));
    await screen.findByText(reply);
    const voiceCalls = axios.post.mock.calls.filter(([url]) =>
      ["/api/voice/transcribe", "/api/chat", "/api/voice/connect"].includes(url),
    );
    expect(voiceCalls.map(([url]) => url)).toEqual(["/api/voice/transcribe", "/api/chat"]);
    const audioUpload = voiceCalls[0][1];
    expect(audioUpload.get("file").size).toBeGreaterThan(0);
    expect(audioUpload.get("model")).toBe("local:whisper-small");
    expect(voiceCalls[1][1]).toMatchObject({
      mode: "local", model: "gemma-4-E2B-it", message: transcript,
    });
    expect(mic.track.stop).toHaveBeenCalledOnce();
  });
});

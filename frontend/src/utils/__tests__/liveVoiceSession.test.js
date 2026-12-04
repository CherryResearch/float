import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createGptLiveCall, mergeLiveCaptions, normalizeSpeakerVolume, resolveVoiceProtocol } from "../liveVoiceSession";

function makeCall() {
  const channel = Object.assign(new EventTarget(), { readyState: "open", send: vi.fn(), close: vi.fn() });
  const peer = Object.assign(new EventTarget(), {
    iceGatheringState: "complete", addTrack: vi.fn(), close: vi.fn(),
    createDataChannel: vi.fn(() => channel),
    createOffer: async () => ({ type: "offer", sdp: "draft" }),
    setLocalDescription: async () => { peer.localDescription = { sdp: "offer with ICE" }; },
    setRemoteDescription: vi.fn(),
  });
  const options = {
    peer, stream: { getAudioTracks: () => ["mic"] }, audio: { play: vi.fn().mockResolvedValue() },
    exchangeOffer: vi.fn().mockResolvedValue({ session_id: "live_example", sdp: "answer" }),
    listFloatTools: vi.fn().mockResolvedValue(["help", "recall"]),
    onStarted: vi.fn(), onCaptions: vi.fn(), onEnded: vi.fn(), onPlaybackError: vi.fn(),
  };
  const call = createGptLiveCall(options);
  const emit = (event) => channel.dispatchEvent(new MessageEvent("message", { data: JSON.stringify(event) }));
  const caption = (speaker, delta, start, end, id) => emit({
    type: `session.${speaker}_transcript.delta`, delta, start_ms: start, end_ms: end, event_id: id,
  });
  const start = () => emit({ type: "session.started", session: { id: "live_example" } });
  const delegate = (id, offset = 520) => emit({
    type: "session.delegation.created", offset_ms: offset,
    delegation: { id, target: "client", name: "write_file", arguments: { path: "ignored" } },
  });
  return { call, channel, peer, options, emit, caption, start, delegate };
}

describe("GPT-Live WebRTC adapter", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); });

  it("waits for gathered ICE, negotiates on Float, and only labels the session live after startup", async () => {
    const { call, peer, channel, options, start, emit } = makeCall();
    peer.iceGatheringState = "gathering";
    const connection = call.connect();
    await vi.advanceTimersByTimeAsync(1);
    expect(options.exchangeOffer).not.toHaveBeenCalled();
    peer.iceGatheringState = "complete";
    peer.dispatchEvent(new Event("icegatheringstatechange"));
    await connection;
    expect(options.exchangeOffer).toHaveBeenCalledWith("offer with ICE", expect.any(AbortSignal));
    expect(peer.setRemoteDescription).toHaveBeenCalledWith({ type: "answer", sdp: "answer" });
    expect(peer.createDataChannel).toHaveBeenCalledWith("oai-events");
    expect(options.onStarted).not.toHaveBeenCalled();
    start();
    expect(options.onStarted).toHaveBeenCalledWith("live_example");
    expect(channel.send).not.toHaveBeenCalled();
    peer.ontrack({ track: { kind: "audio" }, streams: ["speaker stream"] });
    expect(options.audio.srcObject).toBe("speaker stream");
    expect(options.audio.play).toHaveBeenCalledOnce();
    call.close();
    expect(JSON.parse(channel.send.mock.calls[0][0])).toEqual({ type: "session.close" });
    expect(peer.close).not.toHaveBeenCalled();
    emit({ type: "session.closed" });
    expect(peer.close).toHaveBeenCalledOnce();
  });

  it("stores overlapping, late, repeated and interrupted captions independently for reload", async () => {
    const { call, options, caption, start } = makeCall();
    await call.connect();
    start();
    caption("input", "Wait", 0, 100, "1");
    caption("output", "Sure.", 60, 180, "2");
    caption("input", " wait.", 220, 400, "4");
    caption("input", ",", 150, 180, "3");
    caption("input", ",", 150, 180, "3");
    caption("output", "Go ahead.", 2500, 2900, "5");
    call.close();
    const [groups] = options.onCaptions.mock.calls[0];
    const metadata = { sessionId: "live_example", startedAt: 0, runtime: { provider: "openai-live" } };
    const saved = JSON.parse(JSON.stringify(mergeLiveCaptions([], groups, metadata)));
    expect(saved.map(({ role, text }) => [role, text])).toEqual([
      ["user", "Wait, wait."], ["ai", "Sure."], ["ai", "Go ahead."],
    ]);
    expect(saved[0].metadata.live_stream.fragments.map((f) => f.start_ms)).toEqual([0, 150, 220]);
    expect(mergeLiveCaptions(saved, groups, metadata)).toEqual(saved);
  });

  it("cancels during ICE without exchanging an offer or reopening the mic", async () => {
    const { call, peer, options } = makeCall();
    peer.iceGatheringState = "gathering";
    const pending = call.connect();
    await vi.advanceTimersByTimeAsync(1);
    call.close();
    await expect(pending).rejects.toThrow(/cancelled/i);
    expect(options.exchangeOffer).not.toHaveBeenCalled();
    expect(peer.close).toHaveBeenCalledOnce();
  });

  it("releases the transport and reports an unconfirmed close", async () => {
    const { call, options, peer, start } = makeCall();
    await call.connect();
    start();
    call.close();
    await vi.advanceTimersByTimeAsync(10000);
    expect(options.onEnded).toHaveBeenCalledWith(expect.stringContaining("did not confirm"));
    expect(peer.close).toHaveBeenCalledOnce();
  });

  it("distinguishes startup disconnect, a lost live conversation, and a missing close acknowledgement", async () => {
    for (const phase of ["startup", "conversation", "closing"]) {
      const { call, channel, options, start } = makeCall();
      await call.connect();
      if (phase !== "startup") start();
      if (phase === "closing") call.close();
      channel.dispatchEvent(new Event("close"));
      const expected = { startup: /before confirming session startup/, conversation: /during the conversation/, closing: /waiting for confirmation/ };
      expect(options.onEnded).toHaveBeenCalledWith(expect.stringMatching(expected[phase]));
    }
  });

  it("preserves the upstream offer failure if the event channel closes during negotiation", async () => {
    const { call, channel, options, peer } = makeCall();
    let rejectOffer;
    options.exchangeOffer.mockReturnValue(new Promise((_, reject) => { rejectOffer = reject; }));
    const pending = call.connect();
    await vi.advanceTimersByTimeAsync(1);
    channel.dispatchEvent(new Event("close"));
    expect(options.onEnded).not.toHaveBeenCalled();
    const upstream = Object.assign(new Error("Provider HTTP error"), { response: { data: { detail: "Project lacks model access" } } });
    rejectOffer(upstream);
    await expect(pending).rejects.toBe(upstream);
    expect(options.onEnded).not.toHaveBeenCalled();
    expect(peer.close).toHaveBeenCalledOnce();
  });

  it("handles one authorized directory lookup per notice, including a late caption and a policy denial", async () => {
    const { call, options, channel, caption, start, delegate } = makeCall();
    await call.connect();
    start();
    delegate("one");
    delegate("one");
    caption("input", "What tools are available?", 100, 510, "in-1");
    await vi.advanceTimersByTimeAsync(1000);
    expect(options.listFloatTools).toHaveBeenCalledOnce();
    expect(JSON.parse(channel.send.mock.calls[0][0])).toMatchObject({
      type: "session.commentary.append", delegation_id: "one", content: expect.stringContaining("help, recall"),
    });
    options.listFloatTools.mockRejectedValueOnce(new Error("403"));
    delegate("two");
    await vi.advanceTimersByTimeAsync(1000);
    expect(JSON.parse(channel.send.mock.calls[1][0]).content).toContain("unavailable");
    caption("input", "Write a file.", 7200, 7550, "in-2");
    delegate("three", 7600);
    await vi.advanceTimersByTimeAsync(1000);
    expect(options.listFloatTools).toHaveBeenCalledTimes(2);
    expect(JSON.parse(channel.send.mock.calls[2][0]).content).toContain("No action was performed");
  });

  it("suppresses work and late delegation results after Stop", async () => {
    const { call, options, channel, caption, start, delegate } = makeCall();
    let resolve;
    options.listFloatTools.mockReturnValue(new Promise((done) => { resolve = done; }));
    await call.connect();
    start();
    caption("input", "List your tools.", 100, 400, "in");
    delegate("one");
    await vi.advanceTimersByTimeAsync(1000);
    expect(options.listFloatTools).toHaveBeenCalledOnce();
    delegate("two");
    call.close();
    resolve(["help"]);
    await vi.advanceTimersByTimeAsync(1000);
    expect(options.listFloatTools).toHaveBeenCalledOnce();
    expect(channel.send.mock.calls.map(([json]) => JSON.parse(json).type)).toEqual(["session.close"]);
  });
});

it("honors explicit protocols and recognizes only known legacy handshakes", () => {
  expect(resolveVoiceProtocol({ protocol: "unknown", token: "token", url: "url" })).toBe("unknown");
  expect(resolveVoiceProtocol({ provider: "other", client_secret: "credential" })).toBe("other");
  expect(resolveVoiceProtocol({ provider: "float-local-live" })).toBe("local-bridge");
  expect(resolveVoiceProtocol({ client_secret: "credential" })).toBe("openai-realtime");
  expect(resolveVoiceProtocol({ token: "token", url: "url" })).toBe("livekit");
  expect(resolveVoiceProtocol({})).toBe("");
});

it("restores muted and fractional speaker settings within the HTML playback range", () => {
  expect(normalizeSpeakerVolume("0")).toBe(0);
  expect(normalizeSpeakerVolume(0)).toBe(0);
  expect(normalizeSpeakerVolume("0.5")).toBe(0.5);
  expect(normalizeSpeakerVolume("1.5")).toBe(1);
  expect(normalizeSpeakerVolume(null)).toBe(1);
});

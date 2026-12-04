export function normalizeSpeakerVolume(value) {
  if (value == null || value === "") return 1;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? Math.min(1, Math.max(0, numeric)) : 1;
}

export function resolveVoiceProtocol(session = {}) {
  if (session.protocol) return session.protocol;
  if (session.provider) {
    return session.provider === "float-local-live" ? "local-bridge" : session.provider;
  }
  if (session.transport === "local-bridge") return "local-bridge";
  if (session.client_secret) return "openai-realtime";
  if (session.token && session.url) return "livekit";
  return "";
}

// GPT-Live timestamps belong to each speaker independently, including during overlap.
export function groupLiveCaptions(fragments) {
  const groups = [];
  const last = {};
  for (const fragment of [...fragments].sort((a, b) => a.start_ms - b.start_ms)) {
    const { role, start_ms, end_ms, delta } = fragment;
    let group = last[role];
    if (!group || start_ms - group.end_ms >= 1500) {
      group = { role, start_ms, end_ms, text: "", fragments: [] };
      last[role] = group;
      groups.push(group);
    }
    group.end_ms = Math.max(group.end_ms, end_ms);
    group.text += delta;
    group.fragments.push(fragment);
  }
  return groups;
}

export function mergeLiveCaptions(conversation, groups, { sessionId, startedAt, runtime }) {
  const entries = (conversation || []).filter((entry) => entry?.metadata?.live_stream?.session_id !== sessionId);
  for (const group of groups) {
    const timestamp = new Date(startedAt + group.start_ms).toISOString();
    const entry = {
      id: `${sessionId}:${group.role}:${group.start_ms}`,
      role: group.role, text: group.text, timestamp,
      metadata: { live_stream: { ...runtime, session_id: sessionId, fragments: group.fragments } },
    };
    const index = entries.findIndex((item) => item?.timestamp && item.timestamp > timestamp);
    if (index === -1) entries.push(entry);
    else entries.splice(index, 0, entry);
  }
  return entries;
}

function waitForIce(peer, signal) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve, reject) => {
    const finish = (error) => {
      clearTimeout(timeout);
      signal.removeEventListener("abort", onAbort);
      peer.removeEventListener("icegatheringstatechange", onState);
      if (error) reject(error);
      else resolve();
    };
    const onAbort = () => finish(new Error("Voice connection cancelled."));
    const onState = () => {
      if (peer.iceGatheringState === "complete") finish();
    };
    const timeout = setTimeout(() => finish(new Error("Voice connection timed out gathering ICE candidates.")), 10000);
    signal.addEventListener("abort", onAbort);
    peer.addEventListener("icegatheringstatechange", onState);
    if (signal.aborted) onAbort();
    else onState();
  });
}

export function createGptLiveCall({
  peer, stream, audio, exchangeOffer, listFloatTools, onStarted, onCaptions, onEnded, onPlaybackError,
}) {
  const controller = new AbortController();
  const channel = peer.createDataChannel("oai-events");
  const fragments = [];
  const seenEvents = new Set();
  const handledDelegations = new Set();
  const pendingDelegations = new Set();
  let started = false;
  let closing = false;
  let finished = false;
  let startTimer;
  let closeTimer;
  let captionTimer;
  let captionsNeedSave = false;
  let negotiatedId;
  let waitingForOffer = false;
  let startupDisconnect = "";
  function flushCaptions(persist = false) {
    if (!captionTimer && !(persist && captionsNeedSave)) return;
    clearTimeout(captionTimer);
    captionTimer = null;
    onCaptions(groupLiveCaptions(fragments), persist);
    if (persist) captionsNeedSave = false;
  }
  function finish(detail = "", notify = true) {
    if (finished) return;
    finished = true;
    clearTimeout(startTimer);
    clearTimeout(closeTimer);
    for (const timer of pendingDelegations) clearTimeout(timer);
    pendingDelegations.clear();
    flushCaptions(true);
    controller.abort();
    channel.close();
    peer.close();
    if (notify) onEnded(detail);
  }
  function disconnected() {
    if (finished) return;
    if (!started && !closing) {
      startupDisconnect = "GPT-Live disconnected before confirming session startup.";
      // Let a pending HTTP rejection carry its provider detail to Chat.
      if (!waitingForOffer) finish(startupDisconnect);
    } else if (closing) {
      finish("GPT-Live disconnected while waiting for confirmation that the session ended.");
    } else {
      finish("The GPT-Live audio connection was lost during the conversation.");
    }
  }
  async function answerDelegation(id, offset) {
    if (finished || closing) return;
    const recentUser = groupLiveCaptions(fragments).filter((group) => group.role === "user").at(-1);
    const question = (recentUser?.text || "").trim().toLowerCase()
      .replace(/^(?:hey\s+)?float[,!]?\s+/, "").replace(/^please\s+/, "").replace(/[?!.]+$/, "").trim();
    const isRecent = recentUser && Number.isFinite(offset) &&
      recentUser.start_ms <= offset + 1000 && Math.abs(recentUser.end_ms - offset) <= 5000;
    // A delegation contains no request text. Only a caller's tool-list question authorizes this lookup.
    const asksWhichTools = /^(?:what|which) (?:float )?tools (?:are available(?: in float)?|do you (?:have|support)|does float (?:have|support)|can (?:i|you|float) use)$/.test(question);
    const asksForList = /^(?:list|show me) (?:the |your |available )*(?:float )?tools$/.test(question);
    let content = "Use text chat to run Float tools. No action was performed for this request.";
    if (isRecent && (asksWhichTools || asksForList)) {
      try {
        const names = await listFloatTools(controller.signal);
        content = names.length
          ? `Float's tool directory lists ${names.join(", ")}. Use text chat to request these operations.`
          : "Float's tool directory returned no names.";
      } catch {
        content = "The Float tool-directory lookup was unavailable. Use text chat to check available tools.";
      }
    }
    if (!closing && !finished && channel.readyState === "open") {
      channel.send(JSON.stringify({
        type: "session.commentary.append", event_id: crypto.randomUUID(), delegation_id: id, content,
      }));
    }
  }
  channel.addEventListener("message", ({ data }) => {
    if (finished) return;
    let event;
    try { event = JSON.parse(data); } catch { return; }
    if (!event || typeof event.type !== "string") return;
    if (event.type === "session.closed") {
      finish(started || closing ? "" : "GPT-Live ended the session before confirming startup.");
      return;
    }
    if (event.type === "error") {
      finish(event.error?.message || "GPT-Live reported a session error.");
      return;
    }
    if (event.type === "session.started" && !started && !closing) {
      const id = event.session?.id || negotiatedId;
      if (!id) { finish("GPT-Live did not return a session ID."); return; }
      started = true;
      clearTimeout(startTimer);
      onStarted(id);
    }
    if (!started) return;
    if (event.type === "session.input_transcript.delta" || event.type === "session.output_transcript.delta") {
      if (typeof event.delta !== "string" || !Number.isFinite(event.start_ms) ||
          !Number.isFinite(event.end_ms) || event.end_ms < event.start_ms) return;
      if (event.event_id && seenEvents.has(event.event_id)) return;
      if (event.event_id) seenEvents.add(event.event_id);
      fragments.push({
        role: event.type === "session.input_transcript.delta" ? "user" : "ai",
        start_ms: event.start_ms, end_ms: event.end_ms, delta: event.delta,
      });
      captionsNeedSave = true;
      if (!captionTimer) captionTimer = setTimeout(flushCaptions, 350);
    }
    if (!closing && event.type === "session.delegation.created" && event.delegation?.target === "client") {
      const id = event.delegation.id;
      if (id && !handledDelegations.has(id) && channel.readyState === "open") {
        handledDelegations.add(id);
        // A notice can lead its final captions. Give those fragments time to arrive.
        const timer = setTimeout(() => {
          pendingDelegations.delete(timer);
          answerDelegation(id, event.offset_ms).catch(() => finish("GPT-Live could not receive a delegation result."));
        }, 1000);
        pendingDelegations.add(timer);
      }
    }
  });
  channel.addEventListener("close", disconnected);
  peer.onconnectionstatechange = () => {
    if (peer.connectionState === "failed") disconnected();
  };
  peer.ontrack = ({ streams, track }) => {
    if (finished || closing || track?.kind !== "audio") return;
    audio.srcObject = streams?.[0] || new MediaStream([track]);
    audio.play()?.catch(() => {
      if (!closing && !finished) onPlaybackError();
    });
  };
  stream.getAudioTracks().forEach((track) => peer.addTrack(track, stream));
  return {
    async connect() {
      const offer = await peer.createOffer();
      controller.signal.throwIfAborted();
      await peer.setLocalDescription(offer);
      await waitForIce(peer, controller.signal);
      controller.signal.throwIfAborted();
      if (!peer.localDescription?.sdp) throw new Error("Missing the GPT-Live SDP offer.");
      waitingForOffer = true;
      try {
        const answer = await exchangeOffer(peer.localDescription.sdp, controller.signal);
        controller.signal.throwIfAborted();
        if (startupDisconnect) throw new Error(startupDisconnect);
        if (!answer?.sdp || !answer.session_id) throw new Error("Invalid GPT-Live SDP answer.");
        negotiatedId = answer.session_id;
        startTimer = setTimeout(() => finish("GPT-Live did not confirm session startup."), 15000);
        await peer.setRemoteDescription({ type: "answer", sdp: answer.sdp });
        if (startupDisconnect) throw new Error(startupDisconnect);
      } catch (error) {
        finish("", false);
        throw error;
      } finally {
        waitingForOffer = false;
      }
    },
    close() {
      if (finished || closing) return;
      closing = true;
      flushCaptions(true);
      if (started && channel.readyState === "open") {
        closeTimer = setTimeout(() => finish("GPT-Live did not confirm the session ended."), 10000);
        try { channel.send(JSON.stringify({ type: "session.close" })); } catch { finish(); }
      } else finish();
    },
  };
}

/* EDITH v1.0 web client: PIN auth, chat, voice recording and audio playback. */
(() => {
  "use strict";

  const SESSION_ID = "default";
  const PIN_KEY = "edith_pin";
  const VOICE_KEY = "edith_voice_autoplay";
  const WRONG_PIN = "Incorrect PIN. Please try again.";
  // Generous, because a sleeping free-tier server can take about a minute to wake.
  const REQUEST_TIMEOUT_MS = 100000;
  const MAX_RECORDING_MS = 120000;
  const MIN_RECORDING_MS = 500;
  const MIME_CANDIDATES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
  const STATUS_LABELS = {
    online: "Online",
    listening: "Listening...",
    thinking: "Thinking...",
    speaking: "Speaking...",
    error: "Error",
  };
  const MIC_BADGE_ICON =
    '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">' +
    '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';

  const $ = (id) => document.getElementById(id);
  const el = {
    app: $("app"),
    overlay: $("pin-overlay"),
    pinForm: $("pin-form"),
    pinInput: $("pin-input"),
    pinError: $("pin-error"),
    unlockBtn: $("unlock-btn"),
    status: $("status-indicator"),
    voiceToggle: $("voice-toggle"),
    clearBtn: $("clear-btn"),
    lockBtn: $("lock-btn"),
    chat: $("chat-container"),
    emptyState: $("empty-state"),
    stopAudioBtn: $("stop-audio-btn"),
    composer: $("composer"),
    input: $("message-input"),
    sendBtn: $("send-btn"),
    micBtn: $("mic-btn"),
  };

  /* ---------- Safe localStorage (it can throw in private modes) ---------- */
  const storage = {
    get(key) {
      try { return localStorage.getItem(key); } catch { return null; }
    },
    set(key, value) {
      try { localStorage.setItem(key, value); } catch { /* keep working in memory */ }
    },
    remove(key) {
      try { localStorage.removeItem(key); } catch { /* nothing to remove */ }
    },
  };

  const state = {
    pin: null,
    session: 0,          // Bumped on lock so late responses are ignored.
    revision: 0,         // Bumped on every local change to the conversation.
    historyKey: "",
    busy: false,
    micStarting: false,
    recording: null,     // { recorder, stream, chunks, startedAt, timer, discard }
    speaking: false,
    voiceAutoPlay: storage.get(VOICE_KEY) !== "false",
    errorTimer: null,
  };

  const currentAudio = new Audio();
  let currentAudioUrl = null;

  /* ---------- Status and controls ---------- */
  function showStatus(name) {
    el.status.dataset.state = name;
    el.status.textContent = STATUS_LABELS[name];
  }

  function refreshUi() {
    clearTimeout(state.errorTimer);
    if (state.recording) showStatus("listening");
    else if (state.busy) showStatus("thinking");
    else if (state.speaking) showStatus("speaking");
    else showStatus("online");

    const recording = Boolean(state.recording);
    el.sendBtn.disabled = state.busy || state.micStarting || recording;
    el.clearBtn.disabled = state.busy || state.micStarting || recording;
    el.micBtn.disabled = state.busy || state.micStarting;
    el.micBtn.classList.toggle("recording", recording);
    el.micBtn.setAttribute("aria-pressed", String(recording));
    el.stopAudioBtn.hidden = !state.speaking;
  }

  function flashError() {
    refreshUi();
    showStatus("error");
    state.errorTimer = setTimeout(refreshUi, 4000);
  }

  /* ---------- Chat feed ---------- */
  function scrollToLatest() {
    requestAnimationFrame(() => {
      el.chat.scrollTo({ top: el.chat.scrollHeight, behavior: "smooth" });
    });
  }

  function formatTime(isoString) {
    const date = isoString ? new Date(isoString) : new Date();
    if (Number.isNaN(date.getTime())) return "";
    const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (date.toDateString() === new Date().toDateString()) return time;
    return `${date.toLocaleDateString([], { day: "numeric", month: "short" })}, ${time}`;
  }

  function appendMessage({ role, content, source = "text", createdAt = null }) {
    el.emptyState.remove();

    const message = document.createElement("div");
    message.className = `message ${role}`;

    // textContent never interprets HTML, so message text cannot inject markup.
    // CSS `white-space: pre-wrap` keeps the line breaks.
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = content;

    const meta = document.createElement("div");
    meta.className = "message-meta";
    const time = document.createElement("span");
    time.className = "timestamp";
    time.textContent = formatTime(createdAt);
    meta.append(time);

    if (source === "voice") {
      const badge = document.createElement("span");
      badge.className = "voice-badge";
      badge.innerHTML = MIC_BADGE_ICON; // Constant markup, never user data.
      badge.append("voice");
      meta.append(badge);
    }

    message.append(bubble, meta);
    el.chat.append(message);
    scrollToLatest();
  }

  function showError(text) {
    appendMessage({ role: "error", content: text });
    flashError();
  }

  function resetFeed() {
    el.chat.replaceChildren(el.emptyState);
  }

  const historyKeyOf = (messages) => messages.map((m) => m.id).join(",");

  function renderHistory(messages) {
    resetFeed();
    messages.forEach((m) => appendMessage({
      role: m.role, content: m.content, source: m.source, createdAt: m.created_at,
    }));
    state.historyKey = historyKeyOf(messages);
  }

  /* ---------- API ---------- */
  class ApiError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.status = status;
    }
  }

  async function api(path, { method = "GET", headers = {}, body } = {}) {
    const session = state.session;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    try {
      const response = await fetch(path, {
        method,
        body,
        headers: { ...headers, "X-EDITH-PIN": state.pin ?? "" },
        cache: "no-store",
        signal: controller.signal,
      });
      const data = await response.json().catch(() => null);
      if (response.status === 401) {
        if (session === state.session) lock(WRONG_PIN);
        throw new ApiError(WRONG_PIN, 401);
      }
      if (!response.ok) {
        const detail = typeof data?.detail === "string" ? data.detail : null;
        throw new ApiError(detail || `The server returned an error (${response.status}).`, response.status);
      }
      if (data === null) throw new ApiError("The server sent an unreadable response.");
      return data;
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (error.name === "AbortError") throw new ApiError("The server took too long to respond.");
      throw new ApiError("Could not reach EDITH. Check your connection and that the server is running.");
    } finally {
      clearTimeout(timer);
    }
  }

  const historyUrl = `/api/history?session_id=${encodeURIComponent(SESSION_ID)}`;

  /* ---------- PIN lock and unlock ---------- */
  function showOverlay(errorText = "") {
    el.overlay.hidden = false;
    el.app.inert = true;
    el.pinError.textContent = errorText;
    el.pinInput.focus();
  }

  function hideOverlay() {
    el.overlay.hidden = true;
    el.app.inert = false;
    el.pinInput.value = "";
    el.pinError.textContent = "";
  }

  function lock(errorText = "") {
    state.session += 1;
    cancelRecording();
    stopAudio();
    state.pin = null;
    state.busy = false;
    state.micStarting = false;
    state.historyKey = "";
    storage.remove(PIN_KEY);
    resetFeed();
    el.input.value = "";
    resizeInput();
    el.pinInput.value = "";
    el.unlockBtn.disabled = false;
    refreshUi();
    showOverlay(errorText);
  }

  async function unlock(pin) {
    // HTTP headers can only carry plain characters.
    if (!/^[\x20-\x7E]+$/.test(pin)) {
      showOverlay(WRONG_PIN);
      return;
    }
    state.pin = pin;
    el.unlockBtn.disabled = true;
    el.pinError.textContent = "Connecting...";
    const session = state.session;
    try {
      const data = await api(historyUrl);
      if (session !== state.session) return;
      storage.set(PIN_KEY, pin);
      hideOverlay();
      renderHistory(data.messages);
    } catch (error) {
      // A 401 has already been handled by lock().
      if (error.status !== 401 && session === state.session) {
        state.pin = null;
        el.pinInput.value = pin; // Lets the user retry with one tap.
        showOverlay(error.message);
      }
    } finally {
      el.unlockBtn.disabled = false;
    }
  }

  /** Pick up messages sent from another device. */
  async function syncHistory() {
    if (!state.pin || !el.overlay.hidden || state.busy || state.recording) return;
    const { session, revision } = state;
    try {
      const data = await api(historyUrl);
      if (session !== state.session || revision !== state.revision || state.busy) return;
      if (historyKeyOf(data.messages) !== state.historyKey) renderHistory(data.messages);
    } catch {
      /* Silent: the next user action reports connection problems. */
    }
  }

  /* ---------- Audio playback ---------- */
  function stopAudio() {
    const url = currentAudioUrl;
    currentAudioUrl = null;
    if (url) {
      currentAudio.pause();
      currentAudio.removeAttribute("src");
      currentAudio.load();
      URL.revokeObjectURL(url);
    }
    if (state.speaking) {
      state.speaking = false;
      refreshUi();
    }
  }

  async function playAudio(base64, mimeType = "audio/mpeg") {
    stopAudio();
    let url;
    try {
      const bytes = Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
      url = URL.createObjectURL(new Blob([bytes], { type: mimeType }));
      currentAudioUrl = url;
      currentAudio.src = url;
      state.speaking = true;
      refreshUi();
      await currentAudio.play();
    } catch (error) {
      // If playback was stopped or replaced on purpose, there is nothing to report.
      if (url && currentAudioUrl !== url) return;
      stopAudio();
      showError(error.name === "NotAllowedError"
        ? "Your browser blocked audio playback. Tap the page, then try again."
        : "The voice reply could not be played.");
    }
  }

  currentAudio.addEventListener("ended", stopAudio);
  currentAudio.addEventListener("error", () => {
    if (currentAudioUrl) stopAudio();
  });

  function showReply(data) {
    appendMessage({ role: "assistant", content: data.reply });
    if (state.voiceAutoPlay && data.audio_base64) playAudio(data.audio_base64, data.mime_type);
  }

  /* ---------- Requests shared by text and voice ---------- */
  async function runExchange(request, onSuccess, onFailure) {
    const session = state.session;
    state.busy = true;
    state.revision += 1;
    stopAudio();
    refreshUi();
    try {
      const data = await request();
      if (session !== state.session) return;
      state.busy = false;
      refreshUi();
      onSuccess(data);
    } catch (error) {
      if (session !== state.session) return;
      state.busy = false;
      onFailure?.();
      showError(error.message);
    } finally {
      if (session === state.session) state.revision += 1;
    }
  }

  /* ---------- Text chat ---------- */
  function resizeInput() {
    el.input.style.height = "auto";
    if (el.input.value) el.input.style.height = `${el.input.scrollHeight}px`;
  }

  function sendText() {
    const message = el.input.value.trim();
    if (!message || state.busy || state.micStarting || state.recording) return;

    appendMessage({ role: "user", content: message });
    el.input.value = "";
    resizeInput();

    runExchange(
      () => api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, session_id: SESSION_ID, speak: state.voiceAutoPlay }),
      }),
      showReply,
      () => {
        // Give the text back so it can be sent again.
        if (!el.input.value) {
          el.input.value = message;
          resizeInput();
        }
      },
    );
  }

  /* ---------- Voice recording ---------- */
  function recordingBlocker() {
    if (!window.isSecureContext) {
      return "The microphone needs a secure connection. Open EDITH with an https:// address, " +
        "or on the laptop use http://localhost:8000.";
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      return "This browser does not support voice recording. Try the latest Chrome.";
    }
    return null;
  }

  function microphoneErrorText(error) {
    switch (error.name) {
      case "NotAllowedError":
      case "SecurityError":
        return "Microphone permission was denied. Allow the microphone for this site in your " +
          "browser's site settings, then try again.";
      case "NotFoundError":
        return "No microphone was found on this device.";
      case "NotReadableError":
        return "The microphone is busy. Close other apps that are using it and try again.";
      default:
        return "Could not start recording. Please try again.";
    }
  }

  const stopTracks = (stream) => stream.getTracks().forEach((t) => t.stop());

  async function startRecording() {
    if (state.busy || state.micStarting || state.recording) return;
    stopAudio();

    const blocker = recordingBlocker();
    if (blocker) {
      showError(blocker);
      return;
    }

    const session = state.session;
    state.micStarting = true;
    refreshUi();
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (session !== state.session) {
        stopTracks(stream);
        return;
      }
      const mimeType = MIME_CANDIDATES.find((type) => MediaRecorder.isTypeSupported(type));
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
      const recording = { recorder, stream, chunks: [], startedAt: 0, timer: null, discard: false };

      recorder.addEventListener("dataavailable", (event) => {
        if (event.data.size > 0) recording.chunks.push(event.data);
      });
      recorder.addEventListener("stop", () => finishRecording(recording));
      recorder.addEventListener("error", () => {
        cancelRecording();
        showError("Recording failed. Please try again.");
      });

      recorder.start();
      // A reply may have started playing while the permission prompt was open.
      stopAudio();
      recording.startedAt = Date.now();
      recording.timer = setTimeout(stopRecording, MAX_RECORDING_MS);
      state.recording = recording;
      state.micStarting = false;
      refreshUi();
    } catch (error) {
      if (stream) stopTracks(stream);
      if (session !== state.session) return;
      state.micStarting = false;
      showError(microphoneErrorText(error));
    }
  }

  function stopRecording() {
    const recording = state.recording;
    if (recording && recording.recorder.state !== "inactive") recording.recorder.stop();
  }

  /** Stop recording and throw the audio away. */
  function cancelRecording() {
    const recording = state.recording;
    if (!recording) return;
    recording.discard = true;
    clearTimeout(recording.timer);
    if (recording.recorder.state !== "inactive") recording.recorder.stop();
    stopTracks(recording.stream);
    state.recording = null;
    refreshUi();
  }

  function finishRecording(recording) {
    clearTimeout(recording.timer);
    stopTracks(recording.stream); // Turns off the device's microphone indicator.
    if (recording.discard) return;
    state.recording = null;
    refreshUi();

    const type = recording.recorder.mimeType || recording.chunks[0]?.type || "audio/webm";
    const blob = new Blob(recording.chunks, { type });
    if (!blob.size || Date.now() - recording.startedAt < MIN_RECORDING_MS) {
      showError("That recording was too short. Tap the mic, speak, then tap it again.");
      return;
    }
    sendVoice(blob, type.includes("mp4") ? "mp4" : "webm");
  }

  function sendVoice(blob, extension) {
    const form = new FormData();
    form.append("audio", blob, `recording.${extension}`);
    form.append("session_id", SESSION_ID);
    form.append("speak", String(state.voiceAutoPlay));

    // The browser sets the multipart Content-Type and boundary itself.
    runExchange(
      () => api("/api/voice", { method: "POST", body: form }),
      (data) => {
        appendMessage({ role: "user", content: data.transcript, source: "voice" });
        showReply(data);
      },
    );
  }

  /* ---------- Header actions ---------- */
  function renderVoiceToggle() {
    el.voiceToggle.setAttribute("aria-pressed", String(state.voiceAutoPlay));
    el.voiceToggle.title = state.voiceAutoPlay ? "Voice auto-play is on" : "Voice auto-play is off";
  }

  function toggleVoice() {
    state.voiceAutoPlay = !state.voiceAutoPlay;
    storage.set(VOICE_KEY, String(state.voiceAutoPlay));
    if (!state.voiceAutoPlay) stopAudio();
    renderVoiceToggle();
  }

  function clearChat() {
    if (!window.confirm("Delete this conversation on all your devices?")) return;
    runExchange(
      () => api(historyUrl, { method: "DELETE" }),
      () => {
        resetFeed();
        state.historyKey = "";
      },
    );
  }

  /* ---------- Events ---------- */
  el.pinForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const pin = el.pinInput.value.trim();
    if (!pin) {
      el.pinError.textContent = "Please enter your PIN.";
      return;
    }
    unlock(pin);
  });

  el.composer.addEventListener("submit", (event) => {
    event.preventDefault();
    sendText();
  });

  el.input.addEventListener("input", resizeInput);
  el.input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendText();
    }
  });

  el.micBtn.addEventListener("click", () => (state.recording ? stopRecording() : startRecording()));
  el.stopAudioBtn.addEventListener("click", stopAudio);
  el.voiceToggle.addEventListener("click", toggleVoice);
  el.clearBtn.addEventListener("click", clearChat);
  el.lockBtn.addEventListener("click", () => lock());

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      syncHistory();
    } else if (state.recording) {
      // Never leave the microphone running in the background.
      cancelRecording();
      showError("Recording was cancelled because you left the app.");
    }
  });

  /* ---------- Start ---------- */
  renderVoiceToggle();
  refreshUi();
  const savedPin = storage.get(PIN_KEY);
  showOverlay();
  if (savedPin) unlock(savedPin);
})();

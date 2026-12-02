const topics = {
  task_topic: "feedback-demo.tasks",
  status_topic: "feedback-demo.status",
  control_topic: "feedback-demo.feedback",
};
const byId = (id) => document.getElementById(id);
const activity = byId("activity");
const result = byId("result");
const submit = byId("submit");
const send = byId("send");
const retry = byId("retry");
const connectButton = byId("connect");
const seen = new Set();
const clock = new Intl.DateTimeFormat(undefined, { timeStyle: "medium" });

let taskId = null;
let cursor = null;
let socket = null;
let connection = "idle";
let connectionAttempt = 0;
let reconnectTimer = null;
let reconnects = 0;
let responseTimer = null;
let lastCommand = null;
let pendingCommand = null;

function empty(message) {
  const element = document.createElement("p");
  element.className = "empty";
  element.textContent = message;
  return element;
}

function setConnection(value) {
  connection = value;
  byId("connection").dataset.state = value;
  byId("connection-text").textContent = {
    idle: "Idle",
    connecting: "Connecting",
    open: "Live WebSocket",
    closed: "Disconnected",
  }[value];
  connectButton.textContent = value === "open" ? "Disconnect" : "Reconnect";
  connectButton.disabled = !taskId || value === "connecting";
  updateActions();
}

function updateActions() {
  send.disabled = connection !== "open" || pendingCommand !== null;
  retry.disabled = send.disabled || lastCommand === null;
}

function showNotice(message = "") {
  const notice = byId("notice");
  notice.textContent = message;
  notice.hidden = !message;
}

function feedbackResponse(message, error = false) {
  const response = byId("feedback-response");
  response.textContent = message;
  response.dataset.error = String(error);
}

function logEvent(title, detail = "", tone = "success", timestamp = new Date()) {
  const atBottom = activity.scrollHeight - activity.scrollTop - activity.clientHeight < 28;
  activity.querySelector(".empty")?.remove();
  const row = document.createElement("li");
  row.className = "event";
  row.dataset.tone = tone;
  const dot = document.createElement("i");
  dot.className = "event-dot";
  dot.setAttribute("aria-hidden", "true");
  const body = document.createElement("div");
  const heading = document.createElement("p");
  heading.className = "event-title";
  heading.textContent = title;
  body.append(heading);
  if (detail) {
    const message = document.createElement("p");
    message.className = "event-detail";
    message.textContent = detail;
    body.append(message);
  }
  const time = document.createElement("time");
  if (Number.isFinite(timestamp.getTime())) {
    time.dateTime = timestamp.toISOString();
    time.textContent = clock.format(timestamp);
  }
  row.append(dot, body, time);
  activity.append(row);
  if (atBottom) activity.scrollTop = activity.scrollHeight;
}

function showResult(event) {
  const data = event.result;
  if (event.status !== "completed" || !data) {
    result.replaceChildren(empty(event.message || "The task ended without a report."));
    return;
  }
  const description = document.createElement("p");
  description.className = "result-summary";
  description.textContent = [
    Number.isInteger(data.revision) ? "Revision " + data.revision : null,
    Number.isInteger(data.word_count) ? data.word_count + " words" : null,
    Number.isInteger(data.character_count) ? data.character_count + " characters" : null,
  ].filter(Boolean).join(" · ");
  const counts = document.createElement("ul");
  counts.className = "counts";
  for (const [term, count] of Object.entries(data.term_counts ?? {})) {
    const item = document.createElement("li");
    const number = document.createElement("strong");
    number.textContent = String(count);
    item.append(term, number);
    counts.append(item);
  }
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "View result JSON";
  const raw = document.createElement("pre");
  raw.textContent = JSON.stringify(data, null, 2);
  details.append(summary, raw);
  result.replaceChildren(description, counts, details);
}

function recordStatus(event) {
  if (event.task_id !== taskId || typeof event.event_id !== "string" || seen.has(event.event_id)) return;
  seen.add(event.event_id);
  cursor = event.event_id;
  const meta = event.meta ?? {};
  const timestamp = event.timestamp ? new Date(event.timestamp) : new Date();
  if (meta.spooltail_feedback) {
    const outcome = meta.spooltail_feedback;
    const applied = outcome.disposition === "applied";
    const title = applied ? "Feedback applied" : "Feedback rejected by worker";
    const detail = applied ? "Revision " + outcome.revision : outcome.reason;
    logEvent(title, detail, applied ? "success" : "error", timestamp);
    return;
  }
  const terminal = ["completed", "failed", "cancelled"].includes(event.status);
  let title = {
    queued: "Queued",
    accepted: "Accepted",
    running: "Processing",
    processing: "Processing",
    completed: "Completed",
    failed: "Failed",
    cancelled: "Cancelled",
  }[event.status] ?? event.status;
  let detail = event.message ?? "";
  if (Array.isArray(meta.focus_terms)) {
    const terms = meta.focus_terms.length ? "Tracking " + meta.focus_terms.join(", ") : "No focus terms";
    detail = [detail, terms].filter(Boolean).join(" · ");
  }
  if (Number.isInteger(meta.step) && Number.isInteger(meta.total_steps) && meta.total_steps > 0) {
    const stepText = "Step " + meta.step + " of " + meta.total_steps;
    byId("progress").value = Math.min(100, (meta.step / meta.total_steps) * 100);
    byId("progress-label").textContent = stepText;
    title = stepText;
  }
  if (meta.resumed) title = "Resumed · " + title;
  if (meta.phase === "finalizing" || event.status === "finalizing") {
    title = "Feedback sealed";
  }
  const tone = event.status === "failed" ? "error" : "success";
  byId("task-status").textContent = title;
  logEvent(title, detail, tone, timestamp);
  if (terminal) {
    if (event.status === "completed") byId("progress").value = 100;
    showResult(event);
  }
}

function clearPending(id) {
  if (pendingCommand?.feedback_id !== id) return;
  pendingCommand = null;
  window.clearTimeout(responseTimer);
  updateActions();
}

function recordFrame(frame, channel) {
  if (frame.task_id && frame.task_id !== taskId) return;
  switch (frame.type) {
    case "ready":
      reconnects = 0;
      setConnection("open");
      showNotice();
      break;
    case "status":
      if (frame.data) recordStatus(frame.data);
      break;
    case "control_accepted": {
      clearPending(frame.feedback_id);
      const detail = "Broker offset " + frame.data.offset + " · " + frame.feedback_id;
      logEvent("Durable feedback receipt", detail, "receipt");
      feedbackResponse("Feedback stored at offset " + frame.data.offset + ".");
      break;
    }
    case "gap":
      cursor = null;
      logEvent("Replay cursor expired", "Reloading available history.", "neutral");
      void connect(true);
      break;
    case "error": {
      clearPending(frame.feedback_id);
      const message = (frame.status ? frame.status + " · " : "") + (frame.error || "WebSocket command failed");
      logEvent(frame.feedback_id ? "Feedback declined by broker" : "WebSocket error", message, "error");
      feedbackResponse(message, true);
      if (!frame.feedback_id && connection !== "open") channel.close();
      break;
    }
  }
}

function disconnect() {
  connectionAttempt += 1;
  window.clearTimeout(reconnectTimer);
  if (socket) {
    const previous = socket;
    socket = null;
    previous.close();
  }
  if (pendingCommand) {
    clearPending(pendingCommand.feedback_id);
    feedbackResponse("Connection closed before a receipt arrived. Reconnect and retry the same update.", true);
  }
  setConnection(taskId ? "closed" : "idle");
}

async function connect(loadHistory = false) {
  disconnect();
  const attempt = connectionAttempt;
  const requested = taskId;
  setConnection("connecting");
  try {
    if (loadHistory) {
      const response = await fetch("/demo/tasks/" + encodeURIComponent(requested) + "/history");
      if (!response.ok) throw new Error("Could not load task history (" + response.status + ").");
      const events = await response.json();
      if (attempt !== connectionAttempt) return;
      for (const event of events) recordStatus(event);
      cursor = events.at(-1)?.event_id ?? null;
    }
    const url = new URL("/tasks/" + encodeURIComponent(requested) + "/feedback/ws", location.href);
    url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const channel = new WebSocket(url);
    socket = channel;
    channel.addEventListener("open", () => {
      if (socket !== channel) return;
      channel.send(JSON.stringify({ op: "subscribe", topic: topics.status_topic, task_id: requested, after: cursor }));
    });
    channel.addEventListener("message", (message) => {
      if (socket === channel) recordFrame(JSON.parse(message.data), channel);
    });
    channel.addEventListener("close", () => {
      if (socket !== channel) return;
      disconnect();
      if (reconnects < 3) {
        reconnects += 1;
        reconnectTimer = window.setTimeout(() => void connect(), 500 * 2 ** (reconnects - 1));
      } else {
        showNotice("Live connection is unavailable. Use Reconnect to try again.");
      }
    });
  } catch (error) {
    if (attempt !== connectionAttempt) return;
    setConnection("closed");
    showNotice(error.message);
  }
}

function selectTask(id, loadHistory) {
  disconnect();
  taskId = id;
  cursor = null;
  lastCommand = null;
  pendingCommand = null;
  reconnects = 0;
  seen.clear();
  byId("task-id").textContent = id;
  byId("task-status").textContent = "Waiting for worker";
  byId("progress-label").textContent = "";
  byId("progress").value = 0;
  feedbackResponse("");
  showNotice();
  activity.replaceChildren();
  result.replaceChildren(empty("The completed report appears here."));
  const url = new URL(location.href);
  url.searchParams.set("task", id);
  history.replaceState(null, "", url);
  void connect(loadHistory);
}

function parseTerms(id) {
  const parts = byId(id).value.split(",").map((term) => term.trim()).filter(Boolean);
  const normalized = new Set();
  return parts.filter((term) => {
    const lower = term.toLowerCase();
    if (normalized.has(lower)) return false;
    normalized.add(lower);
    return true;
  });
}

function sendFeedback(command) {
  if (connection !== "open" || socket?.readyState !== WebSocket.OPEN || pendingCommand) return;
  const body = JSON.stringify(command);
  if (new TextEncoder().encode(body).length > 8192) {
    feedbackResponse("Shorten the feedback to fit the 8 KiB command limit.", true);
    return;
  }
  lastCommand = command;
  pendingCommand = command;
  updateActions();
  feedbackResponse("Waiting for the broker receipt…");
  socket.send(body);
  responseTimer = window.setTimeout(() => {
    clearPending(command.feedback_id);
    feedbackResponse("No receipt yet. Retry the same update to recover its receipt.", true);
  }, 7000);
}

byId("submit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = byId("source").value.trim();
  const focus_terms = parseTerms("initial-terms");
  if (!text) {
    showNotice("Enter some source text.");
    return;
  }
  submit.disabled = true;
  showNotice();
  try {
    const response = await fetch("/demo/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, focus_terms }),
    });
    if (!response.ok) throw new Error("Could not submit the analysis (" + response.status + ").");
    const payload = await response.json();
    selectTask(payload.task_id, false);
  } catch (error) {
    showNotice(error.message);
  } finally {
    submit.disabled = false;
  }
});

byId("feedback-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const focus_terms = parseTerms("feedback-terms");
  sendFeedback({
    op: "send_control",
    ...topics,
    task_id: taskId,
    feedback_id: crypto.randomUUID(),
    payload: { focus_terms },
  });
});

retry.addEventListener("click", () => {
  if (lastCommand) sendFeedback(lastCommand);
});
connectButton.addEventListener("click", () => {
  if (connection === "open") {
    disconnect();
  } else {
    reconnects = 0;
    void connect();
  }
});

const selectedTask = new URL(location.href).searchParams.get("task");
if (selectedTask) selectTask(selectedTask, true);

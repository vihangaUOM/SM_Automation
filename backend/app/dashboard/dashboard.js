"use strict";

const get = (id) => document.getElementById(id);
const statuses = {
  complete: "Complete",
  running: "In progress",
  pending: "Pending",
  waiting: "Waiting",
  failed: "Blocked",
  queued: "Queued",
  scheduled: "Scheduled on YouTube",
  ready_for_review: "Ready for review",
  needs_images: "Needs images",
};

let selectedId;
let schedule;
let clockOffset = 0;
let request;
let topicSignature;
let stageSignature;
let failureSignature;

function updateCountdown() {
  if (!schedule) return;
  const timer = get("countdown");
  if (!schedule.next_at) {
    timer.textContent = schedule.queue_available ? "Queue empty" : "Unavailable";
    return;
  }
  const seconds = Math.max(0, Math.ceil((Date.parse(schedule.next_at) - Date.now() - clockOffset) / 1000));
  if (seconds === 0) {
    timer.textContent = "Due now";
    return;
  }
  const parts = [
    Math.floor(seconds / 3600),
    Math.floor(seconds / 60) % 60,
    seconds % 60,
  ];
  timer.textContent = parts.map((part) => String(part).padStart(2, "0")).join(":");
}

function renderSchedule(data) {
  schedule = data.schedule;
  clockOffset = Date.parse(schedule.server_time) - Date.now();
  const timezone = schedule.timezone === "Asia/Colombo" ? "Sri Lanka time" : schedule.timezone;
  const daily = `${schedule.time} daily · ${timezone}`;
  get("schedule-detail").textContent = schedule.label === "Next daily slot"
    ? daily : `${schedule.label} · ${daily}`;
  get("queued-count").textContent = data.counts?.queued ?? "—";
  get("ready-count").textContent = data.counts?.ready ?? "—";
  get("attention-count").textContent = data.counts?.attention ?? "—";
  const uploadNote = get("upload-note");
  const delay = data.upload.delay_minutes === 60 ? "1 hour" : `${data.upload.delay_minutes} minutes`;
  uploadNote.textContent = data.upload.automatic
    ? `Automatic Shorts go public ${delay} after upload.`
    : "YouTube upload follows your review.";
  uploadNote.hidden = false;
  updateCountdown();
}

async function retryTopic(topicId, button) {
  button.disabled = true;
  const status = get("retry-status");
  status.dataset.state = "pending";
  status.textContent = "Queueing retry…";
  status.hidden = false;
  try {
    const response = await fetch(`/api/dashboard/topics/${encodeURIComponent(topicId)}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "retry" }),
    });
    const result = await response.json();
    if (!response.ok) {
      throw new Error(typeof result.detail === "string" ? result.detail : "Could not queue the retry.");
    }
    status.dataset.state = "complete";
    status.textContent = "Retry queued for the next available daily slot.";
    await refresh();
  } catch (error) {
    status.dataset.state = "failed";
    status.textContent = error.message || "Could not queue the retry.";
  } finally {
    button.disabled = false;
  }
}

function renderFailures(data) {
  const signature = JSON.stringify([data.failures, data.schedule.timezone]);
  if (signature === failureSignature) return;
  failureSignature = signature;
  get("failures-empty").hidden = data.failures.length > 0;
  get("failures-empty").textContent = "No failures need attention.";
  const formatter = new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium", timeStyle: "short", timeZone: data.schedule.timezone,
  });
  get("failures").replaceChildren(...data.failures.map((failure) => {
    const fragment = get("failure-template").content.cloneNode(true);
    const time = Date.parse(failure.occurred_at);
    const date = Number.isFinite(time) ? formatter.format(time) : failure.occurred_on;
    fragment.querySelector("h3").textContent = failure.title;
    fragment.querySelector(".failure-meta").textContent = [failure.stage, date].filter(Boolean).join(" · ");
    fragment.querySelector(".failure-detail").textContent = failure.detail;
    if (failure.topic_id) {
      const button = fragment.querySelector("button");
      button.hidden = false;
      button.setAttribute("aria-label", `Queue retry for ${failure.title}`);
      button.addEventListener("click", () => retryTopic(failure.topic_id, button));
    }
    return fragment;
  }));
}

function renderTopics(data) {
  const uploaded = data.selected?.stages.some(
    (stage) => stage.label === "YouTube upload" && stage.status === "complete",
  );
  const signature = JSON.stringify([data.topics, selectedId, uploaded]);
  if (signature === topicSignature) return;
  topicSignature = signature;
  get("topic-count").textContent = data.topics.length;
  get("topics-empty").hidden = data.topics.length > 0;
  get("topics-empty").textContent = "No saved topics yet.";
  const focusedId = document.activeElement?.dataset.topicId;
  const buttons = data.topics.map((topic) => {
    const fragment = get("topic-template").content.cloneNode(true);
    const button = fragment.querySelector("button");
    const selected = topic.id === selectedId;
    button.dataset.topicId = topic.id;
    button.setAttribute("aria-current", String(selected));
    button.querySelector(".topic-title").textContent = topic.title;
    button.querySelector(".topic-meta").textContent = [
      topic.category, selected && uploaded ? "Uploaded" : statuses[topic.queue_status] ?? "Saved",
    ].filter(Boolean).join(" · ");
    button.addEventListener("click", () => {
      selectedId = topic.id;
      refresh();
    });
    return fragment;
  });
  get("topics").replaceChildren(...buttons);
  if (focusedId) {
    Array.from(get("topics").querySelectorAll("button"))
      .find((button) => button.dataset.topicId === focusedId)?.focus({ preventScroll: true });
  }
}

function renderStages(selected) {
  const signature = JSON.stringify(selected);
  if (signature === stageSignature) return;
  stageSignature = signature;
  get("stages-empty").hidden = Boolean(selected);
  get("topic-name").hidden = !selected;
  get("stage-total").hidden = !selected;
  get("progress-bar").hidden = !selected;
  get("workflow-error").hidden = !selected?.workflow_error;
  get("workflow-error").textContent = selected?.workflow_error ?? "";
  if (!selected) {
    get("stages").replaceChildren();
    return;
  }

  const complete = selected.stages.filter((stage) => stage.status === "complete").length;
  get("topic-name").textContent = selected.title;
  get("stage-total").textContent = `${complete} of ${selected.stages.length} complete`;
  get("progress-bar").max = selected.stages.length;
  get("progress-bar").value = complete;
  get("stages").replaceChildren(...selected.stages.map((stage) => {
    const fragment = get("stage-template").content.cloneNode(true);
    const row = fragment.querySelector(".stage");
    row.dataset.state = stage.status;
    row.querySelector("h3").textContent = stage.label;
    row.querySelector("p").textContent = stage.detail;
    row.querySelector(".badge").textContent = statuses[stage.status];
    if (stage.href) {
      const link = row.querySelector("a");
      const video = stage.label === "Video render";
      link.hidden = false;
      link.href = stage.href;
      link.textContent = video ? "Download MP4" : "Open on YouTube";
      if (!video) {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
    }
    return fragment;
  }));
}

async function refresh() {
  request?.abort();
  const current = new AbortController();
  request = current;
  get("refresh").disabled = true;
  const status = get("connection");
  const notice = get("request-error");
  try {
    const url = new URL("/api/dashboard", location.origin);
    if (selectedId) url.searchParams.set("topic_id", selectedId);
    let response = await fetch(url, { signal: current.signal });
    if (response.status === 404 && selectedId) {
      url.search = "";
      response = await fetch(url, { signal: current.signal });
    }
    if (!response.ok) throw new Error("Dashboard request failed");
    const data = await response.json();
    if (current !== request) return;
    selectedId = data.selected?.id;
    renderSchedule(data);
    renderFailures(data);
    renderTopics(data);
    renderStages(data.selected);
    status.textContent = "Connected";
    status.dataset.state = "live";
    notice.hidden = true;
  } catch (error) {
    if (error.name !== "AbortError" && current === request) {
      status.textContent = "Connection interrupted";
      status.dataset.state = "error";
      notice.textContent = "Could not refresh progress. Check the backend connection and try again.";
      notice.hidden = false;
    }
  } finally {
    if (current === request) {
      request = undefined;
      get("refresh").disabled = false;
    }
  }
}

get("refresh").addEventListener("click", refresh);
setInterval(updateCountdown, 1000);
setInterval(() => { if (!request) refresh(); }, 10000);
refresh();

"use strict";

const $ = (id) => document.getElementById(id);
const trayButtons = [...document.querySelectorAll(".tray")];
const narrow = matchMedia("(max-width: 770px)");
const preferredDark = matchMedia("(prefers-color-scheme: dark)");
const urgencyLabels = ["No urgency", "Low urgency", "Needs attention today", "Needs attention now"];
const draftLabels = { pending: "Ready to review", flagged: "Needs a check", saved: "Saved", discarded: "Discarded" };
const emptyTrays = {
  NEEDS_REPLY: "Nothing is waiting for a reply.",
  UPDATES_BILLS: "No updates or bills here yet.",
  PROMOS_NEWSLETTERS: "No promos or newsletters here yet.",
  NOISE: "No noise here.",
};
const state = {
  tray: trayButtons[0].dataset.tray,
  emails: [],
  cursor: null,
  detail: null,
  selection: null,
  localEdits: new Map(),
  writing: new Set(),
  archiving: new Set(),
  token: null,
};
const listing = $("message-list");
const search = $("search");
const editor = $("draft-body");
const workspace = $("workspace");
let listRequest;
let detailRequest;
let searchTimer;
let toastTimer;

class RequestError extends Error {
  constructor(data, status) {
    super(typeof data.detail === "string" ? data.detail : "Inboxbird could not complete that request.");
    this.flags = data.flags;
    this.status = status;
  }
}

async function api(path, { method = "GET", body, signal } = {}) {
  const headers = { Accept: "application/json" };
  if (method !== "GET") headers["X-Inboxbird-Token"] = state.token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method, headers, credentials: "same-origin", signal,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new RequestError(data, response.status);
  if (path === "/api/health") state.token = response.headers.get("X-Inboxbird-Token");
  return data;
}

function putText(id, value) {
  $(id).textContent = value;
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function setIcon(use, name) {
  use.setAttribute("href", "#i-" + name);
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  svg.classList.add("icon");
  svg.setAttribute("aria-hidden", "true");
  setIcon(use, name);
  svg.append(use);
  return svg;
}

function formatDate(value, options) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat(undefined, options).format(date);
}

function showToast(message, error = false) {
  const toast = $("toast");
  clearTimeout(toastTimer);
  toast.textContent = message;
  toast.dataset.error = String(error);
  toast.hidden = false;
  toastTimer = setTimeout(() => { toast.hidden = true; }, error ? 6500 : 3500);
}

function errorMessage(error) {
  return error instanceof RequestError ? error.message : "Can’t reach Inboxbird. Check that the dashboard is running.";
}

function displayTheme() {
  const dark = document.documentElement.dataset.theme === "dark" ||
    (!document.documentElement.dataset.theme && preferredDark.matches);
  const description = dark ? "Switch to light theme" : "Switch to dark theme";
  const toggle = $("theme");
  toggle.setAttribute("aria-label", description);
  toggle.title = description;
  setIcon(toggle.querySelector("use"), dark ? "sun" : "moon");
  return dark;
}

function initTheme() {
  try {
    const saved = localStorage.getItem("inboxbird.theme");
    if (saved === "dark" || saved === "light") document.documentElement.dataset.theme = saved;
  } catch {
    // The system setting still works when browser storage is unavailable.
  }
  displayTheme();
}

function toggleTheme() {
  const theme = displayTheme() ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem("inboxbird.theme", theme);
  } catch {
    // Keep the selection for the current tab.
  }
  displayTheme();
}

async function refreshSummary() {
  const summary = await api("/api/summary");
  putText("headline", summary.headline);
  for (const id of ["sample-rail", "inbox-footer", "sample-reader"]) $(id).hidden = !summary.demo;
  state.demo = Boolean(summary.demo);
  for (const button of trayButtons) {
    const count = summary.trays[button.dataset.tray] ?? 0;
    const badge = button.querySelector(".tray-count");
    badge.textContent = count;
    badge.setAttribute("aria-label", count + (count === 1 ? " message" : " messages"));
  }
}

function markCursor() {
  for (const row of listing.querySelectorAll(".message-row")) {
    const current = row.dataset.email === state.cursor;
    row.setAttribute("aria-current", current ? "true" : "false");
  }
}

function focusRow(id) {
  const row = [...listing.querySelectorAll(".message-row")].find((button) => button.dataset.email === id);
  if (row && row.offsetParent !== null) {
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
  }
}

function rowFor(message) {
  const row = element("button", "message-row");
  row.type = "button";
  row.dataset.email = message.id;
  row.addEventListener("click", (event) => openEmail(message.id, { focus: narrow.matches || event.detail === 0 }));

  const who = element("span", "row-who");
  const urgency = element("span", "urgency");
  const level = message.triage.urgency;
  urgency.dataset.level = level;
  urgency.role = "img";
  urgency.setAttribute("aria-label", urgencyLabels[level] ?? urgencyLabels[0]);
  urgency.title = urgencyLabels[level] ?? urgencyLabels[0];
  who.append(urgency, element("span", "", message.from_name || message.from_addr || "Unknown sender"));

  const time = element("time", "row-time", formatDate(message.date, { month: "short", day: "numeric" }));
  if (time.textContent) time.dateTime = message.date;
  const marker = element("span", "draft-marker");
  if (message.draft && message.draft.status !== "discarded") {
    const label = draftLabels[message.draft.status];
    marker.dataset.status = message.draft.status;
    marker.role = "img";
    marker.setAttribute("aria-label", "Draft: " + label);
    marker.title = "Draft: " + label;
    marker.append(icon(message.draft.status === "saved" ? "check" : "note"));
  } else {
    marker.setAttribute("aria-hidden", "true");
  }

  row.append(
    who, time, element("span", "row-subject", message.subject || "(No subject)"), marker,
    element("span", "row-reason", message.triage.reason || "Sorted into this tray."),
  );
  const item = element("li");
  item.append(row);
  return item;
}

function renderRows() {
  const focused = listing.contains(document.activeElement) ? document.activeElement.dataset.email : null;
  listing.replaceChildren(...state.emails.map(rowFor));
  markCursor();
  if (focused) focusRow(focused);
}

function hideReader(message = "Choose a message to read it here.") {
  $("message").hidden = true;
  $("archive").hidden = true;
  $("reader-kind").hidden = true;
  $("reader-empty").hidden = false;
  putText("reader-state", message);
}

function clearReader() {
  detailRequest?.abort();
  state.detail = null;
  state.selection = null;
  workspace.dataset.reading = "false";
  hideReader();
}

function showList({ focus = false } = {}) {
  workspace.dataset.reading = "false";
  if (focus) {
    if (state.cursor) focusRow(state.cursor);
    else search.focus();
  }
}

async function loadList({ reset = false, preferredIndex = 0 } = {}) {
  listRequest?.abort();
  const request = new AbortController();
  listRequest = request;
  if (reset) {
    state.emails = [];
    state.cursor = null;
    clearReader();
    listing.replaceChildren();
    putText("list-count", "");
    putText("list-state", "Loading messages…");
    $("list-state").hidden = false;
  }

  const query = search.value.trim();
  const params = new URLSearchParams({ tray: state.tray, q: query });
  try {
    const result = await api("/api/emails?" + params, { signal: request.signal });
    if (request.signal.aborted) return;
    state.emails = result.emails;
    if (!state.emails.some((message) => message.id === state.cursor)) {
      state.cursor = state.emails[Math.min(preferredIndex, state.emails.length - 1)]?.id ?? null;
    }
    renderRows();
    const count = state.emails.length;
    putText("list-count", count + (query ? (count === 1 ? " result" : " results") : (count === 1 ? " message" : " messages")));
    putText("list-state", query ? "No matches in this tray." : emptyTrays[state.tray]);
    $("list-state").hidden = count !== 0;
    if (!state.emails.some((message) => message.id === state.selection)) {
      clearReader();
      if (!narrow.matches && state.cursor) openEmail(state.cursor, { preview: true });
    }
  } catch (error) {
    if (error.name !== "AbortError") {
      putText("list-state", errorMessage(error));
      $("list-state").hidden = false;
    }
  }
}

function changeTray(button) {
  clearTimeout(searchTimer);
  state.tray = button.dataset.tray;
  search.value = "";
  for (const item of trayButtons) item.setAttribute("aria-pressed", String(item === button));
  putText("tray-heading", button.querySelector(".tray-label").textContent);
  loadList({ reset: true });
}

function updateWordCount() {
  const count = editor.value.match(/\S+/gu)?.length ?? 0;
  const limit = state.detail.max_words;
  const node = $("word-count");
  node.textContent = count + " / " + limit + " words";
  node.dataset.over = String(count > limit);
}

function textItems(container, items) {
  container.replaceChildren(...items.map((item) => element("li", "", item)));
}

function draftFeedback(message = "", error = false) {
  const feedback = $("draft-feedback");
  feedback.textContent = message;
  feedback.dataset.error = String(error);
  feedback.hidden = !message;
}

function draftFlags(flags) {
  const list = $("flags");
  textItems(list, flags);
  list.hidden = flags.length === 0;
}

function renderDraft() {
  const { draft } = state.detail;
  $("draft").hidden = !draft;
  if (!draft) return;

  const dirty = state.localEdits.has(draft.id);
  const writing = state.writing.has(draft.id);
  const finished = draft.status === "saved" || draft.status === "discarded";
  const status = $("draft-status");
  // Sample data never reaches a real mailbox, so say where a demo save went.
  const label = draft.status === "saved" && state.demo ? "Saved locally (sample data)" : draftLabels[draft.status];
  status.textContent = dirty ? "Edited" : label;
  status.dataset.status = dirty ? "edited" : draft.status;
  editor.value = state.localEdits.get(draft.id) ?? draft.body;
  editor.readOnly = writing || finished;
  $("save").disabled = writing || !state.token;
  $("save").hidden = finished;
  draftFlags(dirty ? [] : draft.flags);
  draftFeedback(dirty ? "Inboxbird will check your edits before saving." : "");
  updateWordCount();
}

function renderDetail() {
  const { email, triage } = state.detail;
  const identity = email.from_name || email.from_addr || "Unknown sender";
  putText("subject", email.subject || "(No subject)");
  putText("sender-name", identity);
  putText("sender-address", identity === email.from_addr ? "" : email.from_addr);
  putText("avatar", identity.split(/[\s@._-]+/).filter(Boolean).slice(0, 2).map((part) => [...part][0]).join("").toUpperCase());
  const timestamp = $("message-date");
  timestamp.textContent = formatDate(email.date, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  if (timestamp.textContent) timestamp.dateTime = email.date;
  else timestamp.removeAttribute("datetime");
  $("reason").hidden = !triage;
  putText("triage-reason", triage?.reason || "Sorted into this tray.");
  textItems($("action-items"), triage?.action_items ?? []);
  putText("message-body", email.body_text || "This message has no plain text body.");
  $("reader-empty").hidden = true;
  $("reader-kind").hidden = false;
  $("archive").hidden = email.archived;
  $("archive").disabled = state.archiving.has(email.id) || !state.token;
  $("message").hidden = false;
  renderDraft();
}

async function openEmail(id, { focus = false, preview = false } = {}) {
  if (!id) return;
  state.cursor = id;
  markCursor();
  if (!preview) {
    workspace.dataset.reading = "true";
    if (narrow.matches) window.scrollTo(0, 0);
  }
  if (state.detail?.email.id === id) {
    if (focus) $("subject").focus({ preventScroll: true });
    return;
  }

  detailRequest?.abort();
  const request = new AbortController();
  detailRequest = request;
  state.selection = id;
  state.detail = null;
  hideReader("Opening message…");
  try {
    const detail = await api("/api/emails/" + encodeURIComponent(id), { signal: request.signal });
    if (request.signal.aborted) return;
    state.detail = detail;
    renderDetail();
    $("reader-scroll").scrollTop = 0;
    if (focus) $("subject").focus({ preventScroll: true });
  } catch (error) {
    if (error.name !== "AbortError") hideReader(errorMessage(error));
  }
}

function inputDraft() {
  const { draft } = state.detail;
  if (editor.value === draft.body) state.localEdits.delete(draft.id);
  else state.localEdits.set(draft.id, editor.value);
  const changed = state.localEdits.has(draft.id);
  putText("draft-status", changed ? "Edited" : draftLabels[draft.status]);
  $("draft-status").dataset.status = changed ? "edited" : draft.status;
  draftFlags(changed ? [] : draft.flags);
  draftFeedback(changed ? "Inboxbird will check your edits before saving." : "");
  updateWordCount();
}

function updateStoredDraft(draft) {
  if (state.detail?.draft?.id === draft.id) state.detail.draft = draft;
  const row = state.emails.find((email) => email.id === draft.email_id);
  if (row) {
    row.draft = { id: draft.id, status: draft.status };
    renderRows();
  }
}

async function saveDraft() {
  const draft = state.detail?.draft;
  if (!draft || $("save").hidden || state.writing.has(draft.id) || (narrow.matches && workspace.dataset.reading !== "true")) return;
  const path = "/api/drafts/" + draft.id;
  const edited = state.localEdits.get(draft.id);
  const stillOpen = () => state.detail?.draft?.id === draft.id;
  state.writing.add(draft.id);
  renderDraft();
  draftFeedback("Checking draft…");

  try {
    if (edited !== undefined) {
      const checked = await api(path, { method: "PUT", body: { body: edited } });
      state.localEdits.delete(draft.id);
      updateStoredDraft(checked.draft);
      if (!checked.ok) {
        if (stillOpen()) {
          renderDraft();
          draftFeedback("Your edit is saved in Inboxbird. Resolve the checks before saving to Drafts.", true);
        } else {
          showToast("That draft still needs a check.", true);
        }
        await refreshSummary().catch(() => {});
        return;
      }
    }

    const saved = await api(path + "/save", { method: "POST", body: { expected_body: edited ?? draft.body } });
    updateStoredDraft(saved.draft);
    if (stillOpen()) {
      renderDraft();
      draftFeedback(saved.message);
    } else {
      showToast(saved.message);
    }
    await refreshSummary().catch(() => {});
  } catch (error) {
    if (error.flags) {
      const latest = state.detail?.draft?.id === draft.id ? state.detail.draft : draft;
      updateStoredDraft({ ...latest, status: "flagged", flags: error.flags });
      await refreshSummary().catch(() => {});
    }
    if (stillOpen()) {
      renderDraft();
      draftFeedback(errorMessage(error), true);
    } else {
      showToast(errorMessage(error), true);
    }
  } finally {
    state.writing.delete(draft.id);
    if (stillOpen()) {
      $("save").disabled = !state.token;
      editor.readOnly = ["saved", "discarded"].includes(state.detail.draft.status);
    }
  }
}

async function archiveEmail(id) {
  if (!id || state.archiving.has(id) || !state.token) return;
  const index = Math.max(0, state.emails.findIndex((email) => email.id === id));
  state.archiving.add(id);
  if (state.selection === id) $("archive").disabled = true;
  try {
    const result = await api("/api/emails/" + encodeURIComponent(id) + "/archive", { method: "POST" });
    showToast(result.message);
    const wasOpen = state.selection === id;
    if (wasOpen) clearReader();
    await loadList({ preferredIndex: index });
    if (wasOpen && narrow.matches) showList({ focus: true });
    await refreshSummary().catch(() => {});
  } catch (error) {
    showToast(errorMessage(error), true);
  } finally {
    state.archiving.delete(id);
    if (state.selection === id) $("archive").disabled = false;
  }
}

async function copyDraft() {
  try {
    await navigator.clipboard.writeText(editor.value);
    draftFeedback("Draft copied.");
  } catch {
    editor.focus();
    editor.select();
    draftFeedback("Text selected. Use your browser’s copy shortcut.", true);
  }
}

function moveCursor(delta) {
  if (!state.emails.length) return;
  const index = state.emails.findIndex((email) => email.id === state.cursor);
  state.cursor = state.emails[Math.max(0, Math.min(state.emails.length - 1, index + delta))].id;
  markCursor();
  if (narrow.matches && workspace.dataset.reading === "true") openEmail(state.cursor, { focus: true });
  else focusRow(state.cursor);
}

function help() {
  const shortcuts = $("shortcuts");
  if (!shortcuts.open) shortcuts.showModal();
}

function keydown(event) {
  if (event.defaultPrevented || $("shortcuts").open || event.isComposing) return;
  const key = event.key.toLowerCase();
  if ((event.metaKey || event.ctrlKey) && key === "s") {
    // Always keep Ctrl/Cmd+S inside the app, so the browser's "Save page" dialog never opens.
    event.preventDefault();
    if (state.detail?.draft && !$("save").hidden && (!narrow.matches || workspace.dataset.reading === "true")) {
      saveDraft();
    }
    return;
  }
  if (event.metaKey || event.ctrlKey || event.altKey || event.target.closest("input, textarea, [contenteditable]")) return;
  if (/^[1-4]$/.test(key)) {
    event.preventDefault();
    changeTray(trayButtons[Number(key) - 1]);
  } else if (key === "j" || key === "k") {
    event.preventDefault();
    moveCursor(key === "j" ? 1 : -1);
  } else if (key === "enter" && !event.target.closest("button, a") && state.cursor) {
    event.preventDefault();
    openEmail(state.cursor, { focus: true });
  } else if (key === "e") {
    event.preventDefault();
    archiveEmail(state.cursor);
  } else if (key === "?" || (key === "/" && event.shiftKey)) {
    event.preventDefault();
    help();
  } else if (key === "/") {
    event.preventDefault();
    showList();
    search.focus();
  }
}

for (const button of trayButtons) button.addEventListener("click", () => changeTray(button));
$("theme").addEventListener("click", toggleTheme);
preferredDark.addEventListener("change", displayTheme);
$("help").addEventListener("click", help);
$("mobile-help").addEventListener("click", help);
$("close-help").addEventListener("click", () => $("shortcuts").close());
$("back").addEventListener("click", () => showList({ focus: true }));
$("archive").addEventListener("click", () => archiveEmail(state.detail?.email.id));
$("copy").addEventListener("click", copyDraft);
$("save").addEventListener("click", saveDraft);
editor.addEventListener("input", inputDraft);
search.addEventListener("input", () => {
  clearTimeout(searchTimer);
  listRequest?.abort();
  searchTimer = setTimeout(() => loadList(), 140);
});
search.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && search.value) {
    search.value = "";
    clearTimeout(searchTimer);
    loadList();
  }
});
document.addEventListener("keydown", keydown);

initTheme();
const today = new Date();
const dateLabel = $("today-date");
dateLabel.textContent = formatDate(today, { weekday: "short", month: "short", day: "numeric" });
dateLabel.dateTime = [today.getFullYear(), today.getMonth() + 1, today.getDate()]
  .map((part) => String(part).padStart(2, "0")).join("-");
if (/mac|iphone|ipad/i.test(navigator.platform)) putText("save-key", "⌘");

async function start() {
  try {
    await api("/api/health");
    await Promise.all([refreshSummary(), loadList()]);
  } catch (error) {
    putText("headline", errorMessage(error));
    putText("list-state", "Open the latest dashboard URL to load your inbox.");
  }
}

start();

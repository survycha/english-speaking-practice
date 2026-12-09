"use strict";

const SAMPLE_RATE = 16000;
const MAX_SECONDS = 120;
const MIN_SECONDS = 0.6;
const PRACTICE_ID = /^[0-9]{8}-[0-9]{6}-(?:[0-9]{6}|[a-f0-9]{8})$/;
const LOCAL_REQUEST_HEADERS = { "X-Pronounce-Request": "1" };

const sourceText = document.getElementById("source-text");
const topicText = document.getElementById("topic-text");
const practiceModes = document.getElementById("practice-modes");
const readMode = document.getElementById("read-mode");
const freeMode = document.getElementById("free-mode");
const readPractice = document.getElementById("read-practice");
const freePractice = document.getElementById("free-practice");
const listenAccent = document.getElementById("listen-accent");
const listenAmerican = document.getElementById("listen-american");
const listenButton = document.getElementById("listen-button");
const listenIcon = document.getElementById("listen-icon");
const listenStatus = document.getElementById("listen-status");
const recordButton = document.getElementById("record-button");
const stopButton = document.getElementById("stop-button");
const assessButton = document.getElementById("assess-button");
const saveWav = document.getElementById("save-wav");
const preview = document.getElementById("audio-preview");
const recordingDownload = document.getElementById("recording-download");
const recordStatus = document.getElementById("record-status");
const assessStatus = document.getElementById("assess-status");
const result = document.getElementById("result");
const refreshPracticesButton = document.getElementById("refresh-practices");
const deleteAllPracticesButton = document.getElementById("delete-all-practices");
const deletePracticesDialog = document.getElementById("delete-practices-dialog");
const openPracticeDirectoryButton = document.getElementById("open-practice-directory");
const practiceList = document.getElementById("practice-list");
const practiceCount = document.getElementById("practice-count");
const practiceTemplate = document.getElementById("practice-template");
const practiceStatus = document.getElementById("practice-status");
const practiceDetail = document.getElementById("practice-detail");
const practiceDetailName = document.getElementById("practice-detail-name");
const practiceDetailStatus = document.getElementById("practice-detail-status");
const practiceReport = document.getElementById("practice-report");
const practiceDays = document.getElementById("practice-days");
const hideBackgroundControl = document.getElementById("hide-background");
const backgroundStatus = document.getElementById("background-status");
const modelAvatar = document.getElementById("model-avatar");
const aiModel = document.getElementById("ai-model");
const aiEffort = document.getElementById("ai-effort");
const aiGoal = document.getElementById("ai-goal");
const generateAIButton = document.getElementById("generate-ai");
const aiProviders = document.getElementById("ai-providers");
const aiDisclosure = document.getElementById("ai-disclosure");
const aiStatus = document.getElementById("ai-status");
const aiFeedback = document.getElementById("ai-feedback");
const aiTask = document.getElementById("ai-task");
const aiTaskHeading = document.getElementById("ai-task-heading");
const aiTaskContent = document.getElementById("ai-task-content");
const speechEngine = window.speechSynthesis;
const hasSpeech = !!speechEngine && typeof window.SpeechSynthesisUtterance === "function";
const localVoices = new Map();

let state = "ready";
let readUtterance;
let speechError = "";
let permissionRequest;
let capture;
let wav;
let wavUrl;
let currentPracticeId;
let openedPracticeId;
let awaitingNextTake = false;
let aiSettings;
let aiSettingsRequest;
let aiSelectionRequest;
let aiRequest;
let hideBackground;
let canHideBackground = false;
let backgroundSaving = false;
let configRequest = 0;
let backgroundChannel;
let sessionEvents;
let listRequest = 0;
let detailRequest;
let deletingAllPractices = false;
const busyPractices = new Set();
const practiceActions = { view: viewPractice, export: exportPracticeArchive, delete: deletePractice };

function postJSON(path, data, signal) {
  return fetch(path, {
    method: "POST",
    headers: { ...LOCAL_REQUEST_HEADERS, "Content-Type": "application/json" },
    body: JSON.stringify(data),
    signal,
  });
}

function updateAIControls() {
  const locked = aiSelectionRequest || aiRequest;
  const active = aiSettings?.configured && !locked;
  aiModel.disabled = !!locked || aiModel.options.length < 2;
  aiEffort.disabled = !active || aiEffort.options.length < 2;
  generateAIButton.disabled = !active || state !== "ready" || !currentPracticeId || !aiModel.value || !aiEffort.value;
  generateAIButton.textContent = aiRequest ? "正在生成AI评价…" : "生成AI评价";
}

function showAIAvailability() {
  if (!aiSettings) {
    aiStatus.textContent = "正在读取 AI 配置……";
  } else if (!aiSettings.configured) {
    aiStatus.textContent = aiSettings.providers.some(({ configured }) => configured)
      ? "请选择要使用的模型。" : "运行同一文件夹里的「配置AI.cmd」添加 API Key。";
  } else {
    aiStatus.textContent = currentPracticeId ? "可以生成本次的 AI 评价。" : "完成并保存一次发音评估后可以生成 AI 评价。";
  }
}

function resetAIFeedback() {
  aiRequest?.abort();
  aiRequest = undefined;
  aiFeedback.textContent = "";
  aiFeedback.hidden = true;
  aiTask.hidden = true;
  aiTaskContent.textContent = "";
  showAIAvailability();
  updateAIControls();
}

function setOptions(select, entries, preferred) {
  const options = entries.filter((entry) => typeof entry?.id === "string" && typeof entry.label === "string");
  select.replaceChildren(...options.map(({ id, label }) => new Option(label, id)));
  if (options.some(({ id }) => id === preferred)) select.value = preferred;
}

function providerForModel(model) {
  return aiSettings?.providers.find((provider) =>
    provider.configured && provider.models.some(({ id }) => id === model));
}

function showProvider(provider, preferredEffort = provider?.effort) {
  setOptions(aiEffort, provider?.efforts ?? [], preferredEffort);
  aiDisclosure.hidden = !provider;
  if (provider) {
    const history = aiSettings.history_enabled === false ? "" : "，按需附上近期评分与音素统计";
    aiDisclosure.textContent = `生成评价时，${provider.label} 会收到本次完整评估数据、练习元数据和填写的额外要求或目标${history}。录音和往期的原文、转写留在本机。`;
  }
  const icon = provider?.avatar;
  if (typeof icon === "string" && /^\/(?!\/)[A-Za-z0-9/_\-.]+$/.test(icon)) {
    if (modelAvatar.getAttribute("src") !== icon) {
      modelAvatar.hidden = false;
      modelAvatar.src = icon;
    }
  } else {
    modelAvatar.hidden = true;
    modelAvatar.removeAttribute("src");
  }
}

function showExercise(type, text) {
  aiTaskHeading.textContent = type === "read_aloud" ? "建议跟读" : "口语题目";
  aiTaskContent.textContent = text;
  aiTask.hidden = false;
}

function readAccent() {
  return listenAmerican.checked ? "en-US" : "en-GB";
}

function updateSpeechControls() {
  const american = listenAmerican.checked;
  const enabled = hasSpeech && state === "ready" && !freeMode.checked;
  const voice = localVoices.get(readAccent().toLowerCase());
  const playing = Boolean(readUtterance);
  const label = playing ? "停止朗读示范" : "播放朗读示范";
  listenAccent.disabled = !enabled;
  listenButton.disabled = !enabled || (!playing && (!voice || !sourceText.value.trim()));
  listenButton.setAttribute("aria-label", label);
  listenButton.title = label;
  listenIcon.textContent = playing ? "■" : "▶︎";
  if (!hasSpeech) listenStatus.textContent = "此浏览器不支持示范朗读。";
  else if (!voice && !playing) listenStatus.textContent = `缺少本地${american ? "美音" : "英音"}，可在 Windows 语音设置中添加。`;
  else listenStatus.textContent = speechError;
}

function refreshSpeechVoices() {
  if (!hasSpeech) return;
  localVoices.clear();
  for (const voice of speechEngine.getVoices()) {
    const locale = voice.lang.toLowerCase();
    if (voice.localService === true && (locale === "en-gb" || locale === "en-us") &&
        (!localVoices.has(locale) || voice.default)) {
      localVoices.set(locale, voice);
    }
  }
  updateSpeechControls();
}

function stopReadSpeech() {
  if (!readUtterance) return;
  readUtterance = undefined;
  speechEngine.cancel();
}

function toggleReadSpeech() {
  if (readUtterance) {
    stopReadSpeech();
    updateSpeechControls();
    return;
  }
  refreshSpeechVoices();
  if (listenButton.disabled) return;
  const accent = readAccent();
  const utterance = new window.SpeechSynthesisUtterance(sourceText.value.trim());
  utterance.lang = accent;
  utterance.voice = localVoices.get(accent.toLowerCase());
  function finish(error = "") {
    if (readUtterance !== utterance) return;
    readUtterance = undefined;
    speechError = error;
    updateSpeechControls();
  }
  const failed = "朗读失败，请检查本地语音。";
  utterance.addEventListener("end", () => finish());
  utterance.addEventListener("error", ({ error }) => finish(
    error === "canceled" || error === "interrupted" ? "" : failed,
  ));
  speechError = "";
  readUtterance = utterance;
  updateSpeechControls();
  try {
    speechEngine.speak(utterance);
  } catch {
    finish(failed);
  }
}

function setPracticeMode(mode) {
  stopReadSpeech();
  const free = mode === "free";
  freeMode.checked = free;
  readMode.checked = !free;
  freePractice.hidden = !free;
  readPractice.hidden = free;
  updateSpeechControls();
}

function applyAISettings(data) {
  if (typeof data?.configured !== "boolean" || typeof data.model !== "string" ||
      !Array.isArray(data.providers) || data.providers.some((entry) => !Array.isArray(entry?.models))) {
    throw new Error("AI 配置格式有误");
  }
  const changed = aiSettings?.provider !== data.provider || aiSettings?.model !== data.model ||
    aiSettings?.configured !== data.configured;
  const previousProvider = aiSettings?.providers.find(({ id }) => id === aiSettings.provider);
  const previousEffort = aiEffort.value;
  const configured = data.providers.filter((entry) => entry?.configured);
  const provider = configured.find(({ id }) => id === data.provider);
  aiSettings = data;
  setOptions(aiModel, [...configured.flatMap(({ models }) => models), { id: "", label: "暂时不用" }], data.model);
  showProvider(provider, previousProvider?.id === provider?.id && previousProvider?.effort === provider?.effort
    ? previousEffort : provider?.effort);
  aiProviders.hidden = configured.length === 0;
  aiProviders.textContent = configured.length ? `已配置 ${configured.map(({ label }) => label).join("、")}` : "";
  if (changed && !aiRequest) showAIAvailability();
}

async function refreshAISettings() {
  if (aiSelectionRequest || aiRequest) return;
  const request = Symbol();
  aiSettingsRequest = request;
  try {
    const response = await fetch("/api/ai/settings");
    if (!response.ok) throw new Error("无法读取 AI 配置");
    const data = await response.json();
    if (aiSettingsRequest === request && !aiRequest) applyAISettings(data);
  } catch {
    if (aiSettingsRequest === request && !aiSettings) {
      aiStatus.textContent = "无法读取 AI 配置，请确认本机工具已启动。";
    }
  } finally {
    if (aiSettingsRequest === request) updateAIControls();
  }
}

async function selectAIModel() {
  if (aiSelectionRequest || aiRequest) return;
  const model = aiModel.value;
  const provider = providerForModel(model);
  if (!aiSettings || (model && !provider)) return;
  const oldEffort = aiEffort.value;
  aiSelectionRequest = true;
  aiSettingsRequest = undefined;
  showProvider(provider, provider?.id === aiSettings.provider ? oldEffort : provider?.effort);
  updateAIControls();
  try {
    const response = await postJSON("/api/ai/select", { provider: provider?.id ?? "", model });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw new Error(data?.error || "无法切换模型，请重试。");
    applyAISettings(data);
  } catch (error) {
    aiModel.value = aiSettings.model;
    showProvider(providerForModel(aiSettings.model), oldEffort);
    aiStatus.textContent = error instanceof TypeError ? "无法连接本机工具，请重试。" : error.message;
  } finally {
    aiSelectionRequest = false;
    updateAIControls();
  }
}

function showPracticeDays(days) {
  if (Number.isInteger(days) && days >= 0) {
    practiceDays.textContent = `您已累计练习${days}天，今天也要加油哦`;
  }
}

async function refreshPracticeStats() {
  if (backgroundSaving) return;
  const request = ++configRequest;
  try {
    const response = await fetch("/api/config");
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (request !== configRequest) return;
    if (typeof data.hide_background !== "boolean") throw new Error();
    const available = data.can_hide_background !== false;
    if (hideBackground === undefined || available !== canHideBackground) {
      backgroundStatus.textContent = available ? "" : "当前启动方式下无法隐藏后台。";
    }
    hideBackground = data.hide_background;
    canHideBackground = available;
    hideBackgroundControl.checked = hideBackground;
    hideBackgroundControl.disabled = !canHideBackground;
    showPracticeDays(data.days);
  } catch {
    if (request === configRequest && hideBackground === undefined) {
      backgroundStatus.textContent = "暂时无法读取后台设置。";
    }
  }
}

async function saveBackgroundPreference() {
  if (hideBackground === undefined || hideBackgroundControl.disabled) return;
  const request = ++configRequest;
  const requested = hideBackgroundControl.checked;
  backgroundSaving = true;
  hideBackgroundControl.disabled = true;
  backgroundStatus.textContent = "";
  try {
    const response = await postJSON("/api/config", { hide_background: requested });
    const data = await response.json().catch(() => null);
    if (!response.ok || typeof data?.hide_background !== "boolean") {
      throw new Error(data?.error || "无法保存后台设置，请重试。");
    }
    if (request === configRequest) {
      hideBackground = data.hide_background;
      showPracticeDays(data.days);
    }
  } catch (error) {
    backgroundStatus.textContent = error instanceof TypeError ? "无法连接本机工具，请重试。" : error.message;
  } finally {
    backgroundSaving = false;
    hideBackgroundControl.checked = hideBackground;
    hideBackgroundControl.disabled = !canHideBackground;
    // Tabs reread the server rather than adopting a possibly stale write response.
    backgroundChannel?.postMessage("refresh");
    void refreshPracticeStats();
  }
}

function connectBackgroundChannel() {
  if (backgroundChannel || typeof BroadcastChannel !== "function") return;
  try {
    backgroundChannel = new BroadcastChannel("pronounce-background");
    backgroundChannel.addEventListener("message", ({ data }) => {
      if (data === "refresh") void refreshPracticeStats();
    });
  } catch {
    // Focus and pageshow still refresh settings when cross-tab messages are unavailable.
  }
}

function connectSessionEvents() {
  if (!sessionEvents && typeof EventSource === "function" && window.location.protocol === "http:" &&
      ["127.0.0.1", "localhost"].includes(window.location.hostname)) {
    sessionEvents = new EventSource("/api/session/events");
  }
}

async function generateAIFeedback() {
  if (generateAIButton.disabled) return;
  const id = currentPracticeId;
  const model = aiModel.value;
  const provider = providerForModel(model);
  if (!provider) return;
  const label = provider.models.find(({ id }) => id === model).label;
  const request = new AbortController();
  aiRequest = request;
  aiFeedback.hidden = true;
  aiFeedback.textContent = "";
  aiStatus.textContent = `正在请 ${label} 评价本次练习……`;
  updateAIControls();
  try {
    const response = await postJSON("/api/ai/evaluate", {
      id, provider: provider.id, model, effort: aiEffort.value, goal: aiGoal.value.trim(),
    }, request.signal);
    const data = await response.json().catch(() => null);
    if (aiRequest !== request || currentPracticeId !== id) return;
    if (!response.ok) {
      aiStatus.textContent = typeof data?.error === "string" ? data.error : "生成 AI 评价失败，请重试。";
      return;
    }
    const task = data?.next_task;
    if (typeof data?.feedback !== "string" || !data.feedback.trim() || typeof task?.text !== "string" ||
        !task.text.trim() || Array.from(task.text).length > 500 || !["read_aloud", "question"].includes(task.type)) {
      aiStatus.textContent = "AI 返回的评价格式有误，请重试。";
      return;
    }
    aiFeedback.textContent = data.feedback;
    aiFeedback.hidden = false;
    showExercise(task.type, task.text);
    const suggestReading = task.type === "read_aloud";
    setPracticeMode(suggestReading ? "read" : "free");
    const nextInput = suggestReading ? sourceText : topicText;
    nextInput.value = task.text;
    awaitingNextTake = true;
    const nextStep = suggestReading ? "已将建议填入「朗读原文」。" : "已切换到自由模式，题目已填入。";
    const saveStatus = data.save_error || (data.feedback_file ? `AI 评价已保存为「${data.feedback_file}」。` : "");
    aiStatus.textContent = `${nextStep}${saveStatus}`;
    setState(state);
  } catch {
    if (aiRequest === request) aiStatus.textContent = "无法连接评价服务，请确认本机工具和网络可用。";
  } finally {
    if (aiRequest === request) {
      aiRequest = undefined;
      updateAIControls();
    }
  }
}

function setState(nextState) {
  state = nextState;
  if (state !== "ready") stopReadSpeech();
  recordButton.disabled = state !== "ready";
  stopButton.disabled = state !== "recording" && state !== "permission";
  stopButton.textContent = state === "permission" ? "取消录音" : "停止录音";
  assessButton.disabled = state !== "ready" || !wav || awaitingNextTake;
  practiceModes.disabled = state === "assessing";
  sourceText.disabled = state === "assessing";
  topicText.disabled = state === "assessing";
  saveWav.disabled = state === "assessing";
  recordButton.textContent = awaitingNextTake ? "开始下一次录音" : wav ? "重新录音" : "开始录音";
  updateSpeechControls();
  updateAIControls();
}

function clearReport() {
  currentPracticeId = undefined;
  result.textContent = "";
  result.hidden = true;
  recordingDownload.hidden = !wav;
  resetAIFeedback();
}

function invalidateReport() {
  if (result.hidden || awaitingNextTake) return;
  clearReport();
  assessStatus.textContent = "练习内容已更改，可以用当前录音重新评估。";
}

function clearRecording() {
  preview.pause();
  preview.removeAttribute("src");
  preview.load();
  recordingDownload.removeAttribute("href");
  if (wavUrl) URL.revokeObjectURL(wavUrl);
  wav = wavUrl = undefined;
  clearReport();
}

function setRecording(blob) {
  wavUrl = URL.createObjectURL(blob);
  wav = blob;
  awaitingNextTake = false;
  preview.src = wavUrl;
  recordingDownload.href = wavUrl;
  recordingDownload.hidden = false;
}

function closePractice() {
  detailRequest?.abort();
  detailRequest = undefined;
  openedPracticeId = undefined;
  practiceDetail.hidden = true;
  practiceDetailStatus.textContent = "";
  practiceReport.textContent = "";
  practiceReport.hidden = true;
}

async function viewPractice(id) {
  if (openedPracticeId === id) {
    closePractice();
    return;
  }
  closePractice();
  const request = new AbortController();
  detailRequest = request;
  openedPracticeId = id;
  practiceDetailName.textContent = id;
  practiceDetailStatus.textContent = "正在读取报告……";
  practiceDetail.hidden = false;
  practiceDetail.scrollIntoView({ block: "nearest" });

  try {
    const response = await fetch(`/practice/${id}/report.md`, { signal: request.signal });
    if (!response.ok) throw new Error("无法读取报告");
    const report = await response.text();
    if (detailRequest !== request) return;
    practiceReport.textContent = report.replace(/^# |^ {4}/gm, "");
    practiceReport.hidden = false;
    practiceDetailStatus.textContent = "";
  } catch {
    if (detailRequest === request) practiceDetailStatus.textContent = "无法读取这份报告。";
  } finally {
    if (detailRequest === request) detailRequest = undefined;
  }
}

function updatePracticeButtons(row) {
  const busy = busyPractices.has(row.dataset.practiceId);
  for (const button of row.querySelectorAll("button[data-action]")) {
    button.disabled = deletingAllPractices || (busy && button.dataset.action !== "view");
  }
}

function makePracticeItem(item) {
  const row = practiceTemplate.content.firstElementChild.cloneNode(true);
  row.dataset.practiceId = item.id;
  row.querySelector(".practice-name").textContent = item.id;
  row.querySelector(".practice-type").textContent =
    item.has_wav === true ? "含录音" : item.has_wav === false ? "仅报告" : "内容状态未知";
  for (const button of row.querySelectorAll("button[data-action]")) {
    button.setAttribute("aria-label", `${button.textContent} ${item.id}`);
  }
  updatePracticeButtons(row);
  return row;
}

function updatePracticeCount() {
  const count = practiceList.childElementCount;
  practiceList.hidden = count === 0;
  practiceCount.textContent = `（${count}）`;
  updateDeleteAllPracticesButton();
}

function updateDeleteAllPracticesButton() {
  deleteAllPracticesButton.disabled = deletingAllPractices || busyPractices.size > 0 ||
    refreshPracticesButton.disabled || practiceList.childElementCount === 0;
}

function setDeletingAllPractices(active) {
  deletingAllPractices = active;
  updateDeleteAllPracticesButton();
  for (const row of practiceList.children) updatePracticeButtons(row);
}

function setPracticeBusy(id, busy) {
  if (busy) busyPractices.add(id);
  else busyPractices.delete(id);
  const row = practiceList.querySelector(`[data-practice-id="${id}"]`);
  if (row) updatePracticeButtons(row);
  updateDeleteAllPracticesButton();
}

function forgetPractice(id) {
  if (openedPracticeId === id) closePractice();
  if (currentPracticeId === id) {
    currentPracticeId = undefined;
    recordingDownload.hidden = !wav;
    assessStatus.textContent = "本次评估仍可查看，保存的记录已移除。";
    resetAIFeedback();
  }
}

async function openPracticeDirectory() {
  openPracticeDirectoryButton.disabled = true;
  try {
    const response = await postJSON("/api/history/open-directory", {});
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      practiceStatus.textContent = typeof data?.error === "string" ? data.error : "无法打开记录目录，请重试。";
    }
  } catch {
    practiceStatus.textContent = "无法打开记录目录，请确认本机录音工具仍在运行。";
  } finally {
    openPracticeDirectoryButton.disabled = false;
  }
}

async function refreshPractices(message = "") {
  const request = ++listRequest;
  refreshPracticesButton.disabled = true;
  updateDeleteAllPracticesButton();
  practiceStatus.textContent = message || "正在读取已保存记录……";
  try {
    const response = await fetch("/practices");
    if (request !== listRequest) return;
    if (response.status === 404) {
      practiceStatus.textContent = "请重启「开始练习.cmd」，以使用已保存记录。";
      return;
    }
    if (!response.ok) throw new Error("无法读取已保存记录");
    const data = await response.json();
    if (request !== listRequest) return;
    if (!Array.isArray(data?.items)) throw new Error("记录列表格式有误");
    const items = data.items.filter((item) => item?.kind === "folder" && typeof item.id === "string" &&
      PRACTICE_ID.test(item.id) && item.filename === item.id);
    const savedIds = new Set(items.map((item) => item.id));
    if (openedPracticeId && !savedIds.has(openedPracticeId)) forgetPractice(openedPracticeId);
    if (currentPracticeId && !savedIds.has(currentPracticeId)) forgetPractice(currentPracticeId);
    practiceList.replaceChildren(...items.map(makePracticeItem));
    updatePracticeCount();
    practiceStatus.textContent = [message, items.length ? "" : "还没有已保存的评估。"].filter(Boolean).join(" ");
  } catch {
    if (request === listRequest) {
      practiceStatus.textContent = message ? `${message} 列表刷新失败，请重试。` : "读取记录失败，请重试。";
    }
  } finally {
    if (request === listRequest) {
      refreshPracticesButton.disabled = false;
      updateDeleteAllPracticesButton();
    }
  }
}

async function exportPracticeArchive(id) {
  if (busyPractices.has(id)) return;
  setPracticeBusy(id, true);
  practiceStatus.textContent = "";
  try {
    const response = await fetch(`/practice/${id}/archive.zip`);
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      practiceStatus.textContent = typeof data?.error === "string" ? data.error : "无法导出这份记录，请重试。";
      return;
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = `${id}.zip`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 30_000);
  } catch {
    practiceStatus.textContent = "导出失败，请确认本机录音工具仍在运行。";
  } finally {
    setPracticeBusy(id, false);
  }
}

async function deletePractice(id) {
  if (busyPractices.has(id) ||
      !window.confirm(`把 ${id} 移到 Windows 回收站？这份记录中保存的文件会一起移走。`)) return;
  setPracticeBusy(id, true);

  try {
    const response = await fetch(`/practice/${id}/archive.zip`, {
      method: "DELETE",
      headers: LOCAL_REQUEST_HEADERS,
    });
    if (!response.ok && response.status !== 404) {
      const data = await response.json().catch(() => null);
      practiceStatus.textContent = typeof data?.error === "string" ? data.error : "删除失败，请重试。";
      return;
    }
    forgetPractice(id);
    practiceList.querySelector(`[data-practice-id="${id}"]`)?.remove();
    updatePracticeCount();
    void refreshPractices(response.ok ? `已将 ${id} 移到回收站。` : "这份记录已从保存目录移除。");
  } catch {
    practiceStatus.textContent = "删除请求未完成，请刷新列表后确认文件状态。";
  } finally {
    setPracticeBusy(id, false);
  }
}

async function deleteAllPractices() {
  if (deleteAllPracticesButton.disabled) return;
  setDeletingAllPractices(true);
  practiceStatus.textContent = "正在将已保存记录移到回收站……";
  let message;

  try {
    const response = await fetch("/practices", { method: "DELETE", headers: LOCAL_REQUEST_HEADERS });
    const data = await response.json().catch(() => null);
    const deleted = Number.isSafeInteger(data?.deleted) && data.deleted >= 0 ? data.deleted : null;
    if (response.ok && deleted !== null) {
      message = deleted ? `已将 ${deleted} 条记录移到回收站。` : "没有可删除的已保存记录。";
    } else {
      const error = typeof data?.error === "string" ? data.error : "未能删除所有记录，请重试。";
      message = deleted ? `已将 ${deleted} 条记录移到回收站。${error}` : error;
    }
  } catch {
    message = "删除请求未完成，请核对刷新后的记录列表。";
  }

  try {
    await refreshPractices(message);
  } finally {
    setDeletingAllPractices(false);
  }
}

function stopTracks(stream) {
  stream.getTracks().forEach((track) => track.stop());
}

function releaseCapture(active) {
  clearTimeout(active.timer);
  stopTracks(active.recorder.stream);
  capture = undefined;
}

function stopRecording() {
  if (state !== "recording" || capture.recorder.state === "inactive") return;
  capture.recorder.stop();
  clearTimeout(capture.timer);
  setState("processing");
  recordStatus.textContent = "正在处理录音……";
}

function cancelPermissionRequest() {
  permissionRequest = undefined;
  setState("ready");
  recordStatus.textContent = "已取消录音请求，可以重新开始。";
}

function toWav(audio, frameCount) {
  const headerBytes = 44;
  const bytesPerSample = 2;
  const pcmBytes = frameCount * bytesPerSample;
  const data = new DataView(new ArrayBuffer(headerBytes + pcmBytes));
  const writeTag = (offset, tag) => {
    for (let i = 0; i < tag.length; i += 1) data.setUint8(offset + i, tag.charCodeAt(i));
  };
  writeTag(0, "RIFF");
  data.setUint32(4, headerBytes + pcmBytes - 8, true);
  writeTag(8, "WAVE");
  writeTag(12, "fmt ");
  data.setUint32(16, 16, true);
  data.setUint16(20, 1, true);
  data.setUint16(22, 1, true);
  data.setUint32(24, SAMPLE_RATE, true);
  data.setUint32(28, SAMPLE_RATE * bytesPerSample, true);
  data.setUint16(32, bytesPerSample, true);
  data.setUint16(34, 16, true);
  writeTag(36, "data");
  data.setUint32(40, pcmBytes, true);

  const channels = Array.from({ length: audio.numberOfChannels }, (_, index) =>
    audio.getChannelData(index)
  );
  for (let frame = 0; frame < frameCount; frame += 1) {
    let sample = 0;
    for (const channel of channels) sample += channel[frame];
    sample = Math.max(-1, Math.min(1, sample / channels.length));
    const pcm = Math.round(sample < 0 ? sample * 32768 : sample * 32767);
    data.setInt16(headerBytes + frame * bytesPerSample, pcm, true);
  }
  return new Blob([data.buffer], { type: "audio/wav" });
}

async function prepareRecording(active) {
  if (capture !== active) return;
  releaseCapture(active);
  setState("processing");
  recordStatus.textContent = "正在处理录音……";
  try {
    // decodeAudioData resamples to the context's rate. No playback context is needed.
    const decoder = new OfflineAudioContext(1, 1, SAMPLE_RATE);
    const raw = await new Blob(active.chunks).arrayBuffer();
    const audio = await decoder.decodeAudioData(raw);
    const frames = Math.min(audio.length, SAMPLE_RATE * MAX_SECONDS);
    const duration = frames / SAMPLE_RATE;
    if (duration < MIN_SECONDS) {
      recordStatus.textContent = "录音太短。请重新录一整句话。";
      return;
    }
    setRecording(toWav(audio, frames));
    recordStatus.textContent = `录音完成，共 ${duration.toFixed(1)} 秒，可以回听。`;
    assessStatus.textContent = "可以生成发音评估。";
  } catch {
    recordStatus.textContent = "无法处理这段录音。请重新录制或尝试用 Edge 或 Chrome 打开本页。";
  } finally {
    setState("ready");
  }
}

async function startRecording() {
  if (state !== "ready") return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.OfflineAudioContext) {
    recordStatus.textContent = "当前页面无法使用浏览器录音。请通过工具打开本机页面，并使用 Edge 或 Chrome。";
    return;
  }
  const request = Symbol();
  permissionRequest = request;
  setState("permission");
  recordStatus.textContent = "正在请求麦克风权限……";
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    if (permissionRequest !== request) {
      stopTracks(stream);
      return;
    }
    const recorder = new MediaRecorder(stream);
    const active = { recorder, chunks: [] };
    recorder.addEventListener("dataavailable", ({ data }) => {
      if (data.size > 0) active.chunks.push(data);
    });
    recorder.addEventListener("stop", () => prepareRecording(active));
    recorder.addEventListener("error", () => {
      if (capture !== active) return;
      releaseCapture(active);
      setState("ready");
      recordStatus.textContent = "录音中断。请检查麦克风并重新录制。";
    });
    recorder.start();
    capture = active;
    clearRecording();
    assessStatus.textContent = "录音后可以生成评估。";
    active.timer = setTimeout(stopRecording, MAX_SECONDS * 1000);
    setState("recording");
    recordStatus.textContent = `正在录音，最多 ${MAX_SECONDS} 秒。读完后点击停止。`;
  } catch (error) {
    if (stream) stopTracks(stream);
    if (permissionRequest !== request) return;
    setState("ready");
    if (error.name === "NotAllowedError") {
      recordStatus.textContent = "麦克风权限未开启。请在地址栏的站点权限里允许麦克风。";
    } else if (error.name === "NotFoundError") {
      recordStatus.textContent = "找不到麦克风。请连接或启用麦克风后再试。";
    } else {
      recordStatus.textContent = "无法启动录音。请检查 Windows 麦克风权限和输入设备。";
    }
  } finally {
    if (permissionRequest === request) permissionRequest = undefined;
  }
}

async function assessRecording() {
  if (state !== "ready" || !wav || awaitingNextTake) return;
  const free = freeMode.checked;
  const activeInput = free ? topicText : sourceText;
  const text = activeInput.value.trim();
  if (!free && !text) {
    assessStatus.textContent = "请输入要跟读的英文原文。";
    activeInput.focus();
    return;
  }
  if (Array.from(text).length > 500) {
    assessStatus.textContent = free ? "口语题目最多 500 个字符。" : "跟读原文最多 500 个字符。";
    activeInput.focus();
    return;
  }
  const shouldSaveWav = saveWav.checked;
  setState("assessing");
  clearReport();
  assessStatus.textContent = "正在评估。首次运行可能需要下载模型，请保持页面打开。";
  try {
    const query = new URLSearchParams({ mode: free ? "free" : "read", save_wav: shouldSaveWav ? "1" : "0" });
    query.set(free ? "topic" : "text", text);
    const response = await fetch(`/api/v2/assess?${query}`, {
      method: "POST",
      headers: { ...LOCAL_REQUEST_HEADERS, "Content-Type": "audio/wav" },
      body: wav,
    });
    if (response.status === 404) {
      assessStatus.textContent = "请重启「开始练习.cmd」，以使用新版评估功能。";
      return;
    }
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      if (typeof data?.summary === "string") {
        result.textContent = data.summary;
        result.hidden = false;
        void refreshPracticeStats();
      }
      assessStatus.textContent = typeof data?.error === "string" ? data.error : "评估失败，请重试。";
      return;
    }
    if (typeof data?.summary !== "string" || typeof data.id !== "string" || !PRACTICE_ID.test(data.id) ||
        data.archive !== true || typeof data.has_wav !== "boolean") {
      assessStatus.textContent = "评分服务返回了无法识别的报告。";
      return;
    }
    result.textContent = data.summary;
    result.hidden = false;
    currentPracticeId = data.id;
    recordingDownload.hidden = true;
    const contents = data.has_wav ? "报告和录音" : "报告";
    assessStatus.textContent = `评估完成，${contents}已保存到记录「${data.id}」。`;
    showAIAvailability();
    void refreshPracticeStats();
    void refreshPractices();
  } catch {
    assessStatus.textContent = "无法读取评估结果。请确认本机评分工具仍在运行，再重试。";
  } finally {
    setState("ready");
  }
}

recordButton.addEventListener("click", startRecording);
listenButton.addEventListener("click", toggleReadSpeech);
listenAccent.addEventListener("change", () => {
  stopReadSpeech();
  speechError = "";
  updateSpeechControls();
});
if (hasSpeech) speechEngine.addEventListener("voiceschanged", refreshSpeechVoices);
stopButton.addEventListener("click", () => {
  if (state === "permission") cancelPermissionRequest();
  else stopRecording();
});
assessButton.addEventListener("click", assessRecording);
generateAIButton.addEventListener("click", generateAIFeedback);
aiModel.addEventListener("change", selectAIModel);
aiEffort.addEventListener("change", updateAIControls);
hideBackgroundControl.addEventListener("change", saveBackgroundPreference);
modelAvatar.addEventListener("error", () => { modelAvatar.hidden = true; });
refreshPracticesButton.addEventListener("click", () => refreshPractices());
deleteAllPracticesButton.addEventListener("click", () => {
  deletePracticesDialog.returnValue = "";
  deletePracticesDialog.showModal();
});
deletePracticesDialog.addEventListener("close", () => {
  if (deletePracticesDialog.returnValue === "confirm") void deleteAllPractices();
});
openPracticeDirectoryButton.addEventListener("click", openPracticeDirectory);
document.getElementById("close-practice").addEventListener("click", closePractice);
practiceList.addEventListener("click", ({ target }) => {
  const button = target.closest("button[data-action]");
  const row = button?.closest("[data-practice-id]");
  if (row && !button.disabled) void practiceActions[button.dataset.action](row.dataset.practiceId);
});

practiceModes.addEventListener("change", ({ target }) => {
  setPracticeMode(target.value);
  invalidateReport();
});
sourceText.addEventListener("input", () => {
  stopReadSpeech();
  speechError = "";
  updateSpeechControls();
  invalidateReport();
});
topicText.addEventListener("input", invalidateReport);
window.addEventListener("focus", () => {
  void refreshAISettings();
  void refreshPracticeStats();
  refreshSpeechVoices();
});
window.addEventListener("pageshow", (event) => {
  connectSessionEvents();
  connectBackgroundChannel();
  if (event.persisted) void refreshPracticeStats();
});
window.addEventListener("pagehide", () => {
  stopReadSpeech();
  updateSpeechControls();
  backgroundChannel?.close();
  backgroundChannel = undefined;
  sessionEvents?.close();
  sessionEvents = undefined;
  if (aiRequest) resetAIFeedback();
  closePractice();
  if (state === "permission") cancelPermissionRequest();
  if (!capture) return;
  releaseCapture(capture);
  recordStatus.textContent = "录音已停止，可以重新录音。";
  setState("ready");
});

setPracticeMode(freeMode.checked ? "free" : "read");
setState("ready");
refreshSpeechVoices();
recordStatus.textContent = "可以开始录音。";
void refreshPractices();
void refreshPracticeStats();
void refreshAISettings();
connectSessionEvents();
connectBackgroundChannel();

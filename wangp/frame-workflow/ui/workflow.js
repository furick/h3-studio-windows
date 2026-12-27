"use strict";

const el = id => document.getElementById(id);
const ui = Object.fromEntries([
  "connection", "tela-connection", "vlm-connection",
  "history-toggle", "project-history", "history-search", "history-count", "history-empty", "history-list",
  "history-pagination", "history-prev", "history-page", "history-next", "new", "new-compact",
  "task-queue", "queue-summary", "queue-list",
  "notice", "title", "subtitle", "project-actions", "rename-project", "delete-project",
  "rename-form", "rename-input", "rename-save", "rename-cancel",
  "confirm-delete", "confirm-delete-message", "confirm-delete-cancel", "confirm-delete-ok",
  "count", "media-title", "drop", "import-hint", "choose-materials", "material-files",
  "submission", "submission-title", "submission-phase", "submission-progress", "submission-detail", "submission-elapsed",
  "frames", "pairs", "resolution-tier", "aspect-picker", "aspect-options",
  "sound-enabled", "duration-mode", "duration-label", "duration", "duration-value", "duration-note", "style",
  "generate", "prompts", "pause", "stop",
  "planner", "writer-mode", "video-backend", "tela-spark-row", "tela-spark", "tela-ref2v-hq-row", "tela-ref2v-hq", "autostart",
  "story-bible", "bible-logline", "bible-style", "bible-anchors",
  "overview", "telemetry", "project-status", "phase", "finished", "progress", "final", "final-player", "download", "clips",
  "sequence-layout", "seq-hero", "seq-settings-btn", "seq-settings-summary", "seq-settings-popover", "seq-settings-lock-note",
  "media-lightbox", "lightbox-title", "lightbox-meta", "lightbox-body", "lightbox-prev", "lightbox-next", "lightbox-close"
].map(key => [key, el(key)]));
const mainContainer = document.querySelector(".shell > main");

const supported = /\.(jpe?g|png|webp|bmp)$/i;
const HISTORY_PAGE_SIZE = 6;
const MAX_IMAGES = 100;
const H3_FRAME_GRID = [73, 90, 107, 124, 141, 158, 175, 192, 209, 226];
const sort = new Intl.Collator("zh-CN", {numeric: true, sensitivity: "base"});
const busyStates = new Set(["preparing","uploading","importing","queued","waiting","planning","writing","rendering","joining"]);
const labels = {
  preparing:"准备提交", uploading:"上传图片中", importing:"处理图片中", draft:"未开始",
  queued:"排队中", waiting:"等待显卡", planning:"规划中", review:"待确认",
  planned:"已规划", writing:"改写中", ready:"提示词已就绪", rendering:"生成中",
  joining:"拼接中", done:"已完成", paused:"已暂停", stopped:"已停止",
  error:"待重试", prompts:"提示词已就绪"
};

function activeShot(current) {
  const stage = {planning:"planning",writing:"writer",rendering:"render"}[current.status];
  if (!stage) return null;
  const timeline = current.timeline || [];
  const operation = timeline.findLast(span => span.stage === "operation");
  const span = timeline.findLast(span => span.stage === stage && span.shot != null && !span.finished &&
    (!operation || (!operation.finished && span.started >= operation.started)));
  const phase = /^第\s*(\d+)\s*段/.exec(current.phase || "");
  const phaseIndex = phase ? Number(phase[1]) - 1 : null;
  return phaseIndex ?? span?.shot ?? null;
}

const segments = new Map();
let draft = [];
let project = null;
let draftName = "";
let draftUserNamed = false;
let busy = false;
let submission = null;
let submissionTimer = null;
let importPollTimer = null;
let ready = false;
let telaReady = false;
let standaloneReady = false;
let telaCaps = {};
let pauseRequested = false;
let stopRequested = false;
let dragIndex = -1;
let generation = 0;
let projects = [];
let videoOptions = [];
let historyLoaded = false;
let historyRequest = 0;
let historyPage = 1;
let pendingDeleteTarget = null;

const projectDate = new Intl.DateTimeFormat("zh-CN", {
  year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23"
});

async function api(path, options = {}) {
  const headers = {...options.headers};
  if (options.method) headers["X-Frame-Workflow"] = "1";
  const response = await fetch("/api/" + path, {...options, headers});
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const reason = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail || response.statusText);
    throw new Error(reason);
  }
  return response.json();
}

function note(message = "") {
  ui.notice.textContent = message;
  ui.notice.hidden = !message;
}

function submissionStage(stage, detail = "", percent = null) {
  submission.stage = stage;
  ui.submission.dataset.state = stage;
  const messages = {preparing:"正在准备图片…",uploading:"正在上传图片…",processing:"正在处理图片并保存项目…",queueing:"正在提交任务…",error:"提交未完成"};
  ui["submission-phase"].textContent = messages[stage];
  ui["submission-detail"].textContent = detail;
  const progress = ui["submission-progress"];
  progress.setAttribute("aria-label", stage === "processing" ? "图片处理进度" : "图片上传进度");
  progress.hidden = stage === "error";
  if (percent == null) progress.removeAttribute("value");
  else progress.value = percent;
  buttons();
}

function beginSubmission(mode, creating) {
  submission = {mode, started:Date.now(), stage:creating ? "preparing" : "queueing"};
  ui.submission.hidden = false;
  ui["submission-title"].textContent = creating ? "正在创建项目 · " + (draftName || "图片项目") : "正在提交" + (mode === "render" ? "生成任务" : "提示词任务");
  const elapsed = () => { ui["submission-elapsed"].textContent = "耗时 " + shortTime((Date.now() - submission.started) / 1000); };
  elapsed();
  submissionTimer = setInterval(elapsed, 1000);
  submissionStage(submission.stage, creating ? draft.length + " 张图片 · " + (draft.length - 1) + " 段分镜" : "等待工作台确认，请勿重复提交。");
}

function endSubmission(error) {
  clearInterval(submissionTimer);
  submissionTimer = null;
  clearInterval(importPollTimer);
  importPollTimer = null;
  if (error) {
    submissionStage("error", error.message);
  } else {
    submission = null;
    ui.submission.hidden = true;
  }
}

async function reserveProject(form, count, ticket) {
  const capability = await fetch("/api/capabilities");
  if (capability.status === 404) return;
  if (!capability.ok) throw new Error("暂时无法确认工作台的任务队列状态，请稍后再试。");
  if (!(await capability.json()).reserved_imports) return;
  const options = Object.fromEntries(
    ["name","style","resolution","mode","planner_model","writer_mode","duration_mode","video_backend"]
      .map(key => [key, form.get(key)])
  );
  options.seconds = Number(form.get("seconds"));
  options.sound_enabled = form.get("sound_enabled") === "true";
  options.tela_spark = form.get("tela_spark") === "true";
  options.tela_ref2v_hq = form.get("tela_ref2v_hq") === "true";
  options.user_named = form.get("user_named") === "true";
  options.image_count = count;
  const reserved = await api("projects/reserve", json("POST", options));
  if (ticket !== generation) return;
  submission.projectId = reserved.id;
  form.set("reserved_id", reserved.id);
  await api("projects/" + reserved.id + "/uploading", json("POST", {}));
  refreshProjects();
  let polling = false;
  importPollTimer = setInterval(async () => {
    if (polling || !submission || ticket !== generation) return;
    polling = true;
    try {
      const status = await api("projects/" + reserved.id);
      if (!submission || ticket !== generation) return;
      if (submission.importState !== status.status) {
        submission.importState = status.status;
        refreshProjects();
      }
      if (status.status === "importing") {
        const progress = status.import_progress;
        submissionStage("processing", status.phase + " · 已完成 " + progress.processed + " / " + progress.total + " 张", progress.processed / progress.total * 100);
      }
    } catch { /* polling must not resubmit */ }
    finally { polling = false; }
  }, 1200);
}

function createProject(form, count, ticket) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/projects");
    request.setRequestHeader("X-Frame-Workflow", "1");
    const current = () => ticket === generation;
    request.upload.addEventListener("progress", event => {
      if (!current()) return;
      const mb = bytes => (bytes / 1024 / 1024).toFixed(1);
      const percent = event.lengthComputable ? Math.min(100, Math.round(event.loaded / event.total * 100)) : null;
      const detail = event.lengthComputable ? mb(event.loaded) + " / " + mb(event.total) + " MB · " + percent + "%" : "已上传 " + mb(event.loaded) + " MB";
      submissionStage("uploading", count + " 张图片 · " + detail, percent);
    });
    request.upload.addEventListener("load", () => {
      if (current()) submissionStage("processing", count + " 张图片已上传，正在逐张处理并创建项目。完成后会自动显示任务进度。");
    });
    request.addEventListener("load", () => {
      let body;
      try { body = JSON.parse(request.responseText); }
      catch { return reject(new Error("未收到有效的项目确认。请先查看项目记录，避免重复创建。")); }
      if (request.status < 200 || request.status >= 300) {
        const reason = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail || request.statusText);
        return reject(new Error(reason));
      }
      resolve(body);
    });
    request.addEventListener("error", () => reject(new Error("连接中断，暂时无法确认项目是否已创建。请先查看项目记录，避免重复提交；所选图片已保留。")));
    request.addEventListener("abort", () => reject(new Error("提交连接已取消。请先查看项目记录，确认是否已创建。")));
    submissionStage("uploading", "正在上传 " + count + " 张图片…", 0);
    request.send(form);
  });
}

function projectPath(suffix = "") {
  return "projects/" + project.id + suffix;
}

function media(name) {
  return "/api/" + projectPath("/media/") + encodeURIComponent(name);
}

function framesForSeconds(sec) {
  return H3_FRAME_GRID.reduce((a, b) => Math.abs(a - sec * 24) < Math.abs(b - sec * 24) ? a : b);
}

function positionPopover(popover, anchor) {
  if (!popover || !anchor || popover.hidden) return;
  const pad = 12;
  const gap = 10;
  const headerH = 76;
  const rect = anchor.getBoundingClientRect();
  popover.style.maxHeight = "";
  const popRect = popover.getBoundingClientRect();
  const popW = popRect.width || 560;
  const popH = popRect.height || 340;
  const spaceBelow = window.innerHeight - rect.bottom - gap - pad;
  const spaceAbove = rect.top - headerH - gap;

  const placeAbove = spaceBelow < popH && spaceAbove >= spaceBelow;
  const availH = Math.max(200, Math.floor(placeAbove ? spaceAbove : spaceBelow));
  const effectiveH = Math.min(popH, availH);
  const top = placeAbove
    ? Math.max(headerH, rect.top - gap - effectiveH)
    : Math.min(window.innerHeight - pad - effectiveH, rect.bottom + gap);
  const left = Math.max(pad, Math.min(rect.left, window.innerWidth - popW - pad));

  popover.style.left = Math.round(left) + "px";
  popover.style.top = Math.round(top) + "px";
  popover.style.maxHeight = availH + "px";
}

function setSeqSettingsOpen(open) {
  if (!ui["seq-settings-popover"] || !ui["seq-settings-btn"]) return;
  ui["seq-settings-popover"].hidden = !open;
  ui["seq-settings-btn"].setAttribute("aria-expanded", String(open));
  if (open) positionPopover(ui["seq-settings-popover"], ui["seq-settings-btn"]);
}

function repositionOpenSeqPopover() {
  if (ui["seq-settings-popover"] && !ui["seq-settings-popover"].hidden) {
    positionPopover(ui["seq-settings-popover"], ui["seq-settings-btn"]);
  }
}
window.addEventListener("resize", repositionOpenSeqPopover, {passive: true});
window.addEventListener("scroll", repositionOpenSeqPopover, {passive: true});

function updateSeqSettingsSummary() {
  if (!ui["seq-settings-summary"]) return;
  const size = (selectedAspect()?.value || project?.canvas?.join("x") || "832x480").replace("x", "×");
  const sec = ui.duration.value + "秒" + (ui["duration-mode"].value === "auto" ? "自动" : "固定");
  const snd = ui["sound-enabled"].checked ? "有声" : "静音";
  ui["seq-settings-summary"].textContent = size + " · " + sec + " · " + snd;
  if (ui["seq-settings-lock-note"]) ui["seq-settings-lock-note"].hidden = !project;
}

function syncSequenceStageState() {
  const isEmpty = !project && draft.length === 0;
  if (ui["sequence-layout"]) ui["sequence-layout"].classList.toggle("is-empty", isEmpty);
  if (ui["seq-hero"]) ui["seq-hero"].hidden = !isEmpty;
  if (mainContainer && !ui["sequence-layout"]?.hidden) {
    mainContainer.classList.toggle("is-blank-stage", !project);
  }
}

function durationLabel() {
  const request = Number(ui.duration.value);
  const frames = framesForSeconds(request);
  const isAuto = ui["duration-mode"].value === "auto";
  ui["duration-label"].textContent = isAuto ? "基准时长" : "每段时长";
  ui["duration-value"].textContent = request + " 秒";
  ui["duration-note"].textContent = isAuto
    ? "AI 将在 3–10 秒间自动调节各段节奏（基准 " + (frames / 24).toFixed(2) + " 秒）"
    : "固定每段 H3 实际约 " + (frames / 24).toFixed(2) + " 秒（" + frames + " 帧）";
  updateSeqSettingsSummary();
}

function buttons() {
  const active = project && busyStates.has(project.status);
  const loaded = Boolean(project) || draft.length >= 2;
  ui.generate.disabled = !loaded || (!project && !videoOptions.length) || busy || active || project?.status === "done" || Boolean(project?.import_pending);
  ui.prompts.disabled = ui.generate.disabled || Boolean(project?.clips.every(clip => clip.prompt));
  const submitting = busy && submission;
  const pendingLabel = {preparing:"正在准备…",uploading:"正在上传…",processing:"正在创建项目…",queueing:"正在提交…"}[submission?.stage] || "正在提交…";
  ui.generate.firstChild.textContent = submitting && submission.mode === "render" ? pendingLabel : ["error","paused","stopped","review"].includes(project?.status) ? "继续生成 " : "生成成片 ";
  ui.prompts.textContent = submitting && submission.mode === "prompts" ? pendingLabel : "只生成提示词";
  ui.planner.disabled = busy || Boolean(active);
  ui["writer-mode"].disabled = busy || Boolean(active);
  ui["duration-mode"].disabled = busy || Boolean(active);
  ui["video-backend"].disabled = ui["tela-spark"].disabled = busy || Boolean(active);
  if (ui["tela-ref2v-hq"]) ui["tela-ref2v-hq"].disabled = busy || Boolean(active);
  const isTela = ui["video-backend"].value === "tela";
  ui["tela-spark-row"].hidden = !isTela;
  if (ui["tela-ref2v-hq-row"]) ui["tela-ref2v-hq-row"].hidden = !isTela;
  ui.duration.disabled = ui["sound-enabled"].disabled = busy || Boolean(project);
  ui.style.disabled = busy || Boolean(active);
  ui["resolution-tier"].disabled = ui["aspect-picker"].disabled = busy || Boolean(project) || !videoOptions.length;
  ui.autostart.disabled = busy;
  ui.new.disabled = ui["new-compact"].disabled = ui["history-toggle"].disabled = busy;
  ui["project-actions"].hidden = !project;
  ui["rename-project"].disabled = busy;
  ui["delete-project"].disabled = busy;
  for (const button of ui["history-list"].querySelectorAll("button")) button.disabled = busy;
  for (const button of ui["queue-list"].querySelectorAll("button")) button.disabled = busy;
  for (const button of ui.frames.querySelectorAll(".frame-tools button")) button.disabled = busy;
  for (const card of ui.frames.querySelectorAll(".frame")) card.draggable = !project && !busy;
  ui.pause.hidden = !active || Boolean(project?.import_pending);
  ui.pause.disabled = pauseRequested || stopRequested;
  ui.pause.textContent = pauseRequested ? "正在请求暂停…" : project?.status === "queued" ? "移出等待队列" : "当前步骤完成后暂停";
  ui.stop.hidden = !active;
  ui.stop.disabled = stopRequested;
  ui.stop.textContent = stopRequested ? "正在强制停止…" : "立即停止";
  ui["choose-materials"].disabled = busy || draft.length >= MAX_IMAGES;
  ui["choose-materials"].textContent = draft.length ? "添加素材" : "选择素材";
  updateSeqSettingsSummary();
}

function clearDraft() {
  draft.forEach(item => { if (item.url) URL.revokeObjectURL(item.url); });
  draft = [];
  draftName = "";
  draftUserNamed = false;
}

async function buildDraftPreviewUrl(file) {
  if (file.size > 1_200_000 && typeof createImageBitmap === "function") {
    try {
      const bmp = await createImageBitmap(file, {resizeWidth: 320, resizeQuality: "low"});
      const canvas = document.createElement("canvas");
      canvas.width = bmp.width;
      canvas.height = bmp.height;
      canvas.getContext("2d").drawImage(bmp, 0, 0);
      bmp.close();
      const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.78));
      if (blob) return URL.createObjectURL(blob);
    } catch { /* fall through to direct object URL */ }
  }
  return URL.createObjectURL(file);
}

function closeRenameForm() {
  ui["rename-form"].hidden = true;
}

function reset() {
  if (busy) return;
  endSubmission();
  closeRenameForm();
  setSeqSettingsOpen(false);
  generation++;
  project = null;
  pauseRequested = false;
  stopRequested = false;
  clearDraft();
  window.AgentUI?.reset?.();
  ui.duration.disabled = ui.style.disabled = false;
  ui["sound-enabled"].disabled = false;
  ui["sound-enabled"].checked = true;
  showCanvas();
  ui.duration.value = 5;
  ui["duration-mode"].value = "auto";
  ui.style.value = "";
  autoResizeStyleInput();
  ui.planner.value = "27b";
  ui["writer-mode"].value = "native";
  ui["video-backend"].value = "tela";
  ui["tela-spark"].checked = true;
  ui["tela-spark-row"].hidden = false;
  if (ui["tela-ref2v-hq"]) ui["tela-ref2v-hq"].checked = false;
  if (ui["tela-ref2v-hq-row"]) ui["tela-ref2v-hq-row"].hidden = false;
  syncHistorySelection();
  setHistoryOpen(false);
  ui.title.textContent = "从图片到连续镜头";
  ui.subtitle.textContent = "全局看图理解故事，本地 27B 高速改写提示词，支持 TELA 与 WanGP 双引擎生成。";
  ui["project-status"].hidden = true;
  ui["story-bible"].hidden = true;
  ui["final-player"].removeAttribute("src");
  ui.clips.replaceChildren();
  segments.clear();
  note();
  durationLabel();
  showFrames();
}

function move(from, to) {
  if (project || busy || from < 0 || to < 0 || to >= draft.length || from === to) return;
  draft.splice(to, 0, draft.splice(from, 1)[0]);
  showFrames();
}

function miniButton(label, title, action) {
  const button = document.createElement("button");
  button.textContent = label;
  button.type = "button";
  button.setAttribute("aria-label", title);
  button.title = title;
  button.addEventListener("click", action);
  return button;
}

let lightboxItems = [];
let lightboxIndex = 0;
let lightboxTempUrl = "";

function clearLightboxTempUrl() {
  if (lightboxTempUrl) {
    URL.revokeObjectURL(lightboxTempUrl);
    lightboxTempUrl = "";
  }
}

function renderLightboxItem() {
  clearLightboxTempUrl();
  const body = ui["lightbox-body"];
  body.replaceChildren();
  const item = lightboxItems[lightboxIndex];
  if (!item) return;

  ui["lightbox-title"].textContent = item.name || "素材预览";
  const parts = [];
  if (lightboxItems.length > 1) parts.push((lightboxIndex + 1) + " / " + lightboxItems.length);
  if (item.meta) parts.push(item.meta);
  ui["lightbox-meta"].textContent = parts.join(" · ");

  const multi = lightboxItems.length > 1;
  ui["lightbox-prev"].hidden = !multi;
  ui["lightbox-next"].hidden = !multi;

  let src = item.url || "";
  if (item.file instanceof Blob) {
    lightboxTempUrl = URL.createObjectURL(item.file);
    src = lightboxTempUrl;
  }

  if (item.kind === "video") {
    const vid = document.createElement("video");
    vid.controls = true;
    vid.autoplay = true;
    vid.src = src;
    body.append(vid);
  } else if (item.kind === "audio") {
    const aud = document.createElement("audio");
    aud.controls = true;
    aud.autoplay = true;
    aud.src = src;
    body.append(aud);
  } else {
    const img = document.createElement("img");
    img.src = src;
    img.alt = item.name || "预览图片";
    body.append(img);
  }
}

function closeMediaLightbox() {
  const dlg = ui["media-lightbox"];
  if (!dlg) return;
  for (const mediaEl of dlg.querySelectorAll("video, audio")) mediaEl.pause();
  ui["lightbox-body"].replaceChildren();
  clearLightboxTempUrl();
  if (dlg.open) dlg.close();
}

function openMediaLightbox(items, startIndex = 0) {
  const dlg = ui["media-lightbox"];
  if (!dlg || !items || !items.length) return;
  lightboxItems = items;
  lightboxIndex = Math.max(0, Math.min(items.length - 1, startIndex));
  renderLightboxItem();
  if (!dlg.open) dlg.showModal();
}

ui["lightbox-close"]?.addEventListener("click", closeMediaLightbox);
ui["lightbox-prev"]?.addEventListener("click", () => {
  if (lightboxItems.length < 2) return;
  lightboxIndex = (lightboxIndex - 1 + lightboxItems.length) % lightboxItems.length;
  renderLightboxItem();
});
ui["lightbox-next"]?.addEventListener("click", () => {
  if (lightboxItems.length < 2) return;
  lightboxIndex = (lightboxIndex + 1) % lightboxItems.length;
  renderLightboxItem();
});
ui["media-lightbox"]?.addEventListener("click", e => {
  if (e.target === ui["media-lightbox"]) closeMediaLightbox();
});
ui["media-lightbox"]?.addEventListener("close", () => {
  for (const mediaEl of ui["media-lightbox"].querySelectorAll("video, audio")) mediaEl.pause();
  ui["lightbox-body"].replaceChildren();
  clearLightboxTempUrl();
});
ui["media-lightbox"]?.addEventListener("keydown", e => {
  if (lightboxItems.length < 2) return;
  if (e.key === "ArrowLeft") {
    e.preventDefault();
    lightboxIndex = (lightboxIndex - 1 + lightboxItems.length) % lightboxItems.length;
    renderLightboxItem();
  } else if (e.key === "ArrowRight") {
    e.preventDefault();
    lightboxIndex = (lightboxIndex + 1) % lightboxItems.length;
    renderLightboxItem();
  }
});

function showFrames() {
  const items = project?.images.map(item => ({name:item.name, url:media(item.thumbnail)})) ?? draft;
  ui.frames.replaceChildren();
  items.forEach((item, index) => {
    const card = document.createElement("li");
    card.className = "frame";
    const ordinal = document.createElement("b"), label = document.createElement("span");
    ordinal.textContent = index + 1;
    let previewEl;
    if (item.url) {
      const img = new Image();
      img.src = item.url;
      img.alt = item.name;
      img.title = "双击查看大图";
      img.loading = "lazy";
      img.decoding = "async";
      previewEl = img;
    } else {
      previewEl = node("div", "加载预览…", "frame-loading");
    }
    previewEl.addEventListener("dblclick", e => {
      e.stopPropagation();
      const gallery = items.map(it => ({
        name: it.name,
        kind: "image",
        url: it.url,
        file: it.file || null,
        meta: "图片",
      }));
      openMediaLightbox(gallery, index);
    });
    label.textContent = item.name;
    label.title = item.name;
    card.append(previewEl, ordinal, label);
    if (!project) {
      const toolbar = document.createElement("div");
      toolbar.className = "frame-tools";
      toolbar.append(
        miniButton("←", "向前移动", () => move(index, index-1)),
        miniButton("→", "向后移动", () => move(index, index+1)),
        miniButton("×", "移出项目", () => { if (busy) return; if (draft[index].url) URL.revokeObjectURL(draft[index].url); draft.splice(index,1); showFrames(); })
      );
      card.append(toolbar);
      card.draggable = true;
      card.addEventListener("dragstart", event => { dragIndex = index; event.dataTransfer.setData("text/plain", String(index)); });
      card.addEventListener("dragover", event => { if (dragIndex >= 0) { event.preventDefault(); card.classList.add("drag-over"); } });
      card.addEventListener("dragleave", () => card.classList.remove("drag-over"));
      card.addEventListener("drop", event => { event.preventDefault(); const from = dragIndex; dragIndex = -1; move(from,index); });
      card.addEventListener("dragend", () => {dragIndex = -1; card.classList.remove("drag-over");});
    }
    ui.frames.append(card);
  });
  ui.frames.hidden = !items.length;
  ui["media-title"].textContent = items.length ? "图片顺序" : "导入图片";
  ui.drop.hidden = Boolean(project);
  ui.drop.classList.toggle("compact", Boolean(items.length));
  ui["import-hint"].textContent = items.length
    ? (draftUserNamed ? "项目名：" + draftName + " · 新增图片追加到末尾，可拖动排序" : "未检测到文件夹名，规划时将由视觉模型自动生成中文标题")
    : "每批图片按文件名排序 · 散图将自动总结中文项目标题";
  ui.count.textContent = items.length ? items.length + " 张图片" : "至少 2 张图片";
  ui.pairs.hidden = items.length < 2;
  ui.pairs.textContent = "全局理解全序列生成 " + Math.max(0, items.length - 1) + " 段 · 支持跨全序列参考与 3–10 秒变长节奏";
  syncSequenceStageState();
  buttons();
}

function importFiles(files, folderName = "") {
  if (project || busy || !files.length) return;
  const accepted = files.filter(item => supported.test(item.file.name))
    .sort((a,b) => sort.compare(a.name,b.name) || sort.compare(a.path,b.path));
  const total = draft.length + accepted.length;
  if (total > MAX_IMAGES) return note("最多可导入 100 张图片。");
  if (!accepted.length) return note("所选内容中没有 JPG、PNG、WebP 或 BMP 图片。");
  if (!draft.length) {
    if (folderName) {
      draftName = folderName;
      draftUserNamed = true;
    } else {
      draftName = accepted[0].name.replace(supported, "") || "图片项目";
      draftUserNamed = false;
    }
  }
  const ticket = generation;
  const addedItems = accepted.map(item => ({
    ...item,
    url: item.file.size <= 1_200_000 ? URL.createObjectURL(item.file) : "",
  }));
  draft.push(...addedItems);
  const ignored = files.length - accepted.length;
  const warnings = [];
  if (ignored) warnings.push("已跳过 " + ignored + " 个不支持的文件。");
  if (draft.length < 2) warnings.push("还需要至少一张图片。");
  note(warnings.join(" "));
  showFrames();
  const largeItems = addedItems.filter(it => !it.url);
  if (largeItems.length) {
    (async () => {
      for (const item of largeItems) {
        if (ticket !== generation || project || !draft.includes(item)) return;
        const thumbUrl = await buildDraftPreviewUrl(item.file);
        if (ticket !== generation || project || !draft.includes(item)) {
          URL.revokeObjectURL(thumbUrl);
          return;
        }
        item.url = thumbUrl;
        showFrames();
      }
    })();
  }
  if (videoOptions.length && draft.length >= 2 && ui.autostart.checked) run("render");
}

function readEntries(reader) {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function walk(entry, files, path = "") {
  if (files.length > MAX_IMAGES) return;
  if (entry.isFile) {
    if (!supported.test(entry.name)) return;
    const file = await new Promise((resolve,reject) => entry.file(resolve,reject));
    files.push({file, name:file.name, path:path + file.name});
  } else if (entry.isDirectory) {
    const reader = entry.createReader();
    for (;;) {
      const page = await readEntries(reader);
      if (!page.length || files.length > MAX_IMAGES) break;
      for (const child of page) await walk(child, files, path + entry.name + "/");
    }
  }
}

function imageItem(file) {
  return {file, name:file.name, path:file.webkitRelativePath || file.name};
}

ui["choose-materials"].addEventListener("click", () => {
  if (!project && !busy) ui["material-files"].click();
});
ui["material-files"].addEventListener("change", event => {
  const input = event.currentTarget;
  const files = Array.from(input.files, imageItem);
  input.value = "";
  importFiles(files);
});
for (const event of ["dragenter","dragover"]) ui.drop.addEventListener(event, e => {e.preventDefault(); ui.drop.classList.add("dragging");});
ui.drop.addEventListener("dragleave", e => {if (!ui.drop.contains(e.relatedTarget)) ui.drop.classList.remove("dragging");});
ui.drop.addEventListener("drop", async event => {
  event.preventDefault();
  ui.drop.classList.remove("dragging");
  const entries = [...event.dataTransfer.items].map(item => item.webkitGetAsEntry?.()).filter(Boolean);
  const fallback = [...event.dataTransfer.files];
  const ticket = generation;
  const folder = entries.some(entry => entry.isDirectory);
  try {
    const files = [];
    for (const entry of entries) await walk(entry, files);
    if (ticket !== generation) return;
    if (entries.length && !files.length) return note("所拖入的内容中没有 JPG、PNG、WebP 或 BMP 图片。");
    importFiles(entries.length ? files : fallback.map(imageItem),
      folder && entries.length === 1 ? entries[0].name : "");
  } catch (error) {
    if (ticket === generation) note(error.message);
  }
});
window.addEventListener("dragover", e => { if (e.dataTransfer?.types.includes("Files")) e.preventDefault(); });
window.addEventListener("drop", e => { if (e.dataTransfer?.types.includes("Files")) e.preventDefault(); });
ui.duration.addEventListener("input", durationLabel);
ui["duration-mode"].addEventListener("change", () => {
  durationLabel();
  if (project) patchActiveProject({duration_mode: ui["duration-mode"].value});
});
for (const button of [ui.new, ui["new-compact"]]) {
  button.addEventListener("click", () => {
    reset();
    ui.title.focus({preventScroll:true});
    window.scrollTo({top:0});
  });
}

const routeNames = {first_last:"首尾帧",reference:"参考图 Ref2VA",first:"首帧图生视频",text:"文生视频"};
const backendNames = {wangp:"WanGP",tela:"TELA"};
const phaseNames = {queued:"排队",in_progress:"生成",loading_model:"加载",encoding_text:"文本编码",inference:"推理",decoding:"解码"};
const stageNames = {
  operation:"全流程", wait_for_gpu:"等待显卡", unload_idle:"释放闲置模型",
  planning_batch:"本地 VLM 会话", story_bible:"全局故事圣经", agent_chat:"Agent 对话",
  keyframe_prompt:"关键帧提示词", keyframe_render:"关键帧定妆",
  planning:"看片规划", writer:"提示词 Writer", render:"视频生成", join:"拼接"
};

function node(tag, text, style) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (style) item.className = style;
  return item;
}
function selectedAspect() {
  return ui["aspect-options"].querySelector("input:checked");
}

function showAspects(options, selected) {
  const choices = options.map(([size, ratio]) => {
    const card = node("label", "", "aspect-option");
    const radio = node("input");
    radio.type = "radio";
    radio.name = "aspect";
    radio.value = size;
    radio.dataset.ratio = ratio;
    radio.checked = size === selected;
    const text = node("span", "", "aspect-text");
    text.append(node("strong", ratio), node("small", size.replace("x", " × ")));
    const shape = node("span", "", "aspect-shape");
    const [width, height] = size.split("x").map(Number);
    const shapeRatio = width / height;
    shape.style.width = Math.min(26, 24 * shapeRatio) + "px";
    shape.style.height = Math.min(24, 26 / shapeRatio) + "px";
    shape.setAttribute("aria-hidden", "true");
    card.append(radio, text, shape);
    return card;
  });
  ui["aspect-options"].replaceChildren(...choices);
  updateSeqSettingsSummary();
}

function showCanvas(canvas) {
  if (!videoOptions.length) return;
  const select = ui["resolution-tier"];
  const size = canvas?.join("x") || "832x480";
  const tier = videoOptions.find(item => item.options.some(([value]) => value === size));
  select.replaceChildren(...videoOptions.map(item => new Option(item.label, item.id)));
  if (!tier) select.append(new Option("原项目尺寸", "legacy"));
  select.value = tier?.id || "legacy";
  select.disabled = ui["aspect-picker"].disabled = Boolean(project);
  const divisor = canvas ? gcd(canvas[0], canvas[1]) : 1;
  showAspects(tier?.options || [[size, canvas[0] / divisor + ":" + canvas[1] / divisor]], size);
}

function gcd(width, height) {
  while (height) [width, height] = [height, width % height];
  return width;
}

ui["resolution-tier"].addEventListener("change", () => {
  const tier = videoOptions.find(item => item.id === ui["resolution-tier"].value);
  const ratio = selectedAspect()?.dataset.ratio || "16:9";
  const next = tier.options.find(item => item[1] === ratio) ||
    tier.options.find(item => item[1] === "16:9") || tier.options[0];
  showAspects(tier.options, next[0]);
});
ui["aspect-options"].addEventListener("change", updateSeqSettingsSummary);
ui["sound-enabled"].addEventListener("change", updateSeqSettingsSummary);
ui["seq-settings-btn"]?.addEventListener("click", e => {
  e.stopPropagation();
  setSeqSettingsOpen(ui["seq-settings-popover"].hidden);
});
document.addEventListener("mousedown", e => {
  if (ui["seq-settings-popover"] && !ui["seq-settings-popover"].hidden &&
      !ui["seq-settings-popover"].contains(e.target) &&
      !ui["seq-settings-btn"].contains(e.target)) {
    setSeqSettingsOpen(false);
  }
});
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && ui["seq-settings-popover"] && !ui["seq-settings-popover"].hidden) {
    setSeqSettingsOpen(false);
  }
});

async function loadVideoOptions() {
  try {
    const response = await fetch("/api/video-options");
    if (!response.ok) throw new Error("无法加载 H3 分辨率预设，请刷新页面。");
    videoOptions = await response.json();
    showCanvas(project?.canvas);
    buttons();
    if (!project && draft.length >= 2 && ui.autostart.checked) run("render");
    window.AgentUI?.onVideoOptionsLoaded?.(videoOptions);
  } catch (error) { note(error.message); }
}

function shortTime(seconds) {
  if (seconds == null) return "—";
  if (seconds < 60) return Number(seconds).toFixed(1) + " 秒";
  const minutes = Math.floor(seconds / 60);
  return minutes + " 分 " + Math.floor(seconds % 60) + " 秒";
}
function json(method, payload) {
  return {method, headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)};
}

async function patchActiveProject(payload) {
  if (!project) return;
  const id = project.id;
  try {
    const updated = await api("projects/" + id, json("PATCH", payload));
    if (project?.id === id) {
      note();
      paint(updated);
      refreshProjects();
    }
  } catch (error) {
    note(error.message);
  }
}

async function modifyShot(index, suffix, options) {
  const id = project.id;
  try {
    const changed = await api(projectPath("/clips/" + index + suffix), options);
    if (project?.id === id) {note(); paint(changed);}
  } catch (error) {note(error.message);}
}

function addSegment(clip) {
  const details = node("details", "", "segment");
  const title = node("strong", "第 " + (clip.index + 1) + " 段");
  const summary = node("summary");
  const status = node("span", "", "history-status");
  summary.append(title, status);
  const body = node("div", "", "inside");
  const description = node("span", project.images[clip.index].name + " → " + project.images[clip.index + 1].name, "muted");
  const roles = node("div", "", "shot-roles");
  const observation = node("p", "", "observation-box");
  observation.hidden = true;
  const reason = node("p", "", "muted");
  const base = node("textarea"), text = node("textarea");
  base.rows = 3;
  base.maxLength = 1000;
  base.setAttribute("aria-label", "基础提示词");
  base.addEventListener("input", () => {base.dataset.dirty = "1";});
  text.rows = 5;
  text.readOnly = true;
  text.setAttribute("aria-label", "H3 最终提示词");
  const promptLabel = node("label", "H3 最终提示词");
  const editRoute = node("select");
  editRoute.setAttribute("aria-label", "工作流");
  editRoute.replaceChildren(...Object.entries(routeNames).map(([route, label]) => new Option(label,route)));
  editRoute.addEventListener("change", () => {editRoute.dataset.dirty = "1";});
  const refs = node("input");
  refs.placeholder = "参考图编号（全序列任意帧，如 1, 4）";
  refs.setAttribute("aria-label", "参考图编号");
  refs.addEventListener("input", () => {refs.dataset.dirty = "1";});
  const secInput = node("input", "", "shot-sec-input");
  secInput.type = "number";
  secInput.min = "3";
  secInput.max = "10";
  secInput.step = "1";
  secInput.setAttribute("aria-label", "单段时长（秒）");
  secInput.addEventListener("input", () => {secInput.dataset.dirty = "1";});
  const secLabel = node("label", "时长(秒)", "shot-sec-label");
  secLabel.append(secInput);
  const start = node("input");
  start.type = "checkbox";
  start.addEventListener("change", () => {start.dataset.dirty = "1";});
  const startLabel = node("label", "Ref2VA 带当前首帧");
  startLabel.prepend(start);
  const save = miniButton("确认分镜", "保存工作流、时长和基础提示词", async () => {
    const route = editRoute.value;
    const refList = route === "reference" ? refs.value.trim().split(/[,，\s]+/).filter(Boolean).map(i => Number(i) - 1) : [];
    const hasStart = ["first_last","first"].includes(route) || (route === "reference" && start.checked);
    const chosenSec = Math.max(3, Math.min(10, Math.round(Number(secInput.value) || project.seconds || 5)));
    const plan = {
      observation: clip.plan?.observation || clip.planner_result?.observation || "",
      route, start: hasStart ? clip.index : null, end: route === "first_last" ? clip.index+1 : null,
      refs: refList, seconds: chosenSec, reason: "手动确认分镜", base_prompt: base.value, uncertain: false
    };
    await modifyShot(clip.index, "/plan", json("PUT", plan));
    delete base.dataset.dirty;
    delete editRoute.dataset.dirty;
    delete refs.dataset.dirty;
    delete start.dataset.dirty;
    delete secInput.dataset.dirty;
  });
  const form = node("div", "", "shot-edit");
  form.append(editRoute, secLabel, refs, startLabel, save);
  const actions = node("div", "", "shot-edit");
  const reroll = miniButton("重 Roll", "沿用最终提示词并换种子", () => modifyShot(clip.index,"/action",json("POST",{action:"reroll"})));
  const rerollAlt = miniButton("跨引擎重 Roll", "使用另一套视频引擎沿用同一最终提示词生成候选", () => {
    const other = (project?.video_backend || "wangp") === "tela" ? "wangp" : "tela";
    return modifyShot(clip.index,"/action",json("POST",{action:"reroll",backend:other}));
  });
  const rewrite = miniButton("重新改写", "使用当前 Writer 重新改写该段", () => modifyShot(clip.index,"/action",json("POST",{action:"rewrite"})));
  const replan = miniButton("重新规划", "重新看片和选择工作流", () => modifyShot(clip.index,"/action",json("POST",{action:"replan"})));
  actions.append(reroll, rerollAlt, rewrite, replan);
  const video = node("video");
  video.controls = true;
  video.preload = "metadata";
  video.hidden = true;
  const error = node("p"), takes = node("div", "", "takes");
  body.append(description, roles, observation, reason, node("label","基础提示词"), base, form,
              promptLabel, text, actions, error, video, takes);
  details.append(summary, body);
  ui.clips.append(details);
  const record = {
    details, title, status, roles, observation, reason, base, promptLabel, text,
    editRoute, secInput, refs, start, form, save, reroll, rerollAlt, rewrite, replan, video, error, takes
  };
  segments.set(clip.index, record);
  return record;
}

function updateShot(record, clip) {
  const plan = clip.plan || clip.planner_result;
  const locked = busyStates.has(project.status);
  const sec = clip.seconds || plan?.seconds || project.seconds || 5;
  const hasUnadopted = (clip.takes || []).some(t => t.file && t.status === "done" && t.id !== clip.selected_take);
  record.title.textContent = "第 " + (clip.index + 1) + " 段" + (plan ? " · " + routeNames[plan.route] + " · " + sec + "秒" : "") + (hasUnadopted ? " · 🆕 新候选待采用" : "");
  const obsText = plan?.observation || "";
  record.observation.hidden = !obsText;
  record.observation.textContent = obsText ? "👁 画面观察：" + obsText : "";
  record.reason.textContent = plan?.reason || "";
  if (!record.base.dataset.dirty) record.base.value = plan?.base_prompt || "";
  if (!record.editRoute.dataset.dirty) record.editRoute.value = plan?.route || "first_last";
  if (!record.refs.dataset.dirty) record.refs.value = plan?.refs?.map(i => i+1).join(", ") || "";
  if (!record.start.dataset.dirty) record.start.checked = plan?.start === clip.index;
  if (!record.secInput.dataset.dirty) record.secInput.value = String(sec);
  record.text.value = clip.prompt || "";
  const wEngine = clip.writer?.writer_engine || "";
  const wSec = clip.writer?.seconds != null ? "（耗时 " + shortTime(clip.writer.seconds) + "）" : "";
  record.promptLabel.textContent = wEngine.startsWith("native:")
    ? "本机原生 H3 最终提示词 " + wSec
    : (clip.writer ? "WanGP H3 最终提示词" : "H3 最终提示词");
  const used = [];
  if (plan?.start != null && project.images[plan.start]) used.push("首帧 · #" + (plan.start + 1) + " " + project.images[plan.start].name);
  if (plan?.end != null && project.images[plan.end]) used.push("尾帧 · #" + (plan.end + 1) + " " + project.images[plan.end].name);
  for (const i of plan?.refs || []) {
    if (project.images[i]) used.push("参考 · #" + (i + 1) + " " + project.images[i].name);
  }
  const usedIndices = new Set([plan?.start,plan?.end,...(plan?.refs || [])]);
  if (plan) for (const i of [clip.index,clip.index+1]) {
    if (!usedIndices.has(i) && project.images[i]) used.push("仅供规划 · #" + (i + 1) + " " + project.images[i].name);
  }
  record.roles.replaceChildren(...used.map(label => node("span",label)));
  record.form.hidden = !plan && clip.status !== "review";
  for (const item of [record.base,record.editRoute,record.secInput,record.refs,record.start,record.save,record.replan]) item.disabled = locked;
  record.reroll.disabled = locked || !clip.writer;
  const altEngine = (project.video_backend || "wangp") === "tela" ? "WanGP" : "TELA";
  record.rerollAlt.textContent = "用 " + altEngine + " 重 Roll";
  record.rerollAlt.disabled = locked || !clip.writer;
  record.rewrite.disabled = locked || !clip.plan;
  if (clip.status === "review") record.details.open = true;
  const versions = JSON.stringify([clip.takes,clip.selected_take,locked]);
  if (record.takes.dataset.signature !== versions) {
    record.takes.dataset.signature = versions;
    record.takes.replaceChildren();
    for (const [i,take] of (clip.takes || []).entries()) {
      const row = node("div", "", "take");
      const eng = backendNames[take.backend || project.video_backend || "wangp"] || "WanGP";
      row.append(node("span","版本 " + (i+1) + " · " + eng + " · 种子 " + take.seed + " · " + (labels[take.status] || take.status) + (clip.selected_take === take.id ? " · 已采用" : "")));
      if (take.file && clip.selected_take !== take.id) {
        const preview = node("video");
        preview.controls = true;
        preview.preload = "metadata";
        preview.src = media(take.file);
        const adopt = miniButton("✅ 采用并重合成片", "用此候选替换该段并重新拼接完整成片", () => modifyShot(clip.index,"/action",json("POST",{action:"adopt",take:take.id})));
        adopt.disabled = locked;
        row.append(adopt,preview);
      }
      const phases = Object.entries(take.observed_phase_seconds || {});
      if (phases.length) row.append(node("small","轮询耗时 · " + phases.map(([name,seconds]) => (phaseNames[name] || name) + " " + shortTime(seconds)).join(" · "),"muted"));
      if (take.prompt) {
        const metadata = node("details", "", "take-meta");
        metadata.append(node("summary","查看本次提示词和参数"));
        if (take.settings) metadata.append(node("p", [take.settings.model_type,take.settings.resolution,take.settings.video_length + " 帧",take.settings.num_inference_steps + " 步"].join(" · "), "muted"));
        const prompt = node("textarea");
        prompt.rows = 4;
        prompt.readOnly = true;
        prompt.value = take.prompt;
        prompt.setAttribute("aria-label","本次生成使用的提示词");
        metadata.append(prompt);
        row.append(metadata);
      }
      if (take.error) row.append(node("p",take.error,"muted"));
      record.takes.append(row);
    }
  }
}

function paintStoryBible(bible) {
  if (!bible) {
    ui["story-bible"].hidden = true;
    return;
  }
  ui["story-bible"].hidden = false;
  ui["bible-logline"].textContent = "剧情梗概：" + (bible.logline || "");
  ui["bible-style"].textContent = "视觉一致性设定：" + (bible.visual_style_bible || "");
  const anchors = (bible.key_anchor_frames || []).map(idx => {
    const img = project?.images?.[idx];
    return node("span", "关键锚点 #" + (idx + 1) + (img ? " · " + img.name : ""));
  });
  ui["bible-anchors"].replaceChildren(...anchors);
}

function paintTelemetry(spans) {
  const current = spans.filter(span => span.stage === "operation" && !span.finished).at(-1);
  const running = current ? Math.max(0,(Date.now()-new Date(current.started).getTime())/1000) : 0;
  const mi = value => value == null ? "—" : value.toLocaleString() + " MiB";
  ui.overview.textContent = "累计耗时 " + shortTime((project.elapsed_seconds || 0) + running) +
    " · 最近一次耗时 " + shortTime(project.last_operation_seconds);
  const list = ui.telemetry.querySelector("tbody");
  list.replaceChildren();
  for (const span of spans.slice(-150).reverse()) {
    const tr = node("tr");
    const stamp = new Date(span.started).toLocaleString("zh-CN",{hour12:false});
    const phase = (span.shot == null ? "" : "第 " + (span.shot+1) + " 段 · ") + (stageNames[span.stage] || span.stage);
    for (const value of [stamp,phase,span.finished ? shortTime(span.seconds) : "进行中",
      mi(span.baseline?.vram_mib) + " → " + mi(span.peak_vram_mib),
      mi(span.baseline?.ram_mib) + " → " + mi(span.peak_ram_mib),
      span.peak_gpu_c == null ? "—" : span.peak_gpu_c + " °C",
      span.peak_gpu_percent == null ? "—" : span.peak_gpu_percent + "%",
      span.error || (span.finished ? "完成" : "")]) tr.append(node("td",value));
    list.append(tr);
  }
  ui.telemetry.hidden = !spans.length;
}

function paint(next) {
  if (next?.project_type === "agent") {
    project = next;
    pauseRequested = Boolean(project.pause) && busyStates.has(project.status);
    stopRequested = Boolean(project.stop_requested) && busyStates.has(project.status);
    ui.title.textContent = project.name;
    ui.subtitle.textContent = "Agent 模式 · " + (project.assets?.length || 0) + " 个素材 · " + (project.clips?.length || 0) + " 个镜头 · TELA 引擎";
    window.AgentUI?.showMode?.("agent");
    window.AgentUI?.paint?.(project);
    const entry = projects.find(item => item.id === project.id);
    if (entry && (entry.status !== project.status || entry.name !== project.name)) {
      entry.status = project.status;
      entry.name = project.name;
      renderProjects();
    }
    syncHistorySelection();
    if (project.error) note(project.error);
    else if (busyStates.has(project.status)) note();
    buttons();
    return;
  }
  window.AgentUI?.showMode?.("sequence");
  const switched = project?.id !== next.id;
  const imported = project?.id === next.id && project.import_pending && !next.import_pending;
  const renamed = project?.id === next.id && project.name !== next.name;
  project = next;
  pauseRequested = Boolean(project.pause) && busyStates.has(project.status);
  stopRequested = Boolean(project.stop_requested) && busyStates.has(project.status);
  if (switched || imported || renamed) {
    ui.title.textContent = project.name + (project.auto_titled ? "" : "");
  }
  const engineTag = (project.video_backend || "wangp") === "tela"
    ? (project.tela_ref2v_hq ? "TELA (高画质)" : (project.tela_spark ? "TELA (Spark)" : "TELA"))
    : "WanGP";
  const writerTag = (project.writer_mode || "wangp") === "native" ? "原生高速 Writer" : "WanGP Writer";
  ui.subtitle.textContent = project.import_pending
    ? project.expected_images + " 张图片 · 素材导入中"
    : project.images.length + " 张图片 · " + project.clips.length + " 段分镜 · " + engineTag + " · " + writerTag;
  if (switched || imported) {
    clearDraft();
    closeRenameForm();
  setSeqSettingsOpen(false);
    ui.clips.replaceChildren();
    segments.clear();
    ui.planner.value = project.planner_model || "9b";
    ui["writer-mode"].value = project.writer_mode || "wangp";
    ui["duration-mode"].value = project.duration_mode || "fixed";
    ui["video-backend"].value = project.video_backend || "wangp";
    ui["tela-spark"].checked = Boolean(project.tela_spark);
    ui["tela-spark-row"].hidden = ui["video-backend"].value !== "tela";
    if (ui["tela-ref2v-hq"]) ui["tela-ref2v-hq"].checked = Boolean(project.tela_ref2v_hq);
    if (ui["tela-ref2v-hq-row"]) ui["tela-ref2v-hq-row"].hidden = ui["video-backend"].value !== "tela";
    showCanvas(project.canvas);
    ui["sound-enabled"].checked = project.sound_enabled !== false;
    ui["sound-enabled"].disabled = true;
    ui.duration.value = project.seconds;
    ui.style.value = project.style || "";
    autoResizeStyleInput();
    ui.duration.disabled = true;
    durationLabel();
    showFrames();
  }
  paintStoryBible(project.story_bible);
  ui["project-status"].hidden = false;
  ui.phase.textContent = project.phase;
  if (project.timeline) paintTelemetry(project.timeline);
  const done = project.clips.filter(clip => clip.status === "done").length;
  ui.finished.textContent = project.import_pending ? project.import_progress.processed + " / " + project.expected_images + " 张" : done + " / " + project.clips.length + " 段";
  ui.progress.max = project.import_pending ? project.expected_images : Math.max(1, project.clips.length);
  ui.progress.value = project.import_pending ? project.import_progress.processed : done;
  ui.progress.setAttribute("aria-label", project.import_pending ? "图片处理进度" : "分段完成进度");
  ui.final.hidden = !project.final;
  if (project.final) {
    const url = media(project.final_file || "final.mp4");
    if (ui["final-player"].getAttribute("src") !== url) ui["final-player"].src = url;
    ui.download.href = url;
  } else {
    ui["final-player"].removeAttribute("src");
  }
  const processingShot = activeShot(project);
  for (const clip of project.clips) {
    const record = segments.get(clip.index) || addSegment(clip);
    const state = clip.index === processingShot ? project.status : clip.status;
    const active = ["planning","writing","rendering"].includes(state);
    record.status.textContent = (labels[state] || state) + (clip.progress ? " · " + clip.progress : "");
    record.status.dataset.state = active ? "active" : state;
    record.details.dataset.state = active ? "active" : state;
    record.details.setAttribute("aria-busy", String(active));
    updateShot(record, clip);
    record.error.textContent = clip.error;
    record.error.hidden = !clip.error;
    const url = clip.file ? media(clip.file) : "";
    record.video.hidden = !url;
    if (url && record.video.getAttribute("src") !== url) record.video.src = url;
  }
  const entry = projects.find(item => item.id === project.id);
  if (entry && (entry.status !== project.status || entry.name !== project.name)) {
    entry.status = project.status;
    entry.name = project.name;
    renderProjects();
  }
  syncHistorySelection();
  if (project.error) note(project.error);
  else if (busyStates.has(project.status)) note();
  buttons();
}

function setHistoryOpen(open) {
  ui["history-toggle"].setAttribute("aria-expanded", String(open));
  ui["project-history"].classList.toggle("is-open", open);
}

function syncHistorySelection() {
  for (const button of ui["history-list"].querySelectorAll("button.history-project")) {
    if (button.dataset.project === project?.id) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
}

function openDeleteModal(item) {
  pendingDeleteTarget = item;
  const active = busyStates.has(item.status);
  ui["confirm-delete-message"].textContent = active
    ? "项目「" + item.name + "」当前处于「" + (labels[item.status] || item.status) + "」状态。确认后将先立即停止该任务，再彻底删除其数据库记录与全部本地素材/视频文件（不可恢复）。"
    : "确认彻底删除项目「" + item.name + "」及其所有本地图片、分段视频与成片文件？此操作不可恢复。";
  ui["confirm-delete-ok"].textContent = active ? "立即停止并删除" : "确认删除";
  ui["confirm-delete"].showModal();
}

function renderProjects() {
  const running = projects.filter(item => ["waiting","planning","writing","rendering","joining"].includes(item.status));
  const queued = projects.filter(item => item.status === "queued").sort((a,b) => (a.requested_at || a.updated).localeCompare(b.requested_at || b.updated));
  const importing = projects.filter(item => ["preparing","uploading","importing"].includes(item.status));
  ui["task-queue"].hidden = !running.length && !queued.length && !importing.length;
  ui["queue-summary"].textContent = "执行中 " + running.length + " · 排队 " + queued.length + " · 导入 " + importing.length;
  ui["queue-list"].replaceChildren(...[...running,...queued,...importing].map(item => {
    const row = node("li");
    const button = node("button", "", "history-project");
    button.type = "button";
    button.dataset.project = item.id;
    button.disabled = busy;
    button.append(node("span",item.name,"history-name"),node("span",labels[item.status] || item.status,"history-status"));
    row.append(button);
    return row;
  }));
  const query = ui["history-search"].value.trim().toLocaleLowerCase();
  const items = projects.filter(item => item.name.toLocaleLowerCase().includes(query));
  const pageCount = Math.ceil(items.length / HISTORY_PAGE_SIZE);
  historyPage = Math.min(historyPage, Math.max(1, pageCount));
  const start = (historyPage - 1) * HISTORY_PAGE_SIZE;
  const focused = document.activeElement?.dataset.project;
  const list = ui["history-list"];
  list.replaceChildren();
  for (const item of items.slice(start, start + HISTORY_PAGE_SIZE)) {
    const row = node("li", "", "history-row");
    const button = node("button", "", "history-project");
    button.type = "button";
    button.dataset.project = item.id;
    button.disabled = busy;
    const name = node("span", "", "history-name");
    if (item.project_type === "agent") name.append(node("span", "Agent", "history-badge"));
    name.append(document.createTextNode(item.name));
    name.title = item.name;
    const meta = node("span", "", "history-meta");
    const status = node("span", labels[item.status] || item.status, "history-status");
    status.dataset.state = busyStates.has(item.status) ? "active" : item.status;
    meta.append(status);
    const date = new Date(item.updated);
    if (item.updated && Number.isFinite(date.getTime())) {
      const time = node("time", projectDate.format(date));
      time.dateTime = item.updated;
      meta.append(time);
    }
    button.append(name, meta);
    const delBtn = node("button", "🗑", "history-del");
    delBtn.type = "button";
    delBtn.title = "删除项目「" + item.name + "」";
    delBtn.setAttribute("aria-label", "删除项目 " + item.name);
    delBtn.disabled = busy;
    delBtn.addEventListener("click", event => {
      event.stopPropagation();
      openDeleteModal(item);
    });
    row.append(button, delBtn);
    list.append(row);
    if (focused === item.id) button.focus({preventScroll:true});
  }
  ui["history-count"].textContent = query ? items.length + " / " + projects.length : projects.length + " 个";
  ui["history-empty"].hidden = items.length > 0;
  ui["history-empty"].textContent = query ? "没有匹配的项目。" : "新建的项目会显示在这里。";
  ui["history-pagination"].hidden = pageCount <= 1;
  ui["history-prev"].disabled = historyPage === 1;
  ui["history-next"].disabled = historyPage >= pageCount;
  const pageLabel = "第 " + historyPage + " / " + pageCount + " 页";
  if (pageCount > 1 && ui["history-page"].textContent !== pageLabel) {
    ui["history-page"].textContent = pageLabel;
  }
  syncHistorySelection();
}

function showHistoryPage(page) {
  historyPage = page;
  renderProjects();
  ui["history-list"].scrollTop = 0;
}

async function refreshProjects() {
  const request = ++historyRequest;
  try {
    const list = await api("projects");
    if (request !== historyRequest) return;
    if (historyLoaded && JSON.stringify(projects) === JSON.stringify(list)) return;
    historyLoaded = true;
    projects = list;
    renderProjects();
  } catch {
    if (request === historyRequest && !historyLoaded) {
      ui["history-empty"].textContent = "暂时无法加载项目记录，稍后自动重试。";
      ui["history-empty"].hidden = false;
    }
  }
}

async function run(mode) {
  if (busy) return;
  busy = true;
  const ticket = generation;
  beginSubmission(mode, !project);
  note();
  try {
    if (!project) {
      const form = new FormData();
      for (const item of draft) form.append("files", item.file, item.name);
      form.set("name", draftName.slice(0,100) || "图片项目");
      form.set("user_named", String(draftUserNamed));
      form.set("style", ui.style.value);
      form.set("seconds", ui.duration.value);
      form.set("duration_mode", ui["duration-mode"].value);
      form.set("resolution", selectedAspect().value);
      form.set("sound_enabled", String(ui["sound-enabled"].checked));
      form.set("mode", mode);
      form.set("preserve_order", "true");
      form.set("planner_model", ui.planner.value);
      form.set("writer_mode", ui["writer-mode"].value);
      form.set("video_backend", ui["video-backend"].value);
      form.set("tela_spark", String(ui["tela-spark"].checked));
      form.set("tela_ref2v_hq", String(Boolean(ui["tela-ref2v-hq"]?.checked)));
      await reserveProject(form, draft.length, ticket);
      const created = await createProject(form, draft.length, ticket);
      if (ticket !== generation) return;
      paint(created);
      endSubmission();
      ui["history-search"].value = "";
      showHistoryPage(1);
      refreshProjects();
      ui["project-status"].scrollIntoView({behavior:"smooth",block:"start"});
      return;
    }
    if (ticket !== generation) return;
    if (ui.style.value.trim() !== (project.style || "").trim()) {
      await patchActiveProject({style: ui.style.value});
      if (ticket !== generation) return;
    }
    const queued = await api(projectPath("/run"), {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({mode})});
    if (ticket === generation) { paint(queued); endSubmission(); }
  } catch (error) {
    if (ticket === generation) { endSubmission(error); note(error.message); refreshProjects(); }
  }
  finally {busy = false; buttons();}
}

ui["video-backend"].addEventListener("change", () => {
  const isTela = ui["video-backend"].value === "tela";
  ui["tela-spark-row"].hidden = !isTela;
  if (ui["tela-ref2v-hq-row"]) ui["tela-ref2v-hq-row"].hidden = !isTela;
  if (project) patchActiveProject({video_backend: ui["video-backend"].value});
});
ui["tela-spark"].addEventListener("change", () => {
  if (project) patchActiveProject({tela_spark: ui["tela-spark"].checked});
});
ui["tela-ref2v-hq"]?.addEventListener("change", () => {
  if (project) patchActiveProject({tela_ref2v_hq: ui["tela-ref2v-hq"].checked});
});
ui["writer-mode"].addEventListener("change", () => {
  if (project) patchActiveProject({writer_mode: ui["writer-mode"].value});
});
function autoResizeStyleInput() {
  const el = ui.style;
  if (!el) return;
  el.style.height = "auto";
  const maxH = Math.min(Math.round(window.innerHeight * 0.55), 480);
  el.style.height = Math.min(Math.max(el.scrollHeight + 2, 120), maxH) + "px";
}
ui.style.addEventListener("input", autoResizeStyleInput);
ui.style.addEventListener("change", () => {
  if (project) patchActiveProject({style: ui.style.value});
});
autoResizeStyleInput();
ui.planner.addEventListener("change", async () => {
  if (!project) return;
  try {paint(await api(projectPath("/planner"), json("PUT",{model:ui.planner.value})));}
  catch (error) {note(error.message);}
});

ui["rename-project"].addEventListener("click", () => {
  if (!project) return;
  ui["rename-input"].value = project.name;
  ui["rename-form"].hidden = false;
  ui["rename-input"].focus();
  ui["rename-input"].select();
});
ui["rename-cancel"].addEventListener("click", closeRenameForm);
ui["rename-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!project) return;
  const clean = ui["rename-input"].value.trim();
  if (!clean) return note("项目名称不能为空。");
  closeRenameForm();
  setSeqSettingsOpen(false);
  await patchActiveProject({name: clean});
});

ui["delete-project"].addEventListener("click", () => {
  if (!project) return;
  openDeleteModal(project);
});
ui["confirm-delete-cancel"].addEventListener("click", () => {
  pendingDeleteTarget = null;
  ui["confirm-delete"].close();
});
ui["confirm-delete-ok"].addEventListener("click", async () => {
  const target = pendingDeleteTarget;
  pendingDeleteTarget = null;
  ui["confirm-delete"].close();
  if (!target) return;
  try {
    if (busyStates.has(target.status)) {
      await api("projects/" + target.id + "/stop", {method:"POST"});
    }
    await api("projects/" + target.id, {method:"DELETE"});
    if (project?.id === target.id) reset();
    await refreshProjects();
    note("已删除项目「" + target.name + "」。");
  } catch (error) {
    note(error.message);
  }
});

ui.generate.addEventListener("click", () => run("render"));
ui.prompts.addEventListener("click", () => run("prompts"));
ui.pause.addEventListener("click", async () => {
  try {await api(projectPath("/pause"), {method:"POST"}); pauseRequested = true; buttons();}
  catch (error) {note(error.message);}
});
ui.stop.addEventListener("click", async () => {
  if (!project) return;
  stopRequested = true;
  buttons();
  try {
    const updated = await api(projectPath("/stop"), {method:"POST"});
    stopRequested = false;
    paint(updated);
    refreshProjects();
  } catch (error) {
    stopRequested = false;
    buttons();
    note(error.message);
  }
});

ui["history-toggle"].addEventListener("click", () => {
  setHistoryOpen(ui["history-toggle"].getAttribute("aria-expanded") !== "true");
});
ui["history-search"].addEventListener("input", () => {
  if (historyLoaded) showHistoryPage(1);
});
ui["history-prev"].addEventListener("click", () => {
  showHistoryPage(historyPage - 1);
  if (ui["history-prev"].disabled) ui["history-next"].focus({preventScroll:true});
});
ui["history-next"].addEventListener("click", () => {
  showHistoryPage(historyPage + 1);
  if (ui["history-next"].disabled) ui["history-prev"].focus({preventScroll:true});
});
async function selectProject(event) {
  if (busy) return;
  const button = event.target.closest("button.history-project[data-project]");
  if (!button) return;
  const ticket = ++generation;
  const id = button.dataset.project;
  try {
    const item = await api("projects/" + id);
    if (ticket !== generation) return;
    const narrow = ui["history-toggle"].getClientRects().length > 0;
    setHistoryOpen(false);
    note();
    paint(item);
    if (narrow) ui.title.focus({preventScroll:true});
    window.scrollTo({top:0});
  } catch (error) {
    if (ticket === generation) note(error.message);
  }
}
ui["history-list"].addEventListener("click", selectProject);
ui["queue-list"].addEventListener("click", selectProject);

async function health() {
  let state;
  try {state = await api("health");}
  catch (error) {state = {ready:false,message:error.message};}
  ready = Boolean(state.ready);
  telaReady = Boolean(state.tela_ready);
  standaloneReady = Boolean(state.standalone_ready);
  telaCaps = state.tela_capabilities || {};
  window.AgentUI?.onHealthUpdated?.(state);
  const vlm = state.vlm_models || {};
  const vlmOk = Boolean(vlm["27b_ready"] || vlm["9b_ready"]);
  ui["vlm-connection"].classList.toggle("ready", vlmOk);
  ui["vlm-connection"].lastElementChild.textContent = vlm["27b_ready"]
    ? "VLM 27B 就绪"
    : (vlm["9b_ready"] ? "VLM 9B 就绪" : "VLM 未安装");
  ui["vlm-connection"].title = "27B: " + (vlm["27b_ready"] ? "已就绪" : "未下载") + " · 9B: " + (vlm["9b_ready"] ? "已就绪" : "未下载");

  ui["tela-connection"].classList.toggle("ready", telaReady);
  ui["tela-connection"].lastElementChild.textContent = telaReady ? "TELA 已连接" : "TELA 未连接";
  ui["tela-connection"].title = telaReady
    ? ("TELA " + (state.tela_version || "") + " 就绪 (127.0.0.1:8765)")
    : (state.tela_message || "本地 TELA 服务尚未启动");

  ui.connection.classList.toggle("ready", ready);
  ui.connection.lastElementChild.textContent = ready ? "WanGP 已连接" : "WanGP 离线";
  ui.connection.title = ready
    ? "WanGP MCP 已连接（支持原版 H3 与原版 Writer）"
    : (standaloneReady ? "WanGP 未运行；使用 TELA + 原生 Writer 无需 WanGP" : (state.message || "WanGP 未连接"));

  if (!ready && !standaloneReady && !project && !ui.notice.textContent) note(state.message || "本地引擎未就绪");
  if ((ready || standaloneReady) && ui.notice.textContent.includes("未就绪") && !project) note();
  buttons();
}

async function poll() {
  if (!project || !busyStates.has(project.status)) return;
  const id = project.id;
  const ticket = generation;
  try {
    const current = await api("projects/" + id);
    if (ticket !== generation || project?.id !== id) return;
    paint(current);
    if (!busyStates.has(current.status)) refreshProjects();
  } catch (error) {
    if (ticket === generation) note(error.message);
  }
}

window.WorkbenchBridge = {
  api, json, note, media, shortTime, node, framesForSeconds, labels, stageNames, busyStates,
  refreshProjects, paint, reset, buttons, syncSequenceStageState, openLightbox: openMediaLightbox, positionPopover,
  getProject: () => project,
  setProject: p => { project = p; },
  getVideoOptions: () => videoOptions,
  getTelaCaps: () => telaCaps,
  isBusy: () => busy,
};

durationLabel();
syncSequenceStageState();
refreshProjects();
loadVideoOptions();
health();
setInterval(health, 10000);
setInterval(refreshProjects, 12000);
setInterval(poll, 2200);

"use strict";

(() => {
  const B = window.WorkbenchBridge;
  if (!B) return;

  const $ = id => document.getElementById(id);
  const aui = Object.fromEntries([
    "tab-sequence", "tab-agent", "sequence-layout", "agent-workspace",
    "agent-hero", "agent-stream", "agent-chat-log", "agent-storyboard-card",
    "agent-status-pill", "agent-board-summary", "agent-phase",
    "agent-add-shot", "agent-save-shots", "agent-gen-keyframes", "agent-rejoin", "agent-reroll-all", "agent-pause", "agent-render-all",
    "agent-progress", "agent-bible", "agent-bible-logline", "agent-bible-style",
    "agent-final", "agent-final-player", "agent-download", "agent-shots", "agent-telemetry",
    "agent-composer-wrap", "agent-mention-menu", "agent-settings-popover", "agent-settings-lock-note",
    "agent-resolution-tier", "agent-director-preset", "agent-aspect-picker", "agent-aspect-options", "agent-duration", "agent-crossfade", "agent-sound", "agent-spark", "agent-ref2v-hq",
    "agent-composer", "agent-asset-files", "agent-edit-banner", "agent-edit-label", "agent-edit-cancel", "agent-tray", "agent-tray-add", "agent-tray-items",
    "agent-clear-assets", "agent-empty-add", "agent-editor",
    "agent-settings-btn", "agent-settings-summary", "agent-at-btn", "agent-auto-render", "agent-planner", "agent-engine", "agent-submit-btn",
  ].map(k => [k, $(k)]));

  const MODE_LABELS = {
    t2v: "文生视频 T2V",
    fl2v: "首尾帧 FL2V",
    ref2v_image: "多图参考 Ref2V",
    ref2v_video: "视频参考 Ref2V",
  };
  const AUDIO_LABELS = {
    generate: "自动生成音画",
    forced: "绑定参考音轨",
    none: "静音画面",
  };
  const KIND_BADGE = {image: "图", video: "视频", audio: "音频"};
  const KIND_FULL = {image: "图片", video: "视频", audio: "音频"};
  const MENTION_TOKEN_RE = /\[\[asset:([A-Za-z0-9_-]+)\|([^\]]+)\]\]/g;
  const SEND_SVG = '<svg viewBox="0 0 18 18" width="16" height="16" fill="none" aria-hidden="true"><path d="M9 14V4.5M9 4.5L4.8 8.7M9 4.5l4.2 4.2" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const STOP_SVG = '<svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor" aria-hidden="true"><rect x="3" y="3" width="10" height="10" rx="2"/></svg>';
  const mainEl = document.querySelector(".shell > main");

  const PRESET_SHORT = {
    general: "",
    combat: "格斗快切",
    closeup: "特写互动",
  };
  let currentRef2vProfile = "fast";
  let shotLockFl2vPref = false;
  let uiMode = "sequence";
  let editableShots = [];
  let shotsDirty = false;
  let lastRenderedProjectKey = "";
  let lastShotsSig = "";
  let lastTraySig = "";
  const shotVideoCache = new Map();
  let expandedShots = new Set();
  let agentBusyOp = false;
  let isComposing = false;
  let mentionState = {open: false, trigger: null, items: [], activeIndex: 0};
  let pendingUploads = [];
  let editingTurnIndex = null;

  function stemOf(name) {
    if (!name) return "";
    const cleaned = String(name).replace(/\.[^/.]+$/, "").trim();
    return cleaned || String(name);
  }

  function hasRenderedVideo(project) {
    if (!project) return false;
    return Boolean(project.final || (project.clips || []).some(c => c.file));
  }

  function isAgentActive(project) {
    return Boolean(project && project.project_type === "agent" && B.busyStates.has(project.status));
  }

  function currentAgentAssets() {
    const p = B.getProject();
    return (p && p.project_type === "agent") ? (p.assets || []) : [];
  }

  function updateHeaderForBlankMode() {
    if (B.getProject()) return;
    const titleEl = $("title");
    const subEl = $("subtitle");
    if (!titleEl || !subEl) return;
    if (uiMode === "agent") {
      titleEl.textContent = "Agent 创作";
      subEl.textContent = "上传图片、视频或音频，输入 @ 指定素材用途，由本地 27B 规划分镜并经 TELA 合成成片。";
    } else {
      titleEl.textContent = "从图片到连续镜头";
      subEl.textContent = "全局看图理解故事，本地 27B 高速改写提示词，支持 TELA 与 WanGP 双引擎生成。";
    }
  }

  function syncMainLayoutClasses(isBlankStage = null) {
    if (!mainEl) return;
    if (uiMode === "agent") {
      const blank = isBlankStage != null
        ? Boolean(isBlankStage)
        : aui["agent-workspace"].classList.contains("is-empty");
      mainEl.classList.toggle("is-blank-stage", blank);
    } else {
      B.syncSequenceStageState?.();
    }
  }

  function showMode(mode) {
    uiMode = mode === "agent" ? "agent" : "sequence";
    aui["sequence-layout"].hidden = uiMode === "agent";
    aui["agent-workspace"].hidden = uiMode !== "agent";
    aui["tab-sequence"].classList.toggle("is-active", uiMode === "sequence");
    aui["tab-sequence"].setAttribute("aria-selected", String(uiMode === "sequence"));
    aui["tab-agent"].classList.toggle("is-active", uiMode === "agent");
    aui["tab-agent"].setAttribute("aria-selected", String(uiMode === "agent"));
    if (uiMode !== "agent") {
      closeMentionMenu();
      setSettingsPopoverOpen(false);
    }
    syncMainLayoutClasses();
    updateHeaderForBlankMode();
  }

  function selectedAgentAspect() {
    return aui["agent-aspect-options"]?.querySelector("input:checked") || null;
  }

  function selectedAgentSize() {
    return selectedAgentAspect()?.value || "832x480";
  }

  function updateSettingsSummary() {
    const size = selectedAgentSize().replace("x", "×");
    const presetKey = aui["agent-director-preset"]?.value || "general";
    const presetTag = PRESET_SHORT[presetKey] || "";
    const dur = Number(aui["agent-duration"]?.value || "0");
    const durText = dur > 0 ? (dur + "秒") : "智能时长";
    const audioText = aui["agent-sound"].checked ? "有声" : "静音";
    const parts = [size];
    if (presetTag) parts.push(presetTag);
    parts.push(durText, audioText);
    aui["agent-settings-summary"].textContent = parts.join(" · ");
  }

  function showAgentAspects(options, selected) {
    const choices = options.map(([size, ratio]) => {
      const card = B.node("label", "", "aspect-option");
      const radio = B.node("input");
      radio.type = "radio";
      radio.name = "agent-aspect";
      radio.value = size;
      radio.dataset.ratio = ratio;
      radio.checked = size === selected;
      const text = B.node("span", "", "aspect-text");
      text.append(B.node("strong", ratio), B.node("small", size.replace("x", " × ")));
      const shape = B.node("span", "", "aspect-shape");
      const [width, height] = size.split("x").map(Number);
      const shapeRatio = width / height;
      shape.style.width = Math.min(26, 24 * shapeRatio) + "px";
      shape.style.height = Math.min(24, 26 / shapeRatio) + "px";
      shape.setAttribute("aria-hidden", "true");
      card.append(radio, text, shape);
      return card;
    });
    aui["agent-aspect-options"].replaceChildren(...choices);
    updateSettingsSummary();
  }

  let lastResKey = "";

  function populateResolutions(options, selectedSize) {
    if (!options || !options.length) return;
    const size = selectedSize || "832x480";
    const key = options.length + ":" + size;
    if (key === lastResKey && aui["agent-resolution-tier"].options.length === options.length && selectedAgentSize() === size) {
      updateSettingsSummary();
      return;
    }
    lastResKey = key;
    const tier = options.find(t => t.options.some(([s]) => s === size)) || options[0];
    aui["agent-resolution-tier"].replaceChildren(...options.map(t => new Option(t.label, t.id)));
    aui["agent-resolution-tier"].value = tier.id;
    const chosen = tier.options.some(([s]) => s === size) ? size : tier.options[0][0];
    showAgentAspects(tier.options, chosen);
  }

  function setSettingsPopoverOpen(open) {
    aui["agent-settings-popover"].hidden = !open;
    aui["agent-settings-btn"].setAttribute("aria-expanded", String(open));
    if (open) B.positionPopover?.(aui["agent-settings-popover"], aui["agent-settings-btn"]);
  }

  function repositionOpenAgentPopover() {
    if (!aui["agent-settings-popover"].hidden) {
      B.positionPopover?.(aui["agent-settings-popover"], aui["agent-settings-btn"]);
    }
  }
  window.addEventListener("resize", repositionOpenAgentPopover, {passive: true});
  window.addEventListener("scroll", repositionOpenAgentPopover, {passive: true});

  async function patchAgentSettings(payload) {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    try {
      const updated = await B.api("projects/" + project.id, B.json("PATCH", payload));
      B.paint(updated);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    }
  }

  aui["agent-settings-btn"].addEventListener("click", e => {
    e.stopPropagation();
    closeMentionMenu();
    setSettingsPopoverOpen(aui["agent-settings-popover"].hidden);
  });

  aui["agent-resolution-tier"].addEventListener("change", () => {
    const opts = B.getVideoOptions();
    const tier = opts.find(t => t.id === aui["agent-resolution-tier"].value);
    if (!tier) return;
    const prevRatio = selectedAgentAspect()?.dataset.ratio || "16:9";
    const keep = tier.options.find(([, ratio]) => ratio === prevRatio)
      || tier.options.find(([, ratio]) => ratio === "16:9")
      || tier.options[0];
    lastResKey = opts.length + ":" + keep[0];
    showAgentAspects(tier.options, keep[0]);
    if (B.getProject()?.project_type === "agent") {
      patchAgentSettings({resolution: selectedAgentSize()});
    }
  });

  aui["agent-aspect-options"].addEventListener("change", () => {
    const opts = B.getVideoOptions();
    if (opts?.length) lastResKey = opts.length + ":" + selectedAgentSize();
    updateSettingsSummary();
    if (B.getProject()?.project_type === "agent") {
      patchAgentSettings({resolution: selectedAgentSize()});
    }
  });

  aui["agent-sound"].addEventListener("change", () => {
    updateSettingsSummary();
    if (B.getProject()?.project_type === "agent") {
      patchAgentSettings({sound_enabled: aui["agent-sound"].checked});
    }
  });

  function syncAgentEngineSelect() {
    if (!aui["agent-engine"]) return;
    if (currentRef2vProfile === "hq" || aui["agent-ref2v-hq"]?.checked) {
      aui["agent-engine"].value = "tela_hq";
    } else if (currentRef2vProfile === "balanced") {
      aui["agent-engine"].value = "tela_balanced";
    } else if (currentRef2vProfile === "pika") {
      aui["agent-engine"].value = "tela_pika";
    } else {
      aui["agent-engine"].value = aui["agent-spark"].checked ? "tela_spark" : "tela_std";
    }
  }

  function applyHealthCapabilities(state) {
    const caps = state?.tela_capabilities || B.getTelaCaps?.() || {};
    const eng = aui["agent-engine"];
    if (eng) {
      const optBal = eng.querySelector('option[value="tela_balanced"]');
      if (optBal) {
        const ok = Boolean(caps.anyflow2_ready || caps.pika_flex_ready);
        optBal.disabled = !ok;
        optBal.textContent = caps.anyflow2_ready
          ? "TELA H3 · 均衡动作(AnyFlow 6步)"
          : (caps.pika_flex_ready ? "TELA H3 · 均衡动作(Pika 6步)" : "TELA H3 · 均衡动作(需下载LoRA)");
      }
      const optPika = eng.querySelector('option[value="tela_pika"]');
      if (optPika) {
        const ok = Boolean(caps.pika_flex_ready);
        optPika.disabled = !ok;
        optPika.textContent = ok ? "TELA H3 · 角色一致(Pika 6步)" : "TELA H3 · Pika 6步(未下载)";
      }
    }
    if (aui["agent-gen-keyframes"]) {
      aui["agent-gen-keyframes"].title = caps.h3_image_ready
        ? "使用本地 MiniMax-H3-Image 6步模型为缺少首帧的镜头批量生成高清首帧定妆图"
        : "使用本地 H3 单帧模式为缺少首帧的镜头批量生成首帧定妆图（安装 H3-Image 后自动升级为 4MP 专用出图）";
    }
  }

  aui["agent-director-preset"]?.addEventListener("change", () => {
    const preset = aui["agent-director-preset"].value || "general";
    const patch = {director_preset: preset};
    if (preset === "combat" && aui["agent-crossfade"]) {
      aui["agent-crossfade"].value = "0";
      patch.audio_crossfade = 0;
    }
    updateSettingsSummary();
    patchAgentSettings(patch);
  });

  aui["agent-spark"].addEventListener("change", () => {
    syncAgentEngineSelect();
    patchAgentSettings({tela_spark: aui["agent-spark"].checked});
  });

  aui["agent-ref2v-hq"]?.addEventListener("change", () => {
    const hqOn = aui["agent-ref2v-hq"].checked;
    currentRef2vProfile = hqOn ? "hq" : (currentRef2vProfile === "hq" ? "fast" : currentRef2vProfile);
    syncAgentEngineSelect();
    patchAgentSettings({tela_ref2v_hq: hqOn, tela_ref2v_profile: currentRef2vProfile, tela_spark: aui["agent-spark"].checked});
  });

  aui["agent-engine"].addEventListener("change", () => {
    const val = aui["agent-engine"].value;
    let sparkOn = aui["agent-spark"].checked;
    let profile = "fast";
    if (val === "tela_spark") {
      sparkOn = true;
      profile = "fast";
    } else if (val === "tela_std") {
      sparkOn = false;
      profile = "fast";
    } else if (val === "tela_balanced") {
      sparkOn = false;
      profile = "balanced";
    } else if (val === "tela_pika") {
      sparkOn = true;
      profile = "pika";
    } else if (val === "tela_hq") {
      sparkOn = false;
      profile = "hq";
    }
    currentRef2vProfile = profile;
    aui["agent-spark"].checked = sparkOn;
    if (aui["agent-ref2v-hq"]) aui["agent-ref2v-hq"].checked = (profile === "hq");
    patchAgentSettings({tela_spark: sparkOn, tela_ref2v_hq: profile === "hq", tela_ref2v_profile: profile});
  });

  aui["agent-duration"].addEventListener("change", () => {
    updateSettingsSummary();
    patchAgentSettings({target_duration: Number(aui["agent-duration"].value || "0")});
  });

  aui["agent-auto-render"].addEventListener("change", () => {
    patchAgentSettings({auto_render: aui["agent-auto-render"].checked});
  });

  aui["agent-crossfade"].addEventListener("change", () => {
    patchAgentSettings({audio_crossfade: Number(aui["agent-crossfade"].value || "0.25")});
  });

  aui["agent-planner"].addEventListener("change", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    try {
      B.paint(await B.api("projects/" + project.id + "/planner", B.json("PUT", {model: aui["agent-planner"].value})));
    } catch (err) {
      B.note(err.message);
    }
  });

  document.addEventListener("mousedown", e => {
    if (!aui["agent-settings-popover"].hidden &&
        !aui["agent-settings-popover"].contains(e.target) &&
        !aui["agent-settings-btn"].contains(e.target)) {
      setSettingsPopoverOpen(false);
    }
    if (mentionState.open &&
        !aui["agent-mention-menu"].contains(e.target) &&
        !aui["agent-editor"].contains(e.target) &&
        !aui["agent-at-btn"].contains(e.target)) {
      closeMentionMenu();
    }
  });

  document.addEventListener("keydown", e => {
    if (e.key === "Escape") {
      if (mentionState.open) closeMentionMenu();
      if (!aui["agent-settings-popover"].hidden) setSettingsPopoverOpen(false);
    }
  });

  async function ensureAgentProject() {
    let p = B.getProject();
    if (p && p.project_type === "agent") return p;
    const payload = {
      name: "Agent 项目",
      style: "",
      resolution: selectedAgentSize(),
      sound_enabled: aui["agent-sound"].checked,
      planner_model: aui["agent-planner"].value || "27b",
      tela_spark: aui["agent-spark"].checked,
      tela_ref2v_hq: currentRef2vProfile === "hq" || Boolean(aui["agent-ref2v-hq"]?.checked),
      tela_ref2v_profile: currentRef2vProfile,
      director_preset: aui["agent-director-preset"]?.value || "general",
      audio_crossfade: Number(aui["agent-crossfade"].value || "0.25"),
      target_duration: Number(aui["agent-duration"]?.value || "0"),
      auto_render: aui["agent-auto-render"].checked,
    };
    const created = await B.api("agent/projects", B.json("POST", payload));
    B.paint(created);
    B.refreshProjects();
    return created;
  }

  /* ── Inline Mention Pill Creation & Rich Contenteditable Editor ───────── */

  function createMentionPillNode(assetOrMeta, project, prefixText = "") {
    const assets = project?.assets || [];
    const asset = assets.find(a => a.id === assetOrMeta.id) || null;
    const kind = asset?.kind || assetOrMeta.kind || "image";
    const displayName = assetOrMeta.display_name || stemOf(asset?.name || assetOrMeta.name || assetOrMeta.id);

    const pill = document.createElement("span");
    pill.className = "mention-pill";
    pill.contentEditable = "false";
    pill.setAttribute("spellcheck", "false");
    pill.dataset.assetId = assetOrMeta.id;
    pill.dataset.kind = kind;
    pill.dataset.name = displayName;

    if (asset && (kind === "image" || kind === "video") && (asset.thumbnail || asset.file)) {
      const img = document.createElement("img");
      img.className = "mention-pill-thumb";
      img.src = B.media(asset.thumbnail || asset.file);
      img.alt = "";
      pill.append(img);
    } else {
      const icon = document.createElement("span");
      icon.className = "mention-pill-icon";
      icon.textContent = kind === "audio" ? "🎵" : (kind === "video" ? "🎬" : "🖼");
      pill.append(icon);
    }

    const label = document.createElement("span");
    label.textContent = prefixText ? (prefixText + " · " + displayName) : displayName;
    pill.append(label);
    pill.title = "双击预览素材";
    pill.addEventListener("dblclick", e => {
      e.stopPropagation();
      const cur = B.getProject() || project;
      if (cur) openAgentAssetPreview(cur, assetOrMeta.id);
    });
    return pill;
  }

  function editorHasContent() {
    const ed = aui["agent-editor"];
    if (ed.querySelector(".mention-pill")) return true;
    return ed.textContent.replace(/[\u200B\u00A0]/g, "").trim().length > 0;
  }

  function syncEditorState() {
    const ed = aui["agent-editor"];
    const has = editorHasContent();
    ed.classList.toggle("is-empty", !has);
    if (!has && ed.innerHTML && ed.innerHTML !== "<br>") {
      // Clear stray empty <br> or wrapper <div> left by browser after deleting everything
      ed.replaceChildren();
    }
    syncSubmitButton();
  }

  function syncSubmitButton() {
    const project = B.getProject();
    const active = isAgentActive(project);
    const btn = aui["agent-submit-btn"];
    if (active) {
      btn.classList.add("is-stop");
      btn.innerHTML = STOP_SVG;
      btn.title = "立即停止当前任务";
      btn.setAttribute("aria-label", "立即停止当前任务");
      btn.disabled = false;
    } else {
      btn.classList.remove("is-stop");
      btn.innerHTML = SEND_SVG;
      btn.title = "发送（Enter 发送，Shift+Enter 换行）";
      btn.setAttribute("aria-label", "发送指令");
      btn.disabled = agentBusyOp || !editorHasContent();
    }
  }

  function serializeEditor() {
    const ed = aui["agent-editor"];
    const mentions = [];
    const seenIds = new Set();
    let out = "";

    function walk(node) {
      if (node.nodeType === Node.TEXT_NODE) {
        out += node.textContent.replace(/\u200B/g, "").replace(/\u00A0/g, " ");
        return;
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return;
      if (node.classList.contains("mention-pill")) {
        const assetId = node.dataset.assetId || "";
        const displayName = node.dataset.name || node.textContent.trim();
        const kind = node.dataset.kind || "image";
        if (assetId) {
          out += `[[asset:${assetId}|${displayName}]]`;
          if (!seenIds.has(assetId)) {
            seenIds.add(assetId);
            mentions.push({asset_id: assetId, display_name: displayName, kind});
          }
        }
        return;
      }
      const tag = node.tagName;
      if (tag === "BR") {
        out += "\n";
        return;
      }
      const isBlock = tag === "DIV" || tag === "P" || tag === "LI";
      if (isBlock && out.length > 0 && !out.endsWith("\n")) {
        out += "\n";
      }
      for (const child of node.childNodes) walk(child);
    }

    for (const child of ed.childNodes) walk(child);
    return {message: out.replace(/\n{3,}/g, "\n\n").trim(), mentions};
  }

  function insertTextAtCaret(text) {
    const ed = aui["agent-editor"];
    ed.focus();
    const sel = window.getSelection();
    let range;
    if (sel && sel.rangeCount > 0 && ed.contains(sel.anchorNode)) {
      range = sel.getRangeAt(0);
    } else {
      range = document.createRange();
      range.selectNodeContents(ed);
      range.collapse(false);
    }
    range.deleteContents();
    const textNode = document.createTextNode(text);
    range.insertNode(textNode);
    const next = document.createRange();
    next.setStart(textNode, textNode.length);
    next.collapse(true);
    sel.removeAllRanges();
    sel.addRange(next);
    syncEditorState();
  }

  function insertMentionPill(asset, trigger = null) {
    const ed = aui["agent-editor"];
    ed.focus();
    const sel = window.getSelection();
    let range;
    if (trigger && trigger.node && ed.contains(trigger.node)) {
      range = document.createRange();
      range.setStart(trigger.node, trigger.startOffset);
      range.setEnd(trigger.node, trigger.endOffset);
      range.deleteContents();
    } else if (sel && sel.rangeCount > 0 && ed.contains(sel.anchorNode)) {
      range = sel.getRangeAt(0);
      range.deleteContents();
    } else {
      range = document.createRange();
      range.selectNodeContents(ed);
      range.collapse(false);
    }

    const pill = createMentionPillNode(asset, B.getProject());
    const spacer = document.createTextNode(" ");
    range.insertNode(spacer);
    range.insertNode(pill);

    const after = document.createRange();
    after.setStart(spacer, spacer.length);
    after.collapse(true);
    sel.removeAllRanges();
    sel.addRange(after);

    closeMentionMenu();
    syncEditorState();
  }

  function findActiveMentionTrigger() {
    const ed = aui["agent-editor"];
    const sel = window.getSelection();
    if (!sel || sel.rangeCount === 0 || !sel.isCollapsed) return null;
    const node = sel.anchorNode;
    if (!node || !ed.contains(node) || node.nodeType !== Node.TEXT_NODE) return null;
    const offset = sel.anchorOffset;
    const before = node.textContent.slice(0, offset);
    const match = /(^|[^A-Za-z0-9._-])@([^@\s\u00A0]{0,28})$/.exec(before);
    if (!match) return null;
    const atOffset = offset - match[2].length - 1;
    return {node, startOffset: atOffset, endOffset: offset, query: match[2]};
  }

  function closeMentionMenu() {
    mentionState = {open: false, trigger: null, items: [], activeIndex: 0};
    aui["agent-mention-menu"].hidden = true;
    aui["agent-mention-menu"].replaceChildren();
  }

  function positionMentionMenu(trigger) {
    const menu = aui["agent-mention-menu"];
    const edRect = aui["agent-editor"].getBoundingClientRect();
    let caretRect = edRect;
    try {
      const r = document.createRange();
      r.setStart(trigger.node, trigger.startOffset);
      r.setEnd(trigger.node, trigger.endOffset);
      const rect = r.getBoundingClientRect();
      if (rect && (rect.width || rect.height || rect.top || rect.left)) caretRect = rect;
    } catch { /* fallback to editor rect */ }

    menu.hidden = false;
    const mw = Math.min(340, menu.offsetWidth || 260);
    const mh = menu.offsetHeight || 180;
    const vw = window.innerWidth;
    const vh = window.innerHeight;

    let left = caretRect.left;
    if (left + mw > vw - 12) left = vw - mw - 12;
    if (left < 12) left = 12;

    let top = caretRect.top - mh - 8;
    if (top < 12) {
      top = Math.min(vh - mh - 12, (caretRect.bottom || edRect.bottom) + 8);
    }
    menu.style.left = Math.round(left) + "px";
    menu.style.top = Math.round(Math.max(12, top)) + "px";
  }

  function pickMentionOption(index) {
    const item = mentionState.items[index];
    if (!item) return;
    const trigger = mentionState.trigger;
    if (item.type === "upload") {
      closeMentionMenu();
      aui["agent-asset-files"].click();
      return;
    }
    if (item.type === "asset") {
      insertMentionPill(item.asset, trigger);
    }
  }

  function renderMentionMenu() {
    const menu = aui["agent-mention-menu"];
    menu.replaceChildren();
    mentionState.items.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.role = "option";
      btn.className = "mention-option" + (idx === mentionState.activeIndex ? " is-active" : "");
      btn.setAttribute("aria-selected", String(idx === mentionState.activeIndex));
      btn.addEventListener("mousedown", e => {
        e.preventDefault();
        pickMentionOption(idx);
      });
      btn.addEventListener("mouseenter", () => {
        mentionState.activeIndex = idx;
        for (const [i, child] of [...menu.children].entries()) {
          child.classList.toggle("is-active", i === idx);
          child.setAttribute("aria-selected", String(i === idx));
        }
      });

      if (item.type === "upload") {
        const icon = B.node("span", "＋", "mention-opt-thumb");
        const txt = B.node("span", "", "mention-opt-text");
        txt.append(
          B.node("span", "上传本地素材…", "mention-opt-name"),
          B.node("span", "支持图片 / 视频 / 音频，上传后可直接 @ 引用", "mention-opt-meta")
        );
        btn.append(icon, txt);
      } else {
        const a = item.asset;
        if ((a.kind === "image" || a.kind === "video") && (a.thumbnail || a.file)) {
          const img = document.createElement("img");
          img.className = "mention-opt-thumb";
          img.src = B.media(a.thumbnail || a.file);
          img.alt = "";
          btn.append(img);
        } else {
          btn.append(B.node("span", a.kind === "audio" ? "🎵" : "🎬", "mention-opt-thumb"));
        }
        const txt = B.node("span", "", "mention-opt-text");
        const metaParts = [KIND_FULL[a.kind] || a.kind];
        if (a.width && a.height) metaParts.push(a.width + "×" + a.height);
        if (a.duration != null) metaParts.push(a.duration.toFixed(1) + "s");
        if (a.note) metaParts.push(a.note);
        txt.append(
          B.node("span", stemOf(a.name), "mention-opt-name"),
          B.node("span", metaParts.join(" · "), "mention-opt-meta")
        );
        btn.append(txt);
      }
      menu.append(btn);
    });
  }

  function checkMentionTrigger() {
    if (isComposing) return;
    const trigger = findActiveMentionTrigger();
    if (!trigger) {
      if (mentionState.open) closeMentionMenu();
      return;
    }
    const q = trigger.query.trim().toLowerCase();
    const assets = currentAgentAssets();
    const filtered = assets.filter(a => {
      if (!q) return true;
      const hay = [stemOf(a.name), a.name, a.label, KIND_FULL[a.kind] || "", a.note || ""].join(" ").toLowerCase();
      return hay.includes(q);
    });
    const items = filtered.map(asset => ({type: "asset", asset}));
    items.push({type: "upload"});
    const prevIdx = mentionState.open ? Math.min(mentionState.activeIndex, items.length - 1) : 0;
    mentionState = {open: true, trigger, items, activeIndex: Math.max(0, prevIdx)};
    renderMentionMenu();
    positionMentionMenu(trigger);
  }

  aui["agent-editor"].addEventListener("compositionstart", () => { isComposing = true; });
  aui["agent-editor"].addEventListener("compositionend", () => {
    isComposing = false;
    syncEditorState();
    checkMentionTrigger();
  });
  aui["agent-editor"].addEventListener("input", () => {
    syncEditorState();
    checkMentionTrigger();
  });
  aui["agent-editor"].addEventListener("keyup", e => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) checkMentionTrigger();
  });
  aui["agent-editor"].addEventListener("click", () => checkMentionTrigger());

  aui["agent-editor"].addEventListener("keydown", e => {
    if (isComposing || e.isComposing) return;
    if (mentionState.open) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        mentionState.activeIndex = (mentionState.activeIndex + 1) % mentionState.items.length;
        renderMentionMenu();
        aui["agent-mention-menu"].children[mentionState.activeIndex]?.scrollIntoView({block: "nearest"});
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        mentionState.activeIndex = (mentionState.activeIndex - 1 + mentionState.items.length) % mentionState.items.length;
        renderMentionMenu();
        aui["agent-mention-menu"].children[mentionState.activeIndex]?.scrollIntoView({block: "nearest"});
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        pickMentionOption(mentionState.activeIndex);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        closeMentionMenu();
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (!isAgentActive(B.getProject())) submitChat();
    }
  });

  aui["agent-editor"].addEventListener("paste", e => {
    const dt = e.clipboardData;
    if (!dt) return;
    const pastedFiles = [];
    if (dt.files && dt.files.length) {
      pastedFiles.push(...dt.files);
    } else if (dt.items) {
      for (const item of dt.items) {
        if (item.kind === "file") {
          const f = item.getAsFile();
          if (f) pastedFiles.push(f);
        }
      }
    }
    if (pastedFiles.length) {
      e.preventDefault();
      uploadFiles(pastedFiles);
      return;
    }
    const text = dt.getData("text/plain");
    e.preventDefault();
    if (text) insertTextAtCaret(text);
  });

  aui["agent-at-btn"].addEventListener("click", () => {
    setSettingsPopoverOpen(false);
    const existing = findActiveMentionTrigger();
    if (existing) {
      checkMentionTrigger();
      return;
    }
    insertTextAtCaret("@");
    checkMentionTrigger();
  });

  /* ── Integrated Attachment Tray (Direct Upload — Zero Modal) ──────────── */

  async function makeFastImageThumb(file, maxWidth = 112) {
    if (!file || !file.type?.startsWith("image/") || typeof createImageBitmap !== "function") return "";
    try {
      const bmp = await createImageBitmap(file, {resizeWidth: maxWidth, resizeQuality: "low"});
      const canvas = document.createElement("canvas");
      canvas.width = bmp.width;
      canvas.height = bmp.height;
      canvas.getContext("2d").drawImage(bmp, 0, 0);
      bmp.close();
      const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.72));
      return blob ? URL.createObjectURL(blob) : "";
    } catch {
      return "";
    }
  }

  function openAgentAssetPreview(project, assetId) {
    const assets = project?.assets || [];
    const startIdx = assets.findIndex(a => a.id === assetId);
    if (startIdx < 0) return;
    const gallery = assets.map(a => {
      const metaParts = [KIND_FULL[a.kind] || a.kind];
      if (a.width && a.height) metaParts.push(a.width + "×" + a.height);
      if (a.duration != null) metaParts.push(a.duration.toFixed(1) + "s");
      return {
        name: a.name,
        kind: a.kind || "image",
        url: B.media((a.kind === "video" || a.kind === "audio") ? (a.ref_file || a.file) : a.file),
        meta: metaParts.join(" · "),
      };
    });
    B.openLightbox?.(gallery, startIdx);
  }

  function renderAssetsTray(project) {
    const assets = project?.assets || [];
    const locked = isAgentActive(project) || agentBusyOp;
    const hasAssets = assets.length > 0 || pendingUploads.length > 0;
    aui["agent-tray"].hidden = !hasAssets;
    aui["agent-empty-add"].hidden = hasAssets;
    aui["agent-empty-add"].disabled = locked;
    aui["agent-tray-add"].disabled = locked;
    aui["agent-clear-assets"].disabled = locked || !assets.length;
    aui["agent-clear-assets"].textContent = assets.length ? ("清空素材 (" + assets.length + ")") : "清空素材";

    const traySig = JSON.stringify([project?.id || "", locked, assets, pendingUploads]);
    if (traySig === lastTraySig) return;
    lastTraySig = traySig;

    const container = aui["agent-tray-items"];
    container.replaceChildren();
    for (const asset of assets) {
      const tile = document.createElement("div");
      tile.className = "tray-tile" + (asset.kind === "audio" ? " tray-tile-audio" : "");
      tile.role = "button";
      tile.tabIndex = 0;
      tile.title = "双击预览 " + asset.name + "（在输入框键入 @ 可引用）";

      const previewThis = () => openAgentAssetPreview(project, asset.id);
      tile.addEventListener("dblclick", e => {
        e.preventDefault();
        previewThis();
      });
      tile.addEventListener("keydown", e => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          previewThis();
        }
      });

      if (asset.kind === "audio") {
        tile.append(
          document.createTextNode("🎵"),
          B.node("span", stemOf(asset.name))
        );
      } else {
        const img = document.createElement("img");
        img.src = B.media(asset.thumbnail || asset.file);
        img.alt = asset.name;
        img.loading = "lazy";
        img.decoding = "async";
        tile.append(img);
        const badgeText = asset.kind === "video" && asset.duration != null
          ? (KIND_BADGE.video + " " + asset.duration.toFixed(0) + "s")
          : (KIND_BADGE[asset.kind] || "");
        if (badgeText) tile.append(B.node("span", badgeText, "tray-tile-badge"));
      }

      const del = B.node("button", "×", "tray-tile-del");
      del.type = "button";
      del.disabled = locked;
      del.title = "移除 " + asset.name;
      del.setAttribute("aria-label", "移除 " + asset.name);
      del.addEventListener("click", async e => {
        e.stopPropagation();
        const cur = B.getProject();
        if (!cur || isAgentActive(cur) || agentBusyOp) return;
        const usedByShots = (cur.clips || []).some(c =>
          c.first_frame_asset === asset.id
          || c.last_frame_asset === asset.id
          || (c.ref_image_assets || []).includes(asset.id)
          || (c.ref_video_assets || []).includes(asset.id)
          || (c.ref_audio_assets || []).includes(asset.id)
        );
        if (usedByShots && !window.confirm("素材「" + asset.name + "」已被当前项目的分镜引用，移除后将解除对应分镜绑定，确定移除吗？")) {
          return;
        }
        try {
          const updated = await B.api("agent/projects/" + cur.id + "/assets/" + asset.id, {method: "DELETE"});
          B.paint(updated);
        } catch (err) {
          B.note(err.message);
        }
      });
      tile.append(del);
      container.append(tile);
    }

    for (const item of pendingUploads) {
      const tile = document.createElement("div");
      tile.className = "tray-tile is-uploading" + (item.isAudio ? " tray-tile-audio" : "");
      tile.title = "正在上传处理 " + item.name;
      if (item.isAudio) {
        tile.append(document.createTextNode("🎵"), B.node("span", "上传中…"));
      } else {
        if (item.previewUrl) {
          const img = document.createElement("img");
          img.src = item.previewUrl;
          img.alt = item.name;
          img.decoding = "async";
          tile.append(img);
        }
        tile.append(B.node("span", "上传中", "tray-tile-badge"));
      }
      container.append(tile);
    }
  }

  const MAX_AGENT_ASSETS = 100;
  const UPLOAD_BATCH_SIZE = 15;

  async function uploadFiles(fileList) {
    if (!fileList || !fileList.length || agentBusyOp) return;
    if (isAgentActive(B.getProject())) return;
    const files = [...fileList];
    if (files.length > 1) {
      files.sort((a, b) => (a.name || "").localeCompare(b.name || "", undefined, {numeric: true, sensitivity: "base"}));
    }
    const existingCount = (B.getProject()?.assets || []).length;
    if (existingCount + files.length > MAX_AGENT_ASSETS) {
      const remain = Math.max(0, MAX_AGENT_ASSETS - existingCount);
      B.note("单个 Agent 项目最多支持 " + MAX_AGENT_ASSETS + " 个多模态素材（当前已有 " + existingCount + " 个，最多还可添加 " + remain + " 个）。");
      return;
    }

    agentBusyOp = true;
    const stamp = Date.now();
    const uploadRecords = files.map((file, idx) => ({
      id: "up_" + idx + "_" + stamp,
      name: file.name || "pasted.png",
      isAudio: /\.(wav|mp3|flac|ogg|m4a)$/i.test(file.name || ""),
      previewUrl: "",
    }));
    pendingUploads = uploadRecords.slice();
    renderAssetsTray(B.getProject());
    syncSubmitButton();
    B.note();

    // Only pre-render client-side thumbs for the first 12 files to keep large 30-100 file drops lag-free.
    const thumbLimit = Math.min(files.length, 12);
    const thumbJob = Promise.all(files.slice(0, thumbLimit).map(async (file, idx) => {
      const recId = uploadRecords[idx].id;
      const url = await makeFastImageThumb(file, 112);
      if (!url) return;
      const target = pendingUploads.find(u => u.id === recId);
      if (target) {
        target.previewUrl = url;
        renderAssetsTray(B.getProject());
      } else {
        URL.revokeObjectURL(url);
      }
    }));

    try {
      await new Promise(resolve => requestAnimationFrame(() => resolve()));
      let project = await ensureAgentProject();
      const totalBatches = Math.ceil(files.length / UPLOAD_BATCH_SIZE);
      let uploadedCount = 0;

      for (let b = 0; b < totalBatches; b++) {
        const start = b * UPLOAD_BATCH_SIZE;
        const end = Math.min(start + UPLOAD_BATCH_SIZE, files.length);
        const batchFiles = files.slice(start, end);
        const batchIds = new Set(uploadRecords.slice(start, end).map(r => r.id));

        if (totalBatches > 1) {
          B.note("正在分批上传处理素材（第 " + (b + 1) + "/" + totalBatches + " 批，已入库 " + uploadedCount + "/" + files.length + "）…");
        }
        const form = new FormData();
        for (const file of batchFiles) form.append("files", file, file.name || "pasted.png");
        const res = await B.api("agent/projects/" + project.id + "/assets", {method: "POST", body: form});
        project = res.project;
        uploadedCount += batchFiles.length;

        const remaining = [];
        for (const u of pendingUploads) {
          if (batchIds.has(u.id)) {
            if (u.previewUrl) URL.revokeObjectURL(u.previewUrl);
          } else {
            remaining.push(u);
          }
        }
        pendingUploads = remaining;
        B.paint(project);
      }
      B.note();
      aui["agent-editor"].focus();
    } catch (err) {
      const failedUploads = pendingUploads;
      pendingUploads = [];
      failedUploads.forEach(u => { if (u.previewUrl) URL.revokeObjectURL(u.previewUrl); });
      renderAssetsTray(B.getProject());
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      renderAssetsTray(cur);
      if (cur && cur.project_type === "agent") renderShots(cur);
      syncSubmitButton();
      thumbJob.catch(() => {});
    }
  }

  aui["agent-empty-add"].addEventListener("click", () => aui["agent-asset-files"].click());
  aui["agent-tray-add"].addEventListener("click", () => aui["agent-asset-files"].click());
  aui["agent-asset-files"].addEventListener("change", event => {
    const files = [...event.currentTarget.files];
    event.currentTarget.value = "";
    uploadFiles(files);
  });

  aui["agent-clear-assets"].addEventListener("click", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent" || isAgentActive(project) || agentBusyOp) return;
    if ((project.clips || []).length > 0) {
      const ok = window.confirm("清空素材会永久删除本项目的全部 " + (project.assets?.length || 0) + " 个素材，并解除所有分镜中的参考图/首尾帧绑定，确定清空吗？");
      if (!ok) return;
    }
    try {
      const updated = await B.api("agent/projects/" + project.id + "/assets", {method: "DELETE"});
      B.paint(updated);
    } catch (err) {
      B.note(err.message);
    }
  });

  for (const ev of ["dragenter", "dragover"]) {
    aui["agent-composer"].addEventListener(ev, e => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      aui["agent-composer"].classList.add("is-dragging");
    });
  }
  aui["agent-composer"].addEventListener("dragleave", e => {
    if (!aui["agent-composer"].contains(e.relatedTarget)) {
      aui["agent-composer"].classList.remove("is-dragging");
    }
  });
  aui["agent-composer"].addEventListener("drop", e => {
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    aui["agent-composer"].classList.remove("is-dragging");
    uploadFiles([...e.dataTransfer.files]);
  });

  /* ── Dialogue Stream Rendering (with Inline Mention Pills) ────────────── */

  function renderRichMessage(container, text, mentions, project) {
    const mentionMap = new Map((mentions || []).map(m => [m.asset_id, m]));
    const labelMap = new Map((project?.assets || []).map(a => [String(a.label || "").toLowerCase(), a]));
    const source = String(text || "");
    const tokenRe = /\[\[asset:([A-Za-z0-9_-]+)\|([^\]]+)\]\]|\[?@(Picture|Video|Audio)\s+(\d+)\]?/gi;
    let last = 0;
    let m;
    while ((m = tokenRe.exec(source)) !== null) {
      if (m.index > last) {
        container.append(document.createTextNode(source.slice(last, m.index)));
      }
      if (m[1]) {
        const assetId = m[1];
        const displayName = m[2];
        const meta = mentionMap.get(assetId);
        container.append(createMentionPillNode({
          id: assetId,
          display_name: displayName,
          kind: meta?.kind || "image",
        }, project));
      } else {
        const key = "@" + m[3].toLowerCase() + " " + m[4];
        const asset = labelMap.get(key);
        if (asset) {
          container.append(createMentionPillNode(asset, project));
        } else {
          container.append(document.createTextNode(m[0]));
        }
      }
      last = m.index + m[0].length;
    }
    if (last < source.length) {
      container.append(document.createTextNode(source.slice(last)));
    }
  }

  function fillEditorWithTurn(turn, project) {
    const ed = aui["agent-editor"];
    ed.replaceChildren();
    renderRichMessage(ed, turn.text || "", turn.mentions || [], project);
    if (ed.lastChild && ed.lastChild.nodeType === Node.ELEMENT_NODE) {
      ed.append(document.createTextNode("\u200B"));
    }
    syncEditorState();
    ed.focus();
    const sel = window.getSelection();
    if (sel) {
      const range = document.createRange();
      range.selectNodeContents(ed);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
    }
    aui["agent-composer"].scrollIntoView({behavior: "smooth", block: "nearest"});
  }

  async function cloneAgentProject(project, mode, fromTurn = null) {
    if (!project || project.project_type !== "agent" || agentBusyOp) return;
    agentBusyOp = true;
    B.note();
    try {
      const payload = {mode};
      if (fromTurn !== null && fromTurn !== undefined) payload.from_turn = fromTurn;
      const res = await B.api("agent/projects/" + project.id + "/clone", B.json("POST", payload));
      const created = res.project;
      shotsDirty = false;
      editingTurnIndex = null;
      B.paint(created);
      B.refreshProjects();
      if (mode === "edit") {
        if (res.prefill) fillEditorWithTurn(res.prefill, created);
        B.note("已新建草稿项目并复制全部素材（原项目已完好保留）。可自由修改分辨率/画幅/引擎或指令后发送。");
      } else {
        B.note("已克隆为新项目（保留全部素材与分镜，原项目完好保留）。可先调整分辨率/画幅/引擎或微调镜头，确认后点击「开始生成全片」。");
      }
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      renderAssetsTray(cur);
      if (cur && cur.project_type === "agent") {
        renderChat(cur);
        renderShots(cur);
      }
      syncSubmitButton();
    }
  }

  function setEditingTurn(turnIdx) {
    editingTurnIndex = turnIdx;
    if (aui["agent-edit-banner"]) {
      aui["agent-edit-banner"].hidden = true;
    }
  }

  aui["agent-edit-cancel"]?.addEventListener("click", () => {
    setEditingTurn(null);
    aui["agent-editor"].replaceChildren();
    syncEditorState();
  });

  function renderChat(project) {
    const log = aui["agent-chat-log"];
    const turns = project?.agent_chat || [];
    const thinking = project?.status === "planning";
    const locked = isAgentActive(project) || agentBusyOp;
    const assetIds = (project?.assets || []).map(a => a.id).join(",");
    const sig = JSON.stringify([turns, thinking ? project.phase : "", assetIds, locked]);
    if (log.dataset.sig === sig) return;
    const prevCount = Number(log.dataset.turnCount || "0");
    log.dataset.sig = sig;
    log.dataset.turnCount = String(turns.length);
    log.replaceChildren();

    turns.forEach((turn, turnIdx) => {
      const bubble = B.node("div", "", "chat-bubble " + (turn.role === "user" ? "user" : "assistant"));
      const header = turn.role === "user"
        ? "你"
        : ("✦ Agent" + (turn.shot_count ? " · 已规划 " + turn.shot_count + " 个镜头" : ""));
      if (turn.role === "user") {
        const headRow = B.node("div", "", "chat-bubble-head");
        headRow.append(B.node("small", header));
        const act = B.node("div", "", "chat-bubble-actions");
        const editBtn = B.node("button", "✏️ 新建项目重编", "chat-mini-btn");
        editBtn.type = "button";
        editBtn.disabled = locked;
        editBtn.title = "保留原项目，复制全部素材并填回本轮指令到新草稿项目，可自由换分辨率/引擎重新规划";
        editBtn.addEventListener("click", () => cloneAgentProject(project, "edit", turnIdx));
        const reuseBtn = B.node("button", "↺ 填回输入", "chat-mini-btn");
        reuseBtn.type = "button";
        reuseBtn.disabled = locked;
        reuseBtn.title = "复制到当前项目下方输入框继续追问";
        reuseBtn.addEventListener("click", () => fillEditorWithTurn(turn, project));
        act.append(editBtn, reuseBtn);
        headRow.append(act);
        bubble.append(headRow);
      } else {
        bubble.append(B.node("small", header));
      }
      renderRichMessage(bubble, turn.text || "", turn.mentions || [], project);
      log.append(bubble);
    });

    if (thinking) {
      const pending = B.node("div", "", "chat-bubble assistant");
      pending.append(
        B.node("small", "✦ Agent · 正在规划"),
        document.createTextNode(project.phase || "正在理解素材与指令，编排分镜方案…")
      );
      log.append(pending);
    }

    if (turns.length > prevCount && log.lastElementChild) {
      log.lastElementChild.scrollIntoView({behavior: "smooth", block: "nearest"});
    }
  }

  /* ── Compact Embedded Storyboard Confirmation Card ────────────────────── */

  function markShotsDirty() {
    shotsDirty = true;
    lastShotsSig = "";
    const locked = isAgentActive(B.getProject()) || agentBusyOp;
    aui["agent-save-shots"].hidden = false;
    for (const btn of aui["agent-shots"].querySelectorAll(".drawer-save-btn")) {
      btn.hidden = false;
      btn.disabled = locked;
    }
    for (const btn of aui["agent-shots"].querySelectorAll(".drawer-reroll-btn")) {
      btn.textContent = "保存并重生成本镜";
      btn.disabled = locked;
    }
    for (const btn of aui["agent-shots"].querySelectorAll(".drawer-rewrite-btn")) {
      btn.textContent = "保存并重新改写提示词";
      btn.disabled = locked;
    }
    for (const btn of aui["agent-shots"].querySelectorAll(".shot-quick-reroll")) {
      btn.hidden = false;
      btn.disabled = locked;
      btn.textContent = "保存并重生成";
    }
  }

  async function saveShotsIfDirty(project) {
    if (!project || project.project_type !== "agent") return project;
    if (!shotsDirty) return project;
    const saved = await B.api("agent/projects/" + project.id + "/shots", B.json("PUT", {shots: editableShots}));
    shotsDirty = false;
    lastShotsSig = "";
    B.paint(saved);
    return saved;
  }

  async function rerollOrRegenerateShot(project, idx) {
    if (!project || project.project_type !== "agent" || agentBusyOp) return;
    agentBusyOp = true;
    B.note();
    try {
      const current = await saveShotsIfDirty(project);
      const savedShot = (current?.clips || [])[idx];
      if (!savedShot) return;
      let queued;
      if (savedShot.writer && savedShot.file) {
        queued = await B.api("projects/" + current.id + "/clips/" + idx + "/action", B.json("POST", {action: "reroll", backend: "tela"}));
      } else {
        queued = await B.api("agent/projects/" + current.id + "/render", {method: "POST"});
      }
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      if (cur && cur.project_type === "agent") renderShots(cur, true);
    }
  }

  async function rewriteShot(project, idx) {
    if (!project || project.project_type !== "agent" || agentBusyOp) return;
    agentBusyOp = true;
    B.note();
    try {
      const current = await saveShotsIfDirty(project);
      const queued = await B.api("projects/" + current.id + "/clips/" + idx + "/action", B.json("POST", {action: "rewrite"}));
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      if (cur && cur.project_type === "agent") renderShots(cur, true);
    }
  }

  async function generateShotKeyframe(project, idx, slot = "first", lockFl2v = false) {
    if (!project || project.project_type !== "agent" || agentBusyOp) return;
    agentBusyOp = true;
    B.note();
    try {
      const current = await saveShotsIfDirty(project);
      const queued = await B.api(
        "agent/projects/" + current.id + "/shots/" + idx + "/keyframe",
        B.json("POST", {slot, lock_fl2v: Boolean(lockFl2v)})
      );
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      if (cur && cur.project_type === "agent") renderShots(cur, true);
    }
  }

  async function generateBatchKeyframes(project) {
    if (!project || project.project_type !== "agent" || agentBusyOp) return;
    agentBusyOp = true;
    B.note();
    try {
      const current = await saveShotsIfDirty(project);
      const queued = await B.api(
        "agent/projects/" + current.id + "/keyframes",
        B.json("POST", {slot: "first", lock_fl2v: Boolean(shotLockFl2vPref)})
      );
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      if (cur && cur.project_type === "agent") renderShots(cur, true);
    }
  }

  async function adoptShotKeyframe(project, idx, slot, assetId) {
    if (!project || project.project_type !== "agent" || agentBusyOp) return;
    agentBusyOp = true;
    B.note();
    try {
      const current = await saveShotsIfDirty(project);
      const updated = await B.api(
        "agent/projects/" + current.id + "/shots/" + idx + "/keyframe/adopt",
        B.json("POST", {slot, asset_id: assetId})
      );
      B.paint(updated);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      if (cur && cur.project_type === "agent") renderShots(cur, true);
    }
  }

  function appendKeyframePreviewStrip(container, project, shot, idx, locked) {
    const assetsById = new Map((project?.assets || []).map(a => [a.id, a]));
    const kfc = shot.keyframe_candidates || {};
    const slots = [
      {key: "first", label: "首帧定妆", activeId: shot.first_frame_asset, list: kfc.first || []},
      {key: "last", label: "尾帧定妆", activeId: shot.last_frame_asset, list: kfc.last || []},
    ];
    const hasAny = slots.some(s => s.list.length > 0 || (s.activeId && assetsById.get(s.activeId)?.generated));
    if (!hasAny) return;

    const strip = B.node("div", "", "kf-strip");
    for (const s of slots) {
      const items = [];
      const seen = new Set();
      for (const cand of s.list) {
        const asset = assetsById.get(cand.asset_id);
        if (!asset) continue;
        seen.add(asset.id);
        items.push({asset, seed: cand.seed, engine: cand.engine});
      }
      if (s.activeId && !seen.has(s.activeId)) {
        const asset = assetsById.get(s.activeId);
        if (asset && asset.generated) items.push({asset, seed: asset.generated_meta?.seed, engine: asset.generated_meta?.engine});
      }
      if (!items.length) continue;

      const slotBox = B.node("div", "", "kf-slot");
      const head = B.node("div", "", "kf-slot-head");
      head.append(B.node("strong", "🎨 " + s.label + "（" + items.length + " 版）"));
      slotBox.append(head);

      const row = B.node("div", "", "kf-thumb-row");
      items.forEach((it, ci) => {
        const isActive = s.activeId === it.asset.id;
        const card = B.node("div", "", "kf-card" + (isActive ? " is-active" : ""));
        const img = document.createElement("img");
        img.src = B.media(it.asset.thumbnail || it.asset.file);
        img.alt = it.asset.name;
        img.title = "点击查看大图（" + it.asset.name + "）";
        img.addEventListener("click", () => openAgentAssetPreview(project, it.asset.id));
        const meta = B.node("div", "", "kf-card-meta");
        meta.append(B.node("span", isActive ? "✓ 当前" : ("#" + (ci + 1))));
        if (!isActive) {
          const useBtn = B.node("button", "采用", "kf-adopt-mini");
          useBtn.type = "button";
          useBtn.disabled = locked;
          useBtn.addEventListener("click", () => adoptShotKeyframe(project, idx, s.key, it.asset.id));
          meta.append(useBtn);
        }
        card.append(img, meta);
        row.append(card);
      });
      slotBox.append(row);
      strip.append(slotBox);
    }
    if (strip.childElementCount > 0) container.append(strip);
  }

  function appendBoundRolePills(container, shot, project) {
    const items = [];
    if (shot.start_from_video_end) items.push(["续接尾帧", shot.start_from_video_end]);
    if (shot.first_frame_asset) items.push(["首帧", shot.first_frame_asset]);
    if (shot.last_frame_asset) items.push(["尾帧", shot.last_frame_asset]);
    for (const aid of (shot.ref_image_assets || [])) items.push(["参考", aid]);
    const vidFlags = [];
    if (shot.ref_video_start != null || shot.ref_video_end != null) {
      vidFlags.push((shot.ref_video_start ?? 0) + "–" + (shot.ref_video_end ?? "尾") + "s");
    } else if (shot.ref_video_trim === "tail") {
      vidFlags.push("尾段");
    }
    if (shot.ref_video_mute) vidFlags.push("静音");
    const vidRole = vidFlags.length ? ("视频·" + vidFlags.join("/")) : "视频";
    for (const aid of (shot.ref_video_assets || [])) items.push([vidRole, aid]);
    for (const aid of (shot.ref_audio_assets || [])) items.push(["音频", aid]);
    if (!items.length && !shot.chained_frame) return;

    const line = B.node("div", "", "shot-roles-line");
    if (shot.chained_frame) {
      const thumb = document.createElement("img");
      thumb.className = "chain-thumb";
      thumb.src = B.media(shot.chained_frame);
      thumb.alt = "衔接尾帧";
      line.append(thumb);
    }
    for (const [role, aid] of items) {
      const asset = (project?.assets || []).find(a => a.id === aid);
      line.append(createMentionPillNode({
        id: aid,
        name: asset?.name || aid,
        kind: asset?.kind || "image",
      }, project, role));
    }
    container.append(line);
  }

  function buildShotCard(project, shot, idx, total, locked) {
    const card = B.node("div", "", "agent-shot-card");
    const active = ["planning", "writing", "rendering"].includes(shot.status);
    card.dataset.state = active ? "active" : (shot.status || "draft");
    const isExpanded = expandedShots.has(idx);

    // Compact summary top row
    const topRow = B.node("div", "", "shot-top-row");
    const left = B.node("div", "", "shot-top-left");
    left.append(
      B.node("strong", "#" + (idx + 1) + " " + (shot.title || ("镜头 " + (idx + 1)))),
      B.node("span", MODE_LABELS[shot.mode] || shot.mode || "T2V", "shot-mode-tag"),
      B.node("span", (shot.duration_seconds || shot.seconds || 5) + " 秒", "shot-mode-tag")
    );
    if (idx > 0 && shot.continuity === "chain_prev_last_frame") {
      left.append(B.node("span", "🔗 衔接上镜尾帧", "shot-chain-tag"));
    }
    if (shot.chain_stale) {
      left.append(B.node("span", "⚠ 上镜已更新", "chain-stale"));
    }
    const allTakes = shot.takes || [];
    const doneTakes = allTakes.filter(t => t.file && t.status === "done");
    const hasUnadoptedCandidate = doneTakes.some(t => t.id !== shot.selected_take);
    if (hasUnadoptedCandidate) {
      left.append(B.node("span", "🆕 有新候选可对比采用", "take-new-badge"));
    }
    const statusSpan = B.node(
      "span",
      (B.labels[shot.status] || shot.status || "已规划") + (shot.progress ? " · " + shot.progress : ""),
      "history-status"
    );
    statusSpan.dataset.state = active ? "active" : (shot.status || "planned");
    left.append(statusSpan);

    const btns = B.node("div", "", "agent-board-actions");
    const editBtn = B.node("button", isExpanded ? "收起微调" : "微调", "button quiet icon-btn");
    editBtn.type = "button";
    editBtn.setAttribute("aria-expanded", String(isExpanded));
    editBtn.addEventListener("click", () => {
      if (expandedShots.has(idx)) expandedShots.delete(idx);
      else expandedShots.add(idx);
      lastShotsSig = "";
      renderShots(project, true);
    });

    const needsRegen = shotsDirty || !shot.writer || !shot.file;
    const quickReroll = B.node(
      "button",
      shotsDirty ? "保存并重生成" : (needsRegen ? "重生成" : "重 Roll"),
      "button quiet icon-btn shot-quick-reroll"
    );
    quickReroll.type = "button";
    quickReroll.disabled = locked;
    quickReroll.hidden = !shotsDirty && !shot.writer && !(shot.takes && shot.takes.length);
    quickReroll.title = needsRegen
      ? "自动保存微调并重新编译提示词、重生成本镜及合成成片"
      : "保留最终提示词换新种子重新生成本镜供对比采用";
    quickReroll.addEventListener("click", () => rerollOrRegenerateShot(project, idx));

    const upBtn = B.node("button", "↑", "button quiet icon-btn");
    upBtn.type = "button";
    upBtn.disabled = locked || idx === 0;
    upBtn.title = "上移镜头";
    upBtn.addEventListener("click", () => {
      [editableShots[idx - 1], editableShots[idx]] = [editableShots[idx], editableShots[idx - 1]];
      editableShots.forEach((s, i) => { s.index = i; if (i === 0) s.continuity = "independent"; });
      markShotsDirty();
      renderShots(project, true);
    });

    const downBtn = B.node("button", "↓", "button quiet icon-btn");
    downBtn.type = "button";
    downBtn.disabled = locked || idx === total - 1;
    downBtn.title = "下移镜头";
    downBtn.addEventListener("click", () => {
      [editableShots[idx + 1], editableShots[idx]] = [editableShots[idx], editableShots[idx + 1]];
      editableShots.forEach((s, i) => { s.index = i; if (i === 0) s.continuity = "independent"; });
      markShotsDirty();
      renderShots(project, true);
    });

    const delBtn = B.node("button", "×", "button danger-ghost icon-btn");
    delBtn.type = "button";
    delBtn.disabled = locked;
    delBtn.title = "删除该镜头";
    delBtn.addEventListener("click", () => {
      editableShots.splice(idx, 1);
      editableShots.forEach((s, i) => { s.index = i; if (i === 0) s.continuity = "independent"; });
      expandedShots.clear();
      markShotsDirty();
      renderShots(project, true);
    });

    const quickKfBtn = B.node(
      "button",
      shot.first_frame_asset ? "↻ 重抽首帧" : "🎨 生成首帧",
      "button quiet icon-btn"
    );
    quickKfBtn.type = "button";
    quickKfBtn.disabled = locked;
    quickKfBtn.hidden = idx > 0 && shot.continuity === "chain_prev_last_frame";
    quickKfBtn.title = "先生成高清首帧定妆图锁定构图与人物颜值，满意后再渲染视频";
    quickKfBtn.addEventListener("click", () => generateShotKeyframe(project, idx, "first", shotLockFl2vPref));

    btns.append(quickKfBtn, editBtn, quickReroll, upBtn, downBtn, delBtn);
    topRow.append(left, btns);
    card.append(topRow);

    // Bound asset capsules & generated keyframe thumbnails
    appendBoundRolePills(card, shot, project);
    appendKeyframePreviewStrip(card, project, shot, idx, locked);

    // Concise shot description & dialogue
    if (shot.base_prompt) {
      card.append(B.node("p", shot.base_prompt, "shot-desc-text"));
    }
    if (shot.camera_note) {
      card.append(B.node("small", "🎥 " + shot.camera_note, "muted"));
    }
    if (shot.dialogue) {
      card.append(B.node("div", "💬 " + shot.dialogue, "shot-dlg-line"));
    }
    if (shot.error) {
      card.append(B.node("p", shot.error, "notice"));
    }
    if (allTakes.length > 1) {
      // Directly show side-by-side take comparison on the card so rerolled clips are immediately visible and adoptable!
      const box = B.node("div", "", "take-compare-box");
      const head = B.node("div", "", "take-compare-head");
      head.append(
        B.node("strong", "候选版本对比（共 " + allTakes.length + " 版）"),
        B.node("span", "点击「采用并重合成片」将替换本镜并自动重新拼接完整视频")
      );
      const grid = B.node("div", "", "take-compare-grid");
      allTakes.forEach((take, ti) => {
        const isSelected = shot.selected_take === take.id;
        const isNewCand = !isSelected && Boolean(take.file) && take.status === "done";
        const tCard = B.node("div", "", "take-card" + (isSelected ? " is-selected" : (isNewCand ? " is-new-candidate" : "")));
        const tHead = B.node("div", "", "take-card-head");
        const modeTag = take.settings?.tela_ref2v_profile === "hq" || take.settings?.tela_ref2v_hq
          ? "HQ 20步"
          : (take.settings?.tela_ref2v_profile === "balanced"
            ? "AnyFlow 6步"
            : (take.settings?.tela_ref2v_profile === "pika"
              ? "Pika 6步"
              : (take.settings?.tela_spark ? "Spark" : "标准")));
        const titleTxt = (isNewCand && ti === allTakes.length - 1 ? "🆕 " : "") + "版本 " + (ti + 1) + " · " + modeTag;
        tHead.append(
          B.node("strong", titleTxt),
          B.node("span", isSelected ? "✓ 当前采用" : (B.labels[take.status] || take.status), isSelected ? "shot-chain-tag" : "muted")
        );
        tCard.append(tHead);
        const resTag = take.settings?.resolution ? " · " + take.settings.resolution.replace("x", "×") : "";
        tCard.append(B.node("small", "种子 " + take.seed + resTag + (take.settings?.num_inference_steps ? " · " + take.settings.num_inference_steps + " 步" : ""), "muted"));
        if (take.file) {
          const tUrl = B.media(take.file);
          let tVid = shotVideoCache.get(tUrl);
          if (!tVid) {
            tVid = document.createElement("video");
            tVid.controls = true;
            tVid.preload = "metadata";
            tVid.src = tUrl;
            shotVideoCache.set(tUrl, tVid);
          }
          tCard.append(tVid);
          if (!isSelected && take.status === "done") {
            const adopt = B.node("button", "✅ 采用并重合成片", "button primary take-adopt-btn");
            adopt.type = "button";
            adopt.disabled = locked;
            adopt.addEventListener("click", async () => {
              try {
                const updated = await B.api("projects/" + project.id + "/clips/" + idx + "/action", B.json("POST", {action: "adopt", take: take.id}));
                B.paint(updated);
                B.refreshProjects();
              } catch (err) {
                B.note(err.message);
              }
            });
            tCard.append(adopt);
          }
        } else if (take.error) {
          tCard.append(B.node("small", take.error, "notice"));
        }
        grid.append(tCard);
      });
      box.append(head, grid);
      card.append(box);
    } else if (shot.file) {
      const url = B.media(shot.file);
      let vid = shotVideoCache.get(url);
      if (!vid) {
        vid = document.createElement("video");
        vid.controls = true;
        vid.preload = "metadata";
        vid.src = url;
        shotVideoCache.set(url, vid);
      }
      card.append(vid);
    }

    // Collapsible manual tuning drawer
    if (isExpanded) {
      const drawer = B.node("div", "", "shot-drawer");

      const controls = B.node("div", "", "agent-shot-controls");
      const titleInput = document.createElement("input");
      titleInput.disabled = locked;
      titleInput.maxLength = 60;
      titleInput.value = shot.title || ("镜头 " + (idx + 1));
      titleInput.addEventListener("input", () => { shot.title = titleInput.value; markShotsDirty(); });
      const titleLab = B.node("label", "镜头标题");
      titleLab.append(titleInput);

      const modeSel = document.createElement("select");
      modeSel.disabled = locked;
      for (const [k, v] of Object.entries(MODE_LABELS)) modeSel.append(new Option(v, k));
      modeSel.value = shot.mode || "t2v";
      modeSel.addEventListener("change", () => { shot.mode = modeSel.value; markShotsDirty(); });
      const modeLab = B.node("label", "生成模式");
      modeLab.append(modeSel);

      const secInput = document.createElement("input");
      secInput.type = "number";
      secInput.min = "3";
      secInput.max = "10";
      secInput.step = "1";
      secInput.disabled = locked;
      secInput.value = String(shot.duration_seconds || shot.seconds || 5);
      secInput.addEventListener("input", () => {
        const v = Math.max(3, Math.min(10, Number(secInput.value) || 5));
        shot.duration_seconds = shot.seconds = v;
        markShotsDirty();
      });
      const secLab = B.node("label", "时长（3–10 秒）");
      secLab.append(secInput);

      const audioSel = document.createElement("select");
      audioSel.disabled = locked;
      for (const [k, v] of Object.entries(AUDIO_LABELS)) audioSel.append(new Option(v, k));
      audioSel.value = shot.audio_mode || "generate";
      audioSel.addEventListener("change", () => { shot.audio_mode = audioSel.value; markShotsDirty(); });
      const audioLab = B.node("label", "声音模式");
      audioLab.append(audioSel);

      controls.append(titleLab, modeLab, secLab, audioLab);
      drawer.append(controls);

      if (idx > 0) {
        const chainRow = B.node("div", "", "chain-row");
        const chainLabel = document.createElement("label");
        chainLabel.className = "check";
        const chainBox = document.createElement("input");
        chainBox.type = "checkbox";
        chainBox.disabled = locked;
        chainBox.checked = shot.continuity === "chain_prev_last_frame";
        chainBox.addEventListener("change", () => {
          shot.continuity = chainBox.checked ? "chain_prev_last_frame" : "independent";
          if (chainBox.checked) {
            shot.first_frame_asset = null;
            shot.start_from_video_end = null;
          }
          markShotsDirty();
          renderShots(project, true);
        });
        chainLabel.append(chainBox, document.createTextNode("🔗 自动衔接第 " + idx + " 镜尾帧作为本镜首帧"));
        chainRow.append(chainLabel);
        drawer.append(chainRow);
      }

      const assets = project?.assets || [];
      const bindBar = B.node("div", "", "asset-bind-bar");
      bindBar.append(B.node("span", "绑定素材：", "muted"));
      if (assets.length) {
        for (const a of assets) {
          const shortName = stemOf(a.name);
          if (a.kind === "image") {
            const isStart = shot.first_frame_asset === a.id;
            const isEnd = shot.last_frame_asset === a.id;
            const isRef = (shot.ref_image_assets || []).includes(a.id);
            const roleText = isStart ? " [首帧]" : (isEnd ? " [尾帧]" : (isRef ? " [参考]" : ""));
            const btn = B.node("button", shortName + roleText, "bind-chip" + (roleText ? " is-bound" : ""));
            btn.type = "button";
            btn.disabled = locked;
            btn.title = "点击循环切换：未绑定 → 参考图 → 首帧 → 尾帧";
            btn.addEventListener("click", () => {
              const refs = new Set(shot.ref_image_assets || []);
              if (!isRef && !isStart && !isEnd) {
                refs.add(a.id);
              } else if (isRef) {
                refs.delete(a.id);
                if (shot.continuity !== "chain_prev_last_frame") {
                  shot.first_frame_asset = a.id;
                  shot.start_from_video_end = null;
                } else {
                  shot.last_frame_asset = a.id;
                }
              } else if (isStart) {
                shot.first_frame_asset = null;
                shot.last_frame_asset = a.id;
              } else {
                shot.last_frame_asset = null;
              }
              shot.ref_image_assets = [...refs];
              markShotsDirty();
              renderShots(project, true);
            });
            bindBar.append(btn);
          } else if (a.kind === "video") {
            const boundRef = (shot.ref_video_assets || []).includes(a.id);
            const boundEnd = shot.start_from_video_end === a.id;
            const vRole = boundEnd ? " [续接尾帧]" : (boundRef ? " [参考视频]" : "");
            const btn = B.node("button", "🎬 " + shortName + vRole, "bind-chip" + (vRole ? " is-bound" : ""));
            btn.type = "button";
            btn.disabled = locked;
            btn.title = "点击循环切换：未绑定 → 参考视频 → 续接尾帧(作首帧) → 未绑定";
            btn.addEventListener("click", () => {
              const list = new Set(shot.ref_video_assets || []);
              if (!boundRef && !boundEnd) {
                list.add(a.id);
              } else if (boundRef) {
                list.delete(a.id);
                if (shot.continuity !== "chain_prev_last_frame") {
                  shot.start_from_video_end = a.id;
                  shot.first_frame_asset = null;
                }
              } else {
                shot.start_from_video_end = null;
              }
              shot.ref_video_assets = [...list];
              markShotsDirty();
              renderShots(project, true);
            });
            bindBar.append(btn);
          } else if (a.kind === "audio") {
            const bound = (shot.ref_audio_assets || []).includes(a.id);
            const btn = B.node("button", "🎵 " + shortName + (bound ? " [已绑]" : ""), "bind-chip" + (bound ? " is-bound" : ""));
            btn.type = "button";
            btn.disabled = locked;
            btn.addEventListener("click", () => {
              const list = new Set(shot.ref_audio_assets || []);
              if (bound) list.delete(a.id); else list.add(a.id);
              shot.ref_audio_assets = [...list];
              markShotsDirty();
              renderShots(project, true);
            });
            bindBar.append(btn);
          }
        }
      } else {
        bindBar.append(B.node("span", "当前项目暂无素材（可点击下方输入框左侧 ＋ 上传后再绑定）", "muted"));
      }
      drawer.append(bindBar);

      if ((shot.ref_video_assets || []).length) {
        const vidOptRow = B.node("div", "", "agent-shot-controls");
        const trimSel = document.createElement("select");
        trimSel.disabled = locked;
        trimSel.append(new Option("开头片段（最多 12 秒）", "head"), new Option("末尾片段（最后 6 秒，适合续写）", "tail"));
        trimSel.value = shot.ref_video_trim === "tail" ? "tail" : "head";
        trimSel.addEventListener("change", () => {
          shot.ref_video_trim = trimSel.value;
          markShotsDirty();
          renderShots(project, true);
        });
        const trimLab = B.node("label", "参考视频截取");
        trimLab.append(trimSel);

        const startSecIn = document.createElement("input");
        startSecIn.type = "number";
        startSecIn.min = "0";
        startSecIn.step = "0.5";
        startSecIn.disabled = locked;
        startSecIn.placeholder = "如 14.0（可选）";
        startSecIn.value = shot.ref_video_start != null ? String(shot.ref_video_start) : "";
        startSecIn.addEventListener("input", () => {
          const raw = startSecIn.value.trim();
          shot.ref_video_start = raw === "" ? null : Math.max(0, Number(raw));
          markShotsDirty();
        });
        const startSecLab = B.node("label", "自定义起始秒");
        startSecLab.append(startSecIn);

        const endSecIn = document.createElement("input");
        endSecIn.type = "number";
        endSecIn.min = "0.5";
        endSecIn.step = "0.5";
        endSecIn.disabled = locked;
        endSecIn.placeholder = "如 17.0（可选）";
        endSecIn.value = shot.ref_video_end != null ? String(shot.ref_video_end) : "";
        endSecIn.addEventListener("input", () => {
          const raw = endSecIn.value.trim();
          shot.ref_video_end = raw === "" ? null : Math.max(0.5, Number(raw));
          markShotsDirty();
        });
        const endSecLab = B.node("label", "自定义结束秒");
        endSecLab.append(endSecIn);

        const muteWrap = B.node("div", "", "chain-row");
        const muteLabel = document.createElement("label");
        muteLabel.className = "check";
        const muteBox = document.createElement("input");
        muteBox.type = "checkbox";
        muteBox.disabled = locked;
        muteBox.checked = Boolean(shot.ref_video_mute);
        muteBox.addEventListener("change", () => {
          shot.ref_video_mute = muteBox.checked;
          markShotsDirty();
          renderShots(project, true);
        });
        muteLabel.append(muteBox, document.createTextNode("🔇 参考视频静音（仅参考画面/动作，防原声串台）"));
        muteWrap.append(muteLabel);
        vidOptRow.append(trimLab, startSecLab, endSecLab);
        drawer.append(vidOptRow, muteWrap);
      }

      const kfBar = B.node("div", "", "kf-drawer-bar");
      const kfFirstBtn = B.node("button", shot.first_frame_asset ? "↻ 重抽首帧定妆" : "🎨 生成首帧定妆", "button secondary icon-btn");
      kfFirstBtn.type = "button";
      kfFirstBtn.disabled = locked;
      kfFirstBtn.addEventListener("click", () => generateShotKeyframe(project, idx, "first", shotLockFl2vPref));
      const kfLastBtn = B.node("button", shot.last_frame_asset ? "↻ 重抽尾帧关键图" : "🎨 生成尾帧(首尾夹心)", "button secondary icon-btn");
      kfLastBtn.type = "button";
      kfLastBtn.disabled = locked;
      kfLastBtn.title = "基于已绑首帧和角色参考生成命中/收招尾帧，自动切为 8 步 FL2VA 首尾夹心渲染";
      kfLastBtn.addEventListener("click", () => generateShotKeyframe(project, idx, "last", true));
      const lockLab = document.createElement("label");
      lockLab.className = "check";
      const lockBox = document.createElement("input");
      lockBox.type = "checkbox";
      lockBox.disabled = locked;
      lockBox.checked = shotLockFl2vPref;
      lockBox.addEventListener("change", () => { shotLockFl2vPref = lockBox.checked; });
      lockLab.append(lockBox, document.createTextNode("定妆后改走 FL2VA 8步（纯首尾帧驱动）"));
      kfBar.append(kfFirstBtn, kfLastBtn, lockLab);
      drawer.append(kfBar);

      const baseArea = document.createElement("textarea");
      baseArea.rows = 3;
      baseArea.maxLength = 1200;
      baseArea.disabled = locked;
      baseArea.placeholder = "本镜剧情动作、光影与氛围描述…";
      baseArea.value = shot.base_prompt || "";
      baseArea.addEventListener("input", () => { shot.base_prompt = baseArea.value; markShotsDirty(); });

      const extraRow = B.node("div", "", "agent-shot-controls");
      const camIn = document.createElement("input");
      camIn.disabled = locked;
      camIn.placeholder = "运镜说明（如：低机位缓慢推近）";
      camIn.value = shot.camera_note || "";
      camIn.addEventListener("input", () => { shot.camera_note = camIn.value; markShotsDirty(); });
      const camLab = B.node("label", "运镜备注");
      camLab.append(camIn);

      const dlgIn = document.createElement("input");
      dlgIn.disabled = locked;
      dlgIn.placeholder = "可选台词，如：[Chinese] 今晚的雨真大。";
      dlgIn.value = shot.dialogue || "";
      dlgIn.addEventListener("input", () => { shot.dialogue = dlgIn.value; markShotsDirty(); });
      const dlgLab = B.node("label", "角色台词");
      dlgLab.append(dlgIn);
      extraRow.append(camLab, dlgLab);
      drawer.append(baseArea, extraRow);

      if (shot.prompt) {
        const det = document.createElement("details");
        const wSec = shot.writer?.seconds != null ? "（耗时 " + B.shortTime(shot.writer.seconds) + "）" : "";
        det.append(B.node("summary", "查看本机原生 Writer 编译的 H3 最终提示词 " + wSec));
        const ro = document.createElement("textarea");
        ro.rows = 4;
        ro.readOnly = true;
        ro.value = shot.prompt;
        det.append(ro);
        drawer.append(det);
      }

      const actions = B.node("div", "", "shot-edit");
      const drawerSaveBtn = B.node("button", "💾 保存改动", "button secondary drawer-save-btn");
      drawerSaveBtn.type = "button";
      drawerSaveBtn.hidden = !shotsDirty;
      drawerSaveBtn.disabled = locked;
      drawerSaveBtn.addEventListener("click", async () => {
        try {
          await saveShotsIfDirty(project);
        } catch (err) {
          B.note(err.message);
        }
      });
      const rerollBtn = B.node(
        "button",
        shotsDirty ? "保存并重生成本镜" : (needsRegen ? "按改动重生成本镜" : "重 Roll 本镜"),
        "drawer-reroll-btn"
      );
      rerollBtn.type = "button";
      rerollBtn.disabled = locked;
      rerollBtn.title = needsRegen
        ? "自动保存微调，重新编译本镜提示词、重生成并自动重合成片（历史版本保留可对比）"
        : "保留当前提示词，换新种子重新生成本镜供对比采用";
      rerollBtn.addEventListener("click", () => rerollOrRegenerateShot(project, idx));
      const rewriteBtn = B.node(
        "button",
        shotsDirty ? "保存并重新改写提示词" : "重新改写提示词",
        "drawer-rewrite-btn"
      );
      rewriteBtn.type = "button";
      rewriteBtn.disabled = locked;
      rewriteBtn.addEventListener("click", () => rewriteShot(project, idx));
      actions.append(drawerSaveBtn, rerollBtn, rewriteBtn);
      drawer.append(actions);

      card.append(drawer);
    }

    return card;
  }

  function renderShots(project, force = false) {
    const locked = isAgentActive(project) || agentBusyOp;
    const totalSec = editableShots.reduce((acc, s) => acc + (B.framesForSeconds(s.duration_seconds || s.seconds || 5) / 24), 0);
    aui["agent-board-summary"].textContent = editableShots.length
      ? ("共 " + editableShots.length + " 个镜头 · 预计总时长约 " + totalSec.toFixed(1) + " 秒")
      : "暂无镜头";
    aui["agent-save-shots"].hidden = !shotsDirty;
    aui["agent-save-shots"].disabled = locked;
    aui["agent-add-shot"].disabled = locked || editableShots.length >= 16;
    const anyRendered = editableShots.some(s => Boolean(s.file));
    const allRendered = editableShots.length > 0 && editableShots.every(s => Boolean(s.file) && !s.chain_stale);
    const needRender = editableShots.some(s => !s.file || s.chain_stale || s.pending_take);
    const missingKf = editableShots.some(s =>
      !s.first_frame_asset && !s.start_from_video_end && s.continuity !== "chain_prev_last_frame"
    );
    if (aui["agent-gen-keyframes"]) {
      aui["agent-gen-keyframes"].hidden = !editableShots.length || !missingKf;
      aui["agent-gen-keyframes"].disabled = locked;
    }
    if (aui["agent-rejoin"]) {
      aui["agent-rejoin"].hidden = !allRendered || shotsDirty;
      aui["agent-rejoin"].disabled = locked;
    }
    if (aui["agent-reroll-all"]) {
      aui["agent-reroll-all"].hidden = !anyRendered;
      aui["agent-reroll-all"].disabled = locked;
    }
    aui["agent-render-all"].hidden = allRendered && !shotsDirty;
    aui["agent-render-all"].disabled = locked || !editableShots.length;
    aui["agent-render-all"].textContent = (anyRendered && needRender) ? "🎬 补全未生成镜头" : "🎬 开始生成全片";

    const assetIds = (project?.assets || []).map(a => a.id);
    const sig = JSON.stringify([locked, shotsDirty, [...expandedShots], assetIds, editableShots]);
    if (!force && sig === lastShotsSig) return;
    lastShotsSig = sig;

    const container = aui["agent-shots"];
    const total = editableShots.length;
    for (let idx = 0; idx < total; idx++) {
      const shot = editableShots[idx];
      const shotSig = JSON.stringify([
        project?.id || "", locked, shotsDirty, expandedShots.has(idx), total, assetIds, shot,
      ]);
      const existing = container.children[idx];
      if (!force && existing && existing.dataset.shotSig === shotSig) {
        continue;
      }
      const playingVids = [];
      const urlsToCheck = [];
      if (shot.file) urlsToCheck.push(B.media(shot.file));
      for (const t of (shot.takes || [])) {
        if (t.file) urlsToCheck.push(B.media(t.file));
      }
      for (const u of urlsToCheck) {
        const v = shotVideoCache.get(u);
        if (v && !v.paused && !v.ended) playingVids.push(v);
      }
      const card = buildShotCard(project, shot, idx, total, locked);
      card.dataset.shotSig = shotSig;
      if (existing) existing.replaceWith(card);
      else container.append(card);
      for (const v of playingVids) v.play().catch(() => {});
    }
    while (container.children.length > total) {
      container.lastElementChild.remove();
    }
  }

  function paintAgentTelemetry(spans) {
    const tbody = aui["agent-telemetry"].querySelector("tbody");
    tbody.replaceChildren();
    const mi = v => v == null ? "—" : v.toLocaleString() + " MiB";
    for (const span of (spans || []).slice(-120).reverse()) {
      const tr = B.node("tr");
      const stamp = new Date(span.started).toLocaleString("zh-CN", {hour12: false});
      const phase = (span.shot == null ? "" : "第 " + (span.shot + 1) + " 镜 · ") + (B.stageNames[span.stage] || span.stage);
      for (const val of [
        stamp, phase, span.finished ? B.shortTime(span.seconds) : "进行中",
        mi(span.baseline?.vram_mib) + " → " + mi(span.peak_vram_mib),
        mi(span.baseline?.ram_mib) + " → " + mi(span.peak_ram_mib),
        span.peak_gpu_c == null ? "—" : span.peak_gpu_c + " °C",
        span.peak_gpu_percent == null ? "—" : span.peak_gpu_percent + "%",
        span.error || (span.finished ? "完成" : ""),
      ]) tr.append(B.node("td", val));
      tbody.append(tr);
    }
    aui["agent-telemetry"].hidden = !(spans && spans.length);
  }

  function paint(project) {
    const active = isAgentActive(project);
    const switchedProject = lastRenderedProjectKey.split(":")[0] !== project.id;
    const key = project.id + ":" + project.updated + ":" + project.status;
    if (switchedProject) {
      expandedShots.clear();
      setEditingTurn(null);
      lastShotsSig = "";
      lastTraySig = "";
      shotVideoCache.clear();
    }
    if (!shotsDirty || switchedProject) {
      editableShots = JSON.parse(JSON.stringify(project.clips || []));
      shotsDirty = false;
    }
    lastRenderedProjectKey = key;

    const hasTurns = (project.agent_chat || []).length > 0;
    const hasShots = editableShots.length > 0;
    const isEmptyStage = !hasTurns && !hasShots && !project.final;
    aui["agent-workspace"].classList.toggle("is-empty", isEmptyStage);
    aui["agent-hero"].hidden = !isEmptyStage;
    aui["agent-stream"].hidden = isEmptyStage;
    aui["agent-storyboard-card"].hidden = !hasShots && !project.final;
    syncMainLayoutClasses(isEmptyStage);

    aui["agent-phase"].textContent = project.phase || "";
    aui["agent-status-pill"].textContent = B.labels[project.status] || project.status;
    aui["agent-status-pill"].dataset.state = active ? "active" : project.status;
    aui["agent-pause"].hidden = !active;

    // Popover settings sync (Agent assets are full-res, so resolution/aspect/sound stay editable whenever idle!)
    const hasRendered = hasRenderedVideo(project);
    aui["agent-planner"].value = project.planner_model || "27b";
    aui["agent-planner"].disabled = active;
    aui["agent-spark"].checked = Boolean(project.tela_spark);
    aui["agent-spark"].disabled = active;
    currentRef2vProfile = project.tela_ref2v_profile || (project.tela_ref2v_hq ? "hq" : "fast");
    if (aui["agent-ref2v-hq"]) {
      aui["agent-ref2v-hq"].checked = currentRef2vProfile === "hq" || Boolean(project.tela_ref2v_hq);
      aui["agent-ref2v-hq"].disabled = active;
    }
    if (aui["agent-director-preset"]) {
      aui["agent-director-preset"].value = project.director_preset || "general";
      aui["agent-director-preset"].disabled = active;
    }
    syncAgentEngineSelect();
    applyHealthCapabilities();
    aui["agent-engine"].disabled = active;
    aui["agent-crossfade"].value = String(project.audio_crossfade ?? 0.25);
    aui["agent-crossfade"].disabled = active;
    aui["agent-duration"].value = String(project.target_duration ?? 0);
    aui["agent-duration"].disabled = active;
    aui["agent-auto-render"].checked = project.auto_render !== false;
    aui["agent-auto-render"].disabled = active;
    aui["agent-sound"].checked = project.sound_enabled !== false;
    aui["agent-sound"].disabled = active;
    aui["agent-settings-lock-note"].hidden = !hasRendered;
    if (project.canvas) {
      populateResolutions(B.getVideoOptions(), project.canvas.join("x"));
    }
    aui["agent-resolution-tier"].disabled = aui["agent-aspect-picker"].disabled = active;
    updateSettingsSummary();

    const done = (project.clips || []).filter(c => c.status === "done").length;
    aui["agent-progress"].hidden = !(project.clips && project.clips.length && (active || done > 0));
    aui["agent-progress"].max = Math.max(1, (project.clips || []).length);
    aui["agent-progress"].value = done;

    if (project.story_bible) {
      aui["agent-bible"].hidden = false;
      aui["agent-bible-logline"].textContent = "剧情梗概：" + (project.story_bible.logline || "");
      aui["agent-bible-style"].textContent = "视觉一致性设定：" + (project.story_bible.visual_style_bible || "");
    } else {
      aui["agent-bible"].hidden = true;
    }

    aui["agent-final"].hidden = !project.final;
    if (project.final) {
      const url = B.media(project.final_file || "final.mp4");
      if (aui["agent-final-player"].getAttribute("src") !== url) aui["agent-final-player"].src = url;
      aui["agent-download"].href = url;
    } else {
      aui["agent-final-player"].removeAttribute("src");
    }

    renderAssetsTray(project);
    renderChat(project);
    renderShots(project);
    if (project.timeline) paintAgentTelemetry(project.timeline);
    syncEditorState();
  }

  function reset() {
    editableShots = [];
    shotsDirty = false;
    lastRenderedProjectKey = "";
    lastShotsSig = "";
    lastTraySig = "";
    lastResKey = "";
    shotVideoCache.clear();
    expandedShots.clear();
    closeMentionMenu();
    setSettingsPopoverOpen(false);

    aui["agent-workspace"].classList.add("is-empty");
    syncMainLayoutClasses(true);
    aui["agent-hero"].hidden = false;
    aui["agent-stream"].hidden = true;
    aui["agent-storyboard-card"].hidden = true;
    aui["agent-tray"].hidden = true;
    aui["agent-empty-add"].hidden = false;
    aui["agent-empty-add"].disabled = false;
    aui["agent-tray-items"].replaceChildren();
    aui["agent-chat-log"].replaceChildren();
    aui["agent-chat-log"].dataset.sig = "";
    aui["agent-chat-log"].dataset.turnCount = "0";
    aui["agent-editor"].replaceChildren();
    aui["agent-shots"].replaceChildren();
    aui["agent-bible"].hidden = true;
    aui["agent-final"].hidden = true;
    aui["agent-final-player"].removeAttribute("src");
    aui["agent-progress"].hidden = true;
    aui["agent-telemetry"].hidden = true;
    aui["agent-pause"].hidden = true;
    aui["agent-settings-lock-note"].hidden = true;
    aui["agent-save-shots"].hidden = true;
    if (aui["agent-gen-keyframes"]) aui["agent-gen-keyframes"].hidden = true;
    if (aui["agent-rejoin"]) aui["agent-rejoin"].hidden = true;
    if (aui["agent-reroll-all"]) aui["agent-reroll-all"].hidden = true;
    aui["agent-render-all"].hidden = false;
    aui["agent-render-all"].disabled = true;
    aui["agent-render-all"].textContent = "🎬 开始生成全片";
    setEditingTurn(null);

    aui["agent-resolution-tier"].disabled = aui["agent-aspect-picker"].disabled = false;
    aui["agent-sound"].disabled = aui["agent-crossfade"].disabled = aui["agent-duration"].disabled = aui["agent-auto-render"].disabled = false;
    aui["agent-planner"].disabled = aui["agent-spark"].disabled = aui["agent-engine"].disabled = false;
    currentRef2vProfile = "fast";
    if (aui["agent-ref2v-hq"]) {
      aui["agent-ref2v-hq"].disabled = false;
      aui["agent-ref2v-hq"].checked = false;
    }
    if (aui["agent-director-preset"]) {
      aui["agent-director-preset"].disabled = false;
      aui["agent-director-preset"].value = "general";
    }
    aui["agent-sound"].checked = true;
    aui["agent-spark"].checked = true;
    aui["agent-engine"].value = "tela_spark";
    applyHealthCapabilities();
    aui["agent-duration"].value = "0";
    aui["agent-auto-render"].checked = true;
    aui["agent-crossfade"].value = "0.25";
    aui["agent-planner"].value = "27b";
    populateResolutions(B.getVideoOptions(), "832x480");
    syncEditorState();
    updateHeaderForBlankMode();
  }

  /* ── Mode Tabs & Actions ──────────────────────────────────────────────── */

  aui["tab-sequence"].addEventListener("click", () => {
    if (B.isBusy()) return;
    const cur = B.getProject();
    if (cur && cur.project_type === "agent") B.reset();
    showMode("sequence");
  });

  aui["tab-agent"].addEventListener("click", () => {
    if (B.isBusy()) return;
    const cur = B.getProject();
    if (cur && cur.project_type !== "agent") B.reset();
    showMode("agent");
    setTimeout(() => aui["agent-editor"].focus(), 0);
  });

  async function submitChat() {
    const {message, mentions} = serializeEditor();
    if (!message || agentBusyOp) return;
    closeMentionMenu();
    setSettingsPopoverOpen(false);
    agentBusyOp = true;
    syncSubmitButton();
    B.note();
    try {
      const project = await ensureAgentProject();
      if (shotsDirty && editingTurnIndex === null) {
        await B.api("agent/projects/" + project.id + "/shots", B.json("PUT", {shots: editableShots}));
        shotsDirty = false;
      } else if (editingTurnIndex !== null) {
        shotsDirty = false;
      }
      const payload = {
        message,
        mentions,
        auto_render: aui["agent-auto-render"].checked,
        resolution: selectedAgentSize(),
        sound_enabled: aui["agent-sound"].checked,
      };
      if (editingTurnIndex !== null) payload.replace_from_turn = editingTurnIndex;
      const queued = await B.api(
        "agent/projects/" + project.id + "/chat",
        B.json("POST", payload)
      );
      setEditingTurn(null);
      aui["agent-editor"].replaceChildren();
      syncEditorState();
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    } finally {
      agentBusyOp = false;
      const cur = B.getProject();
      renderAssetsTray(cur);
      if (cur && cur.project_type === "agent") {
        renderChat(cur);
        renderShots(cur);
      }
      syncSubmitButton();
    }
  }

  async function stopAgent() {
    const project = B.getProject();
    if (!project) return;
    try {
      const updated = await B.api("projects/" + project.id + "/stop", {method: "POST"});
      B.paint(updated);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    }
  }

  aui["agent-submit-btn"].addEventListener("click", () => {
    if (isAgentActive(B.getProject())) stopAgent();
    else submitChat();
  });

  aui["agent-pause"].addEventListener("click", async () => {
    const project = B.getProject();
    if (!project) return;
    try {
      await B.api("projects/" + project.id + "/pause", {method: "POST"});
    } catch (err) {
      B.note(err.message);
    }
  });

  aui["agent-add-shot"].addEventListener("click", async () => {
    const project = await ensureAgentProject();
    const newIdx = editableShots.length;
    editableShots.push({
      index: newIdx,
      title: "镜头 " + (newIdx + 1),
      mode: "t2v",
      duration_seconds: 5,
      seconds: 5,
      continuity: newIdx > 0 ? "chain_prev_last_frame" : "independent",
      first_frame_asset: null,
      last_frame_asset: null,
      ref_image_assets: [],
      ref_video_assets: [],
      ref_audio_assets: [],
      audio_mode: project.sound_enabled === false ? "none" : "generate",
      dialogue: "",
      base_prompt: "",
      camera_note: "",
      status: "draft",
    });
    expandedShots.add(newIdx);
    markShotsDirty();
    renderShots(project, true);
  });

  aui["agent-save-shots"].addEventListener("click", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    try {
      const saved = await B.api("agent/projects/" + project.id + "/shots", B.json("PUT", {shots: editableShots}));
      shotsDirty = false;
      lastShotsSig = "";
      B.paint(saved);
    } catch (err) {
      B.note(err.message);
    }
  });

  aui["agent-gen-keyframes"]?.addEventListener("click", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    await generateBatchKeyframes(project);
  });

  aui["agent-rejoin"]?.addEventListener("click", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    try {
      const queued = await B.api("agent/projects/" + project.id + "/join", {method: "POST"});
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    }
  });

  aui["agent-reroll-all"]?.addEventListener("click", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    await cloneAgentProject(project, "reroll");
  });

  aui["agent-render-all"].addEventListener("click", async () => {
    const project = B.getProject();
    if (!project || project.project_type !== "agent") return;
    try {
      if (shotsDirty) {
        await B.api("agent/projects/" + project.id + "/shots", B.json("PUT", {shots: editableShots}));
        shotsDirty = false;
      }
      const queued = await B.api("agent/projects/" + project.id + "/render", {method: "POST"});
      B.paint(queued);
      B.refreshProjects();
    } catch (err) {
      B.note(err.message);
    }
  });

  syncEditorState();
  updateSettingsSummary();

  window.AgentUI = {
    showMode,
    paint,
    reset,
    onHealthUpdated: applyHealthCapabilities,
    onVideoOptionsLoaded: opts => populateResolutions(opts, B.getProject()?.canvas?.join("x") || "832x480"),
  };
})();

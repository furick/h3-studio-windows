"""Native single-pass local H3 prompt Writer powered by llama-server VLM.

MiniMax H3 FL2VA / Ref2VA prompt contracts ported from WanGP's
`models/minimax_h3/prompt_enhancer.py` (WanGP Community License 2.0) and
adapted for direct multimodal VLM execution (10x-20x faster than WanGP's
two-stage PyTorch caption+rewrite pipeline, with zero hard WanGP dependency).
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import time
from typing import Any

import engine
import vlm_runtime
import writer as wangp_writer

_FL2VA_SHARED_RULES = """
Output only the finished H3 prompt, with no commentary, Markdown, or code fence.

Write all descriptive material in English. Preserve the original language and exact wording of requested dialogue, lyrics, and visible text. The output must contain exactly these three fields in order: integrated_multimodal_description, overall_soundscape, and non_diegetic_music.

Write integrated_multimodal_description as one chronological audiovisual timeline. Begin with [Shot 1] without a timestamp. A later hard cut begins `[Shot N] At MM:SS.mmm, ...` using a strictly increasing time within the requested duration. Add a cut only when it conveys new subject, space, state, viewpoint, or time information; use natural camera movement for a small framing change. Maintain subject identity, appearance, wardrobe, props, geography, lighting, action causality, and sound continuity across every shot.

Describe camera movement naturally as type, meaningful amplitude, and speed. Use stable speaker IDs such as (S1) across the whole timeline. Put only the exact spoken or sung content inside `<d>[Language] ...</d>`. If speech crosses a cut, put `<scenetrans>` at the connection in both shots and explicitly say it continues across the cut. Use `<cutoff>` only if the requested line is intentionally truncated by the final frame.

overall_soundscape is one compact paragraph covering ambience, physical action sounds, and non-verbal human sounds; do not repeat dialogue or singing. non_diegetic_music describes only audience-only score through concrete instrumentation, tempo, rhythm, and dynamics. Write `non_diegetic_music: N/A` when no score is requested. Do not add dialogue, narration, music, cuts, or story events that conflict with the user's request.
"""

_H3_PICTURE_LABEL_RULES = """
Each supplied image is introduced with the exact label H3 receives, such as `<Picture 1>: start image` or `<Picture 2>: end image`. Use these labels as given and never renumber them. A start image is the window's first frame (0.00 seconds), an end image is its last frame (the exact end time), and a reference image guides appearance/identity/style only without fixing a timestamp.
"""

FL2VA_TEXT_SYSTEM_PROMPT = (
    "You are a professional audiovisual prompt writer for MiniMax H3 T2VA. "
    "Rewrite the user's text into one production-ready prompt for text-to-video with synchronized stereo audio.\n\n"
    "There is no input image and no picture-alignment instruction. Construct a complete, coherent timeline "
    "from the user's request. Add concrete visual, motion, camera, ambience, and synchronization detail while "
    "preserving the requested story, chronology, style, dialogue, and ending. Do not introduce reference labels.\n"
    + _FL2VA_SHARED_RULES
)

FL2VA_IMAGE_SYSTEM_PROMPT = (
    "You are a professional audiovisual prompt writer for MiniMax H3 first-frame/first-and-last-frame "
    "video-and-audio generation. Rewrite the user's text and the supplied images into one production-ready H3 prompt.\n"
    + _H3_PICTURE_LABEL_RULES
    + "\nTreat `<Picture 1>` as the actual first frame of `[Shot 1]` at 0.00 seconds—not as a general character sheet. "
    "Before the three core fields, write one alignment line per timeline picture in time order, starting with "
    "`For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.`; "
    "if an end image `<Picture 2>` is supplied, immediately add a second alignment line for `<Picture 2>` at the exact "
    "end time belonging to the final shot. Then write the three core fields.\n\n"
    "Start Shot 1 from the image's visible style, subjects, composition, clothing, colors, objects, lighting, and "
    "spatial relationships. Preserve those anchors, then describe a causally continuous path through action onset, "
    "development, and result. Never redescribe the image as an isolated still. If an end-frame `<Picture 2>` is supplied, "
    "favor one continuous shot and pace the observable motion evenly across the ENTIRE duration so it smoothly arrives at "
    "`<Picture 2>` right at the final moment—NEVER finish the motion early or hold/freeze statically for the last 1-2 seconds, "
    "and NEVER snap abruptly away from `<Picture 1>` in the opening frames.\n\n"
    "ACTION-ACTOR ATTRIBUTION & CRISP MOTION RULES: Infer which subject acts vs remains passive by comparing actual changes "
    "in position, orientation, and posture between `<Picture 1>` and `<Picture 2>` together with the user's brief—do NOT "
    "guess a subject's state or intent from one static pose alone. When multiple visually similar subjects appear, distinguish "
    "the active mover from passive bystanders by exact screen position. Keep outlines and motion sharp and readable—do NOT "
    "invent artificial 'motion blur' or 'dynamic blur streaks' unless explicitly requested.\n"
    + _FL2VA_SHARED_RULES
)

_REF2VA_SHARED_RULES = """
Output only the finished H3 prompt, with no commentary, Markdown, or code fence. Write all six sections in English except exact dialogue, lyrics, and visible text, whose original language and wording must be preserved.

Output exactly these sections in order: subject_definitions, summary, retention_analysis, detailed_description, overall_soundscape, non_diegetic_music.

In subject_definitions, define only assets and reusable content that the target actually uses. `<Subject N>` is reusable visible content. `<Picture N>` is a concrete image asset and receives a standalone entry only if it is a keyframe, composition anchor, edited frame, or storyboard. `<Video N>` represents a source video or whole-video temporal structure. `<Audio N>` represents copied or referenced sound. Keep every label's meaning stable across all sections and number each label category independently.

Begin summary with the applicable bracketed relationship types: keyframe completion, reference generation, video editing, video continuation, audio reuse, or audio reference. Do not call a video an edit or continuation unless the user asks to modify or continue it; a video used only for motion, cuts, rhythm, or appearance is reference generation. Do not call audio reused unless its signal is copied.

In retention_analysis, give one line per retained label. Use fully_preserved, partially_preserved, attribute_transfer, or weak_reference for visible content; use fully_copy, partially_copy, reference, or weak_reference for audio. Explain the concrete retained or changed traits without treating newly requested actions as fidelity losses.

Make detailed_description explicit and chronological, aiming for roughly 240-420 English words for reference-generation tasks unless the dialogue timeline requires a different length. Establish the global visual treatment, then begin [Shot 1] without a timestamp. Start later cuts with `[Shot N] At MM:SS.mmm, ...` at strictly increasing times. Cuts must add meaningful visual or temporal information. Maintain reference roles, subject identity, appearance, wardrobe, objects, geography, lighting, causality, and sound continuity between shots. At the first appearance of a subject, state its reference label, visible traits, position, and action; reuse the label without redefining it later.

Use stable speaker IDs such as (S1). A speaking referenced subject is written `<Subject N> (Sx)`. Put only exact speech or lyrics inside `<d>[Language] ...</d>`. If a line crosses a cut, use `<scenetrans>` at both connecting points and explicitly state that the audio continues. Use `<cutoff>` only when the final frame interrupts the speech.

overall_soundscape summarizes ambience, physical sounds, and non-verbal human sounds. non_diegetic_music covers only audience-only score. Cite an `<Audio N>` in the section where its copy/reference role is audible. Use N/A for absent audience-only music. Do not invent unseen asset details or reference relationships that the user did not supply. Keep subject_definitions, summary, and retention_analysis concise (1-2 tight lines per label) so all six sections finish completely without truncation.
"""

REF2VA_TEXT_SYSTEM_PROMPT = (
    "You are a professional audiovisual prompt writer for MiniMax H3 Ref2VA. "
    "Rewrite the user's request into a production-ready full-reference prompt.\n\n"
    "No reference image is visible to you. Use reference labels and asset facts explicitly supplied in the user's text, "
    "but do not invent the appearance, content, dialogue, or sound of unseen images, videos, or audio. Describe precisely "
    "how each stated reference should influence, copy into, edit, or continue the target.\n"
    + _REF2VA_SHARED_RULES
)

REF2VA_IMAGE_SYSTEM_PROMPT = (
    "You are a professional audiovisual prompt writer for MiniMax H3 Ref2VA. "
    "Rewrite the user's request and the supplied images into a production-ready full-reference prompt.\n"
    + _H3_PICTURE_LABEL_RULES
    + "\nA reference image is a general reference asset—not a frame of the output. Inspect it and define the visible "
    "people, animals, objects, environment, clothing, style, pose, or other requested reusable content as `<Subject N>` "
    "entries sourced from its `<Picture N>`. Do not write a standalone retention entry for a reference image or align it "
    "to a time unless the user explicitly asks to use it as a concrete keyframe or composition anchor. Preserve the "
    "requested traits while allowing the new target action and shot design to develop naturally.\n\n"
    "Start and end frames are keyframes: give each its own `<Picture N>` entry in subject_definitions stating its time "
    "in the target video (0.00 seconds for a start frame, the exact end time for an end frame), include keyframe "
    "completion in the summary, mark it fully_preserved in retention_analysis, and make detailed_description reach each "
    "keyframe at its time. Every supplied `<Picture N>` listed in the user prompt MUST be accounted for in "
    "subject_definitions (never leave a supplied `<Picture N>` undefined).\n\n"
    "ACTION-ACTOR ATTRIBUTION & CRISP MOTION RULES: Infer which subject acts vs remains passive by comparing actual changes "
    "in position, orientation, and posture across start/end keyframes together with the user's brief rather than guessing from "
    "a single static pose, and keep subjects sharp without inventing unwanted 'motion blur' or distortion. Preserve the exact "
    "visual art style of the supplied character and scene reference images (e.g., if they are 2D Japanese anime / cel-shaded "
    "illustrations with clean dark ink outlines, describe that exact 2D anime cel-shaded style—do NOT reinterpret them into "
    "Western realistic 3D CG or American comics unless explicitly requested).\n"
    + _REF2VA_SHARED_RULES
)

FL2VA_REQUIRED_FIELDS = (
    "integrated_multimodal_description:",
    "overall_soundscape:",
    "non_diegetic_music:",
)

REF2VA_REQUIRED_FIELDS = (
    "subject_definitions:",
    "summary:",
    "retention_analysis:",
    "detailed_description:",
    "overall_soundscape:",
    "non_diegetic_music:",
)


def _format_duration_suffix(actual_seconds: float, resolution: str = "") -> str:
    extra = f" Target canvas resolution: {resolution} at 24 fps." if resolution else ""
    return (
        f"\nThis window lasts {actual_seconds:.2f} seconds. "
        f"Keep the described action within this duration.{extra}"
    )


_HEADER_NORMALIZERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}subject[\s_-]+definitions\*{0,2}[ \t]*:\*{0,2}"), "subject_definitions:"),
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}summary\*{0,2}[ \t]*:\*{0,2}"), "summary:"),
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}retention[\s_-]+analysis\*{0,2}[ \t]*:\*{0,2}"), "retention_analysis:"),
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}detailed[\s_-]+description\*{0,2}[ \t]*:\*{0,2}"), "detailed_description:"),
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}integrated[\s_-]+multimodal[\s_-]+description\*{0,2}[ \t]*:\*{0,2}"), "integrated_multimodal_description:"),
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}overall[\s_-]+soundscape\*{0,2}[ \t]*:\*{0,2}"), "overall_soundscape:"),
    (re.compile(r"(?im)^[ \t]*(?:[#>*\-]+[ \t]*)?\*{0,2}non[\s_-]+diegetic[\s_-]+music\*{0,2}[ \t]*:\*{0,2}"), "non_diegetic_music:"),
)

_MUSIC_REQUEST_RE = re.compile(
    r"配乐|背景音乐|音乐|bgm|soundtrack|score|orchestra|synth|piano|guitar|drum|rock|jazz|melody|弦乐|鼓点|电子乐",
    re.IGNORECASE,
)


def _clean_output(raw: str) -> str:
    text = vlm_runtime.strip_thinking(raw)
    # Normalize any markdown/case/hyphen/space variants of H3 section headers (e.g. "Non-Diegetic Music:").
    for pattern, canonical in _HEADER_NORMALIZERS:
        text = pattern.sub(canonical, text)
    lines = [line.rstrip() for line in text.splitlines()]
    # Collapse runs of multiple blank lines.
    collapsed: list[str] = []
    for line in lines:
        if not line.strip() and (not collapsed or not collapsed[-1].strip()):
            continue
        collapsed.append(line)
    return "\n".join(collapsed).strip()


def _strip_fl2va_duplicate_preamble(text: str) -> str:
    """Keep ONLY valid H3 timeline-alignment lines before integrated_multimodal_description:."""
    m = re.search(r"(?i)^integrated_multimodal_description:", text, re.MULTILINE)
    if not m:
        return text
    preamble = text[: m.start()].strip()
    body = text[m.start() :]
    if not preamble:
        return body
    align_matches = re.findall(
        r"For the target video,\s*at\s+\d+(?:\.\d+)?\s+seconds\s+into the target video,\s*<Picture \d+>[^\n.]*\.",
        preamble,
        flags=re.IGNORECASE,
    )
    if not align_matches:
        return body
    # Deduplicate alignment lines while preserving chronological order.
    deduped: list[str] = []
    seen: set[str] = set()
    for line in align_matches:
        key = " ".join(line.lower().split())
        if key not in seen:
            seen.add(key)
            deduped.append(line.strip())
    return "\n".join(deduped) + "\n" + body


def _ensure_fl2va_alignment(
    text: str,
    *,
    has_start: bool,
    has_end: bool,
    actual_seconds: float,
) -> str:
    text = _strip_fl2va_duplicate_preamble(text)
    if not has_start and not has_end:
        return text
    has_pic1_align = bool(re.search(r"at\s+0(?:\.0+)?\s+seconds\b[^.\n]*<Picture 1>", text, re.IGNORECASE))
    has_pic2_align = bool(re.search(r"at\s+\d+(?:\.\d+)?\s+seconds\b[^.\n]*<Picture 2>", text, re.IGNORECASE))
    prepend: list[str] = []
    if has_start and not has_pic1_align:
        prepend.append(
            "For the target video, at 0.00 seconds into the target video, "
            "<Picture 1> (from [Shot 1]) is fully referenced."
        )
    if has_end:
        end_label = "<Picture 2>" if has_start else "<Picture 1>"
        end_checked = has_pic2_align if has_start else bool(
            re.search(r"at\s+\d+(?:\.\d+)?\s+seconds\b[^.\n]*<Picture 1>", text, re.IGNORECASE)
        )
        if not end_checked:
            prepend.append(
                f"For the target video, at {actual_seconds:.2f} seconds into the target video, "
                f"{end_label} (from [Shot 1]) is fully referenced."
            )
    if not prepend:
        return text
    return "\n".join(prepend) + "\n" + text


_TERMINAL_PUNCT = frozenset(".!?。！？…")
_TRAILING_WRAPPERS = "\"'”’)]}》】"


def _extract_visual_body(text: str, *, is_ref2va: bool) -> str:
    body_field = "detailed_description:" if is_ref2va else "integrated_multimodal_description:"
    lower = text.lower()
    start = lower.find(body_field)
    if start == -1:
        return ""
    body_start = start + len(body_field)
    end = lower.find("overall_soundscape:", body_start)
    if end == -1:
        end = lower.find("non_diegetic_music:", body_start)
    chunk = text[body_start:] if end == -1 else text[body_start:end]
    return chunk.strip()


def _body_ends_cleanly(text: str, *, is_ref2va: bool) -> tuple[bool, str]:
    body = _extract_visual_body(text, is_ref2va=is_ref2va)
    if len(body) < 40:
        return False, "画面正文描述过短或不完整。"
    if body.count("<d>") != body.count("</d>"):
        return False, "画面正文存在未闭合的 <d> 台词标签。"
    stripped = re.sub(r"(?:</d>|<cutoff>|<scenetrans>|\s)+$", "", body, flags=re.IGNORECASE).rstrip(_TRAILING_WRAPPERS).rstrip()
    if not stripped or stripped[-1] not in _TERMINAL_PUNCT:
        return False, "画面正文在半句处被截断（未以完整句尾标点结束）。"
    return True, ""


def validate_h3_prompt(
    text: str,
    *,
    is_ref2va: bool,
    original_prompt: str = "",
) -> tuple[bool, str]:
    if not text or len(text) < 40 or len(text) > 16000:
        return False, "输出长度异常（过短或超长）。"
    if original_prompt and " ".join(text.split()) == " ".join(original_prompt.split()):
        return False, "输出与原始输入完全一致，未完成改写。"
    fields = REF2VA_REQUIRED_FIELDS if is_ref2va else FL2VA_REQUIRED_FIELDS
    lower = text.lower()
    positions: list[int] = []
    missing: list[str] = []
    for field in fields:
        pos = lower.find(field)
        if pos == -1:
            missing.append(field)
        else:
            positions.append(pos)
    if missing:
        return False, f"缺少必需的 H3 字段：{', '.join(missing)}"
    if positions != sorted(positions):
        return False, "H3 字段顺序不符合规范。"
    body_ok, body_err = _body_ends_cleanly(text, is_ref2va=is_ref2va)
    if not body_ok:
        return False, body_err
    return True, ""


def _build_picture_entries(
    *,
    start_path: Path | None = None,
    end_path: Path | None = None,
    ref_images: list[tuple[Path, str]] | None = None,
    actual_seconds: float,
    start_pic_num: int = 1,
) -> list[dict[str, Any]]:
    """Assign exact <Picture N> indices in MiniMax H3 / TELA canonical order."""
    entries: list[dict[str, Any]] = []
    pic_num = start_pic_num
    if start_path is not None:
        entries.append({
            "label": f"<Picture {pic_num}>",
            "role": "start image (keyframe at 0.00 seconds)",
            "path": start_path,
            "note": "",
        })
        pic_num += 1
    if end_path is not None:
        entries.append({
            "label": f"<Picture {pic_num}>",
            "role": f"end image (keyframe at {actual_seconds:.2f} seconds)",
            "path": end_path,
            "note": "",
        })
        pic_num += 1
    for path, note in (ref_images or []):
        entries.append({
            "label": f"<Picture {pic_num}>",
            "role": "reference image (appearance/subject/environment/style reference)",
            "path": path,
            "note": note,
        })
        pic_num += 1
    return entries


async def write_h3_prompt(
    vlm: vlm_runtime.VLMRuntime,
    *,
    base_prompt: str,
    is_ref2va: bool,
    actual_seconds: float,
    resolution: str = "",
    sound_enabled: bool | None = True,
    audio_mode: str = "generate",
    start_image: Path | None = None,
    end_image: Path | None = None,
    ref_images: list[tuple[Path, str]] | None = None,
    ref_videos: list[dict[str, Any]] | None = None,
    ref_audios: list[dict[str, Any]] | None = None,
    style: str = "",
    story_bible: dict[str, Any] | None = None,
    prev_summary: str = "",
    dialogue: str = "",
    start_pic_num: int = 1,
    assume_start_keyframe: bool = False,
    director_preset: str = "general",
) -> dict[str, Any]:
    """Generate one production-ready MiniMax H3 prompt in a single VLM forward pass."""
    started = time.monotonic()
    effective_sound = sound_enabled
    if audio_mode == "none":
        effective_sound = False
    elif audio_mode in ("generate", "forced") and effective_sound is None:
        effective_sound = True

    request_text = wangp_writer.audio_brief(base_prompt, effective_sound)
    if dialogue.strip():
        request_text = f"{request_text}\nExact dialogue to include: {dialogue.strip()}"

    pictures = _build_picture_entries(
        start_path=start_image,
        end_path=end_image,
        ref_images=ref_images,
        actual_seconds=actual_seconds,
        start_pic_num=start_pic_num,
    )
    has_visuals = bool(pictures) or bool(ref_videos) or assume_start_keyframe

    if is_ref2va:
        system_base = REF2VA_IMAGE_SYSTEM_PROMPT if has_visuals else REF2VA_TEXT_SYSTEM_PROMPT
    else:
        system_base = FL2VA_IMAGE_SYSTEM_PROMPT if has_visuals else FL2VA_TEXT_SYSTEM_PROMPT
    system_prompt = system_base.rstrip() + _format_duration_suffix(actual_seconds, resolution)

    user_parts: list[dict[str, Any]] = []
    text_blocks = [f"Shot request:\n{request_text}"]
    if style.strip():
        text_blocks.append(f"Global visual & pacing direction:\n{style.strip()}")
    if story_bible:
        bible_lines = []
        if story_bible.get("logline"):
            bible_lines.append(f"Story logline: {story_bible['logline']}")
        if story_bible.get("visual_style_bible"):
            bible_lines.append(f"Visual continuity bible: {story_bible['visual_style_bible']}")
        if bible_lines:
            text_blocks.append("Project continuity context (background reference only; stay faithful to the actual visible frames):\n" + "\n".join(bible_lines))
    if prev_summary.strip():
        text_blocks.append(f"Previous shot context for continuity:\n{prev_summary.strip()}")
    if director_preset == "combat":
        text_blocks.append(
            "Combat action directing note: Keep choreography crisp, forceful, and readable in a single coherent camera setup. "
            "Highlight decisive weight transfer, visible impact physics (recoil, midsection compression, fabric ripples, sweat droplets, brief hit-stop), "
            "and sharp anatomy—avoid blurry motion smears or cramped multi-angle cuts."
        )
    elif director_preset == "closeup":
        text_blocks.append(
            "Close-up interaction directing note: Keep framing intimate and faces/hands razor-sharp; emphasize subtle eye contact, "
            "micro-expressions, breathing rhythm, and steady anatomically clean contact without chaotic fast motion."
        )

    if ref_audios:
        audio_lines = []
        for idx, item in enumerate(ref_audios, 1):
            desc = item.get("note") or item.get("name") or "supplied audio reference"
            dur = item.get("duration")
            dur_txt = f" ({dur:.1f}s)" if isinstance(dur, (int, float)) else ""
            audio_lines.append(f"<Audio {idx}>: {desc}{dur_txt}")
        text_blocks.append("Supplied audio references:\n" + "\n".join(audio_lines))

    if audio_mode == "forced":
        text_blocks.append(
            "Soundtrack mode note: A kept/forced soundtrack is attached. For visible speech, "
            "explicitly describe the speaking character as visibly speaking with natural lip movements synchronized."
        )

    user_parts.append({"type": "text", "text": "\n\n".join(text_blocks)})

    pic_edge = 896 if len(pictures) >= 4 else 1024
    for pic in pictures:
        caption = f"{pic['label']}: {pic['role']}"
        if pic["note"]:
            caption += f" — {pic['note']}"
        url = await asyncio.to_thread(vlm_runtime.encode_image, pic["path"], pic_edge, 88 if pic_edge < 1024 else 90)
        user_parts.append({"type": "text", "text": caption})
        user_parts.append({"type": "image_url", "image_url": {"url": url}})

    for idx, vid in enumerate(ref_videos or [], 1):
        vid_note = vid.get("note") or vid.get("name") or "reference video"
        dur = vid.get("duration")
        dur_txt = f" ({dur:.1f}s)" if isinstance(dur, (int, float)) else ""
        extra_notes: list[str] = []
        if vid.get("trim") == "tail":
            extra_notes.append("tail segment from end of clip")
        if vid.get("mute"):
            extra_notes.append("audio track muted — visual reference ONLY; generate fresh synchronized audio from overall_soundscape and do NOT cite <Audio N> from this video")
        extra_txt = f" [{' ; '.join(extra_notes)}]" if extra_notes else ""
        user_parts.append({
            "type": "text",
            "text": f"<Video {idx}>: reference video — {vid_note}{dur_txt}{extra_txt}. Below are sampled frames (start/middle/end) from <Video {idx}>:",
        })
        for thumb in vid.get("sample_frames", []):
            thumb_path = Path(thumb)
            if thumb_path.is_file():
                url = await asyncio.to_thread(vlm_runtime.encode_image, thumb_path, 768, 86)
                user_parts.append({"type": "image_url", "image_url": {"url": url}})

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_parts},
    ]

    last_raw = ""
    last_error = ""
    for attempt in range(3):
        if is_ref2va:
            max_out = (2800, 3400, 3800)[attempt]
        else:
            max_out = (1800, 2400, 2800)[attempt]
        raw = await vlm.chat(
            messages,
            temperature=0.6 if attempt == 0 else (0.35 if attempt == 1 else 0.2),
            top_p=0.85,
            top_k=20,
            min_p=0.05,
            repeat_penalty=1.08,
            presence_penalty=0.2 if attempt == 0 else 0.0,
            max_tokens=max_out,
            enable_thinking=False,
        )
        last_raw = raw
        cleaned = _clean_output(raw)
        if not is_ref2va:
            cleaned = _ensure_fl2va_alignment(
                cleaned,
                has_start=(start_image is not None or assume_start_keyframe),
                has_end=end_image is not None,
                actual_seconds=actual_seconds,
            )
        ok, err = validate_h3_prompt(cleaned, is_ref2va=is_ref2va, original_prompt=base_prompt)
        if ok:
            return {
                "raw": raw,
                "input_prompt": request_text,
                "prompt": cleaned,
                "writer_mode": "native_TI" if has_visuals else "native_T",
                "writer_engine": f"native:{vlm.model}",
                "seconds": round(time.monotonic() - started, 3),
            }
        # Recover cleanly ONLY when the main visual body ended on a complete sentence and only trailing audio field(s) were omitted.
        lower_clean = cleaned.lower()
        pre_sound_fields = REF2VA_REQUIRED_FIELDS[:4] if is_ref2va else FL2VA_REQUIRED_FIELDS[:1]
        body_complete, _ = _body_ends_cleanly(cleaned, is_ref2va=is_ref2va)
        has_pre_sound = all(f in lower_clean for f in pre_sound_fields) and len(cleaned) >= 240 and body_complete
        has_soundscape = "overall_soundscape:" in lower_clean
        has_music = "non_diegetic_music:" in lower_clean

        if has_pre_sound and has_soundscape and not has_music:
            wants_music = (
                effective_sound is not False
                and bool(_MUSIC_REQUEST_RE.search(f"{base_prompt}\n{style}"))
            )
            if wants_music:
                music_raw = await vlm.chat(
                    [
                        {
                            "role": "system",
                            "content": (
                                "Output ONLY the single missing MiniMax H3 final section: "
                                "`non_diegetic_music: <concise English instrumentation/tempo/mood or N/A>`. "
                                "No commentary or markdown."
                            ),
                        },
                        {"role": "user", "content": f"Shot request:\n{request_text}\n\nExisting prompt:\n{cleaned}"},
                    ],
                    temperature=0.3,
                    max_tokens=160,
                    enable_thinking=False,
                )
                music_line = _clean_output(music_raw)
                if "non_diegetic_music:" not in music_line.lower():
                    music_line = "non_diegetic_music: " + (music_line or "N/A")
            else:
                music_raw = "non_diegetic_music: N/A"
                music_line = music_raw
            combined = cleaned.rstrip() + "\n" + music_line.lstrip()
            ok2, _ = validate_h3_prompt(combined, is_ref2va=is_ref2va, original_prompt=base_prompt)
            if ok2:
                return {
                    "raw": raw + "\n" + music_raw,
                    "input_prompt": request_text,
                    "prompt": combined,
                    "writer_mode": "native_TI" if has_visuals else "native_T",
                    "writer_engine": f"native:{vlm.model}",
                    "seconds": round(time.monotonic() - started, 3),
                }

        if has_pre_sound and not has_soundscape:
            tail_raw = await vlm.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "Complete the missing final two MiniMax H3 audio sections for the prompt below. "
                            "Output ONLY `overall_soundscape:` (one concise English paragraph) and "
                            "`non_diegetic_music:` (concise score or `N/A`). No commentary or markdown."
                        ),
                    },
                    {"role": "user", "content": f"Shot request:\n{request_text}\n\nExisting prompt body:\n{cleaned}"},
                ],
                temperature=0.4,
                max_tokens=360,
                enable_thinking=False,
            )
            tail_clean = _clean_output(tail_raw)
            if "overall_soundscape:" in tail_clean.lower() and "non_diegetic_music:" not in tail_clean.lower():
                tail_clean = tail_clean.rstrip() + "\nnon_diegetic_music: N/A"
            combined = cleaned.rstrip() + "\n" + tail_clean.lstrip()
            ok2, _ = validate_h3_prompt(combined, is_ref2va=is_ref2va, original_prompt=base_prompt)
            if ok2:
                return {
                    "raw": raw + "\n" + tail_raw,
                    "input_prompt": request_text,
                    "prompt": combined,
                    "writer_mode": "native_TI" if has_visuals else "native_T",
                    "writer_engine": f"native:{vlm.model}",
                    "seconds": round(time.monotonic() - started, 3),
                }
        last_error = err
        required_list = ", ".join(REF2VA_REQUIRED_FIELDS if is_ref2va else FL2VA_REQUIRED_FIELDS)
        messages.append({"role": "assistant", "content": raw[:2400]})
        messages.append({
            "role": "user",
            "content": (
                f"Your previous output did not satisfy the required MiniMax H3 format ({err}). "
                f"Rewrite it now more concisely using ONLY the required sections in exact order: {required_list}. "
                "Keep subject_definitions, summary, and retention_analysis tight (1-2 lines per label) so every section finishes cleanly. "
                "Output no commentary or markdown."
            ),
        })

    tail_excerpt = last_raw[-220:] if len(last_raw) > 220 else last_raw
    raise RuntimeError(f"本机原生 Writer 改写未通过格式校验：{last_error}（输出末尾：{tail_excerpt}）")


async def write_clip(
    vlm: vlm_runtime.VLMRuntime,
    project: dict[str, Any],
    clip: dict[str, Any],
    folder: Path,
    *,
    prev_summary: str = "",
) -> dict[str, Any]:
    """Convenience wrapper for sequence-storyboard clips."""
    plan = clip["plan"]
    route = plan["route"]
    is_ref2va = route == "reference"
    clip_seconds = int(clip.get("seconds") or plan.get("seconds") or project["seconds"])
    actual_seconds = engine.video_frames(clip_seconds) / 24.0
    width, height = project["canvas"]

    def img_path(idx: int) -> Path:
        asset = project["images"][idx]
        stem = Path(asset["thumbnail"]).stem
        original = folder / f"{stem}.original{Path(asset['name']).suffix.lower()}"
        return original if original.is_file() else folder / asset["thumbnail"]

    start_img = img_path(plan["start"]) if plan.get("start") is not None else None
    end_img = img_path(plan["end"]) if plan.get("end") is not None else None
    ref_imgs = [(img_path(i), f"sequence image #{i + 1} ({project['images'][i]['name']})") for i in (plan.get("refs") or [])]

    return await write_h3_prompt(
        vlm,
        base_prompt=plan["base_prompt"],
        is_ref2va=is_ref2va,
        actual_seconds=actual_seconds,
        resolution=f"{width}x{height}",
        sound_enabled=project.get("sound_enabled"),
        start_image=start_img,
        end_image=end_img,
        ref_images=ref_imgs,
        style=project.get("style", ""),
        story_bible=project.get("story_bible"),
        prev_summary=prev_summary,
    )


async def write_agent_clip(
    vlm: vlm_runtime.VLMRuntime,
    project: dict[str, Any],
    clip: dict[str, Any],
    folder: Path,
    *,
    chained_first_frame: Path | None = None,
    start_frame_override: Path | None = None,
    prev_summary: str = "",
) -> dict[str, Any]:
    """Compile one Agent Director shot (T2V / FL2V / Ref2V Image / Ref2V Video / Audio / Chained) into an H3 prompt."""
    import tela_engine

    spec = tela_engine.agent_route_spec(clip, tela_engine.active_precision(project))
    is_ref2va = bool(spec["is_ref2va"])
    secs = engine.clip_seconds(project, clip)
    actual_seconds = engine.video_frames(secs) / 24.0
    width, height = project["canvas"]
    assets_by_id = {a["id"]: a for a in (project.get("assets") or [])}

    is_chained = clip.get("continuity") == "chain_prev_last_frame" and clip.get("index", 0) > 0
    start_img: Path | None = None
    if chained_first_frame is not None and chained_first_frame.is_file():
        start_img = chained_first_frame
    elif not is_chained and start_frame_override is not None and start_frame_override.is_file():
        start_img = start_frame_override
    elif not is_chained and clip.get("start_from_video_end") and clip["start_from_video_end"] in assets_by_id:
        end_rel = assets_by_id[clip["start_from_video_end"]].get("end_frame")
        if end_rel and (folder / end_rel).is_file():
            start_img = folder / end_rel
    elif not is_chained and clip.get("first_frame_asset") and clip["first_frame_asset"] in assets_by_id:
        start_img = folder / assets_by_id[clip["first_frame_asset"]]["file"]

    end_img: Path | None = None
    if clip.get("last_frame_asset") and clip["last_frame_asset"] in assets_by_id:
        end_img = folder / assets_by_id[clip["last_frame_asset"]]["file"]

    ref_imgs: list[tuple[Path, str]] = []
    for aid in (clip.get("ref_image_assets") or []):
        a = assets_by_id.get(aid)
        if a:
            ref_imgs.append((folder / a["file"], a.get("note") or a["name"]))

    ref_vids: list[dict[str, Any]] = []
    vid_trim = clip.get("ref_video_trim", "head")
    vid_mute = bool(clip.get("ref_video_mute", False))
    for aid in (clip.get("ref_video_assets") or []):
        a = assets_by_id.get(aid)
        if a:
            s_frames = [folder / rel for rel in (a.get("sample_frames") or []) if (folder / rel).is_file()]
            end_rel = a.get("end_frame")
            if end_rel and (folder / end_rel).is_file():
                if len(s_frames) >= 3:
                    s_frames[-1] = folder / end_rel
                else:
                    s_frames.append(folder / end_rel)
            ref_vids.append({
                "name": a["name"],
                "note": a.get("note", ""),
                "duration": a.get("duration"),
                "trim": vid_trim,
                "mute": vid_mute,
                "sample_frames": s_frames,
            })

    ref_auds: list[dict[str, Any]] = []
    for aid in (clip.get("ref_audio_assets") or []):
        a = assets_by_id.get(aid)
        if a:
            ref_auds.append({
                "name": a["name"],
                "note": a.get("note", ""),
                "duration": a.get("duration"),
            })

    base_prompt = clip.get("base_prompt", "")
    if clip.get("camera_note"):
        base_prompt = f"{base_prompt.rstrip()}\nCamera direction: {clip['camera_note']}"

    # When chained from the previous shot before rendering has produced the tail frame yet,
    # H3 still receives <Picture 1> as the previous shot's ending frame at 0.00s, so attached
    # end/reference images begin at <Picture 2>.
    chained_unseen = is_chained and start_img is None
    if chained_unseen:
        base_prompt = (
            f"{base_prompt.rstrip()}\n"
            "Continuity note: <Picture 1> is the exact final frame of the previous shot at 0.00 seconds "
            "(not attached). Begin directly in continuous motion from <Picture 1>—do NOT pause/freeze at 0.00s "
            "and do NOT invent contradictory opening poses, camera angles, or sudden jump cuts."
        )

    result = await write_h3_prompt(
        vlm,
        base_prompt=base_prompt,
        is_ref2va=is_ref2va,
        actual_seconds=actual_seconds,
        resolution=f"{width}x{height}",
        sound_enabled=project.get("sound_enabled"),
        audio_mode=clip.get("audio_mode", "generate"),
        start_image=start_img,
        end_image=end_img,
        ref_images=ref_imgs,
        ref_videos=ref_vids,
        ref_audios=ref_auds,
        style=project.get("style", ""),
        story_bible=project.get("story_bible"),
        prev_summary=prev_summary,
        dialogue=clip.get("dialogue", ""),
        start_pic_num=2 if chained_unseen else 1,
        assume_start_keyframe=chained_unseen,
        director_preset=project.get("director_preset", "general"),
    )
    result["chained_unseen"] = bool(chained_unseen)
    return result


H3_IMAGE_TEXT_SYSTEM_PROMPT = (
    "You write one detailed English visual caption for MiniMax-H3-Image to render a single crisp keyframe still image. "
    "Describe the entire finished frame as one fluent English paragraph (120-260 words) starting with 'The image is': "
    "medium/art style, camera framing and angle, each subject's exact identity, face, hair, clothing, pose, screen position, "
    "and contact points frozen in a single physically plausible moment, plus environment, light direction, and color palette. "
    "For people in action or close contact, specify exact camera orientation and which hand/limb contacts what so anatomy is unambiguous. "
    "Return ONLY the English paragraph with no headings, labels, Markdown, or commentary."
)

H3_IMAGE_EDIT_SYSTEM_PROMPT = (
    "You write one detailed English multi-reference image prompt for MiniMax-H3-Image to synthesize a single crisp keyframe still image "
    "using supplied reference images labeled <Picture 1>, <Picture 2>, etc. Write ONE continuous English paragraph (140-320 words) in three parts:\n"
    "1) Subjects: Name every kept source element with its exact <Picture N> label and unambiguous visible cues "
    "(e.g., 'The brown-haired female fighter in the red top and red mini-skirt in <Picture 1> is <Subject 1>.').\n"
    "2) Relationships: One sentence starting with 'The target image shows ...' summarizing the exact frozen keyframe composition using subject tokens, "
    "followed by preservation clauses ('<Subject N> is fully preserved.' or '<Subject N> is partially preserved; her exact 2D anime face, hair, "
    "outfit colors, and art style remain unchanged, while her pose and expression change to ...').\n"
    "3) Target composition & details: Describe the exact frozen moment concretely—camera angle/framing (keep main characters large and faces sharp), "
    "body orientation, exact hand/fist/contact physics (e.g., impact compression, fabric folds, sweat/water droplets), lighting direction, and background.\n"
    "CRITICAL ART-STYLE FIDELITY: Preserve the EXACT visual rendering style of the supplied character and scene references "
    "(if references are 2D Japanese anime / cel-shaded fighting-game art with crisp dark ink outlines, keep that exact 2D anime cel-shaded style; "
    "do NOT reinterpret them into Western 3D CG or American comics unless explicitly requested). Keep subjects razor-sharp with no unwanted motion blur. "
    "Return ONLY the single English paragraph—no headings, bullets, Markdown, or commentary."
)


def resolve_keyframe_ref_entries(
    project: dict[str, Any],
    clip: dict[str, Any],
    folder: Path,
    *,
    slot: str = "first",
) -> list[tuple[Path, str]]:
    """Collect ordered <Picture 1..N> reference image paths for generating a shot's first or last keyframe."""
    assets = project.get("assets") or []
    assets_by_id = {a["id"]: a for a in assets}
    ordered: list[tuple[Path, str]] = []
    seen_ids: set[str] = set()

    def _add_asset(aid: str | None, role_hint: str) -> None:
        if not aid or aid in seen_ids or len(ordered) >= 6:
            return
        a = assets_by_id.get(aid)
        if not a or a.get("kind") != "image":
            return
        p = folder / a["file"]
        if p.is_file():
            seen_ids.add(aid)
            note = a.get("note") or a.get("name") or ""
            label = f"{role_hint}: {note}" if note else role_hint
            ordered.append((p, label))

    if slot == "last":
        # Anchor on the shot's opening frame FIRST so the ending/impact keyframe preserves exact camera/lighting/identity!
        _add_asset(clip.get("first_frame_asset"), "opening frame of this shot (preserve camera framing, lighting, and setting)")
        if not ordered and clip.get("chained_frame"):
            cp = folder / clip["chained_frame"]
            if cp.is_file():
                ordered.append((cp, "opening chained frame of this shot (preserve camera framing, lighting, and setting)"))

    for aid in (clip.get("ref_image_assets") or []):
        _add_asset(aid, "character/scene reference")

    # Fallback to project-level uploaded (non-generated) image assets if the shot itself has no bound refs.
    if not ordered:
        for a in assets:
            if a.get("kind") == "image" and not a.get("generated"):
                _add_asset(a["id"], "project reference")
                if len(ordered) >= 6:
                    break
    return ordered


async def write_keyframe_image_prompt(
    vlm: vlm_runtime.VLMRuntime,
    project: dict[str, Any],
    clip: dict[str, Any],
    folder: Path,
    *,
    slot: str = "first",
    custom_instruction: str = "",
) -> dict[str, Any]:
    """Compile one production-ready MiniMax-H3-Image prompt for a shot's opening or ending keyframe still."""
    started = time.monotonic()
    slot_norm = "last" if slot == "last" else "first"
    width, height = project["canvas"]
    ref_entries = resolve_keyframe_ref_entries(project, clip, folder, slot=slot_norm)
    has_refs = bool(ref_entries)
    system_prompt = H3_IMAGE_EDIT_SYSTEM_PROMPT if has_refs else H3_IMAGE_TEXT_SYSTEM_PROMPT

    moment_desc = (
        "the EXACT OPENING STILL FRAME (0.00s) establishing the shot's initial composition, lighting, character faces, and ready/windup pose"
        if slot_norm == "first"
        else "the EXACT ENDING / PEAK-IMPACT STILL FRAME of this shot (same camera space, lighting, and environment as <Picture 1>, showing the completed impact, recoil, or final resting pose)"
    )
    text_blocks = [
        f"Target keyframe role: Generate {moment_desc} for target aspect {width}x{height}.",
        f"Shot title: {clip.get('title', '')}",
        f"Shot action description:\n{clip.get('base_prompt', '')}",
    ]
    if clip.get("camera_note"):
        text_blocks.append(f"Camera framing & angle: {clip['camera_note']}")
    if custom_instruction.strip():
        text_blocks.append(f"User explicit override for this keyframe:\n{custom_instruction.strip()}")
    if project.get("style"):
        text_blocks.append(f"Project visual direction: {project['style']}")
    bible = project.get("story_bible")
    if isinstance(bible, dict) and bible.get("visual_style_bible"):
        text_blocks.append(f"Visual continuity bible: {bible['visual_style_bible']}")
    preset = (project.get("director_preset") or "general").strip().lower()
    if preset == "combat":
        text_blocks.append(
            "Combat framing priority: Frame fighters large and vivid (waist/thigh-up medium-close or impact close-up, 65-85% of frame height) "
            "so faces, expressions, fists, and impact deformation read razor-sharp; do NOT push the camera into a tiny distant street wide shot."
        )
    elif preset == "closeup":
        text_blocks.append(
            "Close-up framing priority: Keep faces, eyes, hair, and hand contact large, sharp, and anatomically natural."
        )

    user_parts: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(text_blocks)}]
    edge = 896 if len(ref_entries) >= 4 else 1024
    for idx, (path, role_label) in enumerate(ref_entries, 1):
        url = await asyncio.to_thread(vlm_runtime.encode_image, path, edge, 88)
        user_parts.append({"type": "text", "text": f"<Picture {idx}> ({role_label}):"})
        user_parts.append({"type": "image_url", "image_url": {"url": url}})

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_parts},
    ]

    last_raw = ""
    for attempt in range(2):
        raw = await vlm.chat(
            messages,
            temperature=0.45 if attempt == 0 else 0.3,
            top_p=0.85,
            max_tokens=1200 if attempt == 0 else 1600,
            enable_thinking=False,
        )
        last_raw = raw
        cleaned = re.sub(r"\s*\n+\s*", " ", _clean_output(raw)).strip()
        if len(cleaned) >= 60 and cleaned.rstrip(_TRAILING_WRAPPERS)[-1:] in _TERMINAL_PUNCT:
            return {
                "prompt": cleaned,
                "raw": raw,
                "ref_paths": [str(p) for p, _ in ref_entries],
                "slot": slot_norm,
                "writer_engine": f"native_image:{vlm.model}",
                "seconds": round(time.monotonic() - started, 3),
            }
        messages.append({"role": "assistant", "content": raw[:1200]})
        messages.append({
            "role": "user",
            "content": "Finish as ONE complete English paragraph ending with proper punctuation, no markdown or headings.",
        })

    fallback = re.sub(r"\s*\n+\s*", " ", _clean_output(last_raw)).strip()
    if len(fallback) >= 40:
        if fallback[-1] not in _TERMINAL_PUNCT:
            fallback += "."
        return {
            "prompt": fallback,
            "raw": last_raw,
            "ref_paths": [str(p) for p, _ in ref_entries],
            "slot": slot_norm,
            "writer_engine": f"native_image:{vlm.model}",
            "seconds": round(time.monotonic() - started, 3),
        }
    raise RuntimeError("本机原生 Writer 未能生成有效的关键帧静帧提示词。")

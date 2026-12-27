"""Conversational multimodal Agent Director powered by local Qwen3.8-27B VLM."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import random
import re
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

import engine
import planner
import vlm_runtime

AGENT_MODES = {
    "t2v": "文生视频 T2V",
    "fl2v": "首尾帧 FL2V",
    "ref2v_image": "多图参考 Ref2V",
    "ref2v_video": "视频参考 Ref2V",
}

DIRECTOR_PRESETS = {
    "general": "通用叙事",
    "combat": "格斗动作（短镜快切）",
    "closeup": "角色特写与互动",
}


class AgentShot(BaseModel):
    model_config = ConfigDict(extra="ignore")
    index: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=60)
    mode: Literal["t2v", "fl2v", "ref2v_image", "ref2v_video"] = "t2v"
    duration_seconds: int = Field(default=5, ge=3, le=10)
    continuity: Literal["independent", "chain_prev_last_frame"] = "independent"
    first_frame_asset: str | None = None
    last_frame_asset: str | None = None
    start_from_video_end: str | None = None
    ref_image_assets: list[str] = Field(default_factory=list, max_length=6)
    ref_video_assets: list[str] = Field(default_factory=list, max_length=2)
    ref_video_trim: Literal["head", "tail"] = "head"
    ref_video_mute: bool = False
    ref_video_start: float | None = Field(default=None, ge=0.0, le=3600.0)
    ref_video_end: float | None = Field(default=None, ge=0.0, le=3600.0)
    ref_audio_assets: list[str] = Field(default_factory=list, max_length=2)
    audio_mode: Literal["generate", "forced", "none"] = "generate"
    dialogue: str = Field(default="", max_length=400)
    base_prompt: str = Field(min_length=1, max_length=1200)
    camera_note: str = Field(default="", max_length=300)

    @field_validator("title", "base_prompt")
    @classmethod
    def no_blank(cls, value: str) -> str:
        clean = (value or "").strip()
        if not clean:
            raise ValueError("字段不能为空")
        return clean


class AgentStoryboard(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(min_length=2, max_length=48)
    director_reply: str = Field(min_length=2, max_length=1600)
    logline: str = Field(min_length=2, max_length=500)
    visual_style_bible: str = Field(min_length=2, max_length=1200)
    shots: list[AgentShot] = Field(min_length=1, max_length=16)


def _normalize_label_key(text: str) -> str:
    return re.sub(r"[\s<>@]+", "", (text or "").strip().lower())


def resolve_asset_id(
    raw: str | None,
    assets: list[dict[str, Any]],
    expected_kind: str,
) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    clean = raw.strip()
    if not clean or clean.lower() in {"none", "null", "n/a"}:
        return None
    norm = _normalize_label_key(clean)
    for asset in assets:
        if asset.get("kind") != expected_kind:
            continue
        aid = asset["id"]
        if clean == aid or aid in clean:
            return aid
        label_norm = _normalize_label_key(asset.get("label", ""))
        if norm in {
            label_norm,
            _normalize_label_key(asset.get("name", "")),
            f"{expected_kind}{asset.get('slot_index')}",
            f"picture{asset.get('slot_index')}" if expected_kind == "image" else "",
        } or (label_norm and label_norm in norm):
            return aid
    return None


def sanitize_shot(
    shot: dict[str, Any],
    idx: int,
    assets: list[dict[str, Any]],
    *,
    sound_enabled: bool = True,
    from_director: bool = False,
) -> dict[str, Any]:
    raw_payload = dict(shot, index=idx)
    if isinstance(raw_payload.get("ref_image_assets"), list) and len(raw_payload["ref_image_assets"]) > 6:
        raw_payload["ref_image_assets"] = raw_payload["ref_image_assets"][:6]
    parsed = AgentShot.model_validate(raw_payload)
    continuity = "independent" if idx == 0 else parsed.continuity
    start_vid_end = None if continuity == "chain_prev_last_frame" else resolve_asset_id(parsed.start_from_video_end, assets, "video")
    first_id = None if (continuity == "chain_prev_last_frame" or start_vid_end) else resolve_asset_id(parsed.first_frame_asset, assets, "image")
    last_id = resolve_asset_id(parsed.last_frame_asset, assets, "image")
    if last_id and last_id == first_id:
        last_id = None

    ref_imgs: list[str] = []
    for raw in parsed.ref_image_assets:
        rid = resolve_asset_id(raw, assets, "image")
        if rid and rid not in ref_imgs and rid not in (first_id, last_id):
            ref_imgs.append(rid)
        if len(ref_imgs) >= 6:
            break

    ref_vids: list[str] = []
    for raw in parsed.ref_video_assets:
        rid = resolve_asset_id(raw, assets, "video")
        if rid and rid not in ref_vids:
            ref_vids.append(rid)
        if len(ref_vids) >= 2:
            break

    ref_auds: list[str] = []
    for raw in parsed.ref_audio_assets:
        rid = resolve_asset_id(raw, assets, "audio")
        if rid and rid not in ref_auds:
            ref_auds.append(rid)
        if len(ref_auds) >= 2:
            break

    # Guard against the director stuffing intermediate sequential keyframes (e.g. 002, 003 between
    # first=001 and last=004) into ref_image_assets, which forces shallow 4-step Ref2VA and causes
    # ghosting/swirl artifacts instead of crisp 8-step FL2VA!
    if from_director and first_id and last_id and ref_imgs and not ref_vids and not ref_auds:
        slots = {a["id"]: int(a.get("slot_index") or 0) for a in assets if a.get("kind") == "image"}
        s_first = slots.get(first_id, 0)
        s_last = slots.get(last_id, 0)
        lo, hi = min(s_first, s_last), max(s_first, s_last)
        all_intermediate = bool(lo and hi and all(lo < slots.get(rid, -1) < hi for rid in ref_imgs))
        if parsed.mode == "fl2v" or all_intermediate:
            ref_imgs = []

    # Align mode with bound assets so TELA always loads the right checkpoint (FL2VA vs Ref2VA).
    if ref_vids:
        mode: Literal["t2v", "fl2v", "ref2v_image", "ref2v_video"] = "ref2v_video"
    elif ref_imgs or ref_auds:
        mode = "ref2v_image"
    elif first_id or last_id or start_vid_end or continuity == "chain_prev_last_frame":
        mode = "fl2v"
    else:
        mode = "t2v"

    audio_mode = "none" if not sound_enabled else parsed.audio_mode
    if audio_mode == "forced" and not ref_auds:
        audio_mode = "generate"

    secs = max(3, min(10, int(parsed.duration_seconds)))
    rv_start = round(float(parsed.ref_video_start), 2) if parsed.ref_video_start is not None else None
    rv_end = round(float(parsed.ref_video_end), 2) if parsed.ref_video_end is not None else None
    if not ref_vids:
        rv_start = None
        rv_end = None
    elif rv_start is not None and rv_end is not None and rv_end <= rv_start:
        rv_end = round(rv_start + 3.0, 2)
    raw_uid = shot.get("shot_uid")
    shot_uid = str(raw_uid).strip() if isinstance(raw_uid, str) and raw_uid.strip() else None
    result = {
        "index": idx,
        "title": parsed.title.strip(),
        "mode": mode,
        "route": mode,
        "duration_seconds": secs,
        "seconds": secs,
        "actual_seconds": engine.video_frames(secs) / 24.0,
        "continuity": continuity,
        "first_frame_asset": first_id,
        "last_frame_asset": last_id,
        "start_from_video_end": start_vid_end,
        "ref_image_assets": ref_imgs,
        "ref_video_assets": ref_vids,
        "ref_video_trim": parsed.ref_video_trim,
        "ref_video_mute": bool(parsed.ref_video_mute),
        "ref_video_start": rv_start,
        "ref_video_end": rv_end,
        "ref_audio_assets": ref_auds,
        "audio_mode": audio_mode,
        "dialogue": parsed.dialogue.strip(),
        "base_prompt": parsed.base_prompt.strip(),
        "camera_note": parsed.camera_note.strip(),
    }
    if shot_uid:
        result["shot_uid"] = shot_uid
    return result


def shot_signature(clip: dict[str, Any]) -> str:
    keys = (
        "mode", "duration_seconds", "continuity", "first_frame_asset", "last_frame_asset",
        "start_from_video_end", "ref_image_assets", "ref_video_assets",
        "ref_video_trim", "ref_video_mute", "ref_video_start", "ref_video_end",
        "ref_audio_assets", "audio_mode", "dialogue", "base_prompt", "camera_note",
    )
    return json.dumps({k: clip.get(k) for k in keys}, sort_keys=True, ensure_ascii=False)


def merge_agent_clips(
    existing_clips: list[dict[str, Any]],
    new_specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge edited/generated shot specs while preserving already-rendered takes for unchanged shots."""
    by_uid = {c["shot_uid"]: c for c in existing_clips if c.get("shot_uid")}
    prev_pred_file: dict[str, str | None] = {}
    for pos, c in enumerate(existing_clips):
        if c.get("shot_uid"):
            prev_pred_file[c["shot_uid"]] = existing_clips[pos - 1].get("file") if pos > 0 else None
    used_prev: set[int] = set()
    merged: list[dict[str, Any]] = []

    for idx, spec in enumerate(new_specs):
        spec_uid = spec.get("shot_uid")
        prev: dict[str, Any] | None = None
        if spec_uid and spec_uid in by_uid and id(by_uid[spec_uid]) not in used_prev:
            prev = by_uid[spec_uid]
        elif not spec_uid and idx < len(existing_clips) and id(existing_clips[idx]) not in used_prev:
            cand = existing_clips[idx]
            if shot_signature(cand) == shot_signature(spec) or len(existing_clips) == len(new_specs):
                prev = cand
        if prev is not None:
            used_prev.add(id(prev))
        uid = (prev.get("shot_uid") if prev and prev.get("shot_uid") else None) or spec_uid or uuid4().hex[:12]

        if prev is not None and shot_signature(prev) == shot_signature(spec):
            kept = dict(prev)
            kept.update(spec)
            kept["shot_uid"] = uid
            merged.append(kept)
        else:
            clip = dict(spec)
            clip.update({
                "shot_uid": uid,
                "prompt": "",
                "writer": None,
                "status": "planned",
                "error": "",
                "progress": "",
                "seed": prev.get("seed") if prev else random.randrange(1 << 31),
                "takes": list(prev.get("takes", [])) if prev else [],
                "selected_take": None,
                "keyframe_candidates": dict(prev.get("keyframe_candidates", {})) if prev and prev.get("keyframe_candidates") else {},
            })
            merged.append(clip)

    # Propagate chain_stale when a predecessor shot was edited/cleared or swapped before a chained shot.
    for idx in range(1, len(merged)):
        cur = merged[idx]
        if cur.get("continuity") == "chain_prev_last_frame" and cur.get("file"):
            cur_pred_file = merged[idx - 1].get("file")
            old_pred = prev_pred_file.get(cur.get("shot_uid", ""), cur_pred_file)
            if not cur_pred_file or cur_pred_file != old_pred:
                cur["chain_stale"] = True
    return merged


MENTION_TOKEN_RE = re.compile(r"\[\[asset:([A-Za-z0-9_-]+)(?:\|([^\]]*))?\]\]")
_LEGACY_LABEL_RE = re.compile(r"@(Picture|Video|Audio)\s*(\d+)", re.IGNORECASE)


def _format_asset_anchor(asset: dict[str, Any]) -> str:
    kind_cn = {"image": "图片", "video": "视频", "audio": "音频"}.get(asset.get("kind", "image"), "素材")
    extra = f", {asset['duration']:.1f}s" if isinstance(asset.get("duration"), (int, float)) else ""
    return f"[{asset['label']} | id={asset['id']} | {kind_cn} \"{asset['name']}\"{extra}]"


def translate_user_mentions(
    raw_message: str,
    mentions: list[dict[str, Any]] | None,
    assets: list[dict[str, Any]],
) -> tuple[str, list[str]]:
    """Translate inline [[asset:id|name]] pills into unambiguous multimodal anchors for the VLM."""
    assets_by_id = {a["id"]: a for a in assets}
    mentioned_ids: list[str] = []

    def _record(aid: str) -> None:
        if aid in assets_by_id and aid not in mentioned_ids:
            mentioned_ids.append(aid)

    def _replace_token(match: re.Match[str]) -> str:
        aid = match.group(1)
        fallback_name = (match.group(2) or "").strip()
        asset = assets_by_id.get(aid)
        if asset is not None:
            _record(aid)
            return _format_asset_anchor(asset)
        return f"@{fallback_name or aid}"

    translated = MENTION_TOKEN_RE.sub(_replace_token, raw_message or "")

    # Also detect plain-text @Picture N / @Video N / @Audio N references for API callers.
    for m in _LEGACY_LABEL_RE.finditer(translated):
        kind_word = m.group(1).lower()
        expected_kind = "image" if kind_word == "picture" else kind_word
        resolved = resolve_asset_id(m.group(0), assets, expected_kind)
        if resolved:
            _record(resolved)

    for item in (mentions or []):
        aid = item.get("asset_id") if isinstance(item, dict) else getattr(item, "asset_id", None)
        if aid:
            _record(str(aid))

    return translated.strip(), mentioned_ids


def _build_asset_manifest(assets: list[dict[str, Any]]) -> str:
    if not assets:
        return "No uploaded assets yet (pure text-to-video / multi-shot creation)."
    compact = len(assets) > 25
    lines = []
    for a in assets:
        meta = []
        if a.get("width") and a.get("height"):
            meta.append(f"{a['width']}x{a['height']}")
        if a.get("duration"):
            meta.append(f"{a['duration']:.1f}s")
        if a.get("audio") is True:
            meta.append("has_audio")
        note = f" — {a['note']}" if a.get("note") else ""
        meta_s = f" ({', '.join(meta)})" if meta else ""
        if compact:
            lines.append(f"- {a['label']} [{a['id']}, {a['kind']}, \"{a['name']}\"]{meta_s}{note}")
        else:
            lines.append(f"- {a['label']} [id={a['id']}, kind={a['kind']}, file=\"{a['name']}\"]{meta_s}{note}")
    return "\n".join(lines)


def _director_system_prompt(project: dict[str, Any]) -> str:
    w, h = project["canvas"]
    sound = project.get("sound_enabled") is not False
    target_dur = int(project.get("target_duration") or 0)
    if target_dur <= 0:
        duration_rule = (
            "Target total duration: Smart Auto — choose natural shot count and per-shot `duration_seconds` (integer 3..10) "
            "matching the user's request (single clear moment → 1 focused shot; multi-beat story → 2–5 shots)."
        )
    elif target_dur <= 10:
        duration_rule = (
            f"Target total duration: ~{target_dur} seconds total. Unless the user explicitly requests multiple cuts, "
            f"prefer 1 focused shot with `duration_seconds={target_dur}` (or 2 short shots whose `duration_seconds` sum to {target_dur})."
        )
    else:
        suggested_shots = max(2, min(8, round(target_dur / 5.0)))
        duration_rule = (
            f"Target total duration: ~{target_dur} seconds total across multiple chained shots "
            f"(recommend ~{suggested_shots} shots, each `duration_seconds` 3..10, so sum(duration_seconds) ≈ {target_dur}s; "
            "use `continuity='chain_prev_last_frame'` for continuous visual flow across shots)."
        )
    preset = (project.get("director_preset") or "general").strip().lower()
    preset_block = ""
    if preset == "combat":
        preset_block = (
            "\nACTIVE DIRECTOR PRESET — COMBAT & FIGHTING-GAME ACTION (HIGH PRIORITY):\n"
            "- Split combat exchanges into tight, punchy 3–4 second SINGLE-CAMERA shots (NEVER cram 3+ multi-angle cuts into a single 5s shot!).\n"
            "- Follow arcade/anime fighting cut grammar: (a) medium-close windup & launch (waist/thigh-up so fighters fill 65–85% of frame height), "
            "(b) tight impact close-up (e.g. fist driving into midsection with visible compression, fabric ripples, sweat spray, brief hit-stop), "
            "(c) dramatic facial reaction close-up or knockdown collapse.\n"
            "- NEVER pull the camera into a distant full-street wide shot where faces shrink to tiny unreadable pixels unless the user explicitly demands an establishing shot.\n"
            "- Prefer clean hard film cuts (`continuity='independent'`) between distinct strike angles instead of rubbery chained morphs.\n"
            "- Write each shot's `base_prompt` with an unambiguous opening pose and exact point of contact so optional keyframe still generation can anchor the shot cleanly.\n"
        )
    elif preset == "closeup":
        preset_block = (
            "\nACTIVE DIRECTOR PRESET — CLOSE-UP & INTIMATE CHARACTER INTERACTION (HIGH PRIORITY):\n"
            "- Favor medium-close and close-up framing so faces, eyes, hair, and hands fill the frame with high detail.\n"
            "- Keep two-person contact (embrace, kissing, gripping, confrontation, restraint scenes) controlled, steady, and anatomically clear—avoid chaotic fast thrashing that causes facial merging or limb clipping.\n"
            "- Focus on micro-expressions, eye contact, breathing rhythm, subtle hair/fabric motion, and moody lighting.\n"
            "- Write each shot's `base_prompt` with a clear opening composition so optional keyframe still generation can lock faces and art style before animating.\n"
        )

    return (
        "You are an elite multimodal AI Film Director for a local MiniMax-H3 video creation studio.\n"
        "The user chats with you in natural language and uses inline asset mentions such as "
        "`[@Picture 1 | id=... | 图片 \"robot.png\"]`, `[@Video 1 | id=... | 视频 \"ref.mp4\"]`, or `[@Audio 1 | id=... | 音频 \"bgm.wav\"]` "
        "to tell you exactly what role each uploaded file should play.\n\n"
        f"Project canvas: {w}x{h} @ 24 fps. Sound enabled: {sound}.\n"
        f"{duration_rule}\n"
        f"{preset_block}"
        "Available per-shot MiniMax H3 modes (each shot is 3–10 seconds, rendered sequentially and joined into one final film):\n"
        "1. `t2v`: Pure text-to-video (no visual assets bound).\n"
        "2. `fl2v`: First-frame and/or last-frame anchored shot (can also start from an uploaded video's exact final frame via `start_from_video_end`, or seamlessly chain from previous shot's last frame via `continuity='chain_prev_last_frame'`).\n"
        "3. `ref2v_image`: Reference-image/audio generation (1–6 `ref_image_assets` and/or `ref_audio_assets`; can ALSO combine with `first_frame_asset`, `start_from_video_end`, or `continuity='chain_prev_last_frame'` to preserve subject identity across chained/continued shots!).\n"
        "4. `ref2v_video`: Reference-video generation (`ref_video_assets` for camera trajectory / motion / editing + optional 1–6 `ref_image_assets` / `ref_audio_assets`; supports `ref_video_trim='head'|'tail'` and `ref_video_mute=true|false`).\n\n"
        "Critical `@` Mention → MiniMax H3 Role Translation Rules:\n"
        "- Animating directly from an image's exact composition (e.g., \"[@Picture 1] 这个机器人飞升了\", \"从 [@Picture 1] 开始\", \"[@Picture 1] 作为首帧\") → use `fl2v` with `first_frame_asset=<id>`.\n"
        "- Transitioning between two concrete frames (\"从 [@Picture 1] 到 [@Picture 2]\", \"首帧/尾帧\") → use `fl2v` with `first_frame_asset=<id1>`, `last_frame_asset=<id2>`, and **`ref_image_assets=[]`**.\n"
        "- CRITICAL ANTI-GHOSTING RULE for sequential keyframe sets (e.g., 001..004, 007..010): NEVER stuff intermediate action keyframes (like 002, 003) into `ref_image_assets` when a shot already has `first_frame_asset` and `last_frame_asset`! H3 treats `ref_image_assets` as timeless appearance sheets (NOT timed middle keyframes), so stuffing intermediate poses into `ref_image_assets` causes ghosting/swirl artifacts and forces 4-step Ref2VA instead of crisp 8-step FL2VA. Instead, split multi-beat sequential keyframes into consecutive clean `fl2v` shots (e.g. 001→002, 002→003, 003→004, or crisp 2-frame beats with `ref_image_assets=[]`)!\n"
        "- Reusing characters, outfits, or scenes in new framing or across multiple shots (\"[@Picture 1] 做主角\", \"穿着 [@Picture 2] 的衣服\", \"在 [@Picture 3] 场景里\") → use `ref2v_image` with `ref_image_assets=[...]` (up to 6 images per shot — NEVER silently omit explicitly `@`-mentioned characters or scenes!).\n"
        "- CRITICAL VIDEO CONTINUATION RULE (\"接续 [@Video 1] 之后生成\", \"延续 [@Video 1] 结尾\"): To continue seamlessly AFTER an uploaded video, bind `start_from_video_end=<video_id>` on Shot 1 so H3 anchors on the exact final frame of `@Video 1` at 0.00s! Do NOT bind a long multi-shot video (>8s) into `ref_video_assets` when character/scene `ref_image_assets` are already supplied, as multi-shot reference videos dilute character sheets and leak unrelated early shots/audio. If you DO attach `ref_video_assets` for continuation, set `ref_video_trim='tail'` (uses the final ~6s instead of the opening 12s) and `ref_video_mute=true` unless the user explicitly wants original video audio reused.\n"
        "- Copying camera trajectory, pacing, motion, or editing a video (\"动作/运镜参考 [@Video 1]\", \"复刻 [@Video 1]\") → use `ref2v_video` with `ref_video_assets=[<id>]`. Whenever `@Video 1` is referenced purely for visual motion/camera/style (NOT copying its original speech or SFX), set `ref_video_mute=true` so unrelated audio from `@Video 1` does not leak into newly generated sound!\n"
        "- Using audio for voice timbre / ambience / music inspiration (\"声音/声线/氛围参考 [@Audio 1]\") → `ref_audio_assets=[<id>]` with `audio_mode='generate'`; keeping/reusing the exact original track (\"保留 [@Audio 1] 原声/原配乐\") → `ref_audio_assets=[<id>]` with `audio_mode='forced'`.\n"
        "- For high-energy combat/action shots, keep each 5-second shot focused on ONE coherent camera framing and 1–2 crisp decisive moves rather than packing 3+ complex combo beats and mid-shot hard cuts into 5 seconds.\n"
        "- If the user attached assets without explicitly typing `@`, inspect them and bind them intelligently where relevant instead of ignoring them.\n\n"
        "General Directing Rules:\n"
        "- Inspect EVERY attached image and sampled video frame carefully before planning. Never invent assets that were not uploaded.\n"
        "- Action-Actor Attribution Rule: Infer which subject acts vs stays passive by comparing actual changes in position, orientation, and posture across start/end frames together with the user's brief—never guess intent from a single static pose alone. When multiple visually similar subjects appear, distinguish the active subject from bystanders by exact screen position.\n"
        "- Keep motion crisp and clean: do NOT ask for artificial 'motion blur' or 'dynamic blur streaks' unless the user explicitly requested blur.\n"
        "- Reference assets strictly by their exact `id` from the asset manifest.\n"
        "- Match shot count to the user's request: if the user describes a single clear moment (e.g., \"[@Picture 1] 这个机器人飞升了\"), create 1 focused shot (or 2–5 shots if they ask for a story / multi-shot short film).\n"
        "- Use `continuity='chain_prev_last_frame'` ONLY when Shot k truly continues the exact same camera space and action from Shot k-1's end frame. If Shot k switches to a different angle, framing, or major pose change, set `continuity='independent'` (clean film cut) to avoid rubbery morphing artifacts!\n"
        "- For `fl2v` shots with BOTH a start frame (or chained start) and a `last_frame_asset`, pick a compact duration (typically 3–4 seconds for a single transition) so motion stays fluid right up to the final frame without arriving early and stalling.\n"
        "- Choose natural variable `duration_seconds` (integer 3..10) per shot.\n"
        "- If speech/dialogue is requested, place exact spoken words with language tag in `dialogue` (e.g., `[Chinese] 今晚的雨真大。` or `[English] Let's go.`).\n"
        "- When modifying an existing storyboard based on follow-up instructions, preserve untouched shots faithfully and only update what the user asked.\n"
        "- Respond concisely in Chinese in `director_reply`, `title`, `logline`, and shot `title`, clearly stating how each mentioned asset is assigned; write vivid cinematic `base_prompt` and `visual_style_bible`."
    )


async def _build_visual_evidence_parts(
    assets: list[dict[str, Any]],
    folder: Path,
    mentioned_ids: list[str],
) -> list[dict[str, Any]]:
    """Build context-budgeted visual parts for Qwen3.8-27B (supports up to 100 assets within 16k ctx)."""
    parts: list[dict[str, Any]] = []
    mentioned_set = set(mentioned_ids)
    img_assets = [a for a in assets if a.get("kind") == "image"]
    img_count = len(img_assets)

    if img_count <= 6:
        for a in img_assets:
            p = folder / a["file"]
            if p.is_file():
                uri = await asyncio.to_thread(vlm_runtime.encode_image, p, 1024, 88)
                parts.append({"type": "text", "text": f"{a['label']} (id={a['id']}, note={a.get('note') or a['name']})"})
                parts.append({"type": "image_url", "image_url": {"url": uri}})
    else:
        # High-clarity close-ups for up to 4 explicitly @-mentioned images so details stay sharp even in 100-asset libraries.
        mentioned_imgs = [a for a in img_assets if a["id"] in mentioned_set][:4]
        focus_edge = 896 if img_count <= 16 else (768 if img_count <= 30 else 640)
        for a in mentioned_imgs:
            p = folder / a["file"]
            if p.is_file():
                uri = await asyncio.to_thread(vlm_runtime.encode_image, p, focus_edge, 86)
                parts.append({"type": "text", "text": f"Focused @-mentioned {a['label']} (id={a['id']}, file=\"{a['name']}\"):"})
                parts.append({"type": "image_url", "image_url": {"url": uri}})

        # Adaptive contact sheets covering the full image library cleanly within the 16k VLM token budget.
        paths = [folder / a["file"] for a in img_assets if (folder / a["file"]).is_file()]
        if img_count <= 16:
            cols, cell_size, max_per_sheet, quality = 4, (320 if mentioned_imgs else 384), 16, 86
        elif img_count <= 48:
            cols, cell_size, max_per_sheet, quality = 5, 224, 25, 84
        else:
            cols, cell_size, max_per_sheet, quality = 6, 180, 36, 82

        sheets = await asyncio.to_thread(
            vlm_runtime.build_contact_sheets,
            paths,
            cols=cols,
            cell_size=cell_size,
            max_per_sheet=max_per_sheet,
            label_prefix="P",
            start_index=1,
            quality=quality,
        )
        for indices, uri in sheets:
            parts.append({"type": "text", "text": f"Reference images contact sheet @Picture {indices[0]}..{indices[-1]}:"})
            parts.append({"type": "image_url", "image_url": {"url": uri}})

    video_assets = [a for a in assets if a.get("kind") == "video"]
    if video_assets:
        vid_edge = 640 if len(video_assets) <= 2 else 448
        # Prioritize explicitly @-mentioned videos when many videos are uploaded.
        ordered_videos = (
            [a for a in video_assets if a["id"] in mentioned_set]
            + [a for a in video_assets if a["id"] not in mentioned_set]
        )
        for idx, a in enumerate(ordered_videos):
            frames = [folder / rel for rel in (a.get("sample_frames") or []) if (folder / rel).is_file()]
            end_rel = a.get("end_frame")
            end_path = (folder / end_rel) if end_rel else None
            if end_path is not None and end_path.is_file():
                if len(frames) >= 3:
                    frames[-1] = end_path
                else:
                    frames.append(end_path)
            if not frames:
                continue
            if idx < 4:
                chosen = frames[:3]
                parts.append({
                    "type": "text",
                    "text": f"{a['label']} (id={a['id']}, {a.get('duration', 0):.1f}s, note={a.get('note') or a['name']}) — {len(chosen)} sampled frames (start/middle/end):",
                })
                for p in chosen:
                    uri = await asyncio.to_thread(vlm_runtime.encode_image, p, vid_edge, 84)
                    parts.append({"type": "image_url", "image_url": {"url": uri}})
            elif idx < 10:
                mid = frames[len(frames) // 2]
                uri = await asyncio.to_thread(vlm_runtime.encode_image, mid, 384, 82)
                parts.append({"type": "text", "text": f"{a['label']} (id={a['id']}, {a.get('duration', 0):.1f}s) — middle keyframe:"})
                parts.append({"type": "image_url", "image_url": {"url": uri}})
    return parts


async def direct_turn(
    vlm: vlm_runtime.VLMRuntime,
    project: dict[str, Any],
    folder: Path,
    user_message: str,
    *,
    mentions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one conversational turn with the local Agent Director and return sanitized storyboard + reply."""
    assets = project.get("assets") or []
    manifest = _build_asset_manifest(assets)
    translated_msg, mentioned_ids = translate_user_mentions(user_message, mentions, assets)

    current_shots = [
        {
            "index": c["index"],
            "title": c.get("title", f"镜头 {c['index'] + 1}"),
            "mode": c.get("mode", "t2v"),
            "duration_seconds": c.get("duration_seconds", c.get("seconds", 5)),
            "continuity": c.get("continuity", "independent"),
            "first_frame_asset": c.get("first_frame_asset"),
            "last_frame_asset": c.get("last_frame_asset"),
            "start_from_video_end": c.get("start_from_video_end"),
            "ref_image_assets": c.get("ref_image_assets", []),
            "ref_video_assets": c.get("ref_video_assets", []),
            "ref_video_trim": c.get("ref_video_trim", "head"),
            "ref_video_mute": bool(c.get("ref_video_mute", False)),
            "ref_audio_assets": c.get("ref_audio_assets", []),
            "audio_mode": c.get("audio_mode", "generate"),
            "dialogue": c.get("dialogue", ""),
            "base_prompt": c.get("base_prompt", ""),
            "camera_note": c.get("camera_note", ""),
        }
        for c in (project.get("clips") or [])
    ]

    # Exclude the latest user turn already appended to agent_chat if identical to current user_message
    prior_turns = list(project.get("agent_chat") or [])
    if prior_turns and prior_turns[-1].get("role") == "user" and prior_turns[-1].get("text", "").strip() == user_message.strip():
        prior_turns = prior_turns[:-1]

    history_lines = []
    for turn in prior_turns[-8:]:
        role = "用户" if turn.get("role") == "user" else "导演"
        t_text = turn.get("text", "")
        if turn.get("role") == "user":
            t_text, _ = translate_user_mentions(t_text, turn.get("mentions"), assets)
        history_lines.append(f"{role}: {t_text[:500]}")
    history_block = ("\nRecent conversation:\n" + "\n".join(history_lines)) if history_lines else ""

    storyboard_block = (
        "\nCurrent editable storyboard JSON (reflects latest user manual edits):\n"
        + json.dumps(current_shots, ensure_ascii=False)
        if current_shots
        else "\nNo shots planned yet — create the initial storyboard matching the user's request."
    )

    mention_hint_lines = []
    if mentioned_ids:
        assets_by_id = {a["id"]: a for a in assets}
        mention_hint_lines.append(
            "Explicitly @-mentioned assets in this instruction: "
            + ", ".join(_format_asset_anchor(assets_by_id[aid]) for aid in mentioned_ids if aid in assets_by_id)
        )
    unmentioned = [a for a in assets if a["id"] not in set(mentioned_ids)]
    if unmentioned:
        mention_hint_lines.append(
            "Other attached workspace assets (not explicitly @-mentioned, use if relevant to the scene): "
            + ", ".join(_format_asset_anchor(a) for a in unmentioned)
        )
    mention_block = ("\n" + "\n".join(mention_hint_lines)) if mention_hint_lines else ""

    user_parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Uploaded Asset Manifest:\n{manifest}"
                f"{mention_block}"
                f"{storyboard_block}"
                f"{history_block}\n\n"
                f"Latest User Instruction (with translated inline @ mentions):\n{translated_msg}"
            ),
        }
    ]

    # Attach context-budgeted visual evidence for uploaded images and videos so Qwen3.8-27B truly sees every asset.
    user_parts.extend(await _build_visual_evidence_parts(assets, folder, mentioned_ids))

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": _director_system_prompt(project)},
        {"role": "user", "content": user_parts},
    ]

    schema = AgentStoryboard.model_json_schema()
    shot_def = (schema.get("$defs") or {}).get("AgentShot")
    if isinstance(shot_def, dict) and isinstance(shot_def.get("properties"), dict):
        shot_def["required"] = list(shot_def["properties"].keys())

    raw = await vlm.chat(
        messages,
        temperature=0.3,
        max_tokens=3600,
        json_schema=schema,
        schema_name="agent_storyboard",
        enable_thinking=False,
    )
    board = AgentStoryboard.model_validate_json(raw)
    sound_enabled = project.get("sound_enabled") is not False
    sanitized_shots = [
        sanitize_shot(s.model_dump(), idx, assets, sound_enabled=sound_enabled, from_director=True)
        for idx, s in enumerate(board.shots)
    ]
    return {
        "title": board.title.strip()[:48],
        "director_reply": board.director_reply.strip(),
        "logline": board.logline.strip(),
        "visual_style_bible": board.visual_style_bible.strip(),
        "shots": sanitized_shots,
    }

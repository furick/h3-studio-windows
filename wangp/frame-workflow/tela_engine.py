"""Async HTTP client for the local sfumato tela gateway (127.0.0.1:8765)."""
from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

import httpx

import engine
import planner

TELA_SERVER_PORT = int(os.environ.get("TELA_SERVER_PORT", "8765"))
TELA_BASE = f"http://127.0.0.1:{TELA_SERVER_PORT}"
DEFAULT_PRECISION = os.environ.get("TELA_DEFAULT_PRECISION", "int8")
TELA_ERROR = "本地 TELA 服务未就绪。请确认 Tela 服务已启动（127.0.0.1:8765）后重试。"

FL2V_KNOTS = "1.0,0.976744,0.947368,0.909091,0.857143,0.782609,0.666667,0.461538,0.0"
FL2V_LORA = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
REF2V_LORA = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"
ANYFLOW2_REF2V_LORA = "anyflow2_h3_ref2va_33b_4step_bf16.safetensors"
PIKA_FLEX_LORA = "pika_h3_flex_ref2va_v1_bf16.safetensors"
PIKA_FLEX_KNOTS = "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0"

TELA_MODELS_DIR = Path(os.environ.get("TELA_MODELS") or r"D:\Projects\video_gen\tela\models")
COMFYUI_MODELS_DIR = Path(
    os.environ.get("COMFYUI_MODELS")
    or r"D:\Projects\video_gen\comfyui\ComfyUI_windows_portable\ComfyUI\models"
)
H3_IMAGE_CHECKPOINTS = (
    "minimax_h3_image_pruned_int8_convrot.safetensors",
    "minimax-h3-image-int4.safetensors",
)
VALID_REF2V_PROFILES = {"fast", "balanced", "pika", "hq"}

CHECKPOINTS = {
    "int8": {
        "fl2va": "MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors",
        "ref2va": "MiniMax-H3-Ref2VA-pruned_rank8_int8_convrot.safetensors",
    },
    "w4a8": {
        "fl2va": "minimax-h3-fl2va-int4.safetensors",
        "ref2va": "minimax-h3-ref2va-int4.safetensors",
    },
}

MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
}


def file_to_data_uri(path: Path) -> str:
    mime = MIME_BY_EXT.get(path.suffix.lower(), "image/png")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def active_precision(project: dict, precision: str | None = None) -> str:
    raw = (precision or project.get("tela_precision") or DEFAULT_PRECISION).strip().lower()
    return raw if raw in CHECKPOINTS else "int8"


def _find_model_file(subdir: str, filename: str) -> Path | None:
    for root in (TELA_MODELS_DIR, COMFYUI_MODELS_DIR):
        p = root / subdir / filename
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None


def _list_model_files(subdir: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for root in (TELA_MODELS_DIR, COMFYUI_MODELS_DIR):
        folder = root / subdir
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and entry.suffix.lower() == ".safetensors" and entry.stat().st_size > 0:
                if entry.name not in seen:
                    seen.add(entry.name)
                    names.append(entry.name)
    return names


def discover_capabilities() -> dict[str, Any]:
    """Read-only scan of installed H3-Image, 2D VAE, and Ref2VA action LoRA weights."""
    diff_models = _list_model_files("diffusion_models")
    loras = _list_model_files("loras")
    vaes = _list_model_files("vae")
    h3_img = next((c for c in H3_IMAGE_CHECKPOINTS if c in diff_models), None)
    if h3_img is None:
        h3_img = next(
            (m for m in diff_models if ("h3_image" in m.lower() or "h3-image" in m.lower()) and "w6a8" not in m.lower()),
            None,
        )
    image_vaes = [v for v in vaes if "image_vae" in v.lower()]
    anyflow2_ready = ANYFLOW2_REF2V_LORA in loras
    pika_ready = PIKA_FLEX_LORA in loras
    return {
        "h3_image_checkpoint": h3_img,
        "h3_image_ready": bool(h3_img),
        "image_vae_ready": bool(image_vaes),
        "image_vaes": image_vaes,
        "anyflow2_ready": anyflow2_ready,
        "pika_flex_ready": pika_ready,
        "balanced_ready": bool(anyflow2_ready or pika_ready),
        "loras": loras,
    }


def active_ref2v_profile(project: dict, *, ref2v_hq: bool | None = None, ref2v_profile: str | None = None) -> str:
    raw = (ref2v_profile or project.get("tela_ref2v_profile") or "").strip().lower()
    if raw in VALID_REF2V_PROFILES:
        return raw
    hq = bool(project.get("tela_ref2v_hq")) if ref2v_hq is None else bool(ref2v_hq)
    return "hq" if hq else "fast"


def _resolve_ref2v_spec(
    prec: str,
    dit_quant: str,
    lora_mode: str,
    profile: str,
    *,
    caps: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prof = profile if profile in VALID_REF2V_PROFILES else "fast"
    if prof == "hq":
        return {
            "checkpoint": CHECKPOINTS[prec]["ref2va"],
            "dit_quant": dit_quant,
            "text_quant": "w4a8",
            "lora": "none",
            "sampler": "euler",
            "steps": 20,
            "cfg": 1.0,
            "shift": "12/3",
            "knots": "",
            "ref2v_hq": True,
            "ref2v_profile": "hq",
        }
    info = caps if caps is not None else discover_capabilities()
    if prof == "pika" and info.get("pika_flex_ready"):
        return {
            "checkpoint": CHECKPOINTS[prec]["ref2va"],
            "dit_quant": dit_quant,
            "text_quant": "w4a8",
            "lora": f"{PIKA_FLEX_LORA}:1.0:{lora_mode}",
            "sampler": "lcm",
            "steps": 6,
            "cfg": 1.0,
            "shift": "12/3",
            "knots": PIKA_FLEX_KNOTS,
            "ref2v_hq": False,
            "ref2v_profile": "pika",
        }
    if prof == "balanced":
        if info.get("anyflow2_ready"):
            return {
                "checkpoint": CHECKPOINTS[prec]["ref2va"],
                "dit_quant": dit_quant,
                "text_quant": "w4a8",
                "lora": f"{ANYFLOW2_REF2V_LORA}:1.0:{lora_mode}",
                "sampler": "euler",
                "steps": 6,
                "cfg": 1.0,
                "shift": "12/3",
                "knots": "",
                "ref2v_hq": False,
                "ref2v_profile": "balanced",
            }
        if info.get("pika_flex_ready"):
            return {
                "checkpoint": CHECKPOINTS[prec]["ref2va"],
                "dit_quant": dit_quant,
                "text_quant": "w4a8",
                "lora": f"{PIKA_FLEX_LORA}:1.0:{lora_mode}",
                "sampler": "lcm",
                "steps": 6,
                "cfg": 1.0,
                "shift": "12/3",
                "knots": PIKA_FLEX_KNOTS,
                "ref2v_hq": False,
                "ref2v_profile": "pika",
            }
    return {
        "checkpoint": CHECKPOINTS[prec]["ref2va"],
        "dit_quant": dit_quant,
        "text_quant": "w4a8",
        "lora": f"{REF2V_LORA}:1.0:{lora_mode}",
        "sampler": "res_multistep",
        "steps": 4,
        "cfg": 1.0,
        "shift": "12/3",
        "knots": "",
        "ref2v_hq": False,
        "ref2v_profile": "fast",
    }


def route_spec(
    plan: planner.Plan,
    precision: str,
    *,
    ref2v_hq: bool = False,
    ref2v_profile: str | None = None,
) -> dict[str, Any]:
    prec = precision if precision in CHECKPOINTS else "int8"
    dit_quant = "w4a8" if prec == "w4a8" else "int8"
    lora_mode = "branch" if prec == "w4a8" else "fold"
    if plan.route == "reference":
        prof = ref2v_profile if ref2v_profile in VALID_REF2V_PROFILES else ("hq" if ref2v_hq else "fast")
        return _resolve_ref2v_spec(prec, dit_quant, lora_mode, prof)
    return {
        "checkpoint": CHECKPOINTS[prec]["fl2va"],
        "dit_quant": dit_quant,
        "text_quant": "w4a8",
        "lora": f"{FL2V_LORA}:1.0:{lora_mode}",
        "sampler": "euler",
        "steps": 8,
        "cfg": 1.0,
        "shift": "6/3",
        "knots": FL2V_KNOTS,
        "ref2v_hq": False,
        "ref2v_profile": "fl2v",
    }


def _profile_badge(spec: dict[str, Any]) -> str:
    prof = spec.get("ref2v_profile")
    if prof == "hq" or spec.get("ref2v_hq"):
        return " · HQ 20步"
    if prof == "balanced":
        return " · AnyFlow 6步"
    if prof == "pika":
        return " · Pika 6步"
    return ""


def take_summary(project: dict, clip: dict, seed: int, *, precision: str | None = None) -> dict[str, Any]:
    plan = planner.Plan.model_validate(clip["plan"]).check(clip["index"], len(project.get("images") or []) or None)
    prec = active_precision(project, precision)
    prof = active_ref2v_profile(project)
    spec = route_spec(plan, prec, ref2v_hq=(prof == "hq"), ref2v_profile=prof)
    width, height = project["canvas"]
    secs = engine.clip_seconds(project, clip)
    hq_tag = _profile_badge(spec)
    return {
        "backend": "tela",
        "model_type": f"TELA {prec.upper()}{hq_tag} · {Path(spec['checkpoint']).stem}",
        "checkpoint": spec["checkpoint"],
        "tela_precision": prec,
        "tela_spark": bool(project.get("tela_spark")),
        "tela_ref2v_hq": bool(spec.get("ref2v_hq")),
        "tela_ref2v_profile": spec.get("ref2v_profile", prof),
        "resolution": f"{width}x{height}",
        "seconds": secs,
        "video_length": engine.video_frames(secs),
        "num_inference_steps": spec["steps"],
        "seed": seed,
    }


def build_payload(
    project: dict,
    clip: dict,
    base_dir: Path,
    prompt: str,
    seed: int,
    *,
    precision: str | None = None,
) -> dict[str, Any]:
    plan = planner.Plan.model_validate(clip["plan"]).check(clip["index"], len(project.get("images") or []) or None)
    prec = active_precision(project, precision)
    prof = active_ref2v_profile(project)
    spec = route_spec(plan, prec, ref2v_hq=(prof == "hq"), ref2v_profile=prof)
    width, height = project["canvas"]
    secs = engine.clip_seconds(project, clip)
    frames = engine.video_frames(secs)
    spark = "on" if project.get("tela_spark") else "off"
    audio = "none" if project.get("sound_enabled") is False else "generate"

    options = [
        f"sampler={spec['sampler']}",
        f"shift={spec['shift']}",
        f"spark={spark}",
    ]
    if spec["knots"]:
        options.append(f"knots={spec['knots']}")

    payload: dict[str, Any] = {
        "model": spec["checkpoint"],
        "quant": [f"dit={spec['dit_quant']}", f"text={spec['text_quant']}", "vae-video-dec=int8"],
        "lora": spec["lora"],
        "prompt": prompt,
        "size": f"{width}x{height}",
        "frames": frames,
        "seed": int(seed),
        "cfg": spec["cfg"],
        "audio": audio,
        "options": options,
    }
    if not spec["knots"]:
        payload["steps"] = spec["steps"]

    def image_uri(idx: int) -> str:
        asset = project["images"][idx]
        return file_to_data_uri(base_dir / asset["thumbnail"])

    if plan.start is not None:
        payload["first_frame"] = image_uri(plan.start)
    if plan.end is not None:
        payload["last_frame"] = image_uri(plan.end)
    if plan.route == "reference" and plan.refs:
        payload["refs"] = [image_uri(i) for i in plan.refs]
    return payload


def agent_route_spec(
    clip: dict[str, Any],
    precision: str,
    *,
    ref2v_hq: bool = False,
    ref2v_profile: str | None = None,
) -> dict[str, Any]:
    prec = precision if precision in CHECKPOINTS else "int8"
    dit_quant = "w4a8" if prec == "w4a8" else "int8"
    lora_mode = "branch" if prec == "w4a8" else "fold"
    is_ref = (
        clip.get("mode") in ("ref2v_image", "ref2v_video")
        or bool(clip.get("ref_image_assets") or clip.get("ref_video_assets") or clip.get("ref_audio_assets"))
    )
    if is_ref:
        prof = ref2v_profile if ref2v_profile in VALID_REF2V_PROFILES else ("hq" if ref2v_hq else "fast")
        spec = _resolve_ref2v_spec(prec, dit_quant, lora_mode, prof)
        spec["is_ref2va"] = True
        return spec
    return {
        "checkpoint": CHECKPOINTS[prec]["fl2va"],
        "dit_quant": dit_quant,
        "text_quant": "w4a8",
        "lora": f"{FL2V_LORA}:1.0:{lora_mode}",
        "sampler": "euler",
        "steps": 8,
        "cfg": 1.0,
        "shift": "6/3",
        "knots": FL2V_KNOTS,
        "is_ref2va": False,
        "ref2v_hq": False,
        "ref2v_profile": "fl2v",
    }


def agent_take_summary(project: dict, clip: dict, seed: int, *, precision: str | None = None) -> dict[str, Any]:
    prec = active_precision(project, precision)
    prof = active_ref2v_profile(project)
    spec = agent_route_spec(clip, prec, ref2v_hq=(prof == "hq"), ref2v_profile=prof)
    width, height = project["canvas"]
    secs = engine.clip_seconds(project, clip)
    hq_tag = _profile_badge(spec)
    return {
        "backend": "tela",
        "model_type": f"TELA {prec.upper()}{hq_tag} · {Path(spec['checkpoint']).stem}",
        "checkpoint": spec["checkpoint"],
        "tela_precision": prec,
        "tela_spark": bool(project.get("tela_spark")),
        "tela_ref2v_hq": bool(spec.get("ref2v_hq")),
        "tela_ref2v_profile": spec.get("ref2v_profile", prof),
        "resolution": f"{width}x{height}",
        "seconds": secs,
        "video_length": engine.video_frames(secs),
        "num_inference_steps": spec["steps"],
        "seed": seed,
    }


def build_agent_payload(
    project: dict,
    clip: dict,
    base_dir: Path,
    prompt: str,
    seed: int,
    *,
    chained_first_frame: Path | None = None,
    start_frame_override: Path | None = None,
    resolved_ref_videos: list[Path] | None = None,
    precision: str | None = None,
) -> dict[str, Any]:
    prec = active_precision(project, precision)
    prof = active_ref2v_profile(project)
    spec = agent_route_spec(clip, prec, ref2v_hq=(prof == "hq"), ref2v_profile=prof)
    width, height = project["canvas"]
    secs = engine.clip_seconds(project, clip)
    frames = engine.video_frames(secs)
    spark = "on" if project.get("tela_spark") else "off"

    audio_mode = clip.get("audio_mode", "generate")
    if project.get("sound_enabled") is False or audio_mode == "none":
        audio = "none"
    elif audio_mode == "forced" and clip.get("ref_audio_assets"):
        audio = "forced"
    else:
        audio = "generate"

    options = [
        f"sampler={spec['sampler']}",
        f"shift={spec['shift']}",
        f"spark={spark}",
    ]
    if spec["knots"]:
        options.append(f"knots={spec['knots']}")

    payload: dict[str, Any] = {
        "model": spec["checkpoint"],
        "quant": [f"dit={spec['dit_quant']}", f"text={spec['text_quant']}", "vae-video-dec=int8"],
        "lora": spec["lora"],
        "prompt": prompt,
        "size": f"{width}x{height}",
        "frames": frames,
        "seed": int(seed),
        "cfg": spec["cfg"],
        "audio": audio,
        "options": options,
    }
    if not spec["knots"]:
        payload["steps"] = spec["steps"]

    assets_by_id = {a["id"]: a for a in (project.get("assets") or [])}

    if chained_first_frame is not None and chained_first_frame.is_file():
        payload["first_frame"] = file_to_data_uri(chained_first_frame)
    elif start_frame_override is not None and start_frame_override.is_file():
        payload["first_frame"] = file_to_data_uri(start_frame_override)
    elif clip.get("start_from_video_end") and clip["start_from_video_end"] in assets_by_id:
        asset = assets_by_id[clip["start_from_video_end"]]
        end_rel = asset.get("end_frame")
        if end_rel and (base_dir / end_rel).is_file():
            payload["first_frame"] = file_to_data_uri(base_dir / end_rel)
    elif clip.get("first_frame_asset") and clip["first_frame_asset"] in assets_by_id:
        asset = assets_by_id[clip["first_frame_asset"]]
        payload["first_frame"] = file_to_data_uri(base_dir / asset["file"])

    if clip.get("last_frame_asset") and clip["last_frame_asset"] in assets_by_id:
        asset = assets_by_id[clip["last_frame_asset"]]
        payload["last_frame"] = file_to_data_uri(base_dir / asset["file"])

    refs: list[str] = []
    for aid in (clip.get("ref_image_assets") or []):
        asset = assets_by_id.get(aid)
        if asset:
            refs.append(file_to_data_uri(base_dir / asset["file"]))
    if resolved_ref_videos is not None:
        for vid_path in resolved_ref_videos:
            if vid_path.is_file():
                refs.append(file_to_data_uri(vid_path))
    else:
        for aid in (clip.get("ref_video_assets") or []):
            asset = assets_by_id.get(aid)
            if asset:
                refs.append(file_to_data_uri(base_dir / (asset.get("ref_file") or asset["file"])))
    for aid in (clip.get("ref_audio_assets") or []):
        asset = assets_by_id.get(aid)
        if asset:
            refs.append(file_to_data_uri(base_dir / (asset.get("ref_file") or asset["file"])))
    if refs:
        payload["refs"] = refs
    return payload


def _round32(val: float) -> int:
    return max(256, int(round(val / 32.0)) * 32)


def _keyframe_render_size(canvas_w: int, canvas_h: int, *, is_h3_image: bool) -> tuple[int, int]:
    ratio = max(0.25, min(4.0, float(canvas_w) / max(1.0, float(canvas_h))))
    target_px = 4_000_000.0 if is_h3_image else max(float(canvas_w * canvas_h), 1_000_000.0)
    rh = _round32((target_px / ratio) ** 0.5)
    rw = _round32(rh * ratio)
    return rw, rh


def build_keyframe_image_payload(
    project: dict,
    prompt: str,
    seed: int,
    *,
    ref_paths: list[Path] | None = None,
    precision: str | None = None,
    caps: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Build a TELA /v1/images/{edits,generations} payload for keyframe still rendering."""
    info = caps if caps is not None else discover_capabilities()
    h3_img_ckpt = info.get("h3_image_checkpoint")
    width, height = project["canvas"]
    uris = [file_to_data_uri(p) for p in (ref_paths or []) if p.is_file()]
    endpoint = "/v1/images/edits" if uris else "/v1/images/generations"

    if h3_img_ckpt:
        dit_quant = "w4a8" if "int4" in h3_img_ckpt.lower() else "int8"
        rw, rh = _keyframe_render_size(width, height, is_h3_image=True)
        payload: dict[str, Any] = {
            "model": h3_img_ckpt,
            "quant": [f"dit={dit_quant}", "text=w4a8"],
            "lora": "none",
            "prompt": prompt,
            "size": f"{rw}x{rh}",
            "seed": int(seed),
            "steps": 6,
            "cfg": 1.0,
            "response_format": "b64_json",
            "options": ["sampler=euler", "image-vae=auto"],
        }
        meta = {
            "engine": "h3_image",
            "checkpoint": h3_img_ckpt,
            "render_size": f"{rw}x{rh}",
            "steps": 6,
            "seed": int(seed),
        }
    else:
        prec = active_precision(project, precision)
        dit_quant = "w4a8" if prec == "w4a8" else "int8"
        lora_mode = "branch" if prec == "w4a8" else "fold"
        rw, rh = _keyframe_render_size(width, height, is_h3_image=False)
        use_pika = bool(info.get("pika_flex_ready"))
        options = ["sampler=lcm", "shift=12/3", f"knots={PIKA_FLEX_KNOTS}", "spark=on"] if use_pika else ["sampler=euler", "shift=3/3", "spark=on"]
        payload = {
            "model": CHECKPOINTS[prec]["ref2va"],
            "quant": [f"dit={dit_quant}", "text=w4a8", "vae-video-dec=int8"],
            "lora": f"{PIKA_FLEX_LORA}:1.0:{lora_mode}" if use_pika else "none",
            "prompt": prompt,
            "size": f"{rw}x{rh}",
            "seed": int(seed),
            "cfg": 1.0,
            "response_format": "b64_json",
            "options": options,
        }
        if not use_pika:
            payload["steps"] = 16
        meta = {
            "engine": "ref2va_fallback",
            "checkpoint": CHECKPOINTS[prec]["ref2va"],
            "render_size": f"{rw}x{rh}",
            "steps": 6 if use_pika else 16,
            "seed": int(seed),
        }

    if uris:
        payload["image"] = uris[0] if len(uris) == 1 else uris
    return payload, endpoint, meta


async def health() -> dict[str, Any]:
    local_caps = discover_capabilities()
    try:
        async with httpx.AsyncClient(base_url=TELA_BASE, timeout=3.0, trust_env=False) as http:
            resp = await http.get("/health")
            resp.raise_for_status()
            data = resp.json()
            return {
                "ready": bool(data.get("ready") or data.get("ok")),
                "version": str(data.get("version") or ""),
                "child_running": bool(data.get("child_running")),
                "message": "",
                "capabilities": local_caps,
            }
    except Exception as exc:
        return {
            "ready": False,
            "version": "",
            "child_running": False,
            "message": str(exc)[:300],
            "capabilities": local_caps,
        }


async def free_vram(*, hard: bool = False) -> bool:
    """Ask local TELA gateway to release VRAM (and optionally host RAM)."""
    try:
        async with httpx.AsyncClient(base_url=TELA_BASE, timeout=15.0, trust_env=False) as http:
            resp = await http.post("/free", params={"hard": "1"} if hard else None)
            return resp.status_code == 200
    except Exception:
        return False


async def cancel_job(job_id: str) -> bool:
    """Immediately cancel a queued or active TELA video job and reclaim VRAM."""
    if not job_id:
        return False
    try:
        async with httpx.AsyncClient(base_url=TELA_BASE, timeout=15.0, trust_env=False) as http:
            resp = await http.post(f"/v1/videos/{job_id}/cancel")
            return resp.status_code < 400
    except Exception:
        return False


class TelaClient:
    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or TELA_BASE).rstrip("/")
        self.http: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "TelaClient":
        self.http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(connect=10.0, read=300.0, write=120.0, pool=10.0),
            trust_env=False,
        )
        return self

    async def __aexit__(self, *_args) -> None:
        if self.http is not None:
            await self.http.aclose()
            self.http = None

    async def submit(self, payload: dict[str, Any]) -> str:
        assert self.http is not None
        resp = await self.http.post("/v1/videos", json=payload, timeout=300.0)
        if resp.status_code >= 400:
            detail = resp.text[:1200]
            raise RuntimeError(f"TELA 提交任务失败（HTTP {resp.status_code}）：{detail}")
        data = resp.json()
        job_id = data.get("id")
        if not job_id:
            raise RuntimeError(f"TELA 未返回有效的任务 ID：{data}")
        return str(job_id)

    async def poll(self, job_id: str) -> dict[str, Any]:
        assert self.http is not None
        resp = await self.http.get(f"/v1/videos/{job_id}", timeout=30.0)
        if resp.status_code >= 400:
            raise RuntimeError(f"TELA 查询任务失败（HTTP {resp.status_code}）：{resp.text[:800]}")
        return resp.json()

    async def download(self, job_id: str, target: Path) -> None:
        assert self.http is not None
        temporary = target.with_suffix(".part")
        try:
            async with self.http.stream("GET", f"/v1/videos/{job_id}/content", timeout=180.0) as resp:
                resp.raise_for_status()
                with temporary.open("wb") as fp:
                    async for chunk in resp.aiter_bytes():
                        fp.write(chunk)
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise RuntimeError("TELA 下载的视频文件为空。")
            temporary.replace(target)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise

    async def cancel(self, job_id: str) -> bool:
        if self.http is None or not job_id:
            return False
        try:
            resp = await self.http.post(f"/v1/videos/{job_id}/cancel", timeout=15.0)
            return resp.status_code < 400
        except Exception:
            return False

    async def delete(self, job_id: str) -> None:
        if self.http is None:
            return
        try:
            await self.http.delete(f"/v1/videos/{job_id}", timeout=10.0)
        except Exception:
            pass

    async def generate_image(
        self,
        endpoint: str,
        payload: dict[str, Any],
        target_png: Path,
        *,
        fit_canvas: tuple[int, int] | None = None,
    ) -> Path:
        assert self.http is not None
        resp = await self.http.post(endpoint, json=payload, timeout=600.0)
        if resp.status_code >= 400:
            detail = resp.text[:1200]
            raise RuntimeError(f"TELA 关键帧生图失败（HTTP {resp.status_code}）：{detail}")
        data = resp.json()
        items = data.get("data") or []
        if not items or not isinstance(items[0], dict):
            raise RuntimeError(f"TELA 未返回有效的图像结果：{str(data)[:400]}")
        entry = items[0]
        if entry.get("b64_json"):
            img_bytes = base64.b64decode(entry["b64_json"])
        elif entry.get("url"):
            dl = await self.http.get(entry["url"], timeout=120.0)
            dl.raise_for_status()
            img_bytes = dl.content
        else:
            raise RuntimeError("TELA 返回的图像条目缺少 b64_json 或 url。")
        if not img_bytes:
            raise RuntimeError("TELA 返回的图像数据为空。")

        def _save_png() -> None:
            import io
            from PIL import Image, ImageOps

            target_png.parent.mkdir(parents=True, exist_ok=True)
            with Image.open(io.BytesIO(img_bytes)) as im:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                if fit_canvas and fit_canvas[0] > 0 and fit_canvas[1] > 0:
                    # Keep crisp high-res up to 1920px long edge matching the exact video canvas ratio.
                    cw, ch = int(fit_canvas[0]), int(fit_canvas[1])
                    scale = max(1.0, min(1920.0 / max(cw, ch), min(rgb.width / cw, rgb.height / ch)))
                    out_w = max(cw, int(round(cw * scale)))
                    out_h = max(ch, int(round(ch * scale)))
                    if (rgb.width, rgb.height) != (out_w, out_h):
                        rgb = ImageOps.fit(rgb, (out_w, out_h), method=Image.Resampling.LANCZOS)
                tmp = target_png.with_suffix(".part.png")
                rgb.save(tmp, format="PNG", compress_level=1)
                tmp.replace(target_png)

        await asyncio.to_thread(_save_png)
        return target_png

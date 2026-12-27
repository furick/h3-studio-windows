"""Multimodal asset ingestion (Image / Video / Audio) and last-frame extraction for Agent Director Mode."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageOps

import engine

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".ogg", ".m4a"}

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_VIDEO_BYTES = 128 * 1024 * 1024
MAX_AUDIO_BYTES = 32 * 1024 * 1024
REF_VIDEO_HEAD_CAP_SECONDS = 12.0
REF_VIDEO_TAIL_CAP_SECONDS = 6.0


def detect_kind(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    raise ValueError(f"不支持的素材格式：{filename}（支持图片 JPG/PNG/WebP/BMP、视频 MP4/MOV/WebM/MKV、音频 WAV/MP3/FLAC/OGG/M4A）")


def max_bytes_for_kind(kind: str) -> int:
    if kind == "video":
        return MAX_VIDEO_BYTES
    if kind == "audio":
        return MAX_AUDIO_BYTES
    return MAX_IMAGE_BYTES


def reindex_asset_labels(assets: list[dict[str, Any]]) -> None:
    """Keep @Picture N / @Video N / @Audio N labels contiguous per media kind."""
    counters = {"image": 0, "video": 0, "audio": 0}
    prefixes = {"image": "@Picture", "video": "@Video", "audio": "@Audio"}
    for asset in assets:
        kind = asset.get("kind", "image")
        counters[kind] = counters.get(kind, 0) + 1
        asset["slot_index"] = counters[kind]
        asset["label"] = f"{prefixes.get(kind, '@Asset')} {counters[kind]}"


async def _probe_any(path: Path) -> dict[str, Any]:
    raw = await engine.process([
        str(engine.BIN / "ffprobe.exe"),
        "-v", "error",
        "-show_streams",
        "-show_format",
        "-of", "json",
        str(path),
    ])
    return json.loads(raw)


def _save_image_variants(src: Path, full_dst: Path, thumb_dst: Path) -> tuple[int, int]:
    with Image.open(src) as original:
        if original.format not in {"JPEG", "PNG", "WEBP", "BMP"}:
            raise ValueError("图片文件头不受支持，仅支持 JPG、PNG、WebP、BMP。")
        if original.width * original.height > 65_000_000:
            raise ValueError("单张图片像素超过 6500 万，请缩小后重试。")
        if original.format == "JPEG" and max(original.width, original.height) > 3840:
            original.draft("RGB", (3840, 3840))
        full = ImageOps.exif_transpose(original).convert("RGB")
        full.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
        full.save(full_dst, format="PNG", compress_level=1)
        thumb = full.copy()
        thumb.thumbnail((448, 448), Image.Resampling.BILINEAR)
        thumb.save(thumb_dst, format="JPEG", quality=85)
        return full.width, full.height


def _make_video_strip(frames: list[Path], dst: Path) -> None:
    tiles = []
    for f in frames:
        if f.is_file():
            with Image.open(f) as img:
                tiles.append(ImageOps.contain(img.convert("RGB"), (240, 160), Image.Resampling.LANCZOS))
    if not tiles:
        return
    pad = 4
    w = sum(t.width for t in tiles) + pad * (len(tiles) + 1)
    h = max(t.height for t in tiles) + pad * 2
    canvas = Image.new("RGB", (w, h), (16, 20, 18))
    x = pad
    for t in tiles:
        y = (h - t.height) // 2
        canvas.paste(t, (x, y))
        x += t.width + pad
    canvas.save(dst, format="JPEG", quality=86, optimize=True)


async def prepare_asset_record(
    folder: Path,
    scratch_path: Path,
    original_name: str,
    note: str = "",
) -> dict[str, Any]:
    """Validate, normalize, and probe one multimodal asset without mutating project state (safe for concurrent ingest)."""
    kind = detect_kind(original_name)
    assets_dir = folder / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    asset_id = uuid4().hex[:12]
    ext = Path(original_name).suffix.lower()

    if kind == "image":
        full_path = assets_dir / f"{asset_id}.png"
        thumb_path = assets_dir / f"{asset_id}.thumb.jpg"
        width, height = await asyncio.to_thread(_save_image_variants, scratch_path, full_path, thumb_path)
        scratch_path.unlink(missing_ok=True)
        record: dict[str, Any] = {
            "id": asset_id,
            "kind": "image",
            "name": original_name,
            "note": note.strip()[:200],
            "file": f"assets/{full_path.name}",
            "thumbnail": f"assets/{thumb_path.name}",
            "width": width,
            "height": height,
        }
    elif kind == "video":
        raw_path = assets_dir / f"{asset_id}{ext}"
        scratch_path.replace(raw_path)
        data = await _probe_any(raw_path)
        vstream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
        if vstream is None:
            raw_path.unlink(missing_ok=True)
            raise ValueError(f"视频文件 {original_name} 缺少有效的视频轨。")
        duration = float(vstream.get("duration") or data.get("format", {}).get("duration") or 0.0)
        if duration <= 0.05:
            raw_path.unlink(missing_ok=True)
            raise ValueError(f"视频文件 {original_name} 时长异常。")
        has_audio = any(s.get("codec_type") == "audio" for s in data.get("streams", []))
        width = int(vstream.get("width") or 0)
        height = int(vstream.get("height") or 0)

        # Extract 3 keyframes (start / middle / end) so Qwen3.8-27B can understand video motion & framing.
        sample_times = [
            min(0.1, duration * 0.1),
            duration * 0.5,
            max(0.0, duration - 0.15),
        ]
        sample_files: list[str] = []
        sample_paths: list[Path] = []
        for idx, ts in enumerate(sample_times, 1):
            dst = assets_dir / f"{asset_id}-f{idx}.jpg"
            await engine.process(engine.ffmpeg(
                "-ss", f"{ts:.3f}", "-i", str(raw_path),
                "-frames:v", "1", "-q:v", "3",
                "-vf", "scale='min(768,iw)':'min(768,ih)':force_original_aspect_ratio=decrease",
                str(dst),
            ))
            if dst.is_file():
                sample_paths.append(dst)
                sample_files.append(f"assets/{dst.name}")

        thumb_path = assets_dir / f"{asset_id}.thumb.jpg"
        await asyncio.to_thread(_make_video_strip, sample_paths, thumb_path)

        # Extract exact final frame so video-continuation shots can anchor seamlessly on frame N-1.
        end_frame_path = assets_dir / f"{asset_id}.end.png"
        end_frame_rel = ""
        try:
            await extract_last_frame(raw_path, end_frame_path)
            if end_frame_path.is_file() and end_frame_path.stat().st_size > 0:
                end_frame_rel = f"assets/{end_frame_path.name}"
        except Exception:
            end_frame_rel = ""

        # Prepare a clean 24fps H.264 reference clip (capped at 12s & 832px max edge) for TELA Ref2VA.
        ref_path = assets_dir / f"{asset_id}.ref24.mp4"
        await _transcode_video_ref(raw_path, ref_path, duration=duration, has_audio=has_audio, trim="head", mute=False)

        record = {
            "id": asset_id,
            "kind": "video",
            "name": original_name,
            "note": note.strip()[:200],
            "file": f"assets/{raw_path.name}",
            "ref_file": f"assets/{ref_path.name}",
            "end_frame": end_frame_rel,
            "thumbnail": f"assets/{thumb_path.name}" if thumb_path.is_file() else (sample_files[0] if sample_files else ""),
            "sample_frames": sample_files,
            "width": width,
            "height": height,
            "fps": str(vstream.get("avg_frame_rate") or "24/1"),
            "duration": round(duration, 3),
            "audio": has_audio,
        }
    else:
        raw_path = assets_dir / f"{asset_id}{ext}"
        scratch_path.replace(raw_path)
        data = await _probe_any(raw_path)
        astream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
        if astream is None:
            raw_path.unlink(missing_ok=True)
            raise ValueError(f"音频文件 {original_name} 缺少有效的音轨。")
        duration = float(astream.get("duration") or data.get("format", {}).get("duration") or 0.0)
        if duration <= 0.05:
            raw_path.unlink(missing_ok=True)
            raise ValueError(f"音频文件 {original_name} 时长异常。")
        # Normalize a clean 48kHz stereo WAV reference (capped at 20s) for TELA Ref2VA.
        ref_wav = assets_dir / f"{asset_id}.ref.wav"
        cap_dur = min(duration, 20.0)
        await engine.process(engine.ffmpeg(
            "-i", str(raw_path),
            "-t", f"{cap_dur:.3f}",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            str(ref_wav),
        ))
        record = {
            "id": asset_id,
            "kind": "audio",
            "name": original_name,
            "note": note.strip()[:200],
            "file": f"assets/{raw_path.name}",
            "ref_file": f"assets/{ref_wav.name}",
            "duration": round(duration, 3),
            "channels": int(astream.get("channels") or 2),
            "sample_rate": int(astream.get("sample_rate") or 48000),
        }

    return record


async def ingest_asset(
    project: dict[str, Any],
    folder: Path,
    scratch_path: Path,
    original_name: str,
    note: str = "",
) -> dict[str, Any]:
    """Validate, normalize, probe, and register one multimodal asset inside projects/{id}/assets/."""
    record = await prepare_asset_record(folder, scratch_path, original_name, note=note)
    assets = project.setdefault("assets", [])
    assets.append(record)
    reindex_asset_labels(assets)
    return record


async def register_generated_image_asset(
    project: dict[str, Any],
    folder: Path,
    png_path: Path,
    *,
    display_name: str,
    note: str = "",
    slot: str = "first",
    shot_uid: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize and register a generated keyframe PNG as a first-class project image asset."""
    assets_dir = folder / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    asset_id = uuid4().hex[:12]
    full_path = assets_dir / f"{asset_id}.png"
    thumb_path = assets_dir / f"{asset_id}.thumb.jpg"
    width, height = await asyncio.to_thread(_save_image_variants, png_path, full_path, thumb_path)
    png_path.unlink(missing_ok=True)
    record: dict[str, Any] = {
        "id": asset_id,
        "kind": "image",
        "name": display_name,
        "note": note.strip()[:200],
        "file": f"assets/{full_path.name}",
        "thumbnail": f"assets/{thumb_path.name}",
        "width": width,
        "height": height,
        "generated": True,
        "generated_slot": "last" if slot == "last" else "first",
        "generated_shot_uid": shot_uid,
        "generated_meta": dict(meta or {}),
    }
    assets = project.setdefault("assets", [])
    assets.append(record)
    reindex_asset_labels(assets)
    return record


def delete_asset(project: dict[str, Any], folder: Path, asset_id: str) -> bool:
    assets = project.get("assets") or []
    match = next((a for a in assets if a["id"] == asset_id), None)
    if match is None:
        return False
    assets.remove(match)
    reindex_asset_labels(assets)
    assets_dir = folder / "assets"
    if assets_dir.is_dir():
        for p in assets_dir.glob(f"{asset_id}*"):
            p.unlink(missing_ok=True)
    # Clean dangling references in agent shots
    for clip in project.get("clips") or []:
        if clip.get("first_frame_asset") == asset_id:
            clip["first_frame_asset"] = None
        if clip.get("last_frame_asset") == asset_id:
            clip["last_frame_asset"] = None
        if clip.get("start_from_video_end") == asset_id:
            clip["start_from_video_end"] = None
        for key in ("ref_image_assets", "ref_video_assets", "ref_audio_assets"):
            if isinstance(clip.get(key), list) and asset_id in clip[key]:
                clip[key] = [aid for aid in clip[key] if aid != asset_id]
        kfc = clip.get("keyframe_candidates")
        if isinstance(kfc, dict):
            for slot_key in ("first", "last"):
                if isinstance(kfc.get(slot_key), list):
                    kfc[slot_key] = [c for c in kfc[slot_key] if c.get("asset_id") != asset_id]
    return True


async def _transcode_video_ref(
    raw_path: Path,
    dst_path: Path,
    *,
    duration: float,
    has_audio: bool,
    trim: str = "head",
    mute: bool = False,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> Path:
    if start_sec is not None or end_sec is not None:
        s = max(0.0, float(start_sec or 0.0))
        if duration > 0.5:
            s = min(s, max(0.0, duration - 0.5))
        if end_sec is not None and float(end_sec) > s:
            raw_dur = float(end_sec) - s
        elif duration > s:
            raw_dur = duration - s
        else:
            raw_dur = REF_VIDEO_HEAD_CAP_SECONDS
        cap_dur = max(0.5, min(REF_VIDEO_HEAD_CAP_SECONDS, raw_dur))
        start_ts = s
    else:
        trim_mode = "tail" if trim == "tail" else "head"
        cap_limit = REF_VIDEO_TAIL_CAP_SECONDS if trim_mode == "tail" else REF_VIDEO_HEAD_CAP_SECONDS
        cap_dur = min(duration, cap_limit) if duration > 0 else cap_limit
        start_ts = max(0.0, duration - cap_dur) if (trim_mode == "tail" and duration > cap_dur) else 0.0
    ref_args: list[str] = []
    if start_ts > 0.0:
        ref_args += ["-ss", f"{start_ts:.3f}"]
    ref_args += [
        "-i", str(raw_path),
        "-t", f"{cap_dur:.3f}",
        "-vf", "fps=24,scale='min(832,iw)':'min(832,ih)':force_original_aspect_ratio=decrease,scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
    ]
    if has_audio and not mute:
        ref_args += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    else:
        ref_args += ["-an"]
    ref_args += ["-movflags", "+faststart", str(dst_path)]
    await engine.process(engine.ffmpeg(*ref_args))
    return dst_path


async def ensure_video_end_frame(folder: Path, asset: dict[str, Any]) -> Path:
    """Return the exact final frame PNG for an uploaded video asset (lazy-extracted for legacy projects too)."""
    rel = asset.get("end_frame")
    if rel:
        existing = folder / rel
        if existing.is_file() and existing.stat().st_size > 0:
            return existing
    raw_path = folder / asset["file"]
    if not raw_path.is_file():
        raise RuntimeError(f"视频素材文件不存在：{asset.get('name') or asset['id']}")
    dst = folder / "assets" / f"{asset['id']}.end.png"
    await extract_last_frame(raw_path, dst)
    asset["end_frame"] = f"assets/{dst.name}"
    return dst


async def ensure_video_ref_variant(
    folder: Path,
    asset: dict[str, Any],
    *,
    trim: str = "head",
    mute: bool = False,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> Path:
    """Return a cached 24fps reference clip supporting head/tail/custom range trim and optional audio stripping."""
    trim_mode = "tail" if trim == "tail" else "head"
    mute_flag = bool(mute)
    has_custom_range = start_sec is not None or end_sec is not None
    if not has_custom_range and trim_mode == "head" and not mute_flag:
        default_rel = asset.get("ref_file") or asset.get("file")
        if default_rel:
            existing = folder / default_rel
            if existing.is_file() and existing.stat().st_size > 0:
                return existing
    raw_path = folder / asset["file"]
    if not raw_path.is_file():
        raise RuntimeError(f"视频素材文件不存在：{asset.get('name') or asset['id']}")
    if has_custom_range:
        s_tag = int(round(max(0.0, float(start_sec or 0.0)) * 100))
        e_tag = int(round(max(0.0, float(end_sec)) * 100)) if end_sec is not None else -1
        suffix = f".ref24.r{s_tag}_{e_tag}{'_mute' if mute_flag else ''}.mp4"
    else:
        suffix = f".ref24.{trim_mode}{'_mute' if mute_flag else ''}.mp4"
    dst = folder / "assets" / f"{asset['id']}{suffix}"
    if dst.is_file() and dst.stat().st_size > 0:
        return dst
    duration = float(asset.get("duration") or 0.0)
    if duration <= 0.0:
        info = await engine.probe(raw_path)
        duration = float(info.get("duration") or 0.0)
    has_audio = bool(asset.get("audio"))
    return await _transcode_video_ref(
        raw_path,
        dst,
        duration=duration,
        has_audio=has_audio,
        trim=trim_mode,
        mute=mute_flag,
        start_sec=start_sec,
        end_sec=end_sec,
    )


async def extract_last_frame(video_path: Path, dst_png: Path) -> Path:
    """Extract the true final frame (frame N-1) of a rendered clip as a lossless PNG for seamless shot chaining."""
    dst_png.parent.mkdir(parents=True, exist_ok=True)
    dst_png.unlink(missing_ok=True)
    try:
        # Omit -frames:v 1 so -update 1 overwrites dst_png through the true final decoded frame (not N-2/N-3!).
        await engine.process(engine.ffmpeg(
            "-sseof", "-0.25", "-i", str(video_path),
            "-map", "0:v:0", "-update", "1",
            str(dst_png),
        ))
    except Exception:
        pass
    if not dst_png.is_file() or dst_png.stat().st_size == 0:
        info = await engine.probe(video_path)
        ts = max(0.0, info["duration"] - 0.25)
        await engine.process(engine.ffmpeg(
            "-ss", f"{ts:.3f}", "-i", str(video_path),
            "-map", "0:v:0", "-update", "1",
            str(dst_png),
        ))
    if not dst_png.is_file() or dst_png.stat().st_size == 0:
        raise RuntimeError(f"无法从视频 {video_path.name} 提取尾帧用于镜头衔接。")
    return dst_png

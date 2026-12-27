from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image, ImageOps

HOME = Path(__file__).resolve().parent
WANGP = HOME.parent
BACKEND_WEB_PORT = int(os.environ.get("WANGP_WORKBENCH_WEB_PORT", "7860"))
BACKEND_MCP_PORT = int(os.environ.get("WANGP_WORKBENCH_MCP_PORT", "8000"))
MCP_URL = f"http://127.0.0.1:{BACKEND_MCP_PORT}/mcp"
MODEL = "minimax_h3_fl2va_pruned_pdd"
CONFIG = Path(os.environ.get("WANGP_WORKBENCH_CONFIG") or (WANGP / "config" / "wgp_config.json"))
CANVASES = {"landscape": (832, 480), "portrait": (480, 832)}
PRESETS_PATH = HOME / "ui" / "h3-presets.json"
PRESET_TIERS = {size: tier["id"] for tier in json.loads(PRESETS_PATH.read_text(encoding="utf-8"))
                for size, _ in tier["options"]}
BIN = WANGP / "app" / "ffmpeg_bins"
GPU_ERROR = "本地 WanGP API 未就绪。请用工作流启动文件启动 WanGP，等模型服务就绪后重试。"


def save_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8-sig"))


def check_writer() -> None:
    settings = config()
    if settings.get("llm_engines", {}).get("deepy") != "qwen35_4b" or settings.get("enhancer_enabled") != 3:
        raise RuntimeError("WanGP 的本地写作模型需设为 Qwen3.5 VL 4B。可在配置页切到 Deepy Zero 后保存。")
    if settings.get("mcp_visual_inspection") not in ("wangp", "both"):
        raise RuntimeError("请在 WanGP 的 Configuration → Agents 中，将 Visual Inspection by Agents 设为 WanGP's Visual Inspector Answers Their Questions。")


def transfer_url(value: str) -> str:
    url = urljoin(MCP_URL, value)
    expected, resolved = urlsplit(MCP_URL), urlsplit(url)
    if (resolved.scheme, resolved.netloc) != (expected.scheme, expected.netloc) or not resolved.path.startswith("/wangp_api/"):
        raise RuntimeError("WanGP 返回了无效的本机媒体地址。")
    return url


class WanGP:
    def __init__(self, session: ClientSession, http: httpx.AsyncClient):
        self.session = session
        self.http = http
        self.context = None

    async def call(self, tool_name: str, **arguments) -> dict:
        if self.context and tool_name != "wangp_workspace":
            arguments["agent_context"] = self.context
        response = await self.session.call_tool(tool_name, arguments=arguments)
        result = response.structuredContent
        if not isinstance(result, dict):
            raw = next((item.text for item in response.content if getattr(item, "type", None) == "text"), "")
            try:
                result = json.loads(raw)
            except ValueError:
                result = {"error": raw}
        if not isinstance(result, dict):
            raise RuntimeError(f"WanGP 返回了未知的 {tool_name} 结果。")
        terminal_job = tool_name == "wangp_session" and arguments.get("action") == "get_job" and bool(result.get("job_id") or result.get("result"))
        if response.isError or (not terminal_job and result.get("status") in {"error", "failed"}):
            raise RuntimeError(str(result.get("error") or result.get("message") or result.get("result") or result)[:2500])
        return result

    async def action(self, tool: str, action: str, **args) -> dict:
        return await self.call(tool, action=action, arguments=args)

    async def workspace(self, project: dict) -> str:
        if project.get("agent_context"):
            try:
                current = await self.call("wangp_workspace", action="current", agent_context=project["agent_context"])
                return current["agent_context"]
            except RuntimeError as failure:
                if "unknown agent_context" not in str(failure).lower():
                    raise
                if any(take["id"] == clip.get("pending_take") and not take.get("terminal")
                       for clip in project["clips"] for take in clip.get("takes", [])):
                    raise RuntimeError("旧 WanGP 工作区暂不可用。保留尚未核对的生成请求。") from failure
        result = await self.call("wangp_workspace", action="list", query=project["workspace_name"])
        match = next((item for item in result.get("workspaces", []) if item["name"] == project["workspace_name"]), None)
        if match is None:
            result = await self.call("wangp_workspace", action="create", name=project["workspace_name"], storage_mode="dedicated")
        else:
            result = await self.call("wangp_workspace", action="attach", workspace_id=match["id"])
        return result["agent_context"]

    async def upload(self, path: Path, name: str) -> str:
        spec = await self.action("wangp_session", "create_gallery_upload", filename=name)
        response = await self.http.put(transfer_url(spec["upload_url"]), content=path.read_bytes())
        response.raise_for_status()
        result = response.json()
        record = result.get("gallery_item", result.get("media", result))
        return record["media_id"]

    async def write_prompt(self, media_ids: list[str], style: str, seconds: float) -> str:
        question = (
            "Write one production-ready MiniMax H3 FL2VA video prompt in English. "
            "The first image is the starting frame and the second is the ending frame, in that order. "
            f"The transition takes about {seconds:.1f} seconds in one continuous shot. "
            "Describe plausible movement that connects the fixed frames, the camera movement, "
            "consistent subjects and lighting, and a brief matching ambient soundscape. "
            "Keep staging close to the images and don't introduce unrelated objects, cuts, or dialogue. "
            "Output only the H3 prompt, one short paragraph of 55–120 words, followed by "
            "'overall_soundscape:' and a brief audio description. Do not mention the instructions or filename. "
            f"Optional project direction: {style or 'Natural movement and subtle ambient sound.'}"
        )
        result = await self.action("wangp_toolbox", "inspect_media", question=question, media_ids=media_ids)
        answer = result.get("answer", "")
        answer = " ".join(str(answer).strip().strip('"').split())
        if not answer or len(answer) > 5000:
            raise RuntimeError("Qwen 没有返回可用的提示词，可重试或手动填一段。")
        return answer

    async def download(self, media_id: str, target: Path) -> None:
        spec = await self.action("wangp_session", "create_gallery_download", media_id=media_id)
        temporary = target.with_suffix(".part")
        async with self.http.stream("GET", transfer_url(spec["download_url"])) as response:
            response.raise_for_status()
            with temporary.open("wb") as writer:
                async for block in response.aiter_bytes():
                    writer.write(block)
        if spec.get("size") and temporary.stat().st_size != spec["size"]:
            raise RuntimeError("视频下载不完整。恢复任务会重新领取该视频。")
        temporary.replace(target)


@asynccontextmanager
async def connect():
    async with httpx.AsyncClient(timeout=60, trust_env=False) as http:
        async with streamable_http_client(MCP_URL, http_client=http) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(minutes=10)) as session:
                await session.initialize()
                yield WanGP(session, http)


def explain(error: Exception) -> str:
    if isinstance(error, BaseExceptionGroup):
        return "\n".join(dict.fromkeys(explain(item) for item in error.exceptions))[:2500]
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return GPU_ERROR
    return str(error)[:2500] or type(error).__name__


def prepare_image(upload: Path, original: Path, normalized: Path, canvas: tuple[int, int]) -> None:
    with Image.open(upload) as image:
        if image.format not in {"JPEG", "PNG", "WEBP", "BMP"}:
            raise ValueError("仅支持 JPG、PNG、WebP、BMP。")
        if image.width * image.height > 65_000_000:
            raise ValueError("单张图片像素过多，请先缩小到 6500 万像素以内。")
        corrected = ImageOps.exif_transpose(image).convert("RGBA")
        fitted = ImageOps.contain(corrected, canvas, Image.Resampling.LANCZOS)
        mat = Image.new("RGB", canvas, (14, 16, 21))
        mat.paste(fitted, ((canvas[0] - fitted.width) // 2, (canvas[1] - fitted.height) // 2), fitted)
        mat.save(normalized, format="PNG", compress_level=1)
    upload.replace(original)


def video_frames(seconds: int | float) -> int:
    # MiniMax H3 requires 17n+5 frames. Support 3–10 seconds (73..226 frames at 24 fps).
    clamped = max(3.0, min(10.0, float(seconds)))
    return min(range(73, 241, 17), key=lambda value: abs(value - 24 * clamped))


def clip_seconds(project: dict, clip: dict | None = None) -> int:
    if clip:
        raw = clip.get("seconds")
        if raw is None and isinstance(clip.get("plan"), dict):
            raw = clip["plan"].get("seconds")
        if raw is None:
            raw = clip.get("duration_seconds")
        if raw is not None:
            return max(3, min(10, int(raw)))
    return max(3, min(10, int(project.get("seconds", 5))))


def clip_actual_seconds(project: dict, clip: dict | None = None) -> float:
    return video_frames(clip_seconds(project, clip)) / 24.0


def generation_settings(project: dict, clip: dict) -> dict:
    width, height = project["canvas"]
    start, end = (project["images"][index]["media_id"] for index in (clip["index"], clip["index"] + 1))
    return {
        "model_type": MODEL, "prompt": clip["prompt"], "image_mode": 0,
        "image_prompt_type": "SE", "image_start": [start], "image_end": [end],
        "video_prompt_type": "", "audio_prompt_type": "", "resolution": f"{width}x{height}",
        "force_fps": "24", "video_length": video_frames(project["seconds"]), "num_inference_steps": 8,
        "seed": clip["seed"],
    }


def ffmpeg(*args: str) -> list[str]:
    return [str(BIN / "ffmpeg.exe"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args]


async def process(args: list[str], cwd: Path | None = None, *, diagnostics: bool = False) -> str:
    task = await asyncio.create_subprocess_exec(*args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                creationflags=0x08000000 if os.name == "nt" else 0)
    out, err = await task.communicate()
    if task.returncode:
        raise RuntimeError(err.decode("utf-8", errors="replace")[-2000:] or f"{Path(args[0]).name} failed")
    return (err if diagnostics else out).decode("utf-8", errors="replace")


async def probe(path: Path) -> dict:
    result = await process([str(BIN / "ffprobe.exe"), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    data = json.loads(result)
    picture = next((item for item in data["streams"] if item["codec_type"] == "video"), None)
    if picture is None:
        raise RuntimeError("输出缺少视频画面。")
    return {
        "width": picture["width"], "height": picture["height"], "fps": picture["avg_frame_rate"],
        "duration": float(picture.get("duration") or data["format"]["duration"]),
        "audio": any(item["codec_type"] == "audio" for item in data["streams"]),
    }


async def remove_audio(path: Path) -> None:
    temporary = path.with_suffix(".mute.mp4")
    try:
        await process(ffmpeg("-i", str(path), "-map", "0:v:0", "-c:v", "copy",
                             "-movflags", "+faststart", str(temporary)))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _is_continuous_seam(project: dict, clips: list[dict], idx: int) -> bool:
    """Return True when clip `idx` directly continues from clip `idx - 1`'s final frame."""
    if idx <= 0 or idx >= len(clips):
        return False
    prev_clip, cur_clip = clips[idx - 1], clips[idx]
    if project.get("project_type") == "agent":
        return cur_clip.get("continuity") == "chain_prev_last_frame"
    prev_plan = prev_clip.get("plan") or {}
    cur_plan = cur_clip.get("plan") or {}
    return prev_plan.get("end") is not None and cur_plan.get("start") == prev_plan.get("end")


async def join(
    project: dict,
    folder: Path,
    output_name: str = "final.mp4",
    *,
    audio_crossfade: float = 0.0,
) -> dict:
    width, height = project["canvas"]
    with_sound = project.get("sound_enabled") is not False
    clips = project["clips"]
    assembled = folder / "assembled"
    assembled.mkdir(exist_ok=True)
    names: list[str] = []
    durations: list[float] = []
    seams = [_is_continuous_seam(project, clips, i) for i in range(len(clips))]
    # Use a crisp 2-frame (83ms) video+audio micro-dissolve on continuous seams for <=12 clips to erase VAE boundary pops.
    use_xfade = 2 <= len(clips) <= 12 and any(seams)
    seam_xfade_sec = 2.0 / 24.0
    frame_sec = 1.0 / 24.0
    try:
        for idx, clip in enumerate(clips):
            source = folder / clip["file"]
            info = await probe(source)
            name = f"clip-{clip.get('index', idx) + 1:04}.mp4"
            names.append(name)
            drop_first = seams[idx] and info["duration"] > 0.5
            effective_dur = max(0.25, info["duration"] - frame_sec) if drop_first else info["duration"]

            options = ["-i", str(source)]
            audio_options = ["-an"]
            if with_sound:
                if not info["audio"]:
                    options += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
                audio = "0:a:0" if info["audio"] else "1:a:0"
                af_parts: list[str] = []
                if drop_first:
                    af_parts.append(f"atrim=start={frame_sec:.6f}")
                    af_parts.append("asetpts=PTS-STARTPTS")
                af_parts.append("apad")
                # Only apply standalone fade-in/out on non-xfaded cuts so acrossfade doesn't double-dip volume.
                if audio_crossfade > 0 and len(clips) > 1:
                    fade = min(audio_crossfade, max(0.05, effective_dur / 6))
                    if idx > 0 and not (use_xfade and seams[idx]):
                        af_parts.append(f"afade=t=in:st=0:d={fade:.3f}")
                    if idx < len(clips) - 1 and not (use_xfade and seams[idx + 1]):
                        st = max(0.0, effective_dur - fade)
                        af_parts.append(f"afade=t=out:st={st:.3f}:d={fade:.3f}")
                audio_options = ["-map", audio, "-af", ",".join(af_parts), "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]

            vf_parts = ["fps=24"]
            if drop_first:
                vf_parts.append("select='gte(n,1)'")
                vf_parts.append("setpts=PTS-STARTPTS")
            vf_parts.extend([
                f"scale={width}:{height}:force_original_aspect_ratio=decrease",
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black",
                "setsar=1",
            ])
            clip_out = assembled / name
            await process(ffmpeg(*options, "-map", "0:v:0", "-vf", ",".join(vf_parts), *audio_options,
                                 "-t", f"{effective_dur:.6f}", "-c:v", "libx264", "-preset", "fast", "-crf", "19",
                                 "-pix_fmt", "yuv420p", "-video_track_timescale", "24000", str(clip_out)))
            norm_info = await probe(clip_out)
            durations.append(norm_info["duration"])

        temporary = folder / "final.pending.mp4"
        expected_total = sum(durations)
        if use_xfade:
            inputs: list[str] = []
            for name in names:
                inputs += ["-i", str(assembled / name)]
            filters: list[str] = []
            v_cur = "[0:v]"
            a_cur = "[0:a]"
            acc = durations[0]
            for i in range(1, len(names)):
                ov = seam_xfade_sec if (seams[i] and durations[i] > 0.35 and acc > 0.35) else 0.0
                v_next = f"[v{i}]"
                a_next = f"[a{i}]"
                if ov > 0:
                    offset = max(0.0, acc - ov)
                    filters.append(f"{v_cur}[{i}:v]xfade=transition=fade:duration={ov:.6f}:offset={offset:.6f}{v_next}")
                    if with_sound:
                        filters.append(f"{a_cur}[{i}:a]acrossfade=d={ov:.6f}:c1=tri:c2=tri{a_next}")
                    acc = acc + durations[i] - ov
                else:
                    filters.append(f"{v_cur}[{i}:v]concat=n=2:v=1:a=0{v_next}")
                    if with_sound:
                        filters.append(f"{a_cur}[{i}:a]concat=n=2:v=0:a=1{a_next}")
                    acc = acc + durations[i]
                v_cur, a_cur = v_next, a_next
            expected_total = acc
            out_maps = ["-map", v_cur]
            out_audio = ["-an"]
            if with_sound:
                out_maps += ["-map", a_cur]
                out_audio = ["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
            await process(ffmpeg(
                *inputs,
                "-filter_complex", ";".join(filters),
                *out_maps,
                "-r", "24", "-c:v", "libx264", "-preset", "fast", "-crf", "19",
                "-pix_fmt", "yuv420p", *out_audio, "-movflags", "+faststart",
                str(temporary),
            ))
        else:
            listing = assembled / "concat.txt"
            listing.write_text("".join(f"file '{name}'\n" for name in names), encoding="ascii")
            await process(ffmpeg("-f", "concat", "-safe", "1", "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(temporary)))

        info = await probe(temporary)
        if (info["width"], info["height"]) != (width, height):
            raise RuntimeError("成片验证失败。请查看分段视频。")
        if info["fps"] != "24/1":
            # A stream-copy join may report a slightly different average rate from audio padding.
            fixed = folder / "final.fixed.mp4"
            await process(ffmpeg("-i", str(temporary), "-vf", "fps=24", "-c:v", "libx264", "-preset", "fast",
                                 "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(fixed)))
            fixed.replace(temporary)
            info = await probe(temporary)
        if abs(info["duration"] - expected_total) > max(0.2, len(names) / 24):
            raise RuntimeError("成片时长与分段合计不符。")
        temporary.replace(folder / output_name)
        return info
    finally:
        shutil.rmtree(assembled, ignore_errors=True)


async def render(wan: WanGP, project: dict, clip: dict, folder: Path, persist) -> None:
    settings = generation_settings(project, clip)
    if not clip.get("job_id"):
        checked = await wan.call("wangp_validate", settings=settings)
        if not checked.get("valid"):
            raise RuntimeError("WanGP 预检失败：" + str(checked.get("diagnostics") or checked.get("errors") or checked)[:1400])
        if not clip.get("request_id"):
            clip["request_id"] = uuid4().hex
            persist()
        accepted = await wan.call("wangp_generate", settings=settings, wait=False, request_id=clip["request_id"])
        clip["job_id"] = accepted["job_id"]
        persist()
    while not clip.get("media_id"):
        job = await wan.action("wangp_session", "get_job", job_id=clip["job_id"], wait_s=5)
        status = job.get("status")
        progress = job.get("progress") or {}
        current, total = progress.get("current_step"), progress.get("total_steps")
        if total and current is not None:
            clip["progress"] = f"{current}/{total}"
        elif status == "queued":
            clip["progress"] = "排队中"
        if status == "done":
            result = job.get("result") or {}
            videos = [item for item in result.get("gallery_items", job.get("gallery_items", [])) if item.get("media_type") == "video" and item.get("role") != "intermediate"]
            if len(videos) != 1:
                raise RuntimeError("WanGP 返回的视频数量不符合单段任务：" + str(len(videos)))
            clip["media_id"] = videos[0]["media_id"]
            persist()
        elif status in {"error", "failed", "interrupted", "cancelled", "unknown_after_restart"}:
            clip["reset_required"] = True
            raise RuntimeError(f"WanGP 任务 {status}：" + str(job.get("result") or job.get("error") or "")[:1200])
        else:
            persist()
            await asyncio.sleep(1)
    target = folder / f"segment-{clip['index'] + 1:03}-{clip['request_id'][:8]}.mp4"
    if not target.exists():
        await wan.download(clip["media_id"], target)
    info = await probe(target)
    if abs(info["duration"] - video_frames(project["seconds"]) / 24) > 0.3:
        raise RuntimeError(f"分段时长异常：{info['duration']:.2f} 秒。")
    clip.update(file=target.name, info=info, status="done", progress="")
    persist()

"""ComfyUI custom nodes for local sfumato tela HTTP gateway (127.0.0.1:8765).

Zero third-party dependencies beyond ComfyUI's built-in Python environment
(stdlib urllib/wave + numpy/PIL/torch + comfy_api InputImpl.VideoFromFile).
All loopback requests bypass Windows system/WinINET proxy settings.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.error
import urllib.request
import wave

DEFAULT_SERVER_URL = "http://127.0.0.1:8765"
DEFAULT_TELA_MODELS = Path(os.environ.get("TELA_MODELS") or r"D:\Projects\video_gen\tela\models")
RETRY_BUDGET_S = 30.0
RETRY_BACKOFF_INITIAL_S = 0.25
RETRY_BACKOFF_MAX_S = 2.0

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class _AnyType(str):
    def __ne__(self, _other):
        return False


ANY_TYPE = _AnyType("*")


def _comfyui_models_dir() -> Path | None:
    try:
        import folder_paths

        return Path(folder_paths.models_dir)
    except Exception:
        fallback = Path(r"D:\Projects\video_gen\comfyui\ComfyUI_windows_portable\ComfyUI\models")
        return fallback if fallback.is_dir() else None


def _discover_safetensors(subdir: str, *, exclude_w6a8: bool = False) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    roots = [DEFAULT_TELA_MODELS]
    cm = _comfyui_models_dir()
    if cm is not None and cm != DEFAULT_TELA_MODELS:
        roots.append(cm)
    for root in roots:
        folder = root / subdir
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.suffix.lower() != ".safetensors":
                continue
            if exclude_w6a8 and "w6a8" in entry.name.lower():
                continue
            if entry.name not in seen:
                seen.add(entry.name)
                found.append(entry.name)
    if subdir == "diffusion_models":
        found.sort(key=lambda n: (0 if "int8" in n.lower() else (1 if "int4" in n.lower() else 2), n.lower()))
    return found


def _http_request(url, method="GET", body=None, content_type=None, timeout=600, retry_budget_s=0.0):
    headers = {}
    if content_type:
        headers["Content-Type"] = content_type
    deadline = time.monotonic() + float(retry_budget_s)
    delay_s = RETRY_BACKOFF_INITIAL_S
    while True:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"TELA 服务返回 HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException) as exc:
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0.0:
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                raise RuntimeError(f"无法连接本地 TELA 服务 ({url}): {reason}") from exc
            time.sleep(min(delay_s, remaining_s))
            delay_s = min(delay_s * 2.0, RETRY_BACKOFF_MAX_S)


def _json_request(url, method="GET", payload=None, timeout=600, retry_budget_s=0.0):
    raw = json.dumps(payload).encode("utf-8") if payload is not None else None
    _, data = _http_request(
        url,
        method=method,
        body=raw,
        content_type="application/json" if raw else None,
        timeout=timeout,
        retry_budget_s=retry_budget_s,
    )
    return json.loads(data.decode("utf-8"))


def _delete_video_job(base: str, job_id: str) -> None:
    try:
        _http_request(f"{base}/v1/videos/{job_id}", method="DELETE", timeout=10)
    except Exception:
        pass


def _image_tensor_to_data_uri(image_tensor) -> str:
    import numpy as np
    from PIL import Image

    arr = image_tensor[0].detach().cpu().numpy() if hasattr(image_tensor, "detach") else image_tensor[0]
    rgb = (np.clip(arr[..., :3], 0.0, 1.0) * 255.0).round().astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _video_input_to_data_uri(video_input) -> str:
    raw_bytes: bytes | None = None
    mime = "video/mp4"
    if hasattr(video_input, "get_stream_source"):
        src = video_input.get_stream_source()
        if isinstance(src, (str, os.PathLike)) and os.path.isfile(src):
            ext = Path(src).suffix.lower()
            mime = {".mov": "video/quicktime", ".webm": "video/webm"}.get(ext, "video/mp4")
            raw_bytes = Path(src).read_bytes()
        elif isinstance(src, io.BytesIO):
            raw_bytes = src.getvalue()
    if raw_bytes is None and hasattr(video_input, "save_to"):
        from comfy_api.latest import Types

        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            video_input.save_to(tmp_path, format=Types.VideoContainer("mp4"), codec=Types.VideoCodec("auto"))
            raw_bytes = Path(tmp_path).read_bytes()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    if not raw_bytes:
        raise RuntimeError("无法读取参考视频内容，请使用 ComfyUI 原生 LoadVideo 节点连接 ref_video。")
    return f"data:{mime};base64," + base64.b64encode(raw_bytes).decode("ascii")


def _audio_input_to_data_uri(audio_input: dict) -> str:
    import numpy as np

    waveform = audio_input["waveform"]
    sample_rate = int(audio_input["sample_rate"])
    arr = waveform.detach().cpu().numpy() if hasattr(waveform, "detach") else np.asarray(waveform)
    if arr.ndim == 3:
        arr = arr[0]  # [C, S]
    if arr.ndim == 1:
        arr = arr[None, :]
    channels = int(arr.shape[0])
    interleaved = np.clip(arr.T, -1.0, 1.0)
    pcm16 = (interleaved * 32767.0).round().astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _png_bytes_to_tensor(png_bytes: bytes):
    import numpy as np
    import torch
    from PIL import Image

    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    arr = np.asarray(img, dtype=np.float32) / 255.0
    return torch.from_numpy(arr)[None, ...]


def _build_config_payload(config: dict) -> dict:
    payload: dict = {}
    model = (config.get("model") or "").strip()
    if model:
        payload["model"] = model
    quants: list[str] = []
    dit_q = (config.get("dit_quant") or "auto").strip()
    if dit_q and dit_q != "auto":
        quants.append(f"dit={dit_q}")
    text_q = (config.get("text_quant") or "w4a8").strip()
    if text_q:
        quants.append(f"text={text_q}")
    quants.append("vae-video-dec=int8")
    payload["quant"] = quants

    lora_name = (config.get("lora_name") or "none").strip()
    if not lora_name or lora_name.lower() in {"none", "off"}:
        payload["lora"] = "none"
    else:
        strength = float(config.get("lora_strength", 1.0))
        lora_mode = (config.get("lora_mode") or "auto").strip()
        if lora_mode == "auto":
            payload["lora"] = f"{lora_name}:{strength:g}"
        else:
            payload["lora"] = f"{lora_name}:{strength:g}:{lora_mode}"

    options: list[str] = []
    sampler = (config.get("sampler") or "").strip()
    if sampler:
        options.append(f"sampler={sampler}")
    steps = int(config.get("steps") or 0)
    knots = (config.get("knots") or "").strip()
    if knots:
        options.append(f"knots={knots}")
    elif steps > 0:
        payload["steps"] = steps
    cfg = float(config.get("cfg") or 0.0)
    if cfg > 0.0:
        payload["cfg"] = cfg
    shift = (config.get("shift") or "").strip()
    if shift:
        options.append(f"shift={shift}")
    spark = (config.get("spark") or "off").strip()
    if spark in {"on", "off"}:
        options.append(f"spark={spark}")
    if options:
        payload["options"] = options
    return payload


class TelaServerConfig:
    @classmethod
    def INPUT_TYPES(cls):
        models = _discover_safetensors("diffusion_models", exclude_w6a8=True) or ["MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors"]
        default_model = (
            "MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors"
            if "MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors" in models
            else models[0]
        )
        loras = ["none"] + _discover_safetensors("loras")
        default_lora = (
            "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
            if "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors" in loras
            else "none"
        )
        return {
            "required": {
                "server_url": ("STRING", {"default": DEFAULT_SERVER_URL}),
                "model": (models, {"default": default_model}),
                "dit_quant": (["auto", "int8", "w4a8", "w4a4", "bf16"], {"default": "auto"}),
                "text_quant": (["w4a8", "auto", "int4", "int8", "bf16"], {"default": "w4a8"}),
                "lora_name": (loras, {"default": default_lora}),
                "lora_strength": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
                "lora_mode": (["auto", "fold", "branch"], {"default": "auto"}),
                "sampler": (
                    [
                        "euler",
                        "res_multistep",
                        "lcm",
                        "piflow",
                        "res_2s",
                        "er_sde",
                        "euler_ancestral",
                        "dpmpp_2m",
                        "dpmpp_2m_sde",
                        "dpmpp_3m_sde",
                    ],
                    {"default": "euler"},
                ),
                "steps": ("INT", {"default": 8, "min": 0, "max": 60}),
                "cfg": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 20.0, "step": 0.1}),
                "shift": ("STRING", {"default": "6/3"}),
                "knots": ("STRING", {"default": ""}),
                "spark": (["on", "off"], {"default": "on"}),
            }
        }

    RETURN_TYPES = ("TELA_CONFIG",)
    RETURN_NAMES = ("config",)
    FUNCTION = "build"
    CATEGORY = "tela"

    def build(
        self,
        server_url,
        model,
        dit_quant,
        text_quant,
        lora_name,
        lora_strength,
        lora_mode,
        sampler,
        steps,
        cfg,
        shift,
        knots,
        spark,
    ):
        return (
            {
                "server_url": server_url.strip().rstrip("/") or DEFAULT_SERVER_URL,
                "model": model,
                "dit_quant": dit_quant,
                "text_quant": text_quant,
                "lora_name": lora_name,
                "lora_strength": float(lora_strength),
                "lora_mode": lora_mode,
                "sampler": sampler,
                "steps": int(steps),
                "cfg": float(cfg),
                "shift": shift.strip(),
                "knots": knots.strip(),
                "spark": spark,
            },
        )


class TelaRefs:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {},
            "optional": {
                "prev_refs": ("TELA_REFS",),
                "ref_image_1": ("IMAGE",),
                "ref_image_2": ("IMAGE",),
                "ref_image_3": ("IMAGE",),
                "ref_video": ("VIDEO",),
                "ref_audio": ("AUDIO",),
            },
        }

    RETURN_TYPES = ("TELA_REFS",)
    RETURN_NAMES = ("refs",)
    FUNCTION = "pack"
    CATEGORY = "tela"

    def pack(
        self,
        prev_refs=None,
        ref_image_1=None,
        ref_image_2=None,
        ref_image_3=None,
        ref_video=None,
        ref_audio=None,
    ):
        uris = list(prev_refs) if isinstance(prev_refs, (list, tuple)) else []
        for img in (ref_image_1, ref_image_2, ref_image_3):
            if img is not None:
                uris.append(_image_tensor_to_data_uri(img))
        if ref_video is not None:
            uris.append(_video_input_to_data_uri(ref_video))
        if ref_audio is not None:
            uris.append(_audio_input_to_data_uri(ref_audio))
        return (uris,)


class TelaVideoRender:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "config": ("TELA_CONFIG",),
                "prompt": ("STRING", {"multiline": True, "default": ""}),
                "width": ("INT", {"default": 832, "min": 256, "max": 2048, "step": 32}),
                "height": ("INT", {"default": 480, "min": 256, "max": 2048, "step": 32}),
                "frames": ("INT", {"default": 124, "min": 5, "max": 651, "step": 1}),
                "seed": ("INT", {"default": 42, "min": -1, "max": 0x7FFFFFFF}),
                "audio": (["generate", "forced", "none"], {"default": "generate"}),
            },
            "optional": {
                "first_frame": ("IMAGE",),
                "last_frame": ("IMAGE",),
                "refs": ("TELA_REFS",),
                "prompt_neg": ("STRING", {"multiline": True, "default": ""}),
                "crf": ("INT", {"default": 16, "min": 0, "max": 51}),
                "free_vram_after": ("BOOLEAN", {"default": False}),
            },
        }

    RETURN_TYPES = ("VIDEO", "STRING")
    RETURN_NAMES = ("video", "video_path")
    FUNCTION = "render"
    CATEGORY = "tela"

    def render(
        self,
        config,
        prompt,
        width,
        height,
        frames,
        seed,
        audio,
        first_frame=None,
        last_frame=None,
        refs=None,
        prompt_neg="",
        crf=16,
        free_vram_after=False,
    ):
        base = (config.get("server_url") or DEFAULT_SERVER_URL).rstrip("/")
        payload = _build_config_payload(config)
        payload.update(
            {
                "prompt": prompt,
                "size": f"{int(width)}x{int(height)}",
                "frames": int(frames),
                "seed": int(seed),
                "audio": audio,
                "crf": int(crf),
            }
        )
        if prompt_neg and prompt_neg.strip():
            payload["prompt_neg"] = prompt_neg.strip()
        if first_frame is not None:
            payload["first_frame"] = _image_tensor_to_data_uri(first_frame)
        if last_frame is not None:
            payload["last_frame"] = _image_tensor_to_data_uri(last_frame)
        if refs:
            payload["refs"] = list(refs)

        pbar = None
        try:
            import comfy.utils

            pbar = comfy.utils.ProgressBar(100)
        except Exception:
            pbar = None

        job = _json_request(base + "/v1/videos", method="POST", payload=payload, timeout=300)
        job_id = job["id"]
        last_pct = 0
        try:
            while job.get("status") in ("queued", "in_progress"):
                pct = int(job.get("progress") or 0)
                if pbar is not None and pct > last_pct:
                    pbar.update_absolute(min(pct, 100), 100)
                    last_pct = pct
                time.sleep(0.5)
                job = _json_request(f"{base}/v1/videos/{job_id}", retry_budget_s=RETRY_BUDGET_S)
            if job.get("status") != "completed":
                err = (job.get("error") or {}).get("message") or str(job.get("error") or "unknown error")
                raise RuntimeError(f"TELA 视频任务 {job_id} 失败: {err}")
            if pbar is not None:
                pbar.update_absolute(100, 100)
            _, mp4_bytes = _http_request(f"{base}/v1/videos/{job_id}/content", retry_budget_s=RETRY_BUDGET_S)
        finally:
            _delete_video_job(base, job_id)

        try:
            import folder_paths

            temp_dir = Path(folder_paths.get_temp_directory())
        except Exception:
            temp_dir = Path(tempfile.gettempdir())
        temp_dir.mkdir(parents=True, exist_ok=True)
        out_file = temp_dir / f"tela_{job_id}.mp4"
        out_file.write_bytes(mp4_bytes)

        if free_vram_after:
            try:
                _json_request(f"{base}/free", method="POST", timeout=30)
            except Exception:
                pass

        from comfy_api.latest import InputImpl

        return (InputImpl.VideoFromFile(str(out_file)), str(out_file))


class TelaImageRender:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "config": ("TELA_CONFIG",),
                "prompt": ("STRING", {"multiline": True, "default": ""}),
                "width": ("INT", {"default": 1024, "min": 256, "max": 4096, "step": 32}),
                "height": ("INT", {"default": 1024, "min": 256, "max": 4096, "step": 32}),
                "seed": ("INT", {"default": 42, "min": -1, "max": 0x7FFFFFFF}),
            },
            "optional": {
                "ref_image": ("IMAGE",),
                "prompt_neg": ("STRING", {"multiline": True, "default": ""}),
            },
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "render"
    CATEGORY = "tela"

    def render(self, config, prompt, width, height, seed, ref_image=None, prompt_neg=""):
        base = (config.get("server_url") or DEFAULT_SERVER_URL).rstrip("/")
        payload = _build_config_payload(config)
        payload.update(
            {
                "prompt": prompt,
                "size": f"{int(width)}x{int(height)}",
                "seed": int(seed),
                "response_format": "b64_json",
            }
        )
        if prompt_neg and prompt_neg.strip():
            payload["prompt_neg"] = prompt_neg.strip()
        endpoint = "/v1/images/generations"
        if ref_image is not None:
            payload["image"] = _image_tensor_to_data_uri(ref_image)
            endpoint = "/v1/images/edits"
        resp = _json_request(base + endpoint, method="POST", payload=payload, timeout=600)
        png_bytes = base64.b64decode(resp["data"][0]["b64_json"])
        return (_png_bytes_to_tensor(png_bytes),)


class TelaFreeVRAM:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "server_url": ("STRING", {"default": DEFAULT_SERVER_URL}),
                "release_ram": ("BOOLEAN", {"default": False}),
            },
            "optional": {
                "trigger": (ANY_TYPE,),
            },
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("status",)
    FUNCTION = "free"
    OUTPUT_NODE = True
    CATEGORY = "tela"

    def free(self, server_url, release_ram=False, trigger=None):
        base = server_url.strip().rstrip("/") or DEFAULT_SERVER_URL
        url = f"{base}/free?hard=1" if release_ram else f"{base}/free"
        res = _json_request(url, method="POST", timeout=30)
        free_mb = res.get("vram_free_mb")
        total_mb = res.get("vram_total_mb")
        if free_mb is not None and total_mb is not None:
            msg = f"TELA 显存已释放 ({free_mb}/{total_mb} MiB 可用)"
        elif not res.get("child_running", True):
            msg = "TELA 推理进程已停止（显存与主机内存已完全释放）"
        else:
            msg = json.dumps(res, ensure_ascii=False)
        return (msg,)


NODE_CLASS_MAPPINGS = {
    "TelaServerConfig": TelaServerConfig,
    "TelaRefs": TelaRefs,
    "TelaVideoRender": TelaVideoRender,
    "TelaImageRender": TelaImageRender,
    "TelaFreeVRAM": TelaFreeVRAM,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "TelaServerConfig": "TELA 服务与模型配置",
    "TelaRefs": "TELA 参考素材 (图/视频/音频)",
    "TelaVideoRender": "TELA 视频生成 (H3)",
    "TelaImageRender": "TELA 图像生成 (H3)",
    "TelaFreeVRAM": "TELA 释放显存",
}

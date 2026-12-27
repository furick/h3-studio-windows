"""Unified local llama-server VLM runtime shared by planning, native H3 Writer, and Agent Director."""
from __future__ import annotations

import asyncio
import base64
import io
import math
import os
from pathlib import Path
import re
import socket
import time
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

import engine

HOME = engine.HOME
EXECUTABLE = HOME / "llama" / "llama-server.exe"
MODEL_DIR = HOME / "planner-model"

# Legacy paths preserved for compatibility with existing checks/tests.
WEIGHTS_9B = MODEL_DIR / "Qwen3.5-9B-Q4_K_M.gguf"
VISION_9B = MODEL_DIR / "mmproj-F16.gguf"

MODEL_27B_DIR = MODEL_DIR / "qwen38-27b"
WEIGHTS_27B = MODEL_27B_DIR / "Qwen3.8-27B-Uncensored-noMTP-IQ3_S.gguf"
VISION_27B = MODEL_27B_DIR / "Qwen3.8-27B-Uncensored-vision-f16.gguf"

MODELS: dict[str, dict[str, Any]] = {
    "27b": {
        "label": "Qwen3.8-27B-Uncensored",
        "weights": WEIGHTS_27B,
        "vision": VISION_27B,
        "revision": MODEL_27B_DIR / "revision.txt",
        "ctx": 16384,
        "extra_args": [
            "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
            "--override-kv", "qwen35.nextn_predict_layers=int:0",
        ],
        "startup_timeout": 180.0,
    },
    "9b": {
        "label": "Qwen3.5-9B",
        "weights": WEIGHTS_9B,
        "vision": VISION_9B,
        "revision": MODEL_DIR / "revision.txt",
        "ctx": 12288,
        "extra_args": ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"],
        "startup_timeout": 120.0,
    },
}

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)


def model_ready(model_key: str) -> bool:
    if model_key == "4b":
        try:
            cfg = engine.config()
            engines = cfg.get("llm_engines", {})
            return (
                cfg.get("mcp_visual_inspection") in ("wangp", "both")
                and engines.get("deepy") == "qwen35_4b"
                and engines.get("visual_inspector", "auto") in ("auto", "qwen35_4b")
            )
        except Exception:
            return False
    spec = MODELS.get(model_key)
    if not spec or not EXECUTABLE.is_file():
        return False
    return all(
        Path(p).is_file()
        for p in (spec["weights"], spec["vision"], spec["revision"])
    )


def available_models() -> dict[str, bool]:
    return {
        "27b_ready": model_ready("27b"),
        "9b_ready": model_ready("9b"),
        "4b_ready": model_ready("4b"),
    }


def strip_thinking(text: str) -> str:
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    cleaned = cleaned.strip()
    fence = chr(96) * 3
    if cleaned.startswith(fence):
        first_nl = cleaned.find("\n")
        if first_nl != -1:
            cleaned = cleaned[first_nl + 1 :]
        if cleaned.endswith(fence):
            cleaned = cleaned[: -len(fence)]
    return cleaned.strip()


def encode_image(path: Path, max_edge: int = 1024, quality: int = 90) -> str:
    """Encode an image as a high-clarity JPEG data URI for local VLM vision input."""
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _load_badge_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\consolab.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def build_contact_sheets(
    image_paths: list[Path],
    *,
    cols: int = 4,
    cell_size: int = 384,
    max_per_sheet: int = 16,
    label_prefix: str = "#",
    start_index: int = 0,
    quality: int = 88,
) -> list[tuple[list[int], str]]:
    """Render numbered contact sheet(s) so the VLM can inspect an entire sequence at once."""
    if not image_paths:
        return []
    sheets: list[tuple[list[int], str]] = []
    font = _load_badge_font(max(18, cell_size // 14))
    pad = 8

    for offset in range(0, len(image_paths), max_per_sheet):
        chunk = image_paths[offset : offset + max_per_sheet]
        indices = [start_index + offset + i for i in range(len(chunk))]
        actual_cols = min(cols, len(chunk))
        rows = math.ceil(len(chunk) / actual_cols)
        sheet_w = actual_cols * cell_size + (actual_cols + 1) * pad
        sheet_h = rows * cell_size + (rows + 1) * pad
        canvas = Image.new("RGB", (sheet_w, sheet_h), (18, 22, 20))
        draw = ImageDraw.Draw(canvas)

        for local_i, path in enumerate(chunk):
            r, c = divmod(local_i, actual_cols)
            x0 = pad + c * (cell_size + pad)
            y0 = pad + r * (cell_size + pad)
            draw.rectangle([x0, y0, x0 + cell_size - 1, y0 + cell_size - 1], fill=(12, 14, 16), outline=(56, 70, 64))
            try:
                with Image.open(path) as img:
                    rgb = ImageOps.exif_transpose(img).convert("RGB")
                    fitted = ImageOps.contain(rgb, (cell_size - 4, cell_size - 4), Image.Resampling.LANCZOS)
                px = x0 + (cell_size - fitted.width) // 2
                py = y0 + (cell_size - fitted.height) // 2
                canvas.paste(fitted, (px, py))
            except Exception:
                pass
            tag = f"{label_prefix}{indices[local_i]}"
            bbox = draw.textbbox((0, 0), tag, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            bx1 = x0 + tw + 16
            by1 = y0 + th + 12
            draw.rectangle([x0 + 2, y0 + 2, bx1, by1], fill=(16, 36, 28), outline=(164, 239, 192))
            draw.text((x0 + 9, y0 + 5), tag, fill=(196, 255, 220), font=font)

        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=quality, optimize=True)
        uri = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        sheets.append((indices, uri))
    return sheets


class VLMRuntime:
    """Manages one warm local llama-server.exe process for all VLM tasks in a batch."""

    def __init__(self, model: str = "27b"):
        if model not in MODELS:
            raise ValueError(f"不支持的本地 VLM 模型标识：{model}")
        self.model = model
        self.spec = MODELS[model]
        self.port: int | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.client: httpx.AsyncClient | None = None
        self.log = None

    async def __aenter__(self) -> "VLMRuntime":
        await self.start()
        return self

    async def __aexit__(self, *_args) -> None:
        await self.close()

    async def start(self) -> None:
        if not model_ready(self.model):
            label = self.spec["label"]
            raise RuntimeError(
                f"{label} 的本地权重尚未齐全（{self.spec['weights']}）。"
                "请先完成下载，或切换到已就绪的其他本地模型。"
            )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

        cmd = [
            str(EXECUTABLE),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-m", str(self.spec["weights"]),
            "--mmproj", str(self.spec["vision"]),
            "-ngl", "99",
            "-c", str(self.spec["ctx"]),
            "--parallel", "1",
            "--jinja",
            "--no-webui",
            "--no-ui-mcp-proxy",
            "--reasoning", "off",
            "--no-reasoning-preserve",
            "--image-min-tokens", "1024",
            *self.spec["extra_args"],
        ]

        self.log = (HOME / "planner-runtime.log").open("ab")
        try:
            self.process = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=EXECUTABLE.parent,
                stdout=self.log,
                stderr=self.log,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            self.client = httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{self.port}",
                trust_env=False,
                timeout=httpx.Timeout(connect=10.0, read=240.0, write=120.0, pool=10.0),
            )
            deadline = time.monotonic() + float(self.spec["startup_timeout"])
            while time.monotonic() < deadline:
                if self.process.returncode is not None:
                    raise RuntimeError(
                        f"{self.spec['label']} 加载失败（退出码 {self.process.returncode}），请查看 planner-runtime.log。"
                    )
                try:
                    resp = await self.client.get("/health", timeout=2.0)
                    if resp.status_code == 200:
                        return
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.4)
            raise RuntimeError(f"{self.spec['label']} 加载超时。")
        except BaseException:
            await self.close()
            raise

    def force_kill_sync(self) -> None:
        """Synchronously kill llama-server.exe immediately if an async task is cancelled."""
        proc = self.process
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass

    async def close(self) -> None:
        client, self.client = self.client, None
        proc, self.process = self.process, None
        log, self.log = self.log, None
        if client is not None:
            try:
                await asyncio.shield(client.aclose())
            except BaseException:
                pass
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (TimeoutError, asyncio.CancelledError):
                    proc.kill()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except BaseException:
                        pass
            except BaseException:
                try:
                    proc.kill()
                except Exception:
                    pass
        if log is not None:
            try:
                log.close()
            except Exception:
                pass

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.2,
        top_p: float = 0.85,
        top_k: int = 20,
        min_p: float = 0.05,
        repeat_penalty: float = 1.08,
        presence_penalty: float = 0.4,
        max_tokens: int = 1200,
        json_schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        enable_thinking: bool = False,
        timeout: float = 210.0,
    ) -> str:
        if self.client is None:
            raise RuntimeError("本地 VLM 运行时未启动。")
        payload: dict[str, Any] = {
            "messages": messages,
            "temperature": temperature,
            "top_p": top_p,
            "top_k": top_k,
            "min_p": min_p,
            "repeat_penalty": repeat_penalty,
            "presence_penalty": presence_penalty,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": bool(enable_thinking)},
        }
        if json_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": True,
                    "schema": json_schema,
                },
            }
        response = await self.client.post("/v1/chat/completions", json=payload, timeout=timeout)
        if not response.is_success:
            detail = ""
            try:
                err = response.json().get("error", {})
                detail = str(err.get("message", "")) if isinstance(err, dict) else str(err)
            except Exception:
                detail = response.text[:220]
            raise RuntimeError(f"本机 VLM 请求失败（HTTP {response.status_code}）{detail[:260]}")
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("本机 VLM 未返回任何输出。")
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        return strip_thinking(content)

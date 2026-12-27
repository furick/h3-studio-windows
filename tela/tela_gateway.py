"""Local HTTP gateway for sfumato tela serve.

Exposes an OpenAI-compatible /v1/* + /health + /free server on 127.0.0.1:8765
that manages a single child `tela.exe serve` instance on an internal loopback
port. Keeps the child warm across consecutive requests with the same
(checkpoint, quant, loras) profile and cleanly restarts it on profile switch
(e.g. FL2VA + 8-step Turbo :fold <-> Ref2VA + 4-step Turbo :fold <-> INT4 W4A8).
"""
from __future__ import annotations

import argparse
import asyncio
import atexit
import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
import httpx
import uvicorn

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [tela-gateway] %(levelname)s %(message)s",
    stream=sys.stderr,
)
LOG = logging.getLogger("tela-gateway")

TELA_ROOT = Path(__file__).resolve().parent
TELA_BIN = TELA_ROOT / "bin" / "tela.exe"
TELA_MODELS = Path(os.environ.get("TELA_MODELS") or (TELA_ROOT / "models"))
COMFYUI_MODELS = Path(
    os.environ.get("COMFYUI_MODELS")
    or r"D:\Projects\video_gen\comfyui\ComfyUI_windows_portable\ComfyUI\models"
)
TELA_CACHE = Path(os.environ.get("TELA_CACHE") or (TELA_ROOT / "cache"))
TEMP_JOBS_DIR = TELA_ROOT / "temp_jobs"
CHILD_LOG_DIR = TELA_ROOT / "logs"

DEFAULT_CHECKPOINT = os.environ.get(
    "TELA_DEFAULT_CHECKPOINT",
    "MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors",
)
DEFAULT_TEXT_QUANT = os.environ.get("TELA_DEFAULT_TEXT_QUANT", "w4a8")
DEFAULT_VAE_DEC_QUANT = os.environ.get("TELA_DEFAULT_VAE_DEC_QUANT", "int8")
DEFAULT_LORA = os.environ.get(
    "TELA_DEFAULT_LORA",
    "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors:1.0:fold",
)
INTERNAL_HOST = "127.0.0.1"
INTERNAL_PORT = int(os.environ.get("TELA_INTERNAL_PORT", "18765"))
TELA_VERSION = "0.5.19"

SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._\-]+$")
SAFE_QUANT_RE = re.compile(
    r"^(dit|text|attn|attn-dense|attn-sparse|vae-video-enc|vae-video-dec)"
    r"=(auto|bf16|fp16|f16|fp8|fp4|int8|int8:bf16|int4|w4a8|w4a4|nvfp4|nvfp4a8)$"
)
SAFE_LORA_SPEC_RE = re.compile(
    r"^[A-Za-z0-9._\-]+\.safetensors(?::[0-9]+(?:\.[0-9]+)?(?::(?:fold|branch|ref))?)?$"
)


def _create_kill_on_close_job() -> int | None:
    """Create a Windows Job Object so child tela.exe dies if gateway exits."""
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.INT,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception as exc:
        LOG.warning("Unable to create Windows Job Object: %s", exc)
        return None


def _assign_pid_to_job(job: int | None, pid: int) -> None:
    if not job or os.name != "nt":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        PROCESS_ALL_ACCESS = 0x1F0FFF
        handle = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, int(pid))
        if handle:
            try:
                kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(handle))
            finally:
                kernel32.CloseHandle(handle)
    except Exception as exc:
        LOG.warning("Failed to assign child PID %s to Job Object: %s", pid, exc)


def _discover_files(subdir: str) -> list[dict[str, Any]]:
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for source, root in (("tela", TELA_MODELS), ("comfyui", COMFYUI_MODELS)):
        folder = root / subdir
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.suffix.lower() != ".safetensors":
                continue
            if subdir == "diffusion_models" and "w6a8" in entry.name.lower():
                continue
            if entry.name in seen:
                continue
            seen.add(entry.name)
            st = entry.stat()
            lower = entry.name.lower()
            fmt = "INT4" if "int4" in lower else ("INT8" if "int8" in lower else ("NVFP4" if "nvfp4" in lower else "safetensors"))
            items.append(
                {
                    "id": entry.name,
                    "object": "model",
                    "created": int(st.st_mtime),
                    "owned_by": "tela",
                    "source": source,
                    "bytes": st.st_size,
                    "format": fmt,
                    "family": "h3",
                    "default_fps": 24.0,
                    "upscaler": False,
                    "capabilities": {"image": True, "video": True, "audio": True},
                }
            )
    return items


def _is_image_only_checkpoint(checkpoint: str) -> bool:
    lower = (checkpoint or "").lower()
    return "h3_image" in lower or "h3-image" in lower


def _discover_capabilities() -> dict[str, Any]:
    diff_models = [m["id"] for m in _discover_files("diffusion_models")]
    loras = [m["id"] for m in _discover_files("loras")]
    vaes = [m["id"] for m in _discover_files("vae")]
    image_models = [m for m in diff_models if _is_image_only_checkpoint(m)]
    image_vaes = [v for v in vaes if "image_vae" in v.lower()]
    return {
        "diffusion_models": diff_models,
        "image_models": image_models,
        "image_vaes": image_vaes,
        "loras": loras,
        "h3_image_ready": bool(image_models),
        "image_vae_ready": bool(image_vaes),
    }


def _infer_dit_quant(checkpoint: str) -> str:
    lower = checkpoint.lower()
    if "int4" in lower:
        return "w4a8"
    if "nvfp4" in lower:
        return "nvfp4"
    return "int8"


def _validate_checkpoint(name: str) -> str:
    clean = name.strip()
    if not clean or not SAFE_FILENAME_RE.match(clean) or ".." in clean or not clean.endswith(".safetensors"):
        raise HTTPException(400, f"Invalid checkpoint name: {name!r}")
    for root in (TELA_MODELS, COMFYUI_MODELS):
        if (root / "diffusion_models" / clean).is_file():
            return clean
    raise HTTPException(404, f"Checkpoint not found in TELA_MODELS or COMFYUI_MODELS: {clean}")


def _validate_loras(raw: Any, dit_quant: str) -> tuple[str, ...]:
    if raw is None or raw == "" or raw == []:
        return ()
    entries = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, list) else None
    if entries is None:
        raise HTTPException(400, "'lora' must be a string or list of strings")
    result: list[str] = []
    for item in entries:
        if not isinstance(item, str):
            raise HTTPException(400, "Each 'lora' entry must be a string")
        spec = item.strip()
        if not spec or spec.lower() in {"none", "off"}:
            result = []
            continue
        if not SAFE_LORA_SPEC_RE.match(spec) or ".." in spec:
            raise HTTPException(400, f"Invalid lora spec: {spec!r}")
        parts = spec.split(":")
        fname = parts[0]
        if not any((root / "loras" / fname).is_file() for root in (TELA_MODELS, COMFYUI_MODELS)):
            raise HTTPException(404, f"LoRA file not found: {fname}")
        strength = parts[1] if len(parts) >= 2 else "1.0"
        if len(parts) >= 3:
            mode = parts[2]
        else:
            mode = "branch" if dit_quant in {"w4a8", "w4a4", "nvfp4", "nvfp4a8"} else "fold"
        if dit_quant in {"w4a8", "w4a4", "nvfp4", "nvfp4a8"} and mode == "fold":
            mode = "branch"
        result.append(f"{fname}:{strength}:{mode}")
    return tuple(result)


def _validate_quants(raw: Any, checkpoint: str) -> tuple[str, ...]:
    parts: dict[str, str] = {
        "dit": _infer_dit_quant(checkpoint),
        "text": DEFAULT_TEXT_QUANT,
    }
    if not _is_image_only_checkpoint(checkpoint):
        parts["vae-video-dec"] = DEFAULT_VAE_DEC_QUANT
    if raw:
        items = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, list) else None
        if items is None:
            raise HTTPException(400, "'quant' must be a string or list of strings")
        for item in items:
            if not isinstance(item, str):
                raise HTTPException(400, "Each 'quant' entry must be a string")
            for sub in item.split(","):
                entry = sub.strip()
                if not entry:
                    continue
                if not SAFE_QUANT_RE.match(entry):
                    raise HTTPException(400, f"Invalid quant entry: {entry!r}")
                k, v = entry.split("=", 1)
                if k == "dit" and v == "auto":
                    v = _infer_dit_quant(checkpoint)
                parts[k] = v
    return tuple(f"{k}={parts[k]}" for k in sorted(parts))


class TelaManager:
    def __init__(self, internal_port: int = INTERNAL_PORT):
        self.internal_port = internal_port
        self.internal_base = f"http://{INTERNAL_HOST}:{internal_port}"
        self.lock = asyncio.Lock()
        self.proc: subprocess.Popen | None = None
        self.profile: tuple[str, tuple[str, ...], tuple[str, ...]] | None = None
        self.job_handle = _create_kill_on_close_job()
        self.http = httpx.AsyncClient(
            base_url=self.internal_base,
            timeout=httpx.Timeout(connect=10.0, read=600.0, write=120.0, pool=10.0),
            trust_env=False,
        )
        self.cached_jobs: dict[str, dict[str, Any]] = {}
        self.active_job_ids: set[str] = set()
        TEMP_JOBS_DIR.mkdir(parents=True, exist_ok=True)
        CHILD_LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._out_fp = None
        self._err_fp = None
        atexit.register(self._sync_kill)

    def _sync_kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        for fp in (self._out_fp, self._err_fp):
            if fp:
                try:
                    fp.close()
                except Exception:
                    pass

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    async def child_health(self) -> dict[str, Any] | None:
        if not self.is_running():
            return None
        try:
            r = await self.http.get("/health", timeout=3.0)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        return None

    async def _cache_unfetched_completed_jobs(self) -> None:
        """Before stopping child, save any completed video artifacts not yet deleted."""
        if not self.is_running():
            return
        for job_id in list(self.active_job_ids):
            try:
                r = await self.http.get(f"/v1/videos/{job_id}", timeout=5.0)
                if r.status_code != 200:
                    self.active_job_ids.discard(job_id)
                    continue
                meta = r.json()
                if meta.get("status") == "completed":
                    dst = TEMP_JOBS_DIR / f"{job_id}.mp4"
                    async with self.http.stream("GET", f"/v1/videos/{job_id}/content", timeout=60.0) as resp:
                        if resp.status_code == 200:
                            with dst.open("wb") as fp:
                                async for chunk in resp.aiter_bytes():
                                    fp.write(chunk)
                            self.cached_jobs[job_id] = {"meta": meta, "file": dst}
                elif meta.get("status") == "failed":
                    self.cached_jobs[job_id] = {"meta": meta, "file": None}
                self.active_job_ids.discard(job_id)
            except Exception as exc:
                LOG.warning("Failed caching job %s before profile switch: %s", job_id, exc)

    async def _wait_child_idle(self) -> None:
        while self.is_running():
            h = await self.child_health()
            if not h:
                break
            if (h.get("jobs_in_progress") or 0) == 0 and (h.get("jobs_queued") or 0) == 0:
                return
            await asyncio.sleep(0.5)

    async def stop_child(self, *, cache_completed: bool = True) -> None:
        if not self.is_running():
            self.proc = None
            self.profile = None
            return
        if cache_completed:
            await self._cache_unfetched_completed_jobs()
        LOG.info("Stopping child tela.exe serve (pid=%s)", self.proc.pid)
        try:
            self.proc.terminate()
            for _ in range(15):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.15)
            if self.proc.poll() is None:
                self.proc.kill()
                await asyncio.sleep(0.2)
        except Exception as exc:
            LOG.warning("Error stopping child tela.exe: %s", exc)
        self.proc = None
        self.profile = None
        for fp in (self._out_fp, self._err_fp):
            if fp:
                try:
                    fp.close()
                except Exception:
                    pass
        self._out_fp = None
        self._err_fp = None

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        self.active_job_ids.discard(job_id)
        cached = self.cached_jobs.pop(job_id, None)
        if cached:
            if cached.get("file"):
                Path(cached["file"]).unlink(missing_ok=True)
            return {"id": job_id, "status": "cancelled", "killed_child": False}
        if not self.is_running():
            return {"id": job_id, "status": "cancelled", "killed_child": False}
        try:
            r = await self.http.get(f"/v1/videos/{job_id}", timeout=2.5)
            if r.status_code == 200:
                status = (r.json() or {}).get("status")
                if status == "queued":
                    d = await self.http.delete(f"/v1/videos/{job_id}", timeout=5.0)
                    if d.status_code < 400:
                        return {"id": job_id, "status": "cancelled", "killed_child": False}
        except Exception:
            pass
        LOG.warning("Force-cancelling active TELA job %s by terminating child tela.exe", job_id)
        await self.stop_child(cache_completed=False)
        return {"id": job_id, "status": "cancelled", "killed_child": True}

    async def ensure_profile(
        self,
        checkpoint: str,
        quants: tuple[str, ...],
        loras: tuple[str, ...],
    ) -> None:
        target = (checkpoint, quants, loras)
        async with self.lock:
            if self.is_running() and self.profile == target:
                h = await self.child_health()
                if h and h.get("ready"):
                    return
            if self.is_running():
                await self._wait_child_idle()
                await self.stop_child()

            cmd = [
                str(TELA_BIN),
                "serve",
                "--listen",
                f"{INTERNAL_HOST}:{self.internal_port}",
                "--checkpoint",
                checkpoint,
            ]
            for q in quants:
                cmd.extend(["--quant", q])
            if not loras:
                cmd.extend(["--lora", "none"])
            else:
                for l in loras:
                    cmd.extend(["--lora", l])

            env = os.environ.copy()
            env["TELA_MODELS"] = str(TELA_MODELS)
            env["COMFYUI_MODELS"] = str(COMFYUI_MODELS)
            env["TELA_CACHE"] = str(TELA_CACHE)
            bin_dir = str(TELA_BIN.parent)
            if bin_dir.lower() not in env.get("PATH", "").lower():
                env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")

            out_path = CHILD_LOG_DIR / "tela_child_stdout.log"
            err_path = CHILD_LOG_DIR / "tela_child_stderr.log"
            self._out_fp = out_path.open("ab")
            self._err_fp = err_path.open("ab")

            LOG.info("Starting child tela.exe serve: %s", " ".join(cmd))
            creationflags = 0x08000000 if os.name == "nt" else 0
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(TELA_ROOT),
                env=env,
                stdout=self._out_fp,
                stderr=self._err_fp,
                creationflags=creationflags,
            )
            _assign_pid_to_job(self.job_handle, self.proc.pid)
            self.profile = target

            deadline = time.monotonic() + 180.0
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    exit_code = self.proc.returncode
                    tail = ""
                    try:
                        tail = err_path.read_text(encoding="utf-8", errors="replace")[-1200:]
                    except Exception:
                        pass
                    self.proc = None
                    self.profile = None
                    raise HTTPException(
                        500,
                        f"tela.exe serve exited unexpectedly (code={exit_code}): {tail}",
                    )
                h = await self.child_health()
                if h and h.get("ready"):
                    LOG.info("Child tela.exe serve ready: model=%s loras=%s", checkpoint, loras)
                    return
                await asyncio.sleep(0.4)
            await self.stop_child()
            raise HTTPException(504, "Timed out waiting for tela.exe serve to load weights.")

    async def free_vram(self, hard: bool = False) -> dict[str, Any]:
        async with self.lock:
            if not self.is_running():
                return {"ok": True, "status": "ok", "child_running": False, "hard": hard}
            h = await self.child_health()
            if h and ((h.get("jobs_in_progress") or 0) > 0 or (h.get("jobs_queued") or 0) > 0):
                raise HTTPException(409, "Cannot free VRAM while TELA video jobs are active or queued.")
            if hard:
                await self.stop_child()
                return {"ok": True, "status": "ok", "child_running": False, "hard": True}
            r = await self.http.post("/free", timeout=30.0)
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {"raw": r.text}
            if r.status_code >= 400:
                raise HTTPException(r.status_code, data)
            data["child_running"] = True
            data["hard"] = False
            return data

    async def close(self) -> None:
        await self.stop_child()
        await self.http.aclose()


manager = TelaManager()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    await manager.close()


app = FastAPI(title="Tela Local Gateway", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)


def _parse_profile_from_payload(payload: dict[str, Any]) -> tuple[str, tuple[str, ...], tuple[str, ...], dict[str, Any]]:
    forwarded = dict(payload)
    raw_model = forwarded.get("model") or DEFAULT_CHECKPOINT
    checkpoint = _validate_checkpoint(str(raw_model))
    forwarded["model"] = checkpoint

    raw_quant = forwarded.pop("quant", None)
    quants = _validate_quants(raw_quant, checkpoint)
    dit_quant = next((q.split("=", 1)[1] for q in quants if q.startswith("dit=")), _infer_dit_quant(checkpoint))

    raw_lora = forwarded.pop("lora", None)
    if raw_lora is None and "loras" in forwarded:
        raw_lora = forwarded.pop("loras")
    else:
        forwarded.pop("loras", None)

    if raw_lora is None:
        # Only inherit DEFAULT_LORA when checkpoint matches DEFAULT_CHECKPOINT
        if checkpoint == DEFAULT_CHECKPOINT and DEFAULT_LORA.lower() not in {"", "none", "off"}:
            loras = _validate_loras(DEFAULT_LORA, dit_quant)
        else:
            loras = ()
    else:
        loras = _validate_loras(raw_lora, dit_quant)

    # Also filter any blocked lora/quant keys inside options[]
    if isinstance(forwarded.get("options"), list):
        clean_opts = []
        extra_quants = []
        extra_loras = []
        for entry in forwarded["options"]:
            if not isinstance(entry, str) or "=" not in entry:
                clean_opts.append(entry)
                continue
            k, v = entry.split("=", 1)
            k_norm = k.strip().lower()
            if k_norm == "quant":
                extra_quants.append(v.strip())
            elif k_norm == "lora":
                extra_loras.append(v.strip())
            else:
                clean_opts.append(entry)
        if extra_quants:
            quants = _validate_quants(list(quants) + extra_quants, checkpoint)
            dit_quant = next((q.split("=", 1)[1] for q in quants if q.startswith("dit=")), dit_quant)
        if extra_loras:
            loras = _validate_loras(extra_loras, dit_quant)
        forwarded["options"] = clean_opts

    return checkpoint, quants, loras, forwarded


@app.get("/health")
async def health():
    h = await manager.child_health()
    profile_info = None
    if manager.profile:
        profile_info = {
            "checkpoint": manager.profile[0],
            "quant": list(manager.profile[1]),
            "loras": list(manager.profile[2]),
        }
    return {
        "ok": True,
        "status": "ok",
        "ready": True,
        "gateway": True,
        "version": TELA_VERSION,
        "child_running": manager.is_running(),
        "child_ready": bool(h and h.get("ready")),
        "active_profile": profile_info,
        "jobs_in_progress": (h or {}).get("jobs_in_progress", 0),
        "jobs_queued": (h or {}).get("jobs_queued", 0),
        "vram_free_mb": (h or {}).get("vram_free_mb"),
        "vram_total_mb": (h or {}).get("vram_total_mb"),
        "gpu": (h or {}).get("gpu", "RTX 4070 Ti SUPER"),
        "capabilities": _discover_capabilities(),
    }


@app.get("/v1/models")
async def list_models():
    return {"object": "list", "data": _discover_files("diffusion_models")}


@app.get("/v1/loras")
async def list_loras():
    return {"object": "list", "data": _discover_files("loras")}


@app.post("/free")
async def free_vram(request: Request, hard: bool = Query(False)):
    hard_flag = hard
    if not hard_flag:
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("hard"):
                hard_flag = True
        except Exception:
            pass
    return await manager.free_vram(hard=hard_flag)


@app.post("/v1/videos")
async def create_video(request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, f"Invalid JSON body: {exc}") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "JSON body must be an object")

    checkpoint, quants, loras, forwarded = _parse_profile_from_payload(payload)
    await manager.ensure_profile(checkpoint, quants, loras)

    resp = await manager.http.post("/v1/videos", json=forwarded, timeout=60.0)
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"raw": resp.text}
    if resp.status_code in (200, 202) and isinstance(data, dict) and data.get("id"):
        manager.active_job_ids.add(data["id"])
    return JSONResponse(content=data, status_code=resp.status_code)


@app.get("/v1/videos/{job_id}")
async def get_video(job_id: str):
    if job_id in manager.cached_jobs:
        return JSONResponse(content=manager.cached_jobs[job_id]["meta"])
    if not manager.is_running():
        raise HTTPException(404, f"Video job not found: {job_id}")
    resp = await manager.http.get(f"/v1/videos/{job_id}", timeout=30.0)
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))


@app.get("/v1/videos/{job_id}/content")
async def get_video_content(job_id: str):
    cached = manager.cached_jobs.get(job_id)
    if cached and cached.get("file") and Path(cached["file"]).is_file():
        return FileResponse(cached["file"], media_type="video/mp4")
    if not manager.is_running():
        raise HTTPException(404, f"Video content not found: {job_id}")
    resp = await manager.http.get(f"/v1/videos/{job_id}/content", timeout=120.0)
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "video/mp4"))


@app.post("/v1/videos/{job_id}/cancel")
async def cancel_video(job_id: str):
    return await manager.cancel_job(job_id)


@app.delete("/v1/videos/{job_id}")
async def delete_video(job_id: str):
    manager.active_job_ids.discard(job_id)
    cached = manager.cached_jobs.pop(job_id, None)
    if cached:
        if cached.get("file"):
            Path(cached["file"]).unlink(missing_ok=True)
        return {"id": job_id, "object": "video.deleted", "deleted": True}
    if not manager.is_running():
        return {"id": job_id, "object": "video.deleted", "deleted": True}
    resp = await manager.http.delete(f"/v1/videos/{job_id}", timeout=15.0)
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))


@app.post("/v1/images/generations")
async def create_image(request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, f"Invalid JSON body: {exc}") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "JSON body must be an object")
    checkpoint, quants, loras, forwarded = _parse_profile_from_payload(payload)
    await manager.ensure_profile(checkpoint, quants, loras)
    resp = await manager.http.post("/v1/images/generations", json=forwarded, timeout=600.0)
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))


@app.post("/v1/images/edits")
async def edit_image(request: Request):
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise HTTPException(400, "JSON body must be an object")
        checkpoint, quants, loras, forwarded = _parse_profile_from_payload(payload)
        # Normalize caller-friendly "refs" array into tela.exe's /v1/images/edits "image" field (string or array).
        if "refs" in forwarded:
            refs_val = forwarded.pop("refs")
            if refs_val and "image" not in forwarded and "images" not in forwarded:
                if isinstance(refs_val, list):
                    forwarded["image"] = refs_val[0] if len(refs_val) == 1 else refs_val
                else:
                    forwarded["image"] = refs_val
        await manager.ensure_profile(checkpoint, quants, loras)
        resp = await manager.http.post("/v1/images/edits", json=forwarded, timeout=600.0)
        return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))
    # Multipart fallback: ensure default profile loaded and proxy raw body
    if not manager.is_running():
        default_quants = _validate_quants(None, DEFAULT_CHECKPOINT)
        dit_q = _infer_dit_quant(DEFAULT_CHECKPOINT)
        default_loras = _validate_loras(DEFAULT_LORA, dit_q) if DEFAULT_LORA else ()
        await manager.ensure_profile(DEFAULT_CHECKPOINT, default_quants, default_loras)
    body = await request.body()
    resp = await manager.http.post(
        "/v1/images/edits",
        content=body,
        headers={"Content-Type": content_type},
        timeout=600.0,
    )
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Local HTTP gateway for sfumato tela serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TELA_GATEWAY_PORT", "8765")))
    parser.add_argument("--internal-port", type=int, default=INTERNAL_PORT)
    args = parser.parse_args()
    manager.internal_port = args.internal_port
    manager.internal_base = f"http://{INTERNAL_HOST}:{args.internal_port}"
    manager.http = httpx.AsyncClient(
        base_url=manager.internal_base,
        timeout=httpx.Timeout(connect=10.0, read=600.0, write=120.0, pool=10.0),
        trust_env=False,
    )
    LOG.info("Starting Tela Gateway on %s:%d (internal tela serve port %d)", args.host, args.port, args.internal_port)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

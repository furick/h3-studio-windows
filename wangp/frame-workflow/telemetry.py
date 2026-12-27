"""Sample device-wide dedicated VRAM and Windows physical RAM."""
from __future__ import annotations

import asyncio
import ctypes
from contextlib import asynccontextmanager
import os
import time
from uuid import uuid4


class Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (name, ctypes.c_uint64) for name in
        ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")
    ]


async def _terminate_process(process) -> None:
    if process is None or process.returncode is not None:
        return
    try:
        process.kill()
    except OSError:
        return
    try:
        async with asyncio.timeout(1.5):
            await process.wait()
    except BaseException:
        pass


async def sample() -> dict:
    result = {}
    if os.name == "nt":
        info = Memory(length=ctypes.sizeof(Memory))
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
            result.update(ram_mib=(info.total - info.available) // (1024 ** 2),
                          ram_total_mib=info.total // (1024 ** 2))
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            "nvidia-smi", "-i", "0",
            "--query-gpu=memory.used,memory.total,utilization.gpu,temperature.gpu",
            "--format=csv,noheader,nounits", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == "nt" else 0)
        # Use asyncio.timeout (not Python 3.11's asyncio.wait_for, which can swallow
        # external CancelledError when process.communicate() completes on the same tick).
        async with asyncio.timeout(3.0):
            out, _ = await process.communicate()
        if process.returncode == 0:
            for key, value in zip(("vram_mib", "vram_total_mib", "gpu_percent", "gpu_c"),
                                  out.decode("ascii", errors="replace").strip().split(",")):
                if value.strip().isdigit():
                    result[key] = int(value)
    except asyncio.CancelledError:
        await _terminate_process(process)
        raise
    except (OSError, TimeoutError):
        await _terminate_process(process)
    return result


@asynccontextmanager
async def stage(history, project, label, clip=None, take=None, gpu=True):
    started = time.monotonic()
    span = uuid4().hex
    history.begin(project["id"], span, clip["index"] if clip else None,
                  take["id"] if take else None, label)
    error = None
    sampler = None
    stopped = False

    async def record():
        values = await sample()
        if values:
            history.sample(span, round(time.monotonic() - started, 4), values)

    async def loop():
        tick = time.monotonic()
        while not stopped:
            tick += 1
            await asyncio.sleep(max(0, tick - time.monotonic()))
            if stopped:
                break
            await record()
            tick = max(tick, time.monotonic() - 1)

    try:
        if gpu:
            await record()
            sampler = asyncio.create_task(loop())
        yield
    except BaseException as failure:
        error = (str(failure) or type(failure).__name__)[:1800]
        raise
    finally:
        stopped = True
        if sampler:
            sampler.cancel()
            try:
                async with asyncio.timeout(5.0):
                    await asyncio.gather(sampler, return_exceptions=True)
            except BaseException:
                pass
            try:
                async with asyncio.timeout(4.0):
                    await record()
            except BaseException:
                pass
        history.finish(span, round(time.monotonic() - started, 3), error)

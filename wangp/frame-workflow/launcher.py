from __future__ import annotations

import argparse
import logging
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

import engine
import writer

PORT = 7862
URL = f"http://127.0.0.1:{PORT}/"


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def start_wangp() -> None:
    if listening(8000):
        return
    if listening(7860):
        print("WanGP 正在运行，当前实例没有启用 MCP。待生成结束并关闭原实例后，再运行启动文件。", flush=True)
        return
    writer.verify_local_writer()
    environment = os.environ.copy()
    for key, directory in {"GRADIO_TEMP_DIR": "temp", "HF_HOME": "hf-cache", "TORCH_HOME": "torch-cache"}.items():
        environment[key] = str(engine.WANGP / directory)
    environment["GRADIO_ANALYTICS_ENABLED"] = "False"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    log = engine.HOME / "wangp.log"
    with log.open("ab") as output:
        child = subprocess.Popen(
            [sys.executable, "-u", "wgp.py", "--offline", "--config", str(engine.CONFIG.parent),
             "--server-name", "127.0.0.1", "--server-port", "7860", "--mcp-webui", "--mcp-host", "127.0.0.1",
             "--mcp-port", "8000", "--mcp-api-version", "2.1", "--no-prevent-power-throttling"],
            cwd=engine.WANGP / "app", env=environment, stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
        )
    print(f"WanGP 正在启动，PID {child.pid}。日志：{log}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--web-only", action="store_true")
    parser.add_argument("--backend-only", action="store_true")
    args = parser.parse_args()
    if not args.web_only:
        try:
            start_wangp()
        except Exception:
            logging.exception("WanGP 启动失败")
    if args.backend_only:
        return
    if not args.no_browser:
        threading.Timer(0.7, webbrowser.open, args=(URL,)).start()
    if not listening(PORT):
        uvicorn.run("server:app", host="127.0.0.1", port=PORT, log_level="info")


if __name__ == "__main__":
    main()

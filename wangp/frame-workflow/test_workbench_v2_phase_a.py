"""Comprehensive tests for Workbench v2 Phase A upgrades."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image

import engine
import native_writer
import planner
import server
import tela_engine
import telemetry
import vlm_runtime


class FakeVLMRuntime:
    """In-memory deterministic VLM simulating Qwen3.8-27B across Pass 0, Pass 1, and Pass 2."""

    starts = 0
    closes = 0
    chat_calls = 0
    fail_writer_format_once = True

    def __init__(self, model="27b"):
        self.model = model
        self.closed = False

    async def start(self):
        FakeVLMRuntime.starts += 1

    def force_kill_sync(self):
        self.closed = True

    async def close(self):
        if not self.closed:
            self.closed = True
            FakeVLMRuntime.closes += 1

    async def chat(self, messages, *, json_schema=None, schema_name="response", **_kwargs):
        FakeVLMRuntime.chat_calls += 1
        if schema_name == "story_bible":
            return json.dumps({
                "title": "海边纸船奇遇",
                "logline": "一只折纸小船从窗台漂入雨夜海岸，镜头由近及远展现梦幻旅程。",
                "visual_style_bible": "Warm tungsten window light shifting to cool blue coastal rain, origami paper boat.",
                "key_anchor_frames": [0, 2],
                "shot_beats": [
                    {"shot_index": 0, "beat_summary": "纸船起步滑行", "recommended_seconds": 3, "suggested_refs": [], "continuity_note": "起幅特写"},
                    {"shot_index": 1, "beat_summary": "穿越霓虹水洼", "recommended_seconds": 7, "suggested_refs": [0], "continuity_note": "沿用第0帧纸船造型"},
                    {"shot_index": 2, "beat_summary": "驶向海面远景", "recommended_seconds": 5, "suggested_refs": [0], "continuity_note": "跨全序列参考#0"},
                ],
            }, ensure_ascii=False)
        if schema_name == "plan":
            user_text = messages[-1]["content"][0]["text"]
            if "This shot is index 0:" in user_text:
                return json.dumps({
                    "observation": "图0与图1为同一张桌上折纸船的相邻构图，光线一致。",
                    "route": "first_last", "start": 0, "end": 1, "refs": [], "seconds": 3,
                    "reason": "首尾帧连贯，适合3秒快节奏衔接。",
                    "base_prompt": "The paper boat slides gently across the wet wooden sill.", "uncertain": False,
                }, ensure_ascii=False)
            if "This shot is index 1:" in user_text:
                return json.dumps({
                    "observation": "图1与图2镜头跨度大，需引用第0帧保持纸船外观一致。",
                    "route": "reference", "start": 1, "end": None, "refs": [0], "seconds": 7,
                    "reason": "使用参考图保持主体一致并给足7秒运镜。",
                    "base_prompt": "The paper boat from the earlier frame floats across a rain-rippled puddle.", "uncertain": False,
                }, ensure_ascii=False)
            return json.dumps({
                "observation": "图2与图3为海岸远景，引用首帧#0保持船身折痕细节。",
                "route": "reference", "start": 2, "end": None, "refs": [0], "seconds": 5,
                "reason": "跨全序列参考第0帧外观。",
                "base_prompt": "Camera glides behind the paper boat sailing into misty blue surf.", "uncertain": False,
            }, ensure_ascii=False)

        # Native H3 Writer call
        sys_prompt = messages[0]["content"]
        is_ref = "Ref2VA" in sys_prompt
        if FakeVLMRuntime.fail_writer_format_once and not is_ref:
            FakeVLMRuntime.fail_writer_format_once = False
            return "Malformed output missing required fields."
        if is_ref:
            return (
                "subject_definitions:\n"
                "<Picture 1> is the starting frame at 0.00 seconds.\n"
                "<Subject 1> is the white origami paper boat from <Picture 2>, preserving its crisp folds.\n"
                "summary:\n"
                "[keyframe completion + reference generation] Animate <Subject 1> smoothly across rain-rippled water.\n"
                "retention_analysis:\n"
                "<Picture 1> (appears in [Shot 1]): fully_preserved - opening composition and wet wood surface.\n"
                "<Subject 1> (appears in [Shot 1]): fully_preserved - origami boat folds and warm highlights.\n"
                "detailed_description:\n"
                "The target video is a cinematic nocturnal miniature sequence. [Shot 1] Continuing directly from <Picture 1>, "
                "<Subject 1> glides gracefully across the rain-streaked surface as the camera tracks low along the water.\n"
                "overall_soundscape: Gentle rain patter, soft water ripples, distant surf.\n"
                "non_diegetic_music: N/A"
            )
        return (
            "integrated_multimodal_description: [Shot 1] Continuing from <Picture 1>, the origami paper boat slides smoothly "
            "across the wet wooden windowsill toward <Picture 2> as warm amber reflections shimmer on the rain-damp grain.\n"
            "overall_soundscape: Soft rain tapping on glass and light wooden friction.\n"
            "non_diegetic_music: N/A"
        )


class FakeTela:
    submitted: list[dict] = []
    cancelled: list[str] = []
    block_second_shot = False
    second_shot_started = threading.Event()

    def __init__(self, *_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def submit(self, payload):
        FakeTela.submitted.append(payload)
        return f"tela_job_{len(FakeTela.submitted)}"

    async def poll(self, job_id):
        if FakeTela.block_second_shot and job_id == FakeTela.submitted_id_to_block():
            FakeTela.second_shot_started.set()
            await asyncio.sleep(0.05)
            return {"id": job_id, "status": "in_progress", "progress": 35}
        return {"id": job_id, "status": "completed", "progress": 100}

    @staticmethod
    def submitted_id_to_block():
        return f"tela_job_{len(FakeTela.submitted)}"

    async def download(self, job_id, target):
        idx = int(job_id.split("_")[-1]) - 1
        frames = FakeTela.submitted[idx]["frames"]
        dur = frames / 24.0
        await engine.process(
            engine.ffmpeg(
                "-f", "lavfi", "-i", "color=teal:size=832x480:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=260:sample_rate=48000",
                "-t", f"{dur:.6f}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-threads", "2", "-preset", "ultrafast", str(target),
            )
        )

    async def cancel(self, job_id):
        FakeTela.cancelled.append(job_id)
        return True

    async def delete(self, _job_id):
        pass


def make_frames(n: int):
    result = []
    for i in range(1, n + 1):
        buf = io.BytesIO()
        Image.new("RGB", (320, 200), (30 * i % 255, 110, 160)).save(buf, "PNG")
        result.append(("files", (f"{i:03d}.png", buf.getvalue(), "image/png")))
    return result


def main():
    # 1. Pure unit checks: generic name detection, 3-10s frame grid, full-sequence ref indices
    assert planner.is_generic_project_name("001") is True
    assert planner.is_generic_project_name("IMG_20261212") is True
    assert planner.is_generic_project_name("图片项目") is True
    assert planner.is_generic_project_name("Screenshot_2026-01-01") is True
    assert planner.is_generic_project_name("雨夜橘猫短片") is False
    assert planner.is_generic_project_name("cyberpunk_chase") is False

    assert engine.video_frames(3) == 73
    assert engine.video_frames(5) == 124
    assert engine.video_frames(7) == 175
    assert engine.video_frames(10) == 226

    # Full-sequence cross-reference check: shot 8 referencing frame #0 is now valid!
    cross_plan = planner.Plan(
        observation="图8与图0为主角一致",
        route="reference", start=8, end=None, refs=[0], seconds=6,
        reason="跨全序列参考首帧", base_prompt="Continue action.", uncertain=False,
    ).check(8, total_images=10)
    assert cross_plan.refs == [0] and cross_plan.seconds == 6

    # 2. End-to-end offline-from-WanGP run:
    #    - WanGP MCP completely unreachable (raises ConnectError)
    #    - Single warm VLM handles Pass 0 (StoryBible + auto-title for "001") -> Pass 1 -> Pass 2 Native Writer (with retry!)
    #    - Variable 3s + 7s + 5s mixed TELA render + FFmpeg join
    @asynccontextmanager
    async def offline_wangp():
        raise httpx.ConnectError("WanGP is intentionally offline")
        yield  # pragma: no cover

    async def fake_sample():
        return {"vram_mib": 12400, "vram_total_mib": 16376, "ram_mib": 12000, "ram_total_mib": 32768, "gpu_c": 58, "gpu_percent": 82}

    async def fake_free(*, hard=False):
        return True

    async def fake_cancel(job_id):
        FakeTela.cancelled.append(job_id)
        return True

    async def fake_tela_health():
        return {"ready": True, "version": "0.5.19", "child_running": False, "message": ""}

    headers = {"X-Frame-Workflow": "1"}
    with tempfile.TemporaryDirectory(dir=engine.HOME) as root, \
            patch.object(server, "RUNS", Path(root)), \
            patch.object(engine, "connect", offline_wangp), \
            patch.object(vlm_runtime, "VLMRuntime", FakeVLMRuntime), \
            patch.object(vlm_runtime, "available_models", lambda: {"27b_ready": True, "9b_ready": True, "4b_ready": False}), \
            patch.object(telemetry, "sample", fake_sample), \
            patch.object(tela_engine, "TelaClient", FakeTela), \
            patch.object(tela_engine, "free_vram", fake_free), \
            patch.object(tela_engine, "cancel_job", fake_cancel), \
            patch.object(tela_engine, "health", fake_tela_health), \
            TestClient(server.app, base_url="http://127.0.0.1:7862") as client:

        # Health reports standalone_ready=True even while WanGP is offline!
        h = client.get("/api/health").json()
        assert h["ready"] is False and h["tela_ready"] is True and h["standalone_ready"] is True
        caps = client.get("/api/capabilities").json()
        assert caps["native_writer"] and caps["stop_and_delete"] and caps["variable_duration"]

        # Create project with generic name "001" -> auto-titled to "海边纸船奇遇", 3s + 7s + 5s variable clips
        resp = client.post(
            "/api/projects",
            data={
                "name": "001", "user_named": "false", "style": "雨夜梦幻纸船短片",
                "seconds": "5", "duration_mode": "auto", "resolution": "832x480",
                "sound_enabled": "true", "mode": "render",
                "planner_model": "27b", "writer_mode": "native",
                "video_backend": "tela", "tela_spark": "true",
            },
            files=make_frames(4),
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        proj_id = resp.json()["id"]
        url = f"/api/projects/{proj_id}"

        def wait_for(target_statuses):
            if isinstance(target_statuses, str):
                target_statuses = {target_statuses}
            for _ in range(300):
                data = client.get(url).json()
                if data["status"] in target_statuses:
                    return data
                if data["status"] == "error" and "error" not in target_statuses:
                    raise AssertionError(data["error"])
                time.sleep(0.05)
            raise AssertionError(f"Timeout waiting for {target_statuses}; got {data['status']}: {data.get('phase')}")

        done = wait_for("done")
        # Auto-title replaced generic "001"!
        assert done["name"] == "海边纸船奇遇" and done["auto_titled"] is True
        assert done["story_bible"]["key_anchor_frames"] == [0, 2]
        # Single warm VLM load served Pass 0 + 3x Pass 1 + 3x Pass 2 (with 1 auto-retry)!
        assert FakeVLMRuntime.starts == 1 and FakeVLMRuntime.closes == 1
        # Variable clip durations: 3s (73f) + 7s (175f) + 5s (124f)
        assert [c["seconds"] for c in done["clips"]] == [3, 7, 5]
        assert [p["frames"] for p in FakeTela.submitted] == [73, 175, 124]
        # Shot 0 auto-prepended H3 alignment lines!
        assert "For the target video, at 0.00 seconds" in done["clips"][0]["prompt"]
        assert "For the target video, at 3.04 seconds" in done["clips"][0]["prompt"]
        # Shot 2 referenced frame #0 across the sequence!
        assert done["clips"][2]["plan"]["refs"] == [0]
        assert done["clips"][0]["writer"]["writer_engine"] == "native:27b"
        expected_total = (73 + 175 + 124) / 24.0
        assert abs(done["final"]["duration"] - expected_total) < 0.35

        # Test PATCH rename & user_named protection
        renamed = client.patch(url, json={"name": "我的定制标题"}, headers=headers)
        assert renamed.status_code == 200 and renamed.json()["name"] == "我的定制标题"
        assert renamed.json()["user_named"] is True

        # 3. Test Immediate STOP mid-render & DELETE cleanup (including 409 guard while active!)
        FakeTela.submitted.clear()
        FakeTela.cancelled.clear()
        FakeTela.block_second_shot = True
        FakeTela.second_shot_started.clear()
        # Submit a 2-shot project where shot 1 blocks during TELA polling
        resp2 = client.post(
            "/api/projects",
            data={
                "name": "停止与删除测试", "user_named": "true",
                "seconds": "3", "duration_mode": "fixed", "resolution": "832x480",
                "sound_enabled": "true", "mode": "render",
                "planner_model": "27b", "writer_mode": "native",
                "video_backend": "tela", "tela_spark": "true",
            },
            files=make_frames(3),
            headers=headers,
        )
        assert resp2.status_code == 201, resp2.text
        proj2_id = resp2.json()["id"]
        url2 = f"/api/projects/{proj2_id}"

        # Wait until TELA is mid-render
        assert FakeTela.second_shot_started.wait(timeout=10.0), "TELA render did not enter blocking poll"
        # DELETE must fail with 409 while active
        assert client.delete(url2, headers=headers).status_code == 409
        # STOP cancels immediately and preserves custom name
        stopped = client.post(url2 + "/stop", headers=headers)
        assert stopped.status_code == 200, stopped.text
        state2 = stopped.json()
        assert state2["status"] == "stopped", state2
        assert state2["name"] == "停止与删除测试"
        assert len(FakeTela.cancelled) >= 1, "Immediate stop must cancel active TELA job"

        # Now DELETE removes project from DB (all 5 tables) AND deletes disk directory
        proj2_dir = Path(root) / proj2_id
        assert proj2_dir.is_dir()
        deleted = client.delete(url2, headers=headers)
        assert deleted.status_code == 200 and deleted.json()["deleted"] is True
        assert not proj2_dir.exists()
        assert client.get(url2).status_code == 404

        # Verify zero orphaned rows in SQLite for proj2_id
        db_path = Path(root) / "workbench.sqlite3"
        with closing(sqlite3.connect(db_path)) as conn:
            for tbl, col in (("projects", "id"), ("shots", "project"), ("takes", "project"), ("spans", "project")):
                cnt = conn.execute(f"SELECT COUNT(*) FROM {tbl} WHERE {col}=?", (proj2_id,)).fetchone()[0]
                assert cnt == 0, f"Orphan row left in {tbl}"

        print("PASS: Phase A offline-from-WanGP TELA+Native Writer, 1-load VLM, Story Bible, auto-titling, 3-10s mixed join, cross-sequence refs, immediate Stop & cascade Delete", flush=True)


if __name__ == "__main__":
    main()

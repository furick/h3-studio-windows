"""Regression tests for dual-engine (WanGP + TELA) workbench integration."""
from __future__ import annotations

from contextlib import asynccontextmanager
import io
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import engine
import planner
import server
import tela_engine
import telemetry
import writer


class FakeWanGP:
    def __init__(self):
        self.context = None
        self.http = None
        self.wangp_renders = []
        self.writes = []
        self.uploads = []
        self.unloaded = 0

    async def workspace(self, _):
        return "test-workspace"

    async def upload(self, _, name):
        self.uploads.append(name)
        return f"media-{len(self.uploads)}"

    async def action(self, _, action, **args):
        if action == "list_queue":
            return {"total_count": 0}
        if action == "get_job":
            return {
                "job_id": args["job_id"],
                "status": "done",
                "result": {"gallery_items": [{"role": "final", "media_type": "video", "media_id": args["job_id"]}]},
            }
        raise AssertionError(action)

    async def call(self, name, **args):
        if name == "wangp_validate":
            return {"valid": True}
        if name == "wangp_generate":
            self.wangp_renders.append(args["settings"])
            return {"job_id": f"wp-{len(self.wangp_renders)}"}
        raise AssertionError(name)

    async def download(self, _media_id, target):
        await engine.process(
            engine.ffmpeg(
                "-f", "lavfi", "-i", "color=navy:size=832x480:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000",
                "-t", "5.166667", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-threads", "2", "-preset", "ultrafast", str(target),
            )
        )


class FakePlanner:
    def __init__(self, *_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def plan(self, _project, _folder, index):
        items = [("first_last", 0, 1, []), ("reference", 1, None, [0]), ("first", 2, None, []), ("text", None, None, [])]
        route, start, end, refs = items[index]
        return planner.Plan(
            route=route, start=start, end=end, refs=refs, reason="tela test plan",
            base_prompt=f"Scene {index + 1}", uncertain=False,
        ).check(index).model_dump()


class FakeTela:
    submitted: list[dict] = []
    deleted: list[str] = []
    freed: list[bool] = []
    fail_once = True

    def __init__(self, *_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def submit(self, payload):
        FakeTela.submitted.append(payload)
        return f"vid_{len(FakeTela.submitted):04d}"

    async def poll(self, job_id):
        if job_id == "vid_0002" and FakeTela.fail_once:
            FakeTela.fail_once = False
            return {"id": job_id, "status": "failed", "error": {"message": "synthetic tela error"}}
        return {"id": job_id, "status": "completed", "progress": 100}

    async def download(self, _job_id, target):
        await engine.process(
            engine.ffmpeg(
                "-f", "lavfi", "-i", "color=seagreen:size=832x480:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000",
                "-t", "5.166667", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-threads", "2", "-preset", "ultrafast", str(target),
            )
        )

    async def delete(self, job_id):
        FakeTela.deleted.append(job_id)


def main():
    fake = FakeWanGP()

    @asynccontextmanager
    async def connect():
        yield fake

    class FakeWriter:
        def __init__(self, _):
            pass

        async def configure(self):
            return self

        async def release_idle_models(self):
            fake.unloaded += 1

        async def write(self, settings, *_):
            assert len(FakeTela.submitted) == 0, "Writer must complete all shots before TELA submits"
            fake.writes.append(settings)
            return {"raw": "rewritten", "prompt": "Rewritten " + settings["prompt"]}

    async def fake_sample():
        return {"vram_mib": 11800, "ram_mib": 14000, "gpu_c": 62, "gpu_percent": 95}

    async def fake_free(*, hard=False):
        FakeTela.freed.append(hard)
        return True

    async def fake_tela_health():
        return {"ready": True, "version": "0.5.19", "child_running": False, "message": ""}

    headers = {"X-Frame-Workflow": "1"}
    with tempfile.TemporaryDirectory(dir=engine.HOME) as root, \
            patch.object(server, "RUNS", Path(root)), \
            patch.object(engine, "connect", connect), \
            patch.object(planner, "Planner", FakePlanner), \
            patch.object(writer, "Writer", FakeWriter), \
            patch.object(writer, "verify_local_writer", lambda: None), \
            patch.object(telemetry, "sample", fake_sample), \
            patch.object(tela_engine, "TelaClient", FakeTela), \
            patch.object(tela_engine, "free_vram", fake_free), \
            patch.object(tela_engine, "health", fake_tela_health), \
            TestClient(server.app, base_url="http://127.0.0.1:7862") as client:
        assert client.get("/api/capabilities").json()["tela_backend"] is True

        frames = []
        for i in range(1, 6):
            buf = io.BytesIO()
            Image.new("RGB", (320, 240), (i * 30, 100, 140)).save(buf, "PNG")
            frames.append(("files", (f"{i}.png", buf.getvalue(), "image/png")))

        # Reserved import preserves video_backend + tela_spark
        res = client.post(
            "/api/projects/reserve",
            json={
                "name": "Tela Test",
                "resolution": "832x480",
                "seconds": 5,
                "sound_enabled": False,
                "video_backend": "tela",
                "writer_mode": "wangp",
                "duration_mode": "fixed",
                "tela_spark": True,
                "image_count": 5,
            },
            headers=headers,
        )
        assert res.status_code == 201, res.text
        proj_id = res.json()["id"]
        assert res.json()["video_backend"] == "tela" and res.json()["tela_spark"] is True
        assert client.post(f"/api/projects/{proj_id}/uploading", headers=headers).status_code == 200
        created = client.post(
            "/api/projects",
            data={"reserved_id": proj_id, "preserve_order": "true", "video_backend": "tela", "tela_spark": "true"},
            files=frames,
            headers=headers,
        )
        assert created.status_code == 201, created.text
        url = f"/api/projects/{proj_id}"

        def wait_for(status):
            for _ in range(400):
                info = client.get(url).json()
                if info["status"] == status:
                    return info
                if info["status"] == "error" and status != "error":
                    raise AssertionError(info["error"])
                time.sleep(0.15)
            raise AssertionError(info["phase"])

        # Shot 2 fails once; Writer ran all 4 shots before any TELA submit
        err_state = wait_for("error")
        assert len(fake.writes) == 4 and len(FakeTela.submitted) == 2
        assert fake.unloaded >= 1, "WanGP idle models must be unloaded before TELA renders"
        assert len(fake.uploads) == 0, "Pure TELA render should skip WanGP gallery upload"
        assert err_state["clips"][0]["status"] == "done"

        # Resume completes remaining shots cleanly
        assert client.post(url + "/run", json={}, headers=headers).status_code == 202
        done = wait_for("done")
        assert len(FakeTela.submitted) == 5
        assert done["final"]["audio"] is False, "sound_enabled=False must strip audio on TELA outputs too"
        assert any(FakeTela.freed), "TELA free_vram must run after batch"

        # Verify all 4 route payloads
        p_fl, p_ref, p_first, p_text = (
            FakeTela.submitted[0],
            FakeTela.submitted[2],
            FakeTela.submitted[3],
            FakeTela.submitted[4],
        )
        assert "first_frame" in p_fl and "last_frame" in p_fl and "refs" not in p_fl
        assert "FL2VA" in p_fl["model"] and "spark=on" in p_fl["options"] and p_fl["audio"] == "none"
        assert "Ref2VA" in p_ref["model"] and "refs" in p_ref and "first_frame" in p_ref and "last_frame" not in p_ref
        assert "first_frame" in p_first and "last_frame" not in p_first and "refs" not in p_first
        assert "first_frame" not in p_text and "last_frame" not in p_text and "refs" not in p_text

        # Cross-engine reroll: reroll shot 0 using WanGP on a TELA project
        assert client.post(url + "/clips/0/action", json={"action": "reroll", "backend": "wangp"}, headers=headers).status_code == 202
        rerolled = wait_for("done")
        assert len(fake.wangp_renders) == 1
        assert len(fake.uploads) > 0, "Cross-engine WanGP reroll must upload frames to WanGP"
        takes0 = rerolled["clips"][0]["takes"]
        assert [t["backend"] for t in takes0] == ["tela", "wangp"]

        # Adopt WanGP candidate cleanly
        wp_take = takes0[-1]
        assert client.post(url + "/clips/0/action", json={"action": "adopt", "take": wp_take["id"]}, headers=headers).status_code == 202
        adopted = wait_for("done")
        assert adopted["clips"][0]["selected_take"] == wp_take["id"]

        print("PASS: TELA 4 routes, Writer barrier, unload_idle & free_vram handoff, silent audio strip, resume, cross-engine reroll & adopt", flush=True)


if __name__ == "__main__":
    main()

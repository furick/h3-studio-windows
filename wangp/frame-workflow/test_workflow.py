import asyncio
from contextlib import asynccontextmanager
import io
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image

import engine
import planner
import server
import telemetry
import workflow
import writer


class FakeWanGP:
    def __init__(self):
        self.context = None
        self.http = None
        self.attempts = []
        self.jobs = {}
        self.writes = []
        self.fail_writer = True

    async def workspace(self, _):
        return "test-workspace"

    async def upload(self, _, name):
        return name

    async def action(self, _, action, **args):
        if action == "list_queue":
            return {"total_count": 0}
        if action == "get_job":
            key = args["job_id"]
            if key == "2":
                return {"job_id": key, "status": "error", "result": {"error": "synthetic failure"}}
            return {"job_id": key, "status": "done", "result": {"gallery_items": [
                {"role":"final","media_type":"video","media_id":key}
            ]}}
        raise AssertionError(action)

    async def call(self, name, **args):
        if name == "wangp_validate":
            payload = args["settings"]
            assert payload["video_length"] == 124 and payload["multi_prompts_gen_type"] == "FG"
            assert payload["prompt_enhancer"] == "" and payload["prompt"].startswith("A rewritten ")
            return {"valid": True}
        if name == "wangp_generate":
            key = args["request_id"]
            if key not in self.jobs:
                self.attempts.append(args["settings"])
                self.jobs[key] = str(len(self.attempts))
            return {"job_id":self.jobs[key]}
        raise AssertionError(name)

    async def download(self, media_id, target):
        options = ["-f","lavfi","-i","color=seagreen:size=832x480:rate=24"]
        if media_id == "1":
            options += ["-f","lavfi","-i","sine=frequency=220:sample_rate=48000",
                        "-af","volume=0.0001","-c:a","aac"]
        await engine.process(engine.ffmpeg(*options, "-t","5.166667","-c:v","libx264",
                                           "-pix_fmt","yuv420p","-threads","2","-preset","ultrafast",str(target)))


class FakePlanner:
    def __init__(self, *_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self,*_):
        pass

    async def plan(self, _project, _folder, index):
        items = [("first_last",0,1,[]), ("reference",1,None,[0]), ("first",2,None,[]), ("text",None,None,[])]
        route, start, end, refs = items[index]
        return planner.Plan(route=route,start=start,end=end,refs=refs,reason="test plan",
                            base_prompt=f"Paper boat scene {index+1}",uncertain=False).check(index).model_dump()


async def check_audio_exports(folder):
    source = folder / "tone.mp4"
    await engine.process(engine.ffmpeg(
        "-f", "lavfi", "-i", "color=black:size=320x320:rate=24",
        "-f", "lavfi", "-i", "sine=sample_rate=48000", "-t", "1", "-c:v", "libx264", str(source)
    ))
    project = {"canvas": [320, 320], "clips": [{"file": source.name, "index": 0}], "sound_enabled": True}
    audible = await engine.join(project, folder, "audible.mp4")
    assert audible["audio"] and audible["fps"] == "24/1"
    project["sound_enabled"] = False
    silent = await engine.join(project, folder, "silent.mp4")
    assert not silent["audio"] and silent["fps"] == "24/1"
    await engine.remove_audio(source)
    assert not (await engine.probe(source))["audio"]
    project["sound_enabled"] = True
    without_source_audio = await engine.join(project, folder, "missing-audio.mp4")
    assert without_source_audio["fps"] == "24/1" and without_source_audio["duration"] > 0.9


async def check_planner_result_with_stalled_queue():
    started = asyncio.Event()
    stopped = asyncio.Event()

    class StalledQueue:
        async def action(self, *_args, **_kwargs):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

    async def infer():
        await started.wait()
        return "plan ready"

    planner_run = workflow.Workflow(None, {}, None, "render")
    with patch.object(planner_run, "check_pause"):
        result = await asyncio.wait_for(planner_run.guarded(infer(), StalledQueue()), 4)
    assert result == "plan ready" and stopped.is_set()

    with patch.object(workflow, "QUEUE_STATUS_TIMEOUT_SECONDS", 0.02):
        try:
            await asyncio.wait_for(planner_run.busy(StalledQueue()), 1)
        except httpx.ReadTimeout as error:
            assert workflow.disconnected(error)
        else:
            raise AssertionError("A stalled queue check should be retryable.")


def main():
    asyncio.run(check_planner_result_with_stalled_queue())
    fake = FakeWanGP()

    @asynccontextmanager
    async def connect():
        yield fake

    class FakeWriter:
        def __init__(self, _):
            pass

        async def configure(self):
            return self

        async def write(self, settings, *_):
            if settings.get("image_refs") and fake.fail_writer:
                fake.fail_writer = False
                raise RuntimeError("synthetic writer interruption")
            fake.writes.append(settings)
            return {"raw":"rewritten", "prompt":"A rewritten " + settings["prompt"] + "\nQuiet water."}

    async def sample():
        return {"vram_mib":6400,"ram_mib":8000,"gpu_c":55,"gpu_percent":10}

    headers = {"X-Frame-Workflow":"1"}
    with tempfile.TemporaryDirectory(dir=engine.HOME) as root, \
            patch.object(server,"RUNS",Path(root)), patch.object(engine,"connect",connect), \
            patch.object(planner,"Planner",FakePlanner), patch.object(writer,"Writer",FakeWriter), \
            patch.object(telemetry,"sample",sample), \
            TestClient(server.app,base_url="http://127.0.0.1:7862") as client:
        frames = []
        for index in (17,4,2,10,1):
            image = Image.new("RGB",(480,420),(index*8,96,100))
            buf = io.BytesIO()
            image.save(buf,"PNG")
            frames.append(("files",(f"{index}.png",buf.getvalue(),"image/png")))
        assert engine.PRESET_TIERS["544x1280"] == "720p"
        assert writer.audio_brief("A scene.", True) == "A scene. Audio direction: Generate audio."
        assert "silent video" in writer.audio_brief("A scene.", False)
        assert writer.audio_brief("A scene.", None) == "A scene."
        raw = "#!PROMPT!: A paper boat.\nThe boat drifts slowly."
        assert writer.source_matches(raw, "A paper boat.")
        assert writer.source_matches(raw, "A new scene.") is False
        assert writer.source_matches("saved legacy prompt", "A paper boat.") is None
        options = {"mode":"draft", "resolution":"544x1280", "sound_enabled":"false"}
        new_project = client.post("/api/projects", data=options, files=frames[:2], headers=headers)
        assert new_project.status_code == 201, new_project.text
        draft = new_project.json()
        assert draft["canvas"] == [544, 1280] and draft["sound_enabled"] is False
        with Image.open(Path(root) / draft["id"] / draft["images"][0]["thumbnail"]) as frame:
            assert frame.size == (544, 1280)
        options["resolution"] = "1280x720"
        assert client.post("/api/projects", data=options, files=frames[:2], headers=headers).status_code == 400
        asyncio.run(check_audio_exports(Path(root)))

        response = client.post("/api/projects", data={"seconds":"5","mode":"render","name":"Test","sound_enabled":"true","writer_mode":"wangp","duration_mode":"fixed"}, files=frames, headers=headers)
        assert response.status_code == 201,response.text
        project = response.json()
        assert [x["name"] for x in project["images"]] == ["1.png","2.png","4.png","10.png","17.png"]
        assert len(project["clips"]) == 4
        url = "/api/projects/" + project["id"]

        def wait_for(status):
            for _ in range(400):
                info = client.get(url).json()
                if info["status"] == status:
                    return info
                if info["status"] == "error":
                    raise AssertionError(info["error"])
                time.sleep(.2)
            raise AssertionError(info["phase"])

        first_failure = wait_for("error")
        assert "writer" in first_failure["error"] and len(fake.attempts) == 0 and len(fake.writes) == 1

        assert client.post(url+"/run",json={},headers=headers).status_code == 202
        second_failure = wait_for("error")
        assert second_failure["clips"][0]["status"] == "done" and len(fake.writes) == 4
        assert len(fake.attempts) == 2
        assert fake.attempts[0]["image_prompt_type"] == "SE"
        assert fake.attempts[1]["video_prompt_type"] == "I" and fake.attempts[1]["num_inference_steps"] == 20
        original_file = second_failure["clips"][0]["file"]
        assert client.post(url+"/run",json={},headers=headers).status_code == 202
        done = wait_for("done")
        assert done["clips"][0]["file"] == original_file and len(fake.attempts) == 5
        assert fake.attempts[3]["image_prompt_type"] == "S" and fake.attempts[4]["image_prompt_type"] == ""
        assert done["final"]["audio"] and done["final"]["fps"] == "24/1"
        assert abs(done["final"]["duration"]-124*4/24) < .25
        old_film = done["final_file"]
        assert client.get(url+"/media/"+old_film,headers={"Range":"bytes=0-63"}).status_code == 206
        assert client.get(url+"/media/project.json").status_code == 404
        action = url+"/clips/0/action"
        assert client.post(action,json={"action":"reroll"},headers=headers).status_code == 202
        candidate = wait_for("done")
        assert len(fake.writes) == 4 and len(fake.attempts) == 6
        assert fake.attempts[-1]["prompt"] == fake.attempts[0]["prompt"]
        assert fake.attempts[-1]["seed"] != fake.attempts[0]["seed"]
        assert candidate["final_file"] == old_film and candidate["clips"][0]["file"] == original_file
        take = candidate["clips"][0]["takes"][-1]
        assert client.post(action,json={"action":"adopt","take":take["id"]},headers=headers).status_code == 202
        revised = wait_for("done")
        assert revised["final_file"] != old_film and revised["clips"][0]["file"] == take["file"]
        assert client.get(url+"/media/"+old_film).status_code == 200
        assert len(fake.attempts) == 6
        records = client.get(url+"/timeline").json()["spans"]
        assert len([row for row in records if row["stage"]=="render"]) == 6
        assert any(row.get("peak_vram_mib")==6400 for row in records)
        assert client.post(url+"/run",json={},headers={**headers,"Origin":"https://example.com"}).status_code == 403
        print("PASS: four routes, batch Writer barrier, resilient retry, seed-only reroll, candidate adoption, MP4 and SQLite telemetry",flush=True)


if __name__ == "__main__":
    main()

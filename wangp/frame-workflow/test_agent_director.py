"""End-to-end automated tests for Phase B & v2.1: Multimodal Agent Mode + @ Mention Translation."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from PIL import Image

import agent_director
import engine
import server
import tela_engine
import telemetry
import vlm_runtime


class FakeAgentVLM:
    starts = 0
    closes = 0
    chat_turns = 0
    last_director_messages: list[dict] = []
    writer_calls: list[list[dict]] = []

    def __init__(self, model="27b"):
        self.model = model
        self.closed = False

    async def start(self):
        FakeAgentVLM.starts += 1

    def force_kill_sync(self):
        self.closed = True

    async def close(self):
        if not self.closed:
            self.closed = True
            FakeAgentVLM.closes += 1

    async def chat(self, messages, *, schema_name="response", **_kwargs):
        if schema_name == "agent_storyboard":
            FakeAgentVLM.last_director_messages = messages
            FakeAgentVLM.chat_turns += 1
            if FakeAgentVLM.chat_turns == 1:
                return json.dumps({
                    "title": "雨夜橘猫三镜短片",
                    "director_reply": "已根据你的文字与上传的图片、参考视频和音频编排 3 镜头：第 1 镜用参考图与参考音频建立主角并说台词，第 2 镜自动衔接第 1 镜尾帧平滑延续动作，第 3 镜借用参考视频运镜收尾。",
                    "logline": "橘猫在雨夜窗台凝望、转身踱步并奔向灯光，展现温暖治愈的奇遇。",
                    "visual_style_bible": "Warm indoor tungsten lighting vs rainy blue bokeh outside, orange tabby cat.",
                    "shots": [
                        {
                            "index": 0,
                            "title": "窗台雨景开场",
                            "mode": "ref2v_image",
                            "duration_seconds": 3,
                            "continuity": "independent",
                            "ref_image_assets": ["@Picture 1"],
                            "ref_audio_assets": ["@Audio 1"],
                            "audio_mode": "generate",
                            "dialogue": "[Chinese] 今晚的雨真温柔。",
                            "base_prompt": "The orange tabby cat sits by the rainy window and speaks softly.",
                            "camera_note": "Slow close-up push in",
                        },
                        {
                            "index": 1,
                            "title": "尾帧无缝衔接转身",
                            "mode": "fl2v",
                            "duration_seconds": 4,
                            "continuity": "chain_prev_last_frame",
                            "ref_image_assets": [],
                            "audio_mode": "generate",
                            "dialogue": "",
                            "base_prompt": "Continuing seamlessly from the previous shot, the cat turns and walks along the sill.",
                            "camera_note": "Smooth eye-level tracking pan",
                        },
                        {
                            "index": 2,
                            "title": "参考视频运镜收尾",
                            "mode": "ref2v_video",
                            "duration_seconds": 3,
                            "continuity": "independent",
                            "ref_image_assets": ["@Picture 1"],
                            "ref_video_assets": ["@Video 1"],
                            "audio_mode": "generate",
                            "dialogue": "",
                            "base_prompt": "Adopt the reference video camera sweep around the cat as warm lamp light glows.",
                            "camera_note": "Reference video sweeping arc",
                        },
                    ],
                }, ensure_ascii=False)
            # Turn 2: extend shot 1 to 5 seconds, keep shot 0 and shot 2 identical
            return json.dumps({
                "title": "雨夜橘猫三镜短片",
                "director_reply": "已按你的要求将第 2 镜加长至 5 秒，保留第 1、3 镜不变。",
                "logline": "橘猫在雨夜窗台凝望、转身踱步并奔向灯光，展现温暖治愈的奇遇。",
                "visual_style_bible": "Warm indoor tungsten lighting vs rainy blue bokeh outside, orange tabby cat.",
                "shots": [
                    {
                        "index": 0,
                        "title": "窗台雨景开场",
                        "mode": "ref2v_image",
                        "duration_seconds": 3,
                        "continuity": "independent",
                        "ref_image_assets": ["@Picture 1"],
                        "ref_audio_assets": ["@Audio 1"],
                        "audio_mode": "generate",
                        "dialogue": "[Chinese] 今晚的雨真温柔。",
                        "base_prompt": "The orange tabby cat sits by the rainy window and speaks softly.",
                        "camera_note": "Slow close-up push in",
                    },
                    {
                        "index": 1,
                        "title": "尾帧无缝衔接转身",
                        "mode": "fl2v",
                        "duration_seconds": 5,
                        "continuity": "chain_prev_last_frame",
                        "ref_image_assets": [],
                        "audio_mode": "generate",
                        "dialogue": "",
                        "base_prompt": "Continuing seamlessly from the previous shot, the cat turns slowly and walks across the wooden sill.",
                        "camera_note": "Smooth eye-level tracking pan",
                    },
                    {
                        "index": 2,
                        "title": "参考视频运镜收尾",
                        "mode": "ref2v_video",
                        "duration_seconds": 3,
                        "continuity": "independent",
                        "ref_image_assets": ["@Picture 1"],
                        "ref_video_assets": ["@Video 1"],
                        "audio_mode": "generate",
                        "dialogue": "",
                        "base_prompt": "Adopt the reference video camera sweep around the cat as warm lamp light glows.",
                        "camera_note": "Reference video sweeping arc",
                    },
                ],
            }, ensure_ascii=False)

        sys_prompt = messages[0]["content"]
        FakeAgentVLM.writer_calls.append(messages)
        if "MiniMax-H3-Image" in sys_prompt:
            return (
                "The brown-haired female fighter in the red top in <Picture 1> is <Subject 1>. "
                "The target image shows <Subject 1> in a crisp 2D Japanese anime fighting-game medium-close shot "
                "bracing for impact under warm sunset rim lighting. <Subject 1> is partially preserved; her exact "
                "2D anime face, hair, and red outfit remain unchanged while her posture shifts into a tense fighting stance."
            )
        if "Ref2VA" in sys_prompt:
            return (
                "subject_definitions:\n"
                "<Subject 1> is the orange tabby cat from <Picture 1>.\n"
                "summary:\n"
                "[reference generation] Cinematic multi-reference shot with consistent subject.\n"
                "retention_analysis:\n"
                "<Subject 1> (appears in [Shot 1]): fully_preserved - fur pattern and warm indoor tone.\n"
                "detailed_description:\n"
                "The target video is a warm rainy evening sequence. [Shot 1] <Subject 1> moves naturally as directed.\n"
                "overall_soundscape: Gentle rain against glass and quiet wooden room tone.\n"
                "non_diegetic_music: N/A"
            )
        return (
            "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n"
            "integrated_multimodal_description: [Shot 1] Continuing seamlessly from <Picture 1>, the tabby cat turns smoothly "
            "and glides along the warm wooden windowsill while rain softly streaks the glass.\n"
            "overall_soundscape: Soft rain on glass and subtle paw footsteps on wood.\n"
            "non_diegetic_music: N/A"
        )


class FakeTela:
    submitted: list[dict] = []
    image_requests: list[tuple[str, dict]] = []

    def __init__(self, *_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def generate_image(self, endpoint, payload, target_png, *, fit_canvas=None):
        FakeTela.image_requests.append((endpoint, payload))
        w, h = fit_canvas if fit_canvas else (832, 480)
        target_png.parent.mkdir(parents=True, exist_ok=True)
        color = (200, 60, 80) if len(FakeTela.image_requests) % 2 else (40, 120, 180)
        Image.new("RGB", (w, h), color).save(target_png, format="PNG")
        return target_png

    async def submit(self, payload):
        FakeTela.submitted.append(payload)
        return f"agent_vid_{len(FakeTela.submitted)}"

    async def poll(self, job_id):
        return {"id": job_id, "status": "completed", "progress": 100}

    async def download(self, job_id, target):
        idx = int(job_id.split("_")[-1]) - 1
        frames = FakeTela.submitted[idx]["frames"]
        dur = frames / 24.0
        color = ["teal", "navy", "maroon", "darkgreen"][idx % 4]
        await engine.process(
            engine.ffmpeg(
                "-f", "lavfi", "-i", f"color={color}:size=832x480:rate=24",
                "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000",
                "-t", f"{dur:.6f}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-threads", "2", "-preset", "ultrafast", str(target),
            )
        )

    async def cancel(self, _job_id):
        return True

    async def delete(self, _job_id):
        pass


async def make_synthetic_media(tmp: Path) -> tuple[bytes, bytes, bytes]:
    buf = io.BytesIO()
    Image.new("RGB", (640, 360), (210, 130, 60)).save(buf, "PNG")
    png_bytes = buf.getvalue()

    vid_path = tmp / "ref_src.mp4"
    await engine.process(engine.ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", "1.5", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-threads", "2", "-preset", "ultrafast", str(vid_path),
    ))
    aud_path = tmp / "ref_src.wav"
    await engine.process(engine.ffmpeg(
        "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=44100",
        "-t", "2.0", "-c:a", "pcm_s16le", str(aud_path),
    ))
    return png_bytes, vid_path.read_bytes(), aud_path.read_bytes()


def main():
    @asynccontextmanager
    async def offline_wangp():
        raise httpx.ConnectError("WanGP intentionally offline for Agent mode")
        yield  # pragma: no cover

    async def fake_sample():
        return {"vram_mib": 14100, "vram_total_mib": 16376, "ram_mib": 15000, "ram_total_mib": 32768, "gpu_c": 61, "gpu_percent": 90}

    async def fake_free(*, hard=False):
        return True

    async def fake_tela_health():
        return {"ready": True, "version": "0.5.19", "child_running": False, "message": ""}

    headers = {"X-Frame-Workflow": "1"}
    with tempfile.TemporaryDirectory(dir=engine.HOME) as root:
        root_path = Path(root)
        png_bytes, mp4_bytes, wav_bytes = asyncio.run(make_synthetic_media(root_path))

        with patch.object(server, "RUNS", root_path), \
                patch.object(engine, "connect", offline_wangp), \
                patch.object(vlm_runtime, "VLMRuntime", FakeAgentVLM), \
                patch.object(vlm_runtime, "available_models", lambda: {"27b_ready": True, "9b_ready": True, "4b_ready": False}), \
                patch.object(telemetry, "sample", fake_sample), \
                patch.object(tela_engine, "TelaClient", FakeTela), \
                patch.object(tela_engine, "free_vram", fake_free), \
                patch.object(tela_engine, "health", fake_tela_health), \
                TestClient(server.app, base_url="http://127.0.0.1:7862") as client:

            assert client.get("/api/capabilities").json()["agent_mode"] is True

            # 1. Create empty Agent project (0 initial files!; default auto_render=True, override False here to test manual multi-turn review first)
            created = client.post(
                "/api/agent/projects",
                json={"resolution": "832x480", "sound_enabled": True, "tela_spark": True, "audio_crossfade": 0.25, "auto_render": False},
                headers=headers,
            )
            assert created.status_code == 201, created.text
            proj = created.json()
            pid = proj["id"]
            assert proj["project_type"] == "agent" and proj["assets"] == [] and proj["clips"] == [] and proj["auto_render"] is False

            # 2. Upload Image + Video + Audio multimodal assets
            up = client.post(
                f"/api/agent/projects/{pid}/assets",
                files=[
                    ("files", ("tabby.png", png_bytes, "image/png")),
                    ("files", ("extra.png", png_bytes, "image/png")),
                    ("files", ("camera_ref.mp4", mp4_bytes, "video/mp4")),
                    ("files", ("voice_ref.wav", wav_bytes, "audio/wav")),
                ],
                headers=headers,
            )
            assert up.status_code == 201, up.text
            assets = up.json()["project"]["assets"]
            assert [a["label"] for a in assets] == ["@Picture 1", "@Picture 2", "@Video 1", "@Audio 1"]
            vid_asset = assets[2]
            assert len(vid_asset["sample_frames"]) == 3 and vid_asset["ref_file"].endswith(".ref24.mp4")
            assert vid_asset.get("end_frame", "").endswith(".end.png")
            assert client.get(f"/api/projects/{pid}/media/{vid_asset['end_frame']}").status_code == 200

            # Verify media serving works for nested assets/ paths & blocks traversal
            assert client.get(f"/api/projects/{pid}/media/{vid_asset['thumbnail']}").status_code == 200
            assert client.get(f"/api/projects/{pid}/media/../workbench.sqlite3").status_code == 404

            # Annotate @Picture 1 & delete @Picture 2 -> verify re-indexing keeps @Picture 1, @Video 1, @Audio 1
            patched = client.patch(
                f"/api/agent/projects/{pid}/assets/{assets[0]['id']}",
                json={"note": "主角橘猫"},
                headers=headers,
            )
            assert patched.status_code == 200 and patched.json()["assets"][0]["note"] == "主角橘猫"
            removed = client.delete(f"/api/agent/projects/{pid}/assets/{assets[1]['id']}", headers=headers)
            assert removed.status_code == 200
            assert [a["label"] for a in removed.json()["assets"]] == ["@Picture 1", "@Video 1", "@Audio 1"]

            # 2b. Verify v2.1 mention translation engine directly & dynamic pre-render PATCH settings
            img_id, vid_id, aud_id = assets[0]["id"], assets[2]["id"], assets[3]["id"]
            cur_assets = removed.json()["assets"]
            translated_text, mentioned_ids = agent_director.translate_user_mentions(
                f"[[asset:{img_id}|tabby]] 当主角，动作参考 [[asset:{vid_id}|camera_ref]]，配音参考 [[asset:{aud_id}|voice_ref]]",
                [
                    {"asset_id": img_id, "display_name": "tabby", "kind": "image"},
                    {"asset_id": vid_id, "display_name": "camera_ref", "kind": "video"},
                    {"asset_id": aud_id, "display_name": "voice_ref", "kind": "audio"},
                ],
                cur_assets,
            )
            assert "@Picture 1" in translated_text and f"id={img_id}" in translated_text
            assert "@Video 1" in translated_text and f"id={vid_id}" in translated_text
            assert "@Audio 1" in translated_text and f"id={aud_id}" in translated_text
            assert mentioned_ids == [img_id, vid_id, aud_id]

            # Dynamic pre-render PATCH: resolution, sound_enabled, audio_crossfade, target_duration editable before first clip renders
            p_res = client.patch(
                f"/api/projects/{pid}",
                json={"resolution": "704x1280", "sound_enabled": False, "audio_crossfade": 0.0, "target_duration": 15},
                headers=headers,
            )
            assert p_res.status_code == 200, p_res.text
            assert p_res.json()["canvas"] == [704, 1280] and p_res.json()["sound_enabled"] is False
            assert p_res.json()["audio_crossfade"] == 0.0 and p_res.json()["target_duration"] == 15
            # Verify director system prompt reflects explicit target_duration=15
            sys_15 = agent_director._director_system_prompt(p_res.json())
            assert "~15 seconds total" in sys_15
            # Restore 832x480 + sound_enabled=True + crossfade=0.25 + smart auto duration (0)
            p_restore = client.patch(
                f"/api/projects/{pid}",
                json={"resolution": "832x480", "sound_enabled": True, "audio_crossfade": 0.25, "target_duration": 0},
                headers=headers,
            )
            assert p_restore.status_code == 200 and p_restore.json()["canvas"] == [832, 480] and p_restore.json()["target_duration"] == 0

            # Verify homepage & static v2.1 assets have zero legacy branding
            home_html = client.get("/").text
            assert "agent.js?v=" in home_html and "✦ Agent 模式" in home_html and "即梦" not in home_html
            assert client.get("/static/agent.js").status_code == 200

            def wait_for(statuses):
                if isinstance(statuses, str):
                    statuses = {statuses}
                for _ in range(300):
                    data = client.get(f"/api/projects/{pid}").json()
                    if data["status"] in statuses:
                        return data
                    if data["status"] == "error" and "error" not in statuses:
                        raise AssertionError(data["error"])
                    time.sleep(0.05)
                raise AssertionError(f"Timeout waiting for {statuses}, got {data['status']}")

            # 3. Multi-turn Agent Chat with v2.1 [[asset:id|name]] mentions payload (Turn 1 + Turn 2)
            r1 = client.post(
                f"/api/agent/projects/{pid}/chat",
                json={
                    "message": f"用 [[asset:{img_id}|tabby]] 和 [[asset:{aud_id}|voice_ref]] 拍 3 镜头橘猫雨夜短片，第 2 镜衔接第 1 镜尾帧，第 3 镜参考 [[asset:{vid_id}|camera_ref]] 运镜。",
                    "mentions": [
                        {"asset_id": img_id, "display_name": "tabby", "kind": "image"},
                        {"asset_id": aud_id, "display_name": "voice_ref", "kind": "audio"},
                        {"asset_id": vid_id, "display_name": "camera_ref", "kind": "video"},
                    ],
                },
                headers=headers,
            )
            assert r1.status_code == 202, r1.text
            board1 = wait_for("prompts")
            # Verify structured mentions persisted on user turn & backend translated them before VLM!
            assert len(board1["agent_chat"][0]["mentions"]) == 3
            user_parts = FakeAgentVLM.last_director_messages[-1]["content"]
            translated_prompt_text = "\n".join(p["text"] for p in user_parts if p.get("type") == "text")
            assert f"id={img_id}" in translated_prompt_text and "@Picture 1" in translated_prompt_text
            assert f"id={vid_id}" in translated_prompt_text and "@Video 1" in translated_prompt_text
            assert f"id={aud_id}" in translated_prompt_text and "@Audio 1" in translated_prompt_text
            assert board1["name"] == "雨夜橘猫三镜短片" and len(board1["clips"]) == 3
            assert board1["clips"][0]["mode"] == "ref2v_image"
            assert board1["clips"][0]["ref_image_assets"] == [assets[0]["id"]]
            assert board1["clips"][0]["ref_audio_assets"] == [assets[3]["id"]]
            assert board1["clips"][1]["continuity"] == "chain_prev_last_frame"
            assert board1["clips"][2]["mode"] == "ref2v_video"
            assert board1["clips"][2]["ref_video_assets"] == [assets[2]["id"]]

            # Turn 2: conversational refinement extends shot 1 to 5s
            r2 = client.post(
                f"/api/agent/projects/{pid}/chat",
                json={"message": "把第 2 镜加长到 5 秒"},
                headers=headers,
            )
            assert r2.status_code == 202
            board2 = wait_for("prompts")
            assert board2["clips"][1]["duration_seconds"] == 5 and len(board2["agent_chat"]) == 4

            # Manual edit via PUT /shots
            edited_shots = list(board2["clips"])
            edited_shots[2]["camera_note"] = "Manual sweeping crane shot"
            saved_manual = client.put(f"/api/agent/projects/{pid}/shots", json={"shots": edited_shots}, headers=headers)
            assert saved_manual.status_code == 200
            assert saved_manual.json()["clips"][2]["camera_note"] == "Manual sweeping crane shot"

            # 4. Full Agent Render -> Writer (defers chained shot until Shot 0 tail frame exists!) -> Sequential TELA render -> Join!
            FakeTela.submitted.clear()
            FakeAgentVLM.writer_calls.clear()
            starts_before_render = FakeAgentVLM.starts
            ren = client.post(f"/api/agent/projects/{pid}/render", headers=headers)
            assert ren.status_code == 202, ren.text
            done = wait_for("done")

            # Initial warm VLM load wrote independent Shots 0 & 2; after Shot 0 rendered and extracted chain-002.png,
            # a 2nd VLM load compiled chained Shot 1 while ACTUALLY seeing chain-002.png (chained_unseen=False)!
            assert FakeAgentVLM.starts - starts_before_render == 2
            assert FakeAgentVLM.starts == FakeAgentVLM.closes
            assert len(FakeTela.submitted) == 3
            assert done["clips"][1]["writer"]["chained_unseen"] is False
            # Confirm Shot 1's Writer call received the real <Picture 1> image_url (not blind!)
            shot1_writer_parts = FakeAgentVLM.writer_calls[-1][-1]["content"]
            assert any(p.get("type") == "image_url" for p in shot1_writer_parts), "Chained shot writer must receive real tail frame image!"

            p0, p1, p2 = FakeTela.submitted
            # Shot 0: Ref2VA with image + audio data URIs (3s = 73f)
            assert "Ref2VA" in p0["model"] and p0["frames"] == 73
            assert len(p0["refs"]) == 2
            assert p0["refs"][0].startswith("data:image/png;base64,")
            assert p0["refs"][1].startswith("data:audio/wav;base64,")

            # Shot 1: FL2VA chained automatically from Shot 0's true extracted last frame (5s = 124f)!
            assert "FL2VA" in p1["model"] and p1["frames"] == 124
            assert p1["first_frame"].startswith("data:image/png;base64,")
            assert done["clips"][1]["chained_frame"] == "chains/chain-002.png"
            assert (root_path / pid / "chains" / "chain-002.png").is_file()
            assert client.get(f"/api/projects/{pid}/media/chains/chain-002.png").status_code == 200

            # Shot 2: Ref2VA with image + 24fps transcoded video data URIs (3s = 73f)
            assert "Ref2VA" in p2["model"] and p2["frames"] == 73
            assert len(p2["refs"]) == 2
            assert p2["refs"][0].startswith("data:image/png;base64,")
            assert p2["refs"][1].startswith("data:video/mp4;base64,")

            # Final joined MP4 valid with exact variable duration (73 + 124 + 73) / 24 = 11.25s + audio
            assert done["final"]["fps"] == "24/1" and done["final"]["audio"] is True
            assert abs(done["final"]["duration"] - (73 + 124 + 73) / 24.0) < 0.35

            # 5. Reroll Shot 0 + Adopt marks chained Shot 1 as chain_stale=True!
            rr = client.post(f"/api/projects/{pid}/clips/0/action", json={"action": "reroll", "backend": "tela"}, headers=headers)
            assert rr.status_code == 202
            after_rr = wait_for("done")
            new_take_id = after_rr["clips"][0]["takes"][-1]["id"]
            ad = client.post(f"/api/projects/{pid}/clips/0/action", json={"action": "adopt", "take": new_take_id}, headers=headers)
            assert ad.status_code == 202
            after_ad = wait_for("done")
            assert after_ad["clips"][1].get("chain_stale") is True

            # 5b. Agent Mode assets are stored full-res -> resolution & sound stay editable AFTER clips rendered!
            res_patch = client.patch(f"/api/projects/{pid}", json={"resolution": "1280x704"}, headers=headers)
            assert res_patch.status_code == 200 and res_patch.json()["canvas"] == [1280, 704], res_patch.text
            snd_patch = client.patch(f"/api/projects/{pid}", json={"sound_enabled": False}, headers=headers)
            assert snd_patch.status_code == 200 and snd_patch.json()["sound_enabled"] is False, snd_patch.text
            ok_xfade = client.patch(
                f"/api/projects/{pid}",
                json={"resolution": "832x480", "sound_enabled": True, "audio_crossfade": 0.0, "target_duration": 10},
                headers=headers,
            )
            assert ok_xfade.status_code == 200 and ok_xfade.json()["audio_crossfade"] == 0.0 and ok_xfade.json()["target_duration"] == 10

            # 5b-2. Deleting Shot 0 must NOT cross-contaminate Shot 0's takes onto remaining Shot 1!
            cur_clips = client.get(f"/api/projects/{pid}").json()["clips"]
            shot1_uid = cur_clips[1]["shot_uid"]
            shot1_takes = [t["id"] for t in cur_clips[1]["takes"]]
            del_res = client.put(f"/api/agent/projects/{pid}/shots", json={"shots": [cur_clips[1], cur_clips[2]]}, headers=headers)
            assert del_res.status_code == 200, del_res.text
            remaining = del_res.json()["clips"]
            assert len(remaining) == 2 and remaining[0]["shot_uid"] == shot1_uid
            assert [t["id"] for t in remaining[0]["takes"]] == shot1_takes

            # 5c. Verify batch DELETE /api/agent/projects/{id}/assets ("清空素材") AND default autonomous auto_render=True end-to-end!
            p2_create = client.post("/api/agent/projects", json={}, headers=headers)
            assert p2_create.status_code == 201 and p2_create.json()["name"] == "Agent 项目" and p2_create.json()["auto_render"] is True
            pid2 = p2_create.json()["id"]
            up2 = client.post(
                f"/api/agent/projects/{pid2}/assets",
                files=[
                    ("files", ("a.png", png_bytes, "image/png")),
                    ("files", ("b.wav", wav_bytes, "audio/wav")),
                ],
                headers=headers,
            )
            assert up2.status_code == 201 and len(up2.json()["project"]["assets"]) == 2
            clr = client.delete(f"/api/agent/projects/{pid2}/assets", headers=headers)
            assert clr.status_code == 200 and clr.json()["assets"] == []

            # Re-upload 3 assets and send ONE chat turn with default auto_render=True -> 1 single warm VLM load -> straight to done!
            up2b = client.post(
                f"/api/agent/projects/{pid2}/assets",
                files=[
                    ("files", ("tabby.png", png_bytes, "image/png")),
                    ("files", ("camera_ref.mp4", mp4_bytes, "video/mp4")),
                    ("files", ("voice_ref.wav", wav_bytes, "audio/wav")),
                ],
                headers=headers,
            )
            assert up2b.status_code == 201
            FakeTela.submitted.clear()
            FakeAgentVLM.chat_turns = 0
            vlm_starts_before_auto = FakeAgentVLM.starts
            auto_chat = client.post(
                f"/api/agent/projects/{pid2}/chat",
                json={"message": "拍一段 3 镜头的雨夜橘猫短片，直接帮我做完"},
                headers=headers,
            )
            assert auto_chat.status_code == 202, auto_chat.text
            for _ in range(300):
                p2_state = client.get(f"/api/projects/{pid2}").json()
                if p2_state["status"] == "done":
                    break
                if p2_state["status"] == "error":
                    raise AssertionError(p2_state["error"])
                time.sleep(0.05)
            assert p2_state["status"] == "done" and p2_state.get("final"), p2_state
            # Initial warm VLM load handled direct_turn + independent shots (0, 2); 2nd load compiled chained Shot 1 with real tail frame!
            assert FakeAgentVLM.starts - vlm_starts_before_auto == 2
            assert FakeAgentVLM.starts == FakeAgentVLM.closes
            assert p2_state["clips"][1]["writer"]["chained_unseen"] is False
            assert len(FakeTela.submitted) == 3

            # 5c-2. Verify whole-project reroll-all (keeps previous takes in takes[], adopts fresh takes, joins new final),
            # explicit /join re-assembly, and replace_from_turn=0 whole-session re-edit (preserves all assets)!
            prev_final = p2_state["final_file"]
            prev_takes_0 = [t["id"] for t in p2_state["clips"][0]["takes"]]
            rr_all = client.post(f"/api/agent/projects/{pid2}/reroll-all", json={"rewrite_prompts": False}, headers=headers)
            assert rr_all.status_code == 202, rr_all.text
            for _ in range(300):
                p2_rr = client.get(f"/api/projects/{pid2}").json()
                if p2_rr["status"] == "done":
                    break
                if p2_rr["status"] == "error":
                    raise AssertionError(p2_rr["error"])
                time.sleep(0.05)
            assert p2_rr["status"] == "done" and p2_rr["final_file"] != prev_final
            assert len(p2_rr["clips"][0]["takes"]) == len(prev_takes_0) + 1
            assert p2_rr["clips"][0]["selected_take"] == p2_rr["clips"][0]["takes"][-1]["id"]
            assert p2_rr["clips"][0]["takes"][0]["id"] == prev_takes_0[0]

            # Explicit /join re-assembles cleanly
            rj = client.post(f"/api/agent/projects/{pid2}/join", headers=headers)
            assert rj.status_code == 202, rj.text
            for _ in range(200):
                p2_rj = client.get(f"/api/projects/{pid2}").json()
                if p2_rj["status"] == "done":
                    break
                time.sleep(0.05)
            assert p2_rj["status"] == "done" and p2_rj["final_file"] != p2_rr["final_file"]

            # 5c-3. Verify clone(mode="edit") & clone(mode="reroll") create independent projects preserving original!
            cl_edit = client.post(
                f"/api/agent/projects/{pid2}/clone",
                json={"mode": "edit", "from_turn": 0},
                headers=headers,
            )
            assert cl_edit.status_code == 201, cl_edit.text
            edit_body = cl_edit.json()
            edit_proj = edit_body["project"]
            assert edit_proj["id"] != pid2 and edit_proj["status"] == "draft"
            assert len(edit_proj["assets"]) == 3 and edit_proj["clips"] == [] and edit_proj["agent_chat"] == []
            assert edit_body["prefill"] and "雨夜橘猫" in edit_body["prefill"]["text"]
            assert edit_proj["name"].endswith("· 重编")

            cl_rr = client.post(
                f"/api/agent/projects/{pid2}/clone",
                json={"mode": "reroll"},
                headers=headers,
            )
            assert cl_rr.status_code == 201, cl_rr.text
            rr_proj = cl_rr.json()["project"]
            rr_id = rr_proj["id"]
            assert rr_id != pid2 and rr_proj["status"] == "prompts" and rr_proj.get("final") is None
            assert len(rr_proj["assets"]) == 3 and len(rr_proj["clips"]) == 3
            assert all(not c.get("file") and c["takes"] == [] and c.get("writer") for c in rr_proj["clips"])
            assert rr_proj["clips"][0]["seed"] != p2_rj["clips"][0]["seed"]
            # Original project untouched!
            orig_still = client.get(f"/api/projects/{pid2}").json()
            assert orig_still["status"] == "done" and orig_still["final_file"] == p2_rj["final_file"]

            # Tweak cloned reroll project to 720p (1280x704) + muted, then render -> renders cleanly without rewriting prompts!
            rr_patch = client.patch(
                f"/api/projects/{rr_id}",
                json={"resolution": "1280x704", "sound_enabled": False},
                headers=headers,
            )
            assert rr_patch.status_code == 200 and rr_patch.json()["canvas"] == [1280, 704]
            assert all(c["audio_mode"] == "none" for c in rr_patch.json()["clips"])
            FakeTela.submitted.clear()
            vlm_before_clone_render = FakeAgentVLM.starts
            rr_go = client.post(f"/api/agent/projects/{rr_id}/render", headers=headers)
            assert rr_go.status_code == 202, rr_go.text
            for _ in range(300):
                rr_done = client.get(f"/api/projects/{rr_id}").json()
                if rr_done["status"] == "done":
                    break
                if rr_done["status"] == "error":
                    raise AssertionError(rr_done["error"])
                time.sleep(0.05)
            assert rr_done["status"] == "done" and rr_done.get("final")
            assert FakeAgentVLM.starts == vlm_before_clone_render, "Cloned reroll reused compiled writer prompts without loading VLM!"
            assert all(p["size"] == "1280x704" and p["audio"] == "none" for p in FakeTela.submitted)

            # Deleting source project pid2 must NOT break hard-linked assets on edit_proj or rr_id!
            assert client.delete(f"/api/projects/{pid2}", headers=headers).status_code == 200
            asset_rel = edit_proj["assets"][0]["file"]
            media_check = client.get(f"/api/projects/{edit_proj['id']}/media/{asset_rel}")
            assert media_check.status_code == 200 and len(media_check.content) > 0
            assert client.delete(f"/api/projects/{edit_proj['id']}", headers=headers).status_code == 200
            assert client.delete(f"/api/projects/{rr_id}", headers=headers).status_code == 200

            # 5d. Verify 100-asset Agent limit (single batch > 20 succeeds, cap enforced at 100) + VLM vision budgeting
            p3_create = client.post("/api/agent/projects", json={}, headers=headers)
            assert p3_create.status_code == 201
            pid3 = p3_create.json()["id"]
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), (200, 120, 40)).save(buf, format="PNG")
            tiny_png = buf.getvalue()
            up_batch_25 = client.post(
                f"/api/agent/projects/{pid3}/assets",
                files=[("files", (f"img_{i:03d}.png", tiny_png, "image/png")) for i in range(1, 26)],
                headers=headers,
            )
            assert up_batch_25.status_code == 201, up_batch_25.text
            p3_assets = up_batch_25.json()["project"]["assets"]
            assert len(p3_assets) == 25 and p3_assets[-1]["label"] == "@Picture 25"
            # Budgeted visual evidence on 80 synthetic assets + 2 @-mentions stays compact (<= 5 image_url parts total!)
            sample_file = p3_assets[0]["file"]
            synth_80 = [
                {**p3_assets[0], "id": f"a{i:03d}", "slot_index": i, "label": f"@Picture {i}", "name": f"f{i:03d}.png", "file": sample_file}
                for i in range(1, 81)
            ]
            vis_parts = asyncio.run(agent_director._build_visual_evidence_parts(synth_80, root_path / pid3, ["a001", "a042"]))
            img_parts = [p for p in vis_parts if p.get("type") == "image_url"]
            assert len(img_parts) == 5, f"Expected 2 focused + 3 contact sheets for 80 images, got {len(img_parts)}"
            compact_manifest = agent_director._build_asset_manifest(synth_80)
            assert "@Picture 80" in compact_manifest and len(compact_manifest) < 6000
            # Adding 76 more to 25 (total 101) must fail cleanly with 400 referencing 100
            over_cap = client.post(
                f"/api/agent/projects/{pid3}/assets",
                files=[("files", (f"extra_{i:03d}.png", tiny_png, "image/png")) for i in range(76)],
                headers=headers,
            )
            assert over_cap.status_code == 400 and "100" in over_cap.text, over_cap.text
            assert client.delete(f"/api/projects/{pid3}", headers=headers).status_code == 200

            # 5e. Regression checks for v2.2 fixes:
            #     (1) Up to 6 ref_image_assets preserved (not silently dropped at 3!)
            #     (2) start_from_video_end anchors first_frame on video's extracted end frame
            #     (3) ref_video_trim="tail" + ref_video_mute=True strips audio & keeps last 6s
            #     (4) tela_ref2v_hq=True uses euler 20-step (not res_multistep)
            import media_assets
            six_img_assets = [
                {"id": f"img{i}", "kind": "image", "slot_index": i, "label": f"@Picture {i}", "name": f"p{i}.png", "file": "assets/x.png"}
                for i in range(1, 8)
            ]
            s_six = agent_director.sanitize_shot(
                {
                    "title": "6图参考",
                    "mode": "ref2v_image",
                    "ref_image_assets": [f"img{i}" for i in range(1, 8)],
                    "base_prompt": "Keep all 6 refs.",
                },
                0,
                six_img_assets,
            )
            assert len(s_six["ref_image_assets"]) == 6 and s_six["ref_image_assets"] == [f"img{i}" for i in range(1, 7)]

            hq_spec = tela_engine.agent_route_spec({"mode": "ref2v_image", "ref_image_assets": ["img1"]}, "int8", ref2v_hq=True)
            assert hq_spec["sampler"] == "euler" and hq_spec["steps"] == 20 and hq_spec["lora"] == "none" and hq_spec["cfg"] == 1.0
            turbo_spec = tela_engine.agent_route_spec({"mode": "ref2v_image", "ref_image_assets": ["img1"]}, "int8", ref2v_hq=False)
            assert turbo_spec["sampler"] == "res_multistep" and turbo_spec["steps"] == 4

            # Long 9s video asset -> tail+mute variant must be ~6s with audio=False, and end_frame populates first_frame!
            long_vid_path = root_path / "long_9s.mp4"
            asyncio.run(engine.process(engine.ffmpeg(
                "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
                "-t", "9.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                "-threads", "2", "-preset", "ultrafast", str(long_vid_path),
            )))
            p4_create = client.post("/api/agent/projects", json={"auto_render": False}, headers=headers)
            assert p4_create.status_code == 201
            pid4 = p4_create.json()["id"]
            up4 = client.post(
                f"/api/agent/projects/{pid4}/assets",
                files=[("files", ("long_9s.mp4", long_vid_path.read_bytes(), "video/mp4"))],
                headers=headers,
            )
            assert up4.status_code == 201, up4.text
            v4 = up4.json()["project"]["assets"][0]
            tail_mute_path = asyncio.run(media_assets.ensure_video_ref_variant(root_path / pid4, v4, trim="tail", mute=True))
            tail_info = asyncio.run(engine.probe(tail_mute_path))
            assert tail_info["audio"] is False, "Muted reference video must strip audio stream!"
            assert abs(tail_info["duration"] - 6.0) < 0.4, f"Tail ref should be ~6s, got {tail_info['duration']}"
            s_cont = agent_director.sanitize_shot(
                {
                    "title": "续接尾帧",
                    "mode": "fl2v",
                    "start_from_video_end": v4["id"],
                    "ref_video_trim": "tail",
                    "ref_video_mute": True,
                    "base_prompt": "Continue smoothly from the video end frame.",
                },
                0,
                [v4],
            )
            assert s_cont["mode"] == "fl2v" and s_cont["start_from_video_end"] == v4["id"]
            cont_payload = tela_engine.build_agent_payload(
                up4.json()["project"],
                s_cont,
                root_path / pid4,
                "integrated_multimodal_description: [Shot 1] Continue.\noverall_soundscape: Wind.\nnon_diegetic_music: N/A",
                42,
            )
            assert cont_payload["first_frame"].startswith("data:image/png;base64,") and "refs" not in cont_payload
            assert client.delete(f"/api/projects/{pid4}", headers=headers).status_code == 200

            # 5f. Regression: native_writer must reject mid-sentence truncated detailed_description instead of patching audio onto it!
            import native_writer
            trunc_with_audio = (
                "subject_definitions:\n<Subject 1>: Blaze from <Picture 1>.\n"
                "summary:\n[reference generation] Medium shot fight.\n"
                "retention_analysis:\n<Subject 1>: fully_preserved.\n"
                "detailed_description:\n[Shot 1] Fixed medium shot at the dusk harbor. Jason stands center-right facing Blaze, who is just in front\n"
                "overall_soundscape: Heavy thuds.\n"
                "non_diegetic_music: N/A"
            )
            ok_trunc, err_trunc = native_writer.validate_h3_prompt(trunc_with_audio, is_ref2va=True)
            assert ok_trunc is False and "截断" in err_trunc, (ok_trunc, err_trunc)

            class TruncatingThenCompleteVLM:
                model = "27b"
                calls = 0

                async def chat(self, _messages, **_kw):
                    self.calls += 1
                    if self.calls == 1:
                        return (
                            "subject_definitions:\n<Subject 1>: Blaze from <Picture 1>.\n"
                            "summary:\n[reference generation] Medium shot fight.\n"
                            "retention_analysis:\n<Subject 1>: fully_preserved.\n"
                            "detailed_description:\n[Shot 1] Fixed medium shot at the dusk harbor courtyard with warm orange rim lighting. "
                            "Jason stands center-right facing Blaze, who is just in front"
                        )
                    return (
                        "subject_definitions:\n<Subject 1>: Blaze from <Picture 1>.\n"
                        "summary:\n[reference generation] Medium shot fight.\n"
                        "retention_analysis:\n<Subject 1>: fully_preserved.\n"
                        "detailed_description:\n[Shot 1] Fixed medium shot at the dusk harbor courtyard. Jason lands two heavy body punches "
                        "and Blaze doubles over and drops to her knees on the wet asphalt.\n"
                        "overall_soundscape: Heavy punches and wet splash.\n"
                        "non_diegetic_music: N/A"
                    )

            tvlm = TruncatingThenCompleteVLM()
            res_retry = asyncio.run(native_writer.write_h3_prompt(
                tvlm,
                base_prompt="Jason punches Blaze in the stomach and she kneels.",
                is_ref2va=True,
                actual_seconds=5.17,
            ))
            assert tvlm.calls == 2, f"Expected full retry after mid-sentence truncation, got {tvlm.calls} calls"
            assert "drops to her knees on the wet asphalt." in res_retry["prompt"]

            # 5g. Regression checks for v2.3: keyframe stills (first + last sandwich -> FL2V),
            #     balanced/pika Ref2V profiles, combat/closeup director presets, custom video range trim, and clone preservation.
            combat_sys = agent_director._director_system_prompt({"canvas": [1280, 704], "sound_enabled": True, "director_preset": "combat"})
            assert "COMBAT & FIGHTING-GAME ACTION" in combat_sys and "3–4 second" in combat_sys
            closeup_sys = agent_director._director_system_prompt({"canvas": [1280, 704], "sound_enabled": True, "director_preset": "closeup"})
            assert "CLOSE-UP & INTIMATE" in closeup_sys

            with patch.object(tela_engine, "discover_capabilities", return_value={"anyflow2_ready": True, "pika_flex_ready": True, "balanced_ready": True, "h3_image_ready": True, "h3_image_checkpoint": "minimax_h3_image_pruned_int8_convrot.safetensors"}):
                bal_spec = tela_engine.agent_route_spec({"mode": "ref2v_image", "ref_image_assets": ["i1"]}, "int8", ref2v_profile="balanced")
                assert bal_spec["sampler"] == "euler" and bal_spec["steps"] == 6 and tela_engine.ANYFLOW2_REF2V_LORA in bal_spec["lora"]
                pika_spec = tela_engine.agent_route_spec({"mode": "ref2v_image", "ref_image_assets": ["i1"]}, "int8", ref2v_profile="pika")
                assert pika_spec["sampler"] == "lcm" and pika_spec["steps"] == 6 and tela_engine.PIKA_FLEX_LORA in pika_spec["lora"] and pika_spec["knots"] == tela_engine.PIKA_FLEX_KNOTS
                kf_payload, kf_ep, kf_meta = tela_engine.build_keyframe_image_payload({"canvas": [1280, 704]}, "The image is a test.", 123, ref_paths=[])
                assert kf_ep == "/v1/images/generations" and kf_meta["engine"] == "h3_image" and kf_payload["steps"] == 6 and kf_payload["lora"] == "none"

            with patch.object(tela_engine, "discover_capabilities", return_value={"anyflow2_ready": False, "pika_flex_ready": False, "balanced_ready": False, "h3_image_ready": False, "h3_image_checkpoint": None}):
                fb_spec = tela_engine.agent_route_spec({"mode": "ref2v_image", "ref_image_assets": ["i1"]}, "int8", ref2v_profile="balanced")
                assert fb_spec["ref2v_profile"] == "fast" and fb_spec["steps"] == 4

            p5_r = client.post(
                "/api/agent/projects",
                json={"name": "格斗定妆测试", "resolution": "1280x704", "director_preset": "combat", "tela_ref2v_profile": "balanced", "audio_crossfade": 0.0, "auto_render": False},
                headers=headers,
            )
            assert p5_r.status_code == 201, p5_r.text
            pid5 = p5_r.json()["id"]
            assert p5_r.json()["director_preset"] == "combat" and p5_r.json()["tela_ref2v_profile"] == "balanced"
            up5 = client.post(
                f"/api/agent/projects/{pid5}/assets",
                files=[
                    ("files", ("blaze.png", png_bytes, "image/png")),
                    ("files", ("harbor.png", png_bytes, "image/png")),
                    ("files", ("fight_9s.mp4", long_vid_path.read_bytes(), "video/mp4")),
                ],
                headers=headers,
            )
            assert up5.status_code == 201, up5.text
            p5_assets = up5.json()["project"]["assets"]
            blaze_id, harbor_id, fight_vid_id = p5_assets[0]["id"], p5_assets[1]["id"], p5_assets[2]["id"]

            # Custom 2.0-5.0s muted reference video range trim
            range_path = asyncio.run(media_assets.ensure_video_ref_variant(
                root_path / pid5, p5_assets[2], trim="head", mute=True, start_sec=2.0, end_sec=5.0
            ))
            range_info = asyncio.run(engine.probe(range_path))
            assert range_info["audio"] is False and abs(range_info["duration"] - 3.0) < 0.4, range_info

            s5_put = client.put(
                f"/api/agent/projects/{pid5}/shots",
                json={"shots": [
                    {"title": "中近景蓄力出拳", "mode": "ref2v_image", "duration_seconds": 3, "ref_image_assets": [blaze_id, harbor_id], "base_prompt": "Blaze braces as opponent throws a punch."},
                    {"title": "招式视频切片参考", "mode": "ref2v_video", "duration_seconds": 3, "ref_image_assets": [blaze_id], "ref_video_assets": [fight_vid_id], "ref_video_start": 2.0, "ref_video_end": 5.0, "ref_video_mute": True, "base_prompt": "Follow the 3-second action clip."},
                ]},
                headers=headers,
            )
            assert s5_put.status_code == 200, s5_put.text
            assert s5_put.json()["clips"][1]["ref_video_start"] == 2.0 and s5_put.json()["clips"][1]["ref_video_end"] == 5.0

            def wait_for_proj(target_pid, target_status):
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    cur = client.get(f"/api/projects/{target_pid}").json()
                    if cur["status"] == target_status:
                        return cur
                    if cur["status"] == "error":
                        raise AssertionError(f"Project {target_pid} failed: {cur}")
                    time.sleep(0.05)
                raise AssertionError(f"Timed out waiting for {target_pid} -> {target_status}")

            # Batch generate missing first keyframes in ONE warm VLM load!
            FakeTela.image_requests.clear()
            starts_before_kf = FakeAgentVLM.starts
            kf_batch = client.post(f"/api/agent/projects/{pid5}/keyframes", json={"slot": "first"}, headers=headers)
            assert kf_batch.status_code == 202, kf_batch.text
            after_batch = wait_for_proj(pid5, "prompts")
            assert FakeAgentVLM.starts - starts_before_kf == 1, "Batch keyframes must compile all prompts in 1 VLM load!"
            assert len(FakeTela.image_requests) == 2 and all(ep == "/v1/images/edits" for ep, _ in FakeTela.image_requests)
            first_kf_0 = after_batch["clips"][0]["first_frame_asset"]
            assert first_kf_0 and after_batch["clips"][1]["first_frame_asset"]
            assert len(after_batch["clips"][0]["keyframe_candidates"]["first"]) == 1

            # Reroll shot 0 first keyframe -> 2 candidates, then adopt candidate #1 back!
            kf_reroll = client.post(f"/api/agent/projects/{pid5}/shots/0/keyframe", json={"slot": "first"}, headers=headers)
            assert kf_reroll.status_code == 202, kf_reroll.text
            after_reroll_kf = wait_for_proj(pid5, "prompts")
            cands_0 = after_reroll_kf["clips"][0]["keyframe_candidates"]["first"]
            assert len(cands_0) == 2 and after_reroll_kf["clips"][0]["first_frame_asset"] == cands_0[1]["asset_id"]
            adopted_kf = client.post(
                f"/api/agent/projects/{pid5}/shots/0/keyframe/adopt",
                json={"slot": "first", "asset_id": first_kf_0},
                headers=headers,
            )
            assert adopted_kf.status_code == 200 and adopted_kf.json()["clips"][0]["first_frame_asset"] == first_kf_0

            # Generate shot 0 LAST keyframe -> anchors on first_frame_asset and switches to crisp FL2V sandwich!
            kf_last = client.post(f"/api/agent/projects/{pid5}/shots/0/keyframe", json={"slot": "last", "lock_fl2v": True}, headers=headers)
            assert kf_last.status_code == 202, kf_last.text
            after_last_kf = wait_for_proj(pid5, "prompts")
            c0 = after_last_kf["clips"][0]
            assert c0["first_frame_asset"] == first_kf_0 and c0["last_frame_asset"]
            assert c0["mode"] == "fl2v" and c0["ref_image_assets"] == [], f"First+Last sandwich should switch to FL2V: {c0}"

            # Clone preserves director_preset & tela_ref2v_profile
            cl5 = client.post(f"/api/agent/projects/{pid5}/clone", json={"mode": "reroll"}, headers=headers)
            assert cl5.status_code == 201, cl5.text
            cl5_p = cl5.json()["project"]
            assert cl5_p["director_preset"] == "combat" and cl5_p["tela_ref2v_profile"] == "balanced"
            assert client.delete(f"/api/projects/{cl5_p['id']}", headers=headers).status_code == 200
            assert client.delete(f"/api/projects/{pid5}", headers=headers).status_code == 200

            # 6. SQLite telemetry recorded agent_chat + writer + render + join spans
            spans = client.get(f"/api/projects/{pid}/timeline").json()["spans"]
            stages = {s["stage"] for s in spans}
            assert {"agent_chat", "writer", "render", "join"} <= stages

            # 7. Clean delete removes DB rows & folder
            del_r = client.delete(f"/api/projects/{pid}", headers=headers)
            assert del_r.status_code == 200 and del_r.json()["deleted"] is True
            assert not (root_path / pid).exists()
            with closing(sqlite3.connect(root_path / "workbench.sqlite3")) as conn:
                assert conn.execute("SELECT COUNT(*) FROM projects WHERE id=?", (pid,)).fetchone()[0] == 0

            print("PASS: Phase B Agent Director multimodal assets (img/vid/aud), multi-turn chat, manual edits, automatic tail-frame chaining, Ref2V video/audio payloads, crossfade join, stale-chain flagging & delete", flush=True)


if __name__ == "__main__":
    main()

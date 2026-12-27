"""Invoke the same local Gradio handlers as WanGP's manual Write action."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from uuid import uuid4

import httpx

import engine

BASE = f"http://127.0.0.1:{engine.BACKEND_WEB_PORT}"


def source_matches(raw, original):
    """Compare WanGP's source marker with the prompt submitted for this shot."""
    if not isinstance(raw, str) or not isinstance(original, str):
        return None
    prefix = "#!PROMPT!:"
    sources = [line.strip()[len(prefix):] for line in raw.splitlines() if line.strip().startswith(prefix)]
    if not sources:
        return None
    # WanGP folds whitespace and removes frame commands from the source marker.
    original = "\n".join(line for line in original.splitlines() if not line.lstrip().startswith("#"))
    original = re.sub(r"\[\s*/\s*([^\]]+?)\s*\]", "", original)
    expected = " ".join(original.split())
    return len(sources) == 1 and " ".join(sources[0].split()) == expected


def usable_prompt(raw, original):
    if not isinstance(raw, str):
        raise RuntimeError("WanGP Writer 未返回可用的文本。")
    text = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("#")).strip()
    if not text or len(text) > 16000 or " ".join(text.split()) == " ".join(original.split()):
        raise RuntimeError("WanGP Writer 未产生改写。保留基础提示词，等待重试。")
    return text


def audio_brief(prompt, enabled):
    if enabled is None:
        return prompt
    if enabled:
        direction = "Generate audio."
    else:
        direction = ("Make this a silent video. Omit dialogue, music, ambience and sound effects. "
                     "If an audio section is required, state that the soundtrack is silent.")
    return f"{prompt.rstrip()} Audio direction: {direction}"


def verify_local_writer():
    config = engine.config()
    llms = config.get("llm_engines", {})
    if (llms.get("deepy") != "qwen35_4b"
            or llms.get("prompt_enhancer", "same_as_deepy") not in ("same_as_deepy", "qwen35_4b")
            or config.get("enhancer_enabled") != 3):
        raise RuntimeError("检测到 Writer 配置已变化。请在 WanGP 选择此前的本机 4B Writer。")


class Writer:
    def __init__(self, client: httpx.AsyncClient):
        self.http = client
        self.session = uuid4().hex
        self.files = {}

    async def configure(self):
        verify_local_writer()
        response = await self.http.get(BASE + "/config", timeout=10)
        response.raise_for_status()
        config = response.json()
        self.components = {item["id"]: item for item in config["components"]}
        self.values = {i: item["props"].get("value") if item["type"] != "state" else None
                       for i, item in self.components.items()}
        self.dependencies = config["dependencies"]
        deps = {d.get("api_name"): d for d in self.dependencies}
        try:
            self.switch = deps["switch_model_form"]
            self.fill = deps["fill_inputs"]
            self.size = deps["commit_resolution_mp"]
            self.size_group = deps["change_resolution_group"]
            self.route = deps["route_prompt_enhancer"]
            self.enhance = deps["enhance_prompt"]
            self.save = next(d for d in config["dependencies"] if d["id"] == self.route["trigger_after"])
            self.wizard = next(d for d in config["dependencies"] if d["id"] == self.save["trigger_after"])
            source = (engine.WANGP / "app" / "wgp.py").read_text(encoding="utf-8-sig")
            definition = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "save_inputs")
            self.fields = dict(zip([a.arg for a in definition.args.args], self.save["inputs"], strict=True))
            self.wizard_switch = self.wizard["inputs"][1]
            assert self.wizard["inputs"][3] == self.fields["prompt"] == self.enhance["inputs"][1]
            assert self.components[self.wizard_switch]["type"] == "textbox"
            assert self.fields["prompt_enhancer"] == self.route["inputs"][0]
            assert self.components[self.wizard["targets"][0][0]]["type"] == "button"
            assert self.components[self.switch["inputs"][1]]["props"]["elem_id"] == "wangp_model_choice_target"
        except (KeyError, StopIteration, ValueError, AssertionError) as error:
            raise RuntimeError("此 WanGP 版本的 Write 表单接口与已验证版本不匹配。") from error
        return self

    def update_values(self, action, result):
        for i, value in zip(action["outputs"], result):
            if self.components[i]["type"] == "state":
                continue
            if isinstance(value, dict) and value.get("__type__") == "update":
                if "value" in value:
                    self.values[i] = value["value"]
                if "choices" in value:
                    self.components[i]["props"]["choices"] = value["choices"]
            else:
                self.values[i] = value

    async def event(self, action):
        body = {"fn_index": action["id"], "session_hash": self.session,
                "data": [self.values[i] for i in action["inputs"]]}
        trigger = next((i for i, kind in action["targets"] if i is not None and kind not in ("then", "success")), None)
        if trigger is not None:
            body["trigger_id"] = trigger
        reply = await self.http.post(BASE + "/gradio_api/queue/join", json=body, timeout=15)
        reply.raise_for_status()
        event_id = reply.json()["event_id"]
        async with self.http.stream("GET", BASE + "/gradio_api/queue/data", params={"session_hash": self.session},
                                    timeout=httpx.Timeout(300)) as stream:
            stream.raise_for_status()
            for_message = stream.aiter_lines()
            async for line in for_message:
                if not line.startswith("data: "):
                    continue
                msg = json.loads(line[6:])
                if msg.get("event_id") == event_id and msg.get("msg") == "process_completed":
                    if not msg.get("success"):
                        problem = msg.get("output", {}).get("error")
                        raise RuntimeError(f"WanGP Write 事件 {action['api_name']} 失败。{problem or '请查看 WanGP 日志。'}")
                    values = msg.get("output", {}).get("data") or []
                    self.update_values(action, values)
                    return values
        raise RuntimeError("WanGP Writer 连接在返回结果前中断。")

    async def release_idle_models(self):
        unload_ids = {i for i, component in self.components.items()
                      if component["props"].get("elem_id") == "wangp_model_tool_unload"}
        event = next((dependency for dependency in self.dependencies
                      if any(i in unload_ids and action == "click" for i, action in dependency["targets"])), None)
        if event is None:
            raise RuntimeError("WanGP 当前版本缺少卸载闲置模型入口。")
        await self.event(event)

    async def image(self, file: Path):
        if file not in self.files:
            with file.open("rb") as stream:
                got = await self.http.post(BASE + "/gradio_api/upload",
                                           files={"files": (file.name, stream, "image/png")}, timeout=40)
            got.raise_for_status()
            path = got.json()[0]
            self.files[file] = {"image": {"path": path, "orig_name": file.name,
                                          "meta": {"_type": "gradio.FileData"}}, "caption": None}
        return self.files[file]

    async def write(self, settings, project, folder):
        # Switching through the form event sets the session's model. Its preload tail is not invoked.
        self.values[self.switch["inputs"][1]] = settings["model_type"] + "|" + uuid4().hex
        self.values[self.fields["target"]] = "state"
        await self.event(self.switch)
        await self.event(self.fill)
        size = settings["resolution"]
        tier = engine.PRESET_TIERS.get(size)
        if tier is not None:
            _, group_id, resolution_id = self.size_group["inputs"]
            self.values[group_id] = tier
            await self.event(self.size_group)
            choices = self.components[resolution_id]["props"].get("choices") or []
            if size not in {value for _, value in choices}:
                raise RuntimeError(f"WanGP Writer 当前模型不支持 {size} 预设。")
        else:
            width, height = map(int, size.split("x"))
            _, megapixels, ratio = self.size["inputs"]
            self.values[megapixels] = width * height / 1_000_000
            self.values[ratio] = "16:9" if width >= height else "9:16"
            await self.event(self.size)
            if self.values[self.fields["resolution"]] != size:
                raise RuntimeError("WanGP Writer 表单未接受项目的画布尺寸。")
        sound = project.get("sound_enabled")
        request = audio_brief(settings["prompt"], sound)
        mode = "TI" if any(settings.get(role) for role in ("image_start", "image_end", "image_refs")) else "T"
        overrides = {
            "target": "state", "image_mode": 0, "prompt": request, "alt_prompt": "",
            "resolution": settings["resolution"], "video_length": settings["video_length"],
            "seed": settings["seed"], "image_prompt_type": settings["image_prompt_type"],
            "video_prompt_type": settings["video_prompt_type"], "audio_prompt_type": "",
            "force_fps": "", "multi_prompts_gen_type": "FG", "multi_images_gen_type": 0,
            "num_inference_steps": settings["num_inference_steps"], "prompt_enhancer": mode,
            "overrides": "", "video_source": None, "video_guide": None, "image_guide": None, "audio_guide": None,
        }
        for role in ("image_start", "image_end", "image_refs"):
            overrides[role] = [await self.image(folder / project["images"][i]["thumbnail"])
                               for i in settings.get(role, [])]
        for field, value in overrides.items():
            self.values[self.fields[field]] = value
        # The workbench sends plain prompts. A remembered wizard template can overwrite them.
        self.values[self.wizard_switch] = "off"
        await self.event(self.wizard)
        if self.values[self.fields["prompt"]] != request:
            raise RuntimeError("WanGP 表单替换了当前分镜的基础提示词，请重试。")
        await self.event(self.save)
        await self.event(self.route)
        output = await self.event(self.enhance)
        raw = output[0] if output else None
        if source_matches(raw, request) is not True:
            raise RuntimeError("WanGP Writer 返回的来源与当前分镜不一致，已阻止生成。")
        return {"raw": raw, "input_prompt": request,
                "prompt": usable_prompt(raw, request), "writer_mode": mode}

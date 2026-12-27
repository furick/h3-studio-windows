"""Run Story Bible, shot planning, native/WanGP Writer, and sequential rendering."""
from __future__ import annotations

import asyncio
import copy
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
import random
import time
from uuid import uuid4

import httpx

import agent_director
import engine
import media_assets
import native_writer
import planner
import tela_engine
import telemetry
import vlm_runtime
import writer
from history import utc_now


QUEUE_STATUS_TIMEOUT_SECONDS = 10
PLANNER_STAGE_TIMEOUT_SECONDS = 330


class PauseRequested(Exception):
    pass


class StopRequested(Exception):
    pass


class NeedsReview(Exception):
    pass


def create_take(clip, project, *, reroll=False, backend=None):
    seed = random.randrange(1 << 31) if reroll else clip["seed"]
    while reroll and any(take.get("seed") == seed for take in clip.get("takes", [])):
        seed = random.randrange(1 << 31)
    is_agent = project.get("project_type") == "agent"
    engine_name = "tela" if is_agent else (backend or project.get("video_backend", "wangp"))
    key = uuid4().hex
    if is_agent:
        take_settings = tela_engine.agent_take_summary(project, clip, seed)
    elif engine_name == "tela":
        take_settings = tela_engine.take_summary(project, clip, seed)
    else:
        take_settings = planner.settings(project, clip, clip["prompt"], seed)
    take = {
        "id": key, "request_id": key, "status": "ready", "seed": seed,
        "backend": engine_name,
        "prompt": clip["prompt"], "writer": copy.deepcopy(clip["writer"]),
        "plan": copy.deepcopy(clip.get("plan")),
        "settings": take_settings,
        "reroll": reroll,
    }
    clip.setdefault("takes", []).append(take)
    clip["pending_take"] = key
    return take


def get_take(clip, key):
    return next((take for take in clip.get("takes", []) if take["id"] == key), None)


def disconnected(error):
    if isinstance(error, BaseExceptionGroup):
        return any(disconnected(item) for item in error.exceptions)
    return isinstance(error, httpx.TransportError)


@asynccontextmanager
async def _optional_wangp(timeout_s: float = 2.5):
    """Best-effort connect to local WanGP MCP so pure-TELA+Native runs still yield when WanGP is active."""
    stack = AsyncExitStack()
    wan = None
    try:
        async with asyncio.timeout(timeout_s):
            wan = await stack.enter_async_context(engine.connect())
    except BaseException:
        await stack.aclose()
        wan = None
    try:
        yield wan
    finally:
        await stack.aclose()


def _native_vlm_model(project: dict) -> str:
    chosen = project.get("planner_model", "27b")
    if chosen in vlm_runtime.MODELS:
        return chosen
    return "27b" if vlm_runtime.model_ready("27b") else "9b"


def _restore_clip_idle_status(clip: dict) -> None:
    if clip.get("file"):
        clip["status"] = "done"
    elif clip.get("writer"):
        clip["status"] = "ready"
    elif clip.get("plan"):
        clip["status"] = "planned"
    else:
        clip["status"] = "draft"
    clip["progress"] = ""


class Workflow:
    def __init__(self, history, project, base, mode, shot=None, backend=None):
        self.db = history
        self.project = project
        self.base = base
        self.mode = mode
        self.shot = shot
        self.backend = backend
        self.clip = None
        self._unloaded_wangp_for_tela = False
        self._used_tela = False
        self._active_vlm: vlm_runtime.VLMRuntime | None = None
        self._active_tela_job_id: str | None = None
        self._stop_flag = False

    def request_stop(self) -> None:
        """Signal immediate cancellation and synchronously kill local VLM subprocess if open."""
        self._stop_flag = True
        if self._active_vlm is not None:
            self._active_vlm.force_kill_sync()

    def is_stop_requested(self) -> bool:
        if self._stop_flag:
            return True
        if self.db is None:
            return False
        saved = self.db.get(self.project["id"])
        return bool(saved is None or saved.get("stop_requested"))

    def save(self):
        if self.db is None:
            return
        previous = self.db.get(self.project["id"])
        if previous is None:
            return
        self.project["pause"] = bool(previous.get("pause"))
        self.project["stop_requested"] = bool(previous.get("stop_requested") or self._stop_flag)
        if previous.get("user_named") and previous.get("name") and previous.get("name") != self.project.get("name"):
            self.project["name"] = previous["name"]
            self.project["user_named"] = True
        self.db.save(self.project)

    def check_pause(self):
        if self.is_stop_requested():
            raise StopRequested()
        if self.db is not None:
            saved = self.db.get(self.project["id"])
            if saved and saved.get("pause"):
                raise PauseRequested()

    def phase(self, status, label):
        self.project.update(status=status, phase=label)
        self.save()

    async def busy(self, wan):
        if wan is None:
            return False
        try:
            async with asyncio.timeout(QUEUE_STATUS_TIMEOUT_SECONDS):
                queue = await wan.action("wangp_session", "list_queue", limit=1)
        except TimeoutError as error:
            raise httpx.ReadTimeout("查询 WanGP 队列超时，工作台会重新连接。") from error
        count = queue.get("total_count")
        if count is None:
            count = (queue.get("running_count") or 0) + (queue.get("queued_count") or 0)
        return bool(count)

    async def wait_idle(self, wan):
        if wan is None:
            self.check_pause()
            return
        if not await self.busy(wan):
            self.check_pause()
            return
        self.phase("waiting", "等待 WanGP 当前队列")
        async with telemetry.stage(self.db, self.project, "wait_for_gpu", self.clip, gpu=False):
            while await self.busy(wan):
                self.check_pause()
                await asyncio.sleep(3)
        self.check_pause()

    async def guarded(self, coro, wan):
        # A slow queue status check must not hold a completed planner result.
        task = asyncio.create_task(coro)
        probe = None
        try:
            async with asyncio.timeout(PLANNER_STAGE_TIMEOUT_SECONDS):
                while True:
                    pending = {task} if probe is None else {task, probe}
                    done, _ = await asyncio.wait(pending, timeout=2, return_when=asyncio.FIRST_COMPLETED)
                    self.check_pause()
                    if task in done:
                        return task.result()
                    if probe in done:
                        if probe.result():
                            raise InterruptedError("WanGP 当前由手动任务占用，规划稍后继续。")
                        probe = None
                    elif probe is None and wan is not None:
                        probe = asyncio.create_task(self.busy(wan))
        except TimeoutError as error:
            raise RuntimeError(f"本机视觉模型等待超过 {PLANNER_STAGE_TIMEOUT_SECONDS} 秒，可以重试。") from error
        finally:
            if probe is not None:
                probe.cancel()
            task.cancel()
            await asyncio.gather(*(item for item in (task, probe) if item is not None), return_exceptions=True)

    async def _prepare_vram_for_vlm(self, wan, vlm_model: str) -> None:
        await tela_engine.free_vram(hard=True)
        if wan is None:
            return
        memory = await telemetry.sample()
        vram_free = memory.get("vram_total_mib", 0) - memory.get("vram_mib", 0)
        ram_free = memory.get("ram_total_mib", 0) - memory.get("ram_mib", 0)
        vram_need = 14200 if vlm_model == "27b" else 8192
        if (0 < vram_free < vram_need or 0 < ram_free < 4096) and not await self.busy(wan):
            self.phase("planning", "正在释放 WanGP 闲置模型")
            try:
                async with telemetry.stage(self.db, self.project, "unload_idle"):
                    backend = await writer.Writer(wan.http).configure()
                    if hasattr(backend, "release_idle_models"):
                        await backend.release_idle_models()
            except Exception:
                pass

    def _needs_wangp(self, clips) -> bool:
        if self.mode == "join" or self.project.get("project_type") == "agent":
            return False
        planner_model = self.project.get("planner_model", "9b")
        writer_mode = self.project.get("writer_mode", "wangp")
        if self.mode in {"render", "prompts", "replan", "rewrite"}:
            has_unplanned = any(not c.get("plan") and (c.get("refresh") or not c.get("file")) for c in clips)
            if planner_model == "4b" and has_unplanned:
                return True
            if self.mode != "replan" and writer_mode == "wangp":
                has_unwritten = any(not c.get("writer") and (c.get("refresh") or not c.get("file")) for c in clips)
                if has_unwritten or has_unplanned:
                    return True
        if self.mode == "render":
            for clip in clips:
                if not clip.get("file") or clip.get("pending_take"):
                    pending_take = get_take(clip, clip.get("pending_take")) or {}
                    eng = pending_take.get("backend") or self.project.get("video_backend", "wangp")
                    if eng != "tela":
                        return True
        elif self.mode == "reroll":
            eng = self.backend or self.project.get("video_backend", "wangp")
            if eng != "tela":
                return True
        return False

    def _invalidate_bad_wangp_writers(self, clips) -> None:
        invalid = []
        for clip in clips:
            saved = clip.get("writer")
            if not saved or clip.get("file") or clip.get("pending_take"):
                continue
            if str(saved.get("writer_engine") or "").startswith("native:"):
                continue
            if writer.source_matches(saved.get("raw"), saved.get("input_prompt")) is False:
                invalid.append(clip)
        if invalid:
            for clip in invalid:
                clip.update(writer=None, prompt="", status="planned",
                            error="旧版 Writer 误用了其他提示词，等待重新改写。")
            self.save()

    async def _run_story_bible(self, agent, wan) -> None:
        if self.project.get("story_bible") or len(self.project.get("images") or []) < 2:
            return
        if not getattr(agent, "supports_story_bible", False):
            return
        self.clip = None
        self.phase("planning", "正在全局看图，生成故事圣经与标题")
        async with telemetry.stage(self.db, self.project, "story_bible"):
            bible = await self.guarded(agent.plan_story(self.project, self.base), wan)
        if bible:
            self.project["story_bible"] = bible
            if (
                not self.project.get("user_named")
                and planner.is_generic_project_name(self.project.get("name", ""))
                and bible.get("title")
            ):
                self.project["name"] = bible["title"]
                self.project["auto_titled"] = True
            self.save()

    async def _plan_and_write_unified(self, wan, clips) -> None:
        """Run Pass 0 (Story Bible) + Pass 1 (Plan) + Pass 2 (Native Writer) inside ONE warm VLM session."""
        self._invalidate_bad_wangp_writers(clips)
        missing_plan = [clip for clip in clips if not clip.get("plan") and (clip.get("refresh") or not clip.get("file"))]
        if any(clip.get("status") == "review" for clip in missing_plan):
            raise NeedsReview("请确认待复核分镜的工作流和素材角色。")

        writer_mode = self.project.get("writer_mode", "wangp")
        do_write = self.mode != "replan"
        pending_write = [
            clip for clip in clips
            if do_write and not clip.get("writer") and (clip.get("refresh") or not clip.get("file"))
        ]
        if not missing_plan and not pending_write:
            return

        model = self.project.get("planner_model", "9b")
        use_real_planner = bool(getattr(planner.Planner, "supports_story_bible", False))

        # Unified warm VLM path: local VLM handles planning and/or native Writer in one load.
        if use_real_planner and writer_mode == "native" and model in vlm_runtime.MODELS:
            while missing_plan or pending_write:
                try:
                    await self.wait_idle(wan)
                    self.phase("planning", f"正在加载本机视觉模型 ({vlm_runtime.MODELS[model]['label']})")
                    await self._prepare_vram_for_vlm(wan, model)
                    async with telemetry.stage(self.db, self.project, "planning_batch"):
                        vlm = vlm_runtime.VLMRuntime(model)
                        self._active_vlm = vlm
                        try:
                            await self.guarded(vlm.start(), wan)
                            agent = planner.Planner(wan, model, vlm=vlm)
                            if missing_plan:
                                await self._run_story_bible(agent, wan)
                            while missing_plan:
                                self.check_pause()
                                self.clip = clip = missing_plan[0]
                                prev_clip = (
                                    self.project["clips"][clip["index"] - 1]
                                    if clip["index"] > 0
                                    else None
                                )
                                self.phase("planning", f"第 {clip['index'] + 1} 段正在看片规划")
                                async with telemetry.stage(self.db, self.project, "planning", clip):
                                    plan = await self.guarded(
                                        agent.plan(
                                            self.project,
                                            self.base,
                                            clip["index"],
                                            story_bible=self.project.get("story_bible"),
                                            prev_clip=prev_clip,
                                        ),
                                        wan,
                                    )
                                clip.update(planner_result=plan, status="review", error="")
                                if plan is None or plan["uncertain"]:
                                    self.save()
                                    raise NeedsReview(f"第 {clip['index'] + 1} 段需要确认。")
                                if plan.get("seconds"):
                                    clip["seconds"] = int(plan["seconds"])
                                    clip["actual_seconds"] = engine.video_frames(clip["seconds"]) / 24.0
                                clip.update(plan=plan, route=plan["route"], status="planned")
                                self.save()
                                missing_plan.pop(0)

                            if do_write:
                                pending_write = [
                                    clip for clip in clips
                                    if not clip.get("writer") and (clip.get("refresh") or not clip.get("file"))
                                ]
                                while pending_write:
                                    self.check_pause()
                                    self.clip = clip = pending_write[0]
                                    prev_summary = ""
                                    if clip["index"] > 0:
                                        prev_c = self.project["clips"][clip["index"] - 1]
                                        if prev_c.get("plan"):
                                            prev_summary = prev_c["plan"].get("base_prompt", "")
                                    self.phase("writing", f"第 {clip['index'] + 1} 段正在由本机原生高速 Writer 改写")
                                    async with telemetry.stage(self.db, self.project, "writer", clip):
                                        rewritten = await self.guarded(
                                            native_writer.write_clip(
                                                vlm,
                                                self.project,
                                                clip,
                                                self.base,
                                                prev_summary=prev_summary,
                                            ),
                                            wan,
                                        )
                                    clip.update(prompt=rewritten["prompt"], writer=rewritten, status="ready", error="")
                                    clip.pop("refresh", None)
                                    self.save()
                                    pending_write.pop(0)
                        finally:
                            self._active_vlm = None
                            await vlm.close()
                except InterruptedError:
                    await self.wait_idle(wan)
            return

        # Separate path: legacy/mocked Planner or 4B planner or WanGP Writer fallback.
        if missing_plan:
            await self.plan_all(wan, clips)
        if do_write:
            if writer_mode == "native":
                await self.write_all_native(wan, clips)
            else:
                await self.write_all(wan, clips)

    async def plan_all(self, wan, clips):
        missing = [clip for clip in clips if not clip.get("plan") and (clip.get("refresh") or not clip.get("file"))]
        if not missing:
            return
        if any(clip.get("status") == "review" for clip in missing):
            raise NeedsReview("请确认待复核分镜的工作流和素材角色。")
        while missing:
            try:
                await self.wait_idle(wan)
                self.phase("planning", "本机视觉模型正在加载")
                model = self.project.get("planner_model", "9b")
                if model in vlm_runtime.MODELS:
                    await self._prepare_vram_for_vlm(wan, model)
                async with telemetry.stage(self.db, self.project, "planning_batch"):
                    async with AsyncExitStack() as stack:
                        instance = planner.Planner(wan, model)
                        entry = stack.enter_async_context(instance)
                        agent = await self.guarded(entry, wan) if model in vlm_runtime.MODELS else await entry
                        if getattr(agent, "vlm", None) is not None:
                            self._active_vlm = agent.vlm
                        try:
                            if getattr(agent, "supports_story_bible", False):
                                await self._run_story_bible(agent, wan)
                            while missing:
                                self.check_pause()
                                self.clip = clip = missing[0]
                                self.phase("planning", f"第 {clip['index'] + 1} 段正在看片")
                                prev_clip = (
                                    self.project["clips"][clip["index"] - 1]
                                    if clip["index"] > 0
                                    else None
                                )
                                async with telemetry.stage(self.db, self.project, "planning", clip):
                                    if getattr(agent, "supports_story_bible", False):
                                        coro = agent.plan(
                                            self.project,
                                            self.base,
                                            clip["index"],
                                            story_bible=self.project.get("story_bible"),
                                            prev_clip=prev_clip,
                                        )
                                    else:
                                        coro = agent.plan(self.project, self.base, clip["index"])
                                    if model in vlm_runtime.MODELS:
                                        plan = await self.guarded(coro, wan)
                                    else:
                                        await self.wait_idle(wan)
                                        plan = await coro
                                clip.update(planner_result=plan, status="review", error="")
                                if plan is None or plan["uncertain"]:
                                    self.save()
                                    raise NeedsReview(f"第 {clip['index'] + 1} 段需要确认。")
                                if plan.get("seconds"):
                                    clip["seconds"] = int(plan["seconds"])
                                    clip["actual_seconds"] = engine.video_frames(clip["seconds"]) / 24.0
                                clip.update(plan=plan, route=plan["route"], status="planned")
                                self.save()
                                missing.pop(0)
                        finally:
                            self._active_vlm = None
            except InterruptedError:
                await self.wait_idle(wan)

    async def write_all_native(self, wan, clips):
        self._invalidate_bad_wangp_writers(clips)
        pending = [clip for clip in clips if not clip.get("writer") and (clip.get("refresh") or not clip.get("file"))]
        if not pending:
            return
        vlm_model = _native_vlm_model(self.project)
        await self.wait_idle(wan)
        await self._prepare_vram_for_vlm(wan, vlm_model)
        vlm = vlm_runtime.VLMRuntime(vlm_model)
        self._active_vlm = vlm
        try:
            self.phase("writing", f"正在加载本机高速 Writer ({vlm_runtime.MODELS[vlm_model]['label']})")
            await self.guarded(vlm.start(), wan)
            for self.clip in pending:
                clip = self.clip
                self.check_pause()
                prev_summary = ""
                if clip["index"] > 0:
                    prev_c = self.project["clips"][clip["index"] - 1]
                    if prev_c.get("plan"):
                        prev_summary = prev_c["plan"].get("base_prompt", "")
                self.phase("writing", f"第 {clip['index'] + 1} 段正在由本机原生高速 Writer 改写")
                async with telemetry.stage(self.db, self.project, "writer", clip):
                    rewritten = await self.guarded(
                        native_writer.write_clip(vlm, self.project, clip, self.base, prev_summary=prev_summary),
                        wan,
                    )
                clip.update(prompt=rewritten["prompt"], writer=rewritten, status="ready", error="")
                clip.pop("refresh", None)
                self.save()
        finally:
            self._active_vlm = None
            await vlm.close()

    async def write_all(self, wan, clips):
        self._invalidate_bad_wangp_writers(clips)
        pending = [clip for clip in clips if not clip.get("writer") and (clip.get("refresh") or not clip.get("file"))]
        if not pending:
            return
        await tela_engine.free_vram(hard=True)
        backend = await writer.Writer(wan.http).configure()
        for self.clip in pending:
            clip = self.clip
            await self.wait_idle(wan)
            self.phase("writing", f"第 {clip['index'] + 1} 段正在由 WanGP Writer 改写")
            base_prompt = clip["plan"]["base_prompt"]
            settings = planner.settings(self.project, clip, base_prompt, clip["seed"], writer=True)
            async with telemetry.stage(self.db, self.project, "writer", clip):
                async with asyncio.timeout(360):
                    rewritten = await backend.write(settings, self.project, self.base)
                clip.update(prompt=rewritten["prompt"], writer=rewritten, status="ready", error="")
                clip.pop("refresh", None)
                self.save()

    async def upload(self, wan):
        needed = set()
        for clip in self.project["clips"]:
            plan = clip.get("plan")
            if plan:
                needed.update(i for i in (plan["start"], plan["end"], *plan["refs"]) if i is not None)
        if self.project.get("planner_model") == "4b":
            needed.update(range(len(self.project["images"])))
        for i in sorted(needed):
            self.check_pause()
            asset = self.project["images"][i]
            if not asset.get("media_id"):
                asset["media_id"] = await wan.upload(self.base / asset["thumbnail"],
                                                     f"{self.project['id'][:8]}-{asset['thumbnail']}")
                self.save()

    async def render_take(self, wan, clip, take):
        settings = take["settings"]
        if not take.get("job_id"):
            checked = await wan.call("wangp_validate", settings=settings)
            if not checked.get("valid"):
                take["status"] = "error"
                take["terminal"] = True
                raise RuntimeError("WanGP 预检失败：" + str(checked.get("diagnostics") or checked.get("errors"))[:1300])
            take["status"] = "submitting"
            self.save()
            accepted = await wan.call("wangp_generate", settings=settings, wait=False, request_id=take["request_id"])
            take["job_id"] = accepted["job_id"]
            self.save()

        clock = time.monotonic()
        phase_start = clock
        last_phase = None
        while not take.get("media_id"):
            if self.is_stop_requested():
                raise StopRequested()
            try:
                job = await wan.action("wangp_session", "get_job", job_id=take["job_id"], wait_s=5, event_limit=8)
            except RuntimeError as failure:
                if "Unknown WanGP job_id" not in str(failure):
                    raise
                if await self.busy(wan):
                    raise RuntimeError("WanGP 正在执行任务，等待原任务记录恢复后再重试。") from failure
                if take.get("reconciled"):
                    raise RuntimeError("WanGP 查不到旧任务。已保留原请求 ID 供核对。") from failure
                take["reconciled"] = True
                recovered = await wan.call("wangp_generate", settings=settings, wait=False, request_id=take["request_id"])
                take["job_id"] = recovered["job_id"]
                self.save()
                continue
            status = job.get("status")
            progress = job.get("progress") or {}
            phase = progress.get("phase") or (status if status == "queued" else None)
            if phase != last_phase:
                if last_phase:
                    parts = take.setdefault("observed_phase_seconds", {})
                    parts[last_phase] = round(parts.get(last_phase, 0) + time.monotonic() - phase_start, 3)
                last_phase, phase_start = phase, time.monotonic()
            current, total = progress.get("current_step"), progress.get("total_steps")
            clip["progress"] = f"{current}/{total}" if total and current is not None else (phase or "")
            take["status"] = "rendering"
            if status in {"done", "completed"}:
                if last_phase:
                    parts = take.setdefault("observed_phase_seconds", {})
                    parts[last_phase] = round(parts.get(last_phase, 0) + time.monotonic() - phase_start, 3)
                result = job.get("result") or {}
                videos = [media for media in result.get("gallery_items", job.get("gallery_items", []))
                          if media.get("media_type") == "video" and media.get("role") != "intermediate"]
                if len(videos) != 1:
                    raise RuntimeError(f"WanGP 单段返回了 {len(videos)} 个可用视频。")
                take["media_id"] = videos[0]["media_id"]
            elif status in {"error", "failed", "interrupted", "cancelled", "unknown_after_restart"}:
                take["terminal"] = True
                result = job.get("result") or {}
                detail = result.get("error") or result.get("errors") or job.get("error") or result
                raise RuntimeError(f"WanGP 任务 {status}，{str(detail)[:1300]}")
            self.save()
            if not take.get("media_id"):
                await asyncio.sleep(1)

        target = self.base / f"segment-{clip['index'] + 1:03}-{take['id'][:12]}.mp4"
        if not target.exists():
            await wan.download(take["media_id"], target)
        info = await engine.probe(target)
        expected = engine.clip_actual_seconds(self.project, clip)
        if abs(info["duration"] - expected) > 0.35:
            take["terminal"] = True
            raise RuntimeError(f"WanGP 分段时长异常，实际 {info['duration']:.2f} 秒（期望约 {expected:.2f} 秒）。")
        sound = self.project.get("sound_enabled")
        if sound is False and info["audio"]:
            await engine.remove_audio(target)
            info = await engine.probe(target)
        take.update(file=target.name, info=info, status="done", terminal=True)
        clip.pop("pending_take", None)
        if not clip.get("selected_take") and not take["reroll"]:
            select_take(clip, take)
        clip.update(status="done", progress="", error="")
        self.save()

    async def render_take_tela(self, wan, clip, take, *, chained_frame=None):
        await self.wait_idle(wan)
        if wan is not None and not self._unloaded_wangp_for_tela:
            self.phase("rendering", "正在释放 WanGP 闲置模型以启动 TELA")
            try:
                async with telemetry.stage(self.db, self.project, "unload_idle"):
                    w = await writer.Writer(wan.http).configure()
                    if hasattr(w, "release_idle_models"):
                        await w.release_idle_models()
            except Exception:
                pass
            self._unloaded_wangp_for_tela = True
            self.phase("rendering", f"第 {clip['index'] + 1} 段正在由 TELA 生成")

        self._used_tela = True
        if self.project.get("project_type") == "agent":
            start_override, resolved_ref_vids = await self._resolve_agent_video_inputs(clip)
            payload = await asyncio.to_thread(
                tela_engine.build_agent_payload,
                self.project,
                clip,
                self.base,
                take["prompt"],
                take["seed"],
                chained_first_frame=chained_frame,
                start_frame_override=start_override,
                resolved_ref_videos=resolved_ref_vids,
            )
        else:
            payload = await asyncio.to_thread(
                tela_engine.build_payload,
                self.project,
                clip,
                self.base,
                take["prompt"],
                take["seed"],
            )
        phase_start = time.monotonic()
        last_phase = None
        async with tela_engine.TelaClient() as client:
            if not take.get("job_id"):
                take["status"] = "submitting"
                self.save()
                take["job_id"] = await client.submit(payload)
                self.save()
            job_id = take["job_id"]
            self._active_tela_job_id = job_id
            cancelled_job = False
            try:
                while True:
                    if self.is_stop_requested():
                        raise StopRequested()
                    job = await client.poll(job_id)
                    status = job.get("status")
                    phase = status
                    if phase != last_phase:
                        if last_phase:
                            parts = take.setdefault("observed_phase_seconds", {})
                            parts[last_phase] = round(parts.get(last_phase, 0) + time.monotonic() - phase_start, 3)
                        last_phase, phase_start = phase, time.monotonic()
                    pct = job.get("progress")
                    clip["progress"] = f"TELA {pct}%" if pct is not None else f"TELA {status or ''}"
                    take["status"] = "rendering"
                    if status == "completed":
                        if last_phase:
                            parts = take.setdefault("observed_phase_seconds", {})
                            parts[last_phase] = round(parts.get(last_phase, 0) + time.monotonic() - phase_start, 3)
                        break
                    if status in {"failed", "error", "cancelled"}:
                        take["terminal"] = True
                        err = job.get("error") or {}
                        detail = err.get("message") if isinstance(err, dict) else str(err)
                        raise RuntimeError(f"TELA 任务失败：{str(detail or status)[:1300]}")
                    self.save()
                    await asyncio.sleep(0.8)

                target = self.base / f"segment-{clip['index'] + 1:03}-{take['id'][:12]}.mp4"
                if not target.exists():
                    await client.download(job_id, target)
            except (StopRequested, asyncio.CancelledError):
                cancelled_job = True
                await asyncio.shield(client.cancel(job_id))
                take.update(status="cancelled", terminal=True)
                clip.pop("pending_take", None)
                _restore_clip_idle_status(clip)
                self.save()
                raise
            finally:
                self._active_tela_job_id = None
                if not cancelled_job:
                    await client.delete(job_id)

        info = await engine.probe(target)
        expected = engine.clip_actual_seconds(self.project, clip)
        if abs(info["duration"] - expected) > 0.35:
            take["terminal"] = True
            raise RuntimeError(f"TELA 分段时长异常，实际 {info['duration']:.2f} 秒（期望约 {expected:.2f} 秒）。")
        sound = self.project.get("sound_enabled")
        if sound is False and info["audio"]:
            await engine.remove_audio(target)
            info = await engine.probe(target)
        take.update(file=target.name, info=info, status="done", terminal=True)
        clip.pop("pending_take", None)
        if not clip.get("selected_take") and not take["reroll"]:
            select_take(clip, take)
        clip.update(status="done", progress="", error="")
        self.save()

    async def render_clip(self, wan, clip, *, reroll=False, backend=None, chained_frame=None):
        self.clip = clip
        take = get_take(clip, clip.get("pending_take"))
        if not take or take.get("terminal"):
            await self.wait_idle(wan)
            take = create_take(clip, self.project, reroll=reroll, backend=backend)
            self.save()
        elif not take.get("job_id") and take["status"] == "ready":
            await self.wait_idle(wan)
        engine_name = take.get("backend") or backend or self.project.get("video_backend", "wangp")
        engine_label = "TELA" if engine_name == "tela" else "WanGP"
        self.phase("rendering", f"第 {clip['index'] + 1} 段正在由 {engine_label} 生成")
        clip.update(status="rendering", error="")
        self.save()
        try:
            async with telemetry.stage(self.db, self.project, "render", clip, take):
                if engine_name == "tela":
                    await self.render_take_tela(wan, clip, take, chained_frame=chained_frame)
                else:
                    await self.render_take(wan, clip, take)
        except (StopRequested, asyncio.CancelledError):
            take.update(status="cancelled", terminal=True)
            clip.pop("pending_take", None)
            _restore_clip_idle_status(clip)
            self.save()
            raise
        except Exception as error:
            take.update(status="error", error=str(error)[:1800])
            self.save()
            raise

    def _can_write_agent_clip_now(self, clip: dict) -> bool:
        if clip.get("continuity") != "chain_prev_last_frame" or clip.get("index", 0) == 0:
            return True
        prev_c = self.project["clips"][clip["index"] - 1]
        return bool(prev_c.get("file") and (self.base / prev_c["file"]).is_file()) and not clip.get("chain_stale")

    def _needs_agent_writer(self, clip: dict) -> bool:
        writer_meta = clip.get("writer")
        if not writer_meta or not clip.get("prompt") or clip.get("refresh"):
            return True
        if isinstance(writer_meta, dict) and writer_meta.get("chained_unseen"):
            return True
        if clip.get("continuity") == "chain_prev_last_frame" and clip.get("chain_stale"):
            return True
        return False

    async def _resolve_agent_video_inputs(self, clip: dict) -> tuple[Path | None, list[Path] | None]:
        assets_by_id = {a["id"]: a for a in (self.project.get("assets") or [])}
        start_override: Path | None = None
        mutated = False
        if clip.get("continuity") != "chain_prev_last_frame" and clip.get("start_from_video_end"):
            asset = assets_by_id.get(clip["start_from_video_end"])
            if asset and asset.get("kind") == "video":
                had_end = bool(asset.get("end_frame"))
                start_override = await media_assets.ensure_video_end_frame(self.base, asset)
                if not had_end and asset.get("end_frame"):
                    mutated = True
        resolved_ref_vids: list[Path] | None = None
        ref_ids = clip.get("ref_video_assets") or []
        if ref_ids:
            resolved_ref_vids = []
            trim = clip.get("ref_video_trim", "head")
            mute = bool(clip.get("ref_video_mute", False))
            start_sec = clip.get("ref_video_start")
            end_sec = clip.get("ref_video_end")
            for aid in ref_ids:
                asset = assets_by_id.get(aid)
                if asset and asset.get("kind") == "video":
                    resolved_ref_vids.append(
                        await media_assets.ensure_video_ref_variant(
                            self.base,
                            asset,
                            trim=trim,
                            mute=mute,
                            start_sec=start_sec,
                            end_sec=end_sec,
                        )
                    )
        if mutated:
            self.save()
        return start_override, resolved_ref_vids

    async def _write_agent_clips_with_vlm(self, wan, vlm, pending):
        for self.clip in pending:
            clip = self.clip
            self.check_pause()
            idx = clip["index"]
            prev_summary = ""
            chained_path = None
            if idx > 0 and idx - 1 < len(self.project["clips"]):
                prev_c = self.project["clips"][idx - 1]
                prev_summary = prev_c.get("base_prompt", "")
                if clip.get("continuity") == "chain_prev_last_frame" and prev_c.get("file"):
                    prev_video = self.base / prev_c["file"]
                    if prev_video.is_file():
                        chain_dst = self.base / "chains" / f"chain-{idx + 1:03}.png"
                        chained_path = await media_assets.extract_last_frame(prev_video, chain_dst)
                        clip["chained_frame"] = f"chains/{chain_dst.name}"
                        clip["chain_stale"] = False
            start_override, _ = await self._resolve_agent_video_inputs(clip)
            self.phase("writing", f"第 {idx + 1} 镜正在由原生高速 Writer 编译 H3 提示词")
            async with telemetry.stage(self.db, self.project, "writer", clip):
                rewritten = await self.guarded(
                    native_writer.write_agent_clip(
                        vlm,
                        self.project,
                        clip,
                        self.base,
                        chained_first_frame=chained_path,
                        start_frame_override=start_override,
                        prev_summary=prev_summary,
                    ),
                    wan,
                )
            clip.update(prompt=rewritten["prompt"], writer=rewritten, status="ready", error="")
            clip.pop("refresh", None)
            self.save()

    async def _prepare_and_render_agent_clip(self, wan, clip, *, reroll: bool = False):
        was_stale = bool(clip.get("chain_stale"))
        chain_png = await self._resolve_agent_chain(clip)
        writer_meta = clip.get("writer")
        needs_write = (
            not writer_meta
            or not clip.get("prompt")
            or bool(clip.get("refresh"))
            or (chain_png is not None and (bool(isinstance(writer_meta, dict) and writer_meta.get("chained_unseen")) or was_stale))
        )
        if needs_write:
            clip["refresh"] = True
            await self.write_all_agent(wan, [clip], defer_unrendered_chains=False)
        await self.render_clip(wan, clip, reroll=reroll, backend="tela", chained_frame=chain_png)

    def _mark_next_chained_stale(self, clip):
        idx = clip.get("index", -1)
        clips = self.project.get("clips") or []
        if 0 <= idx and idx + 1 < len(clips):
            nxt = clips[idx + 1]
            if nxt.get("continuity") == "chain_prev_last_frame" and nxt.get("file"):
                nxt["chain_stale"] = True
                self.save()

    async def _render_agent_clips_and_assemble(self, wan, clips):
        rendered_any = False
        for clip in clips:
            if not clip.get("file") or clip.get("pending_take") or clip.get("chain_stale"):
                self.check_pause()
                await self._prepare_and_render_agent_clip(wan, clip, reroll=False)
                self._mark_next_chained_stale(clip)
                rendered_any = True
        self.check_pause()
        if rendered_any or not self.project.get("final") or not (self.base / (self.project.get("final_file") or "")).is_file():
            await self.assemble()
        else:
            self.phase("done", "已完成")

    async def run_agent_chat(self, wan):
        user_msg = (self.project.get("pending_chat_message") or "").strip()
        auto_render = bool(
            self.project.get("pending_chat_auto_render", self.project.get("auto_render", True))
        )
        if not user_msg:
            if auto_render and self.project.get("clips"):
                await self.write_all_agent(wan, self.project["clips"], defer_unrendered_chains=True)
                self.check_pause()
                await self._render_agent_clips_and_assemble(wan, self.project["clips"])
            return

        user_mentions = self.project.get("pending_chat_mentions") or []
        vlm_model = _native_vlm_model(self.project)
        await self.wait_idle(wan)
        await self._prepare_vram_for_vlm(wan, vlm_model)
        self.clip = None
        self.phase("planning", f"Agent（{vlm_runtime.MODELS[vlm_model]['label']}）正在构思分镜")
        vlm = vlm_runtime.VLMRuntime(vlm_model)
        self._active_vlm = vlm
        try:
            async with telemetry.stage(self.db, self.project, "agent_chat"):
                await self.guarded(vlm.start(), wan)
                result = await self.guarded(
                    agent_director.direct_turn(
                        vlm,
                        self.project,
                        self.base,
                        user_msg,
                        mentions=user_mentions,
                    ),
                    wan,
                )

            self.project["clips"] = agent_director.merge_agent_clips(
                self.project.get("clips") or [],
                result["shots"],
            )
            self.project["story_bible"] = {
                "title": result["title"],
                "logline": result["logline"],
                "visual_style_bible": result["visual_style_bible"],
                "key_anchor_frames": [],
            }
            if (
                not self.project.get("user_named")
                and planner.is_generic_project_name(self.project.get("name", ""))
                and result.get("title")
            ):
                self.project["name"] = result["title"]
                self.project["auto_titled"] = True
            self.project.setdefault("agent_chat", []).append({
                "role": "assistant",
                "text": result["director_reply"],
                "shot_count": len(self.project["clips"]),
                "at": utc_now(),
            })
            self.project.pop("pending_chat_message", None)
            self.project.pop("pending_chat_mentions", None)
            self.save()

            if auto_render and self.project["clips"]:
                pending = [
                    c for c in self.project["clips"]
                    if self._needs_agent_writer(c) and self._can_write_agent_clip_now(c)
                ]
                if pending:
                    self.check_pause()
                    async with telemetry.stage(self.db, self.project, "planning_batch"):
                        await self._write_agent_clips_with_vlm(wan, vlm, pending)
        finally:
            self._active_vlm = None
            await vlm.close()

        self.project.pop("pending_chat_auto_render", None)
        if auto_render and self.project.get("clips"):
            self.check_pause()
            await self._render_agent_clips_and_assemble(wan, self.project["clips"])
        else:
            self.phase("prompts", "分镜方案已更新，可继续对话微调或点击开始生成全片")

    async def write_all_agent(self, wan, clips, *, defer_unrendered_chains: bool = False):
        pending = [
            c for c in clips
            if self._needs_agent_writer(c)
            and (not defer_unrendered_chains or self._can_write_agent_clip_now(c))
        ]
        if not pending:
            return
        vlm_model = _native_vlm_model(self.project)
        await self.wait_idle(wan)
        await self._prepare_vram_for_vlm(wan, vlm_model)
        vlm = vlm_runtime.VLMRuntime(vlm_model)
        self._active_vlm = vlm
        try:
            self.phase("writing", f"正在加载本机高速 Writer ({vlm_runtime.MODELS[vlm_model]['label']})")
            async with telemetry.stage(self.db, self.project, "planning_batch"):
                await self.guarded(vlm.start(), wan)
                await self._write_agent_clips_with_vlm(wan, vlm, pending)
        finally:
            self._active_vlm = None
            await vlm.close()

    async def _resolve_agent_chain(self, clip):
        if clip.get("continuity") != "chain_prev_last_frame" or clip["index"] == 0:
            return None
        prev_clip = self.project["clips"][clip["index"] - 1]
        if not prev_clip.get("file") or not (self.base / prev_clip["file"]).is_file():
            raise RuntimeError(f"第 {clip['index'] + 1} 镜需要衔接第 {clip['index']} 镜的尾帧，但前序镜头尚未渲染。")
        chain_dst = self.base / "chains" / f"chain-{clip['index'] + 1:03}.png"
        await media_assets.extract_last_frame(self.base / prev_clip["file"], chain_dst)
        clip["chained_frame"] = f"chains/{chain_dst.name}"
        clip["chain_stale"] = False
        self.save()
        return chain_dst

    async def assemble(self):
        if not all(clip.get("file") and (self.base / clip["file"]).is_file() for clip in self.project["clips"]):
            raise RuntimeError("还有分段没有可用的视频。")
        self.clip = None
        self.phase("joining", "正在拼接成片")
        crossfade = float(self.project.get("audio_crossfade", 0.0)) if self.project.get("project_type") == "agent" else 0.0
        async with telemetry.stage(self.db, self.project, "join", gpu=False):
            filename = f"final-{uuid4().hex[:12]}.mp4"
            final = await engine.join(self.project, self.base, output_name=filename, audio_crossfade=crossfade)
            self.project.setdefault("films", []).append(dict(final, file=filename))
            self.project["final"] = final
            self.project["final_file"] = filename
            self.phase("done", "已完成")

    async def run_agent_keyframes(self, wan):
        """Generate opening or ending keyframe still images for one or all missing Agent shots (1 VLM load -> TELA stills)."""
        op = self.project.get("operation") or {}
        slot = "last" if op.get("slot") == "last" else "first"
        prompt_override = (op.get("prompt_override") or "").strip()
        explicit_seed = op.get("seed")
        lock_fl2v = bool(op.get("lock_fl2v", False))
        clips = self.project.get("clips") or []
        if not clips:
            raise RuntimeError("当前没有可生成关键帧的镜头。")

        if self.shot is not None:
            targets = [clips[self.shot]]
        else:
            targets = [
                c for c in clips
                if not c.get("first_frame_asset")
                and not c.get("start_from_video_end")
                and c.get("continuity") != "chain_prev_last_frame"
            ]
        if not targets:
            self.phase("done" if self.project.get("final") else "prompts", "所有独立镜头均已具备首帧定妆图")
            return

        compiled: dict[int, dict[str, Any]] = {}
        # Pass 1: Compile H3-Image keyframe prompts in a single warm VLM load unless user provided an explicit full prompt.
        need_vlm = [c for c in targets if not (prompt_override and len(targets) == 1 and prompt_override.lower().startswith(("the image is", "the target image", "subject")))]
        if need_vlm:
            vlm_model = _native_vlm_model(self.project)
            await self.wait_idle(wan)
            await self._prepare_vram_for_vlm(wan, vlm_model)
            vlm = vlm_runtime.VLMRuntime(vlm_model)
            self._active_vlm = vlm
            try:
                self.phase("writing", f"正在加载 {vlm_runtime.MODELS[vlm_model]['label']} 编写关键帧定妆提示词")
                async with telemetry.stage(self.db, self.project, "keyframe_prompt"):
                    await self.guarded(vlm.start(), wan)
                    for clip in need_vlm:
                        self.check_pause()
                        self.clip = clip
                        idx = clip["index"]
                        slot_cn = "尾帧" if slot == "last" else "首帧"
                        self.phase("writing", f"正在为第 {idx + 1} 镜编写{slot_cn}定妆提示词")
                        res = await self.guarded(
                            native_writer.write_keyframe_image_prompt(
                                vlm,
                                self.project,
                                clip,
                                self.base,
                                slot=slot,
                                custom_instruction=prompt_override if len(targets) == 1 else "",
                            ),
                            wan,
                        )
                        compiled[idx] = res
            finally:
                self._active_vlm = None
                await vlm.close()
        for clip in targets:
            idx = clip["index"]
            if idx not in compiled:
                refs = native_writer.resolve_keyframe_ref_entries(self.project, clip, self.base, slot=slot)
                compiled[idx] = {
                    "prompt": prompt_override,
                    "ref_paths": [str(p) for p, _ in refs],
                    "slot": slot,
                    "writer_engine": "manual",
                }

        # Pass 2: Render keyframe stills via TELA (/v1/images/edits or /v1/images/generations)
        await self.wait_idle(wan)
        if wan is not None and not self._unloaded_wangp_for_tela:
            try:
                async with telemetry.stage(self.db, self.project, "unload_idle"):
                    w = await writer.Writer(wan.http).configure()
                    if hasattr(w, "release_idle_models"):
                        await w.release_idle_models()
            except Exception:
                pass
            self._unloaded_wangp_for_tela = True

        self._used_tela = True
        canvas = tuple(self.project["canvas"])
        slot_cn = "尾帧" if slot == "last" else "首帧"
        async with tela_engine.TelaClient() as client:
            for clip in targets:
                self.check_pause()
                self.clip = clip
                idx = clip["index"]
                info = compiled[idx]
                seed = int(explicit_seed) if (explicit_seed is not None and len(targets) == 1) else random.randrange(1 << 31)
                ref_paths = [Path(p) for p in (info.get("ref_paths") or []) if Path(p).is_file()]
                payload, endpoint, gen_meta = await asyncio.to_thread(
                    tela_engine.build_keyframe_image_payload,
                    self.project,
                    info["prompt"],
                    seed,
                    ref_paths=ref_paths,
                )
                engine_cn = "H3-Image" if gen_meta.get("engine") == "h3_image" else "Ref2VA单帧"
                self.phase("rendering", f"第 {idx + 1} 镜正在由 {engine_cn} 生成{slot_cn}定妆图")
                clip.update(status="rendering", progress=f"{engine_cn} {slot_cn}", error="")
                self.save()

                tmp_png = self.base / f".kf-{idx + 1:03}-{slot}-{uuid4().hex[:8]}.png"
                try:
                    async with telemetry.stage(self.db, self.project, "keyframe_render", clip):
                        await client.generate_image(endpoint, payload, tmp_png, fit_canvas=canvas)
                    display_name = f"镜头{idx + 1}_{slot_cn}_{seed % 10000:04d}.png"
                    asset = await media_assets.register_generated_image_asset(
                        self.project,
                        self.base,
                        tmp_png,
                        display_name=display_name,
                        note=f"第 {idx + 1} 镜 AI 定妆{slot_cn}（{engine_cn}）",
                        slot=slot,
                        shot_uid=clip.get("shot_uid", ""),
                        meta=dict(gen_meta, prompt=info["prompt"]),
                    )
                finally:
                    tmp_png.unlink(missing_ok=True)

                kfc = clip.setdefault("keyframe_candidates", {})
                slot_list = kfc.setdefault(slot, [])
                slot_list.append({
                    "asset_id": asset["id"],
                    "file": asset["file"],
                    "thumbnail": asset["thumbnail"],
                    "seed": seed,
                    "engine": gen_meta.get("engine", ""),
                    "prompt": info["prompt"],
                    "at": utc_now(),
                })

                if slot == "last":
                    clip["last_frame_asset"] = asset["id"]
                else:
                    clip["first_frame_asset"] = asset["id"]
                    clip["start_from_video_end"] = None
                    if clip.get("continuity") == "chain_prev_last_frame":
                        clip["continuity"] = "independent"

                # Smart FL2V lock when user requested pure FL2V or completed a first+last keyframe sandwich.
                has_both_ends = bool(clip.get("first_frame_asset") and clip.get("last_frame_asset"))
                no_va_refs = not (clip.get("ref_video_assets") or clip.get("ref_audio_assets"))
                if no_va_refs and (lock_fl2v or (slot == "last" and has_both_ends)):
                    clip["ref_image_assets"] = []
                    clip["mode"] = "fl2v"
                    clip["route"] = "fl2v"
                elif clip.get("ref_video_assets"):
                    clip["mode"] = clip["route"] = "ref2v_video"
                elif clip.get("ref_image_assets") or clip.get("ref_audio_assets"):
                    clip["mode"] = clip["route"] = "ref2v_image"
                else:
                    clip["mode"] = clip["route"] = "fl2v"

                # Invalidate old video prompt so video Writer sees the newly anchored keyframe.
                clip.update(
                    writer=None,
                    prompt="",
                    refresh=True,
                    status="done" if clip.get("file") else "planned",
                    progress="",
                    error="",
                )
                self.save()

        self.clip = None
        self.phase(
            "done" if self.project.get("final") else "prompts",
            f"已完成 {len(targets)} 个镜头的{slot_cn}定妆图，可预览抽卡或直接开始生成视频",
        )

    async def run(self):
        started = time.monotonic()
        try:
            async with telemetry.stage(self.db, self.project, "operation", gpu=False):
                if self.mode == "join":
                    await self.assemble()
                    return
                if self.project.get("project_type") == "agent":
                    async with _optional_wangp() as wan:
                        if self.mode == "agent_chat":
                            await self.run_agent_chat(wan)
                            return
                        if self.mode == "agent_keyframe":
                            await self.run_agent_keyframes(wan)
                            return
                        clips = self.project["clips"] if self.shot is None else [self.project["clips"][self.shot]]
                        if self.mode in {"agent_render", "agent_reroll_all", "render", "prompts", "rewrite"}:
                            defer_chains = self.mode in {"agent_render", "agent_reroll_all", "render"}
                            await self.write_all_agent(wan, clips, defer_unrendered_chains=defer_chains)
                        self.check_pause()
                        if self.mode == "agent_reroll_all":
                            for clip in clips:
                                if clip.get("reroll_queued") or not clip.get("file") or clip.get("pending_take") or clip.get("chain_stale"):
                                    self.check_pause()
                                    before_cnt = len(clip.get("takes") or [])
                                    await self._prepare_and_render_agent_clip(wan, clip, reroll=True)
                                    takes = clip.get("takes") or []
                                    if len(takes) > before_cnt and takes[-1].get("status") == "done" and takes[-1].get("file"):
                                        select_take(clip, takes[-1])
                                    clip.pop("reroll_queued", None)
                                    self.save()
                            self.check_pause()
                            await self.assemble()
                        elif self.mode in {"agent_render", "render"}:
                            for clip in clips:
                                if not clip.get("file") or clip.get("pending_take") or clip.get("chain_stale"):
                                    self.check_pause()
                                    await self._prepare_and_render_agent_clip(wan, clip, reroll=False)
                                    self._mark_next_chained_stale(clip)
                            self.check_pause()
                            await self.assemble()
                        elif self.mode == "reroll":
                            clip = clips[0]
                            await self._prepare_and_render_agent_clip(wan, clip, reroll=True)
                            self.phase("done" if self.project.get("final") else "prompts", "新候选已生成，可以预览和采用")
                        else:
                            self.phase("done" if self.project.get("final") else "prompts", "已生成新提示词")
                    return
                clips = self.project["clips"] if self.shot is None else [self.project["clips"][self.shot]]
                require_wangp = self._needs_wangp(clips)
                conn_cm = engine.connect() if require_wangp else _optional_wangp()
                async with conn_cm as wan:
                    if wan is not None and require_wangp:
                        wan.context = await wan.workspace(self.project)
                        if wan.context != self.project.get("agent_context"):
                            for asset in self.project["images"]:
                                asset.pop("media_id", None)
                            self.project["agent_context"] = wan.context
                            self.save()
                        if self.project.get("planner_model") == "4b":
                            await self.upload(wan)
                    if self.mode in {"render", "prompts", "replan", "rewrite"}:
                        await self._plan_and_write_unified(wan, clips)
                    self.check_pause()
                    if self.mode == "render":
                        if any(not clip.get("file") and not clip.get("writer") for clip in self.project["clips"]):
                            raise RuntimeError("仍有分镜缺少最终提示词。")
                        needs_wangp_upload = any(
                            ((get_take(clip, clip.get("pending_take")) or {}).get("backend")
                             or self.project.get("video_backend", "wangp")) != "tela"
                            for clip in clips
                            if not clip.get("file") or clip.get("pending_take")
                        )
                        if needs_wangp_upload:
                            if wan is None:
                                raise RuntimeError(engine.GPU_ERROR)
                            await self.upload(wan)
                        for clip in clips:
                            if not clip.get("file") or clip.get("pending_take"):
                                self.check_pause()
                                await self.render_clip(wan, clip)
                        self.check_pause()
                        await self.assemble()
                    elif self.mode == "reroll":
                        reroll_backend = self.backend or self.project.get("video_backend", "wangp")
                        if reroll_backend != "tela":
                            if wan is None:
                                raise RuntimeError(engine.GPU_ERROR)
                            await self.upload(wan)
                        await self.render_clip(wan, clips[0], reroll=True, backend=reroll_backend)
                        self.phase("done" if self.project.get("final") else "prompts", "新候选已生成，可以预览和采用")
                    else:
                        self.phase("done" if self.project.get("final") else "prompts",
                                   {"prompts": "提示词已生成", "replan": "分镜已重新规划",
                                    "rewrite": "已生成新提示词"}[self.mode])
        except PauseRequested:
            self.phase("paused", "已暂停")
        except (StopRequested, asyncio.CancelledError) as exc:
            user_stop = isinstance(exc, StopRequested) or self.is_stop_requested()
            if self._active_vlm is not None:
                self._active_vlm.force_kill_sync()
            if self._active_tela_job_id:
                await asyncio.shield(tela_engine.cancel_job(self._active_tela_job_id))
                self._active_tela_job_id = None
            if self.clip is not None:
                _restore_clip_idle_status(self.clip)
            if user_stop:
                self.project.update(status="stopped", phase="已手动停止", pause=False, stop_requested=False)
                self._stop_flag = False
                if self.db is not None and self.db.get(self.project["id"]) is not None:
                    self.db.save(self.project)
                return
            raise
        except NeedsReview as error:
            self.project["error"] = str(error)
            self.phase("review", "等待分镜确认")
        except Exception as error:
            self.project["connection_interrupted"] = disconnected(error)
            message = engine.explain(error)
            if self.clip is not None:
                self.clip.update(status="error", error=message, progress="")
            self.project["error"] = message
            self.phase("error", "可重试")
        finally:
            if self._used_tela:
                try:
                    await asyncio.shield(tela_engine.free_vram(hard=True))
                except BaseException:
                    pass
            elapsed = round(time.monotonic() - started, 3)
            self.project["elapsed_seconds"] = round(self.project.get("elapsed_seconds", 0) + elapsed, 3)
            self.project["last_operation_seconds"] = elapsed
            if self.db is not None and self.db.get(self.project["id"]) is not None:
                self.save()


def select_take(clip, take):
    clip.update(selected_take=take["id"], file=take["file"], info=take.get("info"),
                status="done", error="", progress="")

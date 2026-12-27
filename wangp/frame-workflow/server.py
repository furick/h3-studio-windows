from __future__ import annotations

import asyncio
import copy
import os
import random
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

import agent_director
import engine
import media_assets
import planner
import tela_engine
import vlm_runtime
import writer
from history import History, utc_now
from workflow import Workflow, get_take, select_take

HOME = engine.HOME
RUNS = HOME / "projects"
UI = HOME / "ui"
MAX_IMAGES = 100
MAX_AGENT_UPLOAD_BATCH = 100
MAX_AGENT_ASSETS = 100
MAX_BYTES = 32 * 1024 * 1024
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
IMPORT_STATES = {"preparing", "uploading", "importing"}


@asynccontextmanager
async def lifespan(_):
    global history, worker, active_id, active_workflow, active_task
    RUNS.mkdir(parents=True, exist_ok=True)
    history = History(RUNS.parent / "workbench.sqlite3" if RUNS == HOME / "projects" else RUNS / "workbench.sqlite3", RUNS)
    history.initialize()
    ACTIVE_STATES = {"planning", "writing", "rendering", "joining", "waiting"}
    for project in history.projects_list():
        if project.get("import_pending") and project["status"] in IMPORT_STATES:
            project.update(status="error", phase="素材导入中断", error="上次图片导入未完成，请重新上传素材。")
            history.save(project)
        elif project["status"] in ACTIVE_STATES:
            for clip in project.get("clips") or []:
                if clip.get("status") in {"planning", "writing", "rendering"}:
                    clip["status"] = (
                        "done"
                        if clip.get("file")
                        else ("ready" if clip.get("writer") else ("planned" if clip.get("plan") else "pending"))
                    )
                    clip["progress"] = ""
            project.update(
                status="paused",
                phase="上次工作台重启中断，已保留已完成分段与提示词，可点击继续生成",
                pause=False,
                stop_requested=False,
            )
            history.save(project)
    if any(project["status"] == "queued" for project in history.projects_list()):
        worker = asyncio.create_task(dispatch())
    yield
    if active_workflow is not None:
        stop_fn = getattr(active_workflow, "request_stop", None)
        if callable(stop_fn):
            stop_fn()
    if worker and not worker.done():
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    worker, active_id, active_workflow, active_task = None, None, None, None


app = FastAPI(title="WanGP 分镜工作台", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory=UI), name="static")
worker: asyncio.Task | None = None
active_id: str | None = None
active_workflow: Workflow | None = None
active_task: asyncio.Task | None = None


@app.middleware("http")
async def keep_mutations_local(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("x-frame-workflow") != "1" or request.headers.get("origin") not in (
            None, "http://127.0.0.1:7862", "http://localhost:7862"
        ):
            return JSONResponse({"detail": "请从本机工作流页面提交。"}, status_code=403)
    result = await call_next(request)
    result.headers["X-Content-Type-Options"] = "nosniff"
    result.headers["Cache-Control"] = "no-store"
    return result


def folder(project_id: str) -> Path:
    try:
        return RUNS / UUID(project_id).hex
    except ValueError as error:
        raise HTTPException(404, "项目不存在。") from error


def load(project_id: str) -> dict:
    project = history.get(folder(project_id).name)
    if project is None:
        raise HTTPException(404, "项目不存在。")
    return project


def public(project: dict, *, timeline=False) -> dict:
    data = {key: value for key, value in project.items() if key not in ("agent_context", "workspace_name")}
    if active_id != project["id"] and data["status"] in {"planning", "writing", "rendering", "joining", "waiting"}:
        data.update(status="paused", phase="可恢复")
    if timeline:
        data["timeline"] = history.timeline(project["id"])
    return data


async def dispatch():
    global active_id, active_workflow, active_task
    while True:
        queue = [project for project in history.projects_list() if project["status"] == "queued"]
        if not queue:
            break
        project = min(queue, key=lambda item: item["requested_at"])
        active_id = project["id"]
        actions = project.get("operation", {})
        try:
            for recovery in range(3):
                project["connection_interrupted"] = False
                wf = Workflow(
                    history,
                    project,
                    folder(active_id),
                    actions.get("mode", "render"),
                    actions.get("shot"),
                    actions.get("backend"),
                )
                active_workflow = wf
                active_task = asyncio.create_task(wf.run())
                try:
                    await active_task
                except asyncio.CancelledError:
                    is_stopped = getattr(wf, "is_stop_requested", lambda: False)()
                    saved = history.get(active_id)
                    if is_stopped or (saved is None) or saved.get("stop_requested"):
                        break
                    raise
                finally:
                    active_workflow = None
                    active_task = None
                saved = history.get(active_id)
                if saved is None or saved.get("status") == "stopped" or saved.get("stop_requested"):
                    break
                if not project.get("connection_interrupted") or project.get("pause") or recovery == 2:
                    break
                project.update(status="waiting", phase="WanGP 连接中断，正在恢复原请求")
                history.save(project)
                await asyncio.sleep(4 * (recovery + 1))
                project = history.get(active_id)
                if project is None or project.get("stop_requested"):
                    break
                if project.get("pause"):
                    project.update(status="paused", phase="已暂停")
                    history.save(project)
                    break
        finally:
            active_workflow = None
            active_task = None
            active_id = None


def schedule(project, mode, shot=None, backend=None, extra=None):
    global worker
    if project.get("import_pending"):
        raise HTTPException(409, "图片尚未导入完成，完成后会自动排队。")
    operation = {"mode": mode, "shot": shot}
    if backend is not None:
        operation["backend"] = backend
    if isinstance(extra, dict):
        operation.update(extra)
    project.update(
        status="queued",
        phase="排队中，等待本机任务顺序执行",
        error="",
        pause=False,
        stop_requested=False,
        requested_at=utc_now(),
        operation=operation,
    )
    history.save(project)
    if not worker or worker.done():
        worker = asyncio.create_task(dispatch())
    return public(project)


class RunOptions(BaseModel):
    mode: Literal["prompts", "render"] = "render"


class ShotAction(BaseModel):
    action: Literal["reroll", "rewrite", "replan", "adopt"]
    take: str | None = None
    backend: Literal["wangp", "tela"] | None = None


class ModelChoice(BaseModel):
    model: Literal["27b", "9b", "4b"]


class ProjectPatch(BaseModel):
    name: str | None = None
    style: str | None = None
    writer_mode: Literal["native", "wangp"] | None = None
    duration_mode: Literal["auto", "fixed"] | None = None
    video_backend: Literal["wangp", "tela"] | None = None
    tela_spark: bool | None = None
    tela_ref2v_hq: bool | None = None
    tela_ref2v_profile: Literal["fast", "balanced", "pika", "hq"] | None = None
    director_preset: Literal["general", "combat", "closeup"] | None = None
    resolution: str | None = None
    sound_enabled: bool | None = None
    audio_crossfade: float | None = None
    target_duration: int | None = None
    auto_render: bool | None = None


class ImportOptions(BaseModel):
    name: str = "图片项目"
    style: str = ""
    seconds: int = 5
    resolution: str
    sound_enabled: bool = True
    mode: Literal["render", "prompts"] = "render"
    planner_model: Literal["27b", "9b", "4b"] = "27b"
    writer_mode: Literal["native", "wangp"] = "native"
    duration_mode: Literal["auto", "fixed"] = "auto"
    video_backend: Literal["wangp", "tela"] = "wangp"
    tela_spark: bool = False
    tela_ref2v_hq: bool = False
    user_named: bool | None = None
    image_count: int


class AgentCreateOptions(BaseModel):
    name: str = "Agent 项目"
    style: str = ""
    resolution: str = "832x480"
    sound_enabled: bool = True
    planner_model: Literal["27b", "9b"] = "27b"
    tela_spark: bool = True
    tela_ref2v_hq: bool = False
    tela_ref2v_profile: Literal["fast", "balanced", "pika", "hq"] | None = None
    director_preset: Literal["general", "combat", "closeup"] = "general"
    audio_crossfade: float = 0.25
    target_duration: int = 0
    auto_render: bool = True
    user_named: bool | None = None


class AgentKeyframeRequest(BaseModel):
    slot: Literal["first", "last"] = "first"
    prompt_override: str = ""
    seed: int | None = None
    lock_fl2v: bool = False


class AgentKeyframeAdoptRequest(BaseModel):
    slot: Literal["first", "last"] = "first"
    asset_id: str
    lock_fl2v: bool | None = None


class AssetPatch(BaseModel):
    note: str = ""


class MentionRef(BaseModel):
    asset_id: str
    display_name: str = ""
    kind: Literal["image", "video", "audio"] = "image"


class AgentChatRequest(BaseModel):
    message: str
    mentions: list[MentionRef] = Field(default_factory=list)
    auto_render: bool | None = None
    replace_from_turn: int | None = None
    resolution: str | None = None
    sound_enabled: bool | None = None


class AgentRerollAllRequest(BaseModel):
    rewrite_prompts: bool = False


class AgentCloneRequest(BaseModel):
    mode: Literal["edit", "reroll"] = "edit"
    from_turn: int | None = None


class AgentShotsRequest(BaseModel):
    shots: list[dict]


@app.get("/api/capabilities")
async def capabilities():
    return {
        "reserved_imports": True,
        "tela_backend": True,
        "native_writer": True,
        "stop_and_delete": True,
        "variable_duration": True,
        "agent_mode": True,
        "keyframe_stills": True,
        "director_presets": list(agent_director.DIRECTOR_PRESETS.keys()),
        "tela_capabilities": tela_engine.discover_capabilities(),
    }


@app.post("/api/projects/reserve", status_code=201)
async def reserve_project(options: ImportOptions):
    if not 2 <= options.image_count <= MAX_IMAGES or not 3 <= options.seconds <= 10:
        raise HTTPException(400, "需要 2–100 张图，每段目标时长为 3–10 秒。")
    if len(options.name) > 100 or len(options.style) > 2000:
        raise HTTPException(400, "项目名或风格说明太长。")
    if options.resolution not in engine.PRESET_TIERS:
        raise HTTPException(400, "请选择 WanGP H3 支持的分辨率和画幅。")
    key = uuid4().hex
    canvas = list(map(int, options.resolution.split("x")))
    clean_name = options.name.strip() or "图片项目"
    user_named = (
        bool(options.user_named)
        if options.user_named is not None
        else (not planner.is_generic_project_name(clean_name))
    )
    project = {
        "id": key, "name": clean_name, "user_named": user_named, "style": options.style.strip(),
        "seconds": options.seconds, "actual_seconds": engine.video_frames(options.seconds) / 24,
        "duration_mode": options.duration_mode,
        "canvas": canvas, "orientation": "landscape" if canvas[0] >= canvas[1] else "portrait",
        "planner_model": options.planner_model, "writer_mode": options.writer_mode,
        "sound_enabled": options.sound_enabled,
        "video_backend": options.video_backend, "tela_spark": options.tela_spark,
        "tela_ref2v_hq": options.tela_ref2v_hq,
        "workspace_name": f"H3 Frames {key[:12]}", "images": [], "clips": [],
        "pause": False, "stop_requested": False, "status": "preparing",
        "phase": f"准备上传 {options.image_count} 张图片", "error": "",
        "import_pending": True, "import_mode": options.mode, "expected_images": options.image_count,
        "import_progress": {"processed": 0, "total": options.image_count},
    }
    folder(key).mkdir(parents=True)
    history.save(project)
    return public(project)


@app.post("/api/projects/{project_id}/uploading")
async def start_upload(project_id: str):
    project = load(project_id)
    if not project.get("import_pending") or project["status"] not in {"preparing", "error"}:
        raise HTTPException(409, "该项目已在导入或已经导入完成，请勿重复上传。")
    project.update(status="uploading", phase=f"正在上传 {project['expected_images']} 张图片", error="",
                   images=[], import_progress={"processed": 0, "total": project["expected_images"]})
    history.save(project)
    return public(project)


@app.get("/")
def index():
    return FileResponse(UI / "index.html")


@app.get("/api/video-options")
def video_options():
    return FileResponse(engine.PRESETS_PATH, media_type="application/json")


@app.get("/api/projects")
async def projects():
    return [
        {key: public(project).get(key) for key in ("id", "name", "updated", "status", "requested_at", "project_type")}
        for project in history.projects_list()
    ]


@app.get("/api/health")
async def health():
    vlm_models = vlm_runtime.available_models()
    tela_state = await tela_engine.health()
    standalone_ready = bool(tela_state["ready"] and (vlm_models["27b_ready"] or vlm_models["9b_ready"]))
    base_info = {
        "vlm_models": vlm_models,
        "planner_27b_ready": vlm_models["27b_ready"],
        "planner_9b_ready": vlm_models["9b_ready"],
        "active": active_id,
        "tela_ready": tela_state["ready"],
        "tela_version": tela_state["version"],
        "tela_message": tela_state["message"],
        "tela_capabilities": tela_state.get("capabilities") or tela_engine.discover_capabilities(),
        "standalone_ready": standalone_ready,
    }
    try:
        writer.verify_local_writer()
        async with asyncio.timeout(5):
            async with engine.connect() as wan:
                available = {tool.name for tool in (await wan.session.list_tools()).tools}
                if not {"wangp_workspace", "wangp_generate", "wangp_session", "wangp_validate"} <= available:
                    raise RuntimeError("WanGP MCP v2.1 接口不完整。")
        return {"ready": True, "wangp_ready": True, **base_info}
    except Exception as failure:
        return {"ready": False, "wangp_ready": False, "message": engine.explain(failure), **base_info}


def natural(name):
    return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"(\d+)", name)]


def mutable(project):
    if project.get("import_pending"):
        raise HTTPException(409, "图片尚未导入完成，完成后会自动排队。")
    if project["id"] == active_id or project["status"] == "queued":
        raise HTTPException(409, "请先停止或等待当前操作结束后再编辑。")


def pending(clip):
    take = get_take(clip, clip.get("pending_take"))
    return take and not take.get("terminal")


def require_clip(project, index):
    if not 0 <= index < len(project["clips"]):
        raise HTTPException(404, "分镜不存在。")
    return project["clips"][index]


@app.post("/api/projects", status_code=201)
async def create_project(
    files: list[UploadFile] = File(...), name: str = Form("图片项目"), style: str = Form(""),
    seconds: int = Form(5), orientation: Literal["landscape", "portrait"] = Form("landscape"),
    resolution: str | None = Form(None), sound_enabled: bool | None = Form(None),
    mode: Literal["render", "prompts", "draft"] = Form("render"),
    planner_model: Literal["27b", "9b", "4b"] = Form("27b"),
    writer_mode: Literal["native", "wangp"] = Form("native"),
    duration_mode: Literal["auto", "fixed"] = Form("auto"),
    video_backend: Literal["wangp", "tela"] = Form("wangp"),
    tela_spark: bool = Form(False),
    tela_ref2v_hq: bool = Form(False),
    user_named: bool | None = Form(None),
    preserve_order: bool = Form(False),
    reserved_id: str | None = Form(None),
):
    if not 2 <= len(files) <= MAX_IMAGES or not 3 <= seconds <= 10:
        raise HTTPException(400, "需要 2–100 张图，每段目标时长为 3–10 秒。")
    if len(name) > 100 or len(style) > 2000:
        raise HTTPException(400, "项目名或风格说明太长。")
    project_id = uuid4().hex
    if resolution is None:
        canvas = engine.CANVASES[orientation]
    else:
        if resolution not in engine.PRESET_TIERS:
            raise HTTPException(400, "请选择 WanGP H3 支持的分辨率和画幅。")
        canvas = tuple(map(int, resolution.split("x")))
        orientation = "landscape" if canvas[0] >= canvas[1] else "portrait"
    base = folder(project_id)
    reserved = load(reserved_id) if reserved_id else None
    if reserved:
        if not reserved.get("import_pending") or reserved["status"] != "uploading":
            raise HTTPException(409, "该项目已在导入或已经导入完成，请勿重复提交。")
        if len(files) != reserved["expected_images"]:
            raise HTTPException(400, "图片数量与创建项目时不一致。")
        project_id = reserved["id"]
        base = folder(project_id)
        canvas = tuple(reserved["canvas"])
        reserved.update(status="importing", phase="图片已上传，开始处理图片", images=[])
        history.save(reserved)
    base.mkdir(parents=True, exist_ok=bool(reserved))
    if not preserve_order:
        files = sorted(files, key=lambda item: natural(item.filename or ""))
    images = []
    try:
        for index, upload in enumerate(files):
            if reserved:
                reserved.update(phase=f"正在处理第 {index + 1} / {len(files)} 张图片")
                history.save(reserved)
            filename = Path(upload.filename or "").name
            ext = Path(filename).suffix.lower()
            if ext not in EXTENSIONS:
                raise ValueError(f"{filename} 的文件格式不受支持。")
            stem = f"frame-{index + 1:03}"
            scratch, original, normalized = [base / f"{stem}{suffix}" for suffix in (".upload", f".original{ext}", ".png")]
            size = 0
            with scratch.open("wb" if reserved else "xb") as output:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ValueError(f"{filename} 超过 32 MB。")
                    output.write(chunk)
            await asyncio.to_thread(engine.prepare_image, scratch, original, normalized, canvas)
            images.append({"name": filename, "thumbnail": normalized.name})
            if reserved:
                reserved["images"] = images
                reserved["import_progress"]["processed"] = len(images)
                history.save(reserved)
        clean_name = name.strip() or "图片项目"
        is_user_named = (
            bool(user_named)
            if user_named is not None
            else (not planner.is_generic_project_name(clean_name))
        )
        project = {
            "id": project_id, "name": clean_name, "user_named": is_user_named,
            "style": style.strip(), "seconds": seconds,
            "actual_seconds": engine.video_frames(seconds) / 24,
            "duration_mode": duration_mode,
            "canvas": list(canvas), "orientation": orientation, "planner_model": planner_model,
            "writer_mode": writer_mode,
            "video_backend": video_backend, "tela_spark": tela_spark,
            "tela_ref2v_hq": tela_ref2v_hq,
            "workspace_name": f"H3 Frames {project_id[:12]}",
            "images": images, "pause": False, "stop_requested": False,
            "status": "draft", "phase": "已导入", "error": "",
            "clips": [
                {"index": index, "prompt": "", "status": "draft", "error": "", "progress": "", "seed": random.randrange(1 << 31)}
                for index in range(len(images) - 1)
            ],
        }
        if sound_enabled is not None:
            project["sound_enabled"] = sound_enabled
        if reserved:
            reserved.update(images=images, clips=project["clips"], status="draft", phase="图片已处理完成", import_pending=False)
            mode = reserved.pop("import_mode")
            project = reserved
        if mode != "draft":
            return schedule(project, mode)
        history.save(project)
        return public(project)
    except Exception as error:
        if reserved:
            reserved.update(status="error", phase="图片导入失败", error=f"图片导入失败：{error}")
            history.save(reserved)
        else:
            shutil.rmtree(base, ignore_errors=True)
        raise HTTPException(400, f"图片导入失败：{error}") from error
    finally:
        for upload in files:
            await upload.close()


@app.get("/api/projects/{project_id}")
async def get_project(project_id: str):
    return public(load(project_id), timeline=True)


@app.patch("/api/projects/{project_id}")
async def patch_project(project_id: str, patch: ProjectPatch):
    project = load(project_id)
    non_name_change = any(
        val is not None
        for val in (
            patch.style, patch.writer_mode, patch.duration_mode, patch.video_backend,
            patch.tela_spark, patch.tela_ref2v_hq, patch.tela_ref2v_profile, patch.director_preset,
            patch.resolution, patch.sound_enabled, patch.audio_crossfade,
            patch.target_duration, patch.auto_render,
        )
    )
    if non_name_change:
        mutable(project)
    if patch.name is not None:
        clean = patch.name.strip()
        if not clean or len(clean) > 100:
            raise HTTPException(400, "项目名需在 1–100 个字符以内。")
        project["name"] = clean
        project["user_named"] = True
        project["auto_titled"] = False
    if patch.style is not None:
        if len(patch.style) > 2000:
            raise HTTPException(400, "全局剧情与风格说明不能超过 2000 字符。")
        project["style"] = patch.style.strip()
    if patch.writer_mode is not None:
        project["writer_mode"] = patch.writer_mode
    if patch.duration_mode is not None:
        project["duration_mode"] = patch.duration_mode
    if patch.video_backend is not None:
        project["video_backend"] = patch.video_backend
    if patch.tela_spark is not None:
        project["tela_spark"] = patch.tela_spark
    if patch.tela_ref2v_profile is not None:
        project["tela_ref2v_profile"] = patch.tela_ref2v_profile
        project["tela_ref2v_hq"] = patch.tela_ref2v_profile == "hq"
    elif patch.tela_ref2v_hq is not None:
        project["tela_ref2v_hq"] = patch.tela_ref2v_hq
        project["tela_ref2v_profile"] = "hq" if patch.tela_ref2v_hq else (
            project.get("tela_ref2v_profile") if project.get("tela_ref2v_profile") in {"balanced", "pika"} else "fast"
        )
    if patch.director_preset is not None:
        project["director_preset"] = patch.director_preset
    has_rendered_video = any(c.get("file") for c in project.get("clips", []))
    is_agent_proj = project.get("project_type") == "agent"
    if patch.resolution is not None:
        if has_rendered_video and not is_agent_proj:
            raise HTTPException(409, "已有渲染完成的视频片段，暂不支持修改分辨率与画幅。")
        if patch.resolution not in engine.PRESET_TIERS:
            raise HTTPException(400, "请选择 H3 支持的分辨率和画幅。")
        canvas = list(map(int, patch.resolution.split("x")))
        project["canvas"] = canvas
        project["orientation"] = "landscape" if canvas[0] >= canvas[1] else "portrait"
    if patch.sound_enabled is not None:
        if has_rendered_video and not is_agent_proj:
            raise HTTPException(409, "已有渲染完成的视频片段，暂不支持修改声音开关。")
        project["sound_enabled"] = patch.sound_enabled
        if is_agent_proj and not has_rendered_video:
            for clip in project.get("clips") or []:
                if not patch.sound_enabled:
                    clip["audio_mode"] = "none"
                elif clip.get("audio_mode") == "none":
                    clip["audio_mode"] = "forced" if clip.get("ref_audio_assets") else "generate"
    if patch.audio_crossfade is not None:
        if not 0.0 <= patch.audio_crossfade <= 1.0:
            raise HTTPException(400, "音频过渡时长需在 0–1 秒之间。")
        project["audio_crossfade"] = round(float(patch.audio_crossfade), 3)
    if patch.target_duration is not None:
        if patch.target_duration != 0 and not 3 <= patch.target_duration <= 60:
            raise HTTPException(400, "目标时长需设为智能（0）或 3–60 秒。")
        project["target_duration"] = int(patch.target_duration)
        project["duration_mode"] = "auto" if patch.target_duration == 0 else "fixed"
        if 3 <= patch.target_duration <= 10:
            project["seconds"] = int(patch.target_duration)
            project["actual_seconds"] = engine.video_frames(project["seconds"]) / 24
    if patch.auto_render is not None:
        project["auto_render"] = bool(patch.auto_render)
    history.save(project)
    return public(project)


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    project = load(project_id)
    if (
        project["id"] == active_id
        or project["status"] == "queued"
        or (project.get("import_pending") and project["status"] in IMPORT_STATES)
    ):
        raise HTTPException(409, "项目正在执行、导入或排队中，请先点击「立即停止」后再删除。")
    history.delete(project["id"])
    shutil.rmtree(folder(project_id), ignore_errors=True)
    return {"deleted": True, "id": project["id"]}


@app.get("/api/projects/{project_id}/timeline")
async def get_timeline(project_id: str):
    project = load(project_id)
    return {"spans": history.timeline(project["id"], raw=True), "elapsed_seconds": project.get("elapsed_seconds")}


@app.post("/api/projects/{project_id}/run", status_code=202)
async def run(project_id: str, options: RunOptions):
    project = load(project_id)
    mutable(project)
    operation = project.get("operation") or {}
    if project.get("project_type") == "agent":
        if project["status"] in {"paused", "stopped", "error"} and operation.get("mode") in ("agent_chat", "agent_render", "agent_reroll_all", "agent_keyframe", "reroll", "rewrite", "join"):
            extra = {k: v for k, v in operation.items() if k not in {"mode", "shot", "backend"}}
            return schedule(project, operation["mode"], operation.get("shot"), operation.get("backend"), extra=extra or None)
        if not project.get("clips"):
            raise HTTPException(409, "请先通过导演对话或手动添加至少 1 个分镜。")
        return schedule(project, "agent_render" if options.mode == "render" else "prompts")
    if (
        project["status"] in {"paused", "stopped", "error", "planning", "writing", "rendering", "joining", "waiting"}
        and operation.get("mode") in ("reroll", "rewrite", "replan", "join")
    ):
        return schedule(project, operation["mode"], operation.get("shot"), operation.get("backend"))
    return schedule(project, options.mode)


@app.post("/api/projects/{project_id}/pause")
async def pause(project_id: str):
    project = load(project_id)
    if project["id"] != active_id:
        if project["status"] != "queued":
            raise HTTPException(409, "该项目没有正在运行的任务。")
        project.update(status="paused", phase="已移出等待队列")
    project["pause"] = True
    history.save(project)
    return {"status": "pause_requested"}


@app.post("/api/projects/{project_id}/stop")
async def stop(project_id: str):
    project = load(project_id)
    if project["id"] == active_id:
        project["stop_requested"] = True
        project["pause"] = False
        history.save(project)
        wf = active_workflow
        task = active_task
        if wf is not None:
            stop_fn = getattr(wf, "request_stop", None)
            if callable(stop_fn):
                stop_fn()
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except BaseException:
                pass
        latest = history.get(project["id"])
        if latest is not None and latest["status"] not in {"stopped", "done"}:
            latest.update(status="stopped", phase="已手动停止", pause=False, stop_requested=False)
            history.save(latest)
            return public(latest)
        return public(latest or project)
    if project["status"] == "queued":
        project.update(status="stopped", phase="已移出等待队列", pause=False, stop_requested=False)
        history.save(project)
        return public(project)
    if project.get("import_pending") and project["status"] in IMPORT_STATES:
        project.update(status="stopped", phase="导入已停止", import_pending=False, stop_requested=False)
        history.save(project)
        return public(project)
    return public(project)


@app.put("/api/projects/{project_id}/planner")
async def pick_planner(project_id: str, choice: ModelChoice):
    project = load(project_id)
    mutable(project)
    project["planner_model"] = choice.model
    history.save(project)
    return public(project)


@app.put("/api/projects/{project_id}/clips/{index}/plan")
async def edit_plan(project_id: str, index: int, update: planner.Plan):
    project = load(project_id)
    mutable(project)
    clip = require_clip(project, index)
    if pending(clip):
        raise HTTPException(409, "有待核对的生成请求，请先恢复原任务。")
    try:
        update.check(index, len(project["images"]))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    plan = update.model_dump()
    plan["uncertain"] = False
    clip.update(plan=plan, route=plan["route"], status="planned", prompt="", writer=None, error="")
    if plan.get("seconds") is not None:
        clip["seconds"] = int(plan["seconds"])
        clip["actual_seconds"] = engine.video_frames(clip["seconds"]) / 24.0
    if not clip.get("selected_take"):
        clip.pop("file", None)
    history.save(project)
    return public(project)


@app.post("/api/projects/{project_id}/clips/{index}/action", status_code=202)
async def action(project_id: str, index: int, request: ShotAction):
    project = load(project_id)
    mutable(project)
    clip = require_clip(project, index)
    if pending(clip):
        raise HTTPException(409, "有待核对的生成请求，请先恢复原任务。")
    if request.action == "adopt":
        take = get_take(clip, request.take)
        if not take or take.get("status") != "done" or not (folder(project_id) / take["file"]).is_file():
            raise HTTPException(404, "候选视频不存在。")
        select_take(clip, take)
        if project.get("project_type") == "agent" and index + 1 < len(project["clips"]):
            nxt = project["clips"][index + 1]
            if nxt.get("continuity") == "chain_prev_last_frame" and nxt.get("file"):
                nxt["chain_stale"] = True
        if all(item.get("file") for item in project["clips"]):
            return schedule(project, "join")
    if request.action == "reroll":
        if not clip.get("writer"):
            raise HTTPException(409, "需先用 Writer 生成这段的最终提示词。")
        return schedule(project, "reroll", index, request.backend)
    if request.action in {"rewrite", "replan"}:
        if request.action == "rewrite" and project.get("project_type") != "agent" and not clip.get("plan"):
            raise HTTPException(409, "请先确认分镜。")
        clip.update(status="planned" if request.action == "rewrite" else "draft", writer=None, prompt="", error="")
        if request.action == "replan":
            clip.update(plan=None, planner_result=None, route=None)
        clip["refresh"] = True
        return schedule(project, request.action, index)
    history.save(project)
    return public(project)


# --- Phase B: Multimodal Agent Mode endpoints ---

def require_agent_project(project_id: str) -> dict:
    project = load(project_id)
    if project.get("project_type") != "agent":
        raise HTTPException(400, "该项目不是 Agent 模式项目。")
    return project


@app.post("/api/agent/projects", status_code=201)
async def create_agent_project(options: AgentCreateOptions):
    if len(options.name) > 100 or len(options.style) > 2000:
        raise HTTPException(400, "项目名或说明过长。")
    if options.resolution not in engine.PRESET_TIERS:
        raise HTTPException(400, "请选择 H3 支持的分辨率和画幅。")
    if not 0.0 <= options.audio_crossfade <= 1.0:
        raise HTTPException(400, "音频淡入淡出时长需在 0–1 秒之间。")
    if options.target_duration != 0 and not 3 <= options.target_duration <= 60:
        raise HTTPException(400, "目标时长需设为智能（0）或 3–60 秒。")
    key = uuid4().hex
    canvas = list(map(int, options.resolution.split("x")))
    clean_name = options.name.strip() or "Agent 项目"
    is_user_named = (
        bool(options.user_named)
        if options.user_named is not None
        else (not planner.is_generic_project_name(clean_name))
    )
    init_seconds = options.target_duration if 3 <= options.target_duration <= 10 else 5
    ref2v_profile = options.tela_ref2v_profile or ("hq" if options.tela_ref2v_hq else "fast")
    project = {
        "id": key,
        "project_type": "agent",
        "name": clean_name,
        "user_named": is_user_named,
        "style": options.style.strip(),
        "seconds": init_seconds,
        "actual_seconds": engine.video_frames(init_seconds) / 24,
        "duration_mode": "auto" if options.target_duration == 0 else "fixed",
        "target_duration": int(options.target_duration),
        "auto_render": bool(options.auto_render),
        "canvas": canvas,
        "orientation": "landscape" if canvas[0] >= canvas[1] else "portrait",
        "planner_model": options.planner_model,
        "writer_mode": "native",
        "video_backend": "tela",
        "tela_spark": options.tela_spark,
        "tela_ref2v_hq": ref2v_profile == "hq",
        "tela_ref2v_profile": ref2v_profile,
        "director_preset": options.director_preset,
        "sound_enabled": options.sound_enabled,
        "audio_crossfade": round(float(options.audio_crossfade), 3),
        "workspace_name": f"H3 Agent {key[:12]}",
        "images": [],
        "assets": [],
        "clips": [],
        "agent_chat": [],
        "pause": False,
        "stop_requested": False,
        "status": "draft",
        "phase": "已创建 Agent 工作区，可拖入素材或直接输入创意",
        "error": "",
    }
    folder(key).mkdir(parents=True)
    history.save(project)
    return public(project)


@app.post("/api/agent/projects/{project_id}/assets", status_code=201)
async def upload_agent_assets(
    project_id: str,
    files: list[UploadFile] = File(...),
    note: str = Form(""),
):
    project = require_agent_project(project_id)
    mutable(project)
    if not 1 <= len(files) <= MAX_AGENT_UPLOAD_BATCH:
        raise HTTPException(400, f"单次请上传 1–{MAX_AGENT_UPLOAD_BATCH} 个素材文件。")
    if len(project.get("assets") or []) + len(files) > MAX_AGENT_ASSETS:
        raise HTTPException(400, f"单个 Agent 项目最多支持 {MAX_AGENT_ASSETS} 个多模态素材。")
    base = folder(project_id)
    staged: list[tuple[Path, str]] = []
    try:
        for upload in files:
            filename = Path(upload.filename or "").name
            kind = media_assets.detect_kind(filename)
            max_bytes = media_assets.max_bytes_for_kind(kind)
            scratch = base / f".upload-{uuid4().hex[:10]}{Path(filename).suffix.lower()}"
            size = 0
            try:
                with scratch.open("wb") as fp:
                    while chunk := await upload.read(1024 * 1024):
                        size += len(chunk)
                        if size > max_bytes:
                            raise ValueError(f"{filename} 超过大小限制（{max_bytes // (1024 * 1024)} MB）。")
                        await asyncio.to_thread(fp.write, chunk)
            except BaseException:
                scratch.unlink(missing_ok=True)
                raise
            staged.append((scratch, filename))

        sem = asyncio.Semaphore(4)

        async def _process_one(scratch_path: Path, fname: str) -> dict:
            async with sem:
                return await media_assets.prepare_asset_record(base, scratch_path, fname, note=note)

        added = list(await asyncio.gather(*(_process_one(sc, fn) for sc, fn in staged)))
        assets_list = project.setdefault("assets", [])
        assets_list.extend(added)
        media_assets.reindex_asset_labels(assets_list)
        history.save(project)
        return {"added": added, "project": public(project)}
    except Exception as error:
        for sc, _ in staged:
            sc.unlink(missing_ok=True)
        raise HTTPException(400, f"素材导入失败：{error}") from error
    finally:
        for upload in files:
            await upload.close()


@app.patch("/api/agent/projects/{project_id}/assets/{asset_id}")
async def patch_agent_asset(project_id: str, asset_id: str, patch: AssetPatch):
    project = require_agent_project(project_id)
    mutable(project)
    target = next((a for a in (project.get("assets") or []) if a["id"] == asset_id), None)
    if target is None:
        raise HTTPException(404, "素材不存在。")
    target["note"] = patch.note.strip()[:200]
    history.save(project)
    return public(project)


@app.delete("/api/agent/projects/{project_id}/assets")
async def clear_agent_assets(project_id: str):
    project = require_agent_project(project_id)
    mutable(project)
    base = folder(project_id)
    for asset in list(project.get("assets") or []):
        media_assets.delete_asset(project, base, asset["id"])
    history.save(project)
    return public(project)


@app.delete("/api/agent/projects/{project_id}/assets/{asset_id}")
async def remove_agent_asset(project_id: str, asset_id: str):
    project = require_agent_project(project_id)
    mutable(project)
    if not media_assets.delete_asset(project, folder(project_id), asset_id):
        raise HTTPException(404, "素材不存在。")
    history.save(project)
    return public(project)


@app.post("/api/agent/projects/{project_id}/chat", status_code=202)
async def agent_chat(project_id: str, request: AgentChatRequest):
    project = require_agent_project(project_id)
    mutable(project)
    msg = request.message.strip()
    if not msg or len(msg) > 4000:
        raise HTTPException(400, "请输入 1–4000 字以内的指令。")
    mentions_list = [m.model_dump() for m in request.mentions]
    chat_log = project.setdefault("agent_chat", [])
    if request.resolution is not None:
        if request.resolution not in engine.PRESET_TIERS:
            raise HTTPException(400, "请选择 H3 支持的分辨率和画幅。")
        canvas = list(map(int, request.resolution.split("x")))
        project["canvas"] = canvas
        project["orientation"] = "landscape" if canvas[0] >= canvas[1] else "portrait"
    if request.sound_enabled is not None:
        project["sound_enabled"] = bool(request.sound_enabled)
    if request.replace_from_turn is not None:
        idx = int(request.replace_from_turn)
        if not 0 <= idx < len(chat_log) or chat_log[idx].get("role") != "user":
            raise HTTPException(400, "要编辑的会话轮次不存在。")
        project["agent_chat"] = chat_log[:idx]
        chat_log = project["agent_chat"]
        project["clips"] = []
        project["final"] = None
        project["final_file"] = None
        project["story_bible"] = None
        project["error"] = ""
    chat_log.append({
        "role": "user",
        "text": msg,
        "mentions": mentions_list,
        "at": utc_now(),
    })
    project["pending_chat_message"] = msg
    project["pending_chat_mentions"] = mentions_list
    if request.auto_render is not None:
        project["auto_render"] = bool(request.auto_render)
    project["pending_chat_auto_render"] = bool(
        request.auto_render if request.auto_render is not None else project.get("auto_render", True)
    )
    return schedule(project, "agent_chat")


@app.put("/api/agent/projects/{project_id}/shots")
async def update_agent_shots(project_id: str, request: AgentShotsRequest):
    project = require_agent_project(project_id)
    mutable(project)
    if len(request.shots) > 16:
        raise HTTPException(400, "单个 Agent 项目最多支持 16 个镜头。")
    assets = project.get("assets") or []
    sound_enabled = project.get("sound_enabled") is not False
    try:
        sanitized = [
            agent_director.sanitize_shot(raw, idx, assets, sound_enabled=sound_enabled)
            for idx, raw in enumerate(request.shots)
        ]
    except Exception as error:
        raise HTTPException(422, f"分镜参数校验失败：{error}") from error
    project["clips"] = agent_director.merge_agent_clips(project.get("clips") or [], sanitized)
    project["phase"] = f"已保存 {len(project['clips'])} 个分镜"
    if project["status"] == "draft" and project["clips"]:
        project["status"] = "prompts"
    history.save(project)
    return public(project)


@app.post("/api/agent/projects/{project_id}/render", status_code=202)
async def render_agent_project(project_id: str):
    project = require_agent_project(project_id)
    mutable(project)
    if not project.get("clips"):
        raise HTTPException(409, "请先通过导演对话生成分镜或手动添加至少 1 个镜头。")
    return schedule(project, "agent_render")


@app.post("/api/agent/projects/{project_id}/keyframes", status_code=202)
async def generate_agent_keyframes_batch(project_id: str, request: AgentKeyframeRequest | None = None):
    project = require_agent_project(project_id)
    mutable(project)
    if not project.get("clips"):
        raise HTTPException(409, "请先通过导演对话生成分镜或手动添加至少 1 个镜头。")
    req = request or AgentKeyframeRequest()
    return schedule(
        project,
        "agent_keyframe",
        shot=None,
        extra={
            "slot": "first",
            "prompt_override": "",
            "seed": None,
            "lock_fl2v": bool(req.lock_fl2v),
        },
    )


@app.post("/api/agent/projects/{project_id}/shots/{index}/keyframe", status_code=202)
async def generate_agent_shot_keyframe(project_id: str, index: int, request: AgentKeyframeRequest | None = None):
    project = require_agent_project(project_id)
    mutable(project)
    require_clip(project, index)
    req = request or AgentKeyframeRequest()
    return schedule(
        project,
        "agent_keyframe",
        shot=index,
        extra={
            "slot": req.slot,
            "prompt_override": (req.prompt_override or "").strip()[:2000],
            "seed": req.seed,
            "lock_fl2v": bool(req.lock_fl2v),
        },
    )


@app.post("/api/agent/projects/{project_id}/shots/{index}/keyframe/adopt")
async def adopt_agent_shot_keyframe(project_id: str, index: int, request: AgentKeyframeAdoptRequest):
    project = require_agent_project(project_id)
    mutable(project)
    clip = require_clip(project, index)
    assets_by_id = {a["id"]: a for a in (project.get("assets") or [])}
    asset = assets_by_id.get(request.asset_id)
    if not asset or asset.get("kind") != "image":
        raise HTTPException(404, "指定的候选关键帧素材不存在。")
    if request.slot == "last":
        clip["last_frame_asset"] = asset["id"]
    else:
        clip["first_frame_asset"] = asset["id"]
        clip["start_from_video_end"] = None
        if clip.get("continuity") == "chain_prev_last_frame":
            clip["continuity"] = "independent"
    if request.lock_fl2v is True and not (clip.get("ref_video_assets") or clip.get("ref_audio_assets")):
        clip["ref_image_assets"] = []
        clip["mode"] = clip["route"] = "fl2v"
    elif clip.get("ref_video_assets"):
        clip["mode"] = clip["route"] = "ref2v_video"
    elif clip.get("ref_image_assets") or clip.get("ref_audio_assets"):
        clip["mode"] = clip["route"] = "ref2v_image"
    else:
        clip["mode"] = clip["route"] = "fl2v"
    clip.update(writer=None, prompt="", refresh=True)
    history.save(project)
    return public(project)


@app.post("/api/agent/projects/{project_id}/reroll-all", status_code=202)
async def reroll_all_agent_project(project_id: str, request: AgentRerollAllRequest | None = None):
    project = require_agent_project(project_id)
    mutable(project)
    clips = project.get("clips") or []
    if not clips:
        raise HTTPException(409, "当前没有可重 Roll 的镜头。")
    rewrite = bool(request and request.rewrite_prompts)
    for clip in clips:
        clip["reroll_queued"] = True
        clip["error"] = ""
        if rewrite:
            clip.update(writer=None, prompt="", refresh=True, status="planned")
    return schedule(project, "agent_reroll_all")


def _hardlink_or_copy(src: Path, dst: Path) -> None:
    if not src.is_file():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _clone_agent_asset_files(assets: list[dict], src_base: Path, dst_base: Path) -> None:
    for asset in assets:
        for key in ("file", "thumbnail", "ref_file", "end_frame"):
            rel = asset.get(key)
            if rel:
                _hardlink_or_copy(src_base / rel, dst_base / rel)
        for sf in asset.get("sample_frames") or []:
            if sf:
                _hardlink_or_copy(src_base / sf, dst_base / sf)


def _unique_clone_name(orig_name: str, suffix: str) -> str:
    base = re.sub(r"\s*·\s*(?:重编|重Roll)(?:\s*\d+)?$", "", (orig_name or "Agent 项目").strip()).strip() or "Agent 项目"
    existing = {p.get("name", "") for p in history.projects_list()}
    for n in range(1, 200):
        tag = f" · {suffix}" if n == 1 else f" · {suffix} {n}"
        candidate = (base[: max(1, 100 - len(tag))] + tag).strip()
        if candidate not in existing:
            return candidate
    return (base[:80] + f" · {suffix}").strip()


@app.post("/api/agent/projects/{project_id}/clone", status_code=201)
async def clone_agent_project(project_id: str, request: AgentCloneRequest | None = None):
    req = request or AgentCloneRequest()
    source = require_agent_project(project_id)
    if source.get("status") in IMPORT_STATES:
        raise HTTPException(409, "原项目正在导入素材，请稍后再复制。")
    if req.mode == "reroll" and not (source.get("clips") or []):
        raise HTTPException(409, "原项目还没有可重 Roll 的分镜方案。")

    prefill = None
    if req.mode == "edit" and req.from_turn is not None:
        chat_log = source.get("agent_chat") or []
        idx = int(req.from_turn)
        if not 0 <= idx < len(chat_log) or chat_log[idx].get("role") != "user":
            raise HTTPException(400, "要编辑的会话轮次不存在。")
        turn = chat_log[idx]
        prefill = {
            "text": turn.get("text", ""),
            "mentions": copy.deepcopy(turn.get("mentions") or []),
        }

    new_key = uuid4().hex
    src_base = folder(project_id)
    dst_base = folder(new_key)
    dst_base.mkdir(parents=True)

    new_assets = copy.deepcopy(source.get("assets") or [])
    try:
        await asyncio.to_thread(_clone_agent_asset_files, new_assets, src_base, dst_base)
    except Exception:
        shutil.rmtree(dst_base, ignore_errors=True)
        raise

    canvas = list(source.get("canvas") or [832, 480])
    suffix = "重Roll" if req.mode == "reroll" else "重编"
    new_name = _unique_clone_name(source.get("name", "Agent 项目"), suffix)

    new_clips: list[dict] = []
    new_chat: list[dict] = []
    new_bible = None
    if req.mode == "reroll":
        new_chat = copy.deepcopy(source.get("agent_chat") or [])
        new_bible = copy.deepcopy(source.get("story_bible"))
        strip_keys = {
            "file", "takes", "selected_take", "pending_take",
            "chained_frame", "chain_stale", "reroll_queued", "refresh",
        }
        for idx, clip in enumerate(source.get("clips") or []):
            cloned = {k: copy.deepcopy(v) for k, v in clip.items() if k not in strip_keys}
            cloned["index"] = idx
            cloned["seed"] = random.randrange(1 << 31)
            cloned["status"] = "ready" if cloned.get("writer") else "planned"
            cloned["progress"] = ""
            cloned["error"] = ""
            cloned["takes"] = []
            cloned["selected_take"] = None
            new_clips.append(cloned)
        status = "prompts"
        phase = "已克隆为新项目（保留全部素材与分镜），可先调整分辨率/画幅/引擎或微调镜头，再点击「开始生成全片」"
    else:
        status = "draft"
        phase = "已从原项目复制全部素材，可自由调整画幅/引擎与指令后发送"

    cloned_project = {
        "id": new_key,
        "project_type": "agent",
        "name": new_name,
        "user_named": req.mode == "reroll",
        "style": source.get("style", ""),
        "seconds": source.get("seconds", 5),
        "actual_seconds": source.get("actual_seconds", engine.video_frames(source.get("seconds", 5)) / 24),
        "duration_mode": source.get("duration_mode", "auto"),
        "target_duration": int(source.get("target_duration", 0)),
        "auto_render": bool(source.get("auto_render", True)),
        "canvas": canvas,
        "orientation": "landscape" if canvas[0] >= canvas[1] else "portrait",
        "planner_model": source.get("planner_model", "27b"),
        "writer_mode": "native",
        "video_backend": "tela",
        "tela_spark": bool(source.get("tela_spark", True)),
        "tela_ref2v_hq": bool(source.get("tela_ref2v_hq", False)),
        "tela_ref2v_profile": source.get("tela_ref2v_profile") or ("hq" if source.get("tela_ref2v_hq") else "fast"),
        "director_preset": source.get("director_preset", "general"),
        "sound_enabled": source.get("sound_enabled", True),
        "audio_crossfade": float(source.get("audio_crossfade", 0.25)),
        "workspace_name": f"H3 Agent {new_key[:12]}",
        "cloned_from": project_id,
        "images": [],
        "assets": new_assets,
        "clips": new_clips,
        "agent_chat": new_chat,
        "story_bible": new_bible,
        "pause": False,
        "stop_requested": False,
        "status": status,
        "phase": phase,
        "error": "",
    }
    history.save(cloned_project)
    return {"project": public(cloned_project), "prefill": prefill}


@app.post("/api/agent/projects/{project_id}/join", status_code=202)
async def join_agent_project(project_id: str):
    project = require_agent_project(project_id)
    mutable(project)
    clips = project.get("clips") or []
    if not clips:
        raise HTTPException(409, "当前没有可合成的镜头。")
    base = folder(project_id)
    if not all(clip.get("file") and (base / clip["file"]).is_file() for clip in clips):
        raise HTTPException(409, "还有镜头尚未生成完成，请先生成全部镜头。")
    return schedule(project, "join")


@app.get("/api/projects/{project_id}/media/{filename:path}")
async def media(project_id: str, filename: str):
    project = load(project_id)
    clean_rel = filename.replace("\\", "/").lstrip("/")
    if not clean_rel or ".." in Path(clean_rel).parts:
        raise HTTPException(404, "媒体文件不存在。")
    if clean_rel == "final.mp4" and project.get("final_file"):
        clean_rel = project["final_file"]
    allowed = {item["thumbnail"] for item in project.get("images", [])}
    allowed.update(item["file"] for item in project.get("clips", []) if item.get("file"))
    allowed.update(item["chained_frame"] for item in project.get("clips", []) if item.get("chained_frame"))
    allowed.update(take["file"] for item in project.get("clips", []) for take in item.get("takes", []) if take.get("file"))
    allowed.update(film["file"] for film in project.get("films", []))
    for asset in project.get("assets", []):
        for key in ("file", "thumbnail", "ref_file", "end_frame"):
            if asset.get(key):
                allowed.add(asset[key])
        for sf in asset.get("sample_frames", []):
            allowed.add(sf)
    if project.get("final"):
        allowed.add(project.get("final_file", "final.mp4"))
    path = folder(project_id) / clean_rel
    if clean_rel not in allowed or not path.is_file():
        raise HTTPException(404, "媒体文件不存在。")
    return FileResponse(path)

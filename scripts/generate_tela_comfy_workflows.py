"""Generate the 4 WanGP-aligned MiniMax-H3 TELA ComfyUI workflows.

Writes identical copies into:
  - D:/Projects/video_gen/comfyui/workflows/tela/
  - D:/Projects/video_gen/comfyui/ComfyUI_windows_portable/ComfyUI/user/default/workflows/MiniMax H3 TELA/

Never modifies any existing non-TELA workflows.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import uuid4

OUT_DIRS = [
    Path(r"D:\Projects\video_gen\comfyui\workflows\tela"),
    Path(r"D:\Projects\video_gen\comfyui\ComfyUI_windows_portable\ComfyUI\user\default\workflows\MiniMax H3 TELA"),
]

FL2V_KNOTS = "1.0,0.976744,0.947368,0.909091,0.857143,0.782609,0.666667,0.461538,0.0"
FL2V_LORA = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
REF2V_LORA = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"


def make_note(nid, pos, size, title, text):
    return {
        "id": nid,
        "type": "MarkdownNote",
        "pos": list(pos),
        "size": list(size),
        "flags": {},
        "order": 0,
        "mode": 0,
        "inputs": [],
        "outputs": [],
        "title": title,
        "properties": {},
        "widgets_values": [text],
        "widgets_values_named": {"text": text},
        "color": "#222",
        "bgcolor": "#000",
    }


def make_config(nid, pos, *, model, dit_quant, text_quant, lora_name, lora_mode, sampler, steps, cfg, shift, knots, spark):
    vals = [
        "http://127.0.0.1:8765",
        model,
        dit_quant,
        text_quant,
        lora_name,
        1.0,
        lora_mode,
        sampler,
        steps,
        cfg,
        shift,
        knots,
        spark,
    ]
    return {
        "id": nid,
        "type": "TelaServerConfig",
        "pos": list(pos),
        "size": [440, 390],
        "flags": {},
        "order": 1,
        "mode": 0,
        "inputs": [],
        "outputs": [{"name": "config", "type": "TELA_CONFIG", "links": []}],
        "title": "TELA 服务与模型配置",
        "properties": {"Node name for S&R": "TelaServerConfig"},
        "widgets_values": vals,
        "widgets_values_named": {
            "server_url": vals[0],
            "model": vals[1],
            "dit_quant": vals[2],
            "text_quant": vals[3],
            "lora_name": vals[4],
            "lora_strength": vals[5],
            "lora_mode": vals[6],
            "sampler": vals[7],
            "steps": vals[8],
            "cfg": vals[9],
            "shift": vals[10],
            "knots": vals[11],
            "spark": vals[12],
        },
        "color": "#233",
        "bgcolor": "#355",
    }


def make_load_image(nid, pos, title, filename):
    return {
        "id": nid,
        "type": "LoadImage",
        "pos": list(pos),
        "size": [340, 340],
        "flags": {},
        "order": 2,
        "mode": 0,
        "inputs": [],
        "outputs": [
            {"name": "IMAGE", "type": "IMAGE", "links": []},
            {"name": "MASK", "type": "MASK", "links": None},
        ],
        "title": title,
        "properties": {"cnr_id": "comfy-core", "ver": "0.33.0", "Node name for S&R": "LoadImage"},
        "widgets_values": [filename, "image"],
        "widgets_values_named": {"image": filename, "upload": "image"},
    }


def make_load_video(nid, pos, title, filename):
    return {
        "id": nid,
        "type": "LoadVideo",
        "pos": list(pos),
        "size": [340, 340],
        "flags": {},
        "order": 2,
        "mode": 0,
        "inputs": [],
        "outputs": [{"name": "VIDEO", "type": "VIDEO", "links": []}],
        "title": title,
        "properties": {"Node name for S&R": "LoadVideo"},
        "widgets_values": [filename, "image"],
    }


def make_load_audio(nid, pos, title, filename):
    return {
        "id": nid,
        "type": "LoadAudio",
        "pos": list(pos),
        "size": [340, 150],
        "flags": {},
        "order": 2,
        "mode": 0,
        "inputs": [],
        "outputs": [{"name": "AUDIO", "type": "AUDIO", "links": []}],
        "title": title,
        "properties": {"Node name for S&R": "LoadAudio"},
        "widgets_values": [filename, "audio"],
        "widgets_values_named": {"audio": filename, "upload": "audio"},
    }


def make_refs(nid, pos):
    return {
        "id": nid,
        "type": "TelaRefs",
        "pos": list(pos),
        "size": [300, 190],
        "flags": {},
        "order": 3,
        "mode": 0,
        "inputs": [
            {"name": "prev_refs", "shape": 7, "type": "TELA_REFS", "link": None},
            {"name": "ref_image_1", "shape": 7, "type": "IMAGE", "link": None},
            {"name": "ref_image_2", "shape": 7, "type": "IMAGE", "link": None},
            {"name": "ref_image_3", "shape": 7, "type": "IMAGE", "link": None},
            {"name": "ref_video", "shape": 7, "type": "VIDEO", "link": None},
            {"name": "ref_audio", "shape": 7, "type": "AUDIO", "link": None},
        ],
        "outputs": [{"name": "refs", "type": "TELA_REFS", "links": []}],
        "title": "TELA 参考素材 (图/视频/音频)",
        "properties": {"Node name for S&R": "TelaRefs"},
        "widgets_values": [],
    }


def make_render(nid, pos, *, prompt, width, height, frames, seed, audio, prompt_neg="", crf=16, free_vram_after=False):
    vals = [prompt, width, height, frames, seed, "fixed", audio, prompt_neg, crf, free_vram_after]
    return {
        "id": nid,
        "type": "TelaVideoRender",
        "pos": list(pos),
        "size": [480, 440],
        "flags": {},
        "order": 4,
        "mode": 0,
        "inputs": [
            {"name": "config", "type": "TELA_CONFIG", "link": None},
            {"name": "first_frame", "shape": 7, "type": "IMAGE", "link": None},
            {"name": "last_frame", "shape": 7, "type": "IMAGE", "link": None},
            {"name": "refs", "shape": 7, "type": "TELA_REFS", "link": None},
        ],
        "outputs": [
            {"name": "video", "type": "VIDEO", "links": []},
            {"name": "video_path", "type": "STRING", "links": []},
        ],
        "title": "TELA 视频生成 (H3)",
        "properties": {"Node name for S&R": "TelaVideoRender"},
        "widgets_values": vals,
        "widgets_values_named": {
            "prompt": prompt,
            "width": width,
            "height": height,
            "frames": frames,
            "seed": seed,
            "control_after_generate": "fixed",
            "audio": audio,
            "prompt_neg": prompt_neg,
            "crf": crf,
            "free_vram_after": free_vram_after,
        },
        "color": "#232",
        "bgcolor": "#353",
    }


def make_save_video(nid, pos, prefix):
    return {
        "id": nid,
        "type": "SaveVideo",
        "pos": list(pos),
        "size": [520, 440],
        "flags": {},
        "order": 5,
        "mode": 0,
        "inputs": [{"name": "video", "type": "VIDEO", "link": None}],
        "outputs": [{"name": "video", "type": "VIDEO", "links": []}],
        "title": "保存与预览视频",
        "properties": {"cnr_id": "comfy-core", "ver": "0.33.0", "Node name for S&R": "SaveVideo"},
        "widgets_values": [prefix, "mp4", "auto"],
        "widgets_values_named": {"filename_prefix": prefix, "format": "mp4", "codec": "auto"},
    }


def make_free_vram(nid, pos, *, bypassed=True):
    return {
        "id": nid,
        "type": "TelaFreeVRAM",
        "pos": list(pos),
        "size": [320, 120],
        "flags": {},
        "order": 6,
        "mode": 4 if bypassed else 0,
        "inputs": [{"name": "trigger", "shape": 7, "type": "*", "link": None}],
        "outputs": [{"name": "status", "type": "STRING", "links": []}],
        "title": "TELA 释放显存 (默认旁路，按需启用)",
        "properties": {"Node name for S&R": "TelaFreeVRAM"},
        "widgets_values": ["http://127.0.0.1:8765", False],
        "widgets_values_named": {"server_url": "http://127.0.0.1:8765", "release_ram": False},
        "color": "#432",
        "bgcolor": "#653",
    }


def build_graph(nodes, edges):
    by_id = {n["id"]: n for n in nodes}
    links = []
    for lid, (src_id, src_slot, dst_id, dst_slot, typ) in enumerate(edges, start=1):
        links.append([lid, src_id, src_slot, dst_id, dst_slot, typ])
        out_slot = by_id[src_id]["outputs"][src_slot]
        if out_slot["links"] is None:
            out_slot["links"] = []
        out_slot["links"].append(lid)
        by_id[dst_id]["inputs"][dst_slot]["link"] = lid
    return {
        "id": str(uuid4()),
        "revision": 0,
        "last_node_id": max(n["id"] for n in nodes),
        "last_link_id": len(links),
        "nodes": nodes,
        "links": links,
        "groups": [],
        "config": {},
        "extra": {"ds": {"scale": 0.72, "offset": [60, 40]}, "frontendVersion": "1.49.6"},
        "version": 0.4,
    }


def generate_all(precision: str = "int8", spark: str = "off") -> None:
    if precision == "w4a8":
        fl2v_model = "minimax-h3-fl2va-int4.safetensors"
        ref2v_model = "minimax-h3-ref2va-int4.safetensors"
        dit_q = "w4a8"
        lora_mode = "branch"
        prec_desc = "INT4 (W4A8 DiT + :branch LoRA + INT4 文本编码器)"
    else:
        fl2v_model = "MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors"
        ref2v_model = "MiniMax-H3-Ref2VA-pruned_rank8_int8_convrot.safetensors"
        dit_q = "int8"
        lora_mode = "fold"
        prec_desc = "INT8 ConvRot (与 WanGP 零拷贝硬链接共享 + :fold 零开销 LoRA + INT4 文本编码器)"

    workflows = {}

    # 1. T2V
    n_note = make_note(
        1, [40, 40], [420, 390], "TELA · 文生视频 (T2V)",
        f"### MiniMax-H3 TELA 文生视频\n\n"
        f"- **对齐模式**：WanGP 文生视频 (FL2VA 8 步 Turbo)\n"
        f"- **默认精度**：{prec_desc}\n"
        f"- **参数建议**：`832×480`（横屏）或 `480×832` / `704×1280`（竖屏）；帧数遵守 `17k+5`（`73`≈3s、`124`≈5.2s、`175`≈7.3s、`243`≈10.1s）\n"
        f"- **语音/音效**：`audio=generate` 生成同步环境音/语音，可用 `<d>[Chinese] 台词</d>` 指定对白；`none` 为静音\n"
        f"- **显存管理**：如需切回 WanGP 或旧版 ComfyUI W6A8 工作流，可勾选 `free_vram_after` 或取消右下角「TELA 释放显存」节点的旁路状态。\n\n"
        f"> 旧版非 TELA 的 `MiniMax H3` 工作流与 W6A8 权重均完整保留未改动。",
    )
    n_cfg = make_config(
        2, [40, 470],
        model=fl2v_model, dit_quant=dit_q, text_quant="w4a8",
        lora_name=FL2V_LORA, lora_mode=lora_mode,
        sampler="euler", steps=8, cfg=1.0, shift="6/3", knots=FL2V_KNOTS, spark=spark,
    )
    n_ren = make_render(
        3, [530, 40],
        prompt="A warm sunlit cafe windowsill during gentle spring rain. An orange tabby cat stretches slowly, watches raindrops slide down the glass, and blinks softly. Smooth handheld 35mm camera, natural daylight. Soft pattering rain and quiet cafe ambience, no music.",
        width=832, height=480, frames=124, seed=42, audio="generate",
    )
    n_save = make_save_video(4, [1060, 40], "video/tela-h3-t2v")
    n_free = make_free_vram(5, [1060, 520], bypassed=True)
    workflows["TELA-01-T2V-文生视频.json"] = build_graph(
        [n_note, n_cfg, n_ren, n_save, n_free],
        [
            (2, 0, 3, 0, "TELA_CONFIG"),
            (3, 0, 4, 0, "VIDEO"),
            (4, 0, 5, 0, "*"),
        ],
    )

    # 2. FL2V (First / First-Last)
    n_note = make_note(
        1, [40, 40], [420, 360], "TELA · 首帧 / 首尾帧图生视频 (FL2V)",
        f"### MiniMax-H3 TELA 首帧 / 首尾帧图生视频\n\n"
        f"- **对齐模式**：WanGP 图生视频 (首帧 I2V / 首尾帧 FL2V)\n"
        f"- **默认精度**：{prec_desc}\n"
        f"- **单首帧模式（默认）**：直接替换「首帧」图片并修改提示词即可运行。\n"
        f"- **首尾帧模式**：将下方「可选尾帧」节点的 `IMAGE` 输出连到 `TelaVideoRender.last_frame`。\n"
        f"- **无缝循环技巧**：把同一张图同时连到 `first_frame` 和 `last_frame`。\n"
        f"- **画幅提示**：TELA 会按设定分辨率中心裁切首尾帧，请尽量匹配原图横竖比例（如横图 `832×480`，竖图 `704×1280`）。",
    )
    n_cfg = make_config(
        2, [40, 440],
        model=fl2v_model, dit_quant=dit_q, text_quant="w4a8",
        lora_name=FL2V_LORA, lora_mode=lora_mode,
        sampler="euler", steps=8, cfg=1.0, shift="6/3", knots=FL2V_KNOTS, spark=spark,
    )
    n_first = make_load_image(3, [520, 40], "首帧 (first_frame)", "h3-example-tabby-first.png")
    n_last = make_load_image(4, [520, 430], "可选尾帧 (需要首尾帧时连到 last_frame)", "h3-example-tabby-last.png")
    n_ren = make_render(
        5, [920, 40],
        prompt="The orange tabby in the first frame slowly steps along the rain-speckled windowsill and watches a droplet on the glass. One continuous side view in soft daylight. Gentle rain and tiny pawsteps, no music.",
        width=832, height=480, frames=124, seed=42, audio="generate",
    )
    n_save = make_save_video(6, [1460, 40], "video/tela-h3-fl2v")
    n_free = make_free_vram(7, [1460, 520], bypassed=True)
    workflows["TELA-02-FL2V-首尾帧图生视频.json"] = build_graph(
        [n_note, n_cfg, n_first, n_last, n_ren, n_save, n_free],
        [
            (2, 0, 5, 0, "TELA_CONFIG"),
            (3, 0, 5, 1, "IMAGE"),
            (5, 0, 6, 0, "VIDEO"),
            (6, 0, 7, 0, "*"),
        ],
    )

    # 3. Ref2V Image + optional First/Last + optional Audio
    n_note = make_note(
        1, [40, 40], [420, 400], "TELA · 参考图 + 可选首尾帧生视频 (Ref2V)",
        f"### MiniMax-H3 TELA 多参考图生视频 (Ref2VA)\n\n"
        f"- **对齐模式**：WanGP 参考图生成视频（支持同时搭配首帧 / 尾帧 + 独立参考音频）\n"
        f"- **默认精度**：{prec_desc}，4 步 Ref2V Turbo (`res_multistep`)\n"
        f"- **提示词写法**：用 `<Picture 1>`、`<Picture 2>`、`<Picture 3>` 指代接入 `TelaRefs` 的参考图；接了参考音频时用 `<Audio 1>`。\n"
        f"- **组合首尾帧**：如需锁定开头画面，把下方「可选首帧」连到 `TelaVideoRender.first_frame`（TELA v0.5.19 原生支持 `--first-frame`/`--last-frame` 与 `--ref` 组合）。\n"
        f"- **扩展更多参考**：可串联多个 `TelaRefs` 节点（`refs` -> `prev_refs`）。",
    )
    n_cfg = make_config(
        2, [40, 480],
        model=ref2v_model, dit_quant=dit_q, text_quant="w4a8",
        lora_name=REF2V_LORA, lora_mode=lora_mode,
        sampler="res_multistep", steps=4, cfg=1.0, shift="12/3", knots="", spark=spark,
    )
    n_img1 = make_load_image(3, [510, 40], "参考图 1 (<Picture 1>)", "h3-example-tabby-first.png")
    n_img2 = make_load_image(4, [510, 420], "可选参考图 2 (<Picture 2>，按需连到 ref_image_2)", "h3-example-tabby-last.png")
    n_aud = make_load_audio(5, [510, 800], "可选参考音频 (<Audio 1>，按需连到 ref_audio)", "h3-example-tabby-reference-audio.wav")
    n_refs = make_refs(6, [900, 120])
    n_opt_first = make_load_image(7, [900, 380], "可选首帧 (按需连到 first_frame)", "h3-example-tabby-first.png")
    n_ren = make_render(
        8, [1260, 40],
        prompt="Keep the orange tabby cat from <Picture 1> consistent in coat markings and face. The cat walks curiously along a sunlit wooden balcony railing, pausing to sniff a potted fern. Steady medium tracking shot in warm natural daylight. Gentle breeze and soft pawsteps, no music.",
        width=832, height=480, frames=124, seed=42, audio="generate",
    )
    n_save = make_save_video(9, [1800, 40], "video/tela-h3-ref2v-image")
    n_free = make_free_vram(10, [1800, 520], bypassed=True)
    workflows["TELA-03-Ref2V-参考图与首帧生视频.json"] = build_graph(
        [n_note, n_cfg, n_img1, n_img2, n_aud, n_refs, n_opt_first, n_ren, n_save, n_free],
        [
            (3, 0, 6, 1, "IMAGE"),
            (2, 0, 8, 0, "TELA_CONFIG"),
            (6, 0, 8, 3, "TELA_REFS"),
            (8, 0, 9, 0, "VIDEO"),
            (9, 0, 10, 0, "*"),
        ],
    )

    # 4. Ref2V Video -> Video
    n_note = make_note(
        1, [40, 40], [420, 400], "TELA · 参考视频生视频 (V2V)",
        f"### MiniMax-H3 TELA 参考视频生成视频 (Ref2VA V2V)\n\n"
        f"- **对齐模式**：WanGP 视频参考生成视频（动作/运镜/节奏迁移）\n"
        f"- **默认精度**：{prec_desc}，4 步 Ref2V Turbo (`res_multistep`)\n"
        f"- **提示词写法**：用 `<Video 1>` 指代参考视频；若同时接入了参考图，用 `<Picture 1>` 指代替换的主体或场景。\n"
        f"- **音轨控制**：`audio=generate` 重新生成音轨；`audio=forced` 原样保留参考视频音轨；`audio=none` 静音。\n"
        f"- **时长建议**：先用 2–3 秒、24 fps 的短视频（默认 `73` 帧 ≈ 3.04 秒），稳定后再加长到 `124` 帧（≈ 5.17 秒）。",
    )
    n_cfg = make_config(
        2, [40, 480],
        model=ref2v_model, dit_quant=dit_q, text_quant="w4a8",
        lora_name=REF2V_LORA, lora_mode=lora_mode,
        sampler="res_multistep", steps=4, cfg=1.0, shift="12/3", knots="", spark=spark,
    )
    n_vid = make_load_video(3, [510, 40], "参考视频 (<Video 1>)", "h3-example-tabby-reference-24fps.mp4")
    n_img = make_load_image(4, [510, 420], "可选主体/场景参考图 (<Picture 1>，按需连到 ref_image_1)", "h3-example-tabby-first.png")
    n_aud = make_load_audio(5, [510, 800], "可选参考音频 (<Audio 1>，按需连到 ref_audio)", "h3-example-tabby-reference-audio.wav")
    n_refs = make_refs(6, [900, 120])
    n_ren = make_render(
        7, [1260, 40],
        prompt="Use <Video 1> as the motion and camera reference. Keep the orange tabby's gentle walk across the rain-speckled windowsill and follow its movement smoothly from the side. Soft daylight, with gentle rain and faint pawsteps, no music.",
        width=640, height=352, frames=73, seed=42, audio="generate",
    )
    n_save = make_save_video(8, [1800, 40], "video/tela-h3-ref2v-video")
    n_free = make_free_vram(9, [1800, 520], bypassed=True)
    workflows["TELA-04-Ref2V-参考视频生视频.json"] = build_graph(
        [n_note, n_cfg, n_vid, n_img, n_aud, n_refs, n_ren, n_save, n_free],
        [
            (3, 0, 6, 4, "VIDEO"),
            (2, 0, 7, 0, "TELA_CONFIG"),
            (6, 0, 7, 3, "TELA_REFS"),
            (7, 0, 8, 0, "VIDEO"),
            (8, 0, 9, 0, "*"),
        ],
    )

    for out_dir in OUT_DIRS:
        out_dir.mkdir(parents=True, exist_ok=True)
        for fname, data in workflows.items():
            (out_dir / fname).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"GENERATED {len(workflows)} workflows (precision={precision}, spark={spark}) in {len(OUT_DIRS)} dirs.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--precision", choices=("int8", "w4a8"), default="int8")
    ap.add_argument("--spark", choices=("off", "on"), default="off")
    a = ap.parse_args()
    generate_all(a.precision, a.spark)

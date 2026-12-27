# h3-studio-windows

Windows archive of the local **MiniMax H3** video generation suite and workbench (v2.3), preserved prior to migrating the AI workload to Ubuntu.

All model inference, vision storyboarding, prompt writing, video/audio rendering, and FFmpeg assembly were designed to run 100% locally on a single RTX 4070 Ti SUPER (16 GB VRAM) + 64 GB RAM Windows 11 host.

## Architecture & Repository Layout

```text
.
├── video_gen.md                           # Full architecture, benchmarks, changelog & ops handbook
├── wangp/
│   ├── start-wangp.cmd                    # WanGP standalone launcher script
│   ├── config/wgp_config.json             # WanGP baseline config
│   └── frame-workflow/                    # H3 Storyboard & Agent Director Workbench (v2.3)
│       ├── server.py                      # FastAPI backend, FIFO queue & Agent/Keyframe routes
│       ├── workflow.py                    # Single-warm-VLM orchestration, rendering & FFmpeg join
│       ├── vlm_runtime.py                 # Local llama-server manager (Qwen3.8-27B / Qwen3.5-9B)
│       ├── agent_director.py              # Multimodal Agent director & inline @mention translation
│       ├── native_writer.py               # Native high-speed H3 FL2VA/Ref2VA/Image prompt writer
│       ├── planner.py                     # Pass 0 Story Bible & 1024px frame-sequence planner
│       ├── tela_engine.py                 # Local TELA HTTP client (4 Ref2V profiles + Keyframe edits)
│       ├── engine.py                      # WanGP MCP client, H3 frame grid & FFmpeg media utils
│       ├── media_assets.py                # Image/Video/Audio asset normalization & last-frame extract
│       ├── writer.py                      # Legacy WanGP Gradio Writer compatibility client
│       ├── history.py                     # SQLite WAL persistence
│       ├── telemetry.py                   # CPU RAM / GPU VRAM / temperature telemetry sampler
│       ├── ui/                            # Vanilla HTML/CSS/JS frontend (Storyboard + Agent Mode)
│       ├── demo-frames/                   # Synthetic paper-boat test frames
│       ├── validation-runtime/wgp_config.json
│       └── test_*.py                      # 5 isolated automated regression test suites
├── tela/
│   └── tela_gateway.py                    # Local TELA gateway managing lazy-loaded tela.exe + /free + /cancel
├── comfyui/
│   ├── start-local.cmd                    # ComfyUI portable launcher script
│   ├── custom_nodes/tela_comfyui/         # Zero-dependency ComfyUI custom nodes for local TELA gateway
│   └── workflows/                         # Local MiniMax H3 W6A8 & 4 Chinese TELA workflows
├── scripts/                               # Windows service reload, migration, tuning & model download scripts
└── services/
    └── configs/                           # Servy Windows service JSON definitions (ComfyUI, WanGP, Workbench, Tela)
```

## Key Highlights (v2.3)

- **Dual Creation Modes**:
  - **Storyboard Mode**: Pass 0 global Story Bible, 1024px observation-first planning, arbitrary cross-sequence references, and 3–10s variable shot duration (`73–226` frames at 24 fps).
  - **Agent Director Mode**: Multimodal chat (`@Picture`, `@Video`, `@Audio` inline mentions), automatic last-frame chaining (`chain_prev_last_frame`), custom video reference trim/mute, and director presets (`general`, `combat`, `closeup`).
- **Keyframe Lookdev Flow (v2.3)**: Generates high-resolution first/last keyframe candidates via TELA `/v1/images/edits` (`MiniMax-H3-Image INT8` + 2D Image VAE, with automatic fallback), with candidate preview/adoption and optional pure FL2V 8-step lock.
- **Native High-Speed Writer**: Ports WanGP's MiniMax H3 FL2VA & Ref2VA prompt specs to run inside a single warm `llama-server` session alongside the VLM planner (8x–15x faster than legacy Gradio Writer), while keeping WanGP Writer as a fallback.
- **Dual Video Engines**: Supports both **TELA H3** (`fast` Turbo 4-step, `balanced` AnyFlow 2.0 6-step, `pika` Pika Flex 6-step, `hq` 20-step Euler) and **WanGP H3** (MCP API 2.1).
- **ComfyUI TELA Integration**: Includes custom nodes (`TelaServerConfig`, `TelaRefs`, `TelaVideoRender`, `TelaImageRender`, `TelaFreeVRAM`) and 4 ready-to-use workflows.

## Excluded Assets

Large model weights (`.safetensors`, `.gguf`), upstream third-party checkouts (`ComfyUI`, `WanGP`), Python virtual environments, `tela.exe` / `llama-server.exe` binaries, local databases (`workbench.sqlite3`), logs, and private media projects are intentionally excluded. See [video_gen.md](video_gen.md) and `scripts/download_*.ps1` for model filenames and setup references.

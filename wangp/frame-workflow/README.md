# H3 分镜与 Agent 创作工作台 (v2.1)

本工作台位于 `D:\Projects\video_gen\wangp\frame-workflow`，由 Servy 托管为 `WanGP 工作台` Windows 服务，默认页面地址为 `http://127.0.0.1:7862/`。所有视觉理解、提示词写作、视频/音频渲染与成片拼接均在本机离线完成。

## 服务依赖与端口（Servy 托管）

- **H3 分镜工作台（`WanGP 工作台`）**：`http://127.0.0.1:7862`（Servy 通过 `launcher.py --web-only --no-browser` 启动，日志位于 `D:\Projects\video_gen\services\logs\WanGP-Workbench\`）。
- **Tela 后端（默认加速引擎）**：`http://127.0.0.1:8765`（本地网关 `D:\Projects\video_gen\tela\tela_gateway.py` 托管内部 `tela.exe serve 18765`，默认懒加载闲置 0 显存，支持跨模式自动热切、`/free` 软/硬释放与 `/v1/videos/{id}/cancel` 强制中断；日志位于 `D:\Projects\video_gen\services\logs\Tela\`）。
- **WanGP 后端（可选原版引擎与原版 Writer）**：UI `http://127.0.0.1:7863`、MCP `http://127.0.0.1:8001/mcp`（由 `WANGP_WORKBENCH_WEB_PORT=7863`、`WANGP_WORKBENCH_MCP_PORT=8001`、`WANGP_WORKBENCH_CONFIG=D:\Projects\video_gen\wangp\frame-workflow\validation-runtime\wgp_config.json` 覆盖；日志位于 `D:\Projects\video_gen\services\logs\WanGP\`）。**当项目选择 `TELA H3 + 本机原生高速 Writer + 27B/9B VLM` 时，全流程不强依赖 WanGP（WanGP 离线也可完整运行）**。
- **ComfyUI（独立保留）**：`http://127.0.0.1:8188`（保留原 W6A8 工作流，并新增 `MiniMax H3 TELA` 4 套工作流；日志位于 `D:\Projects\video_gen\services\logs\ComfyUI\`）。

> 提示：不要再双击旧的 `start.cmd` 另起一套端口为 7860/8000 的重复进程，日常直接访问 `http://127.0.0.1:7862/` 即可。

## v2 核心能力

### 1. 连图成片模式（Phase A 全面补强）
- **升级本地 27B 视觉大脑**：默认采用 `Qwen3.8-27B-Uncensored`（`IQ3_S` `11.72 GiB` + `vision-f16` `0.86 GiB`，`--override-kv qwen35.nextn_predict_layers=int:0` 完整激活 64 层，峰值显存 ~14.8 GiB），1024px 高清读图 + 强制先视觉观察（`observation`）后决策；保留 `Qwen3.5-9B` 与 `WanGP 4B` 作为轻量/备用选项。
- **原生高速 H3 Writer**：完整移植 WanGP 的 MiniMax H3 FL2VA（3 段 + 首尾帧对齐行）与 Ref2VA（6 段）提示词规范至 [native_writer.py](native_writer.py)，在同一次热启动 `llama-server` 会话内单阶段直出，单段耗时从 ~120 秒降至 ~7–14 秒（提速 8×–15×）；同时保留 `WanGP 原版 Writer` 为可切换兼容选项。
- **全局故事圣经（Pass 0）+ 跨全序列参考 + 3–10 秒可变时长**：先用编号拼图总览全序列与全局剧情/风格要求，自动生成中文故事梗概、视觉一致性圣经、关键锚点帧，以及当散图没有有效文件夹名（如 `001`、`IMG_001`）时自动生成中文项目标题；解除参考图相邻 3 帧限制，支持引用全序列任意帧，每段时长支持 3–10 秒（对齐 H3 `73–226` 帧网格）AI 自动配速或手动微调。
- **完整项目管理**：支持「当前步后暂停」与「立即停止」（直接终止 VLM / TELA 子进程释放显存并保留已完成分镜）、行内改名、带二次确认的彻底删除（含「立即停止并删除」一键流程与 SQLite 级联 + 磁盘目录清理）。

### 2. Agent 模式（v2.1 极简多模态对话 + 行内 `@` 引用）
- **单栏极简创作框与零弹窗上传**：点击左侧 `+` 直接打开系统文件选择器，也支持将图片、视频或音频直接拖入或粘贴（`Ctrl+V`）至输入框；已上传素材自动归一化并紧凑陈列在输入框顶部托盘（图片缩略图、视频自动抽 3 帧给 VLM + 转码 24fps 参考片、音频标准化 48kHz 立体声，支持单删与一键「清空素材」）。
- **行内 `@` 胶囊与三层语义翻译（[agent_director.py](agent_director.py) / [agent.js](ui/agent.js)）**：在输入框键入 `@`（或点击底栏 `@` / 点击托盘素材）弹出光标锚定模糊筛选列表，插入带微缩图的原子化文件名胶囊；发送前后端自动翻译为带模态与资产 ID 的显式锚点送入本地 `Qwen3.8-27B`，自动映射为 MiniMax H3 首尾帧（`fl2v`）、主体/场景参考图（`ref2v_image`）、运镜参考视频（`ref2v_video`）及音色参考/原声绑定（`audio_mode`）。
- **对话内嵌分镜确认卡与 `⚙ 创作设置` 浮层**：分辨率、画幅、声音开关、TELA Spark 与音频淡化收拢至底栏 `⚙ 创作设置` 浮层（首次出片前随时可改）；每轮对话输出精简分镜确认卡（点击「微调」可展开手工修改模式、3–10 秒时长、衔接上一镜尾帧、台词与单镜重 Roll），确认后点击「🎬 开始生成全片」触发本地原生 Writer 与 TELA 渲染合片。

## 数据与日志
- `workbench.sqlite3`（WAL 模式）保存所有连图项目与 Agent 项目快照、分镜、候选版本和阶段遥测；只读排查请使用 `sqlite3.connect(Path(db).as_uri() + '?mode=ro', uri=True)`，不要直接调用 `History.initialize()`。
- 本地 VLM 推理日志位于 `planner-runtime.log`。

## 自动化回归测试

使用迁移后的虚拟环境运行全部 5 套隔离测试（均使用模拟后端与真实 FFmpeg，不改动生产项目）：

```powershell
D:\Projects\video_gen\wangp\venv\Scripts\python.exe test_workflow.py
D:\Projects\video_gen\wangp\venv\Scripts\python.exe test_import_queue.py
D:\Projects\video_gen\wangp\venv\Scripts\python.exe test_tela_backend.py
D:\Projects\video_gen\wangp\venv\Scripts\python.exe test_workbench_v2_phase_a.py
D:\Projects\video_gen\wangp\venv\Scripts\python.exe test_agent_director.py
```

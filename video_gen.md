# 本地视频生成：ComfyUI、WanGP、TELA 与工作台总览

整理日期：2026-12-15，北京时间（最初整理：2026-12-10）。本文将 ComfyUI、WanGP、TELA 与工作台以及前置硬件评估合并，供后续开发、维护和新对话续接。默认维护 Markdown；不以旧 Word 文档为唯一交接入口。

> **2026-12-15 工作台 v2.3 升级摘要（格斗快切、特写互动与关键帧定妆流）**：不新增第 3 个顶层标签，直接在现有 `✦ Agent 模式` 内完成 4 项面向近身格斗与情感特写还原的核心升级并通过全部 5 套自动化测试：① **关键帧定妆流**（先由单次热启动 VLM 编排英文定妆图提示词、再调用 TELA `/v1/images/edits` 经 `MiniMax-H3-Image INT8` + `Ostris 2D Image VAE` 出高画质首/尾帧定妆图，支持批量首帧、单镜首/尾帧抽卡预览与采纳，双端定妆或勾选纯 FL2V 锁定时自动切 `FL2VA 8步` 过渡；未下载完 `H3-Image` 时自动平滑降级为 `Ref2VA` 单帧）；② **Ref2V 强动作档位**（`tela_ref2v_profile` 新增 `balanced` AnyFlow 2.0 6 步 `euler` 与 `pika` Pika H3 Flex 6 步 `lcm`，并保留 `fast` 4 步 Turbo 与 `hq` 20 步无 LoRA `euler`，未就绪权重自动降级并前端标明）；③ **轻量导演预设**（`director_preset`：`general` / `combat` 格斗快切 [3–4s 单镜短切、65%+ 构图、0s 硬切] / `closeup` 特写互动 [清晰眼神表情与稳态触碰]）；④ **参考视频自定义起止裁切**（`ref_video_start` / `ref_video_end` 秒数输入，可直接从长格斗参考视频精准切片 3–4 秒单招式）。注：代码改动已落盘且全部自动化测试通过，待 `download_v23_models.ps1` 完成余下权重并由管理员运行 `scripts\run_restart_tela_and_workbench_as_admin.cmd` 同时重启 `Tela` 与 `WanGP 工作台` 后生效。

> **2026-12-13 工作台 v2.2 管线修复摘要**：针对 Agent 模式「多角色/场景参考 + 视频续写 + 高画质 20 步 + 尾帧衔接」实测暴露的 4 项问题完成修复并通过全部 5 套自动化测试：① `ref_image_assets` 单镜上限由 3 扩至 **6**（超限平滑截断不报 422），避免多角色三视图挤掉对手/场景图；② 视频素材导入自动提取精准尾帧（`assets/{id}.end.png`），新增 `start_from_video_end`（以原视频尾帧作首帧续写）、`ref_video_trim`（`head` 12s / `tail` 6s 末尾片段）与 `ref_video_mute`（参考视频静音去音轨，杜绝原视频杂音串台），并在前端微调抽屉开放切换；③ `tela_ref2v_hq`（20 步无 LoRA Ref2VA）采样器由 `res_multistep` 校正为官方基础模型匹配的 **`euler`**，且设置浮层勾选 HQ 不再强制关闭 Spark；④ 开启 `chain_prev_last_frame` 的后续镜头在渲染链路中自动**延迟至前镜产出真实尾帧 `chains/chain-XXX.png` 后再由 VLM 看图编译 Writer**（`chained_unseen=False`），彻底消除盲写首帧导致的第 0 秒跳切。注：Python 后端改动已落盘待管理员重启 `WanGP 工作台` 服务生效。

> **2026-12-12 重大变更摘要**：已完成全目录收拢至 `D:\Projects\video_gen\`、Servy 3 服务迁移与第 4 服务 `Tela`（`127.0.0.1:8765`）安装、ComfyUI 新增 `tela_comfyui` 节点与 4 套对齐 WanGP 模式的 TELA 工作流（完整保留旧非 TELA 工作流与 W6A8 模型），以及 **工作台 v2（Phase A + Phase B）全面升级**：
> - **Phase A**：升级本地 VLM 为 `Qwen3.8-27B-Uncensored`（`IQ3_S` + `vision-f16`，完整 64 层，1024px 观察先行）、移植 WanGP H3 Writer 为本机 `llama-server` 原生高速 Writer（提速 **8×–15×**，约 7–14 秒/段，搭配 TELA 时彻底解耦 WanGP 强依赖；保留 WanGP 原版 Writer 备选）、新增 Pass 0 全局故事圣经（Story Bible）与通用散图自动中文命名、支持 3–10 秒单段可变时长与全序列任意帧参考、新增「立即停止」（含 TELA `/v1/videos/{id}/cancel` 强制中断）、「彻底删除项目」与行内改名。
> - **Phase B**：新增「即梦式」多模态 **Agent 导演模式**，支持 0 素材纯文本或图片/参考视频/参考音频自由混排、多轮自然语言对话编排与手工编辑分镜表、单段混排 `t2v`/`fl2v`/`ref2v_image`/`ref2v_video`、跨段自动尾帧衔接（`chain_prev_last_frame`）与可选 0.25 秒音频交叉淡化合片。

## 目录

- 1 项目关系、证据和约束
- 2 前置工作：机器评估与硬件取舍
- 3 项目一：MiniMax H3 / ComfyUI 本地环境
- 4 项目二：WanGP 推理与 Writer 服务
- 5 项目三：图片到成片工作台
- 5.1 工作台执行流程、队列与界面状态
- 5.2 工作台代码地图、数据与版本记录
- 6 工作台技术选型与当前生成参数
- 7 已完成的 Writer、声音与素材体验修复
- 8 历史中断、错误传播与等待限制
- 9 三个服务的 Servy 托管与运维
- 10 已有验证与 WanGP 工作台性能基线
- 11 后续待办与 TELA 接入评估
- 12 当前部署快照与下一次开始工作的顺序
- 13 资料索引与文档维护

## 1 项目关系、证据和约束

四个本地服务共用一台 Windows 机器的同一张 GPU（RTX 4070 Ti SUPER 16 GB），按需顺序调用，不应并发跑重负载生成：

| 项目 / 服务 | 定位 | 已做工作的重点 | 当前位置与入口（已收拢至 `D:\Projects\video_gen`） |
| --- | --- | --- | --- |
| MiniMax H3 / ComfyUI | 本地可视化工作流环境，保留原有 W6A8 工作流并新增 4 套 TELA 工作流 | 便携环境、量化权重、原 `MiniMax H3`（W6A8）工作流完整保留；新增 `tela_comfyui` 自定义节点与 `MiniMax H3 TELA` 4 套对齐 WanGP 模式工作流 | `D:\Projects\video_gen\comfyui`；`http://127.0.0.1:8188` |
| WanGP | 可选原版 H3 推理与原版 4B Writer 后端，也可手工使用 | 本地 Python 虚拟环境（已无损重定位）、模型配置、4B Writer、MCP API 2.1、H3 FL2VA / Ref2VA（INT8 ConvRot + PDD） | `D:\Projects\video_gen\wangp`；UI `http://127.0.0.1:7863`，MCP `http://127.0.0.1:8001/mcp` |
| Tela H3（新服务） | 共享本地 TELA 加速推理网关（托管 `tela.exe v0.5.19`） | 零拷贝硬链接复用 WanGP 两份 INT8 ConvRot DiT（`:fold` 融合 Turbo LoRA）+ `qwen3vl_32b_minimax_h3_int4.safetensors`（`text=w4a8`）；懒加载闲置 0 显存，支持跨模式热切、软/硬 `/free` 与 `/v1/videos/{id}/cancel` 立即中断 | `D:\Projects\video_gen\tela`；`http://127.0.0.1:8765`（内部 `tela.exe serve` 监听 `18765`） |
| WanGP 工作台（v2） | 全本地多模态分镜与 Agent 导演创作工作台（双引擎） | **连图成片**（Pass 0 全局故事圣经 + 自动命名 + 27B/9B/4B + 3–10s 变长 + 全序列参考 + 立即停止/删除/改名）+ **Agent 导演（即梦式）**（图/视频/音频混排 + 多轮对话分镜 + 尾帧衔接）+ 原生高速 Writer / WanGP 原版 Writer + TELA / WanGP 双引擎 | `D:\Projects\video_gen\wangp\frame-workflow`；`http://127.0.0.1:7862` |

当前推荐主流程为：**工作台（连图成片 / Agent 导演）→ 本机单次热启动 `Qwen3.8-27B-Uncensored`（全局故事圣经/导演对话 → 1024px 分镜规划 → 原生高速 H3 Writer，全程单次加载 0 秒重载，结束后释放 100% 显存）→ TELA H3 顺序生成（含可选尾帧衔接）→ FFmpeg 拼接**（全程弱依赖 WanGP；可随时在界面切换回 `WanGP 原版 Writer` 或 `WanGP H3` 引擎）。ComfyUI 为独立保留的可视化工作流入口。

### 1.1 本次使用了哪些证据

- 已通过 `read_thread` 读取「评估机器运行 MiniMax H3」，包括硬件核查、可运行性、升级讨论及最终预算取舍。
- 已两次尝试读取「在 Windows 本地跑 MiniMax H3」，接口均报告 durable 主机不可用，因此未能在本次重新读取原会话全文。这部分依据本对话开头的明确交接、已保存验证结果以及本机文件、模型和日志还原；缺少证据的结论不补写为“已完成”。
- 本对话覆盖工作台开发、Servy 托管、声音与失败修复、导入反馈及队列改动、性能分析，以及 TELA 调研。
- 本次只读核对了项目文件、配置、模型目录、ComfyUI 工作流和采样 CSV。运行状态快照来自 2026-12-10 本对话的只读检查，随时可能变化。
- “文件存在”“工作流已保存”“执行日志成功”“真实成片已验收”是不同证据等级。本文会分别注明，不将文件存在直接等同于功能跑通。

### 1.2 持续有效的用户约束

- 全本地推理，仅使用这台机器的 GPU，不上传私人素材，不使用云生成。早期评估会话曾提到云端高分辨率路线，但后续明确约束已收敛为全本地，不能沿用旧建议擅自调用云端。
- 不改显卡驱动、系统安全设置或 BIOS。改代码前后尽量不影响在途任务；先核实服务和队列，再安排重启或 GPU 验证。
- 最终提示词策略（2026-12-12 按用户批准升级）：默认使用移植自 WanGP H3 规范的本机 `llama-server` 原生高速 Writer（单阶段多图直出，保留 `WanGP 原版 Writer` 作为兼容开关）；先完成所有分镜规划与所有 Writer 改写并彻底释放 VLM 显存，再顺序生成视频，最后拼接。
- 不擅自增加视频生成短超时，不以盲目自动重试掩盖错误。当前代码中已有的等待和恢复逻辑在后文按实际记录，不代表可以继续任意加重试。
- 不使用 Python 自制文件管理器或自定义原生文件选择桥。导入保持普通文件选择和文件夹拖入的统一逻辑。
- 交付说明具体文件、改动、验证结果、生效状态和限制；使用“耗时”。不绕过权限拒绝。

## 2 前置工作：机器评估与硬件取舍

### 2.1 已确认的硬件基础

| 项目 | 历史核查结果 | 对本地 H3 的影响 |
| --- | --- | --- |
| 系统 | Windows 11 Pro，<LOCAL-PC> | 已采用 Windows 原生环境，无需为现有部署改用 WSL |
| GPU | RTX 4070 Ti SUPER，16 GB；nvidia-smi 总量 16,376 MiB | 需要量化、分阶段加载及部分权重卸载；显存限制可驻留模型与长片空间 |
| CPU | Intel i5-13400F | 初期不作为优先升级项，后续采样主要受 GPU 推理影响 |
| 内存 | 32 GB，2×16 GB DDR4-3200 | 模型卸载时容易逼近物理内存上限；不是“完全不能跑”，但可能受分页影响 |
| 主板 | MSI MAG B660M MORTAR WIFI DDR4 | 原会话确认 4 槽、当前使用两槽；未实施内存升级 |
| 内存型号 | 威刚 XPG 威龙 Z1 白色，`AX4U320016G16A-BWZ1` | 历史核查信息，购买前仍需重新确认兼容性和当前装机情况 |
| 磁盘 | 初期 D 盘约 699 GiB 空闲，C 盘较紧 | 模型、缓存和应用主要放 D 盘；该数值不是当前剩余容量 |

原评估结论：现有机器可以运行量化 H3，先做短片再扩大尺寸和时长；原版大权重不能按“全部装进 16 GB 显存”的方式部署。早期给出的同款显卡社区耗时只是外部参考，不能代替本机测试。

### 2.2 已讨论、尚未实施的升级

- 64 GB 内存用于增加模型卸载余量、减少分页和卡顿；不能承诺单靠加内存就同比缩短 GPU 采样耗时。后续真实采样已进一步证明内存压力明显，见性能记录。
- 24 GB / 32 GB 显卡可以容纳更多权重和采样空间，但用户认为价格过高，当前策略仍是使用现有 4070 Ti SUPER。没有进行显卡采购或更换。
- 电源型号、机箱净空和完整散热配置没有形成足够核查记录；没有据此更改电源、散热器或系统设置。
- 后续观测到显卡高温，应将显卡散热、机箱风道与 CPU 散热分开判断；没有足够 CPU 温度证据支持必须更换 CPU 散热器。

## 3 项目一：MiniMax H3 / ComfyUI 本地环境

### 3.1 部署与运行方式

已存在完整 NVIDIA 便携环境（2026-12-11 已从 `D:\MiniMax-H3` 收拢迁移）：

- 根目录：`D:\Projects\video_gen\comfyui`。
- 便携包：`D:\Projects\video_gen\comfyui\ComfyUI_windows_portable`；嵌入式 Python 位于 `python_embeded\python.exe`，不复用 WanGP 的虚拟环境。
- ComfyUI 应用与模型分别在便携包下的 `ComfyUI`、`ComfyUI\models`；原有 `MiniMax H3` 用户工作流与 W6A8 权重完全保留未修改。
- 新增自定义节点：`ComfyUI\custom_nodes\tela_comfyui`（零第三方依赖，包含 `TelaServerConfig`、`TelaRefs`、`TelaVideoRender`、`TelaImageRender`、`TelaFreeVRAM`，输出原生 ComfyUI `VIDEO` 直连 `SaveVideo`）。
- 新增 4 套对齐 WanGP 模式的中文 TELA 工作流（同时保存于 `D:\Projects\video_gen\comfyui\workflows\tela\` 与 `ComfyUI\user\default\workflows\MiniMax H3 TELA\`）：
  1. `TELA-01-T2V-文生视频.json`（FL2VA INT8 + 8 步 Turbo `:fold` + Spark 开）
  2. `TELA-02-FL2V-首尾帧图生视频.json`（支持单首帧、首尾帧过渡、同图无缝循环）
  3. `TELA-03-Ref2V-参考图与首帧生视频.json`（Ref2VA INT8 + 4 步 Turbo `:fold`，支持多参考图 + 可选首帧 + 可选参考音频）
  4. `TELA-04-Ref2V-参考视频生视频.json`（Ref2VA INT8 + 4 步 Turbo `:fold`，`LoadVideo` 直连参考视频 + 可选参考图/音轨）
- 当前由 Servy 的 `ComfyUI` 服务托管，模型按任务加载。

### 3.2 已落地的主要模型与组件

以下清单来自本次只读目录检查，仅列 H3 相关核心文件，不代表完整模型资产清单。

| 类型 | 已存在的文件 | 大小约值 |
| --- | --- | --- |
| FL2VA W6A8 | `minimax_h3_fl2va_pruned_w6a8.safetensors` | 15.98 GB |
| Ref2VA W6A8 | `minimax_h3_ref2va_pruned_w6a8.safetensors` | 15.98 GB |
| FL2V Turbo | `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` | 1.96 GB |
| Ref2V Turbo | `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors` | 1.96 GB |
| H3 文本编码器 | `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | 15.69 GB |
| 视频 VAE | `minimax_h3_video_vae_int8_convrot.safetensors` | 2.81 GB |
| 音频 VAE | `minimax_h3_audio_vae_fp32.safetensors` | 0.61 GB |

大小使用十进制 GB；磁盘文件大小不等于运行峰值显存或内存。文本编码器文件名含 NVFP4，不代表本机 4070 使用了 TELA 的 Blackwell 专用 NVFP4 加速路径。

当前自定义节点目录只列到缓存目录，主要 H3 节点出现在现有 ComfyUI 工作流中；没有证据表明已经安装 TELA 或 Mie-Tela 节点。

### 3.3 已保存的工作流

工作流目录：`D:\MiniMax-H3\workflows`。

| 文件 | 已核对的配置 | 证据边界 |
| --- | --- | --- |
| `T2V-orange-tabby.json` | FL2VA W6A8，FL2V 8 步 Turbo LoRA；864×480，124 帧 | 保存的本地适配文生视频工作流；有同名资源采样 CSV |
| `T2V-orange-tabby-1280x736.json` | 同类模型和 LoRA；1280×736，124 帧 | 保存的较大画布版本；有同名采样 CSV |
| `I2V-orange-tabby.json` | FL2VA W6A8；640×352，124 帧；图生视频入口 | 已保存配置；不以文件名推断每个版本的最终验收情况 |
| `R2V-reference-image.json` | Ref2VA W6A8，Ref2V 4 步 Turbo LoRA；640×352，124 帧 | 已保存参考图路线 |
| `R2V-reference-video.json` | 同类 Ref2VA 配置，参考视频输入；640×352，124 帧 | 曾出现输入视频校验失败，不能仅凭保存工作流就判定完全通过 |
| `official-i2v.json` | 官方模板保存，引用 INT8 主模型；1344×768，73 帧 | 与当前 W6A8 文件清单不同，使用前应重新选本机实际存在的权重 |
| `official-r2v.json` | 官方模板保存，引用 INT8 Ref2VA；1344×768，124 帧 | 同上，模板存在不等于所有引用路径有效 |

根目录还保留 `video_minimax_h3_t2v.json`、`orange-tabby-rain.json` 和下载的便携安装包。改动实验工作流时应保留原模板，避免把模板和生产配置混为一份。

### 3.4 已记录的执行、失败与资源测试

`comfy.stderr.log` 包含多次“Prompt executed in … seconds”成功执行记录，说明不是仅安装未运行；但这些记录没有完整地与每个工作流、分辨率及请求 ID 逐条对应。不能将某个最短耗时当成 H3 720p 稳定速度，也不能直接与后续 WanGP 的 300 秒中位数横向排名。

本次重新统计现存 CSV，得到：

| 历史 CSV | 样本数 | 整机内存峰值 | 整卡显存峰值 | GPU 温度峰值 |
| --- | ---: | ---: | ---: | ---: |
| `storm-fleet-benchmark-20261204T145419Z.csv` | 85 | 26.68 GiB | 15,565 MiB | 未记录 |
| `orange-tabby-1280x736-benchmark-20261204T151040Z.csv` | 165 | 28.51 GiB | 15,712 MiB | 85℃ |
| `orange-tabby-864x480-benchmark-20261204T151404Z.csv` | 78 | 27.64 GiB | 15,565 MiB | 84℃ |

三份 CSV 的 phase 只有 before、after，没有明确的完整推理阶段边界；采样 elapsed 不能直接用作纯生成耗时。采样也可能包含服务缓存、其他系统程序与阶段切换，不能等同于单个模型独占资源。

已发现的历史问题：

- `resolution-test.stderr.log` 记录 `ASSETS_STARTUP_FAILED: in_use`，同一个 `ComfyUI\user\comfyui.db` 已由另一个 ComfyUI 使用。它证明那次重复启动遇到了数据库锁，不是显存不足的直接证据；当前已由单个 Servy 服务托管，不应再随意双击启动第二份。
- `comfy.stderr.log` 记录 LoadVideo 对输出目录中的 `h3-t2v-tabby_00002_.mp4` 校验失败，输出被忽略。使用参考视频路线前，要确认素材存在、路径类型和视频可读性；本次未重新提交任务验证。
- 旧日志记录 Triton backend 不可用且被禁用，但仍有其他后端和成功执行记录。不能将该提示单独视为整个部署失败；也没有在本次安装新依赖。

ComfyUI 当前待办：保留可工作的 W6A8 / Turbo 配置；如需作为对照后端，重新用安全合成素材固定版本、模型、步数、尺寸、帧数及冷热状态，建立带请求 ID 的基准，再讨论速度差异。

## 4 项目二：WanGP 推理与 Writer 服务

### 4.1 已完成的部署与本地化

- 应用：`D:\Projects\video_gen\wangp\app`；Python：`D:\Projects\video_gen\wangp\venv\Scripts\python.exe`（2026-12-11 从 `D:\WanGP` 迁移后已修复 `pyvenv.cfg`、11 个脚本、93 个 `uv.Trampoline` `.exe` PE 资源、NTFS 目录联接及 `showrunner\config.json`）。
- 权重主要位于 `D:\Projects\video_gen\wangp\app\ckpts`，LoRA 位于 `app\loras`；两份 INT8 ConvRot DiT（`MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors` 与 `MiniMax-H3-Ref2VA-pruned_rank8_int8_convrot.safetensors`）已通过 NTFS 硬链接零拷贝共享给 `D:\Projects\video_gen\tela\models\diffusion_models\`。
- 当前专用服务使用 `--offline --config D:\Projects\video_gen\wangp\frame-workflow\validation-runtime`，仅监听 127.0.0.1（UI 7863、MCP 8001），MCP API 2.1；未开放公网生成入口。
- 历史主要使用 WanGP v20.41 开展开发与验收；版本敏感结论应再查实际服务源码和日志，不能把 12 月 9 日在线查询到的上游 v21.01 当成本机已升级版本。
- Writer 本机配置已调整为 Qwen3.5 4B，后续工作台通过其真实 Gradio 事件链调用；历史遇到“切 4B 后仍查找 27B”的情况，当前应以两个配置文件和运行服务实际状态核对，不能只看 UI 选项。

### 4.2 本机已存在的核心 H3 文件

| 文件 | 当前证据 | 注意事项 |
| --- | --- | --- |
| `MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors` | 本次目录核对，约 21.06 GB | 与 ComfyUI 的 W6A8 文件不同 |
| `MiniMax-H3-Ref2VA-pruned_rank8_int8_convrot.safetensors` | 本次目录核对，约 21.06 GB | 早期交接曾提及缺失，本次已存在，不能继续沿用旧缺失结论 |
| `minimax_h3_fl2va_pdd_8step_heads_bf16.safetensors` | 本次目录核对，约 44.05 MB | 独立 PDD 输出头，不等于完整主模型 |
| `minimax_h3_ref2va_pdd_8step_heads_bf16.safetensors` | 本次目录核对，约 44.05 MB | 文件存在不代表当前工作台 Ref2VA 已启用 PDD |
| `MiniMax-H3-audio_vae_fp32.safetensors` | 本次目录核对，约 605.43 MB | 文件命名及大小与 ComfyUI 版本略有差异，不按同名直接覆盖 |
| 视频 VAE、H3 编码器、PDD LoRA 等 | 前序只读盘点及模型定义有记录 | 非完整清单，实施新后端前应重新检查精确路径、版本和兼容性 |

当前配置为 profile 4、INT8 量化、自动 attention，并通过卸载适配 16 GB 显存。后续工作台的 FL2VA PDD 8 步和 Ref2VA 20 步映射详见技术选型，不能将“磁盘上已有 Ref2VA PDD heads”写成已启用 8 步 Ref2VA。

### 4.3 与工作台的边界

WanGP 提供模型、Writer、工作区和推理 API；工作台负责项目管理、图片排序、业务状态、分段版本、排队与成片流程。Writer 污染、声音指令和任务恢复涉及两侧交互，不能简单归为视觉模型效果问题。

WanGP MCP 接入包括工作区分配、素材上传、参数预检、异步提交、request_id / job_id 保存、轮询及媒体下载。恢复时应先查原请求，避免仅凭工作台连接超时就重发一个视频任务。

WanGP 手动任务与工作台共用同一 GPU。工作台检测到 WanGP 队列占用会等待，但没有覆盖 ComfyUI 的跨服务统一 GPU 锁。Servy 同时运行三个服务，不意味着可以同时进行三路模型生成。

## 5 项目三：图片到成片工作台

工作台是后续开发最多的自建项目。目标是 N 张有序图片自动形成 N−1 段，并支持用户查看和修改分镜、最终提示词、每次视频版本及成片记录。核心实现位于 `D:\WanGP\frame-workflow`。

以下各节合并现有工作台详细交接，保留具体参数、文件、故障证据和生效状态；避免另依赖一份只有 WanGP 名称的文档。


## 5.1 工作台执行流程、队列与界面状态

正常生成流程：导入图片 → 创建 N−1 段分镜 → 全部分镜规划 → 全部 Writer 改写 → 素材上传至本机 WanGP 工作区 → 逐段预检及生成 → 下载并检查视频 → 拼接成片。仅生成提示词模式在 Writer 完成后结束。

分镜模型选择首尾帧、首帧、Ref2VA 或纯文生视频，并输出基础提示词、起止图和参考图角色。不确定的分镜进入 review，由用户确认后继续。新项目默认相邻两张图形成一段，用户可以修改实际路线和素材角色。

### 新版创建、排队与双引擎设计：已在线生效（2026-12-12）

- `/api/capabilities` 已返回 `{"reserved_imports": true, "tela_backend": true}`，持久预约导入、排队面板与双引擎界面均已在线生效。
- 点击生成后立即显示提交反馈，先通过 `POST /api/projects/reserve` 建立持久项目（持久化 `video_backend` 与 `tela_spark`），再进入准备提交、上传图片、处理图片状态。
- `POST /api/projects/{id}/uploading` 标记上传；`POST /api/projects` 携带 `reserved_id` 完成导入。导入未完成前禁止开始生成；失败保留项目及错误，允许重新上传。
- 导入成功后进入 `queued`，`dispatch` 按 `requested_at` 串行执行（最大并发 1）。
- 双视频引擎：`WanGP H3 · 默认`（新建项目默认）与 `TELA H3 · 加速`（可选勾选 Spark 稀疏注意力）。选择 TELA 时仍严格执行全量本地分镜 → 全量 WanGP 4B Writer 改写 → 卸载 WanGP 闲置模型 → TELA 逐段渲染 → 结束后硬释放 TELA 显存与内存 → FFmpeg 拼接；任意分镜均支持跨引擎重 Roll（`用 TELA 重 Roll` / `用 WanGP 重 Roll`）对比并采纳候选。

### 状态含义与调度边界

项目主要状态：preparing、uploading、importing、draft、queued、waiting、planning、writing、rendering、joining、review、paused、error、prompts、done。分段主要状态：draft、planned、ready、rendering、done、review、error。具体显示由前端标签映射。

分段“正在规划/改写/生成”显示由项目 phase 与未结束的对应 span 推导，并突出当前分段，避免 Writer 正在工作时卡片仍只显示“已规划”。界面段号从 1 开始，内部 clip.index 从 0 开始。

单 worker 只约束本工作台。WanGP 手动任务会触发等待队列空闲；ComfyUI 是独立服务，尚无跨三个服务的统一 GPU 锁。不要同时从其他入口启动重任务。

## 5.2 工作台代码地图、数据与版本记录

`项目根目录：D:\Projects\video_gen\wangp\frame-workflow`

| 文件 | 维护职责 |
| --- | --- |
| server.py | 本机 API、连图预约导入、Agent 多模态项目/素材（含一键清空）/带 `mentions[]` 对话/分镜/渲染接口、立即停止（`/stop`）、彻底删除（`DELETE`）、行内改名与渲染前动态配置修补（`PATCH`）、FIFO 调度、双引擎与独立就绪健康态。 |
| vlm_runtime.py | 统一本地 `llama-server.exe` 热会话管理（默认 `Qwen3.8-27B-Uncensored` 完整 64 层 `--override-kv qwen35.nextn_predict_layers=int:0`，保留 `Qwen3.5-9B`）、1024px 高清编码、编号故事板拼图生成与即时取消强杀。 |
| native_writer.py | 移植自 WanGP 的 MiniMax H3 FL2VA（3 段+对齐行）与 Ref2VA（6 段）原生高速单阶段 Writer，支持连图与 Agent 多模态（含尾帧衔接 `<Picture 1>` 预留）及格式自动校验重试。 |
| media_assets.py | Agent 模式多模态素材管理（图片/视频 3 帧采样+24fps 参考转码/音频 48kHz 标准化、`@Picture/@Video/@Audio` 编号重排）及 FFmpeg 精准尾帧提取（`extract_last_frame`）。 |
| agent_director.py | 多模态 Agent 对话编排引擎（`translate_user_mentions` 行内 `@` 胶囊三层翻译、`AgentStoryboard`/`AgentShot` 契约、容错资产 ID 解析、未改镜头成果保留合并）。 |
| workflow.py | 单次热启动 VLM 串跑 Pass 0/1/2 与 Agent 对话、弱依赖 WanGP 探测与礼让、TELA/WanGP 显存交接、自动尾帧衔接渲染、立即停止清理、候选版本、拼接（含可选音频交叉淡化）及错误传播。 |
| planner.py | Pass 0 全局故事圣经（`StoryBible`）+ 通用名自动中文命名 + 1024px 观察先行分镜（`Plan.observation`、`seconds` 3–10s、全序列跨帧参考）与 WanGP 参数映射。 |
| writer.py | 保留的 WanGP 原版 Writer Gradio 事件链兼容模块、音频简要指令（`audio_brief`）、闲置模型卸载及来源核对。 |
| engine.py | WanGP MCP 客户端、图片处理、3–10 秒 H3 帧数网格（`73..226` 帧）、FFmpeg / FFprobe、媒体下载与变长/交叉淡化拼接。 |
| tela_engine.py | 本机 TELA HTTP 异步客户端（`127.0.0.1:8765`），支持连图 4 路线与 Agent 多模态（图/视频/音频/尾帧）载荷构建、提交/轮询/下载、`/free` 与 `/v1/videos/{id}/cancel`。 |
| history.py | SQLite 初始化、项目与分段快照、takes、阶段 spans、资源 samples、Agent 删镜同步及事务级联 `delete()`。 |
| telemetry.py | 阶段计时、整机内存和整卡显存、GPU 利用率及温度采样。 |
| ui/ | `index.html`、`workflow.js`、`agent.js`、`style.css`、`h3-presets.json`；提供「连图成片」与「✦ Agent 模式」双工作区、单栏极简对话流、零弹窗素材托盘、行内 `@` 胶囊编辑器、`⚙ 创作设置` 浮层、内嵌分镜确认卡及立即停止/删除/改名。 |
| test_*.py | 5 套隔离自动化测试：`test_workflow.py`、`test_import_queue.py`、`test_tela_backend.py`、`test_workbench_v2_phase_a.py`、`test_agent_director.py`。 |

workbench.sqlite3 是当前项目记录库；projects/{项目ID}/ 保存规范化图片、原图、分段媒体和不同版本成片。旧 project.json 仅作为历史迁移来源，不能当成当前数据库的替代品。

数据库表：projects 保存完整项目 snapshot；shots 以 project、shot 为联合主键；takes 保存每次候选；spans 保存阶段起止、耗时和错误；samples 关联 span 保存资源快照。数据库时间为带时区的 UTC，向用户展示时换算北京时间。

每个 take 固化 prompt、writer、plan、seed、settings、request_id；后续记录 job_id、媒体和错误。重 Roll 保留最终提示词、生成新种子；采用候选后更新 selected_take，并在全部分段可用时重新拼接。成片使用 final-{随机ID}.mp4，保留历史 films。

只读检查使用 sqlite3.connect(Path(db).as_uri() + '?mode=ro', uri=True)。不要为查状态初始化 History：initialize() 会修改未结束 span，并执行迁移。备份应使用 SQLite backup API，或在服务停止后连同媒体完整备份；WAL 活跃时不要仅复制单个数据库文件。

## 6 工作台技术选型与当前生成参数

| 层次 | 当前选择及作用 |
| --- | --- |
| 前端 | 原生 HTML、CSS、JavaScript；本机页面、文件输入、多图排序、拖入文件夹、项目记录及分段预览。 |
| API 与调度 | Python、FastAPI、Uvicorn、asyncio；单进程应用内 worker 串行调度，尚未采用 Redis/Celery 等独立队列。 |
| 视觉分镜 | Qwen3.5-9B-Q4_K_M.gguf、mmproj-F16.gguf、llama-server.exe；另有 WanGP 本机 4B 视觉检查备选路线。 |
| 提示词改写 | WanGP 自带 Writer，经本机 Gradio HTTP 事件链调用。当前配置校验要求 qwen35_4b。不是依靠 Computer Use 点击生产页面。 |
| 视频生成 | WanGP MiniMax H3；MCP API 2.1 负责工作区、素材、预检、提交、轮询和媒体下载。 |
| 媒体处理 | Pillow 规范化图片；FFmpeg / FFprobe 拼接、探测尺寸和时长、处理音轨。 |
| 数据与采样 | SQLite WAL 保存快照和指标；Windows 内存 API、nvidia-smi 按阶段采样。 |
| Windows 托管 | Servy 包装三个原有 Python 服务，延迟自动启动；工作台依赖 WanGP 服务。 |

### 当前代码选择的 H3 路线

first_last、first、text 路线使用 minimax_h3_fl2va_pruned_pdd，8 步；reference 路线使用 minimax_h3_ref2va_pruned，20 步。以上来自 engine.MODEL 与 planner.settings()，不要把所有路线都概括成 8 步。

输出 24 fps；界面支持先选 480p / 720p，再选 H3 预设画幅。目标时长 5–10 秒按模型帧数网格换算，5 秒目标通常对应 124 帧，约 5.17 秒。当前工作台请求显式关闭 compilation。精确画布范围以 ui/h3-presets.json 为准。

硬件当前配置：Windows 11 Pro，i5-13400F，RTX 4070 Ti SUPER 16 GB (`PCIe 4.0 x16`)，**64 GB DDR4-3200 (XMP)**（2026-12-13 由 32 GB 扩容至 64 GB）。WanGP 活跃配置 `validation-runtime\wgp_config.json` 已由原 `profile=4` 升级为 **`profile=2`（`HighRAM_LowVRAM`）**、Transformer INT8、文本编码 INT8、attention=auto；不能据此推断所有模型一直驻留显存。

视觉分镜 9B、Writer 4B、H3 内部文本编码器属于不同职责，不应混为一个模型。已存在某个 4B 权重文件，也不代表全部 H3 路线都使用该文件。

## 7 已完成的 Writer、声音与素材体验修复

### 已复现并修复：旧橘猫样例覆盖当前输入

根因是 WanGP 提示词向导保留旧 tabby cat 样例，validate_wizard_prompt 保存前覆盖工作台写入的当前提示词。受控纸船测试复现：保存前正确，保存后变成旧猫样例。不是视觉分镜误识别人物，也不是 Computer Use 点错页面。

- writer.py：加载模型及表单状态后、validate 前，强制向导开关为 off，并核对当前输入；source_matches 检查 Writer 返回 #!PROMPT!: 的来源是否对应本次请求，归一化空白及帧标记。

- workflow.py：针对尚未生成视频且来源明确不匹配的旧 Writer 缓存，保留基础分镜，清除污染改写并重做。历史处理记录为清理 42 条污染结果、保留 71 条分镜；当时未生成污染提示词对应的视频。

历史来源校验回归通过；真实纸船首尾帧 Writer 测试约 121.4 秒，输出来源正确。全量私人项目不应因单次合成测试就宣称已经逐段完成来源和画面验收。

### 声音策略：只表达生成声音意图

用户要求让模型自由发挥，不指定过多音效。当前 writer.audio_brief() 在有声时仅附加“Generate audio.”；关闭声音时要求静音，并在输出阶段移除音轨。旧 Writer 缓存不会自动因为代码变化重新改写，重新生成旧提示词对应的视频也不会自动补入新指令。

non_diegetic_music: N/A 在提示词定义上只表示无额外配乐，不足以证明整段有声或静音。历史部分实际成片很安静；是否可听需区分音轨存在、信号强度和试听结果，不能凭该字段下结论。

按用户要求已从 engine.py、workflow.py 去掉响度检测和“无可听见音轨即失败”的门槛。保留尺寸、时长及媒体结构探测；有声项目拼接时保留已有音轨，缺音轨可填充静音以统一拼接，不阻断任务，也不等于产生了真实声音。

### 素材与记录界面

采用普通 input type=file multiple；拖入文件夹递归解析；重复添加追加，按自然文件名排序，支持调整顺序。选择素材与拖入复用导入逻辑。已撤掉 Python 自制文件管理器方向；不要重新引入自定义原生桥。浏览器系统选择器不能保证同时选择文件和文件夹。

历史已完成项目记录展示、搜索与分页、宽屏布局、分段版本操作、480p / 720p 及比例示意、声音开关与当前分段状态提示。新版队列相关界面另见第 5.1 节生效边界。

## 8 历史中断、错误传播与等待限制

### 项目 0001 的第 71 段规划中断：证据边界

历史项目 ID 为 0891f3d9a0e14ffbab5e24c698bfbb10，72 图形成 71 段。12 月 6 日最后一段规划结果尚未入库，约 11:28 至 13:24 保持 planning；模型日志记录最后任务 9840 推理约 2.144 秒并释放 slot。该日志不证明完整业务请求已成功返回，也没有完整逐请求 HTTP trace。

已复现旧 guarded 逻辑的缺陷：同步等待 WanGP list_queue，即使分镜 task 已成功或报错，结果和异常仍可能被队列查询阻塞，整体项目迟迟不反映错误。改为并发观察模型任务和队列探针，优先消费已完成模型结果。它解释了状态传播机制，但最初队列请求为何阻塞仍未定位。

历史重启工作台及其视觉服务后，保留前 70 段，仅重做最后一段约 3.359 秒。另有 clip.index=42 的 PauseRequested 历史错误记录，是否属于旧暂停残留尚未核实，不要与第 71 段中断混为一谈。

### 本次源文件核对到的实际限制

| 位置 | 当前行为 |
| --- | --- |
| WanGP 队列查询 | workflow.busy() 限制 10 秒；超时转为 httpx.ReadTimeout。不是视频生成超时。 |
| 视觉分镜 guard | PLANNER_STAGE_TIMEOUT_SECONDS=330；只作用于 guarded 的模型启动或规划调用。 |
| Writer | 单次改写外层 asyncio.timeout(360)；事件流另有 300 秒 HTTP 超时，上传及配置请求也有独立超时。 |
| 生成通信 | MCP 客户端存在 HTTP 60 秒与会话读取 10 分钟限制，get_job 使用短轮询；不能表述为所有通信都无限等待。 |
| 连接中断恢复 | server.dispatch() 最多运行 3 次恢复循环，连接中断后等待 4 秒、8 秒再恢复。需要核对原请求，不能将其视为任意失败自动重生成。 |

Workflow.run() 将异常写入当前分段及整体项目，项目进入 error；NeedsReview 进入 review，暂停进入 paused。暂停通常在步骤边界生效，不等同于立即终止 GPU 任务。生成请求的 request_id、job_id 和 pending_take 用于核对恢复，服务中断后先查原任务，避免重复提交。

服务启动只自动调度数据库中 queued 的项目；原 planning / writing / rendering 等记录，在没有 active worker 时对外显示 paused、可恢复，不自动盲目重跑。History 会结束遗留 span 并注明耗时不完整。当前恢复逻辑仍需真实中断场景验收，不能称所有卡住问题已彻底解决。

## 9 四个服务的 Servy 托管与运维

Servy（工具本体保留在 `D:\LocalAI\Servy`）已托管四个 Windows 服务，配置与日志统一收拢至 `D:\Projects\video_gen\services\`（启动类型均为延迟自动启动 `StartupType=5`）：

| 服务名 / 显示名 | 入口与启动方式 | 配置文件与日志 |
| --- | --- | --- |
| `ComfyUI` | `http://127.0.0.1:8188`；便携版 `python_embeded\python.exe`，`--offline --lowvram` | `services\configs\ComfyUI.json`；`services\logs\ComfyUI\` |
| `WanGP` | UI `http://127.0.0.1:7863`；MCP `http://127.0.0.1:8001/mcp`；`wgp.py --offline --config ...\validation-runtime` | `services\configs\WanGP.json`；`services\logs\WanGP\` |
| `WanGP 工作台` | `http://127.0.0.1:7862`；`launcher.py --web-only --no-browser`；依赖 `WanGP`，环境变量显式指定 `7863 / 8001 / validation-runtime\wgp_config.json` | `services\configs\WanGP-Workbench.json`；`services\logs\WanGP-Workbench\` |
| `Tela` / `Tela H3` | `http://127.0.0.1:8765`；`tela_gateway.py` 托管内部 `tela.exe serve --listen 127.0.0.1:18765`（懒加载闲置 0 显存，Windows Job Object 退出自动清理子进程） | `services\configs\Tela.json`；`services\logs\Tela\` 与 `tela\logs\` |

`Python（WanGP / 工作台 / Tela 网关）：D:\Projects\video_gen\wangp\venv\Scripts\python.exe`

`ComfyUI：D:\Projects\video_gen\comfyui\ComfyUI_windows_portable`

`TELA：D:\Projects\video_gen\tela`（`bin\tela.exe`、`bin\ffmpeg.exe`、`bin\ffprobe.exe`、`tela_gateway.py`、`models\`、`cache\`）

`Servy 工具：D:\LocalAI\Servy`

### 配置路径一致性

已为 `engine.py` 增加 `WANGP_WORKBENCH_CONFIG` 环境变量支持，并在 `WanGP-Workbench.json` 中指向 `D:\Projects\video_gen\wangp\frame-workflow\validation-runtime\wgp_config.json`，与 `WanGP` 服务实际使用的 `--config` 完全一致，消除了历史双路径分叉风险。

## 10 已有验证与 WanGP 工作台性能基线

### 历史验证通过的范围

- test_workflow.py：模拟 GPU 队列并使用真实 FFmpeg，覆盖四种生成路线、先 Writer 后视频、断点恢复、重 Roll 换种子、采用候选与 SQLite 阶段指标；此前执行通过。

- test_import_queue.py：在隔离临时目录验证上传前持久创建项目、已有任务运行时导入 75 图、FIFO、最大并发为 1、导入失败重传、重复上传拒绝、启动时处理未完成导入；此前执行通过。

- 隔离浏览器配合模拟 API 验证新版上传反馈、网络失败反馈和旧后端兼容分支。相关预览及结果保存在下文列明的 Codex 工作目录 outputs。没有通过这些测试向私人生产项目提交新视频。

本次文档整理没有重新运行测试或 GPU 任务。历史通过不等于新版队列已经在当前服务生效；目前 capabilities=404，仍待安排重启后的在线验收。

### 12 月 6 日 H3 生成采样：历史基线

当时项目采用 704×1280、5 秒目标（约 5.17 秒）、8 步生成。保存 7,292 条生成阶段样本；单段耗时中位数约 300.15 秒，范围约 295.19–370.03 秒。阶段总计中推理约占 89%，瓶颈主要在生成计算。不能将该历史基线当成当前所有项目的固定速度。

| 指标 | 历史观测及解释 |
| --- | --- |
| GPU 利用率 | 中位数 100%；不是长时间闲置等待 CPU 的典型情况。 |
| 整机内存 | 中位数 31,958 MiB，约 31.21 GiB，接近可用物理内存；升级 64 GB 有缓解内存压力的价值，实际收益仍需对照测试。 |
| 显存 | 中位数 6,409 MiB，峰值 7,525 MiB；与 profile 4 卸载策略有关，显存未满不代表 GPU 算力没用满。 |
| GPU 温度 | 全部生成采样中位数 88℃，高负载子集中位数 89℃，峰值 92℃；历史有热限制计数依据，需要检查显卡散热和机箱风道。 |
| CPU 温度 | 没有足够传感器证据，不能据此认定必须更换 CPU 散热器。 |

当时第 24 段失败由旧响度门槛触发，原视频存在音轨但非常安静；已移除门槛并按用户要求重启后从第 24 段继续。历史核对前 23 段、71 条最终提示词均未改变，没有重新执行 Writer。该次故障不能归因为内存或温度导致生成崩溃。

证据文件：performance-analysis.json、performance-samples.csv、resume-24-verification.json、submission-queue-verification.json、servy-live-verification.json。各文件位于下文列明的 Codex 工作目录 outputs，记录的是相应历史时点；未随本文复制。

## 11 后续待办与 TELA 接入评估

### 优先处理的已授权工作与待核查项

- 队列与创建反馈：代码已完成，下一步在用户允许的空闲窗口启用，验证 capabilities 返回 reserved_imports=true；已有任务运行时仍能创建新项目；准备、上传、处理和排队状态可见；最多一个任务执行。不能因当前空闲就自行认定获得了重启授权。

- 错误追踪：补齐 Planner、WanGP 队列请求和业务持久化的关联日志，继续追查第 71 段最早异常；核对 PauseRequested 残留，以及分段错误是否及时传到项目和界面。保留原始错误，不用无依据自动重试替代定位。

- Writer：持续保持来源校验；需要评估旧提示词是否补做 Writer 时，应明确选择范围。新的 Generate audio 指令不会自动改写已有缓存。

- 维护一致性：后续更新旧 README 中的端口、启动方法、日志路径；考虑统一实际运行配置与 engine.CONFIG 校验来源。当前未改生产代码。

### TELA：已完成集成与本机同种子 A/B 实测（2026-12-12）

已安装 `sfumato-ai/tela v0.5.19 (abi v5, CUDA 13.4, l2_hints=on)` 至 `D:\Projects\video_gen\tela\`，并搭建本地网关 `tela_gateway.py` 托管为第 4 个 Servy 服务 `Tela`（`127.0.0.1:8765`）。

**实测确定的最终权重方案（零拷贝复用 INT8 + INT4 文本编码器）**：
- DiT：通过 NTFS 硬链接零拷贝复用 WanGP 现有 `MiniMax-H3-FL2VA-pruned_rank8_int8_convrot.safetensors`（19.61 GiB）与 `MiniMax-H3-Ref2VA-pruned_rank8_int8_convrot.safetensors`（19.61 GiB），实测完全兼容 `tela.exe v0.5.19` 的 `dit=int8` 与 Turbo LoRA `:fold` 零开销融合（30–31/50 块常驻 16 GB 显存，余块自动异步流式传输）。
- 文本编码器：`D:\Projects\video_gen\tela\models\text_encoders\qwen3vl_32b_minimax_h3_int4.safetensors`（13.71 GiB，`text=w4a8`）。
- VAE 与 Turbo LoRA：通过 `COMFYUI_MODELS` 零拷贝复用 ComfyUI 现有 `minimax_h3_video_vae_int8_convrot.safetensors`、`minimax_h3_audio_vae_fp32.safetensors`、`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`、`minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors`。

**2026-12-12 本机同种子 A/B 实测（公开 tabby 示例素材，seed=42，124 帧 / 5.17 s，生成音轨）**：

| 场景（8 步 FL2VA Turbo） | INT8 `:fold` 耗时 *(纯 DiT)* | W4A8 `:branch` 耗时 *(纯 DiT)* | 对比 WanGP 720p 基线 (`300.15 s`) | INT8 峰值显存 / 稳态内存 / 温度 |
| --- | ---: | ---: | ---: | --- |
| 832×480 · Spark 关 | **50.2 s** *(DiT 36.7 s，含冷编码 5.1 s)* | 49.9 s *(DiT 44.5 s，缓存命中)* | — | 15.5 GB / ~17.2 GB / 71 °C |
| 832×480 · Spark 开 | **36.2 s** *(DiT 30.0 s，快 30.6%)* | 43.6 s *(DiT 39.2 s)* | — | 15.4 GB / ~17.2 GB / 73 °C |
| 704×1280 · Spark 关 | **127.6 s** *(DiT 113.3 s，快 18.2%)* | 142.2 s *(DiT 133.9 s)* | **快 2.35×** | 15.4 GB / ~18.4 GB / 79 °C |
| 704×1280 · Spark 开 | **94.1 s** *(DiT 84.6 s，快 26.5%)* | 115.0 s *(DiT 107.1 s)* | **快 ~3.0–3.16×** | 15.5 GB / ~18.1 GB / 80 °C |

**Ref2VA INT8 `:fold`（4 步 Turbo，`res_multistep`）实测**：
- 参考图生视频（`832×480`，124 帧 / 5.17 s）：总耗时 **30.9 s**（DiT 18.9 s），音轨与主体一致性良好。
- 参考视频生视频（`640×352`，73 帧 / 3.04 s）：总耗时 **19.3 s**（DiT 9.2 s），动作迁移与音轨正常。

经 A/B 验证 INT8 (`:fold`) 在速度、画质细节与温度上全面优于 W4A8 (`:branch`)，已按用户确认删除临时测试用的两份 INT4 DiT（释放 ~22 GiB），ComfyUI 4 套 TELA 工作流默认启用 INT8 (`:fold`) + `text=w4a8` + `spark=on`，工作台保持 `WanGP H3` 为新建项目默认引擎并支持一键选用 `TELA H3` 及跨引擎重 Roll。

> **2026-12-13 升级 64 GB DDR4-3200 (XMP) 后实测与调优快照**：主机可用内存达 `~50 GiB`（总计 `63.86 GiB`），`tela.exe v0.5.19` 自动消除此前 32 GB 下的 `weight_spill (nvme_stream)`、`preload_codecs degraded` 与 `text_evictions=1`；实测 `overlap_encode=ON` 使文本编码暴露耗时从 `5–7 s` 降至 `0.20–1.41 s`，VAE 解码降至 `2.86 s`（480p）/ `6.45 s`（720p），峰值内存 `42–43 GiB`（GPU 峰值温度 `73–77 °C`），每镜净省 ~7–12 秒且主机不再触发换页。同步验证 `--cuda-graph auto` 在 16 GB 流式块下自动跳过（`OFF(streamed_blocks)`），软释放 `/free` 恢复首镜较慢且占 ~20 GiB 内存，故保持 TELA 默认参数与 `hard=True` 闲置清零策略。针对其余组件完成 3 项精准 64 GB 配置调整（由 `scripts/run_apply_64gb_tuning_as_admin.cmd` 统一重加载生效）：① `WanGP`（`wgp_config.json`）切换至 **`Profile 0 (AutoRAM_AutoVRAM)`**（仅按当前活动模型锁页并默认开启 Dynamic VRAM Preload，规避 `Profile 2` 锁满 47.7 GiB 风险且释放 16 GB 显存利用率）；② `ComfyUI`（`services/configs/ComfyUI.json`）由 `--lowvram` 改为 **`--async-offload --high-ram`**（2 路异步卸载流 + 高内存缓存保留，配合现有 `DynamicVRAM`）；③ 工作台 `vlm_runtime.py` 将 `Qwen3.8-27B` 上下文由 `12288` 增至 `16384`（权重保持 `IQ3_S` 100% 驻留 16 GB 显存）。由于仍无跨 ComfyUI / WanGP / 工作台的全局 GPU 锁，请勿同时并发启动视频生成任务。

### 后续开始工作时的最小读取顺序

先读本文第 1、5.1、8、9、12 节，确认运行版本和服务；再读相关源文件与历史验证结果。只读检查健康状态、队列、DB 和最新日志，确认没有在途任务。根据用户最新指示处理范围内事项，修改后记录文件、验证和生效状态。TELA 安装与 GPU 对照测试尚未获得执行指示。

## 12 当前部署快照与下一次开始工作的顺序

2026-12-12 迁移、TELA 集成与工作台 v2.1（Qwen3.8-27B + 原生 Writer + Agent 模式极简 `@` 对话重构）完成后实测快照：

- `ComfyUI`（8188）、`WanGP`（7863 / MCP 8001）、`WanGP 工作台`（7862）、`Tela`（8765）四个 Windows 服务均为 `Running`，均由 Servy 托管并统一指向 `D:\Projects\video_gen\`。
- 工作台 `/api/health`：`standalone_ready=true`、`vlm_models.27b_ready=true`、`tela_ready=true`、`tela_version=0.5.19`、`active=null`；`/api/capabilities`：`{"reserved_imports": true, "tela_backend": true, "native_writer": true, "agent_mode": true}`；首页加载 `style.css?v=11`、`workflow.js?v=13`、`agent.js?v=2`（`✦ Agent 模式` 行内 `@` 编辑器与 `DELETE /api/agent/projects/{id}/assets` 已生效）；SQLite `?mode=ro` 核验历史 13 个项目 `integrity=ok`。
- ComfyUI `/object_info` 已加载全部 5 个 TELA 节点（`TelaServerConfig`、`TelaRefs`、`TelaVideoRender`、`TelaImageRender`、`TelaFreeVRAM`）；旧 `MiniMax H3` 工作流与 W6A8 模型完整保留。
- 回归与真机实测：全部 5 套自动化测试（`test_workflow.py`、`test_import_queue.py`、`test_tela_backend.py`、`test_workbench_v2_phase_a.py`、`test_agent_director.py`）通过；`Qwen3.8-27B` 单图 `@` 首帧（`13.22 s`）与三模态 `@图+@视频+@音频` 2 镜头（`25.59 s`）实测精准路由且显存零残留。
- 备份留存：`D:\Projects\video_gen\_migration_backup\` 保留迁移前后的 SQLite 一致性备份、旧 Servy 配置导出及迁移日志，确认长期稳定后可按需清理。

### 2026-12-13 工作台 v2.2 管线修复、验证与生效状态

- **问题来源**：复盘 Agent 项目 `Blaze vs Jason: Sunset Alley Brawl`（`9da31ca87ce54265932836e3e0761d6d`）的数据库快照、TELA 日志及成片，定位到 4 项直接缺陷：① `ref_image_assets` 3 图上限静默截断了 Jason 三视图与场景图；② `media_assets.py` 硬截 18 秒原视频前 12 秒并带原音轨送入 `audio_refs`，导致砍掉结尾 6 秒且开场音频串台；③ `tela_ref2v_hq` 20 步无 LoRA 误用蒸馏 LoRA 采样器 `res_multistep` 且强制关 Spark；④ `chain_prev_last_frame` 第 2 镜在第 1 镜未出尾帧前盲写 Writer，导致极近特写尾帧与“扎马步打肚子”描述冲突而跳切。
- **改动文件**（均位于 `D:\Projects\video_gen\wangp\frame-workflow\`）：
  - `agent_director.py`：`ref_image_assets` 上限 3 → 6（`sanitize_shot` 超过 6 张平滑截断）；新增 `start_from_video_end`、`ref_video_trim`（`head`/`tail`）、`ref_video_mute` 字段与导演规则；导演视觉证据优先展示视频精准 `end_frame`。
  - `media_assets.py`：视频导入自动生成 `assets/{id}.end.png`；新增 `ensure_video_end_frame()` 与 `ensure_video_ref_variant(..., trim="head"|"tail", mute=bool)`（`tail` 截取末尾最多 6 秒、`mute=True` `-an` 去音轨，按需缓存且兼容旧项目）。
  - `native_writer.py`：支持 `start_from_video_end` / `start_frame_override` 作为 `<Picture 1>` 首帧，按 `trim`/`mute` 向 VLM 标注参考视频状态，并在返回值记录 `chained_unseen`；补充 `_body_ends_cleanly` 句尾完整性校验（校验正文非半句截断、无未闭合 `<d>` 标签），仅在画面正文完整结束时才允许音频补尾兜底，否则提升输出上限并触发完整重试（最多 3 次，Ref2VA `max_tokens` 提至 `2800/3400/3800`）；新增参考图画风保真规则，禁止把日系 2D 动漫/赛璐珞参考图擅自改写为欧美写实 3D/美漫风格。
  - `tela_engine.py`：`route_spec` 与 `agent_route_spec` 在 `ref2v_hq=True` 时采样器由 `res_multistep` 改为 `euler`（`steps=20, cfg=1.0, shift=12/3, lora=none`）；`build_agent_payload` 支持 `start_frame_override`、`start_from_video_end` 与 `resolved_ref_videos`。
  - `workflow.py`：渲染链路自动延迟未产出前镜尾帧的 `chain_prev_last_frame` 镜头，待前镜渲染并提取真实 `chains/chain-XXX.png` 后再释放 TELA 显存、加载 VLM 看真实尾帧编译 Writer（`chained_unseen=False`）；支持 `chain_stale` 触发真实尾帧重编译；克隆重 Roll 仍保持 0 次 VLM 重载。
  - `server.py`：克隆资产复制与 `/media/` 白名单纳入视频 `end_frame`。
  - `ui/agent.js`、`ui/index.html`（`agent.js?v=18`）：微调抽屉视频素材支持点击循环切换「未绑定 → 参考视频 → 续接尾帧(作首帧)」；绑定参考视频时显示「截取位置（开头 12 秒 / 末尾 6 秒）」与「参考视频静音」开关；设置浮层勾选 `Ref2V 20步高画质` 不再强制取消 `Spark`。
  - `test_agent_director.py`：新增 v2.2 回归断言覆盖 6 图上限、`end_frame` + `start_from_video_end`、`tail+mute` 变体（约 6s 且无音轨）、`ref2v_hq` `euler` 参数、链式镜头看真实尾帧编排 Writer，以及 `native_writer` 拒绝半句截断正文并自动完整重试。
- **验证结果**：
  - 全部改动文件 `py_compile` 通过；
  - 5 套自动化测试（`test_agent_director.py`、`test_tela_backend.py`、`test_workbench_v2_phase_a.py`、`test_workflow.py`、`test_import_queue.py`）全部通过（最新复测总耗时 36 秒）；
  - 实机复核：用户重启工作台后，v2.2 首轮 20 步 Euler HQ（`fa919e90`）与 4 步 Turbo（`e8555fd7`、`fd7df16f`）成片均已成功跑通；随后补充的 `native_writer.py` 半句截断拦截与画风保真改动**需再次以管理员身份运行 `D:\Projects\video_gen\scripts\run_restart_workbench_only_as_admin.cmd` 重启工作台后生效**。

### 2026-12-15 工作台 v2.3 关键帧定妆流、强动作档位与格斗/特写导演升级

- **升级动机**：针对近身格斗（如《怒之铁拳》/《死或生》风格）与特写互动场景，解决 4 步 Ref2V 蒸馏 LoRA 直接多图构图时常见的人物比例漂移、肢体错位、动作偏软与镜头节奏拖沓问题，同时保持原有极简 UI 架构（不新增顶层模式，全部内嵌至 `✦ Agent 模式`）。
- **新增与改动文件**：
  - TELA 网关：`D:\Projects\video_gen\tela\tela_gateway.py` — 新增 `_is_image_only_checkpoint()` 与 `_discover_capabilities()`（挂载至 `GET /health` 的 `capabilities` 字段，动态发现 `image_models`、`image_vaes` 与 `loras`）；为纯图像 `h3_image` 权重跳过默认 `vae-video-dec` 量化参数；`POST /v1/images/edits` 兼容 JSON `refs` 自动归一化为原生 `image`（单字符串或多图数组）以支持多参考图静帧编辑。
  - 工作台后端（`D:\Projects\video_gen\wangp\frame-workflow\`）：
    - `tela_engine.py`：新增 `discover_capabilities()`、`active_ref2v_profile()` 与 `_resolve_ref2v_spec()`，支持 4 档 Ref2V 动作配置：`fast`（4 步 Ref2V Turbo `res_multistep`）、`balanced`（AnyFlow 2.0 `anyflow2_h3_ref2va_33b_4step_bf16.safetensors` 6 步 `euler` + `shift=5.0`）、`pika`（Pika Flex `pika_h3_flex_ref2va_v1_bf16.safetensors` 6 步 `lcm` + `shift=5.0`）、`hq`（20 步无 LoRA `euler`），缺权重时自动安全降级；新增 `build_keyframe_image_payload()`（优先 `MiniMax-H3-Image INT8` 6 步 + 自动 2D Image VAE 最高 4 MP 静帧，未就绪时自动回退 `Ref2VA INT8` 单帧）与 `TelaClient.generate_image()`（解码 `b64_json` 并按项目画幅等比裁切保存高分辨率 PNG）。
    - `media_assets.py`：新增 `register_generated_image_asset()`（将 AI 定妆图注册为带缩略图、来源标注与 `keyframe_slot` 元数据的项目图片素材）；`delete_asset()` 同步清理 `keyframe_candidates` 引用；`_transcode_video_ref()` 与 `ensure_video_ref_variant()` 扩展 `start_sec` / `end_sec` 自定义起止时间裁切与独立缓存键。
    - `agent_director.py`：新增 `DIRECTOR_PRESETS`（`general` / `combat` / `closeup`）、`AgentShot` 新增 `ref_video_start` / `ref_video_end` 校验与签名；`merge_agent_clips()` 保留历史 `keyframe_candidates`；`_director_system_prompt()` 针对 `combat` 注入 3–4 秒单机位大占比短切与硬切规则、针对 `closeup` 注入清晰表情与稳态触碰约束。
    - `native_writer.py`：在 `write_h3_prompt()` / `write_agent_clip()` 中按 `director_preset` 注入格斗/特写画面与音效指导；移植 `H3_IMAGE_TEXT_SYSTEM_PROMPT` 与 `H3_IMAGE_EDIT_SYSTEM_PROMPT`；新增 `resolve_keyframe_ref_entries()`（生成尾帧时强制将已有 `first_frame_asset` 置为 `<Picture 1>` 保持场景/人物连贯）与 `write_keyframe_image_prompt()`。
    - `workflow.py`：新增 `run_agent_keyframes()`（遵循单次热启动 VLM 编排全部分镜定妆提示词 → 释放显存 → TELA 逐镜生成定妆图 → 注册素材并自动绑定首/尾帧，双端齐全或 `lock_fl2v=True` 且无视音频参考时自动锁定纯 `fl2v` 8 步过渡，并标记视频提示词待重编译）；`_resolve_agent_video_inputs()` 透传 `ref_video_start`/`ref_video_end`。
    - `server.py`：`schedule()` 支持 `extra` 扩展载荷；`ProjectPatch`、`AgentCreateOptions`、`clone_agent_project`、`/api/health`、`/api/capabilities` 完整接入 `tela_ref2v_profile`、`director_preset`、`tela_capabilities`；新增 `POST /api/agent/projects/{id}/keyframes`（批量首帧）、`POST /api/agent/projects/{id}/shots/{idx}/keyframe`（单镜首/尾帧抽卡）与 `POST /api/agent/projects/{id}/shots/{idx}/keyframe/adopt`（一键采纳历史候选）。
  - 工作台前端（`D:\Projects\video_gen\wangp\frame-workflow\ui\`）：
    - `index.html`（`style.css?v=23`、`workflow.js?v=22`、`agent.js?v=19`）、`workflow.js`、`style.css`、`agent.js`：设置浮层新增导演预设下拉与 5 项引擎档位（含 `AnyFlow 2.0 动作增强` 与 `Pika Flex 强动作` 并依据 `/api/health` 动态标注就绪状态）；分镜工具栏新增 `✦ 先出定妆图`；分镜卡片内置首/尾帧候选缩略条（支持灯箱预览与一键采纳）；微调抽屉新增单镜首/尾帧生成按钮、「锁定纯 FL2V 8步过渡」开关，以及参考视频「自定义起点 / 终点（秒）」裁切输入框。
  - 辅助脚本：
    - `D:\Projects\video_gen\scripts\download_v23_models.ps1`（经本地代理 `127.0.0.1:7890` 断点续传拉取 v2.3 权重，日志写入 `D:\Projects\video_gen\tela\download_v23_models.log`）；
    - `D:\Projects\video_gen\scripts\restart_tela_and_workbench.ps1` 与 `run_restart_tela_and_workbench_as_admin.cmd`（仅安全重启 `Tela` 8765 与 `WanGP 工作台` 7862，不干扰 ComfyUI / WanGP，并自动打印 `/health` 能力快照）。
- **v2.3 模型资产清单与落地状态**（`D:\Projects\video_gen\tela\models\`）：
  - `vae\ostris_h3_image_vae_fp16.safetensors`（1.09 GiB）：**已下载完成**，`tela_gateway` 已识别 `image_vae_ready=true`。
  - `loras\anyflow2_h3_ref2va_33b_4step_bf16.safetensors`（2.59 GiB）：**已下载完成**，`tela_gateway` 已识别。
  - `loras\pika_h3_flex_ref2va_v1_bf16.safetensors`（1.82 GiB）：**已下载完成**。
  - `diffusion_models\minimax_h3_image_pruned_int8_convrot.safetensors`（19.53 GiB）：后台 `download_v23_models.ps1` 下载中（~12–15 MB/s，支持断点续传，见 `download_v23_models.log`）；落盘前关键帧定妆会自动回退使用现有 `Ref2VA INT8` 单帧生成，落盘后自动切换 `MiniMax-H3-Image INT8` 6 步。
- **验证结果与生效状态**：
  - 全部 7 个后端/网关 Python 文件 `py_compile` 通过；`tela_gateway.py` 能力发现与 `h3_image` 量化参数单测通过；前端 `workflow.js` / `agent.js` 语法平衡与 58 项 DOM ID / 后端路由交叉校验通过；
  - 全部 5 套自动化测试（`test_agent_director.py` [含新增 `5g` v2.3 回归用例]、`test_tela_backend.py`、`test_workbench_v2_phase_a.py`、`test_workflow.py`、`test_import_queue.py`）全部通过（总耗时 62 秒）；
  - **待生效步骤**：`Tela`（8765）与 `WanGP 工作台`（7862）当前仍在线运行旧版代码且均为空闲；请待需要启用时（或待 `download_v23_models.log` 全部 `COMPLETED` 后）以管理员身份运行 `D:\Projects\video_gen\scripts\run_restart_tela_and_workbench_as_admin.cmd` 同时重载两项服务，再在真实 GPU 上验收 1 组格斗快切（定妆图 + AnyFlow 2.0 / FL2VA 8 步）与 1 组特写互动镜头。

后续续接顺序：

1. 先确认这份文档对应的文件、服务端口和最新用户指示；不要重新安装已存在的三个环境。
2. 只读查看三个服务、各自队列、工作台项目状态、真实进程日志及必要的 DB 数据。检查 DB 使用只读连接，不调用带迁移或写入的初始化代码。
3. 若继续处理队列体验，核对线上 capabilities，按用户允许的维护窗口启用已有改动。重启后验证：点击即有项目、上传反馈、逐图处理、排队中、单任务执行、失败保留记录和可恢复性。
4. 若继续做 H3 性能优化，用安全合成素材固定模型、路线、量化、尺寸、帧数、步数、声音、冷热状态及其他服务占用，再比较 ComfyUI、WanGP 或 TELA；不要直接拿不同历史 CSV 排速度名次。
5. 如检查 Writer / 音频，先区分基础提示词、Writer 缓存、最终提示词和实际音轨。保留来源核验；不恢复用户已要求移除的响度失败门槛。
6. 每次交付记录改动文件、验证范围、尚未生效的部分和真实限制。本文后续以 Markdown 更新，不默认再生成 Word。

## 13 资料索引与文档维护

### 13.1 会话来源

- 「评估机器运行 MiniMax H3」：本次已读取；包含前置硬件评估及预算取舍。
- 「在 Windows 本地跑 MiniMax H3」：本次读取失败，durable 主机不可用；本文使用已交接内容和本机留存文件补足，未声称重新完整读取。
- 当前本地续接对话：工作台开发、Servy、修复、性能观测、队列与 TELA 调研。

### 13.2 本地证据与位置

| 资料 | 位置（已统一收拢至 `D:\Projects\video_gen`） | 使用方式 |
| --- | --- | --- |
| ComfyUI 模型 | `D:\Projects\video_gen\comfyui\ComfyUI_windows_portable\ComfyUI\models` | 原 W6A8 权重、VAE 与 Turbo LoRA 完整保留；TELA 通过 `COMFYUI_MODELS` 只读复用 VAE 与 LoRA |
| ComfyUI 工作流 | `D:\Projects\video_gen\comfyui\workflows` 与 `ComfyUI\user\default\workflows\{MiniMax H3, MiniMax H3 TELA}` | 原 `MiniMax H3`（非 TELA）完整保留；`MiniMax H3 TELA` 为新增 4 套 TELA 工作流 |
| TELA 运行时与模型 | `D:\Projects\video_gen\tela`（`bin\`、`tela_gateway.py`、`models\`、`cache\`） | `diffusion_models\` 为 WanGP 两份 INT8 ConvRot DiT 零拷贝硬链接；`text_encoders\` 为 Qwen3-VL 32B INT4 |
| WanGP 配置 | `D:\Projects\video_gen\wangp\config` 与 `D:\Projects\video_gen\wangp\frame-workflow\validation-runtime` | `WanGP-Workbench.json` 已通过 `WANGP_WORKBENCH_CONFIG` 显式指向 `validation-runtime\wgp_config.json` |
| 工作台数据与媒体 | `D:\Projects\video_gen\wangp\frame-workflow\workbench.sqlite3`、`projects` | 使用只读 DB 检查和一致性备份；迁移备份留存于 `D:\Projects\video_gen\_migration_backup\` |
| Servy 配置与日志 | `D:\Projects\video_gen\services\{configs,logs}` | 四个服务（`ComfyUI`、`WanGP`、`WanGP-Workbench`、`Tela`）的 JSON 配置与 stdout / stderr 日志 |
| 历史验证输出 | `C:\Users\<USER>\Documents\Codex\2026-12-06\wangp-gpu-2026-12-06-agent\outputs` | 历史基线记录（`performance-analysis.json` 等）；未移动 |

主要验证文件包括：`servy-live-verification.json`、`submission-queue-verification.json`、`performance-analysis.json`、`performance-samples.csv`、`resume-24-verification.json`。它们分别记录对应历史时点，不是实时监控结果。

旧 `D:\WanGP\frame-workflow\README.md` 的默认端口和日志说明部分已过时，不能与 Servy 当前启动参数等量看待。本文是跨三个项目的维护入口，实际代码、进程和最新用户要求优先；新的修复或部署后应同步更新本文日期、证据及生效状态。

### 13.3 尚不能下结论的事项

- 旧部署会话全文尚未重新读取，因此不保证恢复其中所有实验分支和每次参数调整。
- ComfyUI 工作流保存与成功执行记录之间缺乏完整逐请求关联；完整的 720p 性能排名和每条 R2V 路线的最终验收不可编造。
- 原第 71 段最初队列请求阻塞的原因、PauseRequested 残留、真实中断后的全部恢复路径仍需核查。
- 当前队列体验改动尚未在线生效；TELA 尚未安装、接入或在本机跑对照；内存、显卡和散热升级尚未实施。

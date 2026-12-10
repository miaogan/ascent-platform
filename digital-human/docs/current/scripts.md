# 脚本索引：我该跑哪个

`backend/scripts/` 下有近 70 个脚本，其中 21 个是 check / verify / probe。它们不是
"每天都要跑一遍"的清单，而是**按当前问题挑一个**。这份文档只解决"该跑哪个"。
每个脚本的详细用法看它自己的头部注释。

> 所有 Python 脚本用**系统 Python 3.13** 跑（除注明 venv 的）；在 `backend/` 目录下执行。
> **2026-11-21 起需要 torch 的四条链路统一用 `.venv-ml`**（Wav2Lip / Kokoro / SoulX / RVC
> 一套通吃）。下面表格里个别写 `.venv-tts` / `.venv-gpu` / `.venv-singing` 的是兼容回退，
> 一律可以换成 `.venv-ml\Scripts\python.exe`。见 `setup_ml_env.bat` / `check_ml_env.py`。

---

## 一、按目的选（最常见的 12 个）

| 我想干什么 | 跑哪个 | 期望看到什么 |
|---|---|---|
| 把整个 Web 项目跑起来 | `digital-human\scripts\start-dev.bat` / `bash digital-human/scripts/start-dev.sh` | 打印后端和浏览器 Web 地址 |
| 查缺什么素材（按当前配置判定） | `python scripts/check_assets.py` | 每项标 ready / 缺什么 / 怎么补 |
| 查最小启动素材齐不齐 | `python scripts/bootstrap_min_assets.py --check` | 零素材路线下底图应报就绪 |
| 确认零素材真的生效 | `python scripts/zero_material.py` | 看 portrait / tts 两条判定 |
| **装/查统一环境（推荐入口）** | `scripts\setup_ml_env.bat` → `.venv-ml\Scripts\python.exe scripts\check_ml_env.py` | 一条验完四条链路；加 `--synth` 真跑合成 |
| 查 TTS 环境（Kokoro） | `.venv-ml\Scripts\python.exe scripts\check_tts_env.py` | 七项自检，跑错解释器会硬失败 |
| 真合成一句听效果 | 同上加 `--synth` | 出 wav，日志报字数/耗时 |
| 起 Kokoro 服务 | `scripts\serve_kokoro.bat` | 冷启动约 23 秒（别提前判失败） |
| 试听选音色 | `.venv-ml\Scripts\python.exe scripts\kokoro_voice_sampler.py` | `out/voice-samples/_compare.wav` |
| 查 GPU / Wav2Lip 环境 | `.venv-ml\Scripts\python.exe scripts\check_gpu_env.py --load-weights` | 权重与 torch 版本 |
| 查唱歌环境（SoulX / RVC） | `.venv-ml\Scripts\python.exe scripts\check_singing_env.py` | 依赖和本地模型是否就绪 |
| 确认记忆数据完整迁入 PG | `python scripts/verify_local_data.py` | 无丢失 |
| 记忆链路端到端冒烟 | `python scripts/e2e_memory_smoke.py` | 写入→统计→召回→清理 |
| **飞升全流程 + 关键端点体检** | `<py313> scripts\smoke_ascend.py` | 41 项检查；临时人格建完自动清理 |
| 跑全量测试 | `<py313> -m pytest tests -q` | 在 `backend/` 下执行，记录当前环境的实际结果 |

几个容易选错的：

- **`check_assets.py` vs `bootstrap_min_assets.py`**：前者是给人看的完整清单（含来源、
  怎么补、JSON 输出），后者是启动前的最小检查。两者都读 `scripts/zero_material.py`
  的口径，不会一个说缺一个说有。
- **`check_tts_env.py` vs `check_tts_output.py`**：前者查**环境**（包/模型/GPU），
  后者查**输出**（合成出来的 wav 对不对）。
- **`check_gpu_env.py` vs `verify_wav2lip_gpu.py`**：前者查环境与权重，后者真跑一帧
  Wav2Lip 验证 GPU 数值正确。

---

## 二、按场景分组

### 环境安装 / 资源下载（首次或换机器）

**`setup_ml_env.bat`（建统一 `.venv-ml`，唯一入口）**｜`check_ml_env.py`（统一自检入口，加 `--synth` 真跑）｜
子自检：`check_singing_env.py`｜`check_tts_env.py`｜`check_gpu_env.py`｜
**`setup_singing_runtime.py`（唱歌仓库 + 权重一键准备，含解释器探测）**｜
`fetch_resources.py`｜`download_models.sh`｜
`fetch_cosyvoice3.py`｜`set_env.py`

> 旧三套 `setup_gpu_env.bat` / `setup_tts_env.bat` / `setup_singing_env.bat` 与各自 venv
> 旧环境已移除，只保留 `.venv-ml`。
>
> `setup_singing_runtime.py` 与 `setup_ml_env.bat` 分工：后者建 Python 环境，
> 前者备仓库与权重并探测可用解释器（两个唱歌引擎要不同 torch 版本，
> 详见[唱歌运行时准备](singing-runtime-setup.md)）。

### 服务与本地桩

`serve_kokoro.py` / `.bat`（Kokoro TTS，OpenAI 兼容协议）｜
`mock_agent_server.py`（无后端时的 Agent 桩）｜
`run_all.ps1`（**旧启动方式**，已被根目录 `start-dev.*` 取代，别再照抄）

### 人格与素材准备

`persona_builder.py`｜`persona_admin.py`｜`prepare_portrait.py`（本人正面照 → 底图）｜
`make_tts_reference.py`（本人参考音）｜
`audit_photos.py`（照片批量打分 + 挑最佳底图，**默认只看不改**）｜
`audit_audio.py`（录完的语音批量质检 + 切句，**默认只看不改**）｜
`restyle.py`

### 数据迁移与体检

`migrate_sqlite_to_pg.py`｜`backfill_missing_memory.py`｜`verify_local_data.py`｜
`check_store_parity.py`｜`test_pg_memory.py`｜`test_pg_persona.py`｜
`pg_live_probe.py`｜`zero_material.py`

### 冒烟 / 端到端

`smoke_test.py`｜`smoke_dual_features.py`｜`e2e_memory_smoke.py`｜
`smoke_singing.py`（唱歌链路冒烟）｜
`check_nexusflow.py`（融合配置自检）｜`smoke_nexusflow.py`（融合链路冒烟）｜
`soak_live.py`（长稳，WS 客户端须设 64MB max_size）｜
`test_group_live.py`｜`test_group_live_smart.py`

### UI / 浏览器探针（需要浏览器可用）

`probe_page_render.py`（给定路由看资源/canvas/控制台错误）｜
`probe_room_fit.py`｜`probe_room_ratio.py`｜
`probe_vcam.py`｜`probe_agent.py`｜
`probe_headers.py`（抓真实请求头，验证 X-Session-Token）｜
`diag_room_2d.py`

### 三角色视角验收

`audit_role_view.py`（各角色可见导航 + 受限端点返回码）｜
`verify_ui_changes.py`｜
`verify_room_console.py`｜`verify_room_ratio.py`｜`verify_persona_appearance.py`

### 离线生成 / 训练 / 试听

`rvc_train.py`｜`cosyvoice_ab.py`｜`soulx_cover.py`｜
`kokoro_voice_sampler.py`｜
`check_torch_env.py`｜`check_tts_output.py`｜`lipsync_check.py`｜`estimate_cost.py`｜
`bench_shm_ring.py`（shm_ring 原型基准，**历史实验**，未接生产链路）

---

## 三、两条纪律

1. **不要 `git add -A` 把 venv 打进来**：`.venv-ml` / `.venv-gpu` / `.venv-tts` 是独立环境，
   已在 `backend/.gitignore` 显式排除。
2. **这个索引本身要跟着脚本增删更新**。加脚本时顺手在这里归个类，否则半年后又回到
   "几十个脚本不知道跑哪个"。

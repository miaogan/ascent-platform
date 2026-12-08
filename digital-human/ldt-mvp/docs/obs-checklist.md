# OBS 与虚拟设备设置清单（Windows）

> 目标：OBS 30 分钟内稳定 720p/30fps，音画漂移 < 40ms，显存占用 < 7GB。

## 1. 安装与前置

| 组件 | 版本建议 | 注意 |
|---|---|---|
| OBS Studio | ≥ 30.x | 安装时勾选 **Virtual Camera**，OBS 必须保持运行，虚拟摄像头设备才存在 |
| VB-Audio Cable | 最新 | 安装后**重启电脑**；设备名一般为 `CABLE Input` / `CABLE Output` |
| Python | 3.10 / 3.11 | RVC 生态对 3.12+ 兼容性差 |
| CUDA / cuDNN | CUDA 12.x + cuDNN 9 | onnxruntime-gpu 与 torch 版本必须匹配同一个 CUDA 大版本 |

## 2. 音频路由（最容易出错的一步）

```text
麦克风 → [数字人音频进程] → CABLE Input (播放设备)
                              ↓(虚拟线缆)
                        CABLE Output (录音设备) → OBS 的"音频输入采集"
```

1. Windows 声音设置 → 播放设备：确认 `CABLE Input` 存在。
2. 录音设备：确认 `CABLE Output` 存在（默认可能被禁用，需启用）。
3. 不要让系统默认输出设备指向 `CABLE Input`，否则你会听不到电脑声音。
4. 自己监听变声效果：在 VB-Audio Cable 控制面板把 `CABLE Output` 路由一部分到耳机，或用声卡的"监听"功能。

> 若 `sounddevice` 找不到设备名，运行 `python -m sounddevice` 查看完整列表，把 `configs/default.yaml` 里的 `input_device` / `output_device` 换成**名称子串**。

## 3. OBS 场景配置

### 来源

| 来源类型 | 名称 | 设置 |
|---|---|---|
| 视频采集设备 | VirtualCam | 设备 = `OBS Virtual Camera`；分辨率 1280×720；FPS 30；**视频格式 = 任意（BV12 优先）；色彩空间 = NV12** |
| 音频输入采集 | Digital Human Audio | 设备 = `CABLE Output (VB-Audio Virtual Cable)`；**仅监听模式关闭** |
| 音频输入采集 | Real Mic（对照） | 设备 = 真实麦克风，**静音**，只用于 A/B 对比 |

### 输出 → 直播

| 项 | 值 |
|---|---|
| 编码器 | NVIDIA NVENC H.264（或 HEVC，看平台支持） |
| 码率 | 4000–6000 Kbps（720p30） |
| 关键帧间隔 | 2 秒 |
| 预设 | P5 / Quality，`Look-ahead` 关（降延迟） |
| 输出分辨率 | 1280×720，FPS 30 |
| 音频码率 | 160 Kbps |

### 高级设置

- 渲染器：**Direct3D 11**
- 颜色格式：NV12，色彩空间 Rec.709，范围部分
- 视频 → 输出缩放：Lanczos（仅当来源非 720p 时）
- 常规 → 进程优先级：普通（调高会和 GPU 服务抢资源）

## 4. 延迟预算实测方法

1. **拍手同步测试**：手在镜头前拍一下，同时说话。录 1 分钟，导入 OBS 回放，逐帧找到"手掌合拢帧"与"音频起跳帧"，差值即端到端延迟。
2. **秒表法**：手机毫秒秒表对着摄像头，画面里显示的秒表数值与真实时间的差。
3. **日志法**：`/api/health` 中 `stages[].p50/p95` 是各阶段内部延迟，加总后与上述实测对照，差值即队列/驱动排队时间。

参考目标：

| 指标 | 目标 | 不合格时的处理 |
|---|---|---|
| 端到端 P95 | ≤ 250ms | 降 `block_ms` 到 30；关 index 检索 |
| 漂移 | < 40ms | 调 `audio_buffer_ms` ±20ms |
| 帧率 | ≥ 25fps | 关闭增强；`det_size` 降到 256 |
| 显存 | < 7GB | 关 GFPGAN；分进程；降分辨率 |

## 5. 已知坑

- **虚拟机 / 远程桌面**：NVENC 与虚拟摄像头常不可用，必须在物理机本机运行。
- **OBS 未启动**：`pyvirtualcam` 抛出 `device not found`，先开 OBS。
- **双 GPU 笔记本**：OBS 与 Python 进程要跑在同一块 GPU 上，否则跨卡拷贝会吃掉 10+ ms。
- **采样率不一致**：Windows 默认 44.1kHz，程序用 48kHz 会出现重采样与额外延迟。把 `CABLE Input` 的格式在"声音控制面板 → 高级"里设为 **48000Hz, 24bit**。
- **平台标注**：开播前确认平台是否要求"AI 生成内容"标签；本项目的输出必须标注为数字人演示。

## 6. AI 生成标识（合规硬要求，开播前必做）

《人工智能生成合成内容标识办法》要求画面里有**观众能看见**的提示。两条路，任选一条，
但**必须有一条**：

### 路 A：直接用本项目的直播页（推荐，零配置）

`/room` 与 `/vtuber2d` 已经把角标挂在舞台上（`AiLabel.tsx`），文案/位置由
`GET /compliance/ai-label` 下发，OBS 用"窗口采集/浏览器源"抓到画面时角标一起入镜。

改文案或换位置：改 `configs/default.yaml` 的 `compliance` 段后重启后端，不要改前端。

### 路 B：自己搭图层（用 Live2D 模型源或其它渲染器时）

1. OBS 加「浏览器源」（或「图片源」），URL 填
   `http://127.0.0.1:8766/compliance/ai-label.svg?w=320&h=64`
2. 位置选右下角，尺寸按画面高的 3% 左右（720p 约 320×64）
3. **不要勾"不可见时关闭源"**——角标必须常驻，不能被场景切换带掉

### 自查（开播前 10 秒）

- [ ] 画面角落能看清「AI 生成 · 虚拟形象」这行字（缩略图尺寸下也读得出）
- [ ] 关掉 OBS 预览后，实际推流画面里角标仍在
- [ ] 导出任何成片后跑一次：`POST /compliance/stamp {"path": "outputs/xxx.mp4"}`，
      或 `GET /compliance/verify?path=…` 确认 `ok: true`

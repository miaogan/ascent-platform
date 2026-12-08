# 曲风改造（ACE-Step 1.5 本地版）

> 2026-10-30 落地。目标：给一首歌换编曲/曲风，**保留人声**。
> 结论：本地可用，8GB 显存跑得动；已出 4 个整曲 demo。API/前端接入待做。

## 1. 方案

```
原曲 → 分离人声/伴奏（SoulX karaoke）
     → ACE-Step 1.5 cover（instrumental=true，只重编伴奏）
     → 与原人声（可换成剑魔/SoulX/RVC 版）对齐 + 混音 → 成品
```

为什么只把伴奏丢给 ACE-Step：cover 任务会按 caption 重新编曲；传整首歌时人声也会被
重新生成。只传伴奏 + `instrumental=true` 才能保住我们自己的演唱声线。

## 2. 本地安装（已装好，可复现）

| 项 | 值 |
|---|---|
| 代码/运行时 | `third_party/ACE-Step-1.5-portable/`（官方 Windows 便携包，内置 Python 3.11 + torch 2.7.1+cu128） |
| 权重 | `checkpoints/`：`acestep-v15-turbo`（4.5GB）、`vae`、`Qwen3-Embedding-0.6B`、`acestep-5Hz-lm-0.6B`（1.2GB） |
| 许可 | MIT（ACE-Step 1.5） |
| 8GB 配置 | 2B turbo + 0.6B LM，`ACESTEP_LM_BACKEND=pt`，自动 CPU offload |
| 启动 | `third_party/ACE-Step-1.5-portable/start_api_server.bat`（或 `python_embeded\python.exe -m acestep.api_server --host 127.0.0.1 --port 8001`） |
| 服务端口 | `http://127.0.0.1:8001` |

权重下载踩坑：`acestep-download` 自动检测会走 HuggingFace，在代理下卡住；ModelScope
单线程约 0.75MB/s。最终用 **ModelScope resolve 直链 + 8 段并行 range** 下载
（聚合约 10MB/s）；大文件务必校验 sha256。

## 3. 代码

| 文件 | 作用 |
|---|---|
| `libs/style_presets.py` | 8 个曲风预设（acoustic/rock/electronic/lofi/orchestral/jazz/guofeng/synthwave），带 caption/strength/伴奏增益 |
| `services/singing/acestep_client.py` | 纯标准库 HTTP 客户端：提交 cover、轮询、下载；失败抛 `AceStepError`，不静默降级 |
| `scripts/restyle.py` | CLI：分离（可选）→ ACE-Step 重编伴奏 → 人声对齐混音 → wav/mp3 + 元数据 JSON |
| `tests/test_restyle.py` | 9 条纯单测：预设、multipart、结果解析、请求形状、错误包装 |

## 4. 实测（RTX 4070 Laptop 8GB）

| 项 | 结果 |
|---|---|
| 服务加载 | 约 30s（含 0.6B LM），显存峰值约 7.8GB（自动 offload） |
| 15s text2music 冒烟 | 14s 生成，48kHz |
| 20s 伴奏 cover | 6s |
| **186s 整曲 cover** | **约 30s** |
| 4 个整曲 demo | acoustic / electronic / jazz / guofeng，均 3:06 |
| 客观差异 | 频谱重心：原版 3105Hz、acoustic 2444、jazz 3129、国风 3601、electronic 4596 |

demo：`backend/outputs/restyle/index.html`（含原版对比、频谱图）。

## 5. 边界与已知问题

1. **只换伴奏，不换唱法**；人声仍是 SoulX/RVC 那条链的结果。
2. 曲风 caption 若带「更慢/更快」会改变速度，当前**不做人声变速对齐**，只按较短裁剪；
   想要变速重编需要再加 rubberband/节拍对齐。
3. 只支持离线的 cover，不是实时；直播里切换曲风不现实。
4. 版权：ACE-Step 是 MIT，但输入歌曲/音色仍受原版权约束，只能本地个人实验。

## 6. 下一步（待接）

- `POST /sing/restyle`：JSON `{source_path, style, strength}` 或上传音频；user+；返回成品路径；
  ACE-Step 不在线时 503 并明确提示（不静默）。
- 前端：聊天室「控制台」或独立「翻唱工坊」加曲风选择 + 生成进度。
- `start-dev.bat` 增加可选启动 ACE-Step 服务（8GB 卡与 TTS/Wav2Lip 同时跑会紧张，
  默认不自动起，按需启动）。
- 曲风预设调参（caption 中文/英文、strength、伴奏增益）用试听迭代。

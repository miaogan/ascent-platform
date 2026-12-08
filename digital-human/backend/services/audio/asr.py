"""本地 ASR（faster-whisper）的加载与体检。

为什么要单独一层
----------------
原来 `services/dialogue/main.py::_load_asr` 是四行硬编码：

    WhisperModel(d.asr_model, device="cuda", compute_type="float16", ...)

它在真实机器上会以三种方式坑人，而且三种表现**完全一样**——服务起不来或
听不懂人话，日志里却看不出是哪个：

    1. faster_whisper 包没装          → ImportError，只 catch 了这一种
    2. 权重没下完（HF 半途丢下配置）  → 抛一个跟"缺资源"无关的错，且没 catch
    3. 8GB 显存不够 float16           → CUDA OOM，同样没 catch，直接把服务带崩

现在拆成"先体检 → 再加载 → 失败带原因退到云端降级链"三步，
跟 services/audio/tts.py 保持同一套规矩。
"""
from __future__ import annotations

import os
from typing import Any

# 与 scripts/check_assets.py、services/audio/tts.py 用同一套判定，
# 避免"盘点说好了、加载却炸"这种两处口径不一致的情况。
_WEIGHT_EXTS = (".bin", ".safetensors", ".pt", ".onnx")
_MIN_WEIGHT_BYTES = 400_000_000      # large-v3-turbo 约 1.6GB(float16)/0.8GB(int8)


def _weights_present(model_dir: str) -> tuple[bool, str]:
    if not model_dir or not os.path.isdir(model_dir):
        return False, "目录不存在：%s" % (model_dir or "(未配置)")
    total = 0
    count = 0
    incomplete = 0
    for root, _dirs, files in os.walk(model_dir):
        for fn in files:
            if fn.endswith(".incomplete"):
                incomplete += 1
                continue
            if fn.lower().endswith(_WEIGHT_EXTS):
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                    count += 1
                except OSError:
                    pass
    if incomplete:
        return False, "权重下载未完成（%d 个 .incomplete 残留）" % incomplete
    if count == 0:
        return False, "只有配置/分词文件，权重未下载：%s" % model_dir
    if total < _MIN_WEIGHT_BYTES:
        return False, "权重不完整（%.0f MB < %.0f MB）：%s" % (
            total / 1e6, _MIN_WEIGHT_BYTES / 1e6, model_dir)
    return True, "%d 个权重文件 %.0f MB" % (count, total / 1e6)


def _cuda_usable() -> bool:
    """torch 能用到 CUDA 吗。没装 torch 或装成 CPU 版都算不可用。"""
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:                                          # noqa: BLE001
        return False


def resolve_device(device: str) -> tuple[str, str]:
    """把 "auto" 解析成实际设备。返回 (设备, 说明)。"""
    d = (device or "auto").strip().lower()
    if d in ("cuda", "gpu"):
        return "cuda", "配置指定"
    if d in ("cpu",):
        return "cpu", "配置指定"
    # auto
    return ("cuda", "检测到 CUDA") if _cuda_usable() else ("cpu", "未检测到 CUDA，退回 CPU")


def resolve_model_path(model_root: str, model_name: str) -> str:
    """把 (根目录, 模型名) 解析成 faster-whisper 能直接吃的路径。

    **这里踩过一个真坑**：faster-whisper 的第一个参数既可以是本地目录，
    也可以是 HF 仓库名。传 "large-v3-turbo" 这种裸名字时，它**不会**去找
    `models/asr/large-v3-turbo`，而是当成 HF repo 去另下一个仓库
    （实测解析到 mobiuslabsgmbh/faster-whisper-large-v3-turbo），
    于是：权重明明已经下好了，它却重新下载、失败、留下一个坏缓存，
    报 "model.bin is incomplete"——错误信息跟真正原因（路径解析）毫无关系。

    所以这里显式拼出本地目录；拼不出来再退回原值让它走 HF。
    """
    if not model_name:
        return ""
    # 本身就是路径（含分隔符或是已存在目录）→ 直接用
    if os.path.isdir(model_name) or ("/" in model_name or "\\" in model_name):
        return model_name
    candidate = os.path.join(model_root or "", model_name)
    return candidate if os.path.isdir(candidate) else model_name


def asr_readiness(model_root: str, model_name: str, device: str = "auto",
                  compute_type: str = "int8_float16") -> tuple[bool, str, dict]:
    """只体检、不加载。返回 (是否可尝试加载, 原因, 解析后的参数)。

    顺序刻意如此：包 → 权重 → 设备。第一个不满足的就是真正卡点，
    这样日志能直接说"去补什么"。
    """
    try:
        import importlib.util
        if importlib.util.find_spec("faster_whisper") is None:
            return False, "faster-whisper 包未安装：pip install faster-whisper", {}
    except Exception as e:                                     # noqa: BLE001
        return False, "faster_whisper 探测失败：%s" % e, {}

    model_dir = os.path.join(model_root or "models/asr", model_name or "")
    ok, why = _weights_present(model_dir)
    if not ok:
        return False, why + "（跑 python scripts/fetch_resources.py --only asr 补齐）", {}
    # 只有确认本地目录存在时，才把它当路径用；否则别硬塞——
    # 塞了一个不存在的目录会让 faster-whisper 走 HF 下载，路径问题又变成网络问题。

    dev, why_dev = resolve_device(device)
    # CPU 上跑 int8_float16 没意义（float16 在 CPU 上反而更慢），换成 int8
    ctype = compute_type
    if dev == "cpu" and "float16" in ctype:
        ctype = "int8"
        why_dev += "；CPU 下改用 int8"
    return True, "权重齐备（%s，设备 %s/%s）" % (why, dev, why_dev), {
        "device": dev, "compute_type": ctype, "path": model_dir,
    }


def transcribe_guarded(model, audio, *, language: str = "zh",
                       max_no_speech: float = 0.6, min_logprob: float | None = None,
                       **kw) -> str:
    """包一层防幻觉的转录。**实测出来的坑，不是理论推测。**

    本机实测（large-v3-turbo / int8_float16）：喂 3 秒纯静音，
    Whisper 自信满满地吐出：
        "优优独播剧场——YoYo Television Series Exclusive"
        "请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"
    而且 no_speech_prob = 0.000、avg_logprob = -0.13 —— 它对幻觉
    **极其自信**，所以调 no_speech_threshold 完全无效（试过，照样吐字）。

    后果很具体：房间里没人说话时，数字人会"听见"一段不存在的话，
    然后自己跟自己聊起来。

    有效的防线是 vad_filter=True（实测静音下直接返回空）。
    但它依赖每个调用方记得传——所以在这里强制兜底，
    再叠一道 no_speech_prob 过滤，双保险。

    min_logprob 默认不开：真实噪声语音的对数概率有时会低于经验阈值，
    贸然过滤会吃掉正常输入，等有真实语料调过再启用。
    """
    kw.setdefault("vad_filter", True)
    segments, _info = model.transcribe(audio, language=language, **kw)
    parts = []
    for s in segments:
        if max_no_speech is not None and getattr(s, "no_speech_prob", 0.0) > max_no_speech:
            continue
        if min_logprob is not None and getattr(s, "avg_logprob", 0.0) < min_logprob:
            continue
        parts.append(s.text)
    return "".join(parts)


class StubASR:
    """体检没过时的占位：不识别，返回空串。

    跟 PassthroughTTS 一样，`produces_text()` 返回 False，
    让上层能区分"听懂了但没话"和"根本没听"。
    """

    def __init__(self, reason: str = "") -> None:
        self.reason = reason or "未配置可用引擎"

    def produces_text(self) -> bool:
        return False

    def describe(self) -> str:
        return "StubASR(不识别: %s)" % self.reason

    def transcribe(self, audio, language: str = "zh", **kw) -> str:
        return ""


def build_asr(*, model_root: str = "models/asr", model_name: str = "large-v3-turbo",
              device: str = "auto", compute_type: str = "int8_float16",
              num_workers: int = 1, log=None) -> tuple[Any, str]:
    """返回 (引擎实例, 人类可读说明)。失败时返回 StubASR 而不是抛异常。

    不抛异常是有意的：ASR 起不来不该让整个 dialogue 服务挂掉，
    还有云端降级链能顶上。但必须**说出原因**。
    """
    ok, why, params = asr_readiness(model_root, model_name, device, compute_type)
    if not ok:
        if log:
            log.warning("本地 ASR 不可用：%s", why)
        return StubASR(why), why

    try:
        from faster_whisper import WhisperModel
        # 体检已确认本地目录存在，这里显式用**路径**而不是裸模型名：
        # 传裸名字会让 faster-whisper 当成 HF repo 另下一个仓库（见
        # resolve_model_path 的注释），权重明明在却报 "model.bin is incomplete"。
        path = params.get("path") or resolve_model_path(model_root, model_name)
        m = WhisperModel(
            path,
            device=params["device"],
            compute_type=params["compute_type"],
            num_workers=num_workers,
            download_root=model_root,
            local_files_only=os.path.isdir(path),   # 本地有了就别再联网
        )
        desc = "WhisperModel(%s, %s/%s)" % (model_name, params["device"],
                                            params["compute_type"])
        if log:
            log.info("本地 ASR 已加载：%s", desc)
        return m, desc
    except Exception as e:                                     # noqa: BLE001
        why2 = "加载失败（体检已过：%s）：%s" % (why, e)
        if log:
            log.warning("本地 ASR %s", why2)
        return StubASR(why2), why2

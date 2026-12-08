"""TTS 引擎适配层。

AVATAR 模式的音色来源有两种，按"要不要自己的音色"分叉：

    A. Zero-shot 克隆（推荐起步）
       上传 3–10 秒本人录音 → 直接合成，**无需训练**。
       代表：CosyVoice2、GPT-SoVITS v2 的 zero-shot、Fish-Speech。
       优点：今天就能用；缺点：音色稳定性略差，长句偶有跑调。

    B. 微调克隆（音色最像）
       30 分钟–2 小时本人录音 → 云 GPU 微调 → 本机推理。
       代表：GPT-SoVITS 微调、CosyVoice 微调。
       优点：相似度高、语气稳；缺点：要训练，且 8GB 显存推理需 fp16 + 小模型。

接口统一为：stream(text, sample_rate) -> Iterator[np.ndarray(float32, 1D)]
这样 services/dialogue 不需要知道底下是哪个引擎。
"""
from __future__ import annotations

import io
import os
from typing import TYPE_CHECKING, Iterator

import numpy as np

from libs import nexusflow_auth

if TYPE_CHECKING:                      # 只在类型检查时引入，运行时不碰（避免路径问题）
    from libs.expression import Prosody

# 权重扩展名：与 scripts/check_assets.py 的判定保持一致。
# 这里同样不能只看"目录里有文件"——HF 半途下载会先落下 config/tokenizer，
# 那时 CosyVoice2 会在真正 load 时才炸，而日志里只留一句"加载失败"。
_WEIGHT_EXTS = (".safetensors", ".pt", ".bin", ".onnx", ".pth")
_MIN_WEIGHT_BYTES = 500_000_000     # CosyVoice2-0.5B 权重约 2GB


def _weights_present(model_dir: str) -> tuple[bool, str]:
    """模型目录里到底有没有权重。返回 (是否有, 人类可读说明)。"""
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


def _is_cosyvoice3_dir(model_dir: str) -> bool:
    """模型目录是不是 Fun-CosyVoice3（按官方 ``cosyvoice3.yaml`` 判定）。

    CosyVoice2 / CosyVoice3 的目录布局不同：前者有 ``cosyvoice2.yaml``，
    后者有 ``cosyvoice3.yaml``。只做"目录里有没有这个文件"的判断，
    不猜模型名、不联网——和 ``_weights_present`` 同一条纪律：
    **判据必须是磁盘上可核对的事实**。
    """
    if not model_dir:
        return False
    try:
        return os.path.isfile(os.path.join(os.fspath(model_dir), "cosyvoice3.yaml"))
    except (TypeError, OSError):
        return False


# Fun-CosyVoice3 的 LLM 输入要求带系统前缀（官方 example.py 的写法）：
#   跨语种 → 前缀拼在 tts_text 前面；
#   零样本 → 前缀拼在 prompt_text（参考音逐字稿）前面。
# 缺了 <|endofprompt|> 时 CosyVoice3LM 会在 llm_job 线程里 assert，
# **主线程只会一直等结果**——症状像"合成卡死"，不是报错。实测踩过。
_CV3_SYS_PREFIX = "You are a helpful assistant.<|endofprompt|>"


class BaseTTS:
    def stream(self, text: str, sample_rate: int) -> Iterator[np.ndarray]:
        raise NotImplementedError

    def close(self) -> None:
        pass

    # ---- 是否为"真引擎"。占位实现出的是静音，必须让上层能问出来，
    #      否则"没声音"这件事在链路里是隐形的（跟 singing/avatar 同一条规矩）。
    def produces_audio(self) -> bool:
        return True

    def takes_prosody(self) -> bool:
        """引擎自己吃不吃韵律参数。

        False = 参数传进去会被无视，上层得改用 ``expression.apply_prosody``
        在 PCM 上落韵律（见 libs/config 的 prosody_enabled）。
        这条规矩和 ``produces_audio`` 一样：不能让"参数被丢了"这件事隐形。
        """
        return bool(self.prosody_parts())

    def prosody_parts(self) -> set[str]:
        """引擎**原生接管**的韵律维度，取值来自 {"rate", "pitch", "energy"}。

        粒度比 takes_prosody() 细一层，因为有的引擎只吃其中一部分：
        CosyVoice 只认 rate（speed），pitch/energy 得在 PCM 上补。
        上层拿 ``全量 - 本方法`` 的差集去调 ``apply_prosody``，
        这样既不会丢参数，也不会把 rate 算两遍（引擎变一次、PCM 再变一次）。
        """
        return set()

    def describe(self) -> str:
        return type(self).__name__


# ===== 情感指令通道（instruct2）：实测不可用，已停用 ================
# 曾经把 instruct2 当 CosyVoice 的情感旋钮（传一句"用兴奋的语气说"）。
# 2026-10-21 在 RTX 4070 Laptop 8GB 上用 **Whisper 听写回验** 后推翻了这个设计，
# 两个问题都是稳定复现（9 个样本无一例外）：
#
#   ① **它把指令本身念出来**。听到的是
#      「用刚收到好消息忍不住笑出来的语气，语速轻快，尾音微微上扬。今天的天气真不错呢。」
#      而不是「今天的天气真不错呢」。换成官方 webui 那种祈使句
#      （"用开心的语气说这句话"）也一样念。
#   ② **语速掉一半**：同一句话 5.2 字/秒 → 1.9~2.9 字/秒，因为多念了那一串。
#
# 猜测的原因在源码里：frontend_instruct2 把 llm_prompt_speech_token 删掉了，
# 于是 LLM 只看到"指令文本 + 正文文本"两段字，**没有任何声学线索告诉它
# 前一段是元指令**，就照单全念。零样本通道带着参考音的 speech token，
# 模型知道前面的文字是参考音对应的内容、不是要念的东西。
#
# 结论：情感不能交给 instruct2。改成「零样本出清晰的声音 + speed 控语速 + PCM
# 落音调/能量」（见 CosyVoiceTTS.prosody_parts）。
# 改这些文案等于改模型行为，改完必须重听。
# ==================================================================
# CosyVoice 装不上的原因，实测（2026-10-21，Windows 11 / RTX 4070 Laptop 8GB）
# ---------------------------------------------------------------------------
# **不是"Windows 不支持"，是"必须走 conda，pip 走不通"**。三个包各自卡在不同的地方：
#
#   pynini      PyPI 上只有 sdist（源码包）。实测 Windows × Python 3.9/3.10/3.11/
#               3.12/3.13 **全都没有 wheel**——是平台硬墙，不是版本问题，降 Python
#               救不了。它底层要 OpenFst，Windows 上现场编译基本没戏。
#               → 但 conda-forge 有编译好的 Windows 版，官方 README 也明确要求用 conda。
#   deepspeed   Windows 只有 py3.9 / 3.10 / 3.11 的预编译 wheel。
#               → 这就是为什么环境必须锁 **Python 3.10**（官方 README 也是 3.10）。
#   matcha-tts  Python 3.12+ 构建会报 pkgutil.ImpImporter 已被移除 → 用 3.10 自然避开。
#   ttsfrd      官方给的 wheel 是 linux_x86_64，Windows 装不了。
#               → 但官方说"非必需"，不装就回落到 wetext（WeTextProcessing）。
#
# 所以正确姿势是 conda 建环境，别拿 pip 硬上：
#     conda create -n cosyvoice -y python=3.10
#     conda activate cosyvoice
#     conda install -y -c conda-forge pynini==2.1.6
#     pip install -r requirements.txt        # CosyVoice 官方仓库里的
#
# 这条路没走之前，EdgeTTS 就是主引擎（见 build_tts）——它不吃显卡、pip 就能装。
_COSYVOICE_INSTALL_HINT = (
    "cosyvoice 包未安装——注意它**不能用 pip 直接装**：pynini 在 Windows 上"
    "没有任何 Python 版本的 wheel（实测 3.9~3.13 全无），必须走 conda："
    "conda create -n cosyvoice -y python=3.10 && conda activate cosyvoice && "
    "conda install -y -c conda-forge pynini==2.1.6，再按官方 README 装其余依赖"
    "（Python 锁 3.10 是因为 deepspeed 在 Windows 上只有 3.9/3.10/3.11 的 wheel）"
)


def _prime_cosyvoice_path(root: str = "") -> str:
    """把 CosyVoice 源码仓库挂进 sys.path，返回最终用的根目录。

    CosyVoice **不是 pip 包**：官方只给源码仓库，clone 下来之后
    ``import cosyvoice`` 依然会 ModuleNotFoundError——仓库根和它自带的
    third_party/Matcha-TTS 都得自己挂到 sys.path 上。
    不挂的话症状很迷惑：conda 环境里明明 torch/transformers 都在、权重也下载了，
    /health 却一口咬定"cosyvoice 包未安装"。
    """
    import sys

    root = (root or "").strip() or os.environ.get("COSYVOICE_ROOT", "").strip()
    if not root:
        return ""
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        return ""
    # 逐个 insert(0)，所以**倒着**遍历才能排出目标顺序：
    # Matcha-TTS 最终要落在仓库根前面。顺序反了的话，仓库里那个同名
    # third_party 目录会让 Matcha 的 import 落到错误的包上——
    # 而这种错只在真加载模型时才炸，很难查。
    for p in (root, os.path.join(root, "third_party", "Matcha-TTS")):
        if p not in sys.path:
            sys.path.insert(0, p)
    return root


class CosyVoiceTTS(BaseTTS):
    """零样本克隆：cosyvoice 包 + 权重 + 参考音频 + **参考音的逐字转录**。

    转录是**默认通道**的硬要求（缺了零样本会幻觉，见下），但不是唯一通道：
    人格素材若是**没有逐字稿的外语原声**（如剑魔英文台词），传空转录即可
    自动改走 ``inference_cross_lingual``——只借音色、不需要 prompt 文本
    （见 ``stream``）。全局配置（``tts_prompt_text``）仍要求非空。

    转录那一条是最容易漏、也最要命的。实测（Whisper 听写回验，2026-10-21）：
        有转录：22 字的话 4.24 秒说完，5.2 字/秒，逐字正确
        无转录：同一句 12.48 秒，1.8 字/秒，听出来是
                「同法可以有事你在重複公務，五欲言朝對五欲去，頭表同複…」
                和原文毫无关系——模型在幻觉，而且跑满了 max_len 上限。

    源码里其实有这个提示（cosyvoice/cli/cosyvoice.py）：
        len(tts_text) < 0.5 * len(prompt_text) → "this may lead to bad performance"
    但 prompt_text 传空字符串时这个检查根本不触发，等于没有护栏。
    所以这里把转录做成**硬要求**：没有就别用 CosyVoice，退回 Edge（见 build_tts）。
    """

    def __init__(self, model_dir: str, prompt_wav: str, prompt_text: str,
                 log=None, cosyvoice_root: str = "") -> None:
        _prime_cosyvoice_path(cosyvoice_root)
        import torch

        self.log = log
        # 按模型目录自动认版本：CV3 目录走 AutoModel，CV2 保持原构造路径。
        # 为什么不能无条件用 AutoModel：CV3 的 __init__ **没有 load_jit 参数**，
        # 老的 `CosyVoice2(..., load_jit=False)` 传过去会 TypeError；反过来
        # 用 CosyVoice2 加载 CV3 目录则会报 "do not use this for CosyVoice3"。
        # 两条分支各自保留原来的入参，CV2 行为逐字节不变。
        self._is_cv3 = _is_cosyvoice3_dir(model_dir)
        if self._is_cv3:
            from cosyvoice.cli.cosyvoice import AutoModel
            self.model = AutoModel(model_dir=model_dir, fp16=True)
        else:
            from cosyvoice.cli.cosyvoice import CosyVoice2
            self.model = CosyVoice2(model_dir, load_jit=False,
                                    load_trt=False, fp16=True)
        self.prompt_wav = prompt_wav
        self.prompt_text = prompt_text
        self._torch = torch

    def set_prompt(self, prompt_wav: str, prompt_text: str) -> None:
        """热切换参考音（多人格：激活谁就用谁的音色），不重载模型权重。

        零样本克隆的音色完全由 (prompt_wav, prompt_text) 决定，模型权重不变——
        所以换音色只是换这两个属性，下一次 stream() 合成即生效。
        转录必须与参考音配套（CosyVoice 硬要求，缺了模型幻觉），调用方保证传对。
        """
        self.prompt_wav = prompt_wav
        self.prompt_text = prompt_text

    def takes_prosody(self) -> bool:
        # 只吃 speed（语速）。音调/能量得靠 PCM——见 prosody_parts。
        return True

    def prosody_parts(self) -> set[str]:
        """CosyVoice 原生接管的韵律维度。

        只有 rate（通过 speed 参数，在 mel 上插值，比 PCM 重采样干净）。
        pitch / energy 它不认，交给 libs.expression.apply_prosody 在 PCM 上落。
        """
        return {"rate"}

    def stream(self, text: str, sample_rate: int, *,
               prosody: "Prosody | None" = None) -> Iterator[np.ndarray]:
        # 两条通道，按"有没有参考音转录"分叉：
        #   * 有转录 → 零样本（音色 + 语气都最贴）；
        #   * 没有转录 → 跨语种（只用参考音的音色，不需要 prompt 文本）。
        # instruct2 一律不用——它会把指令念出来（见文件头说明）。
        #
        # 跨语种为什么必须有：人格素材常常是**外语**原声（如剑魔的英文台词）
        # 且没有逐字稿。零样本硬塞空 prompt_text 会整体幻觉（实测吐 12 秒胡话），
        # 而跨语种通道本来就把 prompt 文本从 LLM 里删掉，只留声学特征——
        # 正好适合"没有转录的英文原声 → 说中文"。
        #
        # 两个必须注意的实现细节：
        #   1. speed 必须配 stream=False：源码 token2wav 里有
        #        assert speed change only support non-stream inference mode
        #      变速 + 流式会直接 AssertionError。反正是整段合成后再下发。
        #   2. 这个接口是 **generator，长文本会被切成多段逐段 yield**。
        #      只取最后一段会把前面的话整个丢掉（实测丢掉过一半内容）。
        prompt_text = (self.prompt_text or "").strip()
        if self._is_cv3 and prompt_text:
            # CV3 零样本：系统前缀 + 逐字稿（官方 example.py 的格式）
            prompt_text = _CV3_SYS_PREFIX + prompt_text
        if prompt_text:
            gen = self.model.inference_zero_shot(
                text, prompt_text, self.prompt_wav,
                stream=False, speed=self._speed(prosody),
            )
        else:
            # CV3 跨语种：prompt_text 为空，系统前缀必须拼在正文前面
            tts_text = (_CV3_SYS_PREFIX + text) if self._is_cv3 else text
            gen = self.model.inference_cross_lingual(
                tts_text, self.prompt_wav,
                stream=False, speed=self._speed(prosody),
            )
        for out in gen:
            wav = out["tts_speech"].squeeze(0).cpu().numpy().astype("float32")
            src_sr = self.model.sample_rate
            yield _resample(wav, src_sr, sample_rate)

    def _speed(self, prosody: "Prosody | None") -> float:
        """韵律的语速倍率 → CosyVoice 的 speed（>1 更快）。

        CosyVoice 的 speed 是把 mel 插值到 原长/speed，语义与 Prosody.rate 一致。
        夹在 [0.75, 1.30]：官方默认 1.0，再快会糊字、再慢会拖沓。
        """
        if prosody is None:
            return 1.0
        return _clamp(float(prosody.rate), 0.75, 1.30)

    def describe(self) -> str:
        return "CosyVoiceTTS(零样本, 韵律=rate only)"


def cosyvoice_readiness(model_dir: str, prompt_wav: str,
                        prompt_text: str = "",
                        cosyvoice_root: str = "") -> tuple[bool, str]:
    """只做"能不能起来"的前置体检，不加载模型（加载一次要几十秒到几分钟）。

    返回 (是否可尝试加载, 原因)。四样按顺序查，第一个不满足的就是真正卡点，
    这样日志里能直接给出"去补什么"，而不是一句笼统的"加载失败"。
    """
    # 必须先挂路径再 find_spec，否则仓库明明在磁盘上也会被判成"包未安装"
    _prime_cosyvoice_path(cosyvoice_root)
    try:
        import importlib.util
        if importlib.util.find_spec("cosyvoice") is None:
            return False, _COSYVOICE_INSTALL_HINT
    except Exception as e:
        return False, "cosyvoice 包探测失败：%s" % e
    ok, why = _weights_present(model_dir)
    if not ok:
        return False, why + "（跑 python scripts/fetch_resources.py --only tts 补齐）"
    if not prompt_wav or not os.path.isfile(prompt_wav):
        return False, "缺本人参考音 %s：录 5~10 秒干净普通话放进来" % (prompt_wav or "(未配置)")
    if not (prompt_text or "").strip():
        # 这条不是洁癖。实测没有转录时模型会跑满 max_len 上限吐 12 秒胡话，
        # 而 CosyVoice 源码里的"too short than prompt text"检查对空字符串不触发。
        return False, ("缺参考音的逐字转录（config 的 tts_prompt_text）："
                       "不填会让零样本通道整体幻觉，必须和录音内容一字不差")
    return True, "权重、参考音与转录齐备"


class EdgeTTS(BaseTTS):
    """在线 TTS 兜底：微软 Edge 的云端音色（zh-CN-XiaoyiNeural 等）。

    为什么要有这个引擎
    ------------------
    CosyVoice2 **装不上是常态，但不是因为"Windows 不支持"**——
    是它必须走 conda 路线（见 services/audio/tts.py 顶部说明），
    而本机没装 conda，于是这条路上任何一个包都拿不到。
    堵死的后果是**整条数字人链路永远不出声**。
    这不是"音量没开"这种小问题，是产品不成立。

    所以先接一个装得上（`pip install edge-tts` 纯 Python）、音色也拿得出手的
    引擎，让链路先出声；CosyVoice2 装成了它会自动让位（见 build_tts）。

    代价：要联网；且只有 rate/volume/pitch 三个旋钮（情感表达的上限）。
    离线时合成会失败，并按规矩**带原因降级**到静音占位，不会假装自己在说话。
    """

    DEFAULT_VOICE = "zh-CN-XiaoyiNeural"      # 年轻女声，贴合鲸鱼娘的人设

    # Edge 的 pitch 是**绝对频率偏移（Hz）**，不是半音。半音→Hz 要先假定一个
    # 基频：女声取 190Hz 量级，1 半音 ≈ 5.6Hz。再夹到 ±25Hz——
    # 兴奋的满值（+3 半音 ≈ +17Hz）已经足够"提起来"，再高就成卡通音了。
    _HZ_PER_SEMITONE = 5.6
    _HZ_MIN, _HZ_MAX = -25.0, 25.0
    # rate / volume 是百分比。各自夹紧：语速慢到 -30% 就没人听，
    # 音量 +20% 以上 MP3 会削顶。
    _RATE_PCT_MIN, _RATE_PCT_MAX = -30.0, 30.0
    _VOL_PCT_MIN, _VOL_PCT_MAX = -25.0, 20.0

    def __init__(self, voice: str = "", log=None, *,
                 rate: str = "+0%", pitch: str = "+0Hz") -> None:
        import importlib.util
        if importlib.util.find_spec("edge_tts") is None:
            raise ImportError("edge_tts 未安装：pip install edge-tts")
        self.voice = voice or self.DEFAULT_VOICE

        self.rate = rate
        self.pitch = pitch
        self.log = log

    def set_voice(self, voice: str) -> None:
        """热切源音色（按人格）。调用方须持有合成锁，避免并发两句串音。"""
        if voice and voice != self.voice:
            self.voice = voice

    def prosody_parts(self) -> set[str]:
        # 三个旋钮全是引擎原生的——比在 PCM 上变速变调干净得多，
        # 所以 PCM 那条路对 Edge 完全不用走。
        return {"rate", "pitch", "energy"}

    def stream(self, text: str, sample_rate: int, *,
               prosody: "Prosody | None" = None) -> Iterator[np.ndarray]:
        import edge_tts
        import soundfile as sf

        rate, volume, pitch = self._prosody_knobs(prosody)
        # stream_sync 是同步生成器——FastAPI 的同步端点在线程池里跑，
        # 这里再开 asyncio.run 会和已运行的 loop 打架。
        mp3 = b""
        for chunk in edge_tts.Communicate(
            text, self.voice, rate=rate, volume=volume, pitch=pitch
        ).stream_sync():
            if chunk["type"] == "audio":
                mp3 += chunk["data"]
        if not mp3:
            return
        # edge-tts 只出 24k/48kbps 的 mp3；libsndfile ≥1.1 能直接读，
        # 省掉 ffmpeg / pydub 这一坨外部依赖。
        with sf.SoundFile(io.BytesIO(mp3)) as f:
            x = f.read(dtype="float32", always_2d=False)
            src_sr = f.samplerate
        if x.ndim > 1:
            x = x.mean(axis=1)
        yield _resample(x, src_sr, sample_rate)

    def _prosody_knobs(self, prosody: "Prosody | None") -> tuple[str, str, str]:
        """``Prosody`` → Edge 的 (rate, volume, pitch)。

        格式必须严格是 ``^[+-]\\d+%$`` / ``^[+-]\\d+Hz$``——edge-tts 用正则卡，
        小数或漏符号会直接抛 ValueError，把整句合成搞挂。所以这里统一
        ``%+d`` 格式化（0 也能是 "+0%"），并先夹紧再格式化。
        """
        if prosody is None:
            return _pct(self.rate), "+0%", _hz(self.pitch)
        rate = _clamp(round((prosody.rate - 1.0) * 100),
                      self._RATE_PCT_MIN, self._RATE_PCT_MAX)
        vol = _clamp(round((prosody.energy - 1.0) * 100),
                     self._VOL_PCT_MIN, self._VOL_PCT_MAX)
        hz = _clamp(round(prosody.pitch_semitones * self._HZ_PER_SEMITONE),
                    self._HZ_MIN, self._HZ_MAX)
        return "%+d%%" % int(rate), "%+d%%" % int(vol), "%+dHz" % int(hz)

    def describe(self) -> str:
        return "EdgeTTS(%s, 韵律=rate/volume/pitch)" % self.voice


def edge_tts_readiness() -> tuple[bool, str]:
    """EdgeTTS 能不能用：只查包在不在，不联网试探（试探会让启动变慢）。"""
    try:
        import importlib.util
        if importlib.util.find_spec("edge_tts") is None:
            return False, "edge-tts 包未安装：pip install edge-tts"
    except Exception as e:                                    # noqa: BLE001
        return False, "edge-tts 包探测失败：%s" % e
    return True, "包已装（联网即可合成）"


def _build_edge(d, log=None, *, fallback_reason: str = "") -> BaseTTS:
    """构造 EdgeTTS；装不了就带原因退回静音占位。"""
    ok, why = edge_tts_readiness()
    if not ok:
        return _mark_fallback(PassthroughTTS(log, reason=why or fallback_reason),
                              why or fallback_reason)
    try:
        return _mark_fallback(EdgeTTS(getattr(d, "tts_voice", "") or "", log),
                              fallback_reason)
    except Exception as e:                                    # noqa: BLE001
        if log:
            log.warning("EdgeTTS 初始化失败: %s", e)
        return _mark_fallback(PassthroughTTS(log, reason="EdgeTTS 初始化失败: %s" % e),
                              "EdgeTTS 初始化失败: %s" % e)


def _mark_fallback(engine: BaseTTS, reason: str) -> BaseTTS:
    """给「降级品」打标记：引擎不是配置里要的那个，而是在替补。

    上层（services/api/main.py 的 _tts）按这个标记决定冷却后要不要重建。
    为什么不在上层猜类名：测试会注入假引擎（_RecordingTTS），类名猜法会把它
    当成降级、进而去加载真模型——整套 TTS 用例就会被拖垮（实测 5 条失败）。
    """
    if reason:
        engine.fallback_reason = reason
    return engine


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})


def _no_proxy_opener():
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _open_local(url_or_req, timeout: float):
    """访问回环地址时**绕过系统代理**。

    踩过的坑：本机代理是开着的（``http_proxy`` / ``HTTP_PROXY`` 都在环境里），
    ``urllib.request.urlopen`` 会一视同仁地把 ``http://127.0.0.1:9881`` 也送去代理，
    代理连不上你本机的端口，于是稳定返回：

        HTTP Error 502: upstream connect failed: 由于目标计算机积极拒绝 (os error 10061)

    这个错**极像"服务没起"**，第一反应一定是去查进程，而服务其实好好监听着。
    更糟的是 `kokoro_readiness()` 也会因此判"不可用" → 整体静默降级到 Edge，
    UI 上看起来"Kokoro 没生效"，日志里只有一句"服务连不上"。

    所以：回环地址一律用不带 ProxyHandler 的 opener；非回环（配了远端 Kokoro 服务）
    仍走环境代理——那是合理的，公司网络里访问外网服务本来就要代理。
    """
    import urllib.parse
    import urllib.request

    target = getattr(url_or_req, "full_url", url_or_req)
    host = (urllib.parse.urlsplit(target).hostname or "").lower()
    if host in _LOOPBACK_HOSTS:
        return _no_proxy_opener().open(url_or_req, timeout=timeout)
    return urllib.request.urlopen(url_or_req, timeout=timeout)


class KokoroTTS(BaseTTS):
    """零素材 TTS：Kokoro-82M 的**预置音色**，不用任何本人录音。

    为什么这一类引擎值得单独存在
    ---------------------------
    上面两种（zero-shot / 微调）都以「有本人录音」为前提。现实里最常见的拒绝理由
    就是"我不想用自己的声音数据"。零素材引擎用模型自带的音色包，选一个 id 就出声，
    不需要录音、不需要转录、不需要训练——代价是音色不是你本人的。

    为什么走 HTTP 而不是进程内加载
    -----------------------------
    torch 只装在统一环境 `.venv-ml` 里（见 `scripts/serve_kokoro.py` 顶部），而 API 服务
    跑在**系统 Python 3.13（没有 torch）**上——这是刻意的，装 torch 会把测试基线
    和启动时间一起拖垮。所以照 SoulX-Singer 的老办法：独立环境 + 进程边界。
    多出来的一跳是本地回环，几十微秒，可以忽略。

    协议选 OpenAI 兼容的 `/audio/speech`
    ----------------------------------
    `libs/backends.py:OpenAICompatTTS` 已经把客户端写好了。服务端说同一套话，
    将来换任何别家（LocalAI、vLLM、云厂商）都是**零改动 A/B**，不用再写适配器。
    """

    # 音色 id 形如 zf_001（语言前缀 + 性别 + 编号，v1.1-zh 里是编号而非名字）。这里只做"像不像"的
    # 前置校验，权威白名单在服务端（未知音色它回 400）。
    # 不做成硬编码全集的原因：上游会加音色，本地抄一份迟早过期。
    _VOICE_PREFIXES = ("zf_", "zm_", "af_", "am_", "bf_", "bm_", "jf_", "jm_",
                       "ef_", "em_", "ff_", "if_", "pf_", "hf_", "hm_")

    def __init__(self, url: str, voice: str = "", log=None, *,
                 speed: float = 1.0, timeout: float = 20.0) -> None:
        self.url = (url or "").rstrip("/")
        self.voice = voice or "zf_001"
        # 给上层用：_sync_tts_prompt 的兜底不该拿 Edge 的音色名来喂 Kokoro
        # （那样会被服务端 400），有 configured_voice 就优先用它。
        self.configured_voice = self.voice
        self.speed = float(speed) if speed else 1.0
        self.timeout = float(timeout)
        self.log = log
        self._warned: set[str] = set()

    def prosody_parts(self) -> set[str]:
        # Kokoro 只有 speed 一个原生旋钮；pitch/energy 交给上层在 PCM 上落
        return {"rate"}

    def set_voice(self, voice: str) -> None:
        """按人格热切音色。不认识的就保持原样并**留一条日志**。

        为什么不是抛错：`_sync_tts_prompt` 的兜底是 `dialogue.tts_voice`，那个字段
        在 Edge 引擎下是 ``zh-CN-XiaoyiNeural`` 这类名字。切到 Kokoro 后它仍然会被
        带过来，一抛错就是"整句话合成失败"，代价远大于"维持默认音色 + 一行警告"。
        """
        if not voice or voice == self.voice:
            return
        if voice.startswith(self._VOICE_PREFIXES):
            self.voice = voice
            return
        if voice not in self._warned:
            self._warned.add(voice)
            if self.log:
                self.log.warning(
                    "Kokoro 不认识音色 %r（形如 zf_001），保持 %s；"
                    "按人格换音色请配 dialogue.tts_persona_voice 用 Kokoro 音色 id",
                    voice, self.voice)

    def stream(self, text: str, sample_rate: int, *,
               prosody: "Prosody | None" = None) -> Iterator[np.ndarray]:
        import json as _json
        import urllib.error
        import urllib.request

        import soundfile as sf

        speed = self.speed
        if prosody is not None:
            # 与 EdgeTTS 同样的夹紧思路：慢到 0.7x 以下就听不清，快到 1.4x 开始糊
            speed = _clamp(self.speed * float(prosody.rate or 1.0), 0.7, 1.4)
        body = _json.dumps({
            "model": "kokoro", "input": text, "voice": self.voice,
            "response_format": "wav", "speed": round(speed, 3),
        }).encode("utf-8")
        req = urllib.request.Request(
            self.url + "/audio/speech", data=body,
            headers={"Content-Type": "application/json"})
        try:
            with _open_local(req, self.timeout) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read()[:300].decode("utf-8", "replace")
            raise RuntimeError(f"Kokoro 合成失败 HTTP {e.code}: {detail}") from e
        if not data:
            return
        x, sr = sf.read(io.BytesIO(data), dtype="float32")
        if getattr(x, "ndim", 1) > 1:
            x = x.mean(axis=1)
        yield _resample(x, sr, sample_rate)

    def describe(self) -> str:
        return "KokoroTTS(%s @ %s, 零素材预置音色)" % (self.voice, self.url)


class NexusFlowTTS(BaseTTS):
    """Digital-human adapter for the shared Ascent voice contract.

    Persona/realtime/render orchestration stays in this product. This class
    sends text plus stable voice IDs to NexusFlow, which owns consent, tenant
    isolation, published model versions, inference and generated-audio assets.
    """

    def __init__(
        self,
        *,
        base_url: str,
        voice_profile_id: str,
        voice_model_id: str,
        token: str = "",
        token_provider: nexusflow_auth.NexusFlowTokenProvider | None = None,
        product_id: str = "alt_cunningham",
        account_id: str = "",
        persona_id: str = "",
        project_id: str = "",
        persona_models: dict[str, str] | None = None,
        timeout: float = 300.0,
        log=None,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.token = (token or "").strip()
        self.token_provider = token_provider
        self.voice_profile_id = (voice_profile_id or "").strip()
        self.voice_model_id = (voice_model_id or "").strip()
        self.product_id = (product_id or "alt_cunningham").strip()
        self.account_id = (account_id or "").strip()
        self.persona_id = (persona_id or "").strip()
        self.project_id = (project_id or "").strip()
        self.persona_models = {
            str(key): str(value).strip()
            for key, value in (persona_models or {}).items()
            if str(value).strip()
        }
        self.timeout = float(timeout)
        self.log = log
        self.configured_voice = self.voice_model_id
        # Stable output assets returned by NexusFlow. The product keeps these
        # IDs (never a local path) so generated speech remains auditable.
        self.last_asset_ids: list[str] = []

    def available(self) -> bool:
        auth_ok = bool(self.token)
        if self.token_provider is not None:
            auth_ok = self.token_provider.configured()[0]
        return bool(
            self.base_url
            and auth_ok
            and self.voice_profile_id
            and self.voice_model_id
        )

    def set_voice(self, voice: str) -> None:
        # Legacy _sync_tts_prompt still supplies Edge/Kokoro labels. Only an
        # explicit shared model version may replace the configured model.
        value = (voice or "").strip()
        if value and value in self.persona_models.values():
            self.voice_model_id = value
            self.configured_voice = value

    def set_persona(self, persona_id: str | None) -> None:
        pid = (persona_id or "").strip()
        if not pid:
            return
        self.persona_id = pid
        model_id = self.persona_models.get(pid)
        if model_id:
            self.voice_model_id = model_id
            self.configured_voice = model_id

    def prosody_parts(self) -> set[str]:
        # NexusFlow accepts speed today; pitch/energy are applied to PCM by the
        # existing expression layer.
        return {"rate"}

    def stream(self, text: str, sample_rate: int, *,
               prosody: Prosody | None = None) -> Iterator[np.ndarray]:
        import json as _json
        import urllib.error
        import urllib.request

        import soundfile as sf

        if not self.available():
            raise RuntimeError("NexusFlow voice IDs or credentials are not configured")
        self.last_asset_ids = []
        speed = 1.0
        if prosody is not None:
            speed = _clamp(float(prosody.rate or 1.0), 0.75, 1.30)
        body = _json.dumps({
            "text": text,
            "voice_profile_id": self.voice_profile_id,
            "voice_model_version_id": self.voice_model_id,
            "product_id": self.product_id,
            "account_id": self.account_id,
            "persona_id": self.persona_id,
            "project_id": self.project_id,
            "format": "wav",
            "speed": round(speed, 3),
        }, ensure_ascii=False).encode("utf-8")
        try:
            if self.token_provider is not None:
                raw = self.token_provider.request(
                    "POST",
                    self.base_url + "/v1/audio/speech",
                    body=body,
                    content_type="application/json",
                    timeout=self.timeout,
                )
            else:
                req = urllib.request.Request(
                    self.base_url + "/v1/audio/speech",
                    data=body,
                    headers={
                        "Authorization": "Bearer " + self.token,
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    method="POST",
                )
                with _open_local(req, self.timeout) as response:
                    raw = response.read()
            payload = _json.loads(raw or b"{}")
        except nexusflow_auth.NexusFlowAuthError as exc:
            raise RuntimeError(str(exc)) from exc
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode("utf-8", "replace")
            safe = nexusflow_auth.redact_sensitive(detail)
            raise RuntimeError(f"NexusFlow TTS failed HTTP {exc.code}: {safe}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            safe = nexusflow_auth.redact_sensitive(exc)
            raise RuntimeError(f"NexusFlow TTS is unavailable: {safe}") from exc
        asset_id = str(payload.get("asset_id") or "").strip()
        if not asset_id:
            raise RuntimeError("NexusFlow TTS response did not include asset_id")
        self.last_asset_ids = [asset_id]

        try:
            if self.token_provider is not None:
                data = self.token_provider.request(
                    "GET",
                    self.base_url + "/v1/assets/" + asset_id,
                    headers={"Accept": "audio/wav"},
                    timeout=self.timeout,
                )
            else:
                asset_req = urllib.request.Request(
                    self.base_url + "/v1/assets/" + asset_id,
                    headers={
                        "Authorization": "Bearer " + self.token,
                        "Accept": "audio/wav",
                    },
                    method="GET",
                )
                with _open_local(asset_req, self.timeout) as response:
                    data = response.read()
        except nexusflow_auth.NexusFlowAuthError as exc:
            raise RuntimeError(str(exc)) from exc
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode("utf-8", "replace")
            safe = nexusflow_auth.redact_sensitive(detail)
            raise RuntimeError(
                f"NexusFlow asset download failed HTTP {exc.code}: {safe}"
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            safe = nexusflow_auth.redact_sensitive(exc)
            raise RuntimeError(f"NexusFlow asset download failed: {safe}") from exc
        if not data:
            return
        audio, source_rate = sf.read(io.BytesIO(data), dtype="float32")
        if getattr(audio, "ndim", 1) > 1:
            audio = audio.mean(axis=1)
        yield _resample(audio, source_rate, sample_rate)

    def describe(self) -> str:
        return f"NexusFlowTTS({self.voice_profile_id}/{self.voice_model_id})"


def nexusflow_readiness(
    base_url: str,
    auth: str | nexusflow_auth.NexusFlowTokenProvider,
    voice_profile_id: str,
    voice_model_id: str,
) -> tuple[bool, str]:
    missing = []
    if not (base_url or "").strip():
        missing.append("tts_nexusflow_url")
    if isinstance(auth, nexusflow_auth.NexusFlowTokenProvider):
        configured, auth_reason = auth.configured()
        if not configured:
            missing.append(auth_reason)
    elif not (auth or "").strip():
        missing.append(
            "tts_nexusflow_api_key_ref or "
            "tts_nexusflow_username_ref/tts_nexusflow_password_ref"
        )
    if not (voice_profile_id or "").strip():
        missing.append("tts_nexusflow_voice_profile")
    if not (voice_model_id or "").strip():
        missing.append("tts_nexusflow_voice_model")
    if missing:
        return False, "缺少共享语音配置：" + ", ".join(missing)
    return True, "共享语音网关、运行时凭据引用与稳定声线版本 ID 已配置"


def kokoro_readiness(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    """Kokoro 服务在不在。探的是 /health，不是"能不能 import"。

    这一点和 CosyVoice 不同：那边缺的是包和权重，这边缺的多半是**服务没起**
    （独立进程）。只查包会得出"没问题"然后合成时连接被拒，很难查。
    """
    import json as _json
    import urllib.error
    import urllib.request

    url = (url or "").rstrip("/")
    if not url:
        return False, "未配置 dialogue.tts_kokoro_url"
    try:
        with _open_local(url + "/health", timeout) as r:
            info = _json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, (
            f"Kokoro 服务连不上（{url}）：{e}。先起服务：scripts\\serve_kokoro.bat"
            "（统一环境 .venv-ml；没有就先跑 scripts\\setup_ml_env.bat）")
    if not info.get("ok"):
        return False, f"Kokoro 服务健康检查异常：{info}"
    return True, "服务在线（%d Hz，默认 %s）" % (
        int(info.get("sample_rate") or 0), info.get("default_voice") or "-")


class GPTSoVITSTTS(BaseTTS):
    """微调克隆：需要 GPT-SoVITS 的 api 或本地推理脚本。"""

    def __init__(self, api_url: str, ref_audio: str, ref_text: str, log=None) -> None:
        self.api_url = api_url.rstrip("/")
        self.ref_audio = ref_audio
        self.ref_text = ref_text
        self.log = log

    def stream(self, text: str, sample_rate: int, *,
               prosody: "Prosody | None" = None) -> Iterator[np.ndarray]:
        import requests
        import soundfile as sf

        # 一次请求整句（GPT-SoVITS 的 streaming 支持有限），句级流式已够用
        resp = requests.post(
            f"{self.api_url}/tts",
            json={
                "text": text, "text_lang": "zh",
                "ref_audio_path": self.ref_audio, "prompt_text": self.ref_text,
                "prompt_lang": "zh", "media_type": "wav", "streaming_mode": False,
            },
            timeout=30,
        )
        resp.raise_for_status()
        wav, sr = sf.read(io.BytesIO(resp.content), dtype="float32")
        if wav.ndim > 1:
            wav = wav.mean(axis=1)
        yield _resample(wav, sr, sample_rate)


class PassthroughTTS(BaseTTS):
    """没装引擎时的占位：输出等长静音，保证链路不崩、便于调试下游。

    它出的是**静音**，不是人声。`produces_audio()` 返回 False，上层据此
    在日志/健康检查里明确写出"当前没有声音"，而不是让人以为是音量没开。
    """

    def __init__(self, log=None, reason: str = "") -> None:
        self.log = log
        self.reason = reason or "未配置可用引擎"
        if log:
            log.warning("TTS 引擎未就绪（%s）→ 输出静音占位，不会有人声", self.reason)

    def produces_audio(self) -> bool:
        return False

    def describe(self) -> str:
        return "PassthroughTTS(静音占位: %s)" % self.reason

    def stream(self, text: str, sample_rate: int, *,
               prosody: "Prosody | None" = None) -> Iterator[np.ndarray]:
        # 按 4 字/秒估算时长
        n = int(sample_rate * max(0.5, len(text) / 4.0))
        step = int(sample_rate * 0.1)
        for i in range(0, n, step):
            yield np.zeros(min(step, n - i), dtype="float32")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def trim_silence(pcm: np.ndarray, sample_rate: int, *,
                 threshold: float = 0.005, keep_ms: int = 30) -> np.ndarray:
    """切掉首尾的空白，各留 ``keep_ms`` 的一点点自然余量。

    为什么必须切：Edge 每句会送 160~220ms 的前导空白和 730~1060ms 的尾部空白
    （实测）。不切的后果有两个，都很显眼：

      1. **口型**：驱动时长按整段算，于是话说完了，嘴还在空空气里张合近 1 秒；
      2. **节奏**：每句末尾挂 1 秒空白，听起来就是"念一句歇一下"，正是旁白感。

    按句合成时这个问题会翻倍——两句就有近 2 秒空白。所以每句都要先切。

    ``threshold`` 取 -46dB：只切真正的空白，尾巴上字尾的衰减留着，
    切太狠会把尾音削掉，听起来像被掐断。
    """
    x = np.asarray(pcm, dtype=np.float32).reshape(-1)
    if x.size == 0:
        return x
    loud = np.abs(x) > float(threshold)
    idx = np.flatnonzero(loud)
    if idx.size == 0:
        return x[:0]                       # 全是空白（合成失败？）→ 别留
    margin = int(sample_rate * keep_ms / 1000.0)
    lo = max(0, int(idx[0]) - margin)
    hi = min(x.size, int(idx[-1]) + 1 + margin)
    return x[lo:hi].astype(np.float32)


def _pct(v: str) -> str:
    """归一化百分比 → ``^[+-]\\d+%$``。没符号的 '10%' 会被 edge-tts 直接拒。"""
    s = str(v or "0").strip()
    neg = s.startswith("-")
    digits = s.lstrip("+-").rstrip("%").strip()
    if not digits.isdigit():
        return "+0%"
    return ("-" if neg else "+") + digits + "%"


def _hz(v: str) -> str:
    """归一化频率偏移 → ``^[+-]\\d+Hz$``。"""
    s = str(v or "0").strip()
    neg = s.startswith("-")
    digits = s.lstrip("+-")
    for suffix in ("Hz", "hz", "HZ"):
        if digits.endswith(suffix):
            digits = digits[: -len(suffix)]
            break
    digits = digits.strip()
    if not digits.isdigit():
        return "+0Hz"
    return ("-" if neg else "+") + digits + "Hz"


def _resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    if sr_in == sr_out:
        return x
    n_out = int(len(x) * sr_out / sr_in)
    if n_out <= 0:
        return np.zeros(0, dtype="float32")
    # 线性插值够用：TTS 源采样率通常 22.05k/24k，到 48k 的插值误差可忽略
    idx = np.linspace(0, len(x) - 1, n_out)
    return np.interp(idx, np.arange(len(x)), x).astype("float32")


def build_tts(d, log=None) -> BaseTTS:
    """选一个 TTS 引擎。任何一步失败都会**带原因**降级，绝不静默。

    为什么先体检再加载：CosyVoice2 加载一次要几十秒、吃掉 2GB 显存。
    权重没下完时直接去 load，会先卡很久再抛一个跟"缺资源"毫无关系的错；
    先把三样（包 / 权重 / 参考音）查清，能立刻告诉人该补什么。
    """
    if d.tts_engine == "nexusflow":
        base_url = getattr(d, "tts_nexusflow_url", "")
        profile_id = getattr(d, "tts_nexusflow_voice_profile", "")
        model_id = getattr(d, "tts_nexusflow_voice_model", "")
        try:
            token_provider = nexusflow_auth.provider_from_dialogue(d)
        except nexusflow_auth.NexusFlowAuthError as exc:
            token_provider = None
            auth_error = str(exc)
        else:
            auth_error = ""
        ok, why = nexusflow_readiness(
            base_url,
            token_provider or auth_error,
            profile_id,
            model_id,
        )
        if not ok:
            if log:
                log.warning("NexusFlow TTS 不可用（%s）→ 保持静默占位，不切换到其他音色", why)
            return _mark_fallback(PassthroughTTS(log, reason=why), why)
        try:
            return NexusFlowTTS(
                base_url=base_url,
                voice_profile_id=profile_id,
                voice_model_id=model_id,
                token_provider=token_provider,
                product_id=getattr(d, "tts_nexusflow_product", "alt_cunningham"),
                account_id=getattr(d, "tts_nexusflow_account", ""),
                persona_id=getattr(d, "tts_nexusflow_persona", ""),
                project_id=getattr(d, "tts_nexusflow_project", ""),
                persona_models=getattr(d, "tts_nexusflow_persona_models", {}),
                timeout=float(getattr(d, "tts_nexusflow_timeout_s", 300.0) or 300.0),
                log=log,
            )
        except Exception as exc:  # noqa: BLE001
            if log:
                log.warning("NexusFlow TTS 初始化失败：%s", exc)
            reason = f"NexusFlow TTS 初始化失败: {exc}"
            return _mark_fallback(
                PassthroughTTS(log, reason=reason), reason
            )
    if d.tts_engine == "cosyvoice":
        root = getattr(d, "tts_cosyvoice_root", "")
        ok, why = cosyvoice_readiness(d.tts_model_dir, d.tts_prompt_wav,
                                      d.tts_prompt_text, root)
        if not ok:
            if log:
                log.warning("CosyVoice 不可用（%s）→ 退到 EdgeTTS", why)
            # 关键：**不要直接退回静音**。CosyVoice 起不来的三个原因里，
            # 有一个（conda 环境没建、pynini 拿不到）在这台机器上是持久状态——
            # 那时整条链路会永远不出声。先让能出的声出出来。
            return _build_edge(d, log, fallback_reason=why)
        try:
            ret = CosyVoiceTTS(d.tts_model_dir, d.tts_prompt_wav,
                                d.tts_prompt_text, log, cosyvoice_root=root)
            if log:
                log.info("CosyVoice 已加载：%s", d.tts_model_dir)
            return ret
        except Exception as e:
            if log:
                log.warning("CosyVoice 加载失败（前置体检已通过，属加载期问题）: %s", e)
            return _build_edge(d, log, fallback_reason="CosyVoice 加载失败: %s" % e)
    elif d.tts_engine == "edge":
        return _build_edge(d, log)
    elif d.tts_engine == "kokoro":
        url = getattr(d, "tts_kokoro_url", "") or "http://127.0.0.1:9881"
        ok, why = kokoro_readiness(url)
        if not ok:
            if log:
                log.warning("Kokoro 不可用（%s）→ 退到 EdgeTTS", why)
            # 先让能出的声出出来：service 没起是常见状态，别让整条链路哑掉
            return _build_edge(d, log, fallback_reason=why)
        try:
            ret = KokoroTTS(url, getattr(d, "tts_kokoro_voice", "") or "", log,
                            speed=float(getattr(d, "tts_kokoro_speed", 1.0) or 1.0))
            if log:
                log.info("Kokoro 已连接：%s（%s）", url, why)
            return ret
        except Exception as e:                                # noqa: BLE001
            if log:
                log.warning("Kokoro 初始化失败: %s", e)
            return _build_edge(d, log, fallback_reason="Kokoro 初始化失败: %s" % e)
    elif d.tts_engine == "gptsovits":
        if not os.path.isfile(d.tts_prompt_wav or ""):
            why = "缺本人参考音 %s" % (d.tts_prompt_wav or "(未配置)")
            if log:
                log.warning("GPT-SoVITS 不可用：%s", why)
            return _mark_fallback(PassthroughTTS(log, reason=why), why)
        try:
            return GPTSoVITSTTS(d.tts_api_url, d.tts_prompt_wav, d.tts_prompt_text, log)
        except Exception as e:
            if log:
                log.warning("GPT-SoVITS 加载失败: %s", e)
            return _mark_fallback(PassthroughTTS(log, reason="加载失败: %s" % e),
                                  "加载失败: %s" % e)
    return PassthroughTTS(log, reason="tts_engine=%s（none 或未识别）" % d.tts_engine)

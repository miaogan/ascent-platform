#!/usr/bin/env python3
"""资源盘点：把"跑通每一条链路还需要什么"一次列清，并逐项标注由谁提供。

为什么要有它
------------
`fetch_resources.py` 只管"能自动下载的开源权重"，`bootstrap_min_assets.py` 只管
"素材脚手架"。两者都不回答一个实际问题：**我现在到底还缺什么，哪些必须本人给。**
本脚本把四类东西摊平在一张表里：

    AUTO    我能自动获取（联网下载 / pip 安装），不需要你动手
    MANUAL  需要你本人提供或手动下载（本人素材 / 受限权重 / 商业授权）
    ENV     需要你安装的软件或服务（OBS / 虚拟声卡 / LLM 服务）
    INFO    只需要你确认的前提（不涉及文件）

用法
----
    python scripts/check_assets.py              # 全量盘点
    python scripts/check_assets.py --only ready # 只看已经齐的
    python scripts/check_assets.py --only todo  # 只看还缺的
    python scripts/check_assets.py --json       # 机器可读输出

退出码：全部就绪 0，否则 1（方便放进 CI 或启动前门禁）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from zero_material import SYNTHETIC_PORTRAIT, zero_material_flags  # noqa: E402

# ---------------------------------------------------------------- 分类常量
AUTO = "AUTO"        # 可自动下载/安装
MANUAL = "MANUAL"    # 需本人提供或手动下载
ENV = "ENV"          # 需安装的外部软件/服务
INFO = "INFO"        # 需确认的前提


def _reg_any(cands: list[tuple[str, str]]) -> tuple[bool, str]:
    """注册表探测：任一 (根名, 子键) 存在即返回 True。非 Windows 直接判 False。"""
    if not sys.platform.startswith("win"):
        return False, ""
    try:
        import winreg
    except ImportError:
        return False, ""
    roots = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCR": winreg.HKEY_CLASSES_ROOT,
             "HKCU": winreg.HKEY_CURRENT_USER}
    for root_name, sub in cands:
        root = roots.get(root_name)
        if root is None:
            continue
        try:
            with winreg.OpenKey(root, sub):
                return True, "%s\\%s" % (root_name, sub[:48])
        except OSError:
            continue
    return False, ""


@dataclass
class Item:
    """一项资源。"""

    key: str
    kind: str                      # AUTO / MANUAL / ENV / INFO
    title: str
    need_for: str                  # 缺了它，哪条链路受影响
    how: str = ""                  # 怎么补
    target: str = ""               # 相对 ROOT 的路径（文件类）
    min_bytes: int = 1             # 文件类：小于此体积视为缺失

    # 目录类资源：光"有文件"不算就绪。
    # HF 仓库下载半途会先落下一堆 config/tokenizer 小文件（几 MB），
    # 真正的权重（safetensors/bin/pt）还没落盘时，len(files) 已经 > 0，
    # 于是盘点脚本会报"就绪"——这就是最坑的"看起来好了其实没好"。
    # 所以目录类必须再过一道：权重扩展名 + 权重总体积。
    weight_exts: tuple[str, ...] = ()    # 命中任一即视为权重文件；空=不校验
    min_weight_bytes: int = 0            # 权重文件总体积下限
    pip: str = ""                  # 包类：pip 包名
    import_name: str = ""          # 包类：实际 import 名
    cmd: str = ""                  # 环境类：检测命令
    paths: list[str] = field(default_factory=list)   # 环境类：常见安装位置（Windows）
    # 环境类：注册表检测（Windows）。列表里任一 (根, 子键) 存在即视为就绪。
    # 用于"装了软件但没注册设备"这类只靠文件查不出来的情况——
    # 典型是 OBS 虚拟摄像头：obs64.exe 在，但 DirectShow filter 没注册，
    # pyvirtualcam 照样打不开。
    reg: list[tuple[str, str]] = field(default_factory=list)
    links: list[str] = field(default_factory=list)

    # ---- 检测
    def state(self) -> tuple[bool, str]:
        if self.kind == INFO:
            return False, "待确认"
        if self.reg:
            ok, where = _reg_any(self.reg)
            return (True, "已注册（%s）" % where) if ok else (False, "未注册")
        if self.target:
            p = ROOT / self.target
            if not p.exists():
                return False, "缺失"
            if p.is_dir():
                files = [f for f in p.rglob("*") if f.is_file()]
                if not files:
                    return False, "空目录"
                if self.weight_exts:
                    exts = tuple(e.lower() for e in self.weight_exts)
                    # HF 下载中的文件带 .incomplete 后缀——这是"正在下/已中断"
                    # 的硬信号，比体积判断可靠得多，优先看它。
                    inc = [f for f in files if f.name.endswith(".incomplete")]
                    if inc:
                        done = sum(f.stat().st_size for f in inc)
                        return False, f"下载未完成（{len(inc)} 个 .incomplete，{done / 1e6:.0f} MB）"
                    w = [f for f in files if f.suffix.lower() in exts]
                    wb = sum(f.stat().st_size for f in w)
                    if not w:
                        return (False, f"只有配置/分词文件，权重未下载"
                                       f"（{len(files)} 个小文件）")
                    if wb < self.min_weight_bytes:
                        return (False, f"权重不完整（{wb / 1e6:.1f} MB "
                                       f"< {self.min_weight_bytes / 1e6:.0f} MB，"
                                       f"疑似下载中断）")
                    return True, f"{len(w)} 个权重文件 {wb / 1e6:.0f} MB"
                return True, f"{len(files)} 个文件"
            size = p.stat().st_size
            if size < self.min_bytes:
                return False, f"过小（{size} 字节）"
            return True, f"{size / 1e6:.1f} MB" if size > 1e6 else f"{size} 字节"
        if self.import_name:
            try:
                __import__(self.import_name)
                return True, "已安装"
            except Exception:
                return False, "未安装"
        if self.cmd and shutil.which(self.cmd):
            return True, "已安装"
        for p in self.paths:
            if Path(p).exists():
                return True, "已安装（%s）" % p
        if self.cmd or self.paths:
            return False, "未找到"
        # 无法自动探测的外部条件（如虚拟声卡设备名）：交给人确认
        return False, "需人工确认"


# ---------------------------------------------------------------- 清单
def build_items() -> list[Item]:
    # 零素材路线按**当前配置**判定：仓库里有 synthetic 底图但配置仍是 cosyvoice
    # 时，参考音依然是真缺口，不能一刀切宣布"不用素材"。
    zero_portrait, zero_tts = zero_material_flags(ROOT)
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", "")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", "")
    lmstudio_exe = os.environ.get("LDT_LMSTUDIO_EXE", "")
    obs_exe = os.environ.get("LDT_OBS_EXE", "")
    obs_paths = [
        obs_exe,
        str(Path(program_files) / "obs-studio" / "bin" / "64bit" / "obs64.exe")
        if program_files else "",
        str(Path(program_files_x86) / "obs-studio" / "bin" / "64bit" / "obs64.exe")
        if program_files_x86 else "",
    ]
    lmstudio_paths = [
        lmstudio_exe,
        str(Path(local_appdata) / "Programs" / "LM Studio" / "LM Studio.exe")
        if local_appdata else "",
    ]
    vcable_paths = [
        str(Path(program_files) / "VB" / "Audio") if program_files else "",
    ]
    return [
        # ===== 形象素材 =====
        Item(
            key="portrait", kind=MANUAL,
            title="零素材底图（已随仓库提供）" if zero_portrait else "本人正面照（底图）",
            need_for=("avatar.portrait_source=synthetic，形象已就绪，不需要本人照片"
                      if zero_portrait else
                      "AVATAR / SINGING 的画面来源；没有它数字人只是一张占位图"),
            target=(SYNTHETIC_PORTRAIT if zero_portrait else "data/figure/portrait.jpg"),
            min_bytes=20_000,
            how=("想换成你自己的形象才需要：正面照 → scripts/prepare_portrait.py"
                 if zero_portrait else
                 "给一张正面、光照均匀、脸部占画面约 30% 的照片，"
                 "放到 data/raw/photos/ 后跑 scripts/prepare_portrait.py"),
        ),
        # ===== 音色素材：零素材引擎下降为 INFO，不再计入阻塞 =====
        Item(
            key="prompt_10s", kind=INFO if zero_tts else MANUAL,
            title=("本人参考音（仅 CosyVoice 克隆需要）" if zero_tts
                   else "本人 10 秒干净录音（TTS 参考音）"),
            need_for=("当前 tts_engine 用模型预置音色，不需要任何本人录音"
                      if zero_tts else
                      "CosyVoice2 零样本音色克隆——决定「它说话像不像你」"),
            target="data/consent/prompt_10s.wav", min_bytes=100_000,
            how=("想换成你本人的声音才需要：录 10 秒普通话 + 一字不差的转录"
                 if zero_tts else "安静环境录 10 秒普通话，48kHz 单声道 wav"),
        ),
        Item(
            key="prompt_30s", kind=MANUAL, title="本人 30 秒清唱（唱歌参考音）",
            need_for="SVS（Fish-Speech）零样本音色克隆；SVC 路线可不要",
            target="data/consent/prompt_30s.wav", min_bytes=300_000,
            how="清唱 30 秒（无伴奏），48kHz 单声道 wav",
        ),
        Item(
            key="rvc_train", kind=MANUAL, title="本人 10–30 分钟说话干声（训练语料）",
            need_for="训练 models/rvc/self.pth → MIRROR 模式实时变声",
            target="data/raw/voice", min_bytes=1,
            how="分段落、无噪音、无背景音；交给 RVC 工具链训练",
        ),
        Item(
            key="rvc_sing_train", kind=MANUAL, title="本人 20 分钟+ 清唱干声（训练语料）",
            need_for="训练 models/rvc/self_sing.pth → SINGING / DUET 歌声转换",
            target="data/raw/singing", min_bytes=1,
            how="清唱，尽量跟准音高；比说话模型更挑素材质量",
        ),
        Item(
            key="consent", kind=MANUAL, title="授权/知情记录",
            need_for="合规红线：README §合规红线 1 要求留存凭证",
            target="data/consent", min_bytes=1,
            how="本人自用也建议写一份自我声明（用途、范围、日期）",
        ),

        # ===== 受限权重（需手动下载，官方无直链 / 许可受限）=====
        Item(
            key="inswapper", kind=MANUAL, title="inswapper_128.onnx（换脸权重）",
            need_for="MIRROR / DUET 的实时换脸；缺了 video 服务直通原帧",
            target="models/face/inswapper_128.onnx", min_bytes=10_000_000,
            how="官方声明仅限非商业研究、无公开直链，需从授权渠道获取后放入",
        ),
        Item(
            key="wav2lip", kind=MANUAL, title="wav2lip.pth（口型驱动权重）",
            need_for="AVATAR / SINGING 的嘴部驱动；缺了画面是一张不动的照片",
            target="models/avatar/wav2lip.pth", min_bytes=10_000_000,
            how="个人/研究/非商用；商用请改 MuseTalk 路线",
        ),

        # ===== 可自动获取的开源权重 =====
        Item(
            key="buffalo_l", kind=AUTO, title="InsightFace buffalo_l（人脸检测/106 点）",
            need_for="换脸对齐 + 嘴部 ROI 精确定位",
            target="models/face/buffalo_l",
            weight_exts=(".onnx",), min_weight_bytes=100_000_000,
            how="python scripts/fetch_resources.py --only face",
        ),
        Item(
            key="hubert", kind=AUTO, title="hubert_base.pt（RVC 内容特征）",
            need_for="RVC 变声（说话与唱歌共用）",
            target="models/voice/hubert_base.pt",
            how="python scripts/fetch_resources.py --only voice",
        ),
        Item(
            key="rmvpe", kind=AUTO, title="rmvpe.pt（RVC 音高提取）",
            need_for="RVC 变声；唱歌用 rmvpe_sing 更准",
            target="models/voice/rmvpe.pt",
            how="python scripts/fetch_resources.py --only voice",
        ),
        Item(
            key="cosyvoice", kind=AUTO, title="CosyVoice2-0.5B（零样本 TTS）",
            need_for="AVATAR 的「它说话」；约 2GB",
            target="models/tts/CosyVoice2-0.5B",
            weight_exts=(".safetensors", ".pt", ".bin"), min_weight_bytes=500_000_000,
            how="python scripts/fetch_resources.py --only tts",
        ),
        Item(
            key="whisper", kind=AUTO, title="faster-whisper large-v3-turbo（ASR）",
            need_for="AVATAR 的「听见你说什么」；约 1.6GB",
            target="models/asr/large-v3-turbo",
            weight_exts=(".bin", ".safetensors", ".pt"), min_weight_bytes=400_000_000,
            how="python scripts/fetch_resources.py --only asr",
        ),

        # ===== LLM（二选一）=====
        Item(
            key="llm", kind=ENV, title="LLM 接入（云 API 或本地服务）",
            need_for="AVATAR 的「思考」。降级链已配好：百炼 → DeepSeek → 本地 LM Studio",
            how="本项目已接 LLM 多级降级链（libs/backends.py）：\n"
                "      · 云：configs/default.yaml 的 dialogue.llm_chain 里填 base_url + api_key\n"
                "      · 本地：LM Studio（默认 1234 端口）或 Ollama，作为最后一档兜底\n"
                "      * 本地 LM Studio 可用 LDT_LMSTUDIO_EXE 指定安装位置\n"
                "      * 注意：qwen3.5-9b 是推理模型，max_tokens 太小时 token 会全部耗在\n"
                "        reasoning 上导致回复为空——数字人场景要给到 1024 以上。",
            paths=[p for p in lmstudio_paths if p],
            links=["https://lmstudio.ai/"],
        ),

        # ===== 外部软件 / 设备 =====
        Item(
            key="obs", kind=ENV, title="OBS Studio（虚拟摄像头 + 推流）",
            need_for="MIRROR/AVATAR 的画面出口；pyvirtualcam 依赖 OBS 虚拟摄像头。"
                     "只想看效果的话不需要——浏览器打开 demo/vrm.html 就行",
            cmd="obs64",
            # 便携版可用 LDT_OBS_EXE 指定；标准安装位置从系统环境变量推导。
            paths=[p for p in obs_paths if p],
            how="装 OBS 并启动一次以注册虚拟摄像头设备。",
            links=["https://obsproject.com/"],
        ),
        Item(
            key="vcam", kind=ENV, title="OBS 虚拟摄像头（DirectShow 设备已注册）",
            need_for="pyvirtualcam 把画面送进 OBS。obs64.exe 在 ≠ 设备已注册——"
                     "虚拟摄像头是独立的 DirectShow filter，需要管理员权限装一次",
            reg=[("HKLM", r"SOFTWARE\Classes\CLSID\{27B05C2D-93DC-474A-A5DA-9BBA34CB2A9C}"),
                 ("HKLM", r"SOFTWARE\Classes\WOW6432Node\CLSID\{A3FCE0F5-3493-419F-958A-ABA1250EC20B}")],
            how="以管理员身份运行 OBS 自带的 virtualcam-install.bat：\n"
                "      <OBS-INSTALL>\\data\\obs-plugins\\win-dshow\\virtualcam-install.bat\n"
                "      然后在 OBS 里点「开始虚拟摄像机」。装之前 pyvirtualcam 打不开设备。",
        ),
        Item(
            key="vcable", kind=ENV, title="VB-Audio Cable（虚拟声卡）",
            need_for="把变声后的音频送进 OBS；缺了只能走物理扬声器（会自激）",
            paths=[p for p in vcable_paths if p],
            how="装 VB-Cable 后把 audio.output_device 改成对应设备名。"
                "没有专用虚拟声卡时可先使用系统已有的虚拟音频设备。",
            links=["https://vb-audio.com/Cable/"],
        ),

        # ===== Python 运行时（可 pip 安装）=====
        Item(key="torch", kind=AUTO, title="torch（CUDA 版）",
             need_for="所有 GPU 推理的基座", pip="torch", import_name="torch",
             how="pip install torch --index-url https://download.pytorch.org/whl/cu121"),
        Item(key="cv2", kind=AUTO, title="opencv-python（采集/图像处理）",
             need_for="摄像头采集、底图预处理、画面合成",
             pip="opencv-python", import_name="cv2", how="pip install opencv-python"),
        Item(key="ort_gpu", kind=AUTO, title="onnxruntime-gpu（换脸推理）",
             need_for="inswapper / buffalo_l 的 GPU 推理",
             pip="onnxruntime-gpu", import_name="onnxruntime", how="pip install onnxruntime-gpu"),
        Item(key="insightface", kind=AUTO, title="insightface（人脸检测对齐）",
             need_for="换脸与嘴部 ROI 的 106 点定位",
             pip="insightface", import_name="insightface", how="pip install insightface"),
        Item(key="sounddevice", kind=AUTO, title="sounddevice（音频 IO）",
             need_for="麦克风采集与虚拟声卡输出",
             pip="sounddevice", import_name="sounddevice", how="pip install sounddevice"),
        Item(key="fw", kind=AUTO, title="faster-whisper（ASR）",
             need_for="语音转文字", pip="faster-whisper", import_name="faster_whisper",
             how="pip install faster-whisper"),
        Item(key="pyvcam", kind=AUTO, title="pyvirtualcam（虚拟摄像头输出）",
             need_for="把画面送进 OBS", pip="pyvirtualcam", import_name="pyvirtualcam",
             how="pip install pyvirtualcam"),

        # ===== 需要确认的前提 =====
        Item(
            key="vram", kind=INFO, title="显存前提确认（8GB 还是 20GB？）",
            need_for="决定四套模型能否常驻；architecture-v2.md 按 20GB 写的结论",
            how="本机实测为 RTX 4070 Laptop 8GB。若确为 8GB，"
                "则「四套常驻」不成立，须退回模式互斥（MIRROR ↔ AVATAR 分时复用）",
        ),
        Item(
            key="goal", kind=INFO, title="链路推进顺序（已定）",
            need_for="决定先补哪批资源",
            how="已定：先 AVATAR（不需要摄像头/虚拟声卡，只要底图 + 10 秒参考音），"
                "再 MIRROR（换脸 + 变声），最后 SINGING（唱歌）。",
        ),
    ]


# ---------------------------------------------------------------- 输出
_KIND_LABEL = {
    AUTO: "可自动获取",
    MANUAL: "需要你提供",
    ENV: "需要你安装",
    INFO: "需要你确认",
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="check_assets", description="Digital Human 资源盘点")
    ap.add_argument("--only", choices=["all", "ready", "todo"], default="all")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    rows = []
    for it in build_items():
        ok, detail = it.state()
        rows.append({"key": it.key, "kind": it.kind, "title": it.title,
                     "ready": ok, "detail": detail, "need_for": it.need_for,
                     "how": it.how, "target": it.target})

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0 if all(r["ready"] for r in rows if r["kind"] != INFO) else 1

    total = len(rows)
    ready = sum(1 for r in rows if r["ready"] and r["kind"] != INFO)

    print("\nDigital Human 资源盘点   根目录: %s\n" % ROOT)
    print("就绪 %d / %d（不含待确认项）\n" % (ready, total))

    for kind in (MANUAL, ENV, INFO, AUTO):
        group = [r for r in rows if r["kind"] == kind]
        if args.only == "ready":
            group = [r for r in group if r["ready"]]
        elif args.only == "todo":
            group = [r for r in group if not r["ready"]]
        if not group:
            continue
        print("=" * 78)
        print("【%s】" % _KIND_LABEL[kind])
        print("=" * 78)
        for r in group:
            mark = "[x]" if r["ready"] else "[ ]"
            print("%s %s" % (mark, r["title"]))
            print("     状态  : %s" % r["detail"])
            print("     影响  : %s" % r["need_for"])
            # 已就绪就别再打印"怎么补"了——那句文案是按"还没做"写的
            # （例如虚拟摄像头那条写着"实测未注册，请管理员运行…"），
            # 装完之后继续显示会让人以为没生效、白重装一遍。
            if r["how"] and not r["ready"]:
                print("     怎么补: %s" % r["how"])
        print()

    blocking = [r for r in rows if not r["ready"] and r["kind"] != INFO]
    print("-" * 78)
    if blocking:
        print("还缺 %d 项。其中需要你本人提供/安装 %d 项："
              % (len(blocking), sum(1 for r in blocking if r["kind"] in (MANUAL, ENV))))
        for r in blocking:
            if r["kind"] in (MANUAL, ENV):
                print("   · %s" % r["title"])
    else:
        print("全部就绪。")
    return 0 if not blocking else 1


if __name__ == "__main__":
    raise SystemExit(main())

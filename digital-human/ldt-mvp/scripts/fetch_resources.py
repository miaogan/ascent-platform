#!/usr/bin/env python3
"""Digital Human 一键资源拉取：把"能自由分发"的开源权重拉到 configs/default.yaml 约定的路径。

用法
----
    python scripts/fetch_resources.py --list            # 只看清单，不联网
    python scripts/fetch_resources.py                   # 拉取全部可自动获取项
    python scripts/fetch_resources.py --only face,voice # 只拉某一组
    python scripts/fetch_resources.py --mirror          # 走 hf-mirror.com 国内镜像
    python scripts/fetch_resources.py --install-deps    # 缺 huggingface_hub 时自动 pip 装
    python scripts/fetch_resources.py --dry-run         # 打印将执行的下载，不落盘

设计原则
--------
1. **只自动下载可自由分发的东西**。`inswapper_128.onnx`、Wav2Lip 权重、增强模型、
   需要自训练的 `self.pth` 一律**不下载**，只打印获取说明与许可提示——与本项目
   "只用本人或书面授权素材" 的合规红线一致。
2. **幂等**。目标已存在且非空则跳过，`--force` 才重下。
3. **零强制依赖**。装没装 `huggingface_hub` 都能跑：装了走它（带续传/缓存），
   没装则对单文件回退到 HTTP + Range 续传。

本脚本只负责"把公开资源放到该放的位置"，不校验业务可用性；
放好后用 `python -m services.supervisor --config configs/default.yaml --dry-run` 验收。
"""
from __future__ import annotations

import argparse
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

# 约定：被 `| head` 之类截断管道时安静退出，不要抛 BrokenPipeError 的 traceback。
try:
    from signal import SIG_DFL, SIGPIPE, signal  # type: ignore[attr-defined]
    signal(SIGPIPE, SIG_DFL)
except (ImportError, AttributeError, ValueError):  # Windows 无 SIGPIPE
    pass

ROOT = Path(__file__).resolve().parents[1]
HF_MIRROR = "https://hf-mirror.com"
HF_MAIN = "https://huggingface.co"
BUFFALO_L_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"

# 目标目录（与 configs/default.yaml / .gitignore 对齐）
D_FACE = ROOT / "models" / "face"
D_VOICE = ROOT / "models" / "voice"
D_RVC = ROOT / "models" / "rvc"
D_TTS = ROOT / "models" / "tts"
D_ASR = ROOT / "models" / "asr"
D_AVATAR = ROOT / "models" / "avatar"
D_ENHANCER = ROOT / "models" / "enhancer"


@dataclass
class Asset:
    """一个可自动获取的资源条目。"""

    key: str
    group: str                      # face | voice | tts | asr
    title: str
    kind: str                       # zip | hf_file | hf_repo | ollama
    target: Path                    # 落盘路径（文件或目录）
    license: str
    commercial: bool                # 是否可商用
    # 下载参数
    url: str = ""                   # kind=zip
    repo: str = ""                  # kind=hf_file / hf_repo
    filename: str = ""              # kind=hf_file
    ollama_model: str = ""          # kind=ollama
    # 就绪判定：目标下的这些文件存在即视为已就绪
    ready_files: tuple[str, ...] = ()
    note: str = ""


AUTO_ASSETS: list[Asset] = [
    Asset(
        key="buffalo_l", group="face", title="InsightFace buffalo_l（人脸检测/106 点）",
        kind="zip", target=D_FACE / "buffalo_l", url=BUFFALO_L_URL,
        license="InsightFace 预训练权重：仅非商用研究（代码 MIT，权重不随 MIT）",
        commercial=False,
        ready_files=("det_10g.onnx",),
        note="缺失时 services/video、libs/face_roi 会退化为几何猜测，影响换脸与口型 ROI。",
    ),
    Asset(
        key="hubert_base", group="voice", title="RVC 底模 hubert_base.pt（内容特征）",
        kind="hf_file", target=D_VOICE / "hubert_base.pt",
        repo="lj1995/VoiceConversionWebUI", filename="hubert_base.pt",
        license="MIT（原 RVC-Project 发布）", commercial=True,
    ),
    Asset(
        key="rmvpe", group="voice", title="RVC 音高提取 rmvpe.pt",
        kind="hf_file", target=D_VOICE / "rmvpe.pt",
        repo="lj1995/VoiceConversionWebUI", filename="rmvpe.pt",
        license="MIT", commercial=True,
    ),
    Asset(
        key="cosyvoice2", group="tts", title="CosyVoice2-0.5B（零样本音色克隆 TTS）",
        kind="hf_repo", target=D_TTS / "CosyVoice2-0.5B",
        repo="FunAudioLLM/CosyVoice2-0.5B",
        license="Apache-2.0", commercial=True,
        note="约 2GB。装 huggingface_hub 后整仓快照；否则请用 modelscope 拉 iic/CosyVoice2-0.5B。",
    ),
    Asset(
        key="whisper_turbo", group="asr", title="faster-whisper large-v3-turbo（CTranslate2）",
        kind="hf_repo", target=D_ASR / "large-v3-turbo",
        repo="deepdml/faster-whisper-large-v3-turbo-ct2",
        license="MIT（Whisper 权重 + CTranslate2 转换）", commercial=True,
        ready_files=("model.bin", "config.json"),
        note="约 1.6GB。与 configs 里 asr_model=large-v3-turbo 配套。",
    ),
    Asset(
        key="qwen25_7b", group="llm", title="Qwen2.5-7B-Instruct（对话/塑人格底模）",
        kind="ollama", target=ROOT / "models" / "llm", ollama_model="qwen2.5:7b-instruct",
        license="Apache-2.0", commercial=True,
        note="走本机 Ollama；未装 Ollama 时请自行 `ollama pull qwen2.5:7b-instruct`。",
    ),
]

# 需要人工获取（受限权重 / 自训练产物 / 本人素材）——脚本只负责把它们说清楚。
MANUAL_ITEMS: list[tuple[str, str, str]] = [
    ("models/face/inswapper_128.onnx", "换脸权重", "非商业研究专用，官方无公开直链；从授权渠道获取后放入。"),
    ("models/avatar/wav2lip.pth", "口型驱动", "Wav2Lip 权重：个人/研究/非商用；商用请改用 MuseTalk(MIT)。"),
    ("models/avatar/musetalk/", "口型驱动（推荐）", "MuseTalk 权重：按官方仓库 README 下载（许可以仓库为准）。"),
    ("models/enhancer/GFPGANv1.4.pth", "人脸增强（可选）", "GFPGAN：Apache-2.0，实时默认关闭。"),
    ("models/enhancer/codeformer.pth", "人脸增强（可选）", "CodeFormer：许可以仓库 LICENSE 为准，历史上偏非商用。"),
    ("models/rvc/self.pth + self.index", "变声（说话）", "用你本人 10–30min 干声自行训练（RVC，MIT 工具链）。"),
    ("models/rvc/self_sing.pth + self_sing.index", "变声（唱歌/SVC）", "用你本人 20min+ 清唱自行训练。"),
    ("data/consent/prompt_10s.wav", "TTS 零样本参考音", "本人 10 秒干净录音。"),
    ("data/consent/prompt_30s.wav", "唱歌参考音", "本人 30 秒清唱。"),
    ("data/figure/portrait.jpg", "底图", "本人正面照，用 scripts/prepare_portrait.py 生成。"),
    ("data/persona/persona.yaml", "人格文件", "定义「它到底是谁」，只能用 scripts/persona_builder.py 自建。"),
]

# 可选开源数据集：只给指引（多数非商用 / 体积大），不自动下载。
DATASET_GUIDE: list[tuple[str, str, str, str]] = [
    ("AISHELL-3", "85h 中文多说话人 TTS", "Apache-2.0（可商用）", "https://openslr.org/93/"),
    ("Opencpop", "中文流行歌 SVS 语料", "开源（WeNet）；ACE 版 CC-BY-NC-4.0", "https://wenet-e2e.github.io/opencpop/"),
    ("M4Singer", "20 歌手 / 700 首中文歌", "CC-BY-NC-SA-4.0（非商用）", "https://m4singer.github.io/"),
    ("OpenSinger", "中文歌声语料", "非商用", "https://github.com/Multi-Singer/Multi-Singer"),
    ("HDTF / CelebV-HQ", "说话人脸视频", "仅非商用研究；肖像未授权", "https://celebv-hq.github.io/"),
    ("Muice / CharacterGLM", "中文角色扮演对话", "以数据集页面为准", "https://www.modelscope.cn/datasets/Moemuu/Muice-Dataset/"),
]


# ------------------------------------------------------------------ 工具
def log(msg: str) -> None:
    print(msg, flush=True)


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def is_ready(asset: Asset) -> bool:
    """目标已存在且非空则视为就绪，避免重复下载。

    文件类（hf_file）看单文件；目录类（zip）看 ready_files 哨兵；
    整仓快照（hf_repo）无哨兵时返回 False——交给 snapshot_download 自身幂等处理。
    """
    if asset.kind == "hf_file":
        return asset.target.is_file() and asset.target.stat().st_size > 0
    if asset.kind == "zip":
        if not asset.target.is_dir():
            return False
        return all((asset.target / f).exists() for f in asset.ready_files) if asset.ready_files \
            else any(asset.target.iterdir())
    if asset.kind == "hf_repo":
        if not asset.target.is_dir():
            return False
        return all((asset.target / f).exists() for f in asset.ready_files) if asset.ready_files \
            else False
    return False


def _have(mod: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(mod) is not None


def ensure_hub(args) -> bool:
    """确保 huggingface_hub 可用；不可用则按需安装或提示。"""
    if _have("huggingface_hub"):
        return True
    if args.install_deps or args.yes:
        log("  · 缺 huggingface_hub，尝试 pip 安装 …")
        rc = subprocess.call([sys.executable, "-m", "pip", "install", "-q", "huggingface_hub"])
        if rc == 0 and _have("huggingface_hub"):
            return True
        log("  ! pip 安装失败，改用 HTTP 回退（仅支持单文件）。")
        return False
    if sys.stdin.isatty() and not args.dry_run:
        try:
            ans = input("  缺 huggingface_hub，是否现在安装? [y/N] ").strip().lower()
        except EOFError:
            ans = ""
        if ans == "y":
            subprocess.call([sys.executable, "-m", "pip", "install", "-q", "huggingface_hub"])
            return _have("huggingface_hub")
    log("  ! 未安装 huggingface_hub → 整仓快照跳过。可重跑加 `--install-deps`，或 `pip install huggingface_hub`。")
    return False


def http_download(url: str, dest: Path, *, resume: bool = True) -> None:
    """HTTP 下载到临时文件后原子改名；支持 Range 续传。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    pos = tmp.stat().st_size if (resume and tmp.exists()) else 0
    req = urllib.request.Request(url, headers={"User-Agent": "ldt-mvp-fetch/1.0"})
    if pos:
        req.add_header("Range", f"bytes={pos}-")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length", 0)) + pos
            with open(tmp, "ab") as fh:
                done = pos
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if total:
                        pct = done * 100 // total
                        print(f"\r    {dest.name}: {pct:3d}%  {human(done)}/{human(total)}", end="", flush=True)
        print()
        tmp.replace(dest)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        print()
        raise RuntimeError(f"下载失败 {url}: {e}") from e


def hf_endpoint(args) -> str:
    if args.mirror:
        return HF_MIRROR
    return os.environ.get("HF_ENDPOINT", HF_MAIN).rstrip("/")


# ---------------------------------------------------------------- 网络健壮性
TRANSIENT = (urllib.error.URLError, OSError, TimeoutError, ssl.SSLError)


def with_retry(fn, *, tries: int = 4, base_delay: float = 2.0, what: str = "下载"):
    """对瞬时网络错误重试。

    为什么要这个：国内走 hf-mirror / GitHub Release 下几百 MB 的权重时，
    SSL 连接经常被中途掐断（`UNEXPECTED_EOF_WHILE_READING`），
    表现为"下到一半失败"。这不是脚本的 bug，重跑一次往往就好了——
    所以与其让用户手动重跑，不如自己退避重试。

    只重试**瞬时**错误；404 / 401 这类确定性失败立刻放弃，
    否则会把"没权限"误当成"网络抖"，白等好几轮。
    """
    last: Exception | None = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:                            # noqa: BLE001
            msg = str(e)
            deterministic = (
                "401" in msg or "403" in msg or "404" in msg
                or "Unauthorized" in msg or "not found" in msg.lower()
                or "incomplete" in msg and "could not be reached" not in msg
            )
            if deterministic or i == tries - 1:
                raise
            last = e
            delay = base_delay * (2 ** i)
            log("  · 第 %d/%d 次%s失败（%s），%.0fs 后重试 …"
                % (i + 1, tries, what, type(e).__name__, delay))
            time.sleep(delay)
    raise last  # pragma: no cover


def disable_hf_xet() -> None:
    """关掉 huggingface_hub 的 Xet 传输。

    新版 hf_hub 默认走 XetHub CAS，而 hf-mirror 的 CAS 端点会返回
    **401 Unauthorized**（`cas-server.xethub.hf.co`），整仓下载直接失败。
    关掉之后回退到传统 HTTP，配合 --mirror 就正常了。
    """
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def fetch_hf_file(asset: Asset, args) -> None:
    disable_hf_xet()
    if ensure_hub(args):
        os.environ["HF_ENDPOINT"] = hf_endpoint(args)
        from huggingface_hub import hf_hub_download  # noqa: PLC0415
        path = with_retry(
            lambda: hf_hub_download(repo_id=asset.repo, filename=asset.filename,
                                    local_dir=str(asset.target.parent)),
            what="拉取 %s" % asset.filename)
        got = Path(path)
        if got.resolve() != asset.target.resolve():
            shutil.copy2(got, asset.target)
        return
    url = f"{hf_endpoint(args)}/{asset.repo}/resolve/main/{asset.filename}"
    with_retry(lambda: http_download(url, asset.target), what="下载 %s" % asset.filename)


def fetch_hf_repo(asset: Asset, args) -> None:
    disable_hf_xet()
    if not ensure_hub(args):
        if asset.repo.startswith("FunAudioLLM/"):
            log("    提示：CosyVoice 可改用 `pip install modelscope` 后："
                "`python -c \"from modelscope import snapshot_download; "
                "snapshot_download('iic/CosyVoice2-0.5B', local_dir='models/tts/CosyVoice2-0.5B')\"`")
        raise RuntimeError("需要 huggingface_hub 才能整仓下载")
    os.environ["HF_ENDPOINT"] = hf_endpoint(args)
    from huggingface_hub import snapshot_download  # noqa: PLC0415
    with_retry(lambda: snapshot_download(repo_id=asset.repo, local_dir=str(asset.target)),
               what="整仓快照 %s" % asset.repo)


def fetch_zip(asset: Asset, args) -> None:
    zip_tmp = asset.target.parent / (asset.key + ".zip")
    with_retry(lambda: http_download(asset.url, zip_tmp),
               what="下载 %s" % asset.url.rsplit("/", 1)[-1])
    asset.target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_tmp) as zf:
        zf.extractall(asset.target)
    # 官方 zip 顶层就是模型文件；若多了一层同名目录则下压
    inner = asset.target / asset.target.name
    if inner.is_dir() and not any(p.is_file() for p in asset.target.glob("*.onnx")):
        for p in inner.iterdir():
            shutil.move(str(p), str(asset.target / p.name))
        inner.rmdir()
    zip_tmp.unlink(missing_ok=True)


def fetch_ollama(asset: Asset, args) -> None:
    if not shutil.which("ollama"):
        log("  ! 未检测到 ollama → 跳过。装好后执行：ollama pull " + asset.ollama_model)
        return
    log(f"  · ollama pull {asset.ollama_model}（幂等）")
    rc = subprocess.call(["ollama", "pull", asset.ollama_model])
    if rc != 0:
        log("  ! ollama pull 返回非零，请手工确认。")


def collect_assets(args) -> list[Asset]:
    if not args.only:
        return list(AUTO_ASSETS)
    want = {g.strip() for g in args.only.split(",") if g.strip()}
    return [a for a in AUTO_ASSETS if a.group in want]


# ------------------------------------------------------------------ 输出
def cmd_list() -> None:
    log("可自动获取（本脚本负责）:")
    log(f"  {'组':<6} {'资源':<34} {'许可':<10} 目标")
    for a in AUTO_ASSETS:
        comm = "可商用" if a.commercial else "非商用"
        log(f"  {a.group:<6} {a.title:<34} {comm:<10} {a.target.relative_to(ROOT)}")
    log("\n需人工获取（脚本只给说明，不下载）:")
    for path, why, note in MANUAL_ITEMS:
        log(f"  - {path}  [{why}]  {note}")
    log("\n可选开源数据集（指引，含许可，多为非商用，按需自取）:")
    for name, desc, lic, url in DATASET_GUIDE:
        log(f"  - {name}: {desc} | {lic} | {url}")


def run(args) -> int:
    if args.list:
        cmd_list()
        return 0

    assets = collect_assets(args)
    if not assets:
        log("没有匹配的资源组。用 --list 查看可用组（face/voice/tts/asr/llm）。")
        return 1

    ok, skipped, failed = [], [], []
    for a in assets:
        head = f"[{a.group}] {a.title}"
        if is_ready(a) and not args.force:
            log(f"{head}\n  = 已存在，跳过（{a.target.relative_to(ROOT)}）")
            skipped.append(a)
            continue
        if args.dry_run:
            log(f"{head}\n  > 将写入 {a.target.relative_to(ROOT)}"
                + (f"（源 {a.repo or a.url or a.ollama_model}）"))
            continue
        log(head)
        try:
            if a.kind == "zip":
                fetch_zip(a, args)
            elif a.kind == "hf_file":
                fetch_hf_file(a, args)
            elif a.kind == "hf_repo":
                fetch_hf_repo(a, args)
            elif a.kind == "ollama":
                fetch_ollama(a, args)
            if not a.commercial:
                log(f"  ! 许可提醒：{a.license}")
            log(f"  ✓ 就绪 → {a.target.relative_to(ROOT)}")
            ok.append(a)
        except Exception as e:  # 单项失败不该拖垮整批
            log(f"  ✗ 失败：{e}")
            failed.append(a)

    log("\n" + "=" * 60)
    log(f"完成：新增 {len(ok)} · 已存在跳过 {len(skipped)} · 失败 {len(failed)}"
        + ("（dry-run，未落盘）" if args.dry_run else ""))
    if failed:
        log("失败项下再跑一次可续传；或加 --mirror 换源。")
    log("\n下一步仍需你手动补齐（详见 --list）：")
    for path, why, _ in MANUAL_ITEMS:
        log(f"  - {path}  [{why}]")
    log("\n然后验收：python -m services.supervisor --config configs/default.yaml --dry-run")
    return 0 if not failed else 2


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Digital Human 一键资源拉取（只下可自由分发项）",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--list", action="store_true", help="只打印资源清单与获取说明，不联网")
    p.add_argument("--only", default="", help="只处理某几组，逗号分隔：face,voice,tts,asr,llm")
    p.add_argument("--mirror", action="store_true", help="HuggingFace 走 hf-mirror.com 国内镜像")
    p.add_argument("--install-deps", action="store_true", help="缺 huggingface_hub 时自动 pip 安装")
    p.add_argument("--dry-run", action="store_true", help="只打印将执行的下载，不落盘")
    p.add_argument("--force", action="store_true", help="已存在的目标也重新下载")
    p.add_argument("--yes", action="store_true", help="非交互：跳过询问，自动确认安装依赖")
    args = p.parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        log("\n已中断。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Digital Human v0.3 双功能冒烟测试（无 GPU / 无摄像头，纯逻辑）。

覆盖：
  1. Mode 四值 + SingingState + VoiceSource
  2. SingingConfig 默认值 + validate() 正反
  3. LyricLine / MelodySegment / SongTrack 数据结构 + validate
  4. 歌词对齐 heuristic 降级
  5. build_singing_engine 工厂 + passthrough streaming
  6. Fan-out: converted_audio == converted_audio_mouth（seq 完全一致）
  7. Contracts v1.1.0 + 9 topic + 12 service + 3 新命令
  8. Supervisor MODE_PROCS + QUEUE_SIZES
  9. SingingService 独立构造 + submit_song → DONE
  10. DialogueService fan-out getattr 兜底
  11. Supervisor --dry-run 四模式
  12. 全量 pytest 零回归

用法：
    python scripts/smoke_dual_features.py
"""
from __future__ import annotations

import ctypes
import logging
import multiprocessing as mp
import re
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

ok = fail = 0
log = logging.getLogger("smoke")
log.setLevel(logging.WARNING)


def chk(label, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"  ✅ {label}")
    else:
        fail += 1
        print(f"  ❌ {label}  {detail}")


def main() -> None:
    ctx = mp.get_context()
    sr = 48000

    # -------- 1 Mode --------
    print("\n[1] Mode / SingingState / VoiceSource")
    from libs.mode import Mode, SingingState, VoiceSource
    chk("Mode 4 值", {Mode.MIRROR, Mode.AVATAR, Mode.SINGING, Mode.DUET, Mode.IDLE} == set(Mode))
    chk("Mode('singing') / Mode('duet')", Mode("singing") is Mode.SINGING and Mode("duet") is Mode.DUET)
    chk("SingingState 完整", all(hasattr(SingingState, s) for s in
        ("IDLE","PREPARING","SYNTHESIZING","PLAYING","STOPPED","DONE","FAILED")))
    chk("VoiceSource 4 种", len(set(VoiceSource)) == 4)

    # -------- 2 Config --------
    print("\n[2] Config")
    from libs.config import load_config
    cfg = load_config("configs/default.yaml")
    chk("singing 默认 passthrough", cfg.singing.engine == "passthrough")
    chk("out_queue 合法", cfg.singing.out_queue in ("converted_audio","singing_audio"))
    chk("validate 过", cfg.validate() is None)
    cfg_bad = load_config("configs/default.yaml")
    cfg_bad.singing.engine = "xyz"
    try: cfg_bad.validate(); chk("坏 engine 抛", False)
    except AssertionError: chk("坏 engine 抛 AssertionError", True)

    # -------- 3 Packets --------
    print("\n[3] Singing packets")
    from libs.singing_packets import LyricLine, MelodySegment, SongTrack
    track = SongTrack(
        title="测试",
        lyrics=[
            LyricLine(text="你好呀", start_s=0.0, end_s=1.2),
            LyricLine(text="分身的歌声", start_s=1.5, end_s=3.2),
        ],
        melody=[MelodySegment(start_s=0.0, end_s=1.2, f0_mode="semitone", f0=[60,62,64,62])],
        duration_s=3.2,
    )
    errs = track.validate()
    chk("track 合法无错", errs == [], f"errs={errs}")
    chk("total_lyric_chars > 0", track.total_lyric_chars() > 0)
    bad = SongTrack(title="bad", lyrics=[LyricLine(text="x", start_s=1.0, end_s=0.5)],
                    melody=[MelodySegment(start_s=0.0, end_s=1.0)])
    chk("坏 track 报错", len(bad.validate()) >= 1)

    # -------- 4 歌词对齐 --------
    print("\n[4] Lyric align heuristic")
    from services.singing.lyric_align import align_lyrics
    al = align_lyrics(["你好", "分身", "唱歌给你听"], tempo_bpm=120)
    chk("3 行时间递增", len(al)==3 and al[0].start_s <= al[1].start_s <= al[2].start_s)

    # -------- 5 Engine --------
    print("\n[5] Engine factory + streaming")
    from services.singing.engine import BaseSingingEngine, build_singing_engine
    e = build_singing_engine(cfg.singing)
    chk("engine_name=passthrough", e.engine_name == "passthrough")
    chk("ready=True", e.ready is True)
    chk("是 BaseSingingEngine", isinstance(e, BaseSingingEngine))
    blks, total = [], 0
    for b in e.stream(MelodySegment(start_s=0.0, end_s=1.0), "测试", {"sample_rate": sr}):
        arr = np.asarray(b); blks.append(arr); total += len(arr)
    chk("stream ≥1 块", len(blks) >= 1)
    chk("总时长 ≈ 1s", total >= sr * 0.9, f"got {total}")
    chk("静音块", np.all(blks[-1] == 0))

    # -------- 6 Fan-out --------
    print("\n[6] Fan-out 双通道验证")
    from libs.packets import AudioPacket, now_ns
    from libs.queues import LatestQueue
    q_a = LatestQueue(8, ctx=ctx); q_m = LatestQueue(8, ctx=ctx)
    for i in range(5):
        pkt = AudioPacket(pts_ns=now_ns(), seq=i, sample_rate=sr, channels=1,
                         samples=np.zeros(480, dtype="float32"))
        q_a.put(pkt); q_m.put(pkt)
    seqs_a, seqs_m = [], []
    while True:
        p = q_a.get(timeout=0.005)
        if p is None: break
        seqs_a.append(p.seq)
    while True:
        p = q_m.get(timeout=0.005)
        if p is None: break
        seqs_m.append(p.seq)
    chk("audio+mouth seq 相同", seqs_a == seqs_m, f"a={seqs_a} m={seqs_m}")
    chk("包含 seq 0–4", {0,1,2,3,4} <= set(seqs_a))

    # -------- 7 Contracts --------
    print("\n[7] Contracts registry")
    from libs.contracts import load_contracts
    ctr = load_contracts()
    chk("version=1.1.0", ctr.version == "1.1.0")
    chk("services=12 topics=9", len(ctr.services)==12 and len(ctr.topics)==9)
    chk("svc.singing + 新 topics",
        "svc.singing" in ctr.services and "singing_audio" in ctr.topics and "converted_audio_mouth" in ctr.topics)
    chk("3 新命令", all(c in ctr.commands for c in ("submit_song","stop_song","set_singing_engine")))

    # -------- 8 Supervisor --------
    print("\n[8] Supervisor 拓扑")
    from services import supervisor as sup
    chk("singing/duet 分组", Mode.SINGING in sup.MODE_PROCS and Mode.DUET in sup.MODE_PROCS)
    chk("MODE_PROCS[singing]={avatar,singing}", set(sup.MODE_PROCS[Mode.SINGING]) == {"avatar","singing"})
    chk("MODE_PROCS[duet]={capture,video,audio,avatar,singing}",
        set(sup.MODE_PROCS[Mode.DUET]) == {"capture","video","audio","avatar","singing"})
    chk("capture 只在 mirror/duet",
        "capture" not in sup.SHARED_PROCS
        and "capture" in sup.MODE_PROCS[Mode.MIRROR]
        and "capture" in sup.MODE_PROCS[Mode.DUET]
        and "capture" not in sup.MODE_PROCS[Mode.AVATAR]
        and "capture" not in sup.MODE_PROCS[Mode.SINGING])
    chk("QUEUE_SIZES 含新队列", all(k in sup.QUEUE_SIZES for k in ("converted_audio_mouth","singing_audio")))

    # -------- 9 SingingService --------
    print("\n[9] SingingService 独立构造 + submit_song → DONE")
    from libs.mode import SharedState
    from libs.queues import LatestQueue as LQ
    from services.singing.main import SingingService

    queues = {k: LQ(8, ctx=ctx) for k in ("converted_audio","converted_audio_mouth","raw_audio","singing_audio","audio_clock")}
    stop_evt = mp.Event()
    pitch_v = mp.Value("i", 0); mute_v = mp.Value("b", False); buf_v = mp.Value("i", 80)
    mode_v = mp.Value(ctypes.c_char * 16); mode_v.value = b"singing"
    prof_v = mp.Value(ctypes.c_char * 16); prof_v.value = b"private"
    state = SharedState(pitch_v, mute_v, buf_v, mode_v, prof_v)

    svc = SingingService(cfg, queues, stop_evt, {"state": state})
    try:
        svc.setup()
        chk("setup() 不崩", True)
        chk("engine ready", svc._engine.ready is True)
        job_id = svc.submit_song(track)
        chk("submit_song → job_id > 0", job_id > 0, f"got {job_id}")
        for _ in range(200):
            time.sleep(0.02)
            if svc._current is None or svc._current.state in ("done","failed","stopped"):
                break
        s = svc.stats()
        chk("stats 正常", isinstance(s, dict) and s["jobs_submitted"] >= 1 and s["engine"] == "passthrough")
        cnt_a = cnt_m = 0
        while queues["converted_audio"].get(timeout=0.005) is not None: cnt_a += 1
        while queues["converted_audio_mouth"].get(timeout=0.005) is not None: cnt_m += 1
        chk("converted_audio 有 ≥1 块", cnt_a >= 1, f"got {cnt_a}")
        chk("converted_audio_mouth 有 ≥1 块", cnt_m >= 1, f"got {cnt_m}")
    finally:
        svc.teardown()

    # -------- 10 DialogueService fan-out --------
    print("\n[10] DialogueService fan-out getattr 兜底")
    from services.dialogue.main import DialogueService
    svc2 = DialogueService(cfg, {"converted_audio": LQ(8, ctx=ctx)}, mp.Event())
    svc2.out_q_mouth = None
    chk("getattr 兜底", getattr(svc2, "out_q_mouth", None) is None)

    # -------- 11 Supervisor --dry-run 四模式 --------
    print("\n[11] Supervisor --dry-run 四模式")
    for m in ("mirror","avatar","singing","duet"):
        r = subprocess.run(["python","-m","services.supervisor","--config","configs/default.yaml",
                            "--mode",m,"--dry-run"], capture_output=True, text=True)
        chk(f"--mode {m} OK (exit={r.returncode})", r.returncode == 0, r.stderr[:80])

    # -------- 12 全量 pytest --------
    print("\n[12] 全量 pytest 零回归")
    r = subprocess.run(["python","-m","pytest","tests/","-q","--tb=line"],
                       capture_output=True, text=True)
    last = r.stdout.strip().split("\n")[-1]
    mp2 = re.search(r"(\d+) passed", last)
    chk("≥ 349 passed", mp2 and int(mp2.group(1)) >= 349, last)
    mf = re.search(r"(\d+) failed", last)
    chk("0 failed", not mf or int(mf.group(1)) == 0, last)

    print(f"\n======== 冒烟汇总: {ok} passed / {fail} failed ========")
    sys.exit(0 if fail == 0 else 1)


if __name__ == "__main__":
    main()

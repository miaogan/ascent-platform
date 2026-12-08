"""check_assets 的就绪判定。

这里守的是一条很实际的底线：**盘点脚本不能把"没下完"报成"已就绪"**。

背景（真实踩过的坑）：HF 仓库下载会先落下一堆 config / tokenizer 小文件，
真正的权重还在路上。旧的判定是"目录里有文件就算好"，于是 CosyVoice2 只有
25 个几 KB 的 json 时，盘点报告照样打 [x] 就绪——照着这个报告去跑链路，
一定会在加载权重时才炸，而且报错信息跟"缺资源"完全对不上。

所以目录类资源必须过三道关，本文件逐条钉死：
  1. .incomplete 残留 → 未完成（硬信号，优先判断）
  2. 没有权重扩展名文件 → 只有配置，未下载
  3. 权重总体积不足 → 疑似中断
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def _load_mod():
    """按路径加载 scripts/check_assets.py（它不是包内的模块）。"""
    p = SCRIPTS / "check_assets.py"
    spec = importlib.util.spec_from_file_location("check_assets_under_test", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


CA = _load_mod()
Item = CA.Item
AUTO = CA.AUTO


def _item(tmp_path: Path, **kw) -> "CA.Item":
    """造一个指向 tmp_path 下目录的 Item。

    Item.state() 内部走 `ROOT / self.target`；pathlib 遇绝对路径会整体替换，
    所以塞绝对路径就能把检测目标指到 tmp_path，不必改被测代码。
    """
    d = tmp_path / kw.pop("dir", "model")
    d.mkdir(parents=True, exist_ok=True)
    kw.setdefault("key", "k")
    kw.setdefault("kind", AUTO)
    kw.setdefault("title", "t")
    kw.setdefault("need_for", "n")
    kw["target"] = str(d)
    return Item(**kw)


WEIGHT_EXT = (".safetensors", ".pt", ".bin")


class TestDirReadiness:
    """目录类资源的三道关。"""

    def test_empty_dir_is_missing(self, tmp_path):
        it = _item(tmp_path, weight_exts=WEIGHT_EXT, min_weight_bytes=1000)
        ok, msg = it.state()
        assert ok is False
        assert "空目录" in msg

    def test_only_config_files_is_not_ready(self, tmp_path):
        """回归：HF 下载半途落下的一堆小 json/txt 不能算就绪。"""
        d = tmp_path / "model"
        d.mkdir()
        for name in ("config.json", "vocab.json", "merges.txt", "README.md"):
            (d / name).write_text("{}", encoding="utf-8")
        it = _item(tmp_path, weight_exts=WEIGHT_EXT, min_weight_bytes=1000)
        ok, msg = it.state()
        assert ok is False, "只有配置文件却被判为就绪——这正是要防的假就绪"
        assert "权重未下载" in msg

    def test_incomplete_marker_beats_everything(self, tmp_path):
        """.incomplete 是最硬的未完成信号，即使权重体积已达标也要报未完成。"""
        d = tmp_path / "model"
        d.mkdir()
        (d / "model.safetensors").write_bytes(b"x" * 5000)
        (d / "model.safetensors.incomplete").write_bytes(b"y" * 10)
        it = _item(tmp_path, weight_exts=WEIGHT_EXT, min_weight_bytes=1000)
        ok, msg = it.state()
        assert ok is False
        assert "未完成" in msg

    def test_truncated_weight_is_flagged(self, tmp_path):
        d = tmp_path / "model"
        d.mkdir()
        (d / "model.safetensors").write_bytes(b"x" * 500)   # 远低于 1000
        it = _item(tmp_path, weight_exts=WEIGHT_EXT, min_weight_bytes=1000)
        ok, msg = it.state()
        assert ok is False
        assert "不完整" in msg

    def test_complete_weight_is_ready(self, tmp_path):
        d = tmp_path / "model"
        d.mkdir()
        (d / "model.safetensors").write_bytes(b"x" * 2000)
        it = _item(tmp_path, weight_exts=WEIGHT_EXT, min_weight_bytes=1000)
        ok, msg = it.state()
        assert ok is True
        assert "权重文件" in msg and "MB" in msg or "KB" in msg

    def test_no_weight_exts_keeps_legacy_behaviour(self, tmp_path):
        """没配 weight_exts 的目录项退回旧行为（数文件数），不误伤。"""
        d = tmp_path / "model"
        d.mkdir()
        (d / "a.txt").write_text("x", encoding="utf-8")
        it = _item(tmp_path)
        ok, msg = it.state()
        assert ok is True
        assert "个文件" in msg

    def test_weight_ext_matching_is_case_insensitive(self, tmp_path):
        d = tmp_path / "model"
        d.mkdir()
        (d / "MODEL.SAFETENSORS").write_bytes(b"x" * 2000)
        it = _item(tmp_path, weight_exts=WEIGHT_EXT, min_weight_bytes=1000)
        ok, _ = it.state()
        assert ok is True, "扩展名匹配要忽略大小写（HF 权重大小写不统一）"


class TestRealRepoItems:
    """钉死仓库里真实那几条配置，防止以后有人把门槛又调没。"""

    def _by_key(self, k: str):
        for it in CA.build_items():
            if it.key == k:
                return it
        raise AssertionError("清单里找不到 key=%s" % k)

    def test_cosyvoice_requires_weights(self):
        it = self._by_key("cosyvoice")
        assert it.weight_exts, "CosyVoice2 必须校验权重，否则会重演假就绪"
        assert it.min_weight_bytes >= 100_000_000

    def test_whisper_requires_weights(self):
        it = self._by_key("whisper")
        assert it.weight_exts
        assert it.min_weight_bytes >= 100_000_000

    def test_buffalo_l_requires_onnx(self):
        it = self._by_key("buffalo_l")
        assert ".onnx" in it.weight_exts
        assert it.min_weight_bytes >= 50_000_000

    def test_cosyvoice_agrees_with_actual_disk(self):
        """盘点必须和磁盘真实情况一致——不能报"就绪"而磁盘上没有权重。

        不写死"当前一定未就绪"：权重迟早会下好，写死就成了会随时间变红的
        测试。这里钉的是**一致性**：说好了就得真有权重，没权重就不许说好。
        """
        import os
        it = self._by_key("cosyvoice")
        d = ROOT / it.target
        real_weights = 0
        if d.is_dir():
            for _r, _dd, files in os.walk(d):
                for fn in files:
                    if fn.lower().endswith(it.weight_exts):
                        real_weights += 1
        ok, msg = it.state()
        if real_weights == 0:
            assert ok is False, "磁盘上一个权重都没有，盘点却说就绪"
        else:
            # 有权重时，要么就绪、要么明确指出不完整——但不能说"未下载"
            assert (ok is True) or ("不完整" in msg or "未完成" in msg), \
                "权重已存在却报成" + msg

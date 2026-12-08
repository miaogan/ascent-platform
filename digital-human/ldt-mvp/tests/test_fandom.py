"""libs/fandom.py 的单测：B站大航海式观众等级体系。

覆盖：建档/昵称、身份设置、权重排序（总督>提督>舰长>高牌>关注>路人）、
亲密度累计与单日上限、粉丝牌自动升级、持久化重开。
"""
from __future__ import annotations

import pytest

from libs.fandom import (
    DAILY_GAIN_CAP,
    GAIN_DANMAKU,
    GUARD_JIANZHANG,
    GUARD_TIDU,
    GUARD_ZONGDU,
    MEDAL_PER_LEVEL,
    FandomStore,
)


@pytest.fixture()
def store():
    s = FandomStore(":memory:")
    yield s
    s.close()


class TestEnsureUser:
    def test_new_user_defaults_to_stranger(self, store):
        p = store.ensure_user("u1")
        assert p.followed is False and p.medal_level == 0 and p.guard == 0
        assert p.title == "路人" and p.weight == pytest.approx(1.0)

    def test_auto_nickname_when_empty(self, store):
        p = store.ensure_user("abcdef123456")
        assert p.nickname.startswith("观众")

    def test_nickname_refresh(self, store):
        store.ensure_user("u1", "小明")
        p = store.ensure_user("u1", "大明")
        assert p.nickname == "大明"

    def test_unknown_user_get_raises(self, store):
        with pytest.raises(KeyError):
            store.get("nobody")


class TestSetStatus:
    def test_follow(self, store):
        p = store.set_status("u1", followed=True)
        assert p.followed and p.title == "已关注"

    def test_guard_titles(self, store):
        assert store.set_status("a", guard=GUARD_JIANZHANG).title == "舰长"
        assert store.set_status("b", guard=GUARD_TIDU).title == "提督"
        assert store.set_status("c", guard=GUARD_ZONGDU).title == "总督"

    def test_medal_clamped_to_max(self, store):
        p = store.set_status("u1", medal_level=99)
        assert p.medal_level == 30

    def test_invalid_guard_falls_back_to_none(self, store):
        p = store.set_status("u1", guard=7)
        assert p.guard == 0

    def test_partial_update_keeps_other_fields(self, store):
        store.set_status("u1", followed=True, guard=GUARD_JIANZHANG)
        p = store.set_status("u1", medal_level=5)
        assert p.followed and p.guard == GUARD_JIANZHANG and p.medal_level == 5


class TestWeightOrdering:
    """权重排序必须满足：总督>提督>舰长>高等级粉丝牌>关注>路人（B站语义）。"""

    def test_full_ordering(self, store):
        stranger = store.ensure_user("s")
        follower = store.set_status("f", followed=True)
        medal20 = store.set_status("m", followed=True, medal_level=20)
        jianzhang = store.set_status("j", guard=GUARD_JIANZHANG)
        tidu = store.set_status("t", guard=GUARD_TIDU)
        zongdu = store.set_status("z", guard=GUARD_ZONGDU)
        weights = [stranger.weight, follower.weight, medal20.weight,
                   jianzhang.weight, tidu.weight, zongdu.weight]
        assert weights == sorted(weights)

    def test_medal_weight_below_jianzhang_even_at_max(self, store):
        medal30 = store.set_status("m", followed=True, medal_level=30)
        jianzhang = store.set_status("j", guard=GUARD_JIANZHANG)
        assert medal30.weight < jianzhang.weight


class TestIntimacy:
    def test_danmaku_gains_intimacy_and_counts(self, store):
        for _ in range(5):
            p = store.add_intimacy("u1", GAIN_DANMAKU)
        assert p.intimacy == 5 * GAIN_DANMAKU and p.danmaku_count == 5

    def test_medal_auto_upgrade(self, store):
        # MEDAL_PER_LEVEL*3 = 300 会被单日上限 200 截断 → 200 // 100 = 2 级
        p = store.add_intimacy("u1", MEDAL_PER_LEVEL * 3)
        assert p.intimacy == DAILY_GAIN_CAP and p.medal_level == 2

    def test_medal_exact_threshold(self, store):
        p = store.add_intimacy("u1", MEDAL_PER_LEVEL * 2)
        assert p.medal_level == 2

    def test_daily_cap(self, store):
        p = store.add_intimacy("u1", DAILY_GAIN_CAP + 500)
        assert p.intimacy == DAILY_GAIN_CAP

    def test_picked_counts_separately(self, store):
        store.add_intimacy("u1", GAIN_DANMAKU)
        p = store.add_intimacy("u1", 10, kind="picked")
        assert p.danmaku_count == 1 and p.picked_count == 1

    def test_medal_never_downgrades(self, store):
        store.set_status("u1", medal_level=10)
        p = store.add_intimacy("u1", GAIN_DANMAKU)
        assert p.medal_level == 10


class TestPersistence:
    def test_reopen_keeps_data(self, tmp_path):
        db = tmp_path / "f.db"
        s1 = FandomStore(db)
        s1.set_status("u1", followed=True, guard=GUARD_TIDU)
        s1.add_intimacy("u1", 50)
        s1.close()
        s2 = FandomStore(db)
        p = s2.get("u1")
        assert p.followed and p.guard == GUARD_TIDU and p.intimacy == 50
        s2.close()

    def test_top_fans_order(self, store):
        store.add_intimacy("a", 10)
        store.add_intimacy("b", 30)
        store.add_intimacy("c", 20)
        top = store.top_fans(3)
        assert [p.user_id for p in top] == ["b", "c", "a"]

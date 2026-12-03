"""账号与角色体系（v2.0）。

定位
----
v1.5 铺了「来源归属」（每条记忆挂 account_id）；v2.0 在其上加**角色**——
同一个 account_id 现在带一个 role，决定它能碰哪些端点、能看到哪些记忆。

三级角色（权限矩阵见 docs/architecture-and-roadmap-v2.md §4.1）：
  - guest  访客：只读体验（看渲染/听声音/发弹幕），不耗算力、不碰系统
  - user   用户：+ 算力功能（/chat /tts /sing /emotion）+ 自己的记忆
  - admin  管理员：+ 系统（persona/ascend/房管/流水线/用户管理/全部记忆）

设计取舍
--------
- **账号库与记忆库分离**：账号是「身份」不是「记忆」，独立 ``accounts.db``，
  不往 memory.db 里塞。这样记忆库的可清理/可归档语义不被身份数据污染。
- **单机默认 admin**：不带令牌且来自回环时回落 ``(local, admin)``，
  本机现有全部功能零影响——这是「单机无感」的延续（v1.5 是 local，v2.0 给 local
  配上 admin，因为本机就是 owner）。非回环来源不再享受这条兜底（见 services/api）。
- **密码与会话都落库**：口令用 ``scrypt`` 加盐哈希（stdlib，不引依赖）；会话表存
  ``token_hash``，带 ``expires_ms`` / ``revoked_ms``。重启不掉登录，登出可精确吊销。
  早期版本把 ``token -> account`` 放在进程内存，重启即失效且无法吊销——B 场景
  （局域网多端）必须落库。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from pathlib import Path

# 角色三态。顺序即权限高低：guest < user < admin。
ROLE_GUEST = "guest"
ROLE_USER = "user"
ROLE_ADMIN = "admin"
ROLES = (ROLE_GUEST, ROLE_USER, ROLE_ADMIN)
_ROLE_RANK = {ROLE_GUEST: 0, ROLE_USER: 1, ROLE_ADMIN: 2}

# 单机本地账户（与 libs/memory.LOCAL_ACCOUNT 同源，避免循环 import 这里自定义）
LOCAL_ACCOUNT = "local"

DEFAULT_DB = Path(__file__).resolve().parents[1] / "data" / "accounts" / "accounts.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    account_id   TEXT PRIMARY KEY,
    role         TEXT NOT NULL DEFAULT 'guest',   -- guest | user | admin
    label        TEXT NOT NULL DEFAULT '',
    created_ms   INTEGER NOT NULL,
    pass_hash    TEXT NOT NULL DEFAULT '',        -- scrypt$...；空 = 无口令、不可登录
    disabled_ms  INTEGER NOT NULL DEFAULT 0       -- 非 0 = 已注销/停用
);
CREATE TABLE IF NOT EXISTS session (
    token_hash   TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL,
    issued_ms    INTEGER NOT NULL,
    expires_ms   INTEGER NOT NULL,
    revoked_ms   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_session_account ON session(account_id);
"""

# 旧库迁移：v2.0 之前只有 4 列。按需 ALTER，不重建表。
_MIGRATIONS = {
    "pass_hash": "TEXT NOT NULL DEFAULT ''",
    "disabled_ms": "INTEGER NOT NULL DEFAULT 0",
}

# scrypt 参数：约 50ms/次（本机实测），登录场景足够，且不需要额外依赖。
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P, _SCRYPT_DKLEN = 2 ** 14, 8, 1, 32

DEFAULT_SESSION_TTL_MS = 7 * 24 * 3600 * 1000


def hash_password(password: str) -> str:
    """口令 → ``scrypt$N$r$p$salt_hex$hash_hex``（每次新盐）。"""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N,
                        r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_DKLEN)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验口令；格式坏掉一律 False（不抛错，避免把异常暴露成 500）。"""
    try:
        algo, n, r, p, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        expected = bytes.fromhex(hash_hex)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex),
                            n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def normalize_role(role: str) -> str:
    """归一化角色串；非法值抛 ValueError（调用方转 400）。"""
    r = (role or "").strip().lower()
    if r not in _ROLE_RANK:
        raise ValueError(f"非法角色 {role!r}：只能是 guest/user/admin")
    return r


def role_at_least(role: str, min_role: str) -> bool:
    """role 是否达到 min_role 门槛（guest<user<admin）。"""
    return _ROLE_RANK.get(role, -1) >= _ROLE_RANK.get(min_role, 99)


class AccountStore:
    """账号注册表（SQLite）。单进程使用；与记忆库分离。"""

    def __init__(self, path: str | Path = DEFAULT_DB, *, clock=time.time) -> None:
        self._clock = clock
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self._path, check_same_thread=False, timeout=5.0)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(_SCHEMA)
            self._migrate()
            self._db.execute("PRAGMA busy_timeout=5000")
            self._ensure_local_admin()
            self._db.commit()

    @property
    def path(self) -> str:
        return self._path

    def _migrate(self) -> None:
        """老库补列（v2.0 前只有 account_id/role/label/created_ms）。"""
        cols = {r["name"] for r in self._db.execute("PRAGMA table_info(account)")}
        for name, decl in _MIGRATIONS.items():
            if name not in cols:
                self._db.execute(f"ALTER TABLE account ADD COLUMN {name} {decl}")

    def close(self) -> None:
        with self._lock:
            self._db.commit()
            self._db.close()

    def __enter__(self) -> AccountStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ 内部
    def _ensure_local_admin(self) -> None:
        """本机账户 local 必须存在且为 admin——它是单机 owner 的兜底身份。"""
        now = int(self._clock() * 1000)
        self._db.execute(
            "INSERT OR IGNORE INTO account(account_id, role, label, created_ms)"
            " VALUES (?, 'admin', '本机', ?)", (LOCAL_ACCOUNT, now))
        # 若已存在但角色被改低，强制拉回 admin：本机不能被降权，否则把自己锁门外
        self._db.execute(
            "UPDATE account SET role='admin' WHERE account_id=?", (LOCAL_ACCOUNT,))

    # ------------------------------------------------------------ 写入
    def create(self, account_id: str, *, role: str = ROLE_GUEST,
               label: str = "", password: str | None = None) -> dict:
        """注册一个账号。已存在则返回现状（幂等，不报错）。

        ``password`` 为空 = 无口令账号（只能由发令牌的方式使用，不能登录）。
        """
        account_id = (account_id or "").strip()
        if not account_id:
            raise ValueError("account_id 不能为空")
        role = normalize_role(role)
        now = int(self._clock() * 1000)
        pass_hash = hash_password(password) if password else ""
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO account"
                "(account_id, role, label, created_ms, pass_hash)"
                " VALUES (?,?,?,?,?)",
                (account_id, role, (label or "").strip(), now, pass_hash))
            self._db.commit()
        return self.get(account_id)

    def set_password(self, account_id: str, password: str) -> None:
        """设/改口令。账号不存在抛 KeyError。"""
        if not password:
            raise ValueError("口令不能为空")
        pass_hash = hash_password(password)
        with self._lock:
            row = self._db.execute(
                "SELECT account_id FROM account WHERE account_id=?",
                (account_id,)).fetchone()
            if row is None:
                raise KeyError(f"账号不存在：{account_id!r}")
            self._db.execute(
                "UPDATE account SET pass_hash=? WHERE account_id=?",
                (pass_hash, account_id))
            self._db.commit()

    def check_password(self, account_id: str, password: str) -> bool:
        """校验口令。无口令账号 / 已停用 / 不存在一律 False。"""
        if not password:
            return False
        with self._lock:
            row = self._db.execute(
                "SELECT pass_hash, disabled_ms FROM account WHERE account_id=?",
                (account_id,)).fetchone()
        if row is None or row["disabled_ms"] or not row["pass_hash"]:
            return False
        return verify_password(password, row["pass_hash"])

    def has_password(self, account_id: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT pass_hash FROM account WHERE account_id=?",
                (account_id,)).fetchone()
        return bool(row and row["pass_hash"])

    def ensure_admin(self, password: str) -> dict:
        """保证 ``admin`` 存在且是管理员并带口令；不存在才建（不覆盖既有口令）。"""
        if self.get("admin") is None:
            self.create("admin", role=ROLE_ADMIN, label="管理员", password=password)
        else:
            self.set_role("admin", ROLE_ADMIN)
            if password and not self.has_password("admin"):
                self.set_password("admin", password)
        return self.get("admin")

    def has_admin_with_password(self) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) FROM account WHERE role='admin'"
                " AND pass_hash<>'' AND disabled_ms=0").fetchone()
        return int(row[0]) > 0

    # ------------------------------------------------------------ 会话（落库）
    def open_session(self, account_id: str,
                     ttl_ms: int = DEFAULT_SESSION_TTL_MS) -> str:
        """发一枚会话令牌；库里只存 sha256(令牌)，明文只返回给调用方。"""
        token = secrets.token_urlsafe(32)
        now = int(self._clock() * 1000)
        with self._lock:
            self._purge_sessions(now)
            self._db.execute(
                "INSERT INTO session(token_hash, account_id, issued_ms, expires_ms)"
                " VALUES (?,?,?,?)",
                (_token_hash(token), account_id, now, now + int(ttl_ms)))
            self._db.commit()
        return token

    def resolve_session(self, token: str) -> str | None:
        """令牌 → account_id；过期/已吊销/账号停用一律 None。"""
        if not token:
            return None
        now = int(self._clock() * 1000)
        with self._lock:
            row = self._db.execute(
                "SELECT s.account_id, s.expires_ms, s.revoked_ms, a.disabled_ms"
                " FROM session s LEFT JOIN account a ON a.account_id=s.account_id"
                " WHERE s.token_hash=?", (_token_hash(token),)).fetchone()
        if row is None or row["revoked_ms"] or row["disabled_ms"]:
            return None
        if int(row["expires_ms"]) <= now:
            return None
        return row["account_id"]

    def revoke_session(self, token: str) -> bool:
        """登出：吊销单枚令牌。重复调用返回 False（幂等）。"""
        if not token:
            return False
        now = int(self._clock() * 1000)
        with self._lock:
            cur = self._db.execute(
                "UPDATE session SET revoked_ms=? WHERE token_hash=?"
                " AND revoked_ms=0", (now, _token_hash(token)))
            self._db.commit()
        return cur.rowcount > 0

    def revoke_all_sessions(self, account_id: str) -> int:
        """吊销某账号全部会话（改密/踢下线）。"""
        now = int(self._clock() * 1000)
        with self._lock:
            cur = self._db.execute(
                "UPDATE session SET revoked_ms=? WHERE account_id=? AND revoked_ms=0",
                (now, account_id))
            self._db.commit()
        return int(cur.rowcount)

    def _purge_sessions(self, now_ms: int) -> None:
        """清掉已过期/已吊销超过一天的行，避免会话表无界增长。"""
        self._db.execute(
            "DELETE FROM session WHERE expires_ms<?"
            " OR (revoked_ms>0 AND revoked_ms<?)",
            (now_ms - 24 * 3600 * 1000, now_ms - 24 * 3600 * 1000))

    def session_count(self) -> int:
        with self._lock:
            return int(self._db.execute(
                "SELECT COUNT(*) FROM session WHERE revoked_ms=0").fetchone()[0])

    def set_role(self, account_id: str, role: str) -> dict:
        """改角色。local 不允许降权（防自锁）。账号不存在抛 KeyError。"""
        role = normalize_role(role)
        with self._lock:
            row = self._db.execute(
                "SELECT account_id FROM account WHERE account_id=?",
                (account_id,)).fetchone()
            if row is None:
                raise KeyError(f"账号不存在：{account_id!r}")
            if account_id == LOCAL_ACCOUNT and role != ROLE_ADMIN:
                raise ValueError("本机账户 local 不能降权（会把自己锁在门外）")
            self._db.execute(
                "UPDATE account SET role=? WHERE account_id=?", (role, account_id))
            self._db.commit()
        return self.get(account_id)

    # ------------------------------------------------------------ 查询
    def get(self, account_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT account_id, role, label, created_ms FROM account"
                " WHERE account_id=?", (account_id,)).fetchone()
        return dict(row) if row is not None else None

    def get_role(self, account_id: str) -> str:
        """取角色；账号不存在按 guest（最低权限，安全兜底）。"""
        row = self.get(account_id)
        return row["role"] if row is not None else ROLE_GUEST

    def list_accounts(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT account_id, role, label, created_ms FROM account"
                " ORDER BY created_ms").fetchall()
        return [dict(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM account").fetchone()[0])

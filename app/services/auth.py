from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


COOKIE_NAME = "anime_session"
ROLE_LEVELS = {
    "guest": {0},
    "user": {0, 1},
    "admin": {0, 1, 2},
}
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")

AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_account (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    username             TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash        TEXT NOT NULL,
    role                 TEXT NOT NULL DEFAULT 'user'
        CHECK (role IN ('user', 'admin')),
    active               INTEGER NOT NULL DEFAULT 1
        CHECK (active IN (0, 1)),
    must_change_password INTEGER NOT NULL DEFAULT 0
        CHECK (must_change_password IN (0, 1)),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    last_login_at        TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_user_account_role_status
ON user_account(role, active, id DESC);

CREATE TABLE IF NOT EXISTS user_session (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    token_hash   TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL DEFAULT '',
    client_ip    TEXT NOT NULL DEFAULT '',
    user_agent   TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_user_session_expiry
ON user_session(expires_at);

CREATE TABLE IF NOT EXISTS user_favorite (
    user_id    INTEGER NOT NULL,
    series_id  TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, series_id)
);

CREATE INDEX IF NOT EXISTS idx_user_favorite_created
ON user_favorite(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS admin_audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    operator_id   INTEGER NOT NULL,
    operator_name TEXT NOT NULL,
    action        TEXT NOT NULL,
    target_type   TEXT NOT NULL,
    target_id     INTEGER NOT NULL,
    detail_json   TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_admin_audit_created
ON admin_audit_log(created_at DESC, id DESC);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hash_password(password: str) -> str:
    salt = os.urandom(16)
    if hasattr(hashlib, "scrypt"):
        digest = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=2**14,
            r=8,
            p=1,
            dklen=32,
        )
        algorithm = "scrypt"
    else:
        iterations = 260_000
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            salt,
            iterations,
            dklen=32,
        )
        algorithm = f"pbkdf2_sha256:{iterations}"
    return "{}${}${}".format(
        algorithm,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def _verify_password(password: str, encoded: str) -> bool:
    try:
        parts = encoded.split("$")
        if len(parts) != 3:
            return False
        algorithm, salt_text, digest_text = parts
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
        if algorithm == "scrypt":
            actual = hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=2**14,
                r=8,
                p=1,
                dklen=len(expected),
            )
        elif algorithm.startswith("pbkdf2_sha256:"):
            _, iterations_text = algorithm.split(":", 1)
            actual = hashlib.pbkdf2_hmac(
                "sha256",
                password.encode("utf-8"),
                salt,
                int(iterations_text),
                dklen=len(expected),
            )
        else:
            return False
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def levels_for_role(role: Optional[str]) -> set[int]:
    return set(ROLE_LEVELS.get(role or "guest", {0}))


class AuthError(RuntimeError):
    pass


class AuthService:
    def __init__(self, database_path: Path, session_days: int = 7):
        self.database_path = database_path
        self.session_ttl = timedelta(days=max(1, session_days))
        self._login_failures: Dict[str, List[float]] = {}

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.database_path), timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(AUTH_SCHEMA)
            now = _now()
            connection.execute(
                "DELETE FROM user_session WHERE expires_at <= ?",
                (now,),
            )
            admin = connection.execute(
                "SELECT id FROM user_account WHERE username = 'admin'"
            ).fetchone()
            if admin is None:
                connection.execute(
                    """
                    INSERT INTO user_account (
                        username, password_hash, role, active,
                        must_change_password, created_at, updated_at
                    ) VALUES ('admin', ?, 'admin', 1, 1, ?, ?)
                    """,
                    (_hash_password("123456"), now, now),
                )
                admin = connection.execute(
                    "SELECT id FROM user_account WHERE username = 'admin'"
                ).fetchone()
            admin_id = int(admin["id"])
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "catalog_favorites" in tables:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO user_favorite (
                        user_id, series_id, created_at
                    )
                    SELECT ?, series_id, created_at
                    FROM catalog_favorites
                    """,
                    (admin_id,),
                )

    @staticmethod
    def _public_user(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": int(row["id"]),
            "username": str(row["username"]),
            "role": str(row["role"]),
            "active": bool(row["active"]),
            "must_change_password": bool(row["must_change_password"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "last_login_at": str(row["last_login_at"]),
        }

    def authenticate(
        self,
        username: str,
        password: str,
        *,
        client_ip: str = "",
        user_agent: str = "",
    ) -> Tuple[str, Dict[str, Any]]:
        key = f"{client_ip}|{username.casefold()}"
        now_monotonic = time.monotonic()
        failures = [
            value
            for value in self._login_failures.get(key, [])
            if now_monotonic - value < 300
        ]
        if len(failures) >= 5:
            raise AuthError("登录失败次数过多，请 5 分钟后重试")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM user_account WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()
            if (
                row is None
                or not bool(row["active"])
                or not _verify_password(password, str(row["password_hash"]))
            ):
                failures.append(now_monotonic)
                self._login_failures[key] = failures
                raise AuthError("用户名或密码错误")
            self._login_failures.pop(key, None)
            token = secrets.token_urlsafe(32)
            now = datetime.now(timezone.utc)
            connection.execute(
                """
                INSERT INTO user_session (
                    user_id, token_hash, created_at, expires_at,
                    last_seen_at, client_ip, user_agent
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(row["id"]),
                    _token_hash(token),
                    now.isoformat(timespec="seconds"),
                    (now + self.session_ttl).isoformat(timespec="seconds"),
                    now.isoformat(timespec="seconds"),
                    client_ip[:200],
                    user_agent[:500],
                ),
            )
            connection.execute(
                "UPDATE user_account SET last_login_at = ?, updated_at = ? WHERE id = ?",
                (
                    now.isoformat(timespec="seconds"),
                    now.isoformat(timespec="seconds"),
                    int(row["id"]),
                ),
            )
            user = self._public_user(row)
            user["last_login_at"] = now.isoformat(timespec="seconds")
            return token, user

    def user_from_token(self, token: Optional[str]) -> Optional[Dict[str, Any]]:
        if not token:
            return None
        now = _now()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT u.* FROM user_session AS s
                JOIN user_account AS u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ?
                  AND u.active = 1
                LIMIT 1
                """,
                (_token_hash(token), now),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE user_session SET last_seen_at = ? WHERE token_hash = ?",
                (now, _token_hash(token)),
            )
        return self._public_user(row)

    def logout(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM user_session WHERE token_hash = ?",
                (_token_hash(token),),
            )

    def _audit(
        self,
        connection: sqlite3.Connection,
        operator: Dict[str, Any],
        action: str,
        target_id: int,
        detail_json: str = "{}",
    ) -> None:
        connection.execute(
            """
            INSERT INTO admin_audit_log (
                operator_id, operator_name, action, target_type,
                target_id, detail_json, created_at
            ) VALUES (?, ?, ?, 'user', ?, ?, ?)
            """,
            (
                int(operator["id"]),
                str(operator["username"]),
                action,
                int(target_id),
                detail_json,
                _now(),
            ),
        )

    def list_users(
        self,
        q: str = "",
        role: str = "",
        active: Optional[bool] = None,
        page: int = 1,
        per_page: int = 30,
    ) -> Dict[str, Any]:
        where = ["1 = 1"]
        parameters: List[Any] = []
        if q.strip():
            where.append("u.username LIKE ?")
            parameters.append(f"%{q.strip()[:100]}%")
        if role in {"user", "admin"}:
            where.append("u.role = ?")
            parameters.append(role)
        if active is not None:
            where.append("u.active = ?")
            parameters.append(1 if active else 0)
        condition = " AND ".join(where)
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        with self._connect() as connection:
            total = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM user_account AS u WHERE {condition}",
                    parameters,
                ).fetchone()[0]
            )
            rows = connection.execute(
                f"""
                SELECT u.*,
                    (SELECT COUNT(*) FROM user_favorite AS f
                     WHERE f.user_id = u.id) AS favorite_count,
                    (SELECT COUNT(*) FROM user_session AS s
                     WHERE s.user_id = u.id AND s.expires_at > ?) AS session_count
                FROM user_account AS u
                WHERE {condition}
                ORDER BY u.id DESC
                LIMIT ? OFFSET ?
                """,
                (_now(), *parameters, per_page, (page - 1) * per_page),
            ).fetchall()
        items = []
        for row in rows:
            item = self._public_user(row)
            item["favorite_count"] = int(row["favorite_count"])
            item["session_count"] = int(row["session_count"])
            items.append(item)
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": per_page,
            "total_pages": max(1, (total + per_page - 1) // per_page),
        }

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM user_account WHERE id = ?",
                (int(user_id),),
            ).fetchone()
        return self._public_user(row) if row else None

    @staticmethod
    def _validate_username(username: str) -> str:
        value = username.strip()
        if not USERNAME_PATTERN.match(value):
            raise AuthError("用户名需为 3-32 位字母、数字、下划线、点或短横线")
        return value

    @staticmethod
    def _validate_password(password: str) -> None:
        if len(password) < 8:
            raise AuthError("密码至少需要 8 个字符")

    def create_user(
        self,
        operator: Dict[str, Any],
        *,
        username: str,
        password: str,
        role: str = "user",
        active: bool = True,
        must_change_password: bool = True,
    ) -> Dict[str, Any]:
        username = self._validate_username(username)
        self._validate_password(password)
        if role not in {"user", "admin"}:
            raise AuthError("角色无效")
        now = _now()
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO user_account (
                        username, password_hash, role, active,
                        must_change_password, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        username,
                        _hash_password(password),
                        role,
                        1 if active else 0,
                        1 if must_change_password else 0,
                        now,
                        now,
                    ),
                )
                user_id = int(cursor.lastrowid)
                self._audit(connection, operator, "create_user", user_id)
        except sqlite3.IntegrityError as exc:
            raise AuthError("用户名已经存在") from exc
        return self.get_user(user_id)

    def update_user(
        self,
        operator: Dict[str, Any],
        user_id: int,
        *,
        username: str,
        role: str,
        active: bool,
        must_change_password: bool,
    ) -> Dict[str, Any]:
        username = self._validate_username(username)
        if role not in {"user", "admin"}:
            raise AuthError("角色无效")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM user_account WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            if row is None:
                raise AuthError("用户不存在")
            if int(user_id) == int(operator["id"]) and (
                role != "admin" or not active
            ):
                raise AuthError("不能禁用自己或取消自己的管理员角色")
            if (
                row["role"] == "admin"
                and (role != "admin" or not active)
                and int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM user_account
                        WHERE role = 'admin' AND active = 1
                        """
                    ).fetchone()[0]
                ) <= 1
            ):
                raise AuthError("必须保留至少一个有效管理员")
            try:
                connection.execute(
                    """
                    UPDATE user_account
                    SET username = ?, role = ?, active = ?,
                        must_change_password = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        username,
                        role,
                        1 if active else 0,
                        1 if must_change_password else 0,
                        _now(),
                        int(user_id),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise AuthError("用户名已经存在") from exc
            if not active:
                connection.execute(
                    "DELETE FROM user_session WHERE user_id = ?",
                    (int(user_id),),
                )
            self._audit(connection, operator, "update_user", int(user_id))
        return self.get_user(user_id)

    def reset_password(
        self,
        operator: Dict[str, Any],
        user_id: int,
        password: str,
        must_change_password: bool = True,
    ) -> None:
        self._validate_password(password)
        with self._connect() as connection:
            if connection.execute(
                "SELECT 1 FROM user_account WHERE id = ?",
                (int(user_id),),
            ).fetchone() is None:
                raise AuthError("用户不存在")
            connection.execute(
                """
                UPDATE user_account
                SET password_hash = ?, must_change_password = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    _hash_password(password),
                    1 if must_change_password else 0,
                    _now(),
                    int(user_id),
                ),
            )
            connection.execute(
                "DELETE FROM user_session WHERE user_id = ?",
                (int(user_id),),
            )
            self._audit(connection, operator, "reset_password", int(user_id))

    def change_password(
        self,
        user_id: int,
        current_password: str,
        new_password: str,
        *,
        keep_token: Optional[str] = None,
    ) -> None:
        self._validate_password(new_password)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT password_hash FROM user_account WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            if row is None or not _verify_password(
                current_password,
                str(row["password_hash"]),
            ):
                raise AuthError("当前密码错误")
            connection.execute(
                """
                UPDATE user_account
                SET password_hash = ?, must_change_password = 0, updated_at = ?
                WHERE id = ?
                """,
                (_hash_password(new_password), _now(), int(user_id)),
            )
            if keep_token:
                connection.execute(
                    """
                    DELETE FROM user_session
                    WHERE user_id = ? AND token_hash <> ?
                    """,
                    (int(user_id), _token_hash(keep_token)),
                )
            else:
                connection.execute(
                    "DELETE FROM user_session WHERE user_id = ?",
                    (int(user_id),),
                )

    def delete_user(self, operator: Dict[str, Any], user_id: int) -> None:
        if int(user_id) == int(operator["id"]):
            raise AuthError("不能删除当前登录账号")
        with self._connect() as connection:
            row = connection.execute(
                "SELECT role, active FROM user_account WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            if row is None:
                raise AuthError("用户不存在")
            if row["role"] == "admin" and row["active"]:
                count = int(
                    connection.execute(
                        """
                        SELECT COUNT(*) FROM user_account
                        WHERE role = 'admin' AND active = 1
                        """
                    ).fetchone()[0]
                )
                if count <= 1:
                    raise AuthError("必须保留至少一个有效管理员")
            connection.execute(
                "DELETE FROM user_session WHERE user_id = ?",
                (int(user_id),),
            )
            connection.execute(
                "DELETE FROM user_favorite WHERE user_id = ?",
                (int(user_id),),
            )
            connection.execute(
                "DELETE FROM user_account WHERE id = ?",
                (int(user_id),),
            )
            self._audit(connection, operator, "delete_user", int(user_id))

    def favorite_timestamps(self, user_id: int) -> List[Tuple[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT series_id, created_at FROM user_favorite
                WHERE user_id = ? ORDER BY created_at DESC, series_id DESC
                """,
                (int(user_id),),
            ).fetchall()
        return [(str(row["series_id"]), str(row["created_at"])) for row in rows]

    def set_favorite(self, user_id: int, series_id: str, enabled: bool) -> bool:
        with self._connect() as connection:
            if enabled:
                connection.execute(
                    """
                    INSERT OR IGNORE INTO user_favorite (
                        user_id, series_id, created_at
                    ) VALUES (?, ?, ?)
                    """,
                    (int(user_id), str(series_id), _now()),
                )
            else:
                connection.execute(
                    """
                    DELETE FROM user_favorite
                    WHERE user_id = ? AND series_id = ?
                    """,
                    (int(user_id), str(series_id)),
                )
        return enabled

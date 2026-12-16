"""
Dashboard login (the login page): user accounts and sign-in tokens.

- Accounts are rows of the MySQL table "users" (email unique, name, role,
  password_hash, is_active, created/updated/last-login times, failed
  logins); passwords are stored as PBKDF2-SHA256 hashes (600,000 rounds,
  random salt), never as text. A switched-off account (is_active = 0)
  can't sign in, and its open sessions stop working.
- No account yet: the login page asks for the first (admin) account once
  (setup); after that, only signing in.
- Signing in returns a JWT (HS256) the dashboard sends as
  "Authorization: Bearer ..." (or ?token=... for links and <audio> sources).
  The signing secret is made at random on first use and kept in MySQL
  ("auth_secret"), unless JWT_SECRET_KEY in .env sets one.
- Too many wrong passwords from one address: a short lock-out.

AuthMiddleware lets nothing under /api/ through without a valid token,
except signing in itself and the CRM webhook (which has its own token).

Roles and permissions:
- "super_admin": every permission, always (also ones added later); only a
  super admin manages accounts (/api/users) and gives other users their
  permissions. The first account is a super admin.
- "user": only the permissions a super admin ticked for them. Each
  permission is one item of the main menu (PERMISSIONS below); the
  middleware refuses (403) the API of a page the user may not open.
"""

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from loguru import logger
from sqlalchemy import text

from app.core import store
from app.core.config import settings

_USERS = "users"
_SECRET = "auth_secret"
_lock = threading.Lock()
ITERATIONS = 600_000
TOKEN_HOURS = 12
REMEMBER_DAYS = 30
FAILS_MAX = 5                 # wrong passwords from one address...
FAILS_WINDOW = 300            # ...within 5 minutes lock it out for:
LOCK_SECONDS = 300
_fails: dict = {}             # address -> [times]
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

SUPER_ADMIN = "super_admin"
USER = "user"
ROLES = (SUPER_ADMIN, USER)

# One permission per main-menu item (keys match the dashboard's page ids),
# plus the "Download Database" button.
PERMISSIONS = [
    {"key": "dashboard", "label": "Dashboard"},
    {"key": "webchat", "label": "Chat"},
    {"key": "realcall", "label": "Make Outbound Call"},
    {"key": "inbound", "label": "Inbound Calls"},
    {"key": "jobcalls", "label": "Outbound Job Calls"},
    {"key": "followups", "label": "Follow-ups"},
    {"key": "dnc", "label": "Do Not Call"},
    {"key": "notinterested", "label": "Not Interested"},
    {"key": "hungup", "label": "Hung Up"},
    {"key": "referrals", "label": "Referrals"},
    {"key": "settings", "label": "Settings"},
    {"key": "backup", "label": "Download Database"},
]
ALL_PERMISSIONS = [p["key"] for p in PERMISSIONS]

PUBLIC_API = ("/api/auth/status", "/api/auth/login", "/api/auth/setup", "/api/outbound/webhook")


class AuthError(Exception):
    pass


# ---- passwords ----

def _hash(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt}${digest.hex()}"


def _verify(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        test = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(test.hex(), digest)
    except (ValueError, TypeError):
        return False


def check_password_rules(password: str) -> None:
    if len(password or "") < 8:
        raise AuthError("The password must be at least 8 characters.")
    if not (re.search(r"[A-Za-z]", password) and re.search(r"\d", password)):
        raise AuthError("The password must contain letters and numbers.")


# ---- accounts: the MySQL table "users" ----

def init() -> None:
    """Create the users table (at start-up), and move any account saved in
    the old "users" settings document into it."""
    with store.engine().begin() as c:
        c.execute(text("""
            CREATE TABLE IF NOT EXISTS users (
                id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                email VARCHAR(255) NOT NULL,
                name VARCHAR(120) NOT NULL DEFAULT '',
                role VARCHAR(32) NOT NULL DEFAULT 'admin',
                password_hash VARCHAR(255) NOT NULL,
                is_active TINYINT(1) NOT NULL DEFAULT 1,
                created_at DATETIME(3) NOT NULL,
                updated_at DATETIME(3) NOT NULL,
                last_login_at DATETIME(3) NULL,
                last_login_ip VARCHAR(64) NULL,
                failed_logins INT NOT NULL DEFAULT 0,
                permissions TEXT NULL,
                UNIQUE KEY uq_users_email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"""))
        has_perms = c.execute(text("""SELECT COUNT(*) FROM information_schema.COLUMNS
                                      WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users'
                                      AND COLUMN_NAME = 'permissions'""")).scalar()
        if not has_perms:
            # Permissions arrive: every account so far was an admin with
            # full access, so they become super admins (nothing is lost).
            c.execute(text("ALTER TABLE users ADD COLUMN permissions TEXT NULL"))
            c.execute(text("UPDATE users SET role = :sa WHERE role = 'admin'"), {"sa": SUPER_ADMIN})
            logger.info("Login: accounts now have permissions; existing admins are super admins")
    old = store.get_doc(_USERS)
    if old:
        for u in old.values():
            try:
                _insert(u["email"], u.get("name", ""), u.get("role", "admin"), u["password"])
            except Exception:
                pass                       # already moved
        store.delete_doc(_USERS)
        logger.info(f"Login: moved {len(old)} account(s) into the users table")
    with store.engine().begin() as c:
        # There is always a super admin: else nobody could manage accounts.
        if c.execute(text("SELECT COUNT(*) FROM users")).scalar() and not c.execute(
                text("SELECT COUNT(*) FROM users WHERE role = :sa AND is_active = 1"), {"sa": SUPER_ADMIN}).scalar():
            first = c.execute(text("SELECT id FROM users ORDER BY is_active DESC, id LIMIT 1")).scalar()
            c.execute(text("UPDATE users SET role = :sa, is_active = 1 WHERE id = :id"), {"sa": SUPER_ADMIN, "id": first})
            logger.info("Login: no super admin was left; the first account is one again")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _insert(email: str, name: str, role: str, password_hash: str, permissions: Optional[list] = None) -> None:
    now = _now()
    if role == "admin":
        role = SUPER_ADMIN
    with store.engine().begin() as c:
        c.execute(text("""INSERT INTO users (email, name, role, password_hash, permissions, created_at, updated_at)
                          VALUES (:email, :name, :role, :ph, :perms, :now, :now)"""),
                  {"email": email, "name": name[:120], "role": role, "ph": password_hash,
                   "perms": json.dumps(_clean_permissions(permissions or [])), "now": now})


def _clean_permissions(perms) -> list:
    """Only known permission keys, once each, in menu order."""
    # "analytics" was its own page before it became part of the Dashboard.
    wanted = {"dashboard" if str(p) == "analytics" else str(p) for p in (perms or [])}
    return [k for k in ALL_PERMISSIONS if k in wanted]


def permissions_of(user: dict) -> list:
    """A super admin has every permission; anyone else what was given."""
    if user.get("role") == SUPER_ADMIN:
        return list(ALL_PERMISSIONS)
    raw = user.get("permissions")
    try:
        return _clean_permissions(json.loads(raw) if isinstance(raw, str) else raw)
    except (ValueError, TypeError):
        return []


_COLS = "id, email, name, role, password_hash, is_active, permissions, created_at, last_login_at"
_cache: dict = {}          # email -> (when read, row or None): every API request checks the account
CACHE_SECONDS = 5


def _get(email: str, fresh: bool = False) -> Optional[dict]:
    email = (email or "").strip().lower()
    hit = _cache.get(email)
    if hit and not fresh and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1]
    with store.engine().connect() as c:
        row = c.execute(text(f"SELECT {_COLS} FROM users WHERE email = :e"), {"e": email}).mappings().first()
    user = dict(row) if row else None
    _cache[email] = (time.time(), user)
    return user


def _count() -> int:
    with store.engine().connect() as c:
        return int(c.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0)


def setup_needed() -> bool:
    return _count() == 0


def _public(u: dict) -> dict:
    return {"email": u["email"], "name": u.get("name", "") or "", "role": u.get("role", USER),
            "permissions": permissions_of(u)}


def create_first_admin(email: str, password: str, name: str = "") -> dict:
    """The first account (only while there is none)."""
    email = (email or "").strip().lower()
    if not _EMAIL.match(email):
        raise AuthError("Enter a valid email address.")
    check_password_rules(password)
    with _lock:
        if _count():
            raise AuthError("An account already exists. Sign in instead.")
        _insert(email, (name or "").strip(), SUPER_ADMIN, _hash(password))
    _cache.pop(email, None)
    return _public(_get(email, fresh=True))


def login(email: str, password: str, address: str = "") -> dict:
    """The account for these details, or AuthError (the same message for a
    wrong email, a wrong password and a switched-off account)."""
    now = time.time()
    recent = [t for t in _fails.get(address, []) if now - t < FAILS_WINDOW]
    if len(recent) >= FAILS_MAX and now - recent[-1] < LOCK_SECONDS:
        wait = int(LOCK_SECONDS - (now - recent[-1])) // 60 + 1
        raise AuthError(f"Too many failed attempts. Try again in {wait} minute{'s' if wait > 1 else ''}.")
    user = _get(email, fresh=True)
    ok = bool(user) and _verify(password or "", user["password_hash"]) and bool(user["is_active"])
    if not user:
        _verify(password or "", _hash("timing"))      # same time as a real check
    if not ok:
        _fails[address] = recent + [now]
        if user:
            with store.engine().begin() as c:
                c.execute(text("UPDATE users SET failed_logins = failed_logins + 1 WHERE id = :id"), {"id": user["id"]})
        raise AuthError("Incorrect email or password.")
    _fails.pop(address, None)
    with store.engine().begin() as c:
        c.execute(text("""UPDATE users SET last_login_at = :now, last_login_ip = :ip, failed_logins = 0
                          WHERE id = :id"""), {"now": _now(), "ip": address[:64], "id": user["id"]})
    return _public(user)


# ---- managing accounts (super admin only: /api/users) ----

def _iso(v) -> Optional[str]:
    return v.isoformat(timespec="seconds") + "Z" if v else None


def _row_out(u: dict) -> dict:
    return {**_public(u), "id": u["id"], "is_active": bool(u["is_active"]),
            "created_at": _iso(u.get("created_at")), "last_login_at": _iso(u.get("last_login_at"))}


def list_users() -> list:
    with store.engine().connect() as c:
        rows = c.execute(text(f"SELECT {_COLS} FROM users ORDER BY id")).mappings().all()
    return [_row_out(dict(r)) for r in rows]


def _by_id(user_id: int) -> dict:
    with store.engine().connect() as c:
        row = c.execute(text(f"SELECT {_COLS} FROM users WHERE id = :id"), {"id": user_id}).mappings().first()
    if not row:
        raise AuthError("That account no longer exists.")
    return dict(row)


def _other_super_admins(user_id: int) -> int:
    with store.engine().connect() as c:
        return int(c.execute(text("SELECT COUNT(*) FROM users WHERE role = :sa AND is_active = 1 AND id <> :id"),
                             {"sa": SUPER_ADMIN, "id": user_id}).scalar() or 0)


def _check_role(role: str) -> str:
    role = (role or USER).strip()
    if role not in ROLES:
        raise AuthError("Unknown role.")
    return role


def create_user(email: str, password: str, name: str = "", role: str = USER, permissions=None) -> dict:
    email = (email or "").strip().lower()
    if not _EMAIL.match(email):
        raise AuthError("Enter a valid email address.")
    check_password_rules(password)
    role = _check_role(role)
    with _lock:
        if _get(email, fresh=True):
            raise AuthError("An account with this email already exists.")
        _insert(email, (name or "").strip(), role, _hash(password), permissions)
    _cache.pop(email, None)
    return _row_out(_get(email, fresh=True))


def update_user(user_id: int, changes: dict, by_email: str) -> dict:
    """Name, role, permissions, switched on/off, new password. A super admin
    can't take away their own super admin rights or switch themselves off,
    and the last super admin always stays."""
    with _lock:
        u = _by_id(user_id)
        sets, params = [], {"id": user_id, "now": _now()}
        if "name" in changes:
            sets.append("name = :name")
            params["name"] = str(changes.get("name") or "").strip()[:120]
        role = _check_role(changes["role"]) if "role" in changes else u["role"]
        active = bool(changes["is_active"]) if "is_active" in changes else bool(u["is_active"])
        losing_super = u["role"] == SUPER_ADMIN and (role != SUPER_ADMIN or not active)
        if losing_super and u["email"] == by_email:
            raise AuthError("You can't remove your own super admin rights or switch off your own account.")
        if losing_super and not _other_super_admins(user_id):
            raise AuthError("There must always be at least one active super admin.")
        if "role" in changes:
            sets.append("role = :role")
            params["role"] = role
        if "is_active" in changes:
            sets.append("is_active = :active")
            params["active"] = 1 if active else 0
        if "permissions" in changes:
            sets.append("permissions = :perms")
            params["perms"] = json.dumps(_clean_permissions(changes.get("permissions")))
        if changes.get("password"):
            check_password_rules(str(changes["password"]))
            sets.append("password_hash = :ph")
            params["ph"] = _hash(str(changes["password"]))
        if sets:
            with store.engine().begin() as c:
                c.execute(text(f"UPDATE users SET {', '.join(sets)}, updated_at = :now WHERE id = :id"), params)
    _cache.pop(u["email"], None)
    return _row_out(_by_id(user_id))


def delete_user(user_id: int, by_email: str) -> None:
    with _lock:
        u = _by_id(user_id)
        if u["email"] == by_email:
            raise AuthError("You can't delete your own account.")
        if u["role"] == SUPER_ADMIN and not _other_super_admins(user_id):
            raise AuthError("There must always be at least one active super admin.")
        with store.engine().begin() as c:
            c.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
    _cache.pop(u["email"], None)


# ---- tokens ----

def _secret() -> str:
    configured = (settings.JWT_SECRET_KEY or "").strip()
    if configured and configured != "jwt-secret-key":
        return configured
    doc = store.get_doc(_SECRET) or {}
    if not doc.get("key"):
        with _lock:
            doc = store.get_doc(_SECRET) or {}
            if not doc.get("key"):
                doc = {"key": secrets.token_urlsafe(48)}
                store.put_doc(_SECRET, doc)
    return doc["key"]


def issue_token(user: dict, remember: bool = False) -> tuple:
    exp = datetime.now(timezone.utc) + (timedelta(days=REMEMBER_DAYS) if remember else timedelta(hours=TOKEN_HOURS))
    token = jwt.encode({"sub": user["email"], "name": user.get("name", ""), "role": user.get("role", USER),
                        "exp": exp}, _secret(), algorithm="HS256")
    return token, exp.isoformat(timespec="seconds")


def user_for_token(token: str) -> Optional[dict]:
    """The signed-in account, or None (missing, expired, forged, or the
    account was removed)."""
    if not token:
        return None
    try:
        data = jwt.decode(token, _secret(), algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    user = _get(data.get("sub", ""))
    return _public(user) if user and user["is_active"] else None


# ---- the middleware ----

# Which permission an API path needs (first match wins). Paths not listed
# only need a signed-in user: they hold settings and data several pages read.
_PAGE_API = [
    ("/api/users", SUPER_ADMIN),
    ("/api/backup", "backup"),
    ("/api/dashboard", "dashboard"),
    ("/api/analytics", "dashboard"),      # Analytics is part of the Dashboard page
    ("/api/outbound/dnc", "dnc"),
    ("/api/outbound/not-interested", "notinterested"),
    ("/api/outbound/hung-up", "hungup"),
    ("/api/outbound/follow-ups", "followups"),
    ("/api/outbound-agents/referrals", "referrals"),
    ("/api/telephony/inbound/calls", "inbound"),
    ("/api/chats", "webchat"),
]
# Saving settings (reading them stays open: other pages use them).
_SETTINGS_WRITE = ("/api/telephony/settings", "/api/telephony/test", "/api/ai-model", "/api/languages",
                   "/api/call-rules", "/api/screening", "/api/outbound-agents")
_SETTINGS_WRITE_FREE = ("/api/screening/check", "/api/screening/responses/check")


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def required_permission(path: str, method: str) -> Optional[str]:
    for prefix, perm in _PAGE_API:
        if _under(path, prefix):
            return perm
    if method != "GET" and any(_under(path, p) for p in _SETTINGS_WRITE) \
            and not any(_under(path, p) for p in _SETTINGS_WRITE_FREE):
        return "settings"
    return None


def allowed(user: dict, perm: Optional[str]) -> bool:
    if not perm or user.get("role") == SUPER_ADMIN:
        return True
    return perm != SUPER_ADMIN and perm in (user.get("permissions") or [])


def _token_from(scope) -> str:
    headers = {k.lower(): v for k, v in scope.get("headers") or []}
    auth = headers.get(b"authorization", b"").decode("latin-1")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    from urllib.parse import parse_qs
    q = parse_qs((scope.get("query_string") or b"").decode("latin-1"))
    return (q.get("token") or [""])[0]


class AuthMiddleware:
    """Every /api/ request needs a signed-in user (except signing in and the
    CRM webhook). Browser pre-flight (OPTIONS) requests pass, so the CORS
    middleware outside this one can answer them."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if not path.startswith("/api/") or path in PUBLIC_API or scope.get("method") == "OPTIONS":
            return await self.app(scope, receive, send)
        import asyncio
        user = await asyncio.to_thread(user_for_token, _token_from(scope))
        if user is None:
            return await _refuse(send, 401, "Please sign in.")
        if not allowed(user, required_permission(path, scope.get("method", "GET"))):
            return await _refuse(send, 403, "You don't have permission for this. Ask a super admin.")
        scope.setdefault("state", {})["user"] = user
        return await self.app(scope, receive, send)


async def _refuse(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})

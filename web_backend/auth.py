"""Authentication, JWT/query identity parsing, and isolated guest sessions.

Authenticated users receive server-persisted sessions in the central PostgreSQL
store. Guests receive stateless HMAC-signed cookies and NEVER read or write the
central PostgreSQL database.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from fastapi import Request, Response

from .store import ScanStore


SESSION_COOKIE_NAME = "claw_view_session"
CONTEXT_HEADER_NAME = "x-claw-context"
ALLOWED_THEMES = {"light", "dark"}
_SUPPORTED_HMAC_ALGS = {
    "HS256": hashlib.sha256,
    "HS384": hashlib.sha384,
    "HS512": hashlib.sha512,
}


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class SessionIdentity:
    context_id: str
    is_guest: bool
    username: str | None = None
    display_name: str | None = None
    email: str | None = None
    groups: tuple[str, ...] = ()
    is_admin: bool = False
    theme: str | None = None
    auth_source: str = "guest"
    guest_session_id: str | None = None
    token_hash: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "context_id": self.context_id,
            "is_guest": self.is_guest,
            "username": self.username,
            "display_name": self.display_name,
            "email": self.email,
            "groups": list(self.groups),
            "is_admin": self.is_admin,
            "theme": self.theme,
            "auth_source": self.auth_source,
        }


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def session_ttl_seconds() -> int:
    try:
        return max(300, int(os.environ.get("CLAW_VIEW_SESSION_TTL_SECONDS", "28800")))
    except ValueError:
        return 28800


def guest_ttl_seconds() -> int:
    try:
        return max(300, int(os.environ.get("CLAW_VIEW_GUEST_TTL_SECONDS", "86400")))
    except ValueError:
        return 86400


def _signing_secret(data_dir: Path) -> bytes:
    configured = (
        os.environ.get("CLAW_VIEW_SESSION_SECRET")
        or os.environ.get("CLAW_VIEW_JWT_SECRET")
        or ""
    ).strip()
    if configured:
        return hashlib.sha256(f"claw-view-guest:{configured}".encode("utf-8")).digest()
    secret_file = data_dir / ".session_secret"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        if secret_file.is_file():
            raw = secret_file.read_text(encoding="utf-8").strip()
            if len(raw) >= 32:
                return raw.encode("utf-8")
        generated = secrets.token_hex(32)
        secret_file.write_text(generated, encoding="utf-8")
        try:
            os.chmod(secret_file, 0o600)
        except OSError:
            pass
        return generated.encode("utf-8")
    except OSError:
        return secrets.token_bytes(32)


def _clean_str(value: Any, *, max_len: int = 256) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def clean_theme(value: Any) -> str | None:
    text = _clean_str(value, max_len=16)
    if not text:
        return None
    lowered = text.lower()
    return lowered if lowered in ALLOWED_THEMES else None


def parse_groups(raw: Any) -> tuple[str, ...]:
    """Parse groups from list or (possibly URL-encoded) comma-separated string."""
    if raw is None:
        return ()
    items: list[str] = []
    if isinstance(raw, (list, tuple)):
        candidates = raw
    else:
        decoded = unquote(str(raw))
        candidates = decoded.split(",")
    seen: set[str] = set()
    for part in candidates:
        cleaned = unquote(str(part)).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned[:128])
    return tuple(items)


def _resolve_is_admin(username: str, user_field: str | None, groups: tuple[str, ...]) -> bool:
    if username.strip().lower() == "admin":
        return True
    if (user_field or "").strip().lower() == "admin":
        return True
    admin_users = {
        u.strip().lower()
        for u in os.environ.get("CLAW_VIEW_ADMIN_USERS", "").split(",")
        if u.strip()
    }
    if username.strip().lower() in admin_users:
        return True
    admin_groups = {
        g.strip().lower()
        for g in os.environ.get("CLAW_VIEW_ADMIN_GROUPS", "").split(",")
        if g.strip()
    }
    if admin_groups and any(g.lower() in admin_groups for g in groups):
        return True
    return False


def _b64url_decode(segment: str) -> bytes:
    padded = segment + "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _verify_jwt_fallback_hmac(
    token: str, secret: str, algorithms: list[str]
) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError(401, "JWT 格式無效")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        signature = _b64url_decode(sig_b64)
    except Exception as exc:
        raise AuthError(401, "JWT 內容解析失敗") from exc
    if not isinstance(header, dict) or not isinstance(payload, dict):
        raise AuthError(401, "JWT 格式無效")
    alg = str(header.get("alg") or "")
    if not alg or alg.lower() == "none" or alg not in algorithms or alg not in _SUPPORTED_HMAC_ALGS:
        raise AuthError(401, "不支援的 JWT 演算法")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), signing_input, _SUPPORTED_HMAC_ALGS[alg]).digest()
    if not hmac.compare_digest(signature, expected):
        raise AuthError(401, "JWT 簽章驗證失敗")
    return payload


def decode_and_verify_jwt(token: str) -> dict[str, Any]:
    """Verify an upstream JWT strictly; never downgrade on failure."""
    raw = (token or "").strip()
    if not raw:
        raise AuthError(401, "JWT 權杖不可為空")
    secret = os.environ.get("CLAW_VIEW_JWT_SECRET", "").strip()
    if not secret:
        raise AuthError(401, "伺服器未設定 JWT 驗證金鑰")
    algorithms = [
        alg.strip()
        for alg in os.environ.get("CLAW_VIEW_JWT_ALGORITHM", "HS256").split(",")
        if alg.strip() and alg.strip().lower() != "none"
    ]
    if not algorithms:
        algorithms = ["HS256"]

    require_exp = _env_bool("CLAW_VIEW_JWT_REQUIRE_EXP", False)
    issuer = os.environ.get("CLAW_VIEW_JWT_ISSUER", "").strip() or None
    audience = os.environ.get("CLAW_VIEW_JWT_AUDIENCE", "").strip() or None

    try:
        import jwt as pyjwt
    except ImportError:
        pyjwt = None

    if pyjwt is not None:
        try:
            options = {
                "verify_signature": True,
                "verify_exp": True,
                "verify_nbf": True,
                "verify_iss": issuer is not None,
                "verify_aud": audience is not None,
                "require": ["exp"] if require_exp else [],
            }
            claims = pyjwt.decode(
                raw,
                secret,
                algorithms=algorithms,
                issuer=issuer,
                audience=audience,
                leeway=30,
                options=options,
            )
        except Exception as exc:
            raise AuthError(401, "JWT 身分驗證失敗，請從企業入口重新開啟") from exc
    else:
        claims = _verify_jwt_fallback_hmac(raw, secret, algorithms)
        now = time.time()
        if require_exp and "exp" not in claims:
            raise AuthError(401, "JWT 缺少有效期限")
        if "exp" in claims:
            try:
                if float(claims["exp"]) + 30 < now:
                    raise AuthError(401, "JWT 已過期，請重新登入")
            except (TypeError, ValueError) as exc:
                raise AuthError(401, "JWT 有效期限格式無效") from exc
        if "nbf" in claims:
            try:
                if float(claims["nbf"]) - 30 > now:
                    raise AuthError(401, "JWT 尚未生效")
            except (TypeError, ValueError) as exc:
                raise AuthError(401, "JWT 生效時間格式無效") from exc
        if issuer is not None and claims.get("iss") != issuer:
            raise AuthError(401, "JWT 簽發者不符")
        if audience is not None:
            aud = claims.get("aud")
            aud_ok = (aud == audience) or (isinstance(aud, list) and audience in aud)
            if not aud_ok:
                raise AuthError(401, "JWT 目標受眾不符")

    if not isinstance(claims, dict):
        raise AuthError(401, "JWT 內容無效")
    return claims


def _is_trusted_query_source(request: Request) -> bool:
    if not _env_bool("CLAW_VIEW_ALLOW_QUERY_AUTH", True):
        return False
    raw_upstreams = os.environ.get("CLAW_VIEW_TRUSTED_UPSTREAMS", "").strip()
    if not raw_upstreams:
        return True
    allowed = {item.strip().lower() for item in raw_upstreams.split(",") if item.strip()}
    if not allowed:
        return True

    # Check proxy secret header if configured
    proxy_secret = os.environ.get("CLAW_VIEW_PROXY_SECRET", "").strip()
    if proxy_secret and hmac.compare_digest(
        request.headers.get("x-claw-proxy-secret", ""), proxy_secret
    ):
        return True

    candidates: set[str] = set()
    for header_name in ("origin", "referer", "x-forwarded-host", "host"):
        val = (request.headers.get(header_name) or "").strip()
        if not val:
            continue
        candidates.add(val.lower().rstrip("/"))
        parsed = urlparse(val if "://" in val else f"http://{val}")
        if parsed.hostname:
            candidates.add(parsed.hostname.lower())
        if parsed.netloc:
            candidates.add(parsed.netloc.lower())
    if request.client and request.client.host:
        candidates.add(request.client.host.lower())
    return bool(candidates & allowed)


def _mint_guest_cookie(
    data_dir: Path, *, guest_session_id: str, context_id: str, theme: str | None
) -> str:
    payload = {
        "sid": guest_session_id,
        "ctx": context_id,
        "exp": int(time.time()) + guest_ttl_seconds(),
        "theme": theme,
    }
    encoded = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_signing_secret(data_dir), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"guest.{encoded}.{_b64url_encode(sig)}"


def _verify_guest_cookie(data_dir: Path, raw_cookie: str) -> SessionIdentity | None:
    if not raw_cookie.startswith("guest."):
        return None
    parts = raw_cookie.split(".")
    if len(parts) != 3:
        return None
    _, encoded, sig_b64 = parts
    try:
        expected = hmac.new(_signing_secret(data_dir), encoded.encode("ascii"), hashlib.sha256).digest()
        provided = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected, provided):
            return None
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if float(payload.get("exp") or 0) <= time.time():
        return None
    sid = _clean_str(payload.get("sid"), max_len=64)
    ctx = _clean_str(payload.get("ctx"), max_len=64)
    if not sid or not ctx:
        return None
    return SessionIdentity(
        context_id=ctx,
        is_guest=True,
        theme=clean_theme(payload.get("theme")),
        auth_source="guest",
        guest_session_id=sid,
    )


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _set_session_cookie(response: Response, request: Request, value: str, max_age: int) -> None:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    secure = _env_bool("CLAW_VIEW_COOKIE_SECURE", False) or forwarded_proto == "https" or request.url.scheme == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=value,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def read_session_from_request(
    request: Request,
    *,
    central_store: ScanStore | None,
    data_dir: Path,
    require_context: bool = True,
) -> SessionIdentity | None:
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if not raw_cookie:
        return None

    identity: SessionIdentity | None = None
    if raw_cookie.startswith("guest."):
        identity = _verify_guest_cookie(data_dir, raw_cookie)
    elif raw_cookie.startswith("auth."):
        raw_token = raw_cookie[5:]
        if not raw_token or central_store is None:
            return None
        token_hash = _hash_token(raw_token)
        row = central_store.get_auth_session(token_hash)
        if not row:
            return None
        identity = SessionIdentity(
            context_id=str(row["context_id"]),
            is_guest=False,
            username=str(row["username"]),
            display_name=row.get("display_name"),
            email=row.get("email"),
            groups=tuple(row.get("groups") or ()),
            is_admin=bool(row.get("is_admin")),
            theme=clean_theme(row.get("theme")),
            auth_source=str(row.get("auth_source") or "query"),
            token_hash=token_hash,
        )

    if identity is None:
        return None
    if require_context:
        provided_ctx = (
            request.headers.get(CONTEXT_HEADER_NAME)
            or request.query_params.get("ctx")
            or ""
        ).strip()
        if not provided_ctx or not hmac.compare_digest(provided_ctx, identity.context_id):
            return None
    return identity


def establish_session(
    request: Request,
    response: Response,
    entry: dict[str, Any],
    *,
    central_store: ScanStore | None,
    data_dir: Path,
) -> SessionIdentity:
    """Create or reuse a session from JWT, query identity, or fall back to Guest."""
    raw_jwt = entry.get("jwt")
    has_jwt = raw_jwt is not None
    raw_username = _clean_str(entry.get("username") or entry.get("user_name"), max_len=128)
    entry_theme = clean_theme(entry.get("theme"))

    # Revoke old authenticated cookie whenever explicit new credentials are presented.
    existing_cookie = request.cookies.get(SESSION_COOKIE_NAME, "").strip()

    if has_jwt:
        claims = decode_and_verify_jwt(str(raw_jwt))
        username = _clean_str(
            claims.get("username") or claims.get("user_name") or claims.get("sub"),
            max_len=128,
        )
        if not username:
            raise AuthError(401, "JWT 缺少使用者識別欄位 (username)")
        display_name = _clean_str(claims.get("display_name"), max_len=128)
        email = _clean_str(claims.get("email"), max_len=256)
        groups = parse_groups(claims.get("groups"))
        user_field = _clean_str(claims.get("user"), max_len=64)
        theme = clean_theme(claims.get("theme")) or entry_theme
        is_admin = _resolve_is_admin(username, user_field, groups)
        return _issue_auth_session(
            request,
            response,
            central_store=central_store,
            existing_cookie=existing_cookie,
            username=username,
            display_name=display_name,
            email=email,
            groups=groups,
            is_admin=is_admin,
            theme=theme,
            auth_source="jwt",
        )

    if raw_username and _is_trusted_query_source(request):
        display_name = _clean_str(entry.get("display_name"), max_len=128)
        email = _clean_str(entry.get("email"), max_len=256)
        groups = parse_groups(entry.get("groups"))
        user_field = _clean_str(entry.get("user"), max_len=64)
        is_admin = _resolve_is_admin(raw_username, user_field, groups)
        return _issue_auth_session(
            request,
            response,
            central_store=central_store,
            existing_cookie=existing_cookie,
            username=raw_username,
            display_name=display_name,
            email=email,
            groups=groups,
            is_admin=is_admin,
            theme=entry_theme,
            auth_source="query",
        )

    # No new entry credentials (e.g., page refresh after URL params were stripped):
    # keep an already-valid session cookie alive instead of dropping the user!
    existing = read_session_from_request(
        request, central_store=central_store, data_dir=data_dir, require_context=False
    )
    if existing is not None and not (raw_username and not _is_trusted_query_source(request)):
        if entry_theme and entry_theme != existing.theme:
            if existing.is_guest and existing.guest_session_id:
                cookie_val = _mint_guest_cookie(
                    data_dir,
                    guest_session_id=existing.guest_session_id,
                    context_id=existing.context_id,
                    theme=entry_theme,
                )
                _set_session_cookie(response, request, cookie_val, guest_ttl_seconds())
                return SessionIdentity(
                    context_id=existing.context_id,
                    is_guest=True,
                    theme=entry_theme,
                    auth_source="guest",
                    guest_session_id=existing.guest_session_id,
                )
            return SessionIdentity(
                context_id=existing.context_id,
                is_guest=existing.is_guest,
                username=existing.username,
                display_name=existing.display_name,
                email=existing.email,
                groups=existing.groups,
                is_admin=existing.is_admin,
                theme=entry_theme,
                auth_source=existing.auth_source,
                guest_session_id=existing.guest_session_id,
                token_hash=existing.token_hash,
            )
        return existing

    # Fall back to physically isolated Guest mode (never touches PostgreSQL).
    guest_sid = secrets.token_hex(16)
    context_id = secrets.token_hex(16)
    cookie_val = _mint_guest_cookie(
        data_dir,
        guest_session_id=guest_sid,
        context_id=context_id,
        theme=entry_theme,
    )
    _set_session_cookie(response, request, cookie_val, guest_ttl_seconds())
    return SessionIdentity(
        context_id=context_id,
        is_guest=True,
        theme=entry_theme,
        auth_source="guest",
        guest_session_id=guest_sid,
    )


def _issue_auth_session(
    request: Request,
    response: Response,
    *,
    central_store: ScanStore | None,
    existing_cookie: str,
    username: str,
    display_name: str | None,
    email: str | None,
    groups: tuple[str, ...],
    is_admin: bool,
    theme: str | None,
    auth_source: str,
) -> SessionIdentity:
    if central_store is None:
        raise AuthError(503, "中央資料庫 PostgreSQL 尚未啟用，暫無法建立帳號工作階段")
    if existing_cookie.startswith("auth."):
        old_token = existing_cookie[5:]
        if old_token:
            central_store.revoke_auth_session(_hash_token(old_token))
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    context_id = secrets.token_hex(16)
    ttl = session_ttl_seconds()
    central_store.create_auth_session(
        token_hash,
        context_id,
        username=username,
        display_name=display_name,
        email=email,
        groups=list(groups),
        is_admin=is_admin,
        theme=theme,
        auth_source=auth_source,
        ttl_seconds=ttl,
    )
    _set_session_cookie(response, request, f"auth.{raw_token}", ttl)
    return SessionIdentity(
        context_id=context_id,
        is_guest=False,
        username=username,
        display_name=display_name,
        email=email,
        groups=groups,
        is_admin=is_admin,
        theme=theme,
        auth_source=auth_source,
        token_hash=token_hash,
    )


def revoke_session(
    request: Request, response: Response, *, central_store: ScanStore | None
) -> None:
    raw_cookie = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if raw_cookie.startswith("auth.") and central_store is not None:
        raw_token = raw_cookie[5:]
        if raw_token:
            central_store.revoke_auth_session(_hash_token(raw_token))
    clear_session_cookie(response)

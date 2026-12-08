"""NexusFlow runtime authentication with in-memory token caching.

The product receives secret references, never access tokens, from configuration.
API keys and service-account credentials are resolved by the backend at runtime.
Short-lived access and refresh tokens stay in process memory only.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class NexusFlowAuthError(RuntimeError):
    """Authentication failed or required secret material is unavailable."""


class NexusFlowUnauthorized(NexusFlowAuthError):
    """NexusFlow rejected the credential even after the allowed retry."""


class NexusFlowSecretError(NexusFlowAuthError):
    """A configured secret reference cannot be resolved."""


class NexusFlowResponseError(NexusFlowAuthError):
    """A non-success NexusFlow HTTP response with a redacted detail."""

    def __init__(self, status: int, detail: str = "") -> None:
        self.status = int(status)
        super().__init__(
            f"NexusFlow HTTP {self.status}"
            + (f": {redact_sensitive(detail)}" if detail else "")
        )


_SENSITIVE_KEYS = (
    "authorization",
    "access_token",
    "refresh_token",
    "password",
    "api_key",
    "token",
    "secret",
)
_KEY_ALT = "|".join(re.escape(item) for item in _SENSITIVE_KEYS)
_AUTH_HEADER_RE = re.compile(
    rf"(?i)(\b(?:{_KEY_ALT})\b\s*[:=]\s*)(?:bearer\s+)?([^\s,;}}\]]+)"
)
_QUOTED_FIELD_RE = re.compile(
    rf"(?i)([\"'](?:{_KEY_ALT})[\"']\s*:\s*)([\"'])(.*?)(\2)"
)
_BARE_FIELD_RE = re.compile(
    rf"(?i)(\b(?:{_KEY_ALT})\b\s*[:=]\s*)(?![\"'])([^\s,;}}\]]+)"
)


def redact_sensitive(value: Any) -> str:
    """Return text safe for logs and API error envelopes.

    This covers bearer headers and common JSON/dotenv secret field names. Callers
    should still avoid putting secret values into messages in the first place.
    """
    text = str(value)
    text = _QUOTED_FIELD_RE.sub(r"\1\2<redacted>\2", text)
    text = _AUTH_HEADER_RE.sub(r"\1<redacted>", text)
    return _BARE_FIELD_RE.sub(r"\1<redacted>", text)


def _parse_dotenv(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key] = value
    return result


class SecretStore:
    """Small reference-only secret store adapter.

    Supported references:

    ``env:NAME``
        Read the secret from a process environment variable.
    ``file:/absolute/or/relative/path``
        Read the entire file as the secret.
    ``dotenv:path#NAME``
        Read one named value from a dotenv file.

    Paths are resolved relative to the current process working directory.
    """

    def read(self, reference: str) -> str:
        ref = (reference or "").strip()
        if not ref:
            raise NexusFlowSecretError("NexusFlow secret reference is not configured")
        try:
            if ref.startswith("env:"):
                name = ref[4:].strip()
                value = os.environ.get(name)
                if value is None or value == "":
                    raise NexusFlowSecretError(f"secret is unavailable: {ref}")
                return value
            if ref.startswith("file:"):
                path = Path(ref[5:]).expanduser()
                value = path.read_text(encoding="utf-8")
                if not value.strip():
                    raise NexusFlowSecretError(f"secret is empty: {ref}")
                return value.rstrip("\r\n")
            if ref.startswith("dotenv:"):
                target = ref[7:]
                path_text, sep, name = target.rpartition("#")
                if not sep or not path_text or not name:
                    raise NexusFlowSecretError(
                        "dotenv secret reference must use dotenv:path#NAME"
                    )
                values = _parse_dotenv(
                    Path(path_text).expanduser().read_text(encoding="utf-8")
                )
                value = values.get(name)
                if value is None or value == "":
                    raise NexusFlowSecretError(f"secret is unavailable: {ref}")
                return value
        except NexusFlowSecretError:
            raise
        except OSError:
            raise NexusFlowSecretError(f"secret reference cannot be read: {ref}") from None
        raise NexusFlowSecretError(
            f"unsupported secret reference {ref!r}; use env:, file: or dotenv:"
        )

    def has(self, reference: str) -> bool:
        if not (reference or "").strip():
            return False
        try:
            self.read(reference)
        except NexusFlowSecretError:
            return False
        return True

    def read_local_file(self, path: str) -> dict[str, str]:
        """Read an explicit local-development secret file.

        JSON objects and dotenv files are accepted. The caller is responsible
        for ignoring this file in version control.
        """
        if not (path or "").strip():
            return {}
        target = Path(path).expanduser()
        try:
            text = target.read_text(encoding="utf-8")
        except OSError:
            return {}
        stripped = text.lstrip()
        if stripped.startswith("{"):
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                return {}
            if not isinstance(payload, dict):
                return {}
            return {
                str(key): str(value)
                for key, value in payload.items()
                if value is not None
            }
        return _parse_dotenv(text)


@dataclass(frozen=True)
class ProviderConfig:
    base_url: str
    auth_mode: str = "auto"
    api_key_ref: str = ""
    username_ref: str = ""
    password_ref: str = ""
    tenant_id: str = ""
    local_secret_file: str = ""
    legacy_token: str = field(default="", repr=False)
    timeout: float = 60.0
    refresh_skew_s: float = 30.0


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _default_open(request: urllib.request.Request, timeout: float):
    target = request.full_url
    host = (urllib.parse.urlsplit(target).hostname or "").lower()
    if host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


class NexusFlowTokenProvider:
    """Resolve, cache and refresh a NexusFlow bearer credential in memory."""

    def __init__(
        self,
        config: ProviderConfig,
        *,
        secret_store: SecretStore | None = None,
        opener: Callable[[urllib.request.Request, float], Any] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        self._store = secret_store or SecretStore()
        self._open = opener or _default_open
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._access_token = ""
        self._refresh_token = ""
        self._access_expires_at = 0.0
        self._mode = ""

    def __repr__(self) -> str:
        return (
            f"NexusFlowTokenProvider(base_url={self.config.base_url!r}, "
            f"auth_mode={self.config.auth_mode!r})"
        )

    def _redact(self, value: Any) -> str:
        return redact_sensitive(value)

    def _local_credentials(self) -> dict[str, str]:
        return self._store.read_local_file(self.config.local_secret_file)

    def _credentials_locked(self) -> tuple[str, dict[str, str]]:
        mode = (self.config.auth_mode or "auto").strip().lower()
        if mode not in {"auto", "api_key", "service_account", "token"}:
            raise NexusFlowAuthError(
                "tts_nexusflow_auth_mode must be auto, api_key, service_account or token"
            )

        if mode in {"api_key", "auto"} and self.config.api_key_ref:
            try:
                return "api_key", {"api_key": self._store.read(self.config.api_key_ref)}
            except NexusFlowSecretError:
                if mode == "api_key":
                    raise

        if (
            mode in {"service_account", "auto"}
            and self.config.username_ref
            and self.config.password_ref
        ):
            try:
                return "service_account", {
                    "username": self._store.read(self.config.username_ref),
                    "password": self._store.read(self.config.password_ref),
                }
            except NexusFlowSecretError:
                if mode == "service_account":
                    raise

        local = self._local_credentials()
        api_key = str(local.get("NEXUSFLOW_API_KEY") or "").strip()
        username = str(local.get("NEXUSFLOW_USERNAME") or "").strip()
        password = str(local.get("NEXUSFLOW_PASSWORD") or "")
        tenant = str(local.get("NEXUSFLOW_TENANT_ID") or "").strip()
        if mode in {"api_key", "auto"} and api_key:
            return "api_key", {"api_key": api_key}
        if mode in {"service_account", "auto"} and username and password:
            if tenant and not self.config.tenant_id:
                return "service_account", {
                    "username": username,
                    "password": password,
                    "tenant_id": tenant,
                }
            return "service_account", {
                "username": username,
                "password": password,
            }

        if mode in {"token", "auto"} and self.config.legacy_token:
            return "token", {"token": self.config.legacy_token}

        refs = []
        if self.config.api_key_ref:
            refs.append(f"api key {self.config.api_key_ref}")
        if self.config.username_ref or self.config.password_ref:
            refs.append(
                "service account "
                f"{self.config.username_ref or '(username ref missing)'} + "
                f"{self.config.password_ref or '(password ref missing)'}"
            )
        if self.config.local_secret_file:
            refs.append(f"local secret file {self.config.local_secret_file}")
        raise NexusFlowSecretError(
            "NexusFlow auth secret is unavailable; configure one of: "
            + ", ".join(refs)
        )

    def configured(self) -> tuple[bool, str]:
        try:
            with self._lock:
                mode, credentials = self._credentials_locked()
        except NexusFlowSecretError as exc:
            return False, str(exc)
        if mode == "api_key":
            return True, "scoped API key reference resolved"
        if mode == "service_account":
            return True, "service-account credentials resolved"
        if credentials.get("token"):
            return True, "explicit local development token configured"
        return False, "NexusFlow auth secret is unavailable"

    def _send(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None,
        headers: Mapping[str, str],
        timeout: float | None = None,
    ) -> bytes:
        request = urllib.request.Request(
            url,
            data=body,
            headers={str(key): str(value) for key, value in headers.items()},
            method=method,
        )
        try:
            with self._open(
                request,
                float(timeout if timeout is not None else self.config.timeout),
            ) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read(2000).decode("utf-8", "replace")
            raise NexusFlowResponseError(exc.code, raw) from None
        except (urllib.error.URLError, OSError) as exc:
            raise NexusFlowAuthError(
                f"NexusFlow is unavailable: {self._redact(exc)}"
            ) from None

    def _json_body(self, raw: bytes) -> dict[str, Any]:
        try:
            payload = json.loads(raw or b"{}")
        except (TypeError, ValueError):
            raise NexusFlowAuthError("NexusFlow auth returned malformed JSON") from None
        if not isinstance(payload, dict):
            raise NexusFlowAuthError("NexusFlow auth returned a non-object response")
        return payload

    def _apply_tokens(self, payload: dict[str, Any]) -> str:
        access = str(payload.get("access_token") or "").strip()
        if not access:
            raise NexusFlowAuthError("NexusFlow auth returned no access_token")
        refresh = str(payload.get("refresh_token") or "").strip()
        expires_in = _safe_int(payload.get("expires_in"), 0)
        self._access_token = access
        self._refresh_token = refresh
        # A missing or non-positive lifetime is treated as already expiring so
        # the next request refreshes rather than trusting an unbounded token.
        self._access_expires_at = self._clock() + max(0, expires_in)
        return access

    def _login_locked(self, credentials: Mapping[str, str]) -> str:
        body = json.dumps(
            {
                "tenant_id": self.config.tenant_id
                or str(credentials.get("tenant_id") or ""),
                "username": str(credentials.get("username") or ""),
                "password": str(credentials.get("password") or ""),
            },
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            raw = self._send(
                "POST",
                self.config.base_url.rstrip("/") + "/v1/auth/login",
                body=body,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
            )
        except NexusFlowResponseError as exc:
            if exc.status in {401, 403}:
                raise NexusFlowUnauthorized(
                    f"NexusFlow service-account login rejected (HTTP {exc.status})"
                ) from None
            raise NexusFlowAuthError(str(exc)) from None
        self._mode = "service_account"
        return self._apply_tokens(self._json_body(raw))

    def _refresh_locked(self) -> str:
        if not self._refresh_token:
            raise NexusFlowUnauthorized("NexusFlow has no refresh token")
        body = json.dumps(
            {"refresh_token": self._refresh_token}, ensure_ascii=False
        ).encode("utf-8")
        try:
            raw = self._send(
                "POST",
                self.config.base_url.rstrip("/") + "/v1/auth/refresh",
                body=body,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
            )
        except NexusFlowResponseError as exc:
            if exc.status in {401, 403}:
                self._refresh_token = ""
                raise NexusFlowUnauthorized(
                    f"NexusFlow token refresh rejected (HTTP {exc.status})"
                ) from None
            raise NexusFlowAuthError(str(exc)) from None
        self._mode = "service_account"
        return self._apply_tokens(self._json_body(raw))

    def _renew_locked(
        self,
        *,
        force: bool,
        rejected_token: str = "",
    ) -> str:
        mode, credentials = self._credentials_locked()
        if mode == "api_key":
            key = str(credentials["api_key"])
            if (
                not force
                or not self._access_token
                or key != self._access_token
                or rejected_token != key
            ):
                self._access_token = key
                self._refresh_token = ""
                self._access_expires_at = float("inf")
                self._mode = "api_key"
                return key
            raise NexusFlowUnauthorized(
                "NexusFlow rejected the resolved scoped API key"
            )
        if mode == "token":
            token = str(credentials["token"])
            if force and rejected_token == token:
                raise NexusFlowUnauthorized(
                    "NexusFlow rejected the explicit local development token"
                )
            self._access_token = token
            self._refresh_token = ""
            self._access_expires_at = float("inf")
            self._mode = "token"
            return token

        self._mode = "service_account"
        if self._refresh_token:
            try:
                return self._refresh_locked()
            except NexusFlowUnauthorized:
                pass
        return self._login_locked(credentials)

    def token(self) -> str:
        with self._lock:
            mode, _credentials = self._credentials_locked()
            if mode == "api_key":
                return self._renew_locked(force=False)
            if mode == "token":
                return self._renew_locked(force=False)
            now = self._clock()
            if (
                self._access_token
                and self._access_expires_at - self.config.refresh_skew_s > now
            ):
                return self._access_token
            return self._renew_locked(force=True)

    def _recover_after_401_locked(self, rejected_token: str) -> str:
        if self._access_token and self._access_token != rejected_token:
            return self._access_token
        mode, _credentials = self._credentials_locked()
        if mode in {"api_key", "token"}:
            return self._renew_locked(
                force=True,
                rejected_token=rejected_token,
            )
        return self._renew_locked(force=True, rejected_token=rejected_token)

    def request(
        self,
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        content_type: str = "",
        timeout: float | None = None,
    ) -> bytes:
        """Send an authorized request, refreshing and retrying one 401 at most."""
        clean_headers = {
            str(key): str(value)
            for key, value in (headers or {}).items()
            if str(key).lower() != "authorization"
        }
        clean_headers.setdefault("Accept", "application/json")
        if content_type:
            clean_headers["Content-Type"] = content_type
        token = self.token()
        try:
            return self._send(
                method,
                url,
                body=body,
                headers={**clean_headers, "Authorization": "Bearer " + token},
                timeout=timeout,
            )
        except NexusFlowResponseError as exc:
            if exc.status != 401:
                raise NexusFlowAuthError(str(exc)) from None
            with self._lock:
                replacement = self._recover_after_401_locked(token)
            try:
                return self._send(
                    method,
                    url,
                    body=body,
                    headers={
                        **clean_headers,
                        "Authorization": "Bearer " + replacement,
                    },
                    timeout=timeout,
                )
            except NexusFlowResponseError as retry_exc:
                if retry_exc.status == 401:
                    raise NexusFlowUnauthorized(
                        "NexusFlow rejected the credential after one refresh retry"
                    ) from None
                raise NexusFlowAuthError(str(retry_exc)) from None

    def request_json(
        self,
        method: str,
        url: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        raw = self.request(
            method,
            url,
            body=body,
            content_type="application/json" if body is not None else "",
            timeout=timeout,
        )
        try:
            result = json.loads(raw or b"{}")
        except (TypeError, ValueError):
            raise NexusFlowAuthError("NexusFlow returned malformed JSON") from None
        if not isinstance(result, dict):
            raise NexusFlowAuthError("NexusFlow returned a non-object JSON response")
        return result


_PROVIDER_CACHE: dict[tuple[Any, ...], NexusFlowTokenProvider] = {}
_PROVIDER_CACHE_LOCK = threading.Lock()


def provider_from_dialogue(dialogue: Any) -> NexusFlowTokenProvider:
    """Build or reuse the process-local provider for one dialogue config."""
    base_url = str(getattr(dialogue, "tts_nexusflow_url", "") or "").rstrip("/")
    if not base_url:
        raise NexusFlowAuthError("tts_nexusflow_url is not configured")
    config = ProviderConfig(
        base_url=base_url,
        auth_mode=str(
            getattr(dialogue, "tts_nexusflow_auth_mode", "auto") or "auto"
        ),
        api_key_ref=str(
            getattr(
                dialogue,
                "tts_nexusflow_api_key_ref",
                "env:LDT_NEXUSFLOW_API_KEY",
            )
            or ""
        ),
        username_ref=str(
            getattr(
                dialogue,
                "tts_nexusflow_username_ref",
                "env:LDT_NEXUSFLOW_USERNAME",
            )
            or ""
        ),
        password_ref=str(
            getattr(
                dialogue,
                "tts_nexusflow_password_ref",
                "env:LDT_NEXUSFLOW_PASSWORD",
            )
            or ""
        ),
        tenant_id=str(
            getattr(dialogue, "tts_nexusflow_tenant_id", "") or ""
        ),
        local_secret_file=str(
            getattr(
                dialogue,
                "tts_nexusflow_local_secret_file",
                "configs/secrets/nexusflow.local.env",
            )
            or ""
        ),
        legacy_token=str(
            getattr(dialogue, "tts_nexusflow_token", "") or ""
        ),
        timeout=float(getattr(dialogue, "tts_nexusflow_timeout_s", 300.0) or 300.0),
    )
    key = (
        id(dialogue),
        config.base_url,
        config.auth_mode,
        config.api_key_ref,
        config.username_ref,
        config.password_ref,
        config.tenant_id,
        config.local_secret_file,
        bool(config.legacy_token),
    )
    with _PROVIDER_CACHE_LOCK:
        current = _PROVIDER_CACHE.get(key)
        if current is None:
            current = NexusFlowTokenProvider(config)
            _PROVIDER_CACHE[key] = current
        return current


def clear_provider_cache() -> None:
    with _PROVIDER_CACHE_LOCK:
        _PROVIDER_CACHE.clear()

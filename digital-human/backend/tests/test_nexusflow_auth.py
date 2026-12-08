from __future__ import annotations

import io
import json
import threading
import time
import urllib.error

import pytest

from libs import nexusflow_auth


class _Response:
    def __init__(self, body: bytes = b"{}", status: int = 200):
        self._body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self._body


class _Clock:
    def __init__(self) -> None:
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class _Server:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.login_count = 0
        self.refresh_count = 0
        self.resource_count = 0
        self.login_delay = 0.0
        self.refresh_delay = 0.0
        self.expires_in = 300
        self.reject_resource = 0
        self.reject_always = False
        self.access = "access-1"
        self.refreshed_access = "access-2"
        self.refresh = "refresh-1"

    def __call__(self, request, _timeout):
        path = request.full_url.split("18080", 1)[-1]
        auth = request.headers.get("Authorization", "")
        self.calls.append((request.get_method(), path, auth))
        if path == "/v1/auth/login":
            self.login_count += 1
            if self.login_delay:
                time.sleep(self.login_delay)
            return _Response(
                json.dumps(
                    {
                        "access_token": self.access,
                        "refresh_token": self.refresh,
                        "expires_in": self.expires_in,
                    }
                ).encode()
            )
        if path == "/v1/auth/refresh":
            self.refresh_count += 1
            if self.refresh_delay:
                time.sleep(self.refresh_delay)
            self.access = self.refreshed_access
            return _Response(
                json.dumps(
                    {
                        "access_token": self.access,
                        "refresh_token": self.refresh,
                        "expires_in": self.expires_in,
                    }
                ).encode()
            )
        self.resource_count += 1
        if self.reject_always or self.resource_count <= self.reject_resource:
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs=None,
                fp=io.BytesIO(
                    b'{"error":"unauthorized","access_token":"leaked-token"}'
                ),
            )
        if auth != "Bearer " + self.access:
            raise AssertionError(f"unexpected Authorization {auth!r}")
        return _Response(b'{"ok":true}')


def _service_provider(
    server: _Server,
    clock: _Clock,
    monkeypatch,
    *,
    skew: float = 20.0,
) -> nexusflow_auth.NexusFlowTokenProvider:
    monkeypatch.setenv("NF_USERNAME", "voice-service")
    monkeypatch.setenv("NF_PASSWORD", "password-not-for-logs")
    return nexusflow_auth.NexusFlowTokenProvider(
        nexusflow_auth.ProviderConfig(
            base_url="http://127.0.0.1:18080",
            auth_mode="service_account",
            username_ref="env:NF_USERNAME",
            password_ref="env:NF_PASSWORD",
            tenant_id="tenant-e2e",
            refresh_skew_s=skew,
        ),
        opener=server,
        clock=clock,
    )


def test_api_key_ref_is_sent_without_login(monkeypatch):
    server = _Server()
    server.access = "nf-sk-scoped"
    monkeypatch.setenv("NF_API_KEY", "nf-sk-scoped")
    provider = nexusflow_auth.NexusFlowTokenProvider(
        nexusflow_auth.ProviderConfig(
            base_url="http://127.0.0.1:18080",
            auth_mode="api_key",
            api_key_ref="env:NF_API_KEY",
        ),
        opener=server,
    )

    assert provider.request("GET", "http://127.0.0.1:18080/v1/voices/audit")
    assert server.login_count == 0
    assert server.calls == [
        ("GET", "/v1/voices/audit", "Bearer nf-sk-scoped"),
    ]


def test_service_account_login_and_token_are_memory_only(monkeypatch):
    server = _Server()
    clock = _Clock()
    provider = _service_provider(server, clock, monkeypatch)

    assert provider.request("GET", "http://127.0.0.1:18080/v1/me")
    assert server.login_count == 1
    assert server.calls == [
        ("POST", "/v1/auth/login", ""),
        ("GET", "/v1/me", "Bearer access-1"),
    ]
    rendered = repr(provider)
    assert "password-not-for-logs" not in rendered
    assert "access-1" not in rendered
    assert "refresh-1" not in rendered


def test_preemptive_refresh_uses_expires_in_and_skew(monkeypatch):
    server = _Server()
    server.expires_in = 60
    clock = _Clock()
    provider = _service_provider(server, clock, monkeypatch, skew=20)

    provider.request("GET", "http://127.0.0.1:18080/v1/me")
    clock.advance(39)
    provider.request("GET", "http://127.0.0.1:18080/v1/me")
    assert server.refresh_count == 0

    clock.advance(2)
    provider.request("GET", "http://127.0.0.1:18080/v1/me")
    assert server.refresh_count == 1
    assert server.login_count == 1


def test_concurrent_requests_share_one_login(monkeypatch):
    server = _Server()
    server.login_delay = 0.05
    clock = _Clock()
    provider = _service_provider(server, clock, monkeypatch)
    barrier = threading.Barrier(8)
    failures: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            provider.request("GET", "http://127.0.0.1:18080/v1/me")
        except Exception as exc:  # noqa: BLE001
            failures.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not failures
    assert server.login_count == 1
    assert server.resource_count == 8


def test_concurrent_expiry_shares_one_refresh(monkeypatch):
    server = _Server()
    server.expires_in = 40
    server.refresh_delay = 0.05
    clock = _Clock()
    provider = _service_provider(server, clock, monkeypatch, skew=20)
    provider.request("GET", "http://127.0.0.1:18080/v1/me")
    clock.advance(30)
    barrier = threading.Barrier(6)
    failures: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            provider.request("GET", "http://127.0.0.1:18080/v1/me")
        except Exception as exc:  # noqa: BLE001
            failures.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert not failures
    assert server.login_count == 1
    assert server.refresh_count == 1


def test_401_refreshes_and_retries_exactly_once(monkeypatch):
    server = _Server()
    server.reject_resource = 1
    clock = _Clock()
    provider = _service_provider(server, clock, monkeypatch)

    assert provider.request("GET", "http://127.0.0.1:18080/v1/me")
    assert server.login_count == 1
    assert server.refresh_count == 1
    assert server.resource_count == 2


def test_second_401_fails_closed(monkeypatch):
    server = _Server()
    server.reject_always = True
    clock = _Clock()
    provider = _service_provider(server, clock, monkeypatch)

    with pytest.raises(nexusflow_auth.NexusFlowUnauthorized):
        provider.request("GET", "http://127.0.0.1:18080/v1/me")
    assert server.login_count == 1
    assert server.refresh_count == 1
    assert server.resource_count == 2


def test_missing_secret_fails_closed_without_network(tmp_path):
    calls = []

    def opener(request, _timeout):
        calls.append(request.full_url)
        return _Response()

    provider = nexusflow_auth.NexusFlowTokenProvider(
        nexusflow_auth.ProviderConfig(
            base_url="http://127.0.0.1:18080",
            auth_mode="auto",
            api_key_ref="env:NF_MISSING_API_KEY",
            username_ref="env:NF_MISSING_USERNAME",
            password_ref="env:NF_MISSING_PASSWORD",
            local_secret_file=str(tmp_path / "missing.env"),
        ),
        opener=opener,
    )

    with pytest.raises(nexusflow_auth.NexusFlowSecretError, match="NF_MISSING"):
        provider.request("GET", "http://127.0.0.1:18080/v1/me")
    assert calls == []


def test_secret_store_supports_ignored_local_file_bytes(tmp_path):
    secret_file = tmp_path / "nexusflow.local.env"
    secret_file.write_text(
        "NEXUSFLOW_API_KEY=nf-sk-local\nNEXUSFLOW_TENANT_ID=tenant-local\n",
        encoding="utf-8",
    )
    store = nexusflow_auth.SecretStore()

    assert store.read(f"dotenv:{secret_file}#NEXUSFLOW_API_KEY") == "nf-sk-local"
    assert store.read_local_file(str(secret_file))["NEXUSFLOW_TENANT_ID"] == "tenant-local"


def test_log_redaction_removes_headers_passwords_and_tokens():
    unsafe = (
        'Authorization: Bearer nf-sk-secret password="do-not-log" '
        '{"access_token":"access-secret","refresh_token":"refresh-secret"}'
    )
    safe = nexusflow_auth.redact_sensitive(unsafe)
    for secret in (
        "nf-sk-secret",
        "do-not-log",
        "access-secret",
        "refresh-secret",
    ):
        assert secret not in safe
    assert "<redacted>" in safe

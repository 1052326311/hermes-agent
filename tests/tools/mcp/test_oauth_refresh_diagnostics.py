"""Refresh diagnostics expose protocol codes without echoing token endpoint data (#165491)."""

import asyncio
import json
import logging

import httpx
import pytest
from mcp.shared.auth import OAuthClientMetadata, OAuthToken

from tools.mcp.auth.coordinator import HermesMCPOAuthProvider
from tools.mcp.auth.storage import HermesTokenStorage, acquire_refresh_fence, release_refresh_fence


def _provider(home):
    storage = HermesTokenStorage("diagnostic", hermes_home=home)
    provider = HermesMCPOAuthProvider(
        server_url="https://mcp.example.test/mcp",
        client_metadata=OAuthClientMetadata(redirect_uris=["http://127.0.0.1/callback"]),
        storage=storage,
    )
    return provider, storage


@pytest.mark.parametrize("status,payload,code", [
    (400, {"error": "invalid_request"}, "invalid_request"),
    (401, {"error": "invalid_client"}, "invalid_client"),
    (400, {"error": "invalid_grant"}, "invalid_grant"),
    (403, {"error": "unauthorized_client"}, "unauthorized_client"),
    (400, {"error": "unsupported_grant_type"}, "unsupported_grant_type"),
    (400, {"error": "invalid_scope"}, "invalid_scope"),
    (400, {"error": "invalid_target"}, "invalid_target"),
    (500, {"error": "server_error"}, "server_error"),
    (503, {"error": "temporarily_unavailable"}, "temporarily_unavailable"),
    (400, {"error": "provider-secret-access"}, None),
    (400, {"error": "invalid_grant\nprovider-secret-refresh"}, None),
    (400, {"error": ["invalid_grant"]}, None),
    (400, {"error": {"code": "invalid_grant"}}, None),
    (400, {"error": None}, None),
    (429, {"message": "provider-secret-access"}, None),
    (400, ["invalid_grant"], None),
    (400, "invalid_grant", None),
    (403, b"<h1>provider-secret-access</h1>", None),
    (400, b'{"error": "invalid_grant",', None),
    (400, b'\xff{"error":"invalid_grant"}', None),
    (400, b"[" * 2000 + b"]" * 2000, None),
])
def test_refresh_failure_logs_only_recognized_codes(hermes_home, caplog, status, payload, code):
    provider, storage = _provider(hermes_home.path)
    if isinstance(payload, dict):
        payload = {**payload, "error_description": "provider-secret-access provider-secret-refresh\nforged log",
                   "access_token": "provider-secret-access", "refresh_token": "provider-secret-refresh"}
    content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    response = httpx.Response(status, content=content)
    original = OAuthToken(access_token="provider-secret-access", token_type="Bearer", expires_in=3600,
                          refresh_token="provider-secret-refresh")

    async def handle():
        await storage.set_tokens(original)
        provider.context.current_tokens = original
        await provider._hermes_acquire_refresh_fence()
        with caplog.at_level(logging.WARNING, logger="tools.mcp.auth.coordinator"):
            assert await provider._handle_refresh_response(response) is False
        assert provider.context.current_tokens is None
        assert (await storage.get_tokens()).refresh_token == original.refresh_token
        assert provider._hermes_fence is None
        fd = await acquire_refresh_fence(storage._tokens_path(), timeout=0)
        release_refresh_fence(fd)

    asyncio.run(handle())
    suffix = f" ({code})" if code else ""
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [
        f"Token refresh failed: {status}{suffix}"]
    assert "provider-secret" not in caplog.text
    assert "forged log" not in caplog.text


@pytest.mark.parametrize("outcome", ["success", "peer-rotation", "malformed-success"])
def test_diagnostics_preserve_refresh_state_transitions(hermes_home, caplog, outcome):
    provider, storage = _provider(hermes_home.path)
    original = OAuthToken(access_token="fixture-original", token_type="Bearer", expires_in=3600,
                          refresh_token="fixture-refresh", scope="mcp:read")
    responses = {
        "success": httpx.Response(201, json={"access_token": "fixture-new", "token_type": "Bearer", "expires_in": 3600}),
        "peer-rotation": httpx.Response(400, json={"error": "invalid_grant", "error_description": "private-response"}),
        "malformed-success": httpx.Response(200, content=b"not a token: private-response"),
    }
    expected_token = {"success": "fixture-new", "peer-rotation": "fixture-peer", "malformed-success": None}

    async def handle():
        await storage.set_tokens(original)
        provider.context.current_tokens = original
        provider.context.update_token_expiry(original)
        await provider._hermes_acquire_refresh_fence()
        if outcome == "peer-rotation":
            await storage.set_tokens(OAuthToken(access_token="fixture-peer", token_type="Bearer", expires_in=3600,
                                               refresh_token="fixture-peer-refresh", scope="mcp:read"))
        with caplog.at_level(logging.INFO, logger="tools.mcp.auth.coordinator"):
            assert await provider._handle_refresh_response(responses[outcome]) is (outcome != "malformed-success")
        current = provider.context.current_tokens
        assert getattr(current, "access_token", None) == expected_token[outcome]
        assert provider._hermes_fence is None
        persisted = await storage.get_tokens()
        if outcome == "success":
            assert persisted.access_token == "fixture-new"
            assert persisted.refresh_token == original.refresh_token
            assert persisted.scope == original.scope
        if outcome == "peer-rotation":
            assert current.refresh_token == persisted.refresh_token == "fixture-peer-refresh"
            assert "Token refresh failed: 400 (invalid_grant)" in caplog.text
            assert "Recovered a peer-rotated refresh token" in caplog.text

    asyncio.run(handle())
    assert "private-response" not in caplog.text

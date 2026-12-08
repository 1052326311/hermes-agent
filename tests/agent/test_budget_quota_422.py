"""Structured quota failures on HTTP 422 rotate the real credential pool (#166122)."""

import json

import httpx
import openai
import pytest

from agent.error_classifier import FailoverReason, classify_api_error


@pytest.mark.parametrize("payload,reason", [
    ({"type": "budget_exceeded", "code": "422", "message": "ExceededBudget: Key over 3h budget"}, "billing"),
    ({"type": "budget_exceeded", "code": 422}, "billing"),
    ({"type": "BUDGET_EXCEEDED", "code": "422"}, "billing"),
    ({"code": "budget_exceeded"}, "billing"),
    ({"code": "insufficient_quota"}, "billing"),
    ({"type": "insufficient_credits", "code": "422"}, "billing"),
    ({"code": "terminal_quota_exhausted"}, "billing"),
    ({"type": "validation_error", "message": "invalid token budget parameter"}, "format_error"),
    ({"type": "invalid_request_error", "message": "request budget exceeds model context"}, "format_error"),
    ({"type": ["budget_exceeded"], "code": "422"}, "format_error"),
    ({"type": {"code": "budget_exceeded"}, "code": "422"}, "format_error"),
    ({"type": "validation_error", "message": "invalid JSON body"}, "format_error"),
    ({"message": "image cannot be decoded"}, "format_error"),
    ({"message": "invalid png image"}, "image_corrupt"),
    ({"message": "image too large"}, "image_too_large"),
    ({"message": "tool message content must be a string"}, "multimodal_tool_content_unsupported"),
    ({"message": "`inputs` tokens + `max_new_tokens` must be <= 8192"}, "context_overflow"),
])
@pytest.mark.parametrize("nested", [True, False])
def test_structured_422_billing_precedes_request_shape(payload, reason, nested):
    body = {"error": payload} if nested else payload
    response = httpx.Response(422, request=httpx.Request("POST", "http://127.0.0.1/v1/chat/completions"), json=body)
    error = openai.UnprocessableEntityError("HTTP 422", response=response, body=body)
    classified = classify_api_error(error, provider="custom")
    assert classified.reason == FailoverReason(reason)
    assert classified.should_rotate_credential is (reason == "billing")


@pytest.mark.parametrize("field", ["type", "code"])
def test_budget_failure_rotates_then_keeps_the_healthy_route(hermes_home, fake_llm, field):
    from agent.credential_pool import load_pool
    from hermes_cli.auth import read_credential_pool, write_credential_pool
    from run_agent import AIAgent
    from tests.fakes.fake_llm_provider import Raw, Text

    write_credential_pool("custom", [
        {"id": "first", "label": "first", "auth_type": "api_key", "priority": 0,
         "source": "manual:first", "access_token": "fixture-first", "base_url": fake_llm.base_url},
        {"id": "second", "label": "second", "auth_type": "api_key", "priority": 1,
         "source": "manual:second", "access_token": "fixture-second", "base_url": fake_llm.base_url},
    ])
    pool = load_pool("custom")
    assert pool.select().id == "first"
    error = {"type": "budget_exceeded", "code": "422", "message": "ExceededBudget: Key over 3h budget"}
    if field == "code":
        error = {"code": "budget_exceeded", "message": "credential quota spent"}
    fake_llm.push(Raw(json.dumps({"error": error}), status=422), Text("recovered"), Text("next turn"))
    agent = AIAgent(provider="custom", base_url=fake_llm.base_url, api_key="fixture-first", model="fake-model",
                    credential_pool=pool, enabled_toolsets=["terminal"], quiet_mode=True,
                    skip_memory=True, skip_context_files=True, skip_background_review=True)
    try:
        result = agent.run_conversation("Answer this fixture request")
        assert result["final_response"] == "recovered", result
        following = agent.run_conversation("Answer again", conversation_history=result["messages"])
        assert following["final_response"] == "next turn", following
        assert [r["auth"] for r in fake_llm.requests if r["kind"] == "main"] == [
            "Bearer fixture-first", "Bearer fixture-second", "Bearer fixture-second"]
        assert agent.base_url.rstrip("/") == fake_llm.base_url.rstrip("/")
        assert agent.provider == "custom"
        persisted = {entry["id"]: entry for entry in read_credential_pool("custom")}
        assert persisted["first"]["last_status"] == "exhausted"
        assert persisted["first"]["last_error_code"] == 422
        assert persisted["first"]["last_error_reason"] == error["code"]
        assert load_pool("custom").select().id == "second"
    finally:
        agent.close()

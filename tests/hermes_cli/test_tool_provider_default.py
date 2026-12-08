"""Provider picker defaults preserve active selections before trying stored keys (#165860)."""

from types import SimpleNamespace

import pytest


def _row(marker, value, key=None, **extra):
    return {"name": value or "Local", marker: value, "env_vars": [{"key": key}] if key else [], **extra}


@pytest.mark.parametrize("rows,config,expected", [
    pytest.param(
        [_row("web_backend", "firecrawl", "FIRECRAWL_API_KEY"), _row("web_backend", "tavily", "TAVILY_API_KEY")],
        {"web": {"backend": "tavily"}}, 1, id="web"),
    pytest.param(
        [_row("web_backend", "firecrawl", "FIRECRAWL_API_KEY"),
         _row("web_backend", "exa", "EXA_API_KEY", web_tier="paid"), _row("web_backend", "exa", web_tier="free")],
        {"web": {"backend": "exa", "provider_tier": {"exa": "free"}}}, 2, id="explicit-free-tier"),
    pytest.param(
        [_row("tts_provider", "openai", "OPENAI_API_KEY"), _row("tts_provider", "edge")],
        {"tts": {"provider": "edge"}}, 1, id="keyless-tts"),
    pytest.param(
        [_row("stt_provider", "groq", "GROQ_API_KEY"), _row("stt_provider", "local")],
        {}, 1, id="implicit-local-stt"),
    pytest.param(
        [_row("browser_provider", "browserbase", "BROWSERBASE_API_KEY"), _row("browser_provider", "local")],
        {"browser": {"cloud_provider": "local"}}, 1, id="local-browser"),
    pytest.param(
        [_row("browser_provider", "browserbase", "BROWSERBASE_API_KEY"),
         _row("browser_provider", "local", browser_engine="auto"),
         _row("browser_provider", "local", browser_engine="lightpanda")],
        {"browser": {"cloud_provider": "local", "engine": "lightpanda"}}, 2, id="browser-engine"),
    pytest.param(
        [_row("image_gen_plugin_name", "krea", "KREA_API_KEY"), _row("image_gen_plugin_name", "fal", "FAL_KEY")],
        {"image_gen": {"provider": "fal"}}, 1, id="image-plugin"),
    pytest.param(
        [_row("video_gen_plugin_name", "fal", "FAL_KEY"), _row("video_gen_plugin_name", "xai")],
        {"video_gen": {"provider": "xai"}}, 1, id="video-plugin"),
    pytest.param(
        [_row("web_backend", "firecrawl", "FIRECRAWL_API_KEY"),
         _row("web_backend", "firecrawl", managed_nous_feature="web")],
        {"web": {"backend": "nous"}}, 1, id="managed-web"),
    pytest.param(
        [_row("web_backend", "tavily", "TAVILY_API_KEY"), _row("web_backend", "firecrawl", "FIRECRAWL_API_KEY"),
         _row("web_backend", "exa", "EXA_API_KEY")],
        {"web": {"search_backend": "firecrawl", "extract_backend": "exa"}}, 1, id="first-active-capability"),
    pytest.param(
        [_row("web_backend", "firecrawl", "MISSING_API_KEY"), _row("web_backend", "tavily", "TAVILY_API_KEY"),
         _row("web_backend", "exa", "EXA_API_KEY")], {}, 1, id="first-ready-fallback"),
    pytest.param(
        [_row("web_backend", "firecrawl", "MISSING_API_KEY"), _row("web_backend", "tavily", "MISSING_API_KEY")],
        {}, 0, id="no-active-or-ready"),
    pytest.param(
        [{**_row("web_backend", "firecrawl", "FIRECRAWL_API_KEY"),
          "env_vars": [{"key": "FIRECRAWL_API_KEY"}, {"key": "MISSING_API_KEY"}]},
         _row("web_backend", "tavily", "TAVILY_API_KEY")], {}, 1, id="all-keys-required"),
    pytest.param(
        [_row("web_backend", "firecrawl", "MISSING_API_KEY"), _row("web_backend", "exa"),
         _row("web_backend", "tavily", "TAVILY_API_KEY")], {}, 2, id="no-key-is-not-credential-fallback"),
])
def test_active_selection_precedes_credential_fallback(monkeypatch, rows, config, expected):
    from hermes_cli import tools_config
    from hermes_cli.tools_config_providers import _detect_active_provider_index

    for row in rows:
        for var in row["env_vars"]:
            if var["key"] != "MISSING_API_KEY":
                monkeypatch.setenv(var["key"], "fixture-key")

    def features(_config, *, force_fresh=False):
        assert force_fresh is True
        return SimpleNamespace(features={"web": SimpleNamespace(managed_by_nous=True)})

    monkeypatch.setattr(tools_config, "get_nous_subscription_features", features)
    assert _detect_active_provider_index(rows, config, force_fresh=True) == expected


@pytest.mark.parametrize("backend,tier,key", [
    ("tavily", None, "TAVILY_API_KEY"), ("tavily", None, None),
    ("exa", "free", "EXA_API_KEY"), ("exa", "paid", "EXA_API_KEY"),
])
def test_accepting_web_default_preserves_persisted_runtime_route(monkeypatch, backend, tier, key):
    from hermes_cli import tools_config
    from hermes_cli import tools_config_providers
    from hermes_cli.config import load_config, save_config, save_env_value
    from tools.web_tools import _get_extract_backend, _get_search_backend

    save_env_value("FIRECRAWL_API_KEY", "fixture-firecrawl")
    if key:
        save_env_value(key, "fixture-active")
    web = {"backend": backend, "keyless_rescue": False}
    if tier:
        web["provider_tier"] = {backend: tier}
    save_config({"web": web})
    config = load_config()
    monkeypatch.setattr(tools_config, "get_nous_subscription_features", lambda *a, **kw: SimpleNamespace(
        account_info=None, nous_auth_present=False, features={}))
    selected = []

    def accept_default(_question, choices, default=0):
        selected.append(choices[default])
        return default

    monkeypatch.setattr(tools_config, "_prompt_choice", accept_default)
    monkeypatch.setattr(tools_config_providers, "_prompt", lambda *a, **kw: "")
    tools_config._configure_toolset("web", config)
    save_config(config)

    persisted = load_config()["web"]
    assert persisted["backend"] == backend
    assert selected[0].lower().startswith(backend)
    assert _get_search_backend() == _get_extract_backend() == backend
    if tier:
        assert persisted["provider_tier"][backend] == tier

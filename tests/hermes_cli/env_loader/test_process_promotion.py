"""Private source hydration must not suppress process publication (regression for #162191)."""

import os
from collections import Counter

import pytest

from agent import secret_scope
from agent.secret_sources import registry
from agent.secret_sources.base import FetchResult, SecretSource
from hermes_cli import env_loader
from tools.mcp.config import _interpolate_env_vars


class ProfileSource(SecretSource):
    name = "promotion"
    label = "Promotion test source"

    def __init__(self):
        self.calls = Counter()

    def fetch(self, cfg, home_path):
        self.calls[home_path] += 1
        return FetchResult(secrets={"PROMOTION_TEST_KEY": f"{home_path.name}-value"})


@pytest.fixture
def source(tmp_path, monkeypatch):
    env_loader.reset_secret_source_cache()
    registry._reset_registry_for_tests()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # Register an undo even when the key starts absent: production writes os.environ directly.
    monkeypatch.setenv("PROMOTION_TEST_KEY", "initial")
    monkeypatch.delenv("PROMOTION_TEST_KEY")
    scope_token = secret_scope.set_secret_scope(None)
    multiplex_token = secret_scope.set_multiplex_context(False)
    plugin_source = ProfileSource()
    assert registry.register_source(plugin_source)
    yield plugin_source
    secret_scope.reset_multiplex_context(multiplex_token)
    secret_scope.reset_secret_scope(scope_token)
    env_loader.reset_secret_source_cache()
    registry._reset_registry_for_tests()


def configure(home):
    home.mkdir(exist_ok=True)
    (home / "config.yaml").write_text(
        "secrets:\n  promotion:\n    enabled: true\n", encoding="utf-8"
    )


@pytest.mark.parametrize("profile_first", [True, False])
@pytest.mark.parametrize("existing", [None, "shell", "dotenv"])
def test_both_load_orders_publish_for_unscoped_mcp(
    tmp_path, monkeypatch, source, profile_first, existing
):
    configure(tmp_path)
    if existing == "shell":
        monkeypatch.setenv("PROMOTION_TEST_KEY", "shell-value")
    elif existing == "dotenv":
        (tmp_path / ".env").write_text(
            "PROMOTION_TEST_KEY=dotenv-value\n", encoding="utf-8"
        )
    expected = f"{existing}-value" if existing else f"{tmp_path.name}-value"

    if profile_first:
        env_loader.hydrate_profile_secret_sources(tmp_path)
        assert os.environ.get("PROMOTION_TEST_KEY") == (
            "shell-value" if existing == "shell" else None
        )
    env_loader.load_hermes_dotenv(hermes_home=tmp_path)
    snapshot = env_loader.hydrate_profile_secret_sources(tmp_path)
    env_loader.load_hermes_dotenv(hermes_home=tmp_path)

    assert snapshot["PROMOTION_TEST_KEY"] == expected
    assert _interpolate_env_vars({"Authorization": "Bearer ${PROMOTION_TEST_KEY}"}) == {
        "Authorization": f"Bearer {expected}"
    }
    assert source.calls[tmp_path] == (2 if profile_first else 1)


@pytest.mark.parametrize("reset_all", [False, True])
def test_reset_allows_promotion_again_without_republishing_sibling(
    tmp_path, monkeypatch, source, reset_all
):
    sibling = tmp_path / "sibling"
    configure(tmp_path)
    configure(sibling)
    env_loader.load_hermes_dotenv(hermes_home=tmp_path)
    sibling_snapshot = env_loader.hydrate_profile_secret_sources(sibling)

    env_loader.reset_secret_source_cache(None if reset_all else tmp_path)
    assert env_loader.get_secret_source_values(sibling) == (
        {} if reset_all else sibling_snapshot
    )
    monkeypatch.delenv("PROMOTION_TEST_KEY")
    env_loader.hydrate_profile_secret_sources(tmp_path)
    assert "PROMOTION_TEST_KEY" not in os.environ
    env_loader.load_hermes_dotenv(hermes_home=tmp_path)

    assert (
        _interpolate_env_vars("Bearer ${PROMOTION_TEST_KEY}")
        == f"Bearer {tmp_path.name}-value"
    )
    assert source.calls[tmp_path] == 3
    assert env_loader.hydrate_profile_secret_sources(sibling) == sibling_snapshot
    assert source.calls[sibling] == (2 if reset_all else 1)

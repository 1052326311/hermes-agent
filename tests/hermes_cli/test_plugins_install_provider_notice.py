"""``hermes plugins install`` tells the truth about a provider plugin the operator did not enable.

Provider discovery loads a user plugin whose manifest declares ``kind: model-provider`` without a
``plugins.enabled`` entry (documented in the model-provider plugin guide), and ``hermes plugins list``
shows it as enabled. The install line for such a plugin says it is active and how to turn it off,
instead of "installed but not enabled". Every other plugin, and every enabled install, prints what it
printed before; nothing is written to ``plugins.disabled``.
"""

from __future__ import annotations

import os
import json
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import plugins_cmd
from tests.pm.test_plugin_survival_contract import _uv_available, admission_env

pytestmark = pytest.mark.skipif(not _uv_available(), reason="uv not on PATH")

_PROVIDER_SOURCE = textwrap.dedent(
    """
    from providers import register_provider
    from providers.base import ProviderProfile

    register_provider(ProviderProfile(name="{name}", aliases=(), base_url="acp://{name}",
                                      auth_type="external_process"))
    """
)


def _clear_provider_caches():
    import providers

    providers._REGISTRY.clear()
    providers._ALIASES.clear()
    providers._PROVIDER_LIST_CACHE = None
    providers._discovered = False
    for mod in list(sys.modules):
        if mod.startswith(("plugins.model_providers", "_hermes_user_provider")):
            del sys.modules[mod]


@pytest.fixture
def world(admission_env):  # health: allow F811 -- pytest injects the imported admission_env fixture by parameter name
    _root, home = admission_env
    _clear_provider_caches()
    yield home
    _clear_provider_caches()


def _git_repo(path: Path, name: str, *, provider: bool) -> Path:
    path.mkdir(parents=True)
    kind = "kind: model-provider\n" if provider else ""
    (path / "plugin.yaml").write_text(f"name: {name}\nversion: 0.1.0\n{kind}", encoding="utf-8")
    source = _PROVIDER_SOURCE.format(name=name) if provider else "def register(ctx):\n    pass\n"
    (path / "__init__.py").write_text(source, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}}
    for args in (("init", "-q"), ("add", "."),
                 ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "fixture")):
        subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True, timeout=30)
    return path


def _old_line(name: str) -> str:
    return f"Plugin installed but not enabled. Run `hermes plugins enable {name}` to activate."


def _new_line(name: str) -> str:
    return ("Plugin installed. Provider plugins are active without an entry in plugins.enabled; "
            f"`hermes plugins disable {name}` turns it off.")


def _install(repo: Path, capsys, **flags) -> str:
    # --yes-deps and --no-deps are mutually exclusive on the command line, so pass only one of them.
    plugins_cmd.cmd_install(repo.as_uri(), yes_deps=not flags.get("no_deps"), allow_removed=True, **flags)
    return " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("flags", [{"enable": False}, {"enable": None}, {"enable": None, "no_deps": True}])
def test_a_provider_plugin_left_unenabled_is_reported_as_active(world, tmp_path, capsys, flags):
    repo = _git_repo(tmp_path / "src", "noticeprov", provider=True)
    config_before = (world / "config.yaml").read_bytes()

    out = _install(repo, capsys, **flags)

    assert _new_line("noticeprov") in out
    assert "installed but not enabled" not in out
    assert (world / "config.yaml").read_bytes() == config_before  # nothing enabled, nothing disabled
    _clear_provider_caches()
    import providers
    assert providers.get_provider_profile("noticeprov") is not None  # the line matches what loads


@pytest.mark.parametrize("provider,disabled,accept", [(True, False, False), (True, True, False),
                                                    (False, False, False), (True, True, True)])
@pytest.mark.parametrize("linked_home", [False, True])
@pytest.mark.require_symlinks
def test_install_explains_effective_activation_before_the_enable_decision(
    world, tmp_path, capsys, monkeypatch, provider, disabled, accept, linked_home,
):
    """#164782: declining the prompt must not conceal an already active provider."""
    if disabled:
        from hermes_cli.config import atomic_config_write

        atomic_config_write(world / "config.yaml", {"plugins": {"enabled": [], "disabled": ["noticeprov"]}})
    if linked_home:
        alias = tmp_path / "linked-home"
        alias.symlink_to(world, target_is_directory=True)
        monkeypatch.setenv("HERMES_HOME", str(alias))
    before = (world / "config.yaml").read_bytes()
    repo = _git_repo(tmp_path / "src", "noticeprov", provider=provider)
    monkeypatch.setattr(plugins_cmd, "_is_tty", lambda: True)
    decisions = []

    def decide(prompt):
        displayed = " ".join(capsys.readouterr().out.split())
        if provider and not disabled:
            assert "Model provider 'noticeprov' is active even if you answer no." in displayed
            assert "`hermes plugins disable noticeprov` turns it off." in displayed
        elif provider:
            assert "disabled via plugins.disabled. Answering yes re-enables it." in displayed
        else:
            assert "Model provider" not in displayed
        assert "Plugin installed" not in displayed
        decisions.append(prompt)
        return accept

    monkeypatch.setattr(plugins_cmd, "_ask_yes", decide)
    after = _install(repo, capsys, enable=None)

    assert decisions == ["  Enable 'noticeprov' now? [y/N]: "]
    if accept:
        assert "✓ Plugin noticeprov enabled." in after
        assert "noticeprov" not in plugins_cmd._get_disabled_set()
    else:
        assert (world / "config.yaml").read_bytes() == before
        assert (_new_line("noticeprov") if provider and not disabled else _old_line("noticeprov")) in after
    _clear_provider_caches()
    import providers

    assert (providers.get_provider_profile("noticeprov") is not None) == (provider and (not disabled or accept))


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.require_symlinks
def test_linked_provider_tree_keeps_its_activation_status(world, tmp_path, monkeypatch, capsys, nested):
    """Resolving a home must not turn a plugin's own external symlink into a foreign path."""
    repo = _git_repo(tmp_path / "external", "noticeprov", provider=True)
    parent = world / "plugins" / "model-providers" if nested else world / "plugins"
    parent.mkdir(parents=True, exist_ok=True)
    (parent / "noticeprov").symlink_to(repo, target_is_directory=True)
    alias = tmp_path / "linked-home"
    alias.symlink_to(world, target_is_directory=True)
    monkeypatch.setenv("HERMES_HOME", str(alias))
    plugins_cmd.cmd_list(SimpleNamespace(enabled=False, user=True, no_bundled=True, plain=False, json=True))
    rows = json.loads(capsys.readouterr().out)
    assert next(row for row in rows if row["name"] == "noticeprov")["status"] == "enabled"
    import providers

    assert providers.get_provider_profile("noticeprov") is not None


def test_an_ordinary_plugin_left_unenabled_prints_the_same_line_as_before(world, tmp_path, capsys):
    repo = _git_repo(tmp_path / "src", "noticeplain", provider=False)

    out = _install(repo, capsys, enable=False)

    assert _old_line("noticeplain") in out
    assert "Provider plugins are active" not in out


def test_a_provider_plugin_listed_in_plugins_disabled_keeps_the_not_enabled_line(world, tmp_path, capsys):
    import hermes_yaml as yaml
    config = yaml.safe_load((world / "config.yaml").read_text(encoding="utf-8")) or {}
    config.setdefault("plugins", {})["disabled"] = ["noticeprov"]
    (world / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    repo = _git_repo(tmp_path / "src", "noticeprov", provider=True)

    out = _install(repo, capsys, enable=False)

    assert _old_line("noticeprov") in out
    assert "Provider plugins are active" not in out


def test_an_enabled_provider_install_prints_what_it_printed_before(world, tmp_path, capsys):
    repo = _git_repo(tmp_path / "src", "noticeprov", provider=True)

    out = _install(repo, capsys, enable=True)

    assert "✓ Plugin noticeprov enabled." in out
    assert "installed but not enabled" not in out
    assert "Provider plugins are active" not in out

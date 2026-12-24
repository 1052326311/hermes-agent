"""Checkpoint store pruning rides the gateway housekeeping tick, not the constructor.

Its ``git gc`` repacks the whole store (tens of seconds on a GB store); run at construction it
delayed the control socket, adapters and the code_sha stamp, so the first restart of the day (the
``hermes update`` one) looked hung and failed fleet verification.
"""

import asyncio
import logging
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

import gateway.run as gateway_run
from tests.waiting import wait_until


def test_gateway_housekeeping_runs_the_checkpoint_prune(monkeypatch):
    import agent.checkpoints.maintenance as cm

    calls = []
    stop = threading.Event()

    def prune():
        calls.append(True)
        stop.set()

    monkeypatch.setattr(cm, "auto_prune_from_config", prune)

    gateway_run._start_gateway_housekeeping(stop, interval=0)

    assert calls == [True]


def test_slow_prune_does_not_hold_cron_delivery_or_start_overlapping_prunes(monkeypatch):
    """Regression for #175156: a queued result reaches the adapter while Git is still busy."""
    import agent.checkpoints.maintenance as cm
    from cron import delivery_queue, scheduler
    from gateway.config import Platform

    entered, release, delivered, next_heartbeat = (threading.Event() for _ in range(4))
    calls, heartbeats = [], []

    def prune():
        calls.append(threading.current_thread())
        entered.set()
        release.wait(30)

    def heartbeat():
        heartbeats.append(True)
        if len(heartbeats) > 1:
            next_heartbeat.set()

    class Discord:
        async def send(self, chat_id, content, metadata=None):
            delivered.set()
            return {"success": True, "message_id": "checkpoint-prune-probe"}

    monkeypatch.setattr(cm, "auto_prune_from_config", prune)
    monkeypatch.setattr(gateway_run, "_write_runtime_status_quiet", heartbeat)
    monkeypatch.setattr(scheduler, "load_config", lambda: {"cron": {"wrap_response": False}})
    stop, loop = threading.Event(), asyncio.new_event_loop()
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    housekeeper = threading.Thread(
        target=gateway_run._start_gateway_housekeeping, args=(stop,),
        kwargs={"adapters": {Platform.DISCORD: Discord()}, "loop": loop, "interval": 1}, daemon=True)
    loop_thread.start()
    housekeeper.start()
    try:
        assert entered.wait(5), "checkpoint prune did not start"
        delivery_queue.enqueue("checkpoint-prune-delivery", {
            "id": "job", "name": "reminder", "deliver": "discord:channel"}, "hello")
        assert delivered.wait(5), "slow checkpoint prune held up the queued cron result"
        assert wait_until(lambda: delivery_queue.get_status("checkpoint-prune-delivery")["status"] == "delivered")
        assert next_heartbeat.wait(5), "slow prune held up the next runtime heartbeat"
        assert len(calls) == 1, "successive ticks started overlapping checkpoint prunes"
        assert not release.is_set()
    finally:
        stop.set()
        release.set()
        housekeeper.join(5)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(5)
        loop.close()
    assert not housekeeper.is_alive()
    assert not calls[0].is_alive()


@pytest.mark.parametrize("stop_during_prune", [False, True])
def test_checkpoint_worker_owns_profile_scope_and_shutdown(
    tmp_path, monkeypatch, caplog, stop_during_prune,
):
    """A worker binds each served home; stopping drains finitely and skips subsequent profiles."""
    import agent.checkpoints.maintenance as cm
    from agent.secret_scope import get_secret, set_multiplex_active
    from hermes_constants import get_hermes_home

    launch, secondary = tmp_path / "launch", tmp_path / "secondary"
    for home, value in ((launch, "launch-value"), (secondary, "secondary-value")):
        home.mkdir()
        (home / "config.yaml").write_text("{}\n", encoding="utf-8")
        (home / ".env").write_text(f"CHECKPOINT_SCOPE_PROBE={value}\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(launch))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(gateway_run, "_multiplex_profile_homes", lambda _config: [
        ("default", launch), ("secondary", secondary)])
    entered, release, second = (threading.Event() for _ in range(3))
    seen, workers = [], []

    def prune():
        seen.append((get_hermes_home(), get_secret("CHECKPOINT_SCOPE_PROBE")))
        workers.append(threading.current_thread())
        if len(seen) == 1:
            entered.set()
            release.wait(30)
        else:
            second.set()

    monkeypatch.setattr(cm, "auto_prune_from_config", prune)
    stop = threading.Event()
    runner = SimpleNamespace(config=SimpleNamespace(multiplex_profiles=True))
    housekeeper = threading.Thread(
        target=gateway_run._start_gateway_housekeeping, args=(stop,),
        kwargs={"interval": 60, "runner": runner}, daemon=True)
    set_multiplex_active(True)
    housekeeper.start()
    try:
        assert entered.wait(5)
        if stop_during_prune:
            with caplog.at_level(logging.WARNING):
                stop.set()
                housekeeper.join(6)
            assert not housekeeper.is_alive(), "shutdown waited for an unbounded checkpoint prune"
            assert any("Checkpoint prune still running" in r.getMessage() for r in caplog.records)
            release.set()
        else:
            release.set()
            assert second.wait(5)
        workers[0].join(5)
        assert not workers[0].is_alive()
        expected = [(launch, "launch-value")]
        if not stop_during_prune:
            expected.append((secondary, "secondary-value"))
        assert seen == expected
        assert get_hermes_home() == launch
    finally:
        stop.set()
        release.set()
        housekeeper.join(5)
        if workers:
            workers[0].join(5)
        set_multiplex_active(False)

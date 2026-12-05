"""Legacy turn-budget normalization and display formatting."""

import sys
from typing import Any

# Unlimited budgets retain the integer contract across env bridges and comparisons.
TURN_LIMIT_UNLIMITED = sys.maxsize


def normalize_max_turns_config(config: dict[str, Any]) -> dict[str, Any]:
    """Move legacy root-level ``max_turns`` under ``agent`` without adding an absent section."""
    config = dict(config)
    agent_config = dict(config.get("agent") or {})
    if "max_turns" in config and "max_turns" not in agent_config:
        agent_config["max_turns"] = config["max_turns"]
    if agent_config or "agent" in config:
        config["agent"] = agent_config
    config.pop("max_turns", None)
    return config


def turn_limit_label(limit: int) -> str:
    """How a resolved turn limit reads on screen."""
    return "unlimited" if limit == TURN_LIMIT_UNLIMITED else str(limit)

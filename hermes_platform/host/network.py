"""Uncached IPv4 route and interface facts for the control host."""

from __future__ import annotations

import socket

import psutil


def primary_ipv4_address() -> str | None:
    """Ask the kernel for a route's source address without sending a packet."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("10.255.255.255", 1))
            return probe.getsockname()[0]
    except OSError:
        return None


def interface_ipv4_addresses() -> frozenset[str]:
    """IPv4 addresses currently assigned to interfaces that are up."""
    active = {name for name, status in psutil.net_if_stats().items() if status.isup}
    return frozenset(
        address.address
        for name, addresses in psutil.net_if_addrs().items()
        if name in active
        for address in addresses
        if address.family == socket.AF_INET
    )

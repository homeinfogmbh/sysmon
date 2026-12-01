"""Iperf3 speed measuring."""

from __future__ import annotations
from ipaddress import IPv4Address, IPv6Address
from json import loads
from subprocess import PIPE, run
from typing import Any, Optional, Union


__all__ = ["iperf3"]


def iperf3(
    host: Union[IPv4Address, IPv6Address, str],
    *,
    reverse: bool = False,
    duration: Optional[int] = None,
    connect_timeout: Optional[int] = None,
    timeout: Optional[int] = None,
) -> dict[str, Any]:
    """Return the transmission speed.

    If duration is set, run the test for that many seconds
    instead of iperf3's default of 10 seconds.
    connect_timeout is in seconds (iperf3's --connect-timeout takes ms).
    On failure, CalledProcessError carries iperf3's error message in stderr.
    """

    command = ["/usr/bin/iperf3", "-c", str(host), "-J"]

    if duration is not None:
        command += ["-t", str(duration)]

    if connect_timeout is not None:
        command += ["--connect-timeout", str(connect_timeout * 1000)]

    if reverse:
        command.append("-R")

    return loads(
        run(
            command, check=True, stdout=PIPE, stderr=PIPE, text=True, timeout=timeout
        ).stdout
    )

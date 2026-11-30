"""iperf speed measurement."""

from contextlib import nullcontext
from subprocess import CalledProcessError, TimeoutExpired
from typing import Any, Optional

from hwdb import System

from sysmon.iperf3 import iperf3


__all__ = ["measure_speed", "set_semaphore"]


# All tests share cthulhu's uplink. Too many at once measure the link instead
# of the terminals (a single fast terminal reaches ~780 Mbit/s). The check pool
# passes a multiprocessing.Semaphore to every worker via set_semaphore().
_SEMAPHORE: Optional[Any] = None


def set_semaphore(semaphore: Optional[Any]) -> None:
    """Limit concurrent iperf3 runs across worker processes (Pool initializer)."""

    global _SEMAPHORE  # pylint: disable=global-statement
    _SEMAPHORE = semaphore


# The default 10-second test at line speed moved about 30 MB per terminal
# and ~70 GB per night across all terminals; 3 seconds cuts that by ~70 %.
# A byte cap (-n) is not used: with -R, iperf3 3.9 hangs until the timeout.
IPERF_DURATION = 3  # seconds
IPERF_TIMEOUT = 15  # seconds


def measure_speed(
    system: System, *, reverse: bool = False, timeout: Optional[int] = IPERF_TIMEOUT
) -> Optional[int]:
    """Measure the up- or download speed of the system in kbps."""

    # The wait for a free slot does not count against the iperf3 timeout.
    with _SEMAPHORE if _SEMAPHORE is not None else nullcontext():
        try:
            result = iperf3(
                system.ip_address,
                reverse=reverse,
                duration=IPERF_DURATION,
                timeout=timeout,
            )
        except (CalledProcessError, TimeoutExpired):
            return None

    return round(result["end"]["streams"][0]["receiver"]["bits_per_second"] / 1024)

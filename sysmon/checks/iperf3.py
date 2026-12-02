"""iperf speed measurement."""

from contextlib import nullcontext
from json import JSONDecodeError, loads
from subprocess import CalledProcessError, TimeoutExpired, run
from time import sleep
from typing import Any, Optional

from hwdb import System

from sysmon.checks.ssh import SSH_CAPABLE_OSS, get_ssh_command
from sysmon.config import LOGGER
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
IPERF_CONNECT_TIMEOUT = 5  # seconds
IPERF_TIMEOUT = 15  # seconds
RETRY_DELAY = 2  # seconds
SSH_TIMEOUT = 10  # seconds

# Errors that mean the iperf3 server on the terminal is stuck. It (3.x, no
# idle timeout) stays "busy" for good once a client vanished mid-test, and
# wedged servers pile up CLOSE-WAIT sockets; only a restart of iperf3.service
# frees them. Seen on 2026-12-01: "server is busy" (1829) and timeouts with
# CLOSE-WAIT sockets (703); both measured fine after a restart. Timeouts and
# "0 bit/s" are flagged as stuck in _run_once().
# Not listed on purpose: "unable to send control message: Bad file
# descriptor". iperf3 3.9 reports it whenever it cannot connect at all:
# connection refused (service stopped, no "tcp dport 5201 accept" rule in the
# nftables chain "terminals", as on 156 and 1101 on 2026-12-01) and also the
# --connect-timeout on a lossy or flapping line (2149, 2185 on 2026-12-02).
# A restart cannot fix either, so it is only retried.
SERVER_STUCK = ("server is busy",)


class IperfFailed(Exception):
    """One failed iperf3 run, with iperf3's error message."""

    def __init__(self, reason: str, *, server_stuck: bool):
        super().__init__(reason)
        self.reason = reason
        self.server_stuck = server_stuck


def _error_message(error: CalledProcessError) -> str:
    """Return iperf3's error message from stderr or the JSON on stdout."""

    try:
        message = loads(error.stdout or "").get("error")
    except (JSONDecodeError, AttributeError):
        message = None

    return (message or (error.stderr or "").strip() or f"exit {error.returncode}")[
        :200
    ]


def _run_once(system: System, *, reverse: bool, timeout: Optional[int]) -> int:
    """Run iperf3 once and return the receiver's speed in kbps."""

    try:
        result = iperf3(
            system.ip_address,
            reverse=reverse,
            duration=IPERF_DURATION,
            connect_timeout=IPERF_CONNECT_TIMEOUT,
            timeout=timeout,
        )
    except TimeoutExpired:
        # Killing the client mid-test is what leaves the server "busy".
        raise IperfFailed(f"timeout after {timeout} s", server_stuck=True) from None
    except CalledProcessError as error:
        reason = _error_message(error)
        stuck = any(text in reason.lower() for text in SERVER_STUCK)
        raise IperfFailed(reason, server_stuck=stuck) from None

    try:
        kbps = round(result["end"]["streams"][0]["receiver"]["bits_per_second"] / 1024)
    except (KeyError, IndexError, TypeError):
        raise IperfFailed(
            f"no result: {result.get('error', 'missing end.streams')}",
            server_stuck=False,
        ) from None

    if kbps == 0:
        # Seen on 23041: 12 s for "0 bit/s", and the server was wedged after.
        raise IperfFailed("0 bit/s received", server_stuck=True)

    return kbps


def restart_server(system: System) -> bool:
    """Restart iperf3.service on the system via SSH."""

    if system.operating_system not in SSH_CAPABLE_OSS:
        return False

    # get_ssh_command() ends with the remote command /usr/bin/true.
    command = get_ssh_command(system, user="root", timeout=SSH_TIMEOUT)[:-1] + [
        "systemctl restart iperf3.service"
    ]

    try:
        run(command, check=True, capture_output=True, timeout=SSH_TIMEOUT + 5)
    except (CalledProcessError, TimeoutExpired) as error:
        LOGGER.warning("iperf3 server restart failed for system %i: %s", system.id, error)
        return False

    LOGGER.info("Restarted iperf3 server on system %i", system.id)
    return True


def measure_speed(
    system: System, *, reverse: bool = False, timeout: Optional[int] = IPERF_TIMEOUT
) -> Optional[int]:
    """Measure the up- or download speed of the system in kbps.

    A failed run is retried once. If the iperf3 server on the system is
    stuck or not listening, it is restarted via SSH before the retry;
    other errors (e.g. "control socket has closed unexpectedly") are
    usually transient and only get a short pause.
    """

    direction = "upload" if reverse else "download"

    # The wait for a free slot does not count against the iperf3 timeout.
    with _SEMAPHORE if _SEMAPHORE is not None else nullcontext():
        try:
            return _run_once(system, reverse=reverse, timeout=timeout)
        except IperfFailed as failure:
            LOGGER.warning(
                "iperf3 %s failed for system %i: %s",
                direction,
                system.id,
                failure.reason,
            )

            if not failure.server_stuck or not restart_server(system):
                sleep(RETRY_DELAY)
            else:
                sleep(1)  # Give the restarted server time to listen.

        try:
            return _run_once(system, reverse=reverse, timeout=timeout)
        except IperfFailed as failure:
            LOGGER.warning(
                "iperf3 %s retry failed for system %i: %s",
                direction,
                system.id,
                failure.reason,
            )
            return None

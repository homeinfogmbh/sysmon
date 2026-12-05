"""Blacklist generation and loading."""

from datetime import datetime
from json import dump, load
from os import fsync
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterator

from peewee import Case, Expression, Function, ModelSelect, fn

from his import Account

from sysmon.config import MAX_RETENTION, MIN_DOWNLOAD
from sysmon.enumerations import SuccessFailedUnsupported
from sysmon.functions import get_authenticated_systems
from sysmon.orm import CheckResults


__all__ = [
    "generate_blacklist",
    "load_blacklist",
    "authorized_blacklist",
    "get_blacklist",
]


BLACKLIST = Path("/tmp/sysmon-blacklist.json")
THRESHOLD = 0.8


def generate_blacklist() -> None:
    """Generates the blacklist.

    Writes to a temporary file and renames it, so that concurrent readers
    never see an empty or half-written blacklist.
    """

    blacklist = list(get_blacklist(datetime.now() - MAX_RETENTION))

    with NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=BLACKLIST.parent,
        prefix=f".{BLACKLIST.name}.",
        delete=False,
    ) as file:
        tmp = Path(file.name)

        try:
            dump(blacklist, file)
            file.flush()
            fsync(file.fileno())
            tmp.chmod(0o644)
        except BaseException:
            tmp.unlink()
            raise

    tmp.replace(BLACKLIST)


def load_blacklist() -> set[int]:
    """Loads the systems from the blacklist."""

    if not BLACKLIST.exists():
        generate_blacklist()

    with BLACKLIST.open("r", encoding="utf-8") as file:
        return set(load(file))


def authorized_blacklist(account: Account) -> ModelSelect:
    """Loads the systems from the blacklist."""

    return get_authenticated_systems(load_blacklist(), account=account)


def get_blacklist(since: datetime, *, threshold: float = THRESHOLD) -> Iterator[int]:
    """Yield the IDs of systems that are offline, have a low bandwidth
    and are out of sync on more than threshold of their checked days since
    the given time.
    """

    for system, offline, low_bandwidth, out_of_sync in get_shares_by_system(since):
        if all(
            float(share) > threshold
            for share in (offline, low_bandwidth, out_of_sync)
        ):
            yield system


def get_shares_by_system(since: datetime) -> ModelSelect:
    """Return one row per system with the share of checks that were offline,
    had a low bandwidth and were out of sync, computed by the database.

    Every checked day weighs the same: the shares are first taken per system
    and day and then averaged over the days. Counting checks instead made
    the result depend on how often sysmon ran (about 5 checks a day until
    2026-11-22, about 100 since 2026-11-30), and sysmon-cleanup collapses
    old days whose checks all had the same result into one row.

    The conditions mirror CheckResults.online, CheckResults.low_bandwidth()
    and "not CheckResults.in_sync". Loading the full records instead took
    about 17 GB of RAM, mostly the logs in smartctl_full, error_log and
    chromium_log.
    """

    daily = (
        CheckResults.select(
            CheckResults.system.alias("system"),
            fn.COUNT(CheckResults.id).alias("total"),
            count_if(
                (CheckResults.icmp_request == False)  # pylint: disable=C0121
                | (CheckResults.ssh_login == SuccessFailedUnsupported.FAILED)
            ).alias("offline"),
            count_if(
                CheckResults.download.is_null()
                | (CheckResults.download < MIN_DOWNLOAD)
            ).alias("low_bandwidth"),
            count_if(
                CheckResults.in_sync.is_null()
                | (CheckResults.in_sync == False)  # pylint: disable=C0121
            ).alias("out_of_sync"),
        )
        .where(CheckResults.timestamp > since)
        .group_by(CheckResults.system, fn.DATE(CheckResults.timestamp))
        .alias("daily")
    )
    return (
        CheckResults.select(
            daily.c.system,
            fn.AVG(daily.c.offline / daily.c.total),
            fn.AVG(daily.c.low_bandwidth / daily.c.total),
            fn.AVG(daily.c.out_of_sync / daily.c.total),
        )
        .from_(daily)
        .group_by(daily.c.system)
        .tuples()
    )


def count_if(condition: Expression) -> Function:
    """Count the rows that match the condition."""

    return fn.SUM(Case(None, [(condition, 1)], 0))

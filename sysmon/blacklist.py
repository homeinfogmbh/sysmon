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
    and are out of sync in more than threshold of their checks since the
    given time.
    """

    for system, total, offline, low_bandwidth, out_of_sync in get_counts_by_system(
        since
    ):
        if all(
            int(count) / total > threshold
            for count in (offline, low_bandwidth, out_of_sync)
        ):
            yield system


def get_counts_by_system(since: datetime) -> ModelSelect:
    """Return one row per system with its total number of checks and the
    number of checks that were offline, had a low bandwidth and were out of
    sync, counted by the database.

    The conditions mirror CheckResults.online, CheckResults.low_bandwidth()
    and "not CheckResults.in_sync". Loading the full records instead took
    about 17 GB of RAM, mostly the logs in smartctl_full, error_log and
    chromium_log.
    """

    return (
        CheckResults.select(
            CheckResults.system,
            fn.COUNT(CheckResults.id),
            count_if(
                (CheckResults.icmp_request == False)  # pylint: disable=C0121
                | (CheckResults.ssh_login == SuccessFailedUnsupported.FAILED)
            ),
            count_if(
                CheckResults.download.is_null()
                | (CheckResults.download < MIN_DOWNLOAD)
            ),
            count_if(
                CheckResults.in_sync.is_null()
                | (CheckResults.in_sync == False)  # pylint: disable=C0121
            ),
        )
        .where(CheckResults.timestamp > since)
        .group_by(CheckResults.system)
        .tuples()
    )


def count_if(condition: Expression) -> Function:
    """Count the rows that match the condition."""

    return fn.SUM(Case(None, [(condition, 1)], 0))

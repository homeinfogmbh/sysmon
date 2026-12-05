"""Records cleanup: retention and daily rollup of old check results."""

from argparse import ArgumentParser, Namespace
from datetime import date, datetime, time, timedelta
from logging import INFO, basicConfig, getLogger
from typing import Iterator, NamedTuple

from sysmon.config import LOG_FORMAT, MAX_RETENTION, MIN_DOWNLOAD, MIN_UPLOAD
from sysmon.orm import CheckResults


__all__ = ["main", "rollup", "rollup_day"]


LOGGER = getLogger("sysmon-cleanup")
ROLLUP_AFTER = timedelta(days=7)
CHUNK_SIZE = 500

# A day's checks of one system are "the same result" when all of these
# columns match. Everything that evaluates past days only looks at them:
# sysmon2 (worst value of the day), smitrac, the newsletter (ICMP share per
# day), the blacklist (offline, bandwidth and sync shares per day) and
# MeanStats. Measurements such as RAM, touch events, HD values and the logs
# differ on nearly every check; of a collapsed day only the kept check's
# values remain.
STATUS_COLUMNS = (
    "icmp_request",
    "ssh_login",
    "http_request",
    "application_state",
    "smart_check",
    "baytrail_freeze",
    "fsck_repair",
    "application_version",
    "efi_mount_ok",
    "root_not_ro",
    "sensors",
    "in_sync",
    "application_mode",
    "offline_since",
    "blackscreen_since",
)


class RollupResult(NamedTuple):
    """Result of rolling up one day."""

    day: date
    system_days: int
    rows: int


def remove_checks_older_than(age: timedelta, *, dry_run: bool = False) -> int:
    """Removes system checks older than the specified time."""

    return remove_checks_before(datetime.now() - age, dry_run=dry_run)


def remove_checks_before(timestamp: datetime, *, dry_run: bool = False) -> int:
    """Removes system checks older than the given timestamp."""

    condition = CheckResults.timestamp < timestamp

    if dry_run:
        return CheckResults.select().where(condition).count()

    return CheckResults.delete().where(condition).execute()


def rollup(after: timedelta = ROLLUP_AFTER, *, dry_run: bool = False) -> Iterator[RollupResult]:
    """Collapse every day older than the given age, oldest first.

    Days that were rolled up before have one row per system left or keep
    their different results, so running this again only touches new days.
    """

    end = date.today() - after
    first = CheckResults.select(CheckResults.timestamp).order_by(
        CheckResults.timestamp
    ).limit(1).scalar()

    if first is None:
        return

    day = first.date()

    while day < end:
        yield rollup_day(day, dry_run=dry_run)
        day += timedelta(days=1)


def rollup_day(day: date, *, dry_run: bool = False) -> RollupResult:
    """Collapse the system-days of the given day whose checks all had the
    same result into one row.

    The kept row is the newest check of the day with a bandwidth value, or
    the newest check if none has one, because sysmon2 shows the day's
    bandwidth from exactly that check. Days with different results are left
    as they are.
    """

    database = CheckResults._meta.database
    begin = datetime.combine(day, time())
    end = begin + timedelta(days=1)

    with database.atomic():
        groups = list(_uniform_groups(begin, end))
        expected = sum(count - 1 for _, _, count in groups)

        if dry_run or not groups:
            return RollupResult(day, len(groups), expected)

        deleted = 0

        for index in range(0, len(groups), CHUNK_SIZE):
            deleted += _delete_others(begin, end, groups[index:index + CHUNK_SIZE])

        if deleted != expected:
            raise RuntimeError(
                f"{day}: deleted {deleted} rows, expected {expected}; rolled back"
            )

    return RollupResult(day, len(groups), deleted)


def _uniform_groups(begin: datetime, end: datetime) -> Iterator[tuple[int, int, int]]:
    """Yield (system, id of the row to keep, number of rows) for every
    system with more than one check in the period and the same result in
    all of them.
    """

    table = CheckResults._meta.table_name
    key = "MD5(CONCAT_WS('|', {}, {}, {}))".format(
        ", ".join(f"QUOTE(`{column}`)" for column in STATUS_COLUMNS),
        "(`download` IS NULL OR `download` < %s)",
        "(`upload` IS NULL OR `upload` < %s)",
    )
    sql = (
        "SELECT `system`, COALESCE("
        "SUBSTRING_INDEX(GROUP_CONCAT(IF(`download` IS NOT NULL OR `upload` IS NOT NULL, `id`, NULL)"
        " ORDER BY `timestamp` DESC, `id` DESC), ',', 1), "
        "SUBSTRING_INDEX(GROUP_CONCAT(`id` ORDER BY `timestamp` DESC, `id` DESC), ',', 1)"
        "), COUNT(*) "
        f"FROM `{table}` WHERE `timestamp` >= %s AND `timestamp` < %s "
        f"GROUP BY `system` HAVING COUNT(*) > 1 AND COUNT(DISTINCT {key}) = 1"
    )
    cursor = CheckResults._meta.database.execute_sql(
        sql, (begin, end, MIN_DOWNLOAD, MIN_UPLOAD)
    )

    for system, keep, count in cursor.fetchall():
        yield int(system), int(keep), int(count)


def _delete_others(
    begin: datetime, end: datetime, groups: list[tuple[int, int, int]]
) -> int:
    """Delete all rows of the given systems in the period except the kept ones."""

    systems = [system for system, _, _ in groups]
    keep = [keep for _, keep, _ in groups]
    return (
        CheckResults.delete()
        .where(
            (CheckResults.timestamp >= begin)
            & (CheckResults.timestamp < end)
            & (CheckResults.system << systems)
            & ~(CheckResults.id << keep)
        )
        .execute()
    )


def get_args() -> Namespace:
    """Parses the CLI arguments."""

    parser = ArgumentParser(description="cleans old records")
    parser.add_argument(
        "-d",
        "--days",
        type=lambda days: timedelta(days=int(days)),
        default=MAX_RETENTION,
        help="days of records to keep",
    )
    parser.add_argument(
        "-r",
        "--rollup",
        action="store_true",
        help="collapse old days whose checks all had the same result into one row",
    )
    parser.add_argument(
        "--rollup-after",
        type=lambda days: timedelta(days=int(days)),
        default=ROLLUP_AFTER,
        metavar="DAYS",
        help="only roll up days older than this (default: 7)",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="only report what would be deleted",
    )
    return parser.parse_args()


def main() -> None:
    """Runs the program."""

    args = get_args()
    basicConfig(format=LOG_FORMAT, level=INFO)
    verb = "Would delete" if args.dry_run else "Deleted"
    LOGGER.info("Deleting records older than %s.", args.days)
    count = remove_checks_older_than(args.days, dry_run=args.dry_run)
    LOGGER.info("%s %i records.", verb, count)

    if not args.rollup:
        return

    LOGGER.info("Rolling up days older than %s.", args.rollup_after)
    system_days = rows = 0

    for result in rollup(args.rollup_after, dry_run=args.dry_run):
        if result.rows:
            LOGGER.info(
                "%s: %s %i rows of %i system-days.",
                result.day,
                verb.lower(),
                result.rows,
                result.system_days,
            )

        system_days += result.system_days
        rows += result.rows

    LOGGER.info("%s %i rows of %i system-days in total.", verb, rows, system_days)

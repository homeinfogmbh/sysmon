"""System checking."""

from datetime import datetime, date

from functools import partial
from json import dumps
from multiprocessing import Pool, Semaphore
from typing import Iterable, Optional
from requests import post
from requests.exceptions import ReadTimeout
from threading import Thread

from hwdb import System

from sysmon.config import LOGGER
from sysmon.orm import CheckResults, NewestCheckResults

from sysmon.checks.application import get_application_state
from sysmon.checks.application import get_application_version
from sysmon.checks.baytrail import get_baytrail_freeze_state
from sysmon.checks.black_screen import get_blackscreen_since
from sysmon.checks.common import get_last_check, get_sysinfo, get_application
from sysmon.checks.efi import efi_mount_ok
from sysmon.checks.icmp import check_icmp_request
from sysmon.checks.iperf3 import measure_speed, set_semaphore
from sysmon.checks.meminfo import get_ram_available
from sysmon.checks.meminfo import get_ram_free
from sysmon.checks.meminfo import get_ram_total
from sysmon.checks.offline import get_offline_since
from sysmon.checks.root_partition import check_root_not_ro
from sysmon.checks.sensors import check_system_sensors
from sysmon.checks.logs import get_chromium_log, get_disk_usage, get_error_log, get_smartctl_full, parse_hd_uptime
from sysmon.checks.smart import get_smart_results
from sysmon.checks.ssh import SSH_CAPABLE_OSS, check_ssh
from sysmon.enumerations import SuccessFailedUnsupported
from sysmon.checks.synchronization import is_in_sync
from sysmon.checks.touchscreen import count_recent_touch_events
from sysmon.config import get_config

from hwdb.enumerations import Connection

__all__ = [
    "check_system",
    "check_systems",
    "check_systems_bw_once_a_day",
    "check_system_bw_once_a_day",
    "create_check_no_bw",
]


TCP_TIMEOUT = 5  # seconds
# The workers mostly wait on network timeouts, so far more processes than
# CPU cores pay off. ~80 MB RAM each. Override in sysmon.conf: [checks] processes
DEFAULT_PROCESSES = 24


def get_processes() -> int:
    """Return the number of worker processes for the checks."""

    return get_config().getint("checks", "processes", fallback=DEFAULT_PROCESSES)


# At most this many iperf3 tests run at once across all workers, so they do
# not compete for cthulhu's uplink. Override: [checks] iperf_parallel
DEFAULT_IPERF_PARALLEL = 8


def get_pool() -> Pool:
    """Return the worker pool with a shared limit for iperf3 tests."""

    iperf_parallel = get_config().getint(
        "checks", "iperf_parallel", fallback=DEFAULT_IPERF_PARALLEL
    )
    return Pool(
        processes=get_processes(),
        initializer=set_semaphore,
        initargs=(Semaphore(iperf_parallel),),
    )


def check_systems(systems: Iterable[System], *, chunk_size: int = 10) -> None:
    """Checks the given systems."""

    with get_pool() as pool:
        try:
            pool.map(
                partial(check_system, nobwiflte=True), systems, chunksize=chunk_size
            )
        except Exception as e:
            print(e, " Exception check_system pool.map")


def check_systems_bw_once_a_day(
    systems: Iterable[System], *, chunk_size: int = 10
) -> None:
    """Checks the given systems. Bandwidth check once a day"""

    with get_pool() as pool:
        try:
            pool.map(
                partial(check_system_bw_once_a_day, nobwiflte=True),
                systems,
                chunksize=chunk_size,
            )
        except Exception as e:
            print(e, " Exception check_systems_bw_once_a_day pool.map")


def check_system(system: System, nobwiflte: Optional[bool] = False) -> CheckResults:
    try:
        """Check the given system."""
        islte = False
        try:
            if nobwiflte and system.deployment.connection == Connection.LTE:
                LOGGER.info("Checking LTE ( no bandwith test system: %i", system.id)
                islte = True
                system_check = create_check(system, nobwiflte, islte)
            else:
                LOGGER.info("Checking system: %i", system.id)
                system_check = create_check(system)
        except AttributeError:
            LOGGER.info("Checking system: %i, no connection type found", system.id)
            system_check = create_check(system)

        system_check.save()

        # delete old check and add newest check to db
        NewestCheckResults.delete().where(
            NewestCheckResults.system == system_check.system
        ).execute()
        newest_check_results = NewestCheckResults(
            system=system_check.system,
            icmp_request=system_check.icmp_request,
            ssh_login=system_check.ssh_login,
            http_request=system_check.http_request,
            application_state=system_check.application_state,
            smart_check=system_check.smart_check,
            baytrail_freeze=system_check.baytrail_freeze,
            fsck_repair=system_check.fsck_repair,
            application_version=system_check.application_version,
            efi_mount_ok=system_check.efi_mount_ok,
            download=system_check.download,
            upload=system_check.upload,
            root_not_ro=system_check.root_not_ro,
            sensors=system_check.sensors,
            in_sync=system_check.in_sync,
            recent_touch_events=system_check.recent_touch_events,
            application_mode=system_check.application_mode,
            error_log=system_check.error_log,
            chromium_log=system_check.chromium_log,
            smartctl_full=system_check.smartctl_full,
            hd_uptime=system_check.hd_uptime,
            hd_size=system_check.hd_size,
            hd_free=system_check.hd_free,
        )
        newest_check_results.offline_since = system_check.offline_since
        newest_check_results.save()
        if get_config().get("smitrac", "enabled"):
            try:
                system_to_post = System.select(cascade=True).where(System.id == system_check.system.id).get()
                data = dumps(
                    {
                        "customer": system_to_post.deployment.customer.id,
                        "system": system_to_post.id,
                        "password": get_config().get("smitrac", "apipassword"),
                    }
                )
                Thread(target=post, kwargs={"url":  get_config().get("smitrac", "url"), "data": data}, daemon=True).start()
            except Exception as e:
                print(e, "error sending check to smitrac api system ", system_check.system.id)
        return system_check
    except Exception as e:
        print(e, "exception in check_system, systemid:", system.id)


def check_system_no_bw(
    system: System, nobwiflte: Optional[bool] = False
) -> CheckResults:
    try:
        """Check the given system. No Bandwidth test"""

        system_check = create_check_no_bw(system)

        system_check.save()

        # delete old check and add newest check to db
        NewestCheckResults.delete().where(
            NewestCheckResults.system == system_check.system
        ).execute()
        newest_check_results = NewestCheckResults(
            system=system_check.system,
            icmp_request=system_check.icmp_request,
            ssh_login=system_check.ssh_login,
            http_request=system_check.http_request,
            application_state=system_check.application_state,
            smart_check=system_check.smart_check,
            baytrail_freeze=system_check.baytrail_freeze,
            fsck_repair=system_check.fsck_repair,
            application_version=system_check.application_version,
            efi_mount_ok=system_check.efi_mount_ok,
            download=system_check.download,
            upload=system_check.upload,
            root_not_ro=system_check.root_not_ro,
            sensors=system_check.sensors,
            in_sync=system_check.in_sync,
            recent_touch_events=system_check.recent_touch_events,
            application_mode=system_check.application_mode,
            error_log=system_check.error_log,
            chromium_log=system_check.chromium_log,
            smartctl_full=system_check.smartctl_full,
            hd_uptime=system_check.hd_uptime,
            hd_size=system_check.hd_size,
            hd_free=system_check.hd_free,
        )
        newest_check_results.offline_since = system_check.offline_since
        newest_check_results.save()
        if get_config().get("smitrac", "enabled"):
            try:
                system_to_post = System.select(cascade=True).where(System.id == system_check.system.id).get()
                data = dumps(
                    {
                        "customer": system_to_post.deployment.customer.id,
                        "system": system_to_post.id,
                        "password": get_config().get("smitrac", "apipassword"),
                    }
                )
                Thread(target=post, kwargs={"url":  get_config().get("smitrac", "url"), "data": data}, daemon=True).start()
            except Exception as e:
                print(e, "error sending check to smitrac api system ", system_check.system.id)
        return system_check
    except Exception as e:
        print(e, "exception in check_system, systemid:", system.id)


def check_system_bw_once_a_day(
    system: System, nobwiflte: Optional[bool] = False
) -> CheckResults:
    try:
        """Check the given system. Bandwidth test once a day"""
        islte = False
        try:
            if nobwiflte and system.deployment.connection == Connection.LTE:
                LOGGER.info("Checking LTE ( no bandwith test system: %i", system.id)
                islte = True
                system_check = create_check_bw_once_a_day(system, nobwiflte, islte)
            else:
                LOGGER.info("Checking system: %i", system.id)
                system_check = create_check_bw_once_a_day(system)
        except AttributeError:
            LOGGER.info("Checking system: %i, no connection type found", system.id)
            system_check = create_check_bw_once_a_day(system)

        system_check.save()

        # delete old check and add newest check to db
        NewestCheckResults.delete().where(
            NewestCheckResults.system == system_check.system
        ).execute()
        newest_check_results = NewestCheckResults(
            system=system_check.system,
            icmp_request=system_check.icmp_request,
            ssh_login=system_check.ssh_login,
            http_request=system_check.http_request,
            application_state=system_check.application_state,
            smart_check=system_check.smart_check,
            baytrail_freeze=system_check.baytrail_freeze,
            fsck_repair=system_check.fsck_repair,
            application_version=system_check.application_version,
            efi_mount_ok=system_check.efi_mount_ok,
            download=system_check.download,
            upload=system_check.upload,
            root_not_ro=system_check.root_not_ro,
            sensors=system_check.sensors,
            in_sync=system_check.in_sync,
            recent_touch_events=system_check.recent_touch_events,
            application_mode=system_check.application_mode,
            error_log=system_check.error_log,
            chromium_log=system_check.chromium_log,
            smartctl_full=system_check.smartctl_full,
            hd_uptime=system_check.hd_uptime,
            hd_size=system_check.hd_size,
            hd_free=system_check.hd_free,
        )
        newest_check_results.offline_since = system_check.offline_since
        newest_check_results.save()
        if get_config().get("smitrac", "enabled"):
            try:
                system_to_post = System.select(cascade=True).where(System.id == system_check.system.id).get()
                data = dumps(
                    {
                        "customer": system_to_post.deployment.customer.id,
                        "system": system_to_post.id,
                        "password": get_config().get("smitrac", "apipassword"),
                    }
                )
                Thread(target=post, kwargs={"url":  get_config().get("smitrac", "url"), "data": data}, daemon=True).start()
            except ReadTimeout:
                pass
        return system_check
    except Exception as e:
        print(e, "exception in check_system, systemid:", system.id)


def create_check(
    system: System, nobwiflte: Optional[bool] = False, islte: Optional[bool] = False
) -> CheckResults:
    """Checks a system."""

    now = datetime.now()
    try:
        http_request, sysinfo = get_sysinfo(system)
    except Exception as e:
        print(e, system.id)
    error_log = get_error_log(system)
    chromium_log = get_chromium_log(system)
    smartctl_full = get_smartctl_full(system)
    hd_uptime = parse_hd_uptime(smartctl_full)
    hd_size, hd_free = get_disk_usage(system)
    if system.ddb_os:
        if nobwiflte and islte:
            check_results = CheckResults(
                system=system,
                icmp_request=check_icmp_request(system, timeout=TCP_TIMEOUT),
                ssh_login=check_ssh(system, timeout=TCP_TIMEOUT),
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                in_sync=is_in_sync(system, now),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=get_application(system, sysinfo),
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
        else:
            check_results = CheckResults(
                system=system,
                icmp_request=check_icmp_request(system, timeout=TCP_TIMEOUT),
                ssh_login=check_ssh(system, timeout=TCP_TIMEOUT),
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                download=measure_speed(system),
                upload=measure_speed(system, reverse=True),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                in_sync=is_in_sync(system, now),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=get_application(system, sysinfo),
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
    else:
        if nobwiflte and islte:
            check_results = CheckResults(
                system=system,
                icmp_request=check_icmp_request(system, timeout=TCP_TIMEOUT),
                ssh_login=check_ssh(system, timeout=TCP_TIMEOUT),
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                ram_total=get_ram_total(sysinfo),
                ram_free=get_ram_free(sysinfo),
                ram_available=get_ram_available(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=get_application(system, sysinfo),
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
        else:
            check_results = CheckResults(
                system=system,
                icmp_request=check_icmp_request(system, timeout=TCP_TIMEOUT),
                ssh_login=check_ssh(system, timeout=TCP_TIMEOUT),
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                ram_total=get_ram_total(sysinfo),
                ram_free=get_ram_free(sysinfo),
                ram_available=get_ram_available(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                download=measure_speed(system),
                upload=measure_speed(system, reverse=True),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=get_application(system, sysinfo),
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )

    try:
        last_check = get_last_check(system)
    except CheckResults.DoesNotExist:
        last_check = None

    check_results.offline_since = get_offline_since(check_results, last_check)
    check_results.blackscreen_since = get_blackscreen_since(check_results, last_check)
    check_results.offline_since = get_offline_since(check_results, last_check)
    check_results.save()
    if get_config().get("smitrac", "enabled"):
        try:
            system_to_post = System.select(cascade=True).where(System.id == check_results.system.id).get()
            data = dumps(
                {
                    "customer": system_to_post.deployment.customer.id,
                    "system": system_to_post.id,
                    "password": get_config().get("smitrac", "apipassword"),
                }
            )
            Thread(target=post, kwargs={"url": get_config().get("smitrac", "url"), "data": data}, daemon=True).start()
        except Exception as e:
            print(e, "error sending check to smitrac api system ", system_check.system.id)
    return check_results


def create_check_no_bw(
    system: System, nobwiflte: Optional[bool] = False, islte: Optional[bool] = False
) -> CheckResults:
    """Checks a system."""

    now = datetime.now()
    try:
        http_request, sysinfo = get_sysinfo(system)
    except Exception as e:
        print(e, system.id)
    error_log = get_error_log(system)
    chromium_log = get_chromium_log(system)
    smartctl_full = get_smartctl_full(system)
    hd_uptime = parse_hd_uptime(smartctl_full)
    hd_size, hd_free = get_disk_usage(system)
    if system.ddb_os:
        check_results = CheckResults(
            system=system,
            icmp_request=check_icmp_request(system, timeout=TCP_TIMEOUT),
            ssh_login=check_ssh(system, timeout=TCP_TIMEOUT),
            http_request=http_request,
            application_state=get_application_state(sysinfo),
            smart_check=get_smart_results(sysinfo),
            baytrail_freeze=get_baytrail_freeze_state(sysinfo),
            fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
            application_version=get_application_version(sysinfo),
            efi_mount_ok=efi_mount_ok(sysinfo),
            root_not_ro=check_root_not_ro(sysinfo),
            sensors=check_system_sensors(sysinfo),
            in_sync=is_in_sync(system, now),
            recent_touch_events=count_recent_touch_events(system.deployment, now),
            application_mode=get_application(system, sysinfo),
            error_log=error_log,
            chromium_log=chromium_log,
            smartctl_full=smartctl_full,
            hd_uptime=hd_uptime,
            hd_size=hd_size,
            hd_free=hd_free,
        )
    else:
        check_results = CheckResults(
            system=system,
            icmp_request=check_icmp_request(system, timeout=TCP_TIMEOUT),
            ssh_login=check_ssh(system, timeout=TCP_TIMEOUT),
            http_request=http_request,
            application_state=get_application_state(sysinfo),
            smart_check=get_smart_results(sysinfo),
            baytrail_freeze=get_baytrail_freeze_state(sysinfo),
            fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
            application_version=get_application_version(sysinfo),
            ram_total=get_ram_total(sysinfo),
            ram_free=get_ram_free(sysinfo),
            ram_available=get_ram_available(sysinfo),
            efi_mount_ok=efi_mount_ok(sysinfo),
            root_not_ro=check_root_not_ro(sysinfo),
            sensors=check_system_sensors(sysinfo),
            recent_touch_events=count_recent_touch_events(system.deployment, now),
            application_mode=get_application(system, sysinfo),
            error_log=error_log,
            chromium_log=chromium_log,
            smartctl_full=smartctl_full,
            hd_uptime=hd_uptime,
            hd_size=hd_size,
            hd_free=hd_free,
        )

    try:
        last_check = get_last_check(system)
    except CheckResults.DoesNotExist:
        last_check = None
    if last_check is not None:
        check_results.upload = last_check.upload
        check_results.download = last_check.download
    check_results.save()

    NewestCheckResults.delete().where(
        NewestCheckResults.system == check_results.system
    ).execute()
    newest_check_results = NewestCheckResults(
        system=check_results.system,
        icmp_request=check_results.icmp_request,
        ssh_login=check_results.ssh_login,
        http_request=check_results.http_request,
        application_state=check_results.application_state,
        smart_check=check_results.smart_check,
        baytrail_freeze=check_results.baytrail_freeze,
        fsck_repair=check_results.fsck_repair,
        application_version=check_results.application_version,
        efi_mount_ok=check_results.efi_mount_ok,
        download=check_results.download,
        upload=check_results.upload,
        root_not_ro=check_results.root_not_ro,
        sensors=check_results.sensors,
        in_sync=check_results.in_sync,
        recent_touch_events=check_results.recent_touch_events,
        application_mode=check_results.application_mode,
        error_log=check_results.error_log,
        chromium_log=check_results.chromium_log,
        smartctl_full=check_results.smartctl_full,
        hd_uptime=check_results.hd_uptime,
        hd_size=check_results.hd_size,
        hd_free=check_results.hd_free,
    )
    newest_check_results.offline_since = check_results.offline_since
    newest_check_results.save()
    if get_config().get("smitrac", "enabled"):
        try:
            system_to_post = System.select(cascade=True).where(System.id == check_results.system.id).get()
            data = dumps(
                {
                    "customer": system_to_post.deployment.customer.id,
                    "system": system_to_post.id,
                    "password": get_config().get("smitrac", "apipassword"),
                }
            )
            Thread(target=post, kwargs={"url": get_config().get("smitrac", "url"), "data": data}, daemon=True).start()
        except Exception as e:
            print(e,"error sending check to smitrac api system ", check_results.system.id)

    return check_results


def _missed_bandwidth_round(last_check: CheckResults, current: CheckResults) -> bool:
    """Return True if the system was offline at its last check and is back now.

    Copying today's values would keep such a system without bandwidth until
    the next night (seen 2026-12-02: 22 systems offline at midnight, online
    later). It is measured once; that check is online, so later checks copy
    its result, even if the measurement failed.

    "Online" must be CheckResults.online (ping and SSH), the same test that
    sets offline_since. The looser "ping or HTTP" of the check itself made
    systems with a broken sshd (1238) count as back on every round, so they
    were measured every round.
    """

    return (
        current.online
        and last_check.offline_since is not None
        and last_check.download is None
        and last_check.upload is None
    )


def create_check_bw_once_a_day(
    system: System,
    nobwiflte: Optional[bool] = False,
    islte: Optional[bool] = False,
    *,
    fresh_bandwidth: bool = False,
) -> CheckResults:
    """Check the given system. Bandwidth Check once a day

    With fresh_bandwidth=True (manual check), iperf3 always runs instead of
    reusing today's measurement; offline and LTE systems are still skipped.
    """
    now = datetime.now()
    # Ping first. An unreachable system used to wait out every single
    # timeout (HTTP 15 s, four SSH log fetches 10 s each, SSH login 5 s,
    # iperf3 2 x 15 s): ~80 s per offline system and check run.
    icmp_request = check_icmp_request(system, timeout=TCP_TIMEOUT)
    http_request, sysinfo = SuccessFailedUnsupported.UNSUPPORTED, {}
    try:
        http_request, sysinfo = get_sysinfo(
            system, timeout=15 if icmp_request else TCP_TIMEOUT
        )
    except Exception as e:
        print(e, system.id)
    # Offline = neither ping nor HTTP answers. Skip everything that would only
    # time out; the stored values are the same the timeouts produced before.
    offline = not icmp_request and http_request is not SuccessFailedUnsupported.SUCCESS
    if offline:
        LOGGER.info("System offline, skipping SSH and bandwidth: %i", system.id)
        error_log = chromium_log = smartctl_full = None
        hd_size, hd_free = None, None
        ssh_login = (
            SuccessFailedUnsupported.FAILED
            if system.operating_system in SSH_CAPABLE_OSS
            else SuccessFailedUnsupported.UNSUPPORTED
        )
        application_mode = False
    else:
        error_log = get_error_log(system)
        chromium_log = get_chromium_log(system)
        smartctl_full = get_smartctl_full(system)
        hd_size, hd_free = get_disk_usage(system)
        ssh_login = check_ssh(system, timeout=TCP_TIMEOUT)
        application_mode = get_application(system, sysinfo)
    hd_uptime = parse_hd_uptime(smartctl_full)
    if system.ddb_os:
        if nobwiflte and islte:
            check_results = CheckResults(
                system=system,
                icmp_request=icmp_request,
                ssh_login=ssh_login,
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                in_sync=is_in_sync(system, now),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=application_mode,
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
        else:
            check_results = CheckResults(
                system=system,
                icmp_request=icmp_request,
                ssh_login=ssh_login,
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                in_sync=is_in_sync(system, now),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=application_mode,
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
    else:
        if nobwiflte and islte:
            check_results = CheckResults(
                system=system,
                icmp_request=icmp_request,
                ssh_login=ssh_login,
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                ram_total=get_ram_total(sysinfo),
                ram_free=get_ram_free(sysinfo),
                ram_available=get_ram_available(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=application_mode,
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
        else:
            check_results = CheckResults(
                system=system,
                icmp_request=icmp_request,
                ssh_login=ssh_login,
                http_request=http_request,
                application_state=get_application_state(sysinfo),
                smart_check=get_smart_results(sysinfo),
                baytrail_freeze=get_baytrail_freeze_state(sysinfo),
                fsck_repair=sysinfo.get("cmdline", {}).get("fsck.repair"),
                application_version=get_application_version(sysinfo),
                ram_total=get_ram_total(sysinfo),
                ram_free=get_ram_free(sysinfo),
                ram_available=get_ram_available(sysinfo),
                efi_mount_ok=efi_mount_ok(sysinfo),
                root_not_ro=check_root_not_ro(sysinfo),
                sensors=check_system_sensors(sysinfo),
                recent_touch_events=count_recent_touch_events(system.deployment, now),
                application_mode=application_mode,
                error_log=error_log,
                chromium_log=chromium_log,
                smartctl_full=smartctl_full,
                hd_uptime=hd_uptime,
                hd_size=hd_size,
                hd_free=hd_free,
            )
    try:
        last_check = get_last_check(system)
    except CheckResults.DoesNotExist:
        last_check = None

    """If last check is from today no bandwidth check"""
    if nobwiflte and islte:
        # No bandwidth test over LTE (data volume). Checked first so that
        # values measured earlier today are not copied over either.
        check_results.download = None
        check_results.upload = None
    elif (
        not fresh_bandwidth
        and (last_check is not None)
        # Compare with the date this check is stored under, not the start
        # time (now): a check started at 23:59 and saved at 00:00 would
        # otherwise copy yesterday's values into the new day (1222 on
        # 2026-12-02). Full dates, so a check from a month ago never matches.
        and (last_check.timestamp.date() == check_results.timestamp.date())
        and not _missed_bandwidth_round(last_check, check_results)
    ):
        check_results.upload = last_check.upload
        check_results.download = last_check.download
        LOGGER.info("Use Bandwidth check from last check for System: %i", system.id)
    elif offline:
        # iperf3 would only time out and return None for both directions.
        check_results.download = None
        check_results.upload = None
    else:
        # sysmon is the iperf3 client: without -R it sends to the system,
        # i.e. it measures the system's download (as in the checks above).
        check_results.download = measure_speed(system)
        check_results.upload = measure_speed(system, reverse=True)
        LOGGER.info("New Bandwidth check for System: %i", system.id)

    check_results.offline_since = get_offline_since(check_results, last_check)
    check_results.blackscreen_since = get_blackscreen_since(check_results, last_check)
    return check_results

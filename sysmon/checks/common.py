"""Common functions."""

from pathlib import Path
from re import fullmatch
from typing import Any, Optional

from requests import ConnectionError, ReadTimeout, Timeout

from subprocess import CalledProcessError, TimeoutExpired
from requests.exceptions import ConnectTimeout


from urllib3.exceptions import ReadTimeoutError
from hwdb import System

from sysmon.enumerations import SuccessFailedUnsupported
from sysmon.orm import CheckResults

import requests

__all__ = [
    "extract_package_version",
    "get_last_check",
    "get_sysinfo",
    "get_application",
]


REPO_DIR = Path("/srv/http/de/homeinfo/mirror/prop/pacman")


def extract_package_version(regex: str, *, repo: Path = REPO_DIR) -> str:
    """Extracts the package version."""

    for file in repo.iterdir():
        if match := fullmatch(regex, file.name):
            return match.group(1)

    raise ValueError("Could not determine any package version.")


def get_last_check(system: System) -> CheckResults:
    """Returns the last check of the given system."""

    return (
        CheckResults.select()
        .where(CheckResults.system == system)
        .order_by(CheckResults.timestamp.desc())
        .get()
    )


def get_sysinfo(
    system: System, *, timeout: int = 15
) -> tuple[SuccessFailedUnsupported, dict[str, Any]]:
    """Returns the system info dict per HTTP request."""

    try:
        response = system.sysinfo(timeout=timeout)
    except (ConnectionError, ReadTimeout, Timeout, ReadTimeoutError):
        return SuccessFailedUnsupported.UNSUPPORTED, {}

    if response.status_code != 200:
        return SuccessFailedUnsupported.FAILED, {}
    temp_return = response.json()
    if system.ddb_os:
        temp_return["application"] = dict()
        temp_return["application"]["name"] = "DDBOS"
        # One HTTP request; .json() parses again, so mode and unit stay
        # separate objects as before.
        application = system.application()
        temp_return["application"]["mode"] = application.json()
        temp_return["application"]["unit"] = application.json()
        temp_return["application"]["package"] = "DDBOS"
        temp_return["application"]["version"] = "DDBOS 1"

    return SuccessFailedUnsupported.SUCCESS, temp_return


def get_application(system: System, sysinfo: Optional[dict[str, Any]] = None):
    """returns the application mode

    For DDBOS systems get_sysinfo() already fetched the application;
    reuse it from sysinfo instead of requesting it again.
    """
    if system.ddb_os and sysinfo:
        try:
            return sysinfo["application"]["mode"]
        except (KeyError, TypeError):
            pass

    try:
        application = system.application()
        result = application.json()
    except Exception:
        return False
    if system.ddb_os:
        return result
    else:
        return result["mode"]

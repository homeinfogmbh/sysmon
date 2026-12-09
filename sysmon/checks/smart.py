"""S.M.A.R.T. related checks."""

from json import JSONDecodeError, loads
from typing import Any, Optional

from sysmon.enumerations import SuccessFailedUnsupported


__all__ = ["get_smart_results", "get_emmc_health"]


# eMMC wear indicators (JEDEC EXT_CSD), as the kernel shows them in
# /sys/block/mmcblkN/device/:
#   life_time     DEVICE_LIFE_TIME_EST_TYP_A/B, 0x01 = 0-10 % of the rated
#                 erase cycles used ... 0x0A = 90-100 %, 0x0B = exceeded.
#   pre_eol_info  reserved blocks: 0x01 normal, 0x02 warning (80 % used),
#                 0x03 urgent.
EMMC_LIFE_TIME_FAILED = 0x0A
EMMC_PRE_EOL_FAILED = 0x02


def _hex(value: str) -> Optional[int]:
    try:
        return int(value, 16)
    except (TypeError, ValueError):
        return None


def get_emmc_health(smartctl_full: Optional[str]) -> Optional[SuccessFailedUnsupported]:
    """Evaluate the eMMC wear document that get_smartctl_full() stores for
    systems whose root disk is eMMC (no SMART). None if it is no such document.
    """

    if not smartctl_full:
        return None

    try:
        emmc = loads(smartctl_full)["emmc"]
    except (JSONDecodeError, ValueError, KeyError, TypeError):
        return None

    life = [v for v in map(_hex, str(emmc.get("life_time", "")).split()) if v]
    pre_eol = _hex(str(emmc.get("pre_eol_info", "")))

    if (pre_eol or 0) >= EMMC_PRE_EOL_FAILED or max(life, default=0) >= EMMC_LIFE_TIME_FAILED:
        return SuccessFailedUnsupported.FAILED

    if pre_eol == 0x01 or life:
        return SuccessFailedUnsupported.SUCCESS

    return SuccessFailedUnsupported.UNSUPPORTED


def get_smart_results(
    sysinfo: dict[str, Any], smartctl_full: Optional[str] = None
) -> SuccessFailedUnsupported:
    """Returns the SMART test results.

    Systems booting from eMMC have no SMART; there the wear values of the
    eMMC (see get_emmc_health()) decide instead.
    """

    if not (results := sysinfo.get("smartctl")):
        if (emmc := get_emmc_health(smartctl_full)) is not None:
            return emmc

        return SuccessFailedUnsupported.UNSUPPORTED

    if all(result is not None and result.lstrip() == "PASSED" for result in results.values()):
        return SuccessFailedUnsupported.SUCCESS

    return SuccessFailedUnsupported.FAILED

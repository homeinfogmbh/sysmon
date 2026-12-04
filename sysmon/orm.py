"""ORM models."""

from __future__ import annotations
from datetime import date, datetime
from typing import Any, Container

from peewee import JOIN
from peewee import BooleanField
from peewee import CharField
from peewee import DateField
from peewee import DateTimeField
from peewee import ForeignKeyField
from peewee import IntegerField
from peewee import ModelSelect
from peewee import SmallIntegerField
from peewee import TextField

from hwdb import Deployment, System
from mdb import Address, Company, Customer
from notificationlib import get_email_orm_model
from peeweeplus import (
    EnumField,
    JSONModel,
    MySQLDatabaseProxy,
    HTMLTextField,
    EMailField,
)


from sysmon.config import MIN_DOWNLOAD
from sysmon.enumerations import ApplicationState
from sysmon.enumerations import BaytrailFreezeState
from sysmon.enumerations import SuccessFailedUnsupported


__all__ = [
    "DATABASE",
    "SysmonModel",
    "CheckResults",
    "NewestCheckResults",
    "OfflineHistory",
    "UserNotificationEmail",
    "ExtraUserNotificationEmail",
    "StatisticUserNotificationEmail",
    "Warningmail",
]


DATABASE = MySQLDatabaseProxy("sysmon")


class SysmonModel(JSONModel):
    """Abstract base model for the sysmon database."""

    class Meta:
        database = DATABASE
        schema = database.database


class Warningmail(SysmonModel):
    text = HTMLTextField(null=True)
    subject = CharField()
    minsystems = IntegerField()
    minpercent = IntegerField()


class CheckResults(SysmonModel):
    """Storage container for check results."""

    class Meta:
        # As on the live table since 2026-12-04. (system, timestamp) serves
        # all per-system lookups and the foreign key, so system has no index
        # of its own. timestamp alone is for the cleanup DELETE.
        indexes = (
            (("system", "timestamp"), False),
            (("timestamp",), False),
        )

    timestamp = DateTimeField(default=datetime.now)
    system = ForeignKeyField(
        System,
        column_name="system",
        on_delete="CASCADE",
        on_update="CASCADE",
        lazy_load=False,
        index=False,
    )
    icmp_request = BooleanField()
    ssh_login = EnumField(SuccessFailedUnsupported)
    http_request = EnumField(SuccessFailedUnsupported)
    application_state = EnumField(ApplicationState)
    smart_check = EnumField(SuccessFailedUnsupported)
    baytrail_freeze = EnumField(BaytrailFreezeState)
    fsck_repair = CharField(3, null=True)
    application_version = CharField(12, null=True)
    ram_total = IntegerField(null=True)
    ram_free = IntegerField(null=True)
    ram_available = IntegerField(null=True)
    efi_mount_ok = EnumField(SuccessFailedUnsupported)
    download = IntegerField(null=True)  # kbps
    upload = IntegerField(null=True)  # kbps
    root_not_ro = EnumField(SuccessFailedUnsupported)
    sensors = EnumField(SuccessFailedUnsupported)
    in_sync = BooleanField(null=True)
    recent_touch_events = IntegerField(null=True)
    # Failed-since timestamps
    offline_since = DateTimeField(null=True)
    blackscreen_since = DateTimeField(null=True)
    application_mode = CharField(12, null=True)
    error_log = TextField(null=True)
    chromium_log = TextField(null=True)
    smartctl_full = TextField(null=True)
    hd_uptime = IntegerField(null=True)
    hd_size = IntegerField(null=True)   # MB
    hd_free = IntegerField(null=True)   # MB

    # Fields that are filled during a check but not written to this table.
    # smartctl_full was ~94 % of checkresults (about 21 KB per check, ~100
    # checks per system and day) and nothing reads it back: hd_uptime is
    # parsed from it during the check. It is kept in newestcheckresults only.
    NOT_STORED = ("smartctl_full",)

    def save(self, *args, **kwargs):
        """Save the record without the fields in NOT_STORED.

        The values stay on the instance, so the check result can still be
        copied to newestcheckresults after saving.
        """
        if self.NOT_STORED and kwargs.get("only") is None:
            kwargs["only"] = [
                field
                for field in self._meta.sorted_fields
                if field.name not in self.NOT_STORED
            ]

        return super().save(*args, **kwargs)

    @classmethod
    def select(
        cls, *args, cascade: bool = False, skip: Container[str] = ()
    ) -> ModelSelect:
        """Selects records.

        When cascading, the fields named in skip are not loaded. They are None
        on the resulting records, which therefore must not be saved.
        """
        if not cascade:
            return super().select(*args)

        lpt_address = Address.alias()
        fields = [field for field in cls._meta.sorted_fields if field.name not in skip]
        return (
            super()
            .select(
                *fields,
                System,
                Deployment,
                Customer,
                Company,
                Address,
                lpt_address,
                *args,
            )
            .join(System)
            .join(
                Deployment,
                on=System.deployment == Deployment.id,
                join_type=JOIN.LEFT_OUTER,
            )
            .join(Customer, join_type=JOIN.LEFT_OUTER)
            .join(Company, join_type=JOIN.LEFT_OUTER)
            .join_from(
                Deployment,
                Address,
                on=Deployment.address == Address.id,
                join_type=JOIN.LEFT_OUTER,
            )
            .join_from(
                Deployment,
                lpt_address,
                on=Deployment.lpt_address == lpt_address.id,
                join_type=JOIN.LEFT_OUTER,
            )
        )

    @property
    def online(self) -> bool:
        """Determines whether the system is online."""
        return (
            self.icmp_request and self.ssh_login is not SuccessFailedUnsupported.FAILED
        )

    def low_bandwidth(self, required: int = MIN_DOWNLOAD) -> bool:
        """Determine whether the system has a low bandwidth."""
        if self.download is None:
            return True

        return self.download < required

    def to_json(self, *args, **kwargs) -> dict[str, Any]:
        """Return a JSON-ish dict."""
        json = super().to_json(*args, **kwargs)
        json["online"] = self.online
        json.pop("smartctlFull", None)
        json["hdUptime"] = self.hd_uptime
        json["hdSize"] = self.hd_size
        json["hdFree"] = self.hd_free
        return json


class NewestCheckResults(CheckResults):
    """Storage container for newest Check result by System."""

    class Meta:
        indexes = ()

    NOT_STORED = ()

    # One record per system: a plain index on system, as on the live table.
    system = ForeignKeyField(
        System,
        column_name="system",
        on_delete="CASCADE",
        on_update="CASCADE",
        lazy_load=False,
    )
    icmp_request = BooleanField()


class OfflineHistory(SysmonModel):
    """History entries for offline systems."""

    group = IntegerField()
    timestamp = DateField()
    offline = IntegerField()

    @classmethod
    def create_or_update(cls, group: int, timestamp: date) -> OfflineHistory:
        """Creates or updates the record for the given group and date."""
        try:
            return cls.get((cls.group == group) & (cls.timestamp == timestamp))
        except cls.DoesNotExist:
            return cls(group=group, timestamp=timestamp)

    @classmethod
    def since(cls, timestamp: date) -> ModelSelect:
        """Selects entries for the given period of time."""
        return cls.select().where(cls.timestamp >= timestamp)


class ExtraUserNotificationEmail(SysmonModel):
    """Stores emails for notifications about new messages."""

    email = EMailField(255)


class StatisticUserNotificationEmail(SysmonModel):
    """Stores emails for information about online/offline Systems Statistic monthly."""

    email = EMailField(255)


UserNotificationEmail = get_email_orm_model(
    SysmonModel,
    table_name="user_notification_email",
    subject_field=False,
    html_field=False,
)

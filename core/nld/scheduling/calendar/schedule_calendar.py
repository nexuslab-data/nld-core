import datetime
import zoneinfo

from cronsim import CronSim
from pydantic import field_validator

from nld.pydantic import NldBaseModel
from nld.scheduling.calendar.cadence import ScheduleCadence, classify_cadence
from nld.scheduling.calendar.cron import parse_portable_cron
from nld.scheduling.calendar.ticks import CronTickEvaluator, get_tick_evaluator
from nld.scheduling.scheduling_exceptions import NldSchedulingCronError
from nld.utils import PeriodCalendar, PeriodGranularity, validate_period_timezone

_EXPLAIN_ANCHOR = datetime.datetime(
    year=2001,
    month=1,
    day=1,
)
_ONE_MICROSECOND = datetime.timedelta(microseconds=1)
_PERIOD_GRANULARITIES: dict[ScheduleCadence, PeriodGranularity] = {
    ScheduleCadence.DAILY: PeriodGranularity.DAY,
    ScheduleCadence.WEEKLY: PeriodGranularity.WEEK,
    ScheduleCadence.MONTHLY: PeriodGranularity.MONTH,
}


class ScheduleCalendar(NldBaseModel):
    """The calendar of a cron: its ticks, the periods they serve, its cadence.

    ``cron`` is kept as declared (``@daily`` stays ``@daily``) and must be in
    the portable subset. ``timezone`` is the IANA zone of the environment the
    cron runs in, and ``source_task`` the id of the schedule-triggered task
    the cron comes from, so a flow-triggered task inheriting the calendar
    knows its root.

    Daylight saving follows nld's own rule, the one Kestra 2.1 applies:

    - a wall time in the spring gap is shifted forward by the length of the
      gap, so ``30 2 * * *`` in Europe/Paris runs at 03:30 on the last Sunday
      of March, and a gap runs an hourly cron once;
    - in the autumn overlap a cron ticks at the first occurrence, with the
      earlier offset, and ticks again at the second occurrence when its next
      tick comes less than two hours later: ``0 * * * *``, ``*/15 2 * * *``
      and ``30 1,2,3 * * *`` repeat, ``0 */2 * * *`` and ``30 2 * * *`` do not.

    Each tick serves a period, named by its key: the local date for a daily
    calendar (``2026-12-10``), the ISO week for a weekly one (``2026-W50``),
    the month for a monthly one (``2026-12``), and the tick's local timestamp
    for an hourly, intraday or irregular one (``2026-10-25T02:00+01:00``,
    whose offset keeps the two 02:00 of the autumn overlap apart). The time
    of day never changes a period key, so daily crons at 00:10 and 06:00
    serve the same days.

    Example:
        >>> calendar = ScheduleCalendar(cron="0 2 * * *", timezone="Europe/Paris")
        >>> tick = calendar.next_tick(
        ...     datetime.datetime.fromisoformat("2026-03-28T12:00+01:00"),
        ... )
        >>> tick.isoformat(), calendar.period_key(tick), calendar.cadence
        ('2026-03-29T03:00:00+02:00', '2026-03-29', <ScheduleCadence.DAILY: 'daily'>)
    """

    cron: str
    source_task: str | None = None
    timezone: str = "UTC"

    @field_validator("cron")
    @classmethod
    def _validate_cron(cls, value: str) -> str:
        """Refuse a cron outside the portable subset."""
        try:
            parse_portable_cron(value)
        except NldSchedulingCronError as error:
            raise ValueError(error.message) from error
        return value

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        """Refuse a timezone name that zoneinfo does not know."""
        return validate_period_timezone(value)

    @property
    def expression(self) -> str:
        """Return the 5-field expression of the cron, shortcuts rewritten."""
        return parse_portable_cron(self.cron)

    @property
    def cadence(self) -> ScheduleCadence:
        """Return the cadence of the cron, never on demand nor unknown."""
        return classify_cadence(self.expression)

    def next_tick(self, after: datetime.datetime) -> datetime.datetime:
        """Return the first tick strictly after an aware instant.

        Raises:
            ValueError: If ``after`` is naive or the cron has no tick after it.
        """
        return self._get_evaluator().next_tick(after)

    def previous_tick(self, before: datetime.datetime) -> datetime.datetime:
        """Return the last tick strictly before an aware instant.

        Raises:
            ValueError: If ``before`` is naive or the cron has no tick before it.
        """
        return self._get_evaluator().previous_tick(before)

    def ticks_between(
        self,
        start: datetime.datetime,
        end: datetime.datetime,
    ) -> list[datetime.datetime]:
        """Return the sorted ticks in the half-open range ``[start, end)``.

        Example:
            >>> ScheduleCalendar(cron="0 6 * * 1-5").ticks_between(
            ...     datetime.datetime(2026, 12, 11, tzinfo=datetime.UTC),
            ...     end=datetime.datetime(2026, 12, 15, tzinfo=datetime.UTC),
            ... )[-1].isoformat()
            '2026-12-14T06:00:00+00:00'
        """
        return self._get_evaluator().ticks_between(
            start,
            end=end,
        )

    def period_key(self, moment: datetime.datetime) -> str:
        """Return the key of the period an aware instant falls in.

        Raises:
            ValueError: If ``moment`` is naive.

        Example:
            >>> ScheduleCalendar(cron="0 0 * * 0", timezone="Europe/Paris").period_key(
            ...     datetime.datetime.fromisoformat("2026-12-13T00:00+01:00"),
            ... )
            '2026-W50'
        """
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError(f"'moment' must be timezone-aware, received {moment}")
        period_calendar = self._get_period_calendar()
        if period_calendar is None:
            return moment.astimezone(self._get_zone()).isoformat(timespec="minutes")
        return period_calendar.format_key(period_calendar.get_reference_day(moment))

    def tick_of(self, key: str) -> datetime.datetime:
        """Return the tick that serves a period key.

        Raises:
            ValueError: If the key is malformed, names a closed period (a
                Saturday for ``0 6 * * 1-5``), or a timestamp that is not a
                tick of the cron.

        Example:
            >>> ScheduleCalendar(cron="0 2 * * *", timezone="Europe/Paris").tick_of(
            ...     "2026-03-29",
            ... ).isoformat()
            '2026-03-29T03:00:00+02:00'
        """
        period_calendar = self._get_period_calendar()
        if period_calendar is not None:
            start, end = period_calendar.get_bounds(key)
            tick = self.next_tick(self._midnight(start) - _ONE_MICROSECOND)
            if tick.astimezone(datetime.UTC) >= self._midnight(end).astimezone(
                datetime.UTC
            ):
                raise ValueError(
                    f"Period '{key}' is closed: cron '{self.cron}' has no tick in it"
                )
            return tick
        moment = datetime.datetime.fromisoformat(key)
        if moment.tzinfo is None:
            raise ValueError(f"Period '{key}' must carry its UTC offset")
        tick = self.next_tick(moment - _ONE_MICROSECOND)
        if tick.astimezone(datetime.UTC) != moment.astimezone(datetime.UTC):
            raise ValueError(
                f"Period '{key}' is not a tick of cron '{self.cron}' in {self.timezone}"
            )
        return tick

    def next_period_key(self, key: str) -> str:
        """Return the key of the next period served, closed periods skipped.

        Example:
            >>> ScheduleCalendar(cron="0 6 * * 1-5").next_period_key("2026-12-11")
            '2026-12-14'
        """
        period_calendar = self._get_period_calendar()
        if period_calendar is None:
            return self.period_key(self.next_tick(self.tick_of(key)))
        _, end = period_calendar.get_bounds(key)
        return self.period_key(self.next_tick(self._midnight(end) - _ONE_MICROSECOND))

    def previous_period_key(self, key: str) -> str:
        """Return the key of the previous period served, closed periods skipped.

        Example:
            >>> ScheduleCalendar(cron="0 0 1 * *").previous_period_key("2026-01")
            '2025-12'
        """
        period_calendar = self._get_period_calendar()
        if period_calendar is None:
            return self.period_key(self.previous_tick(self.tick_of(key)))
        start, _ = period_calendar.get_bounds(key)
        return self.period_key(self.previous_tick(self._midnight(start)))

    def describe(self) -> str:
        """Describe the cron in words, with its timezone.

        Example:
            >>> ScheduleCalendar(cron="0 2 * * *", timezone="Europe/Paris").describe()
            'At 02:00 every day (Europe/Paris)'
        """
        explanation = CronSim(
            self.expression,
            dt=_EXPLAIN_ANCHOR,
        ).explain()
        return f"{explanation} ({self.timezone})"

    def is_same_schedule(self, other: "ScheduleCalendar") -> bool:
        """Whether two calendars tick at the same instants.

        Example:
            >>> ScheduleCalendar(cron="@daily").is_same_schedule(
            ...     ScheduleCalendar(cron="0 0 * * *"),
            ... )
            True
        """
        return self.timezone == other.timezone and self.expression == other.expression

    def shares_periods_with(self, other: "ScheduleCalendar") -> bool:
        """Whether the period keys of two calendars line up.

        They do in the same timezone when the crons are the same, or when both
        are daily, both weekly or both monthly: daily crons at 00:10 and 06:00
        serve the same days, so their runs line up by day.

        Example:
            >>> ScheduleCalendar(cron="0 2 * * *").shares_periods_with(
            ...     ScheduleCalendar(cron="10 0 * * *"),
            ... )
            True
        """
        if self.timezone != other.timezone:
            return False
        if self.expression == other.expression:
            return True
        cadence = self.cadence
        return cadence in _PERIOD_GRANULARITIES and cadence == other.cadence

    def _get_evaluator(self) -> CronTickEvaluator:
        """Return the shared tick evaluator of this calendar."""
        return get_tick_evaluator(
            expression=self.expression,
            timezone=self.timezone,
        )

    def _get_period_calendar(self) -> PeriodCalendar | None:
        """Return the period arithmetic of a daily, weekly or monthly calendar."""
        granularity = _PERIOD_GRANULARITIES.get(self.cadence)
        if granularity is None:
            return None
        return PeriodCalendar(
            granularity=granularity,
            timezone=self.timezone,
        )

    def _get_zone(self) -> zoneinfo.ZoneInfo:
        """Return the zoneinfo of the calendar's timezone."""
        return zoneinfo.ZoneInfo(self.timezone)

    def _midnight(self, day: datetime.date) -> datetime.datetime:
        """Return the local midnight starting a day, in the calendar's zone."""
        return datetime.datetime.combine(
            day,
            time=datetime.time(0),
            tzinfo=self._get_zone(),
        )

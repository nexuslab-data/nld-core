import datetime
import functools
import zoneinfo

from cronsim import CronSim

# Wider than any offset change on record, Samoa skipping a day in 2011
# included, so a sweep that starts this far away never misses a tick.
_MARGIN = datetime.timedelta(days=2)
_ONE_DAY = datetime.timedelta(days=1)
# Kestra 2.1 (cron-utils) repeats the autumn overlap only for a cron whose
# next tick comes less than two hours later: hourly or finer crons.
_REPEAT_LIMIT = datetime.timedelta(hours=2)


class CronTickEvaluator:
    """Evaluate the ticks of a cron in a timezone, daylight saving included.

    cronsim iterates naive wall times, and each wall time is mapped to the
    instants it designates in the zone with nld's own rule, the one Kestra
    2.1 applies:

    - a wall time in the spring gap is shifted forward by the length of the
      gap, and a gap runs the cron once, at its first wall time: ``30 2 * * *``
      in Europe/Paris runs at 03:30 on the last Sunday of March;
    - in the autumn overlap a cron ticks at the first occurrence (the earlier
      offset) and, when its next tick comes less than two hours later (an
      hourly or finer cron, or ``*/15 2 * * *``), at the second one too.

    Every comparison works on UTC instants, since PEP 495 ignores ``fold``
    inside one zone. The results are aware datetimes in the evaluator's zone.
    One call costs up to 16 ms for ``* * * * *``: a range of ticks must go
    through ``ticks_between``, which sweeps once, never through chained
    ``next_tick`` calls.

    Example:
        >>> evaluator = CronTickEvaluator(
        ...     expression="30 2 * * *",
        ...     timezone="Europe/Paris",
        ... )
        >>> evaluator.next_tick(
        ...     datetime.datetime.fromisoformat("2026-03-28T12:00+01:00"),
        ... ).isoformat()
        '2026-03-29T03:30:00+02:00'
    """

    def __init__(self, expression: str, timezone: str) -> None:
        self.expression = expression
        self.timezone = timezone
        self._zone = zoneinfo.ZoneInfo(timezone)

    def next_tick(self, after: datetime.datetime) -> datetime.datetime:
        """Return the first tick strictly after an aware instant.

        Raises:
            ValueError: If ``after`` is naive or the cron has no tick after it.
        """
        after_utc = self._to_utc(
            after,
            argument_name="after",
        )
        best: datetime.datetime | None = None
        for wall in CronSim(
            self.expression,
            dt=self._local_wall(after_utc) - _MARGIN,
        ):
            if best is not None and wall > self._local_wall(best) + _MARGIN:
                break
            for instant in self._instants(wall):
                if instant > after_utc and (best is None or instant < best):
                    best = instant
        if best is None:
            raise ValueError(
                f"Cron '{self.expression}' has no tick after {after.isoformat()}"
            )
        return best.astimezone(self._zone)

    def previous_tick(self, before: datetime.datetime) -> datetime.datetime:
        """Return the last tick strictly before an aware instant.

        Raises:
            ValueError: If ``before`` is naive or the cron has no tick before it.
        """
        before_utc = self._to_utc(
            before,
            argument_name="before",
        )
        best: datetime.datetime | None = None
        for wall in CronSim(
            self.expression,
            dt=self._local_wall(before_utc) + _MARGIN,
            reverse=True,
        ):
            if best is not None and wall < self._local_wall(best) - _MARGIN:
                break
            for instant in self._instants(wall):
                if instant < before_utc and (best is None or instant > best):
                    best = instant
        if best is None:
            raise ValueError(
                f"Cron '{self.expression}' has no tick before {before.isoformat()}"
            )
        return best.astimezone(self._zone)

    def ticks_between(
        self,
        start: datetime.datetime,
        end: datetime.datetime,
    ) -> list[datetime.datetime]:
        """Return the sorted ticks in the half-open range ``[start, end)``.

        Raises:
            ValueError: If ``start`` or ``end`` is naive.
        """
        start_utc = self._to_utc(
            start,
            argument_name="start",
        )
        end_utc = self._to_utc(
            end,
            argument_name="end",
        )
        if start_utc >= end_utc:
            return []
        last_wall = self._local_wall(end_utc) + _MARGIN
        instants: set[datetime.datetime] = set()
        for wall in CronSim(
            self.expression,
            dt=self._local_wall(start_utc) - _MARGIN,
        ):
            if wall > last_wall:
                break
            instants.update(
                instant
                for instant in self._instants(wall)
                if start_utc <= instant < end_utc
            )
        return [instant.astimezone(self._zone) for instant in sorted(instants)]

    @staticmethod
    def _to_utc(
        moment: datetime.datetime,
        argument_name: str,
    ) -> datetime.datetime:
        """Return an aware instant in UTC, refusing a naive one."""
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError(
                f"'{argument_name}' must be timezone-aware, received {moment}"
            )
        return moment.astimezone(datetime.UTC)

    def _local_wall(self, instant: datetime.datetime) -> datetime.datetime:
        """Return the naive wall time of an instant in the evaluator's zone."""
        return instant.astimezone(self._zone).replace(tzinfo=None)

    def _is_imaginary(self, wall: datetime.datetime) -> bool:
        """Whether a wall time falls in the spring gap and never happens."""
        aware = wall.replace(
            tzinfo=self._zone,
            fold=0,
        )
        return self._local_wall(aware.astimezone(datetime.UTC)) != wall

    def _is_ambiguous(self, wall: datetime.datetime) -> bool:
        """Whether a wall time falls in the autumn overlap and happens twice."""
        if self._is_imaginary(wall):
            return False
        first = wall.replace(
            tzinfo=self._zone,
            fold=0,
        )
        second = wall.replace(
            tzinfo=self._zone,
            fold=1,
        )
        return first.utcoffset() != second.utcoffset()

    def _next_wall(self, wall: datetime.datetime) -> datetime.datetime | None:
        """Return the cron's next wall time, None when it has no more."""
        return next(
            CronSim(
                self.expression,
                dt=wall,
            ),
            None,
        )

    def _previous_wall(self, wall: datetime.datetime) -> datetime.datetime | None:
        """Return the cron's previous wall time, None when it has none."""
        return next(
            CronSim(
                self.expression,
                dt=wall,
                reverse=True,
            ),
            None,
        )

    def _instants(self, wall: datetime.datetime) -> list[datetime.datetime]:
        """Return the UTC instants one wall time of the cron designates.

        A spring-gap wall time runs once per gap, at the first of its wall
        times, shifted forward by the length of the gap: ``fold=0`` reads it
        with the offset in force before the gap. An autumn-overlap wall time
        runs at its first occurrence, and at the second one too when the
        overlap repeats for this cron.
        """
        if self._is_imaginary(wall):
            previous = self._previous_wall(wall)
            if (
                previous is not None
                and self._is_imaginary(previous)
                and wall - previous < _ONE_DAY
            ):
                return []
            shifted = wall.replace(
                tzinfo=self._zone,
                fold=0,
            )
            return [shifted.astimezone(datetime.UTC)]
        if self._is_ambiguous(wall):
            first = wall.replace(
                tzinfo=self._zone,
                fold=0,
            ).astimezone(datetime.UTC)
            if not self._overlap_repeats(wall):
                return [first]
            second = wall.replace(
                tzinfo=self._zone,
                fold=1,
            ).astimezone(datetime.UTC)
            return [first, second]
        return [wall.replace(tzinfo=self._zone).astimezone(datetime.UTC)]

    def _overlap_repeats(self, wall: datetime.datetime) -> bool:
        """Whether an autumn-overlap wall time also runs at its second occurrence.

        It does when an earlier wall time of the same overlap already repeats,
        or when the cron's next tick comes less than two hours later.
        """
        previous = self._previous_wall(wall)
        if (
            previous is not None
            and self._is_ambiguous(previous)
            and wall - previous < _ONE_DAY
        ):
            return True
        following = self._next_wall(wall)
        return following is not None and following - wall < _REPEAT_LIMIT


@functools.lru_cache(maxsize=256)
def get_tick_evaluator(expression: str, timezone: str) -> CronTickEvaluator:
    """Return the shared evaluator of a cron expression in a timezone.

    Example:
        >>> get_tick_evaluator(
        ...     expression="0 2 * * *",
        ...     timezone="UTC",
        ... ) is get_tick_evaluator(
        ...     expression="0 2 * * *",
        ...     timezone="UTC",
        ... )
        True
    """
    return CronTickEvaluator(
        expression=expression,
        timezone=timezone,
    )

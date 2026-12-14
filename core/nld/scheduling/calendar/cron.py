import datetime
import re

from cronsim import CronSim, CronSimError

from nld.scheduling.scheduling_exceptions import NldSchedulingCronError

PORTABLE_CRON_SHORTCUTS: dict[str, str] = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
}

_PORTABLE_FIELD_COUNT = 5
_SECONDS_FIELD_COUNT = 6
_PROBE_START = datetime.datetime(
    year=2001,
    month=1,
    day=1,
)
_MONTH_NAMES = "JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC"
_WEEKDAY_NAMES = "SUN|MON|TUE|WED|THU|FRI|SAT"
_SPECIAL_CHARACTERS_REASON = "'L', 'W', '#' and '?' are not supported"
_SPECIAL_TERM_PATTERN = re.compile(
    r"\d*L|\d*W|LW",
    flags=re.IGNORECASE,
)
_UNKNOWN_SHORTCUT_HINT = "use @hourly, @daily, @weekly, @monthly or @yearly"


def _build_term_pattern(value_pattern: str) -> re.Pattern[str]:
    """Build the pattern of one list term: a star, a value or a range, then a step."""
    value = f"(?:{value_pattern})"
    return re.compile(
        rf"(?:\*|{value}|{value}-{value})(?:/\d+)?",
        flags=re.IGNORECASE,
    )


# One pattern per field, in cron order: minute, hour, day of month, month
# and day of week. Only the last two accept names, as every cron does.
_FIELD_TERM_PATTERNS: list[re.Pattern[str]] = [
    _build_term_pattern(r"\d+"),
    _build_term_pattern(r"\d+"),
    _build_term_pattern(r"\d+"),
    _build_term_pattern(rf"\d+|{_MONTH_NAMES}"),
    _build_term_pattern(rf"\d+|{_WEEKDAY_NAMES}"),
]


def parse_portable_cron(cron: str) -> str:
    """Return the 5-field expression of a cron in the portable subset.

    The portable subset is what every scheduler nld targets evaluates the
    same way: 5 fields made of lists, ranges and steps (month and weekday
    names included), plus the ``@hourly``, ``@daily``, ``@weekly``,
    ``@monthly`` and ``@yearly`` shortcuts, which are rewritten to their 5
    fields. Seconds, ``L``, ``W``, ``#`` and ``?`` are refused, because
    their meaning differs between schedulers or is not supported by them.

    Args:
        cron: The cron as declared on a schedule trigger.

    Returns:
        The 5-field expression, its fields joined by a single space.

    Raises:
        NldSchedulingCronError: If the cron is outside the portable subset.

    Example:
        >>> parse_portable_cron("@daily")
        '0 0 * * *'
        >>> parse_portable_cron(" 0  6 * *  MON-FRI ")
        '0 6 * * MON-FRI'
    """
    value = cron.strip()
    if value.startswith("@"):
        expression = PORTABLE_CRON_SHORTCUTS.get(value.lower())
        if expression is None:
            raise NldSchedulingCronError(
                cron=cron,
                reason=f"unknown shortcut '{value}': {_UNKNOWN_SHORTCUT_HINT}",
            )
        return expression

    fields = value.split()
    if len(fields) == _SECONDS_FIELD_COUNT:
        raise NldSchedulingCronError(
            cron=cron,
            reason=f"it has {_SECONDS_FIELD_COUNT} fields: seconds are not supported",
        )
    if len(fields) != _PORTABLE_FIELD_COUNT:
        raise NldSchedulingCronError(
            cron=cron,
            reason=f"it has {len(fields)} fields: expected {_PORTABLE_FIELD_COUNT}",
        )
    for field, term_pattern in zip(
        fields,
        _FIELD_TERM_PATTERNS,
        strict=True,
    ):
        _check_field_terms(
            cron=cron,
            field=field,
            term_pattern=term_pattern,
        )

    expression = " ".join(fields)
    # cronsim checks the value ranges the term patterns cannot see: hour 24,
    # a zero step, a reversed range or a February 30.
    try:
        CronSim(
            expression,
            dt=_PROBE_START,
        )
    except CronSimError as error:
        raise NldSchedulingCronError(
            cron=cron,
            reason=f"invalid field: {error}",
        ) from error
    return expression


def _check_field_terms(
    cron: str,
    field: str,
    term_pattern: re.Pattern[str],
) -> None:
    """Raise when a term of a field is outside the portable subset."""
    for term in field.split(","):
        if term_pattern.fullmatch(term):
            continue
        if "#" in term or "?" in term or _SPECIAL_TERM_PATTERN.fullmatch(term):
            raise NldSchedulingCronError(
                cron=cron,
                reason=_SPECIAL_CHARACTERS_REASON,
            )
        raise NldSchedulingCronError(
            cron=cron,
            reason=f"invalid field '{field}'",
        )

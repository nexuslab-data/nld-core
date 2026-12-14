from nld.exceptions import NldRuntimeException


class NldSchedulingError(NldRuntimeException):
    CODE = 1400
    MESSAGE = "NLD Scheduling Error"


class NldSchedulingReferenceError(NldSchedulingError):
    CODE = 1401
    MESSAGE = "NLD Scheduling Reference Error"


class NldSchedulingCycleError(NldSchedulingError):
    CODE = 1402
    MESSAGE = "NLD Scheduling Cycle Error"

    def __init__(self, cycle: list[str]) -> None:
        self.cycle = cycle
        path = " -> ".join(cycle)
        self.message = f"Dependency cycle detected in scheduling graph: {path}"
        super().__init__(self.message)


class NldSchedulingPredecessorError(NldSchedulingError):
    CODE = 1403
    MESSAGE = "NLD Scheduling Predecessor Error"


class NldSchedulingCronError(NldSchedulingError):
    """A cron outside the portable subset nld evaluates.

    The portable subset is 5 fields with lists, ranges and steps, plus the
    ``@hourly`` to ``@yearly`` shortcuts. ``reason`` says what is outside it,
    and ``task_id`` names the task declaring the cron when it is known.

    Example:
        >>> NldSchedulingCronError(
        ...     cron="0 0 2 * * *",
        ...     reason="it has 6 fields: seconds are not supported",
        ... ).message
        "Cron '0 0 2 * * *' is outside the portable subset: it has 6 fields: ..."
    """

    CODE = 1404
    MESSAGE = "NLD Scheduling Cron Error"

    def __init__(self, cron: str, reason: str, task_id: str | None = None) -> None:
        self.cron = cron
        self.reason = reason
        self.task_id = task_id
        if task_id is None:
            self.message = f"Cron '{cron}' is outside the portable subset: {reason}"
        else:
            self.message = (
                f"Task '{task_id}' declares cron '{cron}', which is outside "
                f"the portable subset: {reason}"
            )
        super().__init__(self.message)


class NldSchedulingValidationError(NldSchedulingError):
    """Validation of an environment's scheduling found one error or more.

    The findings themselves are logged one per line before this is raised,
    so the message only counts them and the exit code turns non-zero.
    """

    CODE = 1405
    MESSAGE = "NLD Scheduling Validation Error"

    def __init__(self, environment: str, error_count: int) -> None:
        self.environment = environment
        self.error_count = error_count
        self.message = (
            f"Scheduling for environment '{environment}' has {error_count} "
            "error(s): see the lines above"
        )
        super().__init__(self.message)


class NldExecutionPeriodError(NldSchedulingError):
    """A ``--period`` that does not fit the task it runs.

    Raised before any run: the task has no calendar and no daily, weekly or
    monthly frequency, the key does not fit them, the range is malformed or
    reversed, or the flow is not scheduled in the environment.

    Example:
        >>> NldExecutionPeriodError("Period '2026-13-01' does not fit").CODE
        1406
    """

    CODE = 1406
    MESSAGE = "NLD Execution Period Error"

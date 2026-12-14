import datetime
from abc import ABC, abstractmethod
from importlib import import_module

from pydantic import Field as PydanticField
from pydantic import field_validator

from nld.docs.state.models import DocsFlowRun, DocsLiveState
from nld.pydantic import NldBaseModel

STORE_KIND_DUCKDB: str = "duckdb"
STORE_KIND_MEMORY: str = "memory"

# What --state-store takes to keep the state in memory rather than in a file.
STATE_STORE_IN_MEMORY: frozenset[str] = frozenset({"memory", ":memory:"})

# Runs kept in the store. A page shows a run only while the store holds it,
# so this is never less than the collector's DEFAULT_HISTORY_DAYS (a test
# checks it).
STORE_RETENTION_DAYS: int = 90

SYNC_STATUS_SUCCEEDED: str = "succeeded"
SYNC_STATUS_FAILED: str = "failed"

SYNC_TRIGGER_STARTUP: str = "startup"
SYNC_TRIGGER_SCHEDULE: str = "schedule"
SYNC_TRIGGER_MANUAL: str = "manual"

# The interval the Admin page offers first, and the longest it accepts.
DEFAULT_SYNC_INTERVAL_MINUTES: int = 15
MAX_SYNC_INTERVAL_MINUTES: int = 7 * 24 * 60


class DocsStateStoreLockedError(RuntimeError):
    """Another process holds the store file."""


class DocsFlowCoverage(NldBaseModel):
    """Since when the store holds every run of one flow.

    A read returns the newest runs of a flow only, so a flow that ran more
    often than that between two syncs leaves a gap. ``covered_from`` is the
    start of the stretch the store holds without a gap, ``synced_at`` when
    that stretch was last extended.
    """

    flow_id: str
    covered_from: datetime.datetime | None = None
    synced_at: datetime.datetime


class DocsStoredProject(NldBaseModel):
    """What the store holds for one project.

    ``state`` is the state of the last sync, each flow's ``history`` being
    the runs the store holds over the days the page shows, not only those
    the last read returned.
    """

    state: DocsLiveState
    coverage: dict[str, DocsFlowCoverage] = PydanticField(default_factory=dict)


class DocsSyncRun(NldBaseModel):
    """One synchronisation of one project, as the Admin page lists it."""

    sync_id: str
    project: str
    trigger: str
    started_at: datetime.datetime
    ended_at: datetime.datetime | None = None
    status: str
    message: str | None = None
    flows_read: int = 0
    runs_stored: int = 0
    duration_seconds: float | None = None


class DocsSyncSchedule(NldBaseModel):
    """When the synchroniser reads the backends without being asked.

    Syncs run at ``start_at`` and every ``interval_minutes`` after it, so a
    sync started by hand does not move the next ones. Off by default: the
    backends are then read when the store holds nothing, and when a sync is
    asked for from the Admin page.
    """

    enabled: bool = False
    interval_minutes: float = PydanticField(
        default=DEFAULT_SYNC_INTERVAL_MINUTES,
        gt=0,
        le=MAX_SYNC_INTERVAL_MINUTES,
    )
    start_at: datetime.datetime | None = None

    @field_validator("start_at")
    @classmethod
    def _in_utc(cls, value: datetime.datetime | None) -> datetime.datetime | None:
        """Read a time without a zone as UTC, and keep every time in UTC."""
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=datetime.UTC)
        return value.astimezone(datetime.UTC)

    @property
    def interval(self) -> datetime.timedelta:
        """The time between two scheduled syncs."""
        return datetime.timedelta(minutes=self.interval_minutes)

    def anchored(self, now: datetime.datetime) -> "DocsSyncSchedule":
        """The schedule with its first sync set: one interval from now if none was."""
        if self.start_at is not None:
            return self
        return self.model_copy(update={"start_at": now + self.interval})

    def next_after(self, moment: datetime.datetime) -> datetime.datetime | None:
        """The first sync the schedule calls for after ``moment``; None when off."""
        if not self.enabled or self.start_at is None:
            return None
        if moment < self.start_at:
            return self.start_at
        elapsed = (moment - self.start_at) // self.interval
        return self.start_at + (elapsed + 1) * self.interval


class DocsStateStore(ABC):
    """Where the synchronised live state is kept between two syncs.

    The documentation is built from the repository once; the state of the
    running system changes all the time. The store separates the two: a
    sync reads the backends and writes here, a page reads here, so opening a
    page never waits on a database and a restarted server shows the last
    state at once.

    One thread writes at a time: the synchroniser's.
    """

    kind: str
    location: str | None = None
    # Why a durable store could not be used, when this one is the fallback.
    fallback_reason: str | None = None

    @abstractmethod
    def load_project(
        self,
        project: str,
        since: datetime.datetime,
    ) -> DocsStoredProject | None:
        """Return the last synced state of a project, with its runs since ``since``."""

    @abstractmethod
    def save_project(
        self,
        project: str,
        stored: DocsStoredProject,
        retain_since: datetime.datetime,
    ) -> int:
        """Store a project's state and runs, drop runs begun before ``retain_since``.

        Returns the number of runs the store holds for the project.
        """

    @abstractmethod
    def record_sync_run(self, sync_run: DocsSyncRun) -> None:
        """Add one synchronisation to the log."""

    @abstractmethod
    def sync_runs(self, limit: int) -> list[DocsSyncRun]:
        """Return the latest synchronisations, newest first."""

    @abstractmethod
    def load_schedule(self) -> DocsSyncSchedule | None:
        """Return the schedule saved last, None when none was."""

    @abstractmethod
    def save_schedule(self, schedule: DocsSyncSchedule) -> None:
        """Keep the schedule, for this server and the next one."""

    def close(self) -> None:  # noqa: B027 - a store holding nothing open has nothing to do
        """Release what the store holds open."""


class MemoryStateStore(DocsStateStore):
    """Keeps the state for the life of the server only.

    The fallback when DuckDB is not installed: syncs and the Admin page work
    the same, but a restarted server starts from an empty store.
    """

    kind = STORE_KIND_MEMORY

    def __init__(self, fallback_reason: str | None = None) -> None:
        self.fallback_reason = fallback_reason
        self._states: dict[str, DocsLiveState] = {}
        self._coverage: dict[str, dict[str, DocsFlowCoverage]] = {}
        self._runs: dict[str, dict[tuple[str, str], DocsFlowRun]] = {}
        self._sync_runs: list[DocsSyncRun] = []
        self._schedule: DocsSyncSchedule | None = None

    def load_project(
        self,
        project: str,
        since: datetime.datetime,
    ) -> DocsStoredProject | None:
        """Return the last synced state of a project, with its runs since ``since``."""
        state = self._states.get(project)
        if state is None:
            return None
        runs: dict[str, list[DocsFlowRun]] = {}
        for (flow_id, _), run in self._runs.get(project, {}).items():
            if run.started_at is not None and run.started_at >= since:
                runs.setdefault(flow_id, []).append(run)
        return assemble_stored_project(
            state=state,
            runs=runs,
            coverage=dict(self._coverage.get(project, {})),
        )

    def save_project(
        self,
        project: str,
        stored: DocsStoredProject,
        retain_since: datetime.datetime,
    ) -> int:
        """Store a project's state and runs, drop runs begun before ``retain_since``."""
        self._states[project] = strip_histories(state=stored.state)
        self._coverage[project] = dict(stored.coverage)
        runs = self._runs.setdefault(project, {})
        for execution in stored.state.executions:
            for run in execution.history:
                runs[(execution.flow_id, run.flow_uid)] = run
        for key in [
            key
            for key, run in runs.items()
            if run.started_at is not None and run.started_at < retain_since
        ]:
            del runs[key]
        return len(runs)

    def record_sync_run(self, sync_run: DocsSyncRun) -> None:
        """Add one synchronisation to the log."""
        self._sync_runs.append(sync_run)

    def sync_runs(self, limit: int) -> list[DocsSyncRun]:
        """Return the latest synchronisations, newest first."""
        return sorted(
            self._sync_runs,
            key=lambda sync_run: sync_run.started_at,
            reverse=True,
        )[:limit]

    def load_schedule(self) -> DocsSyncSchedule | None:
        """Return the schedule saved last, None when none was."""
        return self._schedule

    def save_schedule(self, schedule: DocsSyncSchedule) -> None:
        """Keep the schedule until the server stops."""
        self._schedule = schedule


def strip_histories(state: DocsLiveState) -> DocsLiveState:
    """Return the state without the runs, which the store keeps apart."""
    return state.model_copy(
        update={
            "executions": [
                execution.model_copy(update={"history": []})
                for execution in state.executions
            ]
        }
    )


def assemble_stored_project(
    state: DocsLiveState,
    runs: dict[str, list[DocsFlowRun]],
    coverage: dict[str, DocsFlowCoverage],
) -> DocsStoredProject:
    """Put each flow's stored runs back on the state, newest first."""
    executions = [
        execution.model_copy(
            update={
                "history": sorted(
                    runs.get(execution.flow_id, []),
                    key=_run_sort_key,
                    reverse=True,
                )
            }
        )
        for execution in state.executions
    ]
    return DocsStoredProject(
        state=state.model_copy(update={"executions": executions}),
        coverage=coverage,
    )


def _run_sort_key(run: DocsFlowRun) -> datetime.datetime:
    """Order runs by start, a run without one last."""
    return run.started_at or datetime.datetime.min.replace(tzinfo=datetime.UTC)


def open_state_store(path: str | None) -> DocsStateStore:
    """Open the DuckDB store at ``path``, or keep the state in memory.

    DuckDB is an optional dependency of nld-core: without it, or without a
    path, the state lives as long as the server, and the store says why.
    """
    if path is None or path.strip().lower() in STATE_STORE_IN_MEMORY:
        return MemoryStateStore()
    try:
        module = import_module("nld.docs.state.duckdb_store")
    except ModuleNotFoundError as error:
        if error.name != "duckdb":
            raise
        return MemoryStateStore(
            fallback_reason=(
                "DuckDB is not installed: the state is kept in memory until the "
                "server stops. Install nld-core[duckdb] to keep it in a file."
            ),
        )
    store: DocsStateStore = module.DuckDBStateStore(path=path)
    return store

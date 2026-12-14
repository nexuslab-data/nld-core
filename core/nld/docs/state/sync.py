import datetime
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from typing import Any

from nld.docs.state.collector import DEFAULT_HISTORY_DAYS
from nld.docs.state.errors import categorise_backend_error
from nld.docs.state.models import (
    RUN_OUTCOME_INTERRUPTED,
    RUN_OUTCOME_RUNNING,
    DocsFlowExecutionState,
    DocsFlowRun,
    DocsLiveState,
)
from nld.docs.state.store import (
    STORE_RETENTION_DAYS,
    SYNC_STATUS_FAILED,
    SYNC_STATUS_SUCCEEDED,
    SYNC_TRIGGER_MANUAL,
    SYNC_TRIGGER_SCHEDULE,
    SYNC_TRIGGER_STARTUP,
    DocsFlowCoverage,
    DocsStateStore,
    DocsStoredProject,
    DocsSyncRun,
    DocsSyncSchedule,
)

# How long a page asking for a project no sync has read yet waits for the
# first one, before it is told the state is not there yet.
FIRST_SYNC_WAIT_SECONDS: float = 120.0

# Synchronisations the Admin page lists.
SYNC_LOG_LENGTH: int = 50

# The longest the thread sleeps at once before looking at the clock again: a
# sync set far ahead is waited for in steps, never in one overlong wait.
MAX_WAIT_SECONDS: float = 3600.0

NOT_SYNCED_MESSAGE: str = (
    "The live state has not been synchronised yet: start a sync from the Admin page."
)

StateCollect = Callable[[], DocsLiveState]
SyncListener = Callable[[DocsSyncRun], None]

logger = logging.getLogger(__name__)


def utc_now() -> datetime.datetime:
    """The current time, in UTC."""
    return datetime.datetime.now(tz=datetime.UTC)


def _merge_flow(
    fetched: DocsFlowExecutionState,
    previous_runs: list[DocsFlowRun],
    previous_coverage: DocsFlowCoverage | None,
    now: datetime.datetime,
    period_start: datetime.datetime,
) -> tuple[DocsFlowExecutionState, DocsFlowCoverage | None]:
    """Add the runs a sync read to those the store held for one flow."""
    if not fetched.reached:
        # The backend did not answer: the page says the flow could not be
        # read, and shows the runs the store already held, dated.
        kept = [
            run
            for run in previous_runs
            if run.started_at is None or run.started_at >= period_start
        ]
        return fetched.model_copy(update={"history": kept}), previous_coverage

    runs = {run.flow_uid: run for run in previous_runs}
    fetched_uids = {run.flow_uid for run in fetched.history}
    for uid, run in list(runs.items()):
        # A run the store saw running and this read no longer returns has a
        # newer run after it, so it can no longer be the one running.
        if uid not in fetched_uids and run.outcome == RUN_OUTCOME_RUNNING:
            runs[uid] = run.model_copy(update={"outcome": RUN_OUTCOME_INTERRUPTED})
    for run in fetched.history:
        runs[run.flow_uid] = run

    history = sorted(
        (
            run
            for run in runs.values()
            if run.started_at is None or run.started_at >= period_start
        ),
        key=lambda run: run.started_at or period_start,
        reverse=True,
    )

    # A read is complete when it returned every run of the period; otherwise
    # it covers from its oldest run, and continues what the store held when
    # that run is older than the previous sync.
    if not fetched.history_truncated or not fetched.history:
        covered_from: datetime.datetime | None = period_start
    else:
        oldest = min(
            (run.started_at for run in fetched.history if run.started_at is not None),
            default=None,
        )
        covered_from = oldest
        if (
            previous_coverage is not None
            and oldest is not None
            and previous_coverage.synced_at >= oldest
        ):
            covered_from = previous_coverage.covered_from
    coverage = DocsFlowCoverage(
        flow_id=fetched.flow_id,
        covered_from=covered_from,
        synced_at=now,
    )
    truncated = bool(history) and (covered_from is None or covered_from > period_start)
    return (
        fetched.model_copy(update={"history": history, "history_truncated": truncated}),
        coverage,
    )


def merge_synced_state(
    fetched: DocsLiveState,
    previous: DocsStoredProject | None,
) -> DocsStoredProject:
    """Combine a fresh read of the backends with what the store already held.

    Every field of the state is the fresh one, except each flow's history:
    a read returns the newest runs only, the store keeps adding them up, so
    a flow running more often than that between two syncs loses none.
    """
    now = fetched.collected_at
    period_start = now - datetime.timedelta(
        days=fetched.history_days or DEFAULT_HISTORY_DAYS
    )
    previous_runs: dict[str, list[DocsFlowRun]] = {}
    previous_coverage: dict[str, DocsFlowCoverage] = {}
    if previous is not None:
        previous_runs = {
            execution.flow_id: execution.history
            for execution in previous.state.executions
        }
        previous_coverage = previous.coverage

    executions = []
    coverage: dict[str, DocsFlowCoverage] = {}
    for execution in fetched.executions:
        merged, flow_coverage = _merge_flow(
            fetched=execution,
            previous_runs=previous_runs.get(execution.flow_id, []),
            previous_coverage=previous_coverage.get(execution.flow_id),
            now=now,
            period_start=period_start,
        )
        executions.append(merged)
        if flow_coverage is not None:
            coverage[execution.flow_id] = flow_coverage
    return DocsStoredProject(
        state=fetched.model_copy(update={"executions": executions}),
        coverage=coverage,
    )


class DocsStateSynchronizer:
    """Keeps the store in step with the backends, on a schedule and on demand.

    One background thread runs every sync, so the backends are read by one
    sync at a time whatever the number of pages open, and a page only ever
    reads what the last sync stored. The backends are read once at start
    when the store holds nothing, when asked from the Admin page, and on the
    schedule when one is switched on.

    ``schedule`` replaces the schedule the store kept, and is kept in its
    place; without it the stored one applies, off when none was saved.
    """

    def __init__(
        self,
        store: DocsStateStore,
        collectors: dict[str, StateCollect],
        schedule: DocsSyncSchedule | None = None,
        history_days: int = DEFAULT_HISTORY_DAYS,
        clock: Callable[[], datetime.datetime] = utc_now,
        listener: SyncListener | None = None,
    ) -> None:
        self.store = store
        self.collectors = dict(collectors)
        self._schedule_override = schedule
        self.schedule = DocsSyncSchedule()
        self.history_days = history_days
        self.clock = clock
        # Told of every sync once it ended, from the synchroniser's thread.
        self.listener = listener
        self._condition = threading.Condition()
        self._documents: dict[str, str] = {}
        self._stored: dict[str, DocsStoredProject] = {}
        self._log: deque[DocsSyncRun] = deque(maxlen=SYNC_LOG_LENGTH)
        self._last_by_project: dict[str, DocsSyncRun] = {}
        self._pending: tuple[list[str], str] | None = None
        self._running: dict[str, Any] | None = None
        self._next_due: datetime.datetime | None = None
        self._stopped = False
        self._closed = False
        self._thread: threading.Thread | None = None

    @property
    def projects(self) -> list[str]:
        """The projects this synchroniser reads, in order."""
        return list(self.collectors)

    def _period_start(self, now: datetime.datetime) -> datetime.datetime:
        """When the history a page shows begins."""
        return now - datetime.timedelta(days=self.history_days)

    def load(self) -> None:
        """Serve what the store holds, and decide when the first sync runs."""
        now = self.clock()
        stored_schedule = self.store.load_schedule()
        override = self._schedule_override
        if override is None:
            self.schedule = stored_schedule or DocsSyncSchedule()
        elif (
            stored_schedule is not None
            and override.start_at is None
            and stored_schedule.enabled == override.enabled
            and stored_schedule.interval_minutes == override.interval_minutes
        ):
            # The same schedule again: its syncs keep their times, and one
            # missed while the server was down still runs.
            self.schedule = stored_schedule
        else:
            self.schedule = override.anchored(now=now)
            self.store.save_schedule(schedule=self.schedule)
        for project in self.projects:
            stored = self.store.load_project(
                project=project,
                since=self._period_start(now=now),
            )
            if stored is not None:
                self._stored[project] = stored
                self._documents[project] = stored.state.model_dump_json()
        for sync_run in reversed(self.store.sync_runs(limit=SYNC_LOG_LENGTH)):
            self._log.appendleft(sync_run)
        for sync_run in sorted(self._log, key=lambda item: item.started_at):
            self._last_by_project[sync_run.project] = sync_run

        if not self.projects:
            return
        oldest = min(
            (
                self._stored[project].state.collected_at
                if project in self._stored
                else None
                for project in self.projects
            ),
            key=lambda moment: (
                moment or datetime.datetime.min.replace(tzinfo=datetime.UTC)
            ),
            default=None,
        )
        if oldest is None:
            # Something is missing from the store: read it now.
            self._pending = (self.projects, SYNC_TRIGGER_STARTUP)
        else:
            # A sync the schedule called for while the server was down runs
            # at once, and once only.
            self._next_due = self.schedule.next_after(moment=oldest)

    def set_schedule(self, schedule: DocsSyncSchedule) -> DocsSyncSchedule:
        """Switch the schedule, keep it in the store, and follow it from now."""
        now = self.clock()
        anchored = schedule.anchored(now=now)
        self.store.save_schedule(schedule=anchored)
        with self._condition:
            self.schedule = anchored
            self._next_due = anchored.next_after(moment=now)
            self._condition.notify_all()
        return anchored

    def start(self) -> None:
        """Load the store and start the background thread, once."""
        if self._thread is not None:
            return
        self.load()
        self._thread = threading.Thread(
            target=self._run,
            name="nld-docs-state-sync",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the background thread and close the store."""
        with self._condition:
            self._stopped = True
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
        if not self._closed:
            self._closed = True
            self.store.close()

    def request_sync(
        self,
        projects: list[str] | None = None,
        trigger: str = SYNC_TRIGGER_MANUAL,
    ) -> bool:
        """Ask for a sync now; False when one is already running or queued."""
        wanted = [
            project
            for project in (projects or self.projects)
            if project in self.collectors
        ]
        with self._condition:
            if self._running is not None or self._pending is not None:
                return False
            self._pending = (wanted, trigger)
            self._condition.notify_all()
        return True

    def state_document(
        self,
        project: str,
        wait_seconds: float = FIRST_SYNC_WAIT_SECONDS,
    ) -> str | None:
        """The state a page gets for a project, as JSON.

        A project no sync has read yet waits for the first one to store it,
        as long as one is queued or running.
        """
        deadline = time.monotonic() + wait_seconds
        with self._condition:
            while (
                project not in self._documents
                and (self._running is not None or self._pending is not None)
                and not self._stopped
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(timeout=remaining)
            return self._documents.get(project)

    def last_sync(self, project: str) -> DocsSyncRun | None:
        """The last sync of a project, whatever its outcome."""
        with self._condition:
            return self._last_by_project.get(project)

    def status(self) -> dict[str, Any]:
        """What the Admin page shows: the store, the schedule, the last syncs."""
        with self._condition:
            running = dict(self._running) if self._running is not None else None
            return {
                "store": {
                    "kind": self.store.kind,
                    "location": self.store.location,
                    "fallback_reason": self.store.fallback_reason,
                    "retention_days": STORE_RETENTION_DAYS,
                    "history_days": self.history_days,
                },
                "schedule": self.schedule.model_dump(mode="json"),
                "next_sync_at": self._next_due.isoformat() if self._next_due else None,
                "queued": self._pending is not None,
                "running": running,
                "projects": [
                    {
                        "name": project,
                        "synced_at": (
                            self._stored[project].state.collected_at.isoformat()
                            if project in self._stored
                            else None
                        ),
                        "last_sync": (
                            self._last_by_project[project].model_dump(mode="json")
                            if project in self._last_by_project
                            else None
                        ),
                    }
                    for project in self.projects
                ],
                "history": [sync_run.model_dump(mode="json") for sync_run in self._log],
            }

    def _run(self) -> None:
        """Run the syncs asked for and those the schedule calls for."""
        while True:
            with self._condition:
                while not self._stopped and self._pending is None:
                    if self._next_due is not None:
                        remaining = (self._next_due - self.clock()).total_seconds()
                        if remaining <= 0:
                            self._pending = (self.projects, SYNC_TRIGGER_SCHEDULE)
                            break
                        self._condition.wait(timeout=min(remaining, MAX_WAIT_SECONDS))
                    else:
                        self._condition.wait()
                if self._stopped:
                    return
                assert self._pending is not None
                projects, trigger = self._pending
                self._pending = None
                sync_id = uuid.uuid4().hex
                self._running = {
                    "sync_id": sync_id,
                    "trigger": trigger,
                    "started_at": self.clock().isoformat(),
                    "projects": projects,
                    "current": None,
                    "done": 0,
                }
                self._condition.notify_all()
            try:
                for project in projects:
                    with self._condition:
                        if self._stopped:
                            return
                        if self._running is not None:
                            self._running["current"] = project
                    self.sync_project(project=project, trigger=trigger, sync_id=sync_id)
                    with self._condition:
                        if self._running is not None:
                            self._running["done"] += 1
            finally:
                with self._condition:
                    self._running = None
                    self._next_due = self.schedule.next_after(moment=self.clock())
                    self._condition.notify_all()

    def sync_project(
        self,
        project: str,
        trigger: str,
        sync_id: str | None = None,
    ) -> DocsSyncRun:
        """Read one project's backends, store the result and serve it.

        A read reaching no backend at all keeps the last state served: the
        page keeps showing what was true at the last sync, with its age, and
        the Admin page says the sync failed.
        """
        started_at = self.clock()
        started = time.monotonic()
        status = SYNC_STATUS_SUCCEEDED
        message: str | None = None
        flows_read = 0
        runs_stored = 0
        try:
            fetched = self.collectors[project]()
            flows_read = sum(1 for execution in fetched.executions if execution.reached)
            previous = self._stored.get(project)
            if not fetched.available and previous is not None:
                status = SYNC_STATUS_FAILED
                message = fetched.message or "No backend could be reached."
            else:
                if not fetched.available:
                    status = SYNC_STATUS_FAILED
                    message = fetched.message
                stored = merge_synced_state(fetched=fetched, previous=previous)
                runs_stored = self.store.save_project(
                    project=project,
                    stored=stored,
                    retain_since=fetched.collected_at
                    - datetime.timedelta(days=STORE_RETENTION_DAYS),
                )
                document = stored.state.model_dump_json()
                with self._condition:
                    self._stored[project] = stored
                    self._documents[project] = document
                    self._condition.notify_all()
        except Exception as error:  # noqa: BLE001 - one project must not stop the others
            logger.exception("docs state sync of %s failed", project)
            status = SYNC_STATUS_FAILED
            message = categorise_backend_error(error=error)

        sync_run = DocsSyncRun(
            sync_id=sync_id or uuid.uuid4().hex,
            project=project,
            trigger=trigger,
            started_at=started_at,
            ended_at=self.clock(),
            status=status,
            message=message,
            flows_read=flows_read,
            runs_stored=runs_stored,
            duration_seconds=round(time.monotonic() - started, 3),
        )
        try:
            self.store.record_sync_run(sync_run=sync_run)
        except Exception:  # noqa: BLE001 - the log is secondary to the state
            logger.exception("docs state sync log of %s could not be written", project)
        with self._condition:
            self._log.appendleft(sync_run)
            self._last_by_project[project] = sync_run
            self._condition.notify_all()
        if self.listener is not None:
            try:
                self.listener(sync_run)
            except Exception:  # noqa: BLE001 - a listener must not stop the syncs
                logger.exception("docs state sync listener failed")
        return sync_run

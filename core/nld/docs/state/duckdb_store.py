"""The live state of ``nld docs`` kept in a DuckDB file.

Imported only through ``nld.docs.state.store.open_state_store``: DuckDB is an
optional dependency of nld-core, and the docs keep working without it.
"""

import datetime
import json
import os
import threading
from typing import Any

import duckdb
import pandas as pd

from nld.docs.state.models import DocsFlowRun, DocsLiveState
from nld.docs.state.store import (
    STORE_KIND_DUCKDB,
    DocsFlowCoverage,
    DocsStateStore,
    DocsStateStoreLockedError,
    DocsStoredProject,
    DocsSyncRun,
    DocsSyncSchedule,
    assemble_stored_project,
    strip_histories,
)

# The store is a cache of what the backends hold: when its layout changes,
# it is dropped and filled again by the next sync rather than migrated.
STORE_SCHEMA_VERSION: str = "3"

_TABLE_DEFINITIONS: dict[str, str] = {
    "docs_store_meta": "key VARCHAR PRIMARY KEY, value VARCHAR",
    "docs_live_state": (
        "project VARCHAR PRIMARY KEY, collected_at TIMESTAMPTZ NOT NULL, "
        "environment VARCHAR, connection_profile VARCHAR, available BOOLEAN, "
        "document JSON NOT NULL"
    ),
    "docs_flow_run": (
        "project VARCHAR NOT NULL, flow_id VARCHAR NOT NULL, "
        "flow_uid VARCHAR NOT NULL, outcome VARCHAR NOT NULL, "
        "started_at TIMESTAMPTZ, ended_at TIMESTAMPTZ, duration_seconds DOUBLE, "
        "data_load_strategy VARCHAR, rows_read BIGINT, rows_written BIGINT, "
        "rows_in_error BIGINT, error VARCHAR, "
        "pull_from TIMESTAMPTZ, pull_to TIMESTAMPTZ, "
        "previous_layer_last_updated_at TIMESTAMPTZ, source_extracted_at TIMESTAMPTZ, "
        "period_key VARCHAR, scheduled_at TIMESTAMPTZ, "
        "PRIMARY KEY (project, flow_id, flow_uid)"
    ),
    "docs_flow_coverage": (
        "project VARCHAR NOT NULL, flow_id VARCHAR NOT NULL, "
        "covered_from TIMESTAMPTZ, synced_at TIMESTAMPTZ NOT NULL, "
        "PRIMARY KEY (project, flow_id)"
    ),
    "docs_sync_run": (
        "sync_id VARCHAR NOT NULL, project VARCHAR NOT NULL, "
        "trigger VARCHAR NOT NULL, started_at TIMESTAMPTZ NOT NULL, "
        "ended_at TIMESTAMPTZ, status VARCHAR NOT NULL, message VARCHAR, "
        "flows_read INTEGER, runs_stored INTEGER, duration_seconds DOUBLE, "
        "PRIMARY KEY (sync_id, project)"
    ),
}

# The schedule is one row of the meta table: a setting, not a cache, kept
# when a layout change drops and rebuilds the tables.
_SCHEDULE_META_KEY: str = "sync_schedule"

_RUN_COLUMNS: tuple[str, ...] = (
    "flow_uid",
    "outcome",
    "started_at",
    "ended_at",
    "duration_seconds",
    "data_load_strategy",
    "rows_read",
    "rows_written",
    "rows_in_error",
    "error",
    "pull_from",
    "pull_to",
    "previous_layer_last_updated_at",
    "source_extracted_at",
    "period_key",
    "scheduled_at",
)
_RUN_INTEGER_COLUMNS: frozenset[str] = frozenset(
    {"rows_read", "rows_written", "rows_in_error"}
)
_RUN_TIMESTAMP_COLUMNS: frozenset[str] = frozenset(
    {
        "started_at",
        "ended_at",
        "pull_from",
        "pull_to",
        "previous_layer_last_updated_at",
        "source_extracted_at",
        "scheduled_at",
    }
)


def _utc(value: datetime.datetime | None) -> datetime.datetime | None:
    """Express a timestamp in UTC, so one column holds one time zone."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value.astimezone(datetime.UTC)


def _runs_frame(
    project: str,
    stored: DocsStoredProject,
) -> pd.DataFrame:
    """Lay the runs of every flow out as rows, typed for a bulk insert."""
    rows: list[dict[str, Any]] = []
    for execution in stored.state.executions:
        for run in execution.history:
            row: dict[str, Any] = {
                "project": project,
                "flow_id": execution.flow_id,
            }
            for column in _RUN_COLUMNS:
                value = getattr(run, column)
                row[column] = _utc(value) if column in _RUN_TIMESTAMP_COLUMNS else value
            rows.append(row)
    columns = ("project", "flow_id", *_RUN_COLUMNS)
    data: dict[str, Any] = {}
    for column in columns:
        values = [row[column] for row in rows]
        if column in _RUN_TIMESTAMP_COLUMNS:
            data[column] = _timestamps(values)
        elif column in _RUN_INTEGER_COLUMNS:
            data[column] = pd.array(values, dtype="Int64")
        elif column == "duration_seconds":
            data[column] = pd.array(values, dtype="Float64")
        else:
            data[column] = pd.array(values, dtype="string")
    return pd.DataFrame(data)


def _timestamps(values: list[Any]) -> Any:
    """A column of UTC timestamps, missing ones included."""
    return pd.to_datetime(values, utc=True)


def _coverage_frame(
    project: str,
    coverage: dict[str, DocsFlowCoverage],
) -> pd.DataFrame:
    """Lay the coverage of every flow out as rows."""
    items = list(coverage.values())
    return pd.DataFrame(
        {
            "project": pd.array([project] * len(items), dtype="string"),
            "flow_id": pd.array([item.flow_id for item in items], dtype="string"),
            "covered_from": _timestamps([_utc(item.covered_from) for item in items]),
            "synced_at": _timestamps([_utc(item.synced_at) for item in items]),
        }
    )


class DuckDBStateStore(DocsStateStore):
    """The live state in a DuckDB file, kept across server restarts.

    The file doubles as a record anyone can query: ``docs_flow_run`` holds
    every run synced over the retention period, ``docs_sync_run`` every
    synchronisation, ``docs_live_state`` the last state of each project.
    """

    kind = STORE_KIND_DUCKDB

    def __init__(self, path: str) -> None:
        self.location = os.path.abspath(path)
        parent = os.path.dirname(self.location)
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            self._connection = duckdb.connect(self.location)
        except duckdb.IOException as error:
            raise DocsStateStoreLockedError(
                f"The state store {self.location} cannot be opened, most likely "
                f"because another nld docs server uses it: pass --state-store to "
                f"give this one its own file. ({error})"
            ) from error
        # Timestamps come back in UTC whatever the machine's time zone.
        self._connection.execute("SET TimeZone = 'UTC'")
        # The server writes from one thread at a time, but the store is opened
        # on the main thread and written on the synchroniser's.
        self._lock = threading.Lock()
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Create the tables, or rebuild them when their layout changed."""
        with self._lock:
            version = None
            schedule = None
            tables = {
                row[0]
                for row in self._connection.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'main'"
                ).fetchall()
            }
            if "docs_store_meta" in tables:
                found = self._connection.execute(
                    "SELECT value FROM docs_store_meta WHERE key = 'schema_version'"
                ).fetchone()
                version = found[0] if found else None
                kept = self._connection.execute(
                    "SELECT value FROM docs_store_meta WHERE key = ?",
                    [_SCHEDULE_META_KEY],
                ).fetchone()
                schedule = kept[0] if kept else None
            if version != STORE_SCHEMA_VERSION:
                for table in _TABLE_DEFINITIONS:
                    self._connection.execute(f"DROP TABLE IF EXISTS {table}")
            for table, columns in _TABLE_DEFINITIONS.items():
                self._connection.execute(
                    f"CREATE TABLE IF NOT EXISTS {table} ({columns})"
                )
            self._connection.execute(
                "INSERT OR REPLACE INTO docs_store_meta VALUES ('schema_version', ?)",
                [STORE_SCHEMA_VERSION],
            )
            # The schedule is a setting, not a cache: a new layout keeps it.
            if schedule is not None:
                self._connection.execute(
                    "INSERT OR REPLACE INTO docs_store_meta VALUES (?, ?)",
                    [_SCHEDULE_META_KEY, schedule],
                )

    def load_project(
        self,
        project: str,
        since: datetime.datetime,
    ) -> DocsStoredProject | None:
        """Return the last synced state of a project, with its runs since ``since``."""
        with self._lock:
            found = self._connection.execute(
                "SELECT document FROM docs_live_state WHERE project = ?",
                [project],
            ).fetchone()
            if found is None:
                return None
            state = DocsLiveState.model_validate(json.loads(found[0]))

            cursor = self._connection.execute(
                f"SELECT flow_id, {', '.join(_RUN_COLUMNS)} FROM docs_flow_run "
                f"WHERE project = ? AND started_at >= ?",
                [project, _utc(since)],
            )
            runs: dict[str, list[DocsFlowRun]] = {}
            for row in cursor.fetchall():
                values = dict(zip(_RUN_COLUMNS, row[1:], strict=True))
                runs.setdefault(row[0], []).append(DocsFlowRun.model_validate(values))

            coverage = {
                row[0]: DocsFlowCoverage(
                    flow_id=row[0],
                    covered_from=row[1],
                    synced_at=row[2],
                )
                for row in self._connection.execute(
                    "SELECT flow_id, covered_from, synced_at FROM docs_flow_coverage "
                    "WHERE project = ?",
                    [project],
                ).fetchall()
            }
        return assemble_stored_project(state=state, runs=runs, coverage=coverage)

    def save_project(
        self,
        project: str,
        stored: DocsStoredProject,
        retain_since: datetime.datetime,
    ) -> int:
        """Store a project's state and runs, drop runs begun before ``retain_since``."""
        state = strip_histories(state=stored.state)
        runs = _runs_frame(project=project, stored=stored)
        coverage = _coverage_frame(project=project, coverage=stored.coverage)
        with self._lock:
            connection = self._connection
            connection.execute("BEGIN TRANSACTION")
            try:
                connection.execute(
                    "INSERT OR REPLACE INTO docs_live_state VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        project,
                        _utc(state.collected_at),
                        state.environment,
                        state.connection_profile,
                        state.available,
                        state.model_dump_json(),
                    ],
                )
                connection.register("incoming_runs", runs)
                connection.execute(
                    "INSERT OR REPLACE INTO docs_flow_run BY NAME "
                    "SELECT * FROM incoming_runs"
                )
                connection.unregister("incoming_runs")
                connection.execute(
                    "DELETE FROM docs_flow_run WHERE project = ? AND started_at < ?",
                    [project, _utc(retain_since)],
                )
                connection.execute(
                    "DELETE FROM docs_flow_coverage WHERE project = ?",
                    [project],
                )
                connection.register("incoming_coverage", coverage)
                connection.execute(
                    "INSERT INTO docs_flow_coverage BY NAME "
                    "SELECT * FROM incoming_coverage"
                )
                connection.unregister("incoming_coverage")
                counted = connection.execute(
                    "SELECT COUNT(1) FROM docs_flow_run WHERE project = ?",
                    [project],
                ).fetchone()
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        return int(counted[0]) if counted else 0

    def record_sync_run(self, sync_run: DocsSyncRun) -> None:
        """Add one synchronisation to the log."""
        with self._lock:
            self._connection.execute(
                "INSERT OR REPLACE INTO docs_sync_run VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    sync_run.sync_id,
                    sync_run.project,
                    sync_run.trigger,
                    _utc(sync_run.started_at),
                    _utc(sync_run.ended_at),
                    sync_run.status,
                    sync_run.message,
                    sync_run.flows_read,
                    sync_run.runs_stored,
                    sync_run.duration_seconds,
                ],
            )

    def sync_runs(self, limit: int) -> list[DocsSyncRun]:
        """Return the latest synchronisations, newest first."""
        columns = (
            "sync_id",
            "project",
            "trigger",
            "started_at",
            "ended_at",
            "status",
            "message",
            "flows_read",
            "runs_stored",
            "duration_seconds",
        )
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {', '.join(columns)} FROM docs_sync_run "
                f"ORDER BY started_at DESC, project LIMIT ?",
                [limit],
            ).fetchall()
        return [
            DocsSyncRun.model_validate(dict(zip(columns, row, strict=True)))
            for row in rows
        ]

    def load_schedule(self) -> DocsSyncSchedule | None:
        """Return the schedule saved last, None when none was."""
        with self._lock:
            found = self._connection.execute(
                "SELECT value FROM docs_store_meta WHERE key = ?",
                [_SCHEDULE_META_KEY],
            ).fetchone()
        if not found or not found[0]:
            return None
        return DocsSyncSchedule.model_validate_json(found[0])

    def save_schedule(self, schedule: DocsSyncSchedule) -> None:
        """Keep the schedule in the file, for the next server too."""
        with self._lock:
            self._connection.execute(
                "INSERT OR REPLACE INTO docs_store_meta VALUES (?, ?)",
                [_SCHEDULE_META_KEY, schedule.model_dump_json()],
            )

    def close(self) -> None:
        """Close the file, so another server can open it."""
        with self._lock:
            self._connection.close()

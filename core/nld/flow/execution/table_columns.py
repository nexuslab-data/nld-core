import abc
from typing import Any, ClassVar

from nld.connector.base.connector import SQLDataConnector
from nld.flow.execution.events import ExecutionPeriodColumnsMissing
from nld.pydantic import NldBaseModelManager
from nld.utils.mixin import NldMixIn

EXECUTION_PERIOD_FIELDS: tuple[str, ...] = ("period_key", "scheduled_at")


def read_table_columns(
    connector: SQLDataConnector[Any],
    object_path: str,
) -> frozenset[str] | None:
    """Return the lower-cased column names of a table, None when it is missing.

    An environment can run another nld-core version than the process
    reading or writing it: the columns a table really holds say which
    model fields it can take.

    Example:
        >>> read_table_columns(
        ...     connector,
        ...     object_path="sales._nld_execution_history",
        ... )  # doctest: +SKIP
        frozenset({'flow_uid', 'flow_name', ...})
    """
    if not connector.does_object_exist(object_path=object_path):
        return None
    return frozenset(
        name.lower() for name in connector.get_column_names(object_path=object_path)
    )


class ExecutionTableColumns:
    """Process cache of the columns of the execution tables.

    The execution backends check the columns of their tables once per
    process, not once per flow: a batch builds one manager per flow on the
    same tables. A process opens one profile per connection name, so the
    connection type, its name and the table path identify a table.

    Example:
        >>> ExecutionTableColumns.get(
        ...     connector,
        ...     object_path="sales._nld_execution_history",
        ... )  # doctest: +SKIP
        frozenset({'flow_uid', 'flow_name', ...})
    """

    _columns_by_table: ClassVar[dict[tuple[str, str, str], frozenset[str]]] = {}

    @classmethod
    def get(
        cls,
        connector: SQLDataConnector[Any],
        object_path: str,
    ) -> frozenset[str]:
        """Return the columns of a table, empty and not cached when it is missing."""
        connection_wrapper = connector.connection_wrapper
        cache_key = (
            str(connection_wrapper.type),
            connection_wrapper.name,
            object_path,
        )
        cached = cls._columns_by_table.get(cache_key)
        if cached is not None:
            return cached
        columns = read_table_columns(
            connector,
            object_path=object_path,
        )
        if columns is None:
            return frozenset()
        cls._columns_by_table[cache_key] = columns
        return columns


class SQLExecutionPeriodColumnsMixin(NldMixIn, abc.ABC):
    """Let a SQL execution backend run on tables that predate the period.

    ``period_key`` and ``scheduled_at`` were added to ``FlowExecutionInfo``
    after the execution tables of existing environments were created, and
    nld-core never alters them at run time (ADR 0003, ADR 0007). The
    backend leaves out of its reads and writes the period fields a table
    lacks, and its run logs one warning with the statements that add them.

    The backend sets ``_HISTORY_TABLE_NAME``, ``_STATE_TABLE_NAME`` and
    ``_PERIOD_COLUMN_TYPES`` (the type a new table gives each period
    column), calls ``_resolve_period_columns`` once its tables exist, and
    passes ``_history_exclude_fields`` and ``_state_exclude_fields`` to
    every read and write of those tables.

    Example:
        >>> class PostgreSQLExecutionBackendStateManager(
        ...     PostgreSQLBackendMixin,
        ...     SQLExecutionPeriodColumnsMixin,
        ...     ExecutionBackendStateManager[Psycopg2SQLConnector],
        ... ):
        ...     _HISTORY_TABLE_NAME = "_nld_execution_history"
        ...     _STATE_TABLE_NAME = "_nld_execution_state"
        ...     _PERIOD_COLUMN_TYPES = {
        ...         "period_key": "TEXT",
        ...         "scheduled_at": "TIMESTAMPTZ",
        ...     }  # doctest: +SKIP
    """

    _EXCLUDE_FIELDS: set[str]
    _HISTORY_TABLE_NAME: ClassVar[str]
    _PERIOD_COLUMN_TYPES: ClassVar[dict[str, str]]
    _STATE_TABLE_NAME: ClassVar[str]

    backend_connector: Any
    pydantic_manager: NldBaseModelManager

    _history_exclude_fields: set[str]
    _missing_period_columns: dict[str, list[str]]
    _period_columns_warned: bool
    _state_exclude_fields: set[str]

    @property
    @abc.abstractmethod
    def backend_schema_name(self) -> str:
        """Return the schema holding the execution tables."""
        raise NotImplementedError("'backend_schema_name' is not yet implemented")

    def _resolve_period_columns(self) -> None:
        """Exclude from the reads and writes the period fields a table lacks."""
        self._missing_period_columns = {}
        self._period_columns_warned = False
        exclude_fields_by_table: dict[str, set[str]] = {}
        for table_name in (self._HISTORY_TABLE_NAME, self._STATE_TABLE_NAME):
            missing_fields = self._find_missing_period_fields(table_name=table_name)
            exclude_fields_by_table[table_name] = self._EXCLUDE_FIELDS | set(
                missing_fields,
            )
            if missing_fields:
                table_reference = self.pydantic_manager.get_table_reference(
                    schema_name=self.backend_schema_name,
                    table_name=table_name,
                )
                self._missing_period_columns[table_reference] = missing_fields
        self._history_exclude_fields = exclude_fields_by_table[self._HISTORY_TABLE_NAME]
        self._state_exclude_fields = exclude_fields_by_table[self._STATE_TABLE_NAME]

    def _warn_missing_period_columns(self) -> None:
        """Log once the statements that would let the tables hold the period.

        Called when a run starts writing, so a manager that only reads, such
        as the one reading a predecessor's runs, never warns.
        """
        if not self._missing_period_columns or self._period_columns_warned:
            return
        self._period_columns_warned = True
        statements = [
            f"ALTER TABLE {table_reference} ADD COLUMN {column} "
            f"{self._PERIOD_COLUMN_TYPES[column]}"
            for table_reference, columns in self._missing_period_columns.items()
            for column in columns
        ]
        self.log_event(
            ExecutionPeriodColumnsMissing(
                missing_columns=dict(self._missing_period_columns),
                statements=statements,
            ),
        )

    def _find_missing_period_fields(self, table_name: str) -> list[str]:
        """Return the period fields a table lacks, none when it is missing."""
        columns = ExecutionTableColumns.get(
            self.backend_connector,
            object_path=f"{self.backend_schema_name}.{table_name}",
        )
        if not columns:
            return []
        return [field for field in EXECUTION_PERIOD_FIELDS if field not in columns]

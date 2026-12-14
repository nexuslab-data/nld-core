from typing import Any

from nld.connector.base.connector import SQLDataConnector
from nld.pydantic import NldBaseModel


class EnsuredBackendTables(NldBaseModel):
    """The metadata backend tables and schemas one deploy run has checked.

    Every step of a deploy run makes sure the backend tables it touches
    exist: planning, applying, the deploy lock and the scope record. Each
    check is a catalog query, so the run remembers what it checked, keyed
    by connection, schema and table, and asks the catalog once per table
    and schema. A table missing at its first check is created then; an
    existing one is left as is, since backend tables are never altered.

    One instance lives for one run: the planner hands it to the executor
    through the change set. It must never outlive the run, or a later run
    would miss the tables dropped in between.
    """

    ensured_tables: set[tuple[str, str, str]] = set()
    verified_schemas: set[tuple[str, str]] = set()

    def ensure_table(
        self,
        connector: SQLDataConnector[Any],
        model_class: type[NldBaseModel],
        schema_name: str,
        table_name: str,
        track_timestamps: bool = False,
    ) -> None:
        """Create the table when missing, on the run's first request only."""
        table_key = (connector.connection_wrapper.name, schema_name, table_name)
        if table_key in self.ensured_tables:
            return
        connector.get_model_manager().create_table(
            model_class=model_class,
            schema_name=schema_name,
            table_name=table_name,
            table_exists="skip",
            track_timestamps=track_timestamps,
        )
        self.ensured_tables.add(table_key)

    def does_schema_exist(
        self,
        connector: SQLDataConnector[Any],
        schema_name: str,
    ) -> bool:
        """Tell whether the schema exists, reading the catalog until it does."""
        schema_key = (connector.connection_wrapper.name, schema_name)
        if schema_key in self.verified_schemas:
            return True
        if not connector.does_schema_exist(schema=schema_name):
            return False
        self.verified_schemas.add(schema_key)
        return True

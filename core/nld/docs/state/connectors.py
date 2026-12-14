from typing import Any

from nld.connector.base.connector import DataConnector, SQLDataConnector
from nld.docs.state.errors import categorise_backend_error
from nld.docs.state.target import select_connection_profile
from nld.task.context import NldExecutionContext


class StateConnectorUnavailableError(RuntimeError):
    """A backend that could not be opened, with the category shown for it."""


class StateConnectorPool:
    """The connectors of one state collection, read-only and short-lived.

    The execution context keeps one connector per connection *name* for the
    life of the process and ignores the profile once it is loaded. A state
    read cannot live with either: reading another environment through a
    connector opened earlier would show the wrong one, and a connection left
    open between two refreshes holds a transaction, hence locks, on the
    metadata tables a deployment wants to alter. Every collection therefore
    opens its own connectors and closes them when it ends.
    """

    def __init__(
        self,
        execution_context: NldExecutionContext,
        profile_name: str | None = None,
    ) -> None:
        self.execution_context = execution_context
        self.profile_name = profile_name
        self._connectors: dict[tuple[str, str | None], DataConnector[Any]] = {}
        self._failures: dict[tuple[str, str | None], str] = {}

    def __enter__(self) -> "StateConnectorPool":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def get(
        self,
        connection_name: str,
        pinned_profile_name: str | None = None,
    ) -> DataConnector[Any]:
        """Return the opened connector, trying each connection only once.

        A connection that already refused one flow refuses them all:
        retrying it per flow multiplies one timeout by the flow count.
        """
        key = (connection_name, pinned_profile_name)
        if key in self._failures:
            raise StateConnectorUnavailableError(self._failures[key])
        if key not in self._connectors:
            try:
                self._connectors[key] = self._open(
                    connection_name=connection_name,
                    pinned_profile_name=pinned_profile_name,
                )
            except Exception as error:
                self._failures[key] = categorise_backend_error(error=error)
                raise StateConnectorUnavailableError(self._failures[key]) from error
        return self._connectors[key]

    def _open(
        self,
        connection_name: str,
        pinned_profile_name: str | None,
    ) -> DataConnector[Any]:
        """Open one connection on the target profile, read-only if it can be."""
        connection_config = (
            self.execution_context.connection_configs.get_connection_config(
                connection_name=connection_name,
            )
        )
        factory = self.execution_context.connector_factory
        factory.load_plugin(connection_config.type)
        connector = factory.create_new_connector(
            connection_config=connection_config,
            profile_name=select_connection_profile(
                connection_config=connection_config,
                target_profile=self.profile_name,
                pinned_profile=pinned_profile_name,
            ),
        )
        connector.open_connection()
        if isinstance(connector, SQLDataConnector):
            connector.set_session_read_only()
        return connector

    def close(self) -> None:
        """Close every connection this collection opened."""
        for connector in self._connectors.values():
            try:
                connector.close_connection()
            except Exception as error:  # noqa: BLE001 - the state is already read
                categorise_backend_error(error=error)
        self._connectors = {}
        self._failures = {}

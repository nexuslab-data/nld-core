from nld.logging import DebugEvent, ErrorEvent, InfoEvent, WarnEvent


class ExecutionBackendLoadSuccessful(DebugEvent):
    """Event for successful backend manager loading"""

    def __init__(self, backend_type: str) -> None:
        super().__init__()
        self.backend_type = backend_type

    def code(self) -> str:
        return "EXEC-BACKEND-101"

    def message(self) -> str:
        return (
            f"Execution backend manager for '{self.backend_type}' loaded successfully"
        )


class ExecutionBackendEngineInitialized(InfoEvent):
    """Event for engine-specific execution backend manager initialization."""

    def __init__(
        self,
        backend_type: str,
        engine: str,
        manager_class: str,
    ) -> None:
        super().__init__()
        self.backend_type = backend_type
        self.engine = engine
        self.manager_class = manager_class

    def code(self) -> str:
        return "EXEC-BACKEND-102"

    def message(self) -> str:
        return (
            f"Execution state backend manager '{self.manager_class}' initialized "
            f"(backend='{self.backend_type}', engine='{self.engine}')"
        )


class ExecutionPeriodColumnsMissing(WarnEvent):
    """Warn that an execution table predates the execution period.

    The run goes on and records everything but the period: the upgrade
    adds nullable columns and is optional (ADR 0007, section 9). The
    message gives the statements to run, one per missing column.

    Example:
        >>> event = ExecutionPeriodColumnsMissing(
        ...     missing_columns={'"_nld_execution_state"': ["period_key"]},
        ...     statements=[
        ...         'ALTER TABLE "_nld_execution_state" ADD COLUMN period_key TEXT',
        ...     ],
        ... )
        >>> event.code()
        'EXEC-BACKEND-103'
    """

    def __init__(
        self,
        missing_columns: dict[str, list[str]],
        statements: list[str],
    ) -> None:
        super().__init__()
        self.missing_columns = missing_columns
        self.statements = statements

    def code(self) -> str:
        return "EXEC-BACKEND-103"

    def message(self) -> str:
        tables = ", ".join(
            f"{table} ({', '.join(columns)})"
            for table, columns in self.missing_columns.items()
        )
        statements = "\n".join(f"  {statement};" for statement in self.statements)
        return (
            f"Execution period not recorded: the execution tables lack its "
            f"columns: {tables}. The run goes on without it. To record it, "
            f"add the nullable columns, at any time (ADR 0007, section 9):\n"
            f"{statements}"
        )


class ExecutionBackendImportError(ErrorEvent):
    """Event for backend import error"""

    def __init__(self, backend_type: str, exc: str) -> None:
        super().__init__()
        self.backend_type = backend_type
        self.exc = exc

    def code(self) -> str:
        return "EXEC-BACKEND-191"

    def message(self) -> str:
        return (
            f"Failed to import execution backend manager "
            f"for '{self.backend_type}': {self.exc}"
        )


class ExecutionBackendLoadError(ErrorEvent):
    """Event for backend loading error"""

    def __init__(self, exc_info: str) -> None:
        super().__init__()
        self.exc_info = exc_info

    def code(self) -> str:
        return "EXEC-BACKEND-192"

    def message(self) -> str:
        return f"Error loading execution backend manager: {self.exc_info}"

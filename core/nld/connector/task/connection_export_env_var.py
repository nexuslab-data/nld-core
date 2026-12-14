import re
import shlex
import sys
from typing import Any

from nld.connector.base.config_source import (
    DATA_CONNECTION_ENV_VAR_PREFIX,
)
from nld.connector.base.exceptions import (
    UnavailableConnectionConfigException,
    UnsafeEnvironmentVariableNameException,
)
from nld.parameters import ExecutionParameterDefinition
from nld.task import BaseRunStatus, StandardTask
from nld.task.context import NldExecutionContext

_SAFE_ENV_VAR_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")


class ConnectionExportEnvironmentVariablesTask(StandardTask):
    """
    Export environment variables for a connection to the parent terminal.

    To load variables into your current shell, use eval:
        eval "$(nld connection export-env-var --connection-name <name>)"
    """

    init_params = []
    run_params = [
        "connection_name",
        ExecutionParameterDefinition(name="profile_name", mandatory=False),
    ]

    def __init__(
        self,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.execution_context = NldExecutionContext.require_current()

    def _build_export_statements(
        self,
        connection_name: str,
        profile_name: str | None,
    ) -> list[str]:
        """Build the list of export statements for the connection."""
        key_prefix = f"{DATA_CONNECTION_ENV_VAR_PREFIX}__{connection_name}"

        connection_config = (
            self.execution_context.connection_configs.get_connection_config(
                connection_name=connection_name
            )
        )

        params = connection_config.get_parameters_for_profile(profile_name=profile_name)

        # A profile can repeat the connection-level settings, so they share one
        # mapping with the parameters and each variable is exported only once.
        settings: dict[str, Any] = {"type": connection_config.type}
        if connection_config.custom_connector is not None:
            settings["custom_connector"] = connection_config.custom_connector
        settings.update(sorted(params.items()))

        return [
            self._build_export_statement(
                f"{key_prefix}__{key}",
                value=value,
            )
            for key, value in settings.items()
        ]

    @staticmethod
    def _build_export_statement(
        name: str,
        value: Any,
    ) -> str:
        """Build one export statement that is safe to pass to ``eval``.

        The shell must assign the configured value as is, since a
        password is not under the control of the person who loads it.
        """
        env_var_name = name.upper().replace("-", "_")
        if _SAFE_ENV_VAR_NAME.fullmatch(env_var_name) is None:
            raise UnsafeEnvironmentVariableNameException(env_var_name)
        return f"export {env_var_name}={shlex.quote(str(value))}"

    def run(  # type: ignore[override]
        self,
        connection_name: str,
        profile_name: str | None = None,
        **kwargs: Any,
    ) -> bool:
        run_status = BaseRunStatus.SUCCESS.value

        try:
            statements = self._build_export_statements(
                connection_name=connection_name,
                profile_name=profile_name,
            )

            is_interactive = sys.stdout.isatty()

            if is_interactive:
                print("\n# To load these variables into your current shell, run:")
                profile_arg = f" --profile-name {profile_name}" if profile_name else ""
                print(
                    f'# eval "$(nld connection export-env-var '
                    f'--connection-name {connection_name}{profile_arg})"'
                )
                print(f"\n# Connection: {connection_name}")
                if profile_name:
                    print(f"# Profile: {profile_name}")
                print("")

            for statement in statements:
                print(statement)

            if is_interactive:
                print("")

        except UnavailableConnectionConfigException:
            self.log_error(f"Connection '{connection_name}' not found")
            run_status = BaseRunStatus.FAIL.value
        except UnsafeEnvironmentVariableNameException:
            raise
        except Exception as exc:
            self.log_error(f"Error exporting connection '{connection_name}': {exc}")
            run_status = BaseRunStatus.FAIL.value

        return run_status

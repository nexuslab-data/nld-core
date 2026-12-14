import os
from typing import Any

from pydantic import ConfigDict, Field, field_validator

from nld.pydantic import NldBaseModel
from nld.utils import validate_period_timezone

from .project_exceptions import (
    NldEnvironmentError,
    NldUnknownEnvironmentError,
)

NLD_ENVIRONMENT_ENV_VAR = "NLD__ENVIRONMENT"


class EnvironmentSchedulingConfig(NldBaseModel):
    """Scheduling settings of a single named environment.

    ``timezone`` is the IANA zone every cron of the environment is evaluated
    in, so nld-core, not the scheduler's default, decides when a flow is
    expected to run. Left unset, crons are evaluated in UTC and
    ``nld scheduling validate`` warns. Unknown keys are refused, so a
    misspelt ``timzone`` is an error rather than a silent UTC calendar.

    Example YAML:
        scheduling:
          timezone: Europe/Paris
    """

    model_config = ConfigDict(extra="forbid")

    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str | None) -> str | None:
        """Refuse a timezone name that zoneinfo does not know."""
        if value is None:
            return None
        try:
            return validate_period_timezone(value)
        except ValueError as error:
            raise ValueError(
                f"Unknown scheduling timezone '{value}': expected an IANA name "
                "such as Europe/Paris"
            ) from error


class EnvironmentConfig(NldBaseModel):
    """Configuration of a single named environment.

    An environment selects a connection profile (resolved through the existing
    connection profile mechanism), may override project-level variables for
    that environment only, and declares its scheduling settings (the timezone
    its crons are evaluated in).
    """

    connection_profile: str | None = None
    scheduling: EnvironmentSchedulingConfig = Field(
        default_factory=EnvironmentSchedulingConfig,
    )
    variables: dict[str, str] = Field(default_factory=dict)


class EnvironmentsConfig(NldBaseModel):
    """Project-level set of named environments.

    Loaded from the ``environments`` block of ``nld_project.yml``. The active
    environment is resolved with the precedence ``--env`` flag (explicit) →
    ``NLD__ENVIRONMENT`` variable → ``default``.

    Example YAML:
        environments:
          default: prd
          values:
            dev:
              connection_profile: dev
              variables:
                schema_name: opendata_dev
            prd:
              connection_profile: default
              scheduling:
                timezone: Europe/Paris
    """

    default: str | None = None
    values: dict[str, EnvironmentConfig] = Field(default_factory=dict)

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> "EnvironmentsConfig":
        """Build an EnvironmentsConfig from a project dict's ``environments`` block."""
        return cls.model_validate(
            raw or {},
            context=context,
        )

    def get_environment_names(self) -> list[str]:
        """Return all declared environment names."""
        return list(self.values.keys())

    def has(self, name: str) -> bool:
        """Whether an environment with this name is declared."""
        return name in self.values

    def get(self, name: str) -> EnvironmentConfig:
        """Return a declared environment by name, raising when unknown."""
        if name not in self.values:
            raise NldUnknownEnvironmentError(
                environment=name,
                available=self.get_environment_names(),
            )
        return self.values[name]

    def get_scheduling_timezone(self, name: str) -> str | None:
        """Return the scheduling timezone an environment declares, or None.

        Never raises: a FlowTask may schedule an environment that
        ``nld_project.yml`` does not declare, and its crons then run in UTC
        like those of a declared environment without a timezone.

        Example:
            >>> EnvironmentsConfig.from_dict(
            ...     {"values": {"prd": {"scheduling": {"timezone": "Europe/Paris"}}}},
            ... ).get_scheduling_timezone("prd")
            'Europe/Paris'
        """
        environment = self.values.get(name)
        if environment is None:
            return None
        return environment.scheduling.timezone

    def resolve_name(self, requested: str | None = None) -> str:
        """Resolve the active environment name.

        Precedence: explicit ``requested`` (the ``--env`` flag) → the
        ``NLD__ENVIRONMENT`` environment variable → the declared ``default``.
        When environments are declared, the resolved name must be one of them.
        """
        candidate = requested or os.getenv(NLD_ENVIRONMENT_ENV_VAR) or self.default
        if candidate is None:
            raise NldEnvironmentError(
                "No environment specified: pass --env, set NLD__ENVIRONMENT, "
                "or declare environments.default in nld_project.yml"
            )
        if self.values and candidate not in self.values:
            raise NldUnknownEnvironmentError(
                environment=candidate,
                available=self.get_environment_names(),
            )
        return candidate

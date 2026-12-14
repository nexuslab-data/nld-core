import os

from nld.connector.base.config import ConnectionConfig
from nld.project import NLD_ENVIRONMENT_ENV_VAR, EnvironmentsConfig
from nld.pydantic import NldBaseModel

# The name `nld connection list` gives to the parameters declared directly on
# a connection, outside any named profile.
DEFAULT_PROFILE_NAME: str = "default"


class DocsStateTarget(NldBaseModel):
    """Which running system the live state is read from.

    ``connection_profile`` is None for the connection's own parameters, the
    ones used when no profile is named.
    """

    environment: str | None = None
    connection_profile: str | None = None

    @property
    def profile_label(self) -> str:
        """The profile as a reader names it, the implicit one included."""
        return self.connection_profile or DEFAULT_PROFILE_NAME

    @property
    def is_unbound(self) -> bool:
        """Whether an environment was asked for that selects no profile.

        The state is then read through the default profile, which on a
        laptop is usually not the environment named.
        """
        return self.environment is not None and self.connection_profile is None

    @classmethod
    def resolve(
        cls,
        environments: EnvironmentsConfig,
        environment: str | None = None,
        profile_name: str | None = None,
    ) -> "DocsStateTarget":
        """Resolve the target from the command line and the project.

        The environment is ``--env``, else ``NLD__ENVIRONMENT``. The declared
        ``environments.default`` is deliberately not used: it would label the
        state of whatever database answers with the name of, typically,
        production.

        The profile is ``--profile-name``, else the one the environment
        declares.
        """
        requested = environment or os.getenv(NLD_ENVIRONMENT_ENV_VAR)
        resolved = environments.resolve_name(requested) if requested else None
        profile = profile_name
        if profile is None and resolved is not None and environments.has(resolved):
            profile = environments.get(resolved).connection_profile
        return cls(
            environment=resolved,
            connection_profile=None if profile == DEFAULT_PROFILE_NAME else profile,
        )


def select_connection_profile(
    connection_config: ConnectionConfig,
    target_profile: str | None,
    pinned_profile: str | None = None,
) -> str | None:
    """The profile one connection is opened with.

    A connection that does not declare the target profile is not silently
    read through its default one: the state of another environment would be
    shown under the requested name. Opening it raises, and the page reports
    that connection as misconfigured.
    """
    profile = target_profile if target_profile is not None else pinned_profile
    if (
        profile == DEFAULT_PROFILE_NAME
        and profile not in connection_config.get_profile_names()
    ):
        return None
    return profile

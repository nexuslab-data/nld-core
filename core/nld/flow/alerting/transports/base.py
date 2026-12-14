import abc
from collections.abc import Mapping
from typing import Any, ClassVar

import requests

from nld.exceptions import NldRuntimeException, NotImplementedMethodException
from nld.flow.alerting.models import FlowAlert
from nld.utils.mixin import NldMixIn
from nld.utils.string_utils import mask_values, truncate_text
from nld.utils.variable_utils import read_non_empty_env_var

# A failed delivery quotes the start of the answer, enough to read the reason.
MAX_RESPONSE_TEXT_LENGTH = 200


class FlowAlertDeliveryException(NldRuntimeException):
    """An alert transport could not deliver an alert.

    Its message never carries the transport's secrets: the transports put
    them in the URL they post to, and ``requests`` quotes that URL in every
    error it raises. Raised without a cause or context for the same reason,
    so a logged traceback cannot leak them either.
    """


class FlowAlertTransport(NldMixIn, abc.ABC):
    """One alerting technology: a way of delivering a ``FlowAlert``.

    Class attributes describe the transport so that readers — the project
    loader, ``nld scheduling info``, a scheduling generator — can reason
    about it without instantiating it:

    - ``name``: the key a project uses in ``alerting.transports``.
    - ``required_env_vars`` / ``optional_env_vars``: what the transport
      reads from the environment, secrets first (a webhook, a bot token),
      named after ``transport_env_var``.
    - ``settings_keys``: what it accepts under its own block of the
      declaration (``alerting.<name>``), for non-secret settings such as a
      channel name or a chat id.

    ``from_environment`` builds an instance from those two sources and
    returns None when the environment does not provide what the transport
    needs: an undeployed secret disables the transport, it never makes a
    run fail. ``send`` raises on failure; the service catches, logs and
    reports the alert as not delivered.

    A transport that holds a secret returns it from ``secret_values``: the
    service masks those values in whatever it logs about the transport.
    ``post_json`` posts without letting the URL reach an error message.
    """

    name: ClassVar[str] = ""
    optional_env_vars: ClassVar[tuple[str, ...]] = ()
    required_env_vars: ClassVar[tuple[str, ...]] = ()
    settings_keys: ClassVar[tuple[str, ...]] = ()

    def __init__(self) -> None:
        super().__init__()

    @classmethod
    def env_vars(cls) -> tuple[str, ...]:
        """Every environment variable the transport reads, required first."""
        return (*cls.required_env_vars, *cls.optional_env_vars)

    @classmethod
    def missing_env_vars(cls, environ: Mapping[str, str]) -> list[str]:
        """The required variables the environment does not provide."""
        return [
            name
            for name in cls.required_env_vars
            if read_non_empty_env_var(
                environ=environ,
                name=name,
            )
            is None
        ]

    @classmethod
    def validate_settings(cls, settings: Mapping[str, Any]) -> list[str]:
        """Return one message per settings key the transport does not accept."""
        unknown = sorted(set(settings) - set(cls.settings_keys))
        if not unknown:
            return []
        return [
            f"alert transport '{cls.name}' does not accept settings {unknown}; "
            f"accepted: {sorted(cls.settings_keys)}"
        ]

    @classmethod
    def reject_invalid_settings(cls, settings: Mapping[str, Any]) -> None:
        """Raise ``ValueError`` when the settings carry keys it does not accept."""
        errors = cls.validate_settings(settings=settings)
        if errors:
            raise ValueError("; ".join(errors))

    @classmethod
    @abc.abstractmethod
    def from_environment(
        cls,
        settings: Mapping[str, Any],
        environ: Mapping[str, str],
    ) -> "FlowAlertTransport | None":
        """Build the transport, None when the environment lacks what it needs."""
        raise NotImplementedMethodException(
            obj_class=cls,
            method_name="from_environment",
        )

    @abc.abstractmethod
    def send(self, alert: FlowAlert) -> None:
        """Deliver the alert, raising on failure."""
        raise NotImplementedMethodException(
            obj_class=type(self),
            method_name="send",
        )

    @property
    def secret_values(self) -> tuple[str, ...]:
        """The secrets this transport holds, masked in every log line about it."""
        return ()

    def mask_secrets(self, text: str) -> str:
        """Return ``text`` with this transport's secrets masked."""
        return mask_values(
            text,
            values=self.secret_values,
        )

    def post_json(
        self,
        url: str,
        payload: Mapping[str, Any],
        timeout_seconds: float,
        display_url: str,
    ) -> None:
        """POST ``payload`` as JSON to ``url``, raising without the URL on failure.

        ``display_url`` stands for ``url`` in the error message, with the
        secret part masked. The error is raised outside the ``except``
        block, so it has no context: the ``requests`` exception, whose text
        quotes ``url``, is gone with the block.

        Example:
            A revoked Slack webhook raises ``FlowAlertDeliveryException``
            with "alert transport 'slack' got HTTP 404 Not Found from
            https://hooks.slack.com/***: no_service".
        """
        error_message: str | None = None
        try:
            response = requests.post(
                url,
                json=payload,
                timeout=timeout_seconds,
            )
            response.raise_for_status()
        except requests.HTTPError as ex:
            error_message = self._describe_http_error(
                error=ex,
                display_url=display_url,
            )
        except requests.RequestException as ex:
            error_message = (
                f"alert transport '{self.name}' could not post to {display_url}: "
                f"{ex.__class__.__name__}"
            )
        if error_message is not None:
            raise FlowAlertDeliveryException(self.mask_secrets(text=error_message))

    def _describe_http_error(
        self,
        error: requests.HTTPError,
        display_url: str,
    ) -> str:
        """Name the status and quote the start of the answer, not the URL."""
        response = error.response
        if response is None:
            return f"alert transport '{self.name}' got an HTTP error from {display_url}"
        message = (
            f"alert transport '{self.name}' got HTTP {response.status_code} "
            f"{response.reason or ''}".rstrip()
            + f" from {display_url}"
        )
        answer = truncate_text(
            text=(response.text or "").strip(),
            limit=MAX_RESPONSE_TEXT_LENGTH,
        )
        if answer:
            message += f": {answer}"
        return message

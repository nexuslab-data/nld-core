import json
import os
from collections.abc import Callable
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import ValidationError

from nld.docs.models import ProjectSnapshot
from nld.docs.state.errors import categorise_backend_error
from nld.docs.state.store import SYNC_TRIGGER_MANUAL, DocsSyncSchedule
from nld.docs.state.sync import NOT_SYNCED_MESSAGE, DocsStateSynchronizer

API_PREFIX: str = "/api/"
API_SNAPSHOT_PATH: str = "/api/snapshot"
API_STATE_PATH: str = "/api/state"
API_HEALTH_PATH: str = "/api/health"
API_ADMIN_SYNC_PATH: str = "/api/admin/sync"
API_ADMIN_SCHEDULE_PATH: str = "/api/admin/schedule"

# The largest body a POST may carry: the schedule is a few fields.
MAX_REQUEST_BODY_BYTES: int = 4096

# ``POST /api/admin/sync?scope=all`` syncs every project the server reads.
SYNC_SCOPE_QUERY_PARAMETER: str = "scope"
SYNC_SCOPE_ALL: str = "all"

# A sync is started, and the schedule changed, by the page only: the header
# cannot be sent by a form or a link of another site, and a script of another
# origin cannot send it without a preflight this server never answers.
SYNC_REQUEST_HEADER: str = "X-NLD-Docs-Request"
SYNC_REQUEST_HEADER_VALUE: str = "sync"

STATE_DISABLED_MESSAGE: str = "The live-state layer is disabled for this server."

DEFAULT_HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765

LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

RouteHandler = Callable[
    ["DocsRequestHandler", "DocsServedSite", dict[str, list[str]]], None
]


def is_loopback_host(host: str) -> bool:
    """Whether a bind address keeps the server on this machine only."""
    return host in LOOPBACK_HOSTS


class DocsServedSite:
    """The documents the API answers with for one project.

    The live state is the one ``synchronizer`` last stored under
    ``state_key``; a platform shares one synchroniser between its projects.
    """

    def __init__(
        self,
        snapshot: ProjectSnapshot,
        synchronizer: DocsStateSynchronizer | None = None,
        state_key: str | None = None,
    ) -> None:
        self.synchronizer = synchronizer
        self.state_key = state_key or snapshot.project.name
        self.snapshot_json = json.dumps(
            snapshot.model_dump(mode="json"),
            ensure_ascii=False,
            default=str,
        )


class DocsRequestHandler(SimpleHTTPRequestHandler):
    """Serves the generated site plus the docs API.

    The state endpoint answers with what the last sync stored, so a page
    never waits on a backend, and the server comes up even when no
    environment is reachable, which is the normal case on a laptop. The
    writes the API accepts are asking for a sync and setting its schedule.

    A platform serves one site per project in its own folder, and each page
    calls the API relative to itself. ``sites`` is therefore keyed by that
    folder, the empty one being the site served at the root.
    """

    # The body of the POST being answered.
    request_body: bytes = b""

    # Set while a file of the site answers. A site is rebuilt each time it
    # is served, so the browser checks a file again before using its copy:
    # a page must never run a script older than the snapshot beside it.
    serving_site_file: bool = False

    def __init__(
        self,
        *args: Any,
        site_folder_path: str,
        sites: dict[str, DocsServedSite],
        **kwargs: Any,
    ) -> None:
        self.site_folder_path = site_folder_path
        self.sites = sites
        super().__init__(
            *args,
            directory=site_folder_path,
            **kwargs,
        )

    def _resolve(
        self,
        routes: dict[str, RouteHandler],
    ) -> tuple[RouteHandler | None, DocsServedSite | None, dict[str, list[str]]]:
        """Find the API route and the project site a request path names."""
        parsed = urlsplit(self.path)
        folder, separator, endpoint = unquote(parsed.path).rpartition(API_PREFIX)
        route = routes.get(API_PREFIX + endpoint) if separator else None
        return route, self.sites.get(folder.strip("/")), parse_qs(parsed.query)

    def do_GET(self) -> None:  # noqa: N802 - imposed by BaseHTTPRequestHandler
        """Answer the API paths, and fall back to the static site."""
        route, site, query = self._resolve(routes=API_ROUTES)
        if route is None or site is None:
            self.serving_site_file = True
            super().do_GET()
            return
        self.serving_site_file = False
        route(self, site, query)

    def do_HEAD(self) -> None:  # noqa: N802 - imposed by BaseHTTPRequestHandler
        """Answer the headers of a file of the site."""
        self.serving_site_file = True
        super().do_HEAD()

    def end_headers(self) -> None:
        """Ask the browser to check a file of the site before reusing it."""
        if self.serving_site_file:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_POST(self) -> None:  # noqa: N802 - imposed by BaseHTTPRequestHandler
        """Answer the API paths that change something; nothing else is posted to."""
        route, site, query = self._resolve(routes=API_POST_ROUTES)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_REQUEST_BODY_BYTES:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        self.request_body = self.rfile.read(length) if length else b""
        if route is None or site is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        route(self, site, query)

    def log_message(
        self,
        format: str,  # noqa: A002 - imposed by BaseHTTPRequestHandler
        *args: Any,
    ) -> None:
        """Silence the default per-request logging on stderr."""

    def _write_health(
        self,
        site: DocsServedSite,
        query: dict[str, list[str]],
    ) -> None:
        """Say the server is up and whether it can answer for the live state."""
        self._write_json(
            payload={
                "status": "ok",
                "state_enabled": site.synchronizer is not None,
            },
        )

    def _write_snapshot(
        self,
        site: DocsServedSite,
        query: dict[str, list[str]],
    ) -> None:
        """Serve the snapshot the site was built from."""
        self._write_raw_json(body=site.snapshot_json)

    def _write_state(
        self,
        site: DocsServedSite,
        query: dict[str, list[str]],
    ) -> None:
        """Serve the state the last sync stored, degrading on any failure.

        Before the first sync of a project ends, the request waits for it.
        """
        if site.synchronizer is None:
            self._write_json(
                payload={"available": False, "message": STATE_DISABLED_MESSAGE},
            )
            return
        try:
            document = site.synchronizer.state_document(project=site.state_key)
        except Exception as error:  # noqa: BLE001 - the UI shows the category
            self._write_json(
                payload={
                    "available": False,
                    "message": categorise_backend_error(error=error),
                },
            )
            return
        if document is None:
            last_sync = site.synchronizer.last_sync(project=site.state_key)
            self._write_json(
                payload={
                    "available": False,
                    "synced": False,
                    "message": (
                        f"The live state could not be synchronised: "
                        f"{last_sync.message}."
                        if last_sync is not None and last_sync.message
                        else NOT_SYNCED_MESSAGE
                    ),
                },
            )
            return
        self._write_raw_json(body=document)

    def _write_sync_status(
        self,
        site: DocsServedSite,
        query: dict[str, list[str]],
    ) -> None:
        """Describe the store, the schedule and the last syncs, for the Admin page."""
        if site.synchronizer is None:
            self._write_json(
                payload={"enabled": False, "message": STATE_DISABLED_MESSAGE},
            )
            return
        self._write_json(
            payload=self._sync_status(
                state_key=site.state_key, synchronizer=site.synchronizer
            )
        )

    @staticmethod
    def _sync_status(
        state_key: str, synchronizer: DocsStateSynchronizer
    ) -> dict[str, Any]:
        """The status the Admin page draws, after a read or a schedule change."""
        return {
            "enabled": True,
            "project": state_key,
            **synchronizer.status(),
        }

    def _start_sync(
        self,
        site: DocsServedSite,
        query: dict[str, list[str]],
    ) -> None:
        """Ask for a sync of this project, or with ``?scope=all`` of every one."""
        if not self._is_sync_request_from_page():
            self._write_json(
                payload={
                    "accepted": False,
                    "message": "A sync is started from the Admin page of the site.",
                },
                status=HTTPStatus.FORBIDDEN,
            )
            return
        if site.synchronizer is None:
            self._write_json(
                payload={"accepted": False, "message": STATE_DISABLED_MESSAGE},
                status=HTTPStatus.CONFLICT,
            )
            return
        scope = query.get(SYNC_SCOPE_QUERY_PARAMETER, [""])[0]
        accepted = site.synchronizer.request_sync(
            projects=None if scope == SYNC_SCOPE_ALL else [site.state_key],
            trigger=SYNC_TRIGGER_MANUAL,
        )
        self._write_json(
            payload={
                "accepted": accepted,
                "message": (
                    "Sync started."
                    if accepted
                    else "A sync is already running; this one was not queued."
                ),
                "project": site.state_key,
                **site.synchronizer.status(),
            },
            status=HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT,
        )

    def _save_schedule(
        self,
        site: DocsServedSite,
        query: dict[str, list[str]],
    ) -> None:
        """Switch the automatic sync on or off, and set when it runs.

        One schedule serves every project the server reads.
        """
        if not self._is_sync_request_from_page():
            self._write_json(
                payload={
                    "saved": False,
                    "message": "The schedule is set from the Admin page of the site.",
                },
                status=HTTPStatus.FORBIDDEN,
            )
            return
        if site.synchronizer is None:
            self._write_json(
                payload={"saved": False, "message": STATE_DISABLED_MESSAGE},
                status=HTTPStatus.CONFLICT,
            )
            return
        try:
            schedule = DocsSyncSchedule.model_validate_json(self.request_body or b"{}")
        except ValidationError as error:
            self._write_json(
                payload={
                    "saved": False,
                    "message": "The schedule is not valid: "
                    + "; ".join(
                        f"{'.'.join(str(part) for part in issue['loc']) or 'body'}: "
                        f"{issue['msg']}"
                        for issue in error.errors()
                    ),
                },
                status=HTTPStatus.BAD_REQUEST,
            )
            return
        saved = site.synchronizer.set_schedule(schedule=schedule)
        self._write_json(
            payload={
                "saved": True,
                "message": (
                    f"Automatic sync switched on, every {saved.interval_minutes:g} "
                    f"minute(s)."
                    if saved.enabled
                    else "Automatic sync switched off."
                ),
                **self._sync_status(
                    state_key=site.state_key, synchronizer=site.synchronizer
                ),
            },
        )

    def _is_sync_request_from_page(self) -> bool:
        """Whether the request carries the page's header, from the page's origin."""
        if self.headers.get(SYNC_REQUEST_HEADER) != SYNC_REQUEST_HEADER_VALUE:
            return False
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return urlsplit(origin).netloc == (self.headers.get("Host") or "")

    def _write_json(
        self,
        payload: dict[str, Any],
        status: HTTPStatus = HTTPStatus.OK,
    ) -> None:
        """Serialise a payload and write it as a JSON response."""
        self._write_raw_json(
            body=json.dumps(
                payload,
                ensure_ascii=False,
                default=str,
            ),
            status=status,
        )

    def _write_raw_json(
        self,
        body: str,
        status: HTTPStatus = HTTPStatus.OK,
    ) -> None:
        """Write an already serialised JSON body."""
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)


API_ROUTES: dict[str, RouteHandler] = {
    API_HEALTH_PATH: DocsRequestHandler._write_health,
    API_SNAPSHOT_PATH: DocsRequestHandler._write_snapshot,
    API_STATE_PATH: DocsRequestHandler._write_state,
    API_ADMIN_SYNC_PATH: DocsRequestHandler._write_sync_status,
}

API_POST_ROUTES: dict[str, RouteHandler] = {
    API_ADMIN_SYNC_PATH: DocsRequestHandler._start_sync,
    API_ADMIN_SCHEDULE_PATH: DocsRequestHandler._save_schedule,
}


class DocsServer:
    """A local HTTP server for a generated site, or for a whole platform.

    ``snapshot`` describes the site at the root; ``project_sites`` the ones a
    platform serves from its sub-folders. ``synchronizer`` keeps their state
    in step with the backends while the server runs.
    """

    def __init__(
        self,
        site_folder_path: str,
        snapshot: ProjectSnapshot | None = None,
        synchronizer: DocsStateSynchronizer | None = None,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        project_sites: dict[str, DocsServedSite] | None = None,
    ) -> None:
        self.site_folder_path = site_folder_path
        self.synchronizer = synchronizer
        self.sites: dict[str, DocsServedSite] = dict(project_sites or {})
        if snapshot is not None:
            self.sites[""] = DocsServedSite(
                snapshot=snapshot,
                synchronizer=synchronizer,
            )
        self.host = host
        self.port = port
        self._http_server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        """The URL the site is reachable at."""
        host, port = self.address
        return f"http://{host}:{port}/"

    @property
    def address(self) -> tuple[str, int]:
        """The bound address, resolved after the socket is open."""
        if self._http_server is None:
            return self.host, self.port
        bound_host, bound_port = self._http_server.server_address[:2]
        return str(bound_host), int(bound_port)

    def create(self) -> ThreadingHTTPServer:
        """Bind the socket and return the underlying HTTP server."""
        if not os.path.isdir(self.site_folder_path):
            raise FileNotFoundError(
                f"The documentation site folder does not exist: {self.site_folder_path}"
            )

        handler = partial(
            DocsRequestHandler,
            site_folder_path=self.site_folder_path,
            sites=self.sites,
        )
        self._http_server = ThreadingHTTPServer(
            (self.host, self.port),
            handler,
        )
        return self._http_server

    def serve_forever(self) -> None:
        """Serve until the process is interrupted, syncing the state meanwhile."""
        http_server = self._http_server or self.create()
        if self.synchronizer is not None:
            self.synchronizer.start()
        try:
            http_server.serve_forever()
        finally:
            http_server.server_close()
            self._http_server = None
            if self.synchronizer is not None:
                self.synchronizer.stop()

    def shutdown(self) -> None:
        """Stop a server started in another thread.

        The serving thread forgets the server as it stops, possibly while
        this method still closes it: hold it in a local first.
        """
        http_server = self._http_server
        if http_server is not None:
            http_server.shutdown()
            http_server.server_close()
            self._http_server = None
        if self.synchronizer is not None:
            self.synchronizer.stop()

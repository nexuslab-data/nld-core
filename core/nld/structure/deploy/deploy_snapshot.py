from __future__ import annotations

from typing import Any

from nld.connector.base import LiveMaskingPolicy, MaskingPolicyState
from nld.connector.base.connector import SQLDataConnector
from nld.structure.deploy.structure_metadata_backend_manager import (
    StructureMetadataBackendManager,
)
from nld.structure.deploy.structure_metadata_models import StructureMetadataRow
from nld.structure.structure.structure import Structure


class DeploySnapshot:
    """The cached live state of one (connector, schema) deploy target.

    Owns the three caches a deploy run consults instead of re-querying
    per structure — the live structures (keyed by the connector's full
    object path), the recorded metadata state rows (keyed by
    ``(namespace, structure_name)``) and the schema's view-dependency
    graph — together with their write-through and invalidation rules.

    Built once per (connector, schema) per run and shared by every
    deploy manager targeting that pair, so planning and applying read
    the same state and post-DDL updates are visible to every later
    structure in the run.

    The prefetch reads the whole target, so after it a key missing
    from a cache is an object that does not exist: it is answered
    with ``None`` without a query. A cache miss falls back to a live,
    single-object read only for a key dropped with ``forget_*`` or
    when the caller skipped ``prefetch`` (correct, if unbatched).
    Every answer is memoized.
    """

    def __init__(
        self,
        connector: SQLDataConnector[Any],
        deploy_schema: str,
        metadata_manager: StructureMetadataBackendManager | None = None,
        metadata_schema: str | None = None,
    ) -> None:
        self._reader = connector.get_structure_reader()
        self._deploy_schema = deploy_schema
        self._metadata_manager = metadata_manager
        self._metadata_schema = metadata_schema
        self._live_structures: dict[str, Structure | None] = {}
        self._state_rows: dict[tuple[str, str], StructureMetadataRow | None] = {}
        self._dependent_views_graph: dict[str, list[str]] | None = None
        self._masking_policy_state: MaskingPolicyState | None = None
        self._masking_policy_bodies: dict[str, str | None] = {}
        self._forgotten_object_keys: set[str] = set()
        self._forgotten_state_row_keys: set[tuple[str, str]] = set()
        self._prefetched = False

    def prefetch(self) -> None:
        """Read the whole target once: live structures and state rows.

        One schema-wide read replaces the per-structure round trips
        every later consultation would otherwise pay (worst case on
        Snowflake: ~4 reader round trips per structure).

        Both reads are complete for their scope: every object of the
        deploy schema, and every state row ``read_state_row`` could
        return (both filter on ``fl_deleted = FALSE``). A structure
        that does not exist yet therefore costs no query at all.
        """
        self._live_structures = dict(
            self._reader.extract_all_structures(schema=self._deploy_schema),
        )
        if self._metadata_manager is not None and self._metadata_schema is not None:
            self._state_rows = dict(
                self._metadata_manager.read_all_state_rows(
                    metadata_schema=self._metadata_schema,
                ),
            )
        self._forgotten_object_keys.clear()
        self._forgotten_state_row_keys.clear()
        self._prefetched = True

    # ------------------------------------------------------------------
    # Live structures
    # ------------------------------------------------------------------

    def object_key(self, table_name: str) -> str:
        """Cache key of a live object: the connector's full object path.

        Bare names would let two same-named tables in different
        schemas overwrite each other whenever a prefetch spans more
        than one schema.
        """
        return self._reader.build_full_object_path(
            schema=self._deploy_schema,
            object_name=table_name,
        )

    def read_table(self, table_name: str) -> Structure | None:
        """Read a live table by physical name, consulting the cache.

        After a prefetch, a name the schema-wide read did not return is
        a table that does not exist, so no query is sent. Only a name
        dropped with ``forget_live_object`` is read live again.
        """
        cache_key = self.object_key(table_name=table_name)
        if cache_key not in self._live_structures:
            live_structure = None
            if not self._prefetched or cache_key in self._forgotten_object_keys:
                live_structures = self._reader.extract_structures(
                    schema=self._deploy_schema,
                    object_name=table_name,
                )
                live_structure = live_structures[0] if live_structures else None
            self._live_structures[cache_key] = live_structure
            self._forgotten_object_keys.discard(cache_key)
        return self._live_structures[cache_key]

    def set_live_structure(self, structure: Structure) -> None:
        """Write a just-deployed structure through to the cache."""
        cache_key = self.object_key(table_name=structure.name)
        self._live_structures[cache_key] = structure
        self._forgotten_object_keys.discard(cache_key)

    def forget_live_object(self, table_name: str) -> None:
        """Drop a physical name from the cache so its next read is live.

        For a name the run changed without knowing its new state, e.g.
        the old name of a table this run renamed.
        """
        cache_key = self.object_key(table_name=table_name)
        self._live_structures.pop(cache_key, None)
        self._forgotten_object_keys.add(cache_key)

    # ------------------------------------------------------------------
    # Metadata state rows
    # ------------------------------------------------------------------

    def get_state_row(
        self,
        namespace: str,
        structure_name: str,
    ) -> StructureMetadataRow | None:
        """Read the recorded state row of a structure, consulting the cache.

        After a prefetch, a structure the backend-wide read did not
        return has no recorded state, so no query is sent. Only a row
        dropped with ``forget_state_row`` is read live again.
        """
        if self._metadata_manager is None or self._metadata_schema is None:
            raise ValueError(
                "DeploySnapshot has no metadata backend configured — "
                "state rows cannot be read.",
            )
        key = (namespace, structure_name)
        if key not in self._state_rows:
            state_row = None
            if not self._prefetched or key in self._forgotten_state_row_keys:
                state_row = self._metadata_manager.read_state_row(
                    metadata_schema=self._metadata_schema,
                    structure_name=structure_name,
                    namespace=namespace,
                )
            self._state_rows[key] = state_row
            self._forgotten_state_row_keys.discard(key)
        return self._state_rows[key]

    def set_state_row(
        self,
        namespace: str,
        structure_name: str,
        row: StructureMetadataRow | None,
    ) -> None:
        """Write a just-recorded state row through to the cache."""
        key = (namespace, structure_name)
        self._state_rows[key] = row
        self._forgotten_state_row_keys.discard(key)

    def forget_state_row(
        self,
        namespace: str,
        structure_name: str,
    ) -> None:
        """Drop a state row from the cache so its next read is live.

        For a row the run changed without caching its new state, e.g.
        the old-name row a declared rename soft-deleted.
        """
        key = (namespace, structure_name)
        self._state_rows.pop(key, None)
        self._forgotten_state_row_keys.add(key)

    # ------------------------------------------------------------------
    # Dependent views
    # ------------------------------------------------------------------

    def dependent_views_graph(self) -> dict[str, list[str]]:
        """Return the schema's view-dependency graph, fetched once per run."""
        if self._dependent_views_graph is None:
            self._dependent_views_graph = self._reader.get_all_dependent_views(
                schema=self._deploy_schema,
            )
        return self._dependent_views_graph

    # ------------------------------------------------------------------
    # Masking policies
    # ------------------------------------------------------------------

    def masking_policy_state(self) -> MaskingPolicyState:
        """Return the nld masking policies of the schema, read once per run.

        Only called for a structure that declares or records a policy, so a
        project that never masks pays no query.
        """
        if self._masking_policy_state is None:
            self._masking_policy_state = self._reader.read_masking_policy_state(
                schema=self._deploy_schema,
            )
        return self._masking_policy_state

    def masking_policy_body(self, policy_name: str) -> str | None:
        """Return the live body of a policy, read once per policy name."""
        key = policy_name.lower()
        if key not in self._masking_policy_bodies:
            self._masking_policy_bodies[key] = self._reader.read_masking_policy_body(
                schema=self._deploy_schema,
                policy_name=key,
            )
        return self._masking_policy_bodies[key]

    def table_masking_policies(self, table_name: str) -> dict[str, str]:
        """Return the nld policy of each column of a table, lower-case."""
        attachments = self.masking_policy_state().attachments
        return dict(attachments.get(table_name.lower(), {}))

    def read_all_table_masking_policies(self, table_name: str) -> dict[str, str]:
        """Read every policy of a table live, nld's or not, qualified."""
        return self._reader.read_table_masking_policies(
            schema=self._deploy_schema,
            table_name=table_name,
        )

    def set_masking_policy(self, policy: LiveMaskingPolicy, body: str) -> None:
        """Write a just-created or updated policy through to the cache."""
        self.masking_policy_state().policies[policy.name.lower()] = policy
        self._masking_policy_bodies[policy.name.lower()] = body

    def set_table_masking_policies(
        self,
        table_name: str,
        policies: dict[str, str],
    ) -> None:
        """Write the attachments a table now carries through to the cache."""
        attachments = self.masking_policy_state().attachments
        if policies:
            attachments[table_name.lower()] = dict(policies)
        else:
            attachments.pop(table_name.lower(), None)

    def forget_table_masking_policies(self, table_name: str) -> None:
        """Drop the attachments cached for a table name this run renamed."""
        self.masking_policy_state().attachments.pop(table_name.lower(), None)

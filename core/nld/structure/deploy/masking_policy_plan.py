from __future__ import annotations

from typing import Any

from nld.connector.base import LiveMaskingPolicy
from nld.connector.base.connector import SQLDataConnector
from nld.exceptions import NldRuntimeException
from nld.governance.masking import MaskingPolicyResolver
from nld.pydantic.base_model import NldBaseModel
from nld.structure.deploy.deploy_snapshot import DeploySnapshot
from nld.structure.deploy.structure_diff_ddl_statement_builder import (
    BaseStructureDiffDDLStatementBuilder,
    DDLStatement,
)
from nld.structure.structure.structure import Structure

NLD_MASKING_POLICY_COMMENT_PREFIX = "nld masking policy "


class MaskingPolicyPlan(NldBaseModel):
    """What masking a structure needs: the policies and where they attach.

    ``field_policies`` maps the lower-case field name to the physical policy
    name. ``policy_statements`` create or update the policies and lead the
    change set. ``policy_bodies`` and ``policies`` feed the cache once the
    statements ran.
    """

    field_policies: dict[str, str] = {}
    policies: list[LiveMaskingPolicy] = []
    policy_bodies: dict[str, str] = {}
    policy_statements: list[DDLStatement] = []


class MaskingPolicyPlanner:
    """Plans the warehouse masking of one structure for a deploy.

    The plan is computed from the governance declarations and the live
    policies of the deploy schema. It refuses, before anything changes, the
    cases where the deploy itself would read or write masked values.
    """

    def __init__(
        self,
        connector: SQLDataConnector[Any],
        ddl_statement_builder: BaseStructureDiffDDLStatementBuilder,
        deploy_schema: str,
        resolver: MaskingPolicyResolver | None,
        snapshot: DeploySnapshot,
    ) -> None:
        self._connector = connector
        self._ddl_statement_builder = ddl_statement_builder
        self._deploy_schema = deploy_schema
        self._resolver = resolver
        self._snapshot = snapshot

    def plan(
        self,
        structure: Structure,
        namespace: str | None,
        recorded_masking: bool,
    ) -> MaskingPolicyPlan | None:
        """Plan the masking of a structure, None when it has nothing to mask.

        ``recorded_masking`` tells that the last deployment attached
        policies: they must be detached when no field resolves one any more.
        """
        if (
            self._resolver is None
            or namespace is None
            or not self._connector.get_deploy_capabilities().masking_policies
        ):
            return None
        resolved = self._resolver.resolve(
            structure=structure,
            namespace=namespace,
        )
        if not resolved.fields and not recorded_masking:
            return None

        field_policies: dict[str, str] = {}
        policy_sources: dict[str, tuple[str, str, list[str]]] = {}
        fields = {field.name.lower(): field for field in structure.get_all_fields()}
        for field_key, field_policy in sorted(resolved.fields.items()):
            field = fields[field_key]
            type_family = self._ddl_statement_builder.get_masking_policy_type_family(
                data_type=field.data_type,
            )
            if type_family is None:
                raise NldRuntimeException(
                    f"Field '{field.name}' of structure '{structure.name}' is "
                    f"sensitive but its type {field.data_type} cannot carry a "
                    "masking policy. Change the type or remove the "
                    "characterisation. Nothing was changed."
                )
            physical_name = self._ddl_statement_builder.build_masking_policy_name(
                policy_name=field_policy.policy.name,
                type_family=type_family,
            )
            self._check_entitled(
                structure=structure,
                declaration_id=field_policy.declaration_id,
                unmasked_roles=field_policy.policy.get_normalized_roles(),
            )
            field_policies[field_key] = physical_name
            policy_sources[physical_name] = (
                type_family,
                field_policy.declaration_id,
                field_policy.policy.get_normalized_roles(),
            )
        statements, policies, bodies = self._plan_policy_statements(
            policy_sources=policy_sources,
        )
        return MaskingPolicyPlan(
            field_policies=field_policies,
            policies=policies,
            policy_bodies=bodies,
            policy_statements=statements,
        )

    def check_rebuild_copy(
        self,
        structure: Structure,
        live_policies: dict[str, str],
        desired_policies: dict[str, str],
    ) -> None:
        """Refuse a REBUILD that would copy rows through a policy hiding them.

        The copy reads the old table, so a live policy that does not
        entitle the connection role makes the new table hold the masked
        value for good.
        """
        if self._resolver is None:
            return
        state = self._snapshot.masking_policy_state()
        desired_columns = {field.name.lower() for field in structure.get_all_fields()}
        for column, live_policy in sorted(live_policies.items()):
            if column not in desired_columns:
                continue
            if live_policy == desired_policies.get(column):
                continue
            declaration_id = self._declaration_id_of(
                comment=(
                    state.policies[live_policy].comment
                    if live_policy in state.policies
                    else ""
                ),
            )
            declaration = (
                self._resolver.get_declaration(declaration_id=declaration_id)
                if declaration_id is not None
                else None
            )
            if declaration is None:
                raise NldRuntimeException(
                    f"Rebuilding structure '{structure.name}' would copy "
                    f"column '{column}' through the live masking policy "
                    f"'{live_policy}', whose declaration no longer exists, so "
                    "nld cannot check that it reads clear values. Declare the "
                    "policy again. Nothing was changed."
                )
            self._check_entitled(
                structure=structure,
                declaration_id=declaration_id or live_policy,
                unmasked_roles=declaration.get_normalized_roles(),
            )

    def check_no_foreign_policy(
        self,
        structure: Structure,
        table_name: str,
        sensitive_columns: set[str],
        column_renames: dict[str, str],
    ) -> None:
        """Refuse a sensitive column that carries a policy nld does not manage."""
        live_policies = self._snapshot.read_all_table_masking_policies(
            table_name=table_name,
        )
        managed_prefix = f"{self._deploy_schema.lower()}.nld_mask_"
        for live_column, policy in sorted(live_policies.items()):
            column = column_renames.get(live_column, live_column)
            if column in sensitive_columns and not policy.startswith(managed_prefix):
                raise NldRuntimeException(
                    f"Sensitive column '{column}' of structure '{structure.name}' "
                    f"carries the masking policy '{policy}', which nld does not "
                    "manage. Detach it or declare the protection through nld. "
                    "Nothing was changed."
                )

    def _check_entitled(
        self,
        structure: Structure,
        declaration_id: str,
        unmasked_roles: list[str],
    ) -> None:
        role = self._connector.get_configured_role()
        if role is None:
            raise NldRuntimeException(
                f"Structure '{structure.name}' attaches masking policy "
                f"'{declaration_id}' but the connection has no role set, so nld "
                "cannot check that it reads clear values. Set `role` on the "
                "connection and list it in unmasked_roles. Nothing was changed."
            )
        if role.upper() not in unmasked_roles:
            raise NldRuntimeException(
                f"Structure '{structure.name}' attaches masking policy "
                f"'{declaration_id}' whose unmasked_roles {unmasked_roles} do "
                f"not include the connection role {role.upper()}: nld's reads "
                "and copies would write masked values. Add the role to "
                "unmasked_roles. Nothing was changed."
            )

    def _plan_policy_statements(
        self,
        policy_sources: dict[str, tuple[str, str, list[str]]],
    ) -> tuple[list[DDLStatement], list[LiveMaskingPolicy], dict[str, str]]:
        statements: list[DDLStatement] = []
        policies: list[LiveMaskingPolicy] = []
        bodies: dict[str, str] = {}
        if not policy_sources:
            return statements, policies, bodies
        state = self._snapshot.masking_policy_state()
        for physical_name, source in sorted(policy_sources.items()):
            type_family, declaration_id, roles = source
            comment = f"{NLD_MASKING_POLICY_COMMENT_PREFIX}{declaration_id}"
            body = self._ddl_statement_builder.build_masking_policy_body(
                type_family=type_family,
                unmasked_roles=roles,
            )
            live_policy = state.policies.get(physical_name)
            if live_policy is None:
                statements.append(
                    self._ddl_statement_builder.build_create_masking_policy_statement(
                        schema_name=self._deploy_schema,
                        policy_name=physical_name,
                        type_family=type_family,
                        body=body,
                        comment=comment,
                    ),
                )
            elif live_policy.comment != comment:
                raise NldRuntimeException(
                    f"Masking policy '{physical_name}' in schema "
                    f"'{self._deploy_schema}' belongs to "
                    f"'{live_policy.comment or 'no nld declaration'}', not to "
                    f"'{declaration_id}'. Give one of the declarations another "
                    "name. Nothing was changed."
                )
            elif self._snapshot.masking_policy_body(policy_name=physical_name) != body:
                statements.append(
                    self._ddl_statement_builder.build_alter_masking_policy_body_statement(
                        schema_name=self._deploy_schema,
                        policy_name=physical_name,
                        body=body,
                    ),
                )
            else:
                continue
            policies.append(LiveMaskingPolicy(comment=comment, name=physical_name))
            bodies[physical_name] = body
        return statements, policies, bodies

    @staticmethod
    def _declaration_id_of(comment: str) -> str | None:
        if not comment.startswith(NLD_MASKING_POLICY_COMMENT_PREFIX):
            return None
        return comment[len(NLD_MASKING_POLICY_COMMENT_PREFIX) :]

    def get_unmasked_sensitive_fields(
        self,
        structure: Structure,
        namespace: str,
    ) -> list[str]:
        """List the sensitive fields the warehouse will not protect, with why."""
        sensitive_names = structure.get_sensitive_field_names()
        if not sensitive_names:
            return []
        capabilities = self._connector.get_deploy_capabilities()
        if not capabilities.masking_policies:
            return [
                f"{name} ({capabilities.dialect}: masking policies not supported)"
                for name in sensitive_names
            ]
        if self._resolver is None:
            return []
        try:
            resolved = self._resolver.resolve(
                structure=structure,
                namespace=namespace,
            )
        except NldRuntimeException:
            return []
        return [
            f"{name} (no masking_policy resolves)"
            for name in resolved.unresolved_field_names
        ]

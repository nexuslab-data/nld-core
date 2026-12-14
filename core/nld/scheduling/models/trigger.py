from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import Field, model_validator

from nld.pydantic import NldBaseModel, NldEntityReference
from nld.scheduling.models.dependency import DependencyAlignment, DependencyRule

if TYPE_CHECKING:
    from nld.scheduling.models.scheduling import FlowTask

SchedulingExecutionState = Literal[
    "SUCCESS",
    "WARNING",
    "FAILED",
    "KILLED",
    "CANCELLED",
]

# The states a predecessor run qualifies with when its edge declares none.
DEFAULT_PRECONDITION_STATES: list[SchedulingExecutionState] = ["SUCCESS", "WARNING"]


class FlowPrecondition(NldBaseModel):
    """An upstream task that must reach a terminal state before this runs.

    ``name`` references another FlowTask entity — a task's trigger can depend
    on another task's outcome. A bare local ``name`` is resolved in the
    declaring task's namespace first, then project-wide.

    When ``external`` is False (the default) the reference is resolved against
    the local registry and a dangling predecessor is a load-time error. When
    ``external`` is True the upstream task lives in another data product;
    the reference is informational only and is neither resolved nor validated
    locally (a single data product cannot see another product's registry).

    For an external predecessor, ``name`` is the bare entity name and
    ``nld_project`` identifies the upstream data product (its nld project name).
    The cross-product identity is intentionally expressed in nld terms, not in a
    platform-specific namespace: consumers (e.g. a Kestra scheduling generator)
    resolve ``nld_project`` to whatever namespace their platform uses.

    ``alignment``, when set, overrides the trigger's ``alignment`` for this
    predecessor alone: which of its runs the task depends on. It is ignored
    on an entry of ``excluded_predecessors``.
    """

    name: "NldEntityReference[FlowTask]"
    external: bool = False
    nld_project: str | None = None
    states: list[SchedulingExecutionState] = Field(
        default_factory=lambda: list(DEFAULT_PRECONDITION_STATES),
        min_length=1,
    )
    alignment: DependencyAlignment | None = None

    @model_validator(mode="after")
    def _validate_nld_project(self) -> "FlowPrecondition":
        if self.nld_project is not None and not self.external:
            raise ValueError(
                "nld_project is only valid on an external predecessor (external: true)"
            )
        return self


class ScheduleTrigger(NldBaseModel):
    """Time-based trigger: a single cron for the environment it is declared in."""

    kind: Literal["schedule"]
    cron: str


class FlowTrigger(NldBaseModel):
    """Event-based trigger: runs after upstream tasks complete.

    ``predecessors`` fully overrides the automatic lineage: when it is
    non-empty, the flow dependency graph is never consulted, and the
    upstream set is exactly ``get_all_predecessors()`` (``predecessors`` +
    ``additional_predecessors``, net of ``excluded_predecessors``). Use it
    when a task's upstream set should not track the flow's own
    dependencies.

    When ``predecessors`` is empty, the resolver derives the automatic
    lineage from the flow dependency graph and adds ``get_all_predecessors()``
    (``additional_predecessors``, net of ``excluded_predecessors``) on top of
    it — the additive/subtractive mode.

    ``rule`` says which of the effective predecessors the task waits for:
    ``all`` of them (the default), ``any`` of them, or ``at_least``
    ``min_satisfied`` of them. ``min_satisfied`` is required with
    ``at_least`` and refused with any other rule; its upper bound, the
    number of effective predecessors, is checked by
    ``nld scheduling validate``. ``alignment`` says which run of each
    predecessor counts: the run of the ``same_period`` (the default), of the
    ``previous_period``, or any run ``since_last_run`` of the task. A
    predecessor's own ``alignment`` overrides it. The defaults, ``all`` and
    ``same_period``, keep the meaning of a trigger that declares neither.

    Example:
        A task that runs once two of its three predecessors are done, with
        yesterday's run of ``load_rates``::

            trigger:
              kind: flow
              rule: at_least
              min_satisfied: 2
              predecessors:
                - name: load_customer
                - name: load_orders
                - name: load_rates
                  alignment: previous_period
    """

    kind: Literal["flow"]
    predecessors: list[FlowPrecondition] = Field(default_factory=list)
    additional_predecessors: list[FlowPrecondition] = Field(default_factory=list)
    excluded_predecessors: list[FlowPrecondition] = Field(default_factory=list)
    rule: DependencyRule = DependencyRule.ALL
    min_satisfied: int | None = Field(default=None, ge=1)
    alignment: DependencyAlignment = DependencyAlignment.SAME_PERIOD

    @model_validator(mode="after")
    def _validate_min_satisfied(self) -> "FlowTrigger":
        """Require ``min_satisfied`` with ``at_least`` and refuse it otherwise."""
        if self.rule == DependencyRule.AT_LEAST and self.min_satisfied is None:
            raise ValueError("min_satisfied is required with rule 'at_least'")
        if self.rule != DependencyRule.AT_LEAST and self.min_satisfied is not None:
            raise ValueError("min_satisfied is only valid with rule 'at_least'")
        return self

    def get_all_predecessors(self) -> list[FlowPrecondition]:
        """Return ``predecessors``/``additional_predecessors``, net of exclusions.

        Combines ``predecessors`` and ``additional_predecessors``, then drops
        any entry that also appears in ``excluded_predecessors`` (matched on
        ``name``, ``external``, and ``nld_project``).
        """
        excluded_keys = {
            (excluded.name, excluded.external, excluded.nld_project)
            for excluded in self.excluded_predecessors
        }
        return [
            predecessor
            for predecessor in [*self.predecessors, *self.additional_predecessors]
            if (predecessor.name, predecessor.external, predecessor.nld_project)
            not in excluded_keys
        ]

    def get_effective_alignment(
        self,
        predecessor: FlowPrecondition,
    ) -> DependencyAlignment:
        """Return the predecessor's own alignment, else the trigger's."""
        if predecessor.alignment is not None:
            return predecessor.alignment
        return self.alignment


Trigger = Annotated[
    ScheduleTrigger | FlowTrigger,
    Field(discriminator="kind"),
]

# NexusLabData - CORE Library

**YAML- and Python-based data projects for extraction, ingestion, transformation, and consumption — with built-in incremental processing across multiple databases and engines.**

[![PyPI version](https://img.shields.io/pypi/v/nld-core.svg)](https://pypi.org/project/nld-core/)
[![Python versions](https://img.shields.io/pypi/pyversions/nld-core.svg)](https://pypi.org/project/nld-core/)
[![License](https://img.shields.io/pypi/l/nld-core.svg)](./LICENSE.md)

> **Status**: alpha. This repository is a **read-only public mirror** of an actively developed
> internal project. External pull requests are not accepted yet — please
> [open an issue](https://github.com/nexuslab-data/nld-core/issues) for bugs and feature requests.

## What it is

`nld-core` (NexusLabData core) gives you a unified way to manage a data project — whether it targets
a single database or spans multiple databases and engines. You describe your **structures** (typed
schemas) and **flows** (how data is extracted, ingested, transformed, and consumed) in YAML, pick a
**connector**, and the framework runs them consistently everywhere.

It ships with standards that make the experience smoother across every project:

- **Structure templates** and **field templates** — consistent, reusable schema definitions.
- **Standard incremental strategies** — "process only what changed" works the same way everywhere.
- **Execution and incremental standard logging** — monitor what ran and where each delta stopped.

## Quickstart

```bash
# Install with the connector extra you need (PostgreSQL shown here)
pip install "nld-core[postgres]"
```

Create a project, declare a flow, and run it:

```yaml
# nld_project.yml
name: my_data_project
version: '0.0.1'
```

```yaml
# flows/my_flow.yml
name: my_flow
task: my_project.tasks.MyDataTask
data_connectors:
  source: source_connector
target_structure: source.my_table
```

```python
# my_project/tasks.py
from typing import ClassVar

from nld.flow.incremental.no_increment.logic import NO_INCREMENT_FLOW_INCREMENTAL_LOGIC
from nld.flow.task import DataFlowTask


class MyDataTask(DataFlowTask):
    """Minimal data flow task."""

    _INCREMENTAL_LOGIC: ClassVar = NO_INCREMENT_FLOW_INCREMENTAL_LOGIC
    init_params = ["source_connector"]

    def run_flow(self) -> None:
        # Your transformation logic here.
        ...
```

```bash
# Execute the flow
nld flow execute --name my_flow
```

## Core concepts

Each concept has a detailed guide in the [nld-agents](https://github.com/nexuslab-data-agents/nld-agents) marketplace (the `nld-core-usage` plugin).

| Concept | What it is | Guide |
|---|---|---|
| **Flow** | A unit of data movement/transformation, defined in YAML and backed by a `DataFlowTask` (Python) or a SQL definition. Flows declare their connectors, target structure, and predecessors, and the framework orders and runs them. | `nld-core-usage:guide-flows` |
| **Structure** | A typed schema — fields with data types, lengths, and *characterisations* (primary key, unique, business key, …). Structures can be deployed to a database and diffed against the live schema. | `nld-core-usage:guide-structures` |
| **Connector** | A storage abstraction over a **database** (which also brings a query engine), an **object storage**, or a **file storage** — PostgreSQL, Snowflake, BigQuery, DuckDB, SQLite, S3, Azure Blob, or the local file system. The same flow runs against any connector. | `nld-core-usage:guide-connections` |
| **Incremental** | Strategies (`by_key`, `by_source_tst`, `no_increment`) backed by persisted state and watermarks, so each run propagates only the data that changed at the source. | `nld-core-usage:guide-incremental` |
| **Execution monitoring** | Every flow run and its steps are recorded — status (succeeded / warning / failed), start and end time, the requestor, and the load strategy — to a state backend you can query to see what ran and whether it succeeded. | `nld-core-usage:how-to-get-execution-info` |

## Supported connectors

| Connector | Install extra |
|---|---|
| PostgreSQL | `postgres` |
| Snowflake | `snowflake` |
| BigQuery | `bigquery` |
| DuckDB | `duckdb` |
| SQLite | built-in |
| S3 | `s3_blob_storage` |
| Azure Blob Storage | `azure_blob_storage` |
| Local File System | built-in |

Install several at once:

```bash
pip install "nld-core[postgres,snowflake,bigquery,duckdb]"
```

## CLI

```bash
nld flow execute --name <flow_name>          # run a flow
nld flow execute --name <flow_name> --period 2026-12-10   # run it for a past period
nld flow execute --name <flow_name> --period 2026-12-01..2026-12-03   # backfill a range (by_target_period)
nld flow info --name <flow_name>             # inspect a flow
nld flow deps --name <flow_name>             # flow dependency graph as JSON
nld flow validate                            # fail on a flow or model reference to a missing structure
nld flow state execution get-state <flow_name>   # inspect persisted execution state
nld connection list                          # list configured connections
nld connection get-structure --connection-name <name>   # extract schema from a live database
nld structure info --name <name>             # inspect a structure
nld project info                             # project overview
nld docs build                               # generate the project documentation site
nld docs serve                               # serve it locally, with the live-state API
nld docs deploy                              # produce a self-contained deployable site
nld docs check                               # gate on documentation coverage and broken references
nld docs catalog build                       # one site per project of a platform catalog
nld docs catalog serve --env prd             # the whole platform, with its execution cockpit
nld docs state build                         # publish the live state as a state.json
```

### Validating entity references

A flow names its target structure and its predecessors, and a structure
model names the two structures of each link. These references are resolved
only when the flow runs, so one pointing at a structure the project does not
declare (a renamed view, a namespace typo) surfaces as a runtime failure,
possibly long after it was committed. `nld flow validate` checks them from
the repository alone, with no connection:

```bash
nld flow validate
```

A reference may be fully qualified (`acquisition.opendata.fr_company.v_company`)
or relative to the namespace declaring it (`v_company` from inside
`acquisition.opendata.fr_company`); both resolve. Each unresolved reference
is listed under the flow or structure model holding it, and the command
exits 1, so CI can gate on it without building the documentation site.
`nld docs check` runs the same check.

## Project documentation UI

`nld docs` renders the whole project as a local web application: namespaces,
structures and their fields, flows and their sources, lineage, templates,
governance, scheduling and the markdown that documents them — generated from the
project assets alone, with no database connection.

```bash
nld docs serve --port 8765
```

Served that way, the UI adds a live-state layer read from the project's own
backends: what the deployment backend holds per structure and per flow (with
drift against the repository), the latest execution of every flow, the declared
cadence compared with what actually ran, and the age of the data per structure.
Every state panel degrades to "unavailable" when an environment cannot be
reached, so the project view always works.

### Execution cockpit

The **Cockpit** page tells what ran, what failed and what is late, for one
environment:

- the flows failed, interrupted, late and running now, the success rate, the
  rows written and the run time of the last 24 hours;
- what needs attention, with the recorded error or the reason;
- the runs per day by outcome over 90 days, a date under every seventh day;
- the latest execution of every flow, sortable and filterable, with its
  recent history.

The **Longest runs** page, just below it, ranks the flows by their longest
run over the same 90 days: its start (which opens its execution lineage),
the typical run (the median), how many times longer the longest one took,
the latest run, and the number and total time of the runs.

A flow page shows the executions of that flow: durations, steps, row counts,
pull window and errors. It draws the duration of the latest 90 runs and lists
the runs newest first, 50 at a time ("Show 50 more"); its run picker lists
the latest 100. A run's start date opens its execution lineage: the
upstream runs it read (those that ended inside the window it read, or the
latest before it started, views looked through) and the downstream runs that
read it, each with the rule that matched it or the reason none did. It is
drawn as a graph only, level after level (two each way to start with), each
flow a box with its name, the status of its run and how long it took; drag
to pan, scroll to zoom, click a box (or press Enter on it) for its runs in
the panel beside the graph, double-click a box to follow its run,
right-click it for its menu (its page,
its run's lineage, its place in the lineage graph, its product's own site).
"Plan a run…" in that menu is disabled: planning a run is not available yet.
`status:failed`, `status:interrupted` or `status:late` select flows in the
lineage graph.

```bash
nld docs serve --env prd                             # through the profile prd declares
nld docs serve --env prd --profile-name prod         # through an explicit profile
nld docs catalog serve --catalog ops/nld --env prd   # every project of the platform
```

The environment picks the connection profile it declares in
`nld_project.yml`; `--profile-name` overrides it:

```yaml
environments:
  default: prd
  values:
    prd:
      connection_profile: prod
```

Without either, the default profile is read and the command warns about it.
A connection that does not declare the requested profile is reported as
unavailable, never read through another one. The page always names the
environment and the profile it shows.

Reading the state never writes: no metadata table is created, and on
PostgreSQL and SQLite the session itself refuses writes. Connections are
closed after each collection. `--history-runs` sets how many executions are
read per flow (1000 by default, over the last 90 days); a figure the
executions read do not cover is shown as a lower bound (`≥`).

A run that recorded its start but not its end is shown as running for 24
hours, then as interrupted. It is interrupted at once when a newer run of the
same flow exists.

Documentation is picked up from the filesystem: a `<entity>.md` next to an asset
documents that asset, a `_namespace.md` in an entity folder documents the
namespace, and the project `README.md` documents the project.

Every page cross-links the assets it mentions: a structure page lists the
flows producing and consuming it plus its deployment options and hooks and
renders the latest committed audit; a flow page shows, per environment, the
predecessors the scheduler resolves (automatic lineage plus the declared
adjustments) and the effective retry budget with the declaration that set it,
and opens on a Schedule card: per environment, when the flow runs (its
calendar in words and its timezone), what it waits for (all, any or at least
n of its predecessors, and for which of their runs), its derived and declared
cadence, its next expected runs with their period, and its scheduling
findings; template and characterisation pages list the structures and fields
using them.
The lineage graph is drawn like the execution lineage: each flow or structure
a box with its short name, read whole (a column is as wide as its longest
name, up to 520 px; a longer name is cut in the middle and shown whole over
its box on hover), and one line of status (a flow's latest run, a
structure's kind and when it was last updated, or its drift), dragged to
pan, scrolled to zoom. A click shows a box's details beside the graph, a
double-click focuses on its lineage alone, so many hops upstream and
downstream (two each way to start with), and a right-click opens its menu.
Both graphs carry the schedules of one environment, named in the legend: a
flow that starts after any of, or at least n of, its predecessors carries
`ANY` or `≥ n`, a predecessor waited for in the previous period or since its
last run carries `D-1` (`W-1`, `M-1`) or `since last` on its link, each flow
its cadence (`daily · 02:00`) on its box, and a link to or from another
product is dotted. A platform built with `nld docs catalog build` reads the
calendars across products; a product built alone shows a task waiting for
another product's as `unknown`.
The search box matches structures, fields, flows, namespaces, templates,
standards and business terms as you type.

Every identifier is displayed as `[namespace] name`. The list pages
(structures, flows, namespaces, every entity type, a namespace's assets, the
coverage report) carry a filter toolbar: a text box matching names and
descriptions and a namespace type-ahead whose options narrow as you type
(typing `wttj` keeps `wttj` and every namespace under it). A structure page
lists the physical table, that is the declared fields plus the fields its
structure templates contribute, each with its origin; "Hide template fields"
leaves the declared ones. Its Linked flows card lists the flows writing and
reading it, each with its status, last run, duration, rows written and last
success when the site reads the live state. The whole lineage
graph can be filtered on a namespace the same way (direct neighbours stay
visible, dashed), grouped by namespace, or folded to one box per namespace
with aggregated links; zoom buttons sit at the bottom right of the graph,
and a structure a flow references without declaring it is drawn dashed red.

A flow page shows the SQL the task will run: the `<flow>.sql` file next to
the definition, highlighted, or the query auto-rendered from
`target_from_sources_mapping` when there is no file (a rendering failure is
reported on the page instead of failing the build).

`nld docs build` writes the same site without serving it, and
`nld docs deploy` adds a launcher so the folder runs on its own
(`python serve.py`). Both also write `snapshot.json`, the versioned,
machine-readable document the site renders. Everything outside its `meta`
block (build time, generator version, environment) is a pure function of
the repository, so two builds of one commit are identical there and a CI
job can diff snapshots between commits. The static export hides the
"Live state" entry, since only `nld docs serve` answers the state API.

`nld docs serve --open` launches the browser.

The documentation is static: it is built from the repository when the
server starts. The live state is dynamic: the server synchronises it from
the backends into a store, and every page reads that store, so opening a
page never waits on a database.

```bash
nld docs serve --env prd                                       # the schedule set on the Admin page (off at first)
nld docs serve --env prd --sync-interval 15                    # every 15 minutes, whatever the Admin page said
nld docs serve --env prd --sync-interval 0                     # automatic sync off
nld docs serve --env prd --state-store /data/docs-state.duckdb  # a store file of your choice
```

The backends are read when the server starts with an empty store, when a
sync is asked for on the Admin page, and on the automatic schedule when it
is switched on.

The store is a DuckDB file, `output/nld-docs-state/<env>[-<profile>].duckdb`
under the project by default, so a restarted server shows the last state at
once. It adds up the runs of every sync, kept 90 days, the days the pages
show: a flow running more often than `--history-runs` between two syncs
loses none. Without the `duckdb` extra (`nld-core[duckdb]`), or with
`--state-store memory`, the state is kept in memory until the server stops,
and the Admin page says so.

The **Admin** page starts a sync of the project. Under `nld docs catalog
serve` it syncs one product, picked on the page (the one the sidebar is
scoped to first), or every product, and lists the last syncs with their duration, the
flows read and the runs stored. It also switches the **automatic sync** on
or off: every N minutes, from a start date and time if one is given (one
interval after saving otherwise). The schedule is kept in the store, so the
next server follows it; `--sync-interval` replaces it. Open pages read the
state again by themselves once a sync stored a newer one. A sync, or a
schedule change, is only made by the page: the request needs a header a
link or a form of another site cannot send. A sync that reaches no backend
keeps the last state on the pages, dated. Backend failures reach the
browser as a short category only; the full error goes to the server log.

Under `nld docs catalog serve` (or `catalog build`), every product keeps its
own site, and the root is the platform's site: the same pages, drawn from
every product merged. There a product is the first segment of every
namespace (`acquisition_sales.erp`), so the product picker and
the namespace scope select one product, or one of its namespaces, and the
lineage crosses from one product to the next. Its state is every product's,
read where each product publishes it. On a product's site, "All products"
leads to the root, the search lists what every other product declares, a
link to another product's structure opens it there, and the lineage of an
execution follows the runs of the other products, read from their state on
demand. A table one product writes and another declares again in its own
namespace (same database, schema and name), or reads by the owner's id under
a prefix (`acquisition.sales.erp.v_order` for `erp.v_order`), is the
owner's.

The **Namespace** picker under the search box narrows the whole site to a
namespace and the namespaces under it: lists, counts, search, the lineage
graph (with the direct neighbours), the cockpit and the live state. It is
kept per project from one visit to the next.

The sidebar has an icon per entry and one menu per category of entity types
(Structure, Scheduling, Vocabulary, Governance…), in nld-core's display
order; a menu's entries open over the page, beside the sidebar, on hover, a
click or the arrow keys. The sidebar can be reduced to its icons, a choice
kept from one visit to the next; the search and the namespace picker then
open from their icon. An entity type declared in `nld_project.yml` without a
`category` lands in an "Other" menu.

The sidebar and the browser tab show the project's `display_name`, declared
in `nld_project.yml` beside its `name`, which stays the identifier tools use:

```yaml
name: acquisition_sales
display_name: Sales Acquisition
```

On a structure page, the fields table scrolls sideways and its columns can be
chosen and reordered (Origin and Template start hidden, the choice is kept in
the browser); the most frequent values of an audited column open in a dialog;
the YAML each page was read from is folded at its bottom. **Show Model** draws
the structures its model links join, centred on it (a click re-centres the
model on another structure), and **Show Audit** opens its full audit. An
entity page lists every attribute of the entity, defaults included.

### Publishing the documentation

The same build serves from a laptop, a bucket or an internal host. Where the
page reads its live state is written beside it in `docs.config.json`
(and `docs.config.js`, which is what a site opened from `file://` reads),
so a published site never hard-codes an endpoint:

```bash
# a static site that reads a published state file
nld docs build --base-url https://docs.example.com/nld --state-url ./state.json

# refresh that state from CI, near the warehouse, on a schedule
nld docs state build --target ./site --env prd --profile-name prod
```

Preferring a published `state.json` over a live API keeps the site fully
static: no endpoint to expose, no credentials in a browser, no CORS. The
cost is that the state is only as fresh as the job that writes it;
`nld docs serve` remains the live option for local work.

A platform is several nld projects, so `nld docs catalog build` reads an
`nld_project_catalog.yml` and builds one self-contained site per project
under a shared root, plus the platform's own site at that root: every
product merged, listed in the dependency order the catalog declares. Each
site gains a project switcher, and each remains readable on its own:

```bash
nld docs catalog build --catalog ops/nld --target ./platform-docs
```

`--with-state` also collects the live state of every project and publishes it
beside its site, which the root's cockpit reads, product by product. Each
project is read through its own `.nld` folder, unless
`NLD__CONFIG_FOLDER_PATH` names one for all. A project that cannot be read is
reported and does not affect the others.

A published state carries the errors the executions recorded, which can quote
SQL, hosts or URLs. Publish it behind the same access control as the logs.

Uploading is deliberately left to the host's own tooling (`aws s3 sync`,
`gsutil rsync`, a Pages action): the build output is a plain folder, and
putting cloud SDKs and their credentials inside nld-core would buy little.
Access control is likewise the host's job — put the site behind the
internal access layer rather than growing auth here.

`nld docs check` lists the undocumented assets and the cross-references
that point at nothing (a flow source or target, a model link side, checked
as `nld flow validate` does); it exits non-zero on a broken reference and,
with `--min-coverage 0.8`, when fewer than 80% of the documentable assets
are documented. With `--catalog`, a reference another catalogued project
declares is reported as external instead of broken. The scheduling findings
(a cron outside the portable subset, an inconsistent rule, predecessors on
different calendars waited for in the same period, a cadence below the
declared frequency, an undeclared frequency or timezone) are listed as
warnings and never fail it.

## Requirements

- Python >= 3.12

## Build NLD projects with agents

We maintain a **Claude Code marketplace** of skills that help you scaffold and build a complete
NLD data project — data-platform conventions, connectors, flows, and incremental strategies:

- **NLD agents marketplace**: <https://github.com/nexuslab-data-agents/nld-agents>

It bundles the standard skills our team uses for the data platform, so an agent can help you go
from an empty repo to working flows that follow the NLD conventions.

## Where to next

- **Issues / feature requests**: <https://github.com/nexuslab-data/nld-core/issues>

## License

Apache-2.0. See [LICENSE.md](./LICENSE.md).

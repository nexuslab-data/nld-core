/* The execution cockpit: what ran, what failed, what is late.

   app.js mounts it on the live state it loads: one project's, or on the
   root site of a catalog every product's, each read on its own so one
   unreachable product costs its own rows and nothing else.

   Everything up to `mount` is a pure function of the live state, which is
   what the node test-suite exercises. */
(function () {
  "use strict";

  var DAY_MS = 24 * 3600 * 1000;
  var DEFAULT_HISTORY_DAYS = 90;
  var STRIP_RUNS = 14;
  /* A chart of more than a month of columns thins its labels, and the flow
     page draws and lists a bounded number of runs. */
  var DENSE_CHART_COLUMNS = 31;
  var DAY_LABEL_EVERY = 7;
  var DURATION_CHART_RUNS = 90;
  var RUNS_TABLE_PAGE = 50;
  var ATTENTION_VISIBLE = 8;
  /* How often a served page asks whether a sync stored a newer state. The
     answer is a few hundred bytes; the state is read again only then. */

  /* Stack order of the chart, from the baseline up. */
  var OUTCOMES = ["succeeded", "warning", "interrupted", "failed", "running"];
  var OUTCOME_LABELS = {
    succeeded: "Succeeded",
    warning: "Succeeded with warning",
    interrupted: "Interrupted",
    failed: "Failed",
    running: "Running",
  };

  /* The health of a flow adds, to the outcome of its latest run, what no run
     can tell: that one is overdue, switched off, or was never made. Listed
     from the most to the least urgent, which is the order they sort in. */
  var HEALTH = {
    failed: { label: "Failed", icon: "✕", tone: "failed" },
    interrupted: { label: "Interrupted", icon: "⊘", tone: "interrupted" },
    late: { label: "Late", icon: "◷", tone: "warning" },
    unreachable: { label: "Unreachable", icon: "?", tone: "none" },
    running: { label: "Running", icon: "▶", tone: "running" },
    warning: { label: "Warning", icon: "!", tone: "warning" },
    succeeded: { label: "Succeeded", icon: "✓", tone: "succeeded" },
    never_run: { label: "Never run", icon: "–", tone: "none" },
    paused: { label: "Paused", icon: "‖", tone: "none" },
  };
  var HEALTH_ORDER = Object.keys(HEALTH);
  var ATTENTION = ["failed", "interrupted", "late"];

  var HEALTH_HINTS = {
    failed: "The latest attempt failed",
    interrupted:
      "The latest attempt started and never recorded its end: out of memory, evicted or killed",
    late: "The last success is older than the declared frequency allows",
    unreachable: "The state backend of the flow could not be read",
    running: "The latest attempt has started and not ended yet",
    warning: "The latest attempt succeeded with warnings",
    succeeded: "The latest attempt succeeded",
    never_run: "The backend answered and holds no execution of the flow",
    paused: "Every schedule of the flow is disabled",
  };

  /* ------------------------------------------------------------ formatting */

  function esc(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function time(value) {
    var parsed = value ? Date.parse(value) : NaN;
    return isNaN(parsed) ? null : parsed;
  }

  function formatDate(value) {
    var moment = time(value);
    return moment === null
      ? "—"
      : new Date(moment).toISOString().replace("T", " ").slice(0, 16) + " UTC";
  }

  function formatDuration(seconds) {
    if (seconds === null || seconds === undefined) {
      return "—";
    }
    var total = Math.max(0, Math.round(Number(seconds)));
    if (total < 60) {
      return total + "s";
    }
    if (total < 3600) {
      return Math.floor(total / 60) + "m " + (total % 60) + "s";
    }
    if (total < 86400) {
      return Math.floor(total / 3600) + "h " + Math.floor((total % 3600) / 60) + "m";
    }
    return Math.floor(total / 86400) + "d " + Math.floor((total % 86400) / 3600) + "h";
  }

  function formatAge(value, now) {
    var moment = time(value);
    if (moment === null) {
      return "—";
    }
    var seconds = Math.max(0, (now - moment) / 1000);
    if (seconds < 60) {
      return "just now";
    }
    if (seconds < 3600) {
      return Math.floor(seconds / 60) + " min ago";
    }
    if (seconds < 86400) {
      return Math.floor(seconds / 3600) + " h ago";
    }
    return Math.floor(seconds / 86400) + " d ago";
  }

  function formatCount(value) {
    if (value === null || value === undefined) {
      return "—";
    }
    return String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  }

  /* A tile has room for four characters, not for eleven digits. */
  function formatCompact(value) {
    if (value === null || value === undefined) {
      return "—";
    }
    var units = [
      [1e9, "B"],
      [1e6, "M"],
      [1e3, "k"],
    ];
    for (var index = 0; index < units.length; index += 1) {
      if (value >= units[index][0]) {
        var scaled = value / units[index][0];
        return (scaled >= 100 ? Math.round(scaled) : Math.round(scaled * 10) / 10) + units[index][1];
      }
    }
    return String(Math.round(value));
  }

  /* Rounded down, so that one failure out of a thousand never reads 100%. */
  function formatRate(rate) {
    if (rate === null || rate === undefined) {
      return "—";
    }
    return Math.floor(rate * 1000) / 10 + "%";
  }

  function splitId(flowId) {
    var value = String(flowId === undefined || flowId === null ? "" : flowId);
    var separator = value.lastIndexOf(".");
    return separator === -1
      ? { namespace: "", name: value }
      : { namespace: value.slice(0, separator), name: value.slice(separator + 1) };
  }

  /* ------------------------------------------------------------- the model */

  function classifyHealth(execution, slaItems) {
    if (!execution.reached) {
      return "unreachable";
    }
    var paused =
      slaItems.length > 0 &&
      slaItems.every(function (item) {
        return item.status === "paused";
      });
    if (execution.outcome === "running") {
      return "running";
    }
    if (paused) {
      return "paused";
    }
    if (!execution.outcome) {
      return "never_run";
    }
    if (execution.outcome === "failed" || execution.outcome === "interrupted") {
      return execution.outcome;
    }
    var late = slaItems.some(function (item) {
      return item.status === "late";
    });
    return late ? "late" : execution.outcome;
  }

  /* Flatten the live state of one or several projects into flow rows. A
     source is {name, href, state, error, loading}: `href` prefixes the links
     into the project's own site and is empty when the page is that site. */
  function collectFlows(sources) {
    var flows = [];
    sources.forEach(function (source) {
      var state = source.state;
      if (!state) {
        return;
      }
      var slaByFlow = {};
      (state.sla || []).forEach(function (item) {
        (slaByFlow[item.flow_id] = slaByFlow[item.flow_id] || []).push(item);
      });
      (state.executions || []).forEach(function (execution) {
        var parts = splitId(execution.flow_id);
        var slaItems = slaByFlow[execution.flow_id] || [];
        var frequencies = [];
        slaItems.forEach(function (item) {
          if (item.frequency && frequencies.indexOf(item.frequency) === -1) {
            frequencies.push(item.frequency);
          }
        });
        flows.push({
          project: source.name || "",
          projectTitle: source.title || source.name || "",
          href: (source.href || "") + "#/flow/" + encodeURIComponent(execution.flow_id),
          id: execution.flow_id,
          namespace: parts.namespace,
          name: parts.name,
          health: classifyHealth(execution, slaItems),
          frequency: frequencies.join(", "),
          scheduled: slaItems.length > 0,
          execution: execution,
          history: execution.history || [],
          collectedAt: time(state.collected_at),
        });
      });
    });
    return flows;
  }

  function matchesNamespace(namespace, filter) {
    return !filter || namespace === filter || namespace.indexOf(filter + ".") === 0;
  }

  function filterFlows(flows, filters) {
    var words = String(filters.text || "").toLowerCase().split(/\s+/).filter(Boolean);
    return flows.filter(function (flow) {
      if (filters.project && flow.project !== filters.project) {
        return false;
      }
      if (!matchesNamespace(flow.namespace, filters.namespace)) {
        return false;
      }
      var haystack = (flow.project + " " + flow.id).toLowerCase();
      return words.every(function (word) {
        return haystack.indexOf(word) !== -1;
      });
    });
  }

  /* Count the runs started within a window ending when the state was read.
     `partial` says some flow ran more often than the executions read for it,
     so the window is not covered whole and every figure is a lower bound. */
  function windowStats(flows, windowMs) {
    var stats = {
      runs: 0,
      completed: 0,
      successes: 0,
      seconds: 0,
      rows: null,
      partial: false,
      byOutcome: {},
    };
    flows.forEach(function (flow) {
      if (flow.collectedAt === null) {
        return;
      }
      var start = flow.collectedAt - windowMs;
      var oldest = null;
      flow.history.forEach(function (run) {
        var startedAt = time(run.started_at);
        if (startedAt === null) {
          return;
        }
        oldest = oldest === null ? startedAt : Math.min(oldest, startedAt);
        if (startedAt < start) {
          return;
        }
        stats.runs += 1;
        stats.byOutcome[run.outcome] = (stats.byOutcome[run.outcome] || 0) + 1;
        if (run.outcome !== "running") {
          stats.completed += 1;
        }
        if (run.outcome === "succeeded" || run.outcome === "warning") {
          stats.successes += 1;
        }
        stats.seconds += run.duration_seconds || 0;
        if (run.rows_written !== null && run.rows_written !== undefined) {
          stats.rows = (stats.rows || 0) + run.rows_written;
        }
      });
      if (flow.execution.history_truncated && oldest !== null && oldest > start) {
        stats.partial = true;
      }
    });
    stats.rate = stats.completed ? stats.successes / stats.completed : null;
    return stats;
  }

  function dailyRuns(flows, days) {
    var end = null;
    flows.forEach(function (flow) {
      if (flow.collectedAt !== null) {
        end = end === null ? flow.collectedAt : Math.max(end, flow.collectedAt);
      }
    });
    if (end === null) {
      return [];
    }
    var buckets = [];
    var byDay = {};
    var lastDay = Math.floor(end / DAY_MS);
    for (var day = lastDay - days + 1; day <= lastDay; day += 1) {
      var bucket = {
        day: new Date(day * DAY_MS).toISOString().slice(0, 10),
        total: 0,
        counts: {},
      };
      buckets.push(bucket);
      byDay[bucket.day] = bucket;
    }
    flows.forEach(function (flow) {
      flow.history.forEach(function (run) {
        var startedAt = time(run.started_at);
        var bucket =
          startedAt === null ? null : byDay[new Date(startedAt).toISOString().slice(0, 10)];
        if (bucket) {
          bucket.total += 1;
          bucket.counts[run.outcome] = (bucket.counts[run.outcome] || 0) + 1;
        }
      });
    });
    return buckets;
  }

  function healthCounts(flows) {
    var counts = {};
    flows.forEach(function (flow) {
      counts[flow.health] = (counts[flow.health] || 0) + 1;
    });
    return counts;
  }

  /* How long a run took, or had taken at `at` when it was still running
     then. A run killed half-way never recorded its end: its duration is
     unknown, not zero, and the run is left out. */
  function runDuration(run, at) {
    if (!run) {
      return null;
    }
    if (run.duration_seconds !== null && run.duration_seconds !== undefined) {
      return { seconds: Math.max(0, Number(run.duration_seconds)), running: false };
    }
    var startedAt = time(run.started_at);
    if (run.outcome === "running" && startedAt !== null && at !== null && at !== undefined) {
      return { seconds: Math.max(0, (at - startedAt) / 1000), running: true };
    }
    return null;
  }

  function median(values) {
    if (!values.length) {
      return null;
    }
    var sorted = values.slice().sort(function (a, b) {
      return a - b;
    });
    var middle = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
  }

  /* The time the runs of each flow took over the history read: the longest
     run, the typical one (the median of the runs that ended), the latest,
     and their sum. A run still going counts with the time it had run when
     the state was read. A flow none of whose runs can be timed is left out:
     the rows returned carry `timing`. */
  function timeFlows(flows, now) {
    var timed = [];
    flows.forEach(function (flow) {
      var at = flow.collectedAt === null || flow.collectedAt === undefined ? now : flow.collectedAt;
      var measured = [];
      flow.history.forEach(function (run) {
        var duration = runDuration(run, at);
        if (duration) {
          measured.push({ run: run, seconds: duration.seconds, running: duration.running });
        }
      });
      if (!measured.length) {
        return;
      }
      var longest = measured.reduce(function (best, item) {
        return item.seconds > best.seconds ? item : best;
      });
      var typical = median(
        measured
          .filter(function (item) {
            return !item.running;
          })
          .map(function (item) {
            return item.seconds;
          })
      );
      var latestRun = flow.history[0];
      var latest = runDuration(latestRun, at);
      var row = {};
      Object.keys(flow).forEach(function (key) {
        row[key] = flow[key];
      });
      row.timing = {
        longest: longest,
        typical: typical,
        ratio: typical ? longest.seconds / typical : null,
        latest: latest ? { run: latestRun, seconds: latest.seconds, running: latest.running } : null,
        runs: measured.length,
        total: measured.reduce(function (sum, item) {
          return sum + item.seconds;
        }, 0),
        partial: !!flow.execution.history_truncated,
      };
      timed.push(row);
    });
    return timed;
  }

  var SORTS = {
    flow: function (flow) {
      return flow.project + " " + flow.id;
    },
    health: function (flow) {
      return HEALTH_ORDER.indexOf(flow.health);
    },
    started: function (flow) {
      return time(flow.execution.started_at);
    },
    duration: function (flow) {
      return flow.execution.duration_seconds;
    },
    rows: function (flow) {
      return flow.execution.rows_written;
    },
    success: function (flow) {
      return time(flow.execution.last_success_at);
    },
    // The columns of the Longest runs page, read from timeFlows.
    longest: function (flow) {
      return flow.timing ? flow.timing.longest.seconds : null;
    },
    typical: function (flow) {
      return flow.timing ? flow.timing.typical : null;
    },
    ratio: function (flow) {
      return flow.timing ? flow.timing.ratio : null;
    },
    latest: function (flow) {
      return flow.timing && flow.timing.latest ? flow.timing.latest.seconds : null;
    },
    runs: function (flow) {
      return flow.timing ? flow.timing.runs : null;
    },
    total: function (flow) {
      return flow.timing ? flow.timing.total : null;
    },
  };

  /* A flow without a value stays at the bottom whichever way the column is
     sorted: "never ran" is neither the shortest nor the longest run. */
  function sortFlows(flows, sort) {
    var read = SORTS[sort.key] || SORTS.started;
    var sign = sort.descending ? -1 : 1;
    return flows.slice().sort(function (left, right) {
      var a = read(left);
      var b = read(right);
      var missingA = a === null || a === undefined;
      var missingB = b === null || b === undefined;
      if (missingA || missingB) {
        return missingA === missingB ? (left.id < right.id ? -1 : 1) : missingA ? 1 : -1;
      }
      if (a === b) {
        return left.id < right.id ? -1 : 1;
      }
      return (a < b ? -1 : 1) * sign;
    });
  }

  /* ------------------------------------------------------------- rendering */

  function healthBadge(health) {
    var item = HEALTH[health] || { label: health, icon: "", tone: "none" };
    return (
      '<span class="run-badge tone-' +
      item.tone +
      '" title="' +
      esc(HEALTH_HINTS[health] || "") +
      '"><span class="run-badge-icon" aria-hidden="true">' +
      item.icon +
      "</span>" +
      esc(item.label) +
      "</span>"
    );
  }

  function flowLabel(flow) {
    return (
      (flow.namespace ? '<span class="ns-tag">[' + esc(flow.namespace) + "]</span> " : "") +
      esc(flow.name)
    );
  }

  function moment(value, now) {
    return value
      ? '<span title="' + esc(formatDate(value)) + '">' + esc(formatAge(value, now)) + "</span>"
      : "—";
  }

  function runSummary(run) {
    return [
      OUTCOME_LABELS[run.outcome] || run.outcome,
      formatDate(run.started_at),
      run.period_key ? "period " + run.period_key : null,
      formatDuration(run.duration_seconds),
      run.rows_written === null || run.rows_written === undefined
        ? null
        : formatCount(run.rows_written) + " rows written",
    ]
      .filter(Boolean)
      .join(" · ");
  }

  /* The latest runs of a flow, oldest on the left. Height repeats what the
     colour says, so a failure still stands out without the hue. */
  function historyStrip(history) {
    var runs = history.slice(0, STRIP_RUNS).reverse();
    if (!runs.length) {
      return '<span class="muted">—</span>';
    }
    var failed = runs.filter(function (run) {
      return run.outcome === "failed" || run.outcome === "interrupted";
    }).length;
    return (
      '<span class="run-strip" role="img" aria-label="' +
      esc("Last " + runs.length + " run(s), " + failed + " failed or interrupted") +
      '">' +
      runs
        .map(function (run) {
          return (
            '<span class="run-cell run-' +
            esc(run.outcome) +
            '" data-tip="' +
            esc(runSummary(run)) +
            '"></span>'
          );
        })
        .join("") +
      "</span>"
    );
  }

  function tile(options) {
    var body =
      '<span class="value">' +
      esc(options.value) +
      '</span><span class="label">' +
      esc(options.label) +
      "</span>" +
      (options.detail ? '<span class="detail">' + esc(options.detail) + "</span>" : "");
    if (!options.status) {
      return '<div class="tile kpi" title="' + esc(options.hint || "") + '">' + body + "</div>";
    }
    return (
      '<button type="button" class="tile kpi' +
      (options.count ? " tone-" + (HEALTH[options.status] || {}).tone : "") +
      '" data-cockpit-status="' +
      esc(options.status) +
      '" aria-pressed="' +
      (options.active ? "true" : "false") +
      '" title="' +
      esc((options.hint || "") + ". Click to list them.") +
      '">' +
      body +
      "</button>"
    );
  }

  function kpiTiles(flows, view) {
    var counts = healthCounts(flows);
    var day = windowStats(flows, DAY_MS);
    var week = windowStats(flows, 7 * DAY_MS);
    var bound = function (stats) {
      return stats.partial ? "≥ " : "";
    };
    function healthTile(status, label) {
      var count = counts[status] || 0;
      return tile({
        value: formatCount(count),
        label: label,
        detail: "of " + formatCount(flows.length) + " flows",
        hint: HEALTH_HINTS[status],
        status: status,
        count: count,
        active: view.status === status,
      });
    }
    return (
      '<div class="tile-row kpi-row">' +
      healthTile("failed", "Failed") +
      healthTile("interrupted", "Interrupted") +
      healthTile("late", "Late") +
      healthTile("running", "Running") +
      tile({
        value: formatRate(day.rate),
        label: "Success rate, 24 h",
        detail:
          bound(day) +
          formatCount(day.successes) +
          " of " +
          formatCount(day.completed) +
          " runs · 7 d " +
          formatRate(week.rate),
        hint: "Share of the ended runs that succeeded, warnings included",
      }) +
      tile({
        value: (day.rows === null ? "" : bound(day)) + formatCompact(day.rows),
        label: "Rows written, 24 h",
        detail: day.rows === null ? "no run reported any" : formatCount(day.rows),
        hint: "Rows inserted, updated or deleted, as reported by the steps of each run",
      }) +
      tile({
        value: bound(day) + formatDuration(day.seconds),
        label: "Run time, 24 h",
        detail: bound(day) + formatCount(day.runs) + " runs started",
        hint: "Durations of the ended runs added up, parallel runs included",
      }) +
      "</div>"
    );
  }

  function niceMaximum(value) {
    if (value <= 4) {
      return 4;
    }
    var magnitude = Math.pow(10, Math.floor(Math.log(value) / Math.LN10));
    var steps = [1, 2, 4, 5, 8, 10];
    for (var index = 0; index < steps.length; index += 1) {
      if (value <= steps[index] * magnitude) {
        return steps[index] * magnitude;
      }
    }
    return 10 * magnitude;
  }

  function dailyChart(flows, days) {
    var buckets = dailyRuns(flows, days);
    var total = buckets.reduce(function (sum, bucket) {
      return sum + bucket.total;
    }, 0);
    if (!total) {
      return '<div class="empty">No run in the last ' + days + " days.</div>";
    }
    /* Every outcome is in the legend, with its count over the days drawn:
       "Failed 0" says no run failed, where a missing entry says nothing. */
    var totals = {};
    OUTCOMES.forEach(function (outcome) {
      totals[outcome] = buckets.reduce(function (sum, bucket) {
        return sum + (bucket.counts[outcome] || 0);
      }, 0);
    });
    var maximum = niceMaximum(
      Math.max.apply(
        null,
        buckets.map(function (bucket) {
          return bucket.total;
        })
      )
    );
    var partial = windowStats(flows, days * DAY_MS).partial;
    var dense = buckets.length > DENSE_CHART_COLUMNS;

    var columns = buckets
      .map(function (bucket, index) {
        var lines = OUTCOMES.filter(function (outcome) {
          return bucket.counts[outcome];
        }).map(function (outcome) {
          return OUTCOME_LABELS[outcome] + ": " + formatCount(bucket.counts[outcome]);
        });
        var summary = bucket.day + " · " + formatCount(bucket.total) + " runs";
        return (
          '<div class="day" tabindex="0" role="img" data-tip="' +
          esc([summary].concat(lines).join("\n")) +
          '" aria-label="' +
          esc([summary].concat(lines).join(", ")) +
          '"><div class="day-stack" style="height:' +
          ((bucket.total / maximum) * 100).toFixed(2) +
          '%">' +
          OUTCOMES.slice()
            .reverse()
            .filter(function (outcome) {
              return bucket.counts[outcome];
            })
            .map(function (outcome) {
              return (
                '<span class="day-part run-' +
                outcome +
                '" style="flex-grow:' +
                bucket.counts[outcome] +
                '"></span>'
              );
            })
            .join("") +
          "</div>" +
          /* The newest day is always labelled, then every seventh day before
             it; each column keeps its full date in its tip. */
          (!dense || (buckets.length - 1 - index) % DAY_LABEL_EVERY === 0
            ? '<span class="day-label">' + esc(bucket.day.slice(5)) + "</span>"
            : "") +
          "</div>"
        );
      })
      .join("");

    return (
      '<div class="legend">' +
      OUTCOMES.map(function (outcome) {
        return (
          '<span class="legend-entry' +
          (totals[outcome] ? "" : " none") +
          '"><span class="legend-key run-' +
          outcome +
          '"></span>' +
          esc(OUTCOME_LABELS[outcome]) +
          ' <span class="legend-count">' +
          formatCount(totals[outcome]) +
          "</span></span>"
        );
      }).join("") +
      "</div>" +
      '<div class="day-chart' +
      (dense ? " dense" : "") +
      '"><div class="day-axis" aria-hidden="true">' +
      [maximum, maximum / 2, 0]
        .map(function (tick) {
          return "<span>" + formatCompact(tick) + "</span>";
        })
        .join("") +
      '</div><div class="day-plot">' +
      columns +
      "</div></div>" +
      (partial
        ? '<p class="muted note">Some flows ran more often than the executions read for them, ' +
          "so the oldest days count fewer runs than really happened. " +
          "<code class='inline'>--history-runs</code> reads more.</p>"
        : "") +
      '<details class="as-table"><summary>Show as a table</summary><table><thead><tr><th>Day (UTC)</th>' +
      OUTCOMES
        .map(function (outcome) {
          return '<th class="num">' + esc(OUTCOME_LABELS[outcome]) + "</th>";
        })
        .join("") +
      '<th class="num">Total</th></tr></thead><tbody>' +
      buckets
        .slice()
        .reverse()
        .map(function (bucket) {
          return (
            "<tr><td>" +
            esc(bucket.day) +
            "</td>" +
            OUTCOMES
              .map(function (outcome) {
                return '<td class="num">' + formatCount(bucket.counts[outcome] || 0) + "</td>";
              })
              .join("") +
            '<td class="num">' +
            formatCount(bucket.total) +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table></details>"
    );
  }

  function firstLine(text) {
    var line = String(text || "").trim().split("\n")[0];
    return line.length > 220 ? line.slice(0, 220) + "…" : line;
  }

  function attentionReason(flow, now) {
    var execution = flow.execution;
    if (flow.health === "failed") {
      var error = execution.execution_error || "No error was recorded.";
      var short = firstLine(error);
      return short === error.trim()
        ? '<span class="error-line">' + esc(short) + "</span>"
        : '<details><summary class="error-line">' +
            esc(short) +
            "</summary><pre>" +
            esc(error) +
            "</pre></details>";
    }
    if (flow.health === "interrupted") {
      return (
        "Started " +
        esc(formatAge(execution.started_at, now)) +
        " and never recorded its end. Check the logs and the memory of the process that ran it."
      );
    }
    return (
      "Expected " +
      esc(flow.frequency || "on a schedule") +
      ", last success " +
      esc(execution.last_success_at ? formatAge(execution.last_success_at, now) : "never")
    );
  }

  function attentionList(flows, now, withProject) {
    var rows = sortFlows(
      flows.filter(function (flow) {
        return ATTENTION.indexOf(flow.health) !== -1;
      }),
      { key: "health", descending: false }
    ).map(function (flow) {
      return (
        "<tr>" +
        (withProject ? "<td>" + esc(flow.projectTitle || flow.project) + "</td>" : "") +
        '<td><a href="' +
        esc(flow.href) +
        '">' +
        flowLabel(flow) +
        "</a></td><td>" +
        healthBadge(flow.health) +
        '</td><td class="nowrap">' +
        moment(flow.execution.last_success_at, now) +
        "</td><td>" +
        attentionReason(flow, now) +
        "</td></tr>"
      );
    });
    if (!rows.length) {
      return (
        '<p class="all-clear"><span class="run-badge tone-succeeded">' +
        '<span class="run-badge-icon" aria-hidden="true">✓</span>All clear</span> ' +
        "No flow is failed, interrupted or late.</p>"
      );
    }
    var head =
      "<table><thead><tr>" +
      (withProject ? "<th>Project</th>" : "") +
      "<th>Flow</th><th>Status</th><th>Last success</th><th>Why</th></tr></thead><tbody>";
    var html = head + rows.slice(0, ATTENTION_VISIBLE).join("") + "</tbody></table>";
    if (rows.length > ATTENTION_VISIBLE) {
      html +=
        '<details class="as-table"><summary>Show ' +
        (rows.length - ATTENTION_VISIBLE) +
        " more</summary>" +
        head +
        rows.slice(ATTENTION_VISIBLE).join("") +
        "</tbody></table></details>";
    }
    return html;
  }

  function sortableHeader(key, label, sort, numeric) {
    var active = sort.key === key;
    return (
      "<th" +
      (numeric ? ' class="num"' : "") +
      ' aria-sort="' +
      (active ? (sort.descending ? "descending" : "ascending") : "none") +
      '"><button type="button" class="sort" data-cockpit-sort="' +
      key +
      '">' +
      esc(label) +
      '<span aria-hidden="true">' +
      (active ? (sort.descending ? " ↓" : " ↑") : "") +
      "</span></button></th>"
    );
  }

  function executionsTable(flows, view, now, withProject) {
    var shown = view.status
      ? flows.filter(function (flow) {
          return flow.health === view.status;
        })
      : flows;
    var counts = healthCounts(flows);
    var select =
      '<div class="filter-toolbar"><label>Status <select data-cockpit-status-select>' +
      '<option value="">All (' +
      flows.length +
      ")</option>" +
      HEALTH_ORDER.filter(function (health) {
        return counts[health] || view.status === health;
      })
        .map(function (health) {
          return (
            '<option value="' +
            health +
            '"' +
            (view.status === health ? " selected" : "") +
            ">" +
            esc(HEALTH[health].label) +
            " (" +
            (counts[health] || 0) +
            ")</option>"
          );
        })
        .join("") +
      '</select></label><span class="filter-count">' +
      shown.length +
      " flow(s)</span></div>";
    if (!shown.length) {
      return select + '<div class="empty">No flow matches.</div>';
    }
    return (
      select +
      "<table><thead><tr>" +
      (withProject ? "<th>Project</th>" : "") +
      sortableHeader("flow", "Flow", view.sort) +
      sortableHeader("health", "Status", view.sort) +
      sortableHeader("started", "Last run", view.sort) +
      sortableHeader("duration", "Duration", view.sort, true) +
      sortableHeader("rows", "Rows written", view.sort, true) +
      sortableHeader("success", "Last success", view.sort) +
      "<th>History</th></tr></thead><tbody>" +
      sortFlows(shown, view.sort)
        .map(function (flow) {
          var execution = flow.execution;
          return (
            "<tr>" +
            (withProject ? "<td>" + esc(flow.projectTitle || flow.project) + "</td>" : "") +
            '<td><a href="' +
            esc(flow.href) +
            '">' +
            flowLabel(flow) +
            "</a></td><td>" +
            healthBadge(flow.health) +
            (flow.health === "unreachable" && execution.message
              ? '<div class="muted cell-note">' + esc(execution.message) + "</div>"
              : "") +
            '</td><td class="nowrap">' +
            moment(execution.started_at, now) +
            '</td><td class="num">' +
            formatDuration(execution.duration_seconds) +
            '</td><td class="num">' +
            formatCount(execution.rows_written) +
            '</td><td class="nowrap">' +
            moment(execution.last_success_at, now) +
            "</td><td>" +
            historyStrip(flow.history) +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table>"
    );
  }

  function sourceProblem(source) {
    if (source.loading) {
      return "Reading its backends…";
    }
    if (source.error) {
      return source.error;
    }
    if (!source.state) {
      return "No live state.";
    }
    if (!source.state.available) {
      return source.state.message || "No backend could be reached.";
    }
    var section = source.state.execution_section || {};
    return section.status === "unavailable" ? section.message || "Executions unavailable." : null;
  }

  /* A refresh that fails keeps the previous state on the page, and says so:
     the figures below it are older than the click that asked for them. */
  function staleNotice(sources) {
    var stale = sources.filter(function (source) {
      return source.state && source.error && !source.loading;
    });
    return stale.length
      ? '<p class="card stale-notice" role="status">' +
          healthBadge("unreachable") +
          " The last refresh failed, the previous state is shown: " +
          esc(
            stale
              .map(function (source) {
                return (source.title || source.name) + " (" + source.error + ")";
              })
              .join(", ")
          ) +
          "</p>"
      : "";
  }

  /* Flows whose backend did not answer count in no figure, which would read
     as "nothing wrong" if the page did not say how many they are. */
  function unreachableNotice(flows, listable) {
    var unreachable = flows.filter(function (flow) {
      return flow.health === "unreachable";
    });
    if (!unreachable.length) {
      return "";
    }
    var reasons = distinct(
      unreachable.map(function (flow) {
        return flow.execution.message;
      })
    );
    return (
      '<p class="card stale-notice" role="status">' +
      healthBadge("unreachable") +
      " <strong>" +
      formatCount(unreachable.length) +
      "</strong> of " +
      formatCount(flows.length) +
      " flows are in none of the figures below: the backend holding their state could not be read" +
      (reasons.length ? ", " + esc(reasons.join(", ")) : "") +
      "." +
      (listable
        ? ' <button type="button" class="inline-button" data-cockpit-status="unreachable">List them</button>'
        : "") +
      "</p>"
    );
  }

  function projectsTable(sources, flows, now) {
    return (
      '<table><thead><tr><th>Project</th><th>State</th><th class="num">Flows</th>' +
      '<th class="num">Failed</th><th class="num">Interrupted</th><th class="num">Late</th>' +
      '<th class="num">Running</th><th class="num">Success rate, 24 h</th><th>Last run</th></tr></thead><tbody>' +
      sources
        .map(function (source) {
          var own = flows.filter(function (flow) {
            return flow.project === source.name;
          });
          var problem = sourceProblem(source);
          var counts = healthCounts(own);
          var latest = own.reduce(function (newest, flow) {
            var startedAt = time(flow.execution.started_at);
            return startedAt !== null && (newest === null || startedAt > newest) ? startedAt : newest;
          }, null);
          function count(health) {
            var value = counts[health] || 0;
            return (
              '<td class="num">' + (value ? "<strong>" + formatCount(value) + "</strong>" : "0") + "</td>"
            );
          }
          // A platform's own site selects the product in place (source.scope).
          var selects = source.scope !== undefined && source.scope !== null;
          return (
            '<tr><td><a href="' +
            esc(selects ? "#/cockpit" : (source.href || "") + "#/cockpit") +
            '"' +
            (selects ? ' data-cockpit-scope="' + esc(source.scope) + '"' : "") +
            ">" +
            esc(source.title || source.name) +
            "</a></td><td>" +
            (problem
              ? '<span class="badge warn">' +
                (source.loading ? "loading" : "unavailable") +
                '</span> <span class="muted">' +
                esc(problem) +
                "</span>"
              : counts.unreachable
                ? '<span class="badge warn">' +
                  formatCount(counts.unreachable) +
                  " flow(s) unreachable</span>"
                : '<span class="badge ok">read</span>') +
            "</td>" +
            (own.length
              ? '<td class="num">' +
                formatCount(own.length) +
                "</td>" +
                count("failed") +
                count("interrupted") +
                count("late") +
                count("running") +
                '<td class="num">' +
                formatRate(windowStats(own, DAY_MS).rate) +
                '</td><td class="nowrap">' +
                moment(latest === null ? null : new Date(latest).toISOString(), now) +
                "</td>"
              : '<td class="num">—</td>'.repeat(6) + "<td>—</td>") +
            "</tr>"
          );
        })
        .join("") +
      "</tbody></table>"
    );
  }

  function section(title, body) {
    return '<section class="card"><h2>' + esc(title) + "</h2>" + body + "</section>";
  }

  function distinct(values) {
    return values.filter(function (value, index) {
      return value && values.indexOf(value) === index;
    });
  }

  /* Which system the page shows. The environment and the profile are named
     apart: an environment that declares no profile is read through whatever
     the default one points at, and the reader has to be able to see that. */
  function originLine(sources, now) {
    var states = sources
      .map(function (source) {
        return source.state;
      })
      .filter(Boolean);
    if (!states.length) {
      return "";
    }
    var environments = distinct(
      states.map(function (state) {
        return state.environment;
      })
    );
    var profiles = distinct(
      states.map(function (state) {
        return state.connection_profile;
      })
    );
    var oldest = states.reduce(function (value, state) {
      return value === null || time(state.collected_at) < time(value) ? state.collected_at : value;
    }, null);
    return (
      '<span class="origin"><span class="muted">Environment</span> <strong>' +
      esc(environments.join(", ") || "not specified") +
      '</strong></span><span class="origin"><span class="muted">Connection profile</span> <strong>' +
      esc(profiles.join(", ") || "—") +
      '</strong></span><span class="origin"><span class="muted">Collected</span> ' +
      '<strong title="' +
      esc(formatDate(oldest)) +
      '">' +
      esc(formatAge(oldest, now)) +
      "</strong></span>"
    );
  }

  /* `sort` is the column a page opens sorted on, the latest run first by
     default. */
  function createView(sort) {
    return {
      text: "",
      project: "",
      namespace: "",
      status: "",
      sort: sort || { key: "started", descending: true },
      refreshing: false,
    };
  }

  function option(value, current, label) {
    return (
      '<option value="' +
      esc(value) +
      '"' +
      (value === current ? " selected" : "") +
      ">" +
      esc(label) +
      "</option>"
    );
  }

  function namespaceChoices(flows) {
    var found = {};
    flows.forEach(function (flow) {
      var parts = flow.namespace ? flow.namespace.split(".") : [];
      for (var depth = 1; depth <= parts.length; depth += 1) {
        found[parts.slice(0, depth).join(".")] = true;
      }
    });
    return Object.keys(found).sort();
  }

  /* The controls sit in one row above everything they apply to. */
  function renderHeader(sources, view, now) {
    var flows = collectFlows(sources);
    var namespaces = namespaceChoices(
      flows.filter(function (flow) {
        return !view.project || flow.project === view.project;
      })
    );
    return (
      '<div class="cockpit-origin">' +
      originLine(sources, now) +
      '<span class="origin"><button type="button" class="inline-button" data-cockpit-refresh' +
      ' title="Read the live state again"' +
      (view.refreshing ? " disabled" : "") +
      ">" +
      (view.refreshing ? "Reading…" : "Reload") +
      "</button></span></div>" +
      '<div class="filter-toolbar cockpit-filters">' +
      '<input type="search" data-cockpit-text placeholder="Filter flows…" aria-label="Filter flows" ' +
      'autocomplete="off" value="' +
      esc(view.text) +
      '" />' +
      (sources.length > 1
        ? '<select data-cockpit-project aria-label="Project">' +
          option("", view.project, "All projects") +
          sources
            .map(function (source) {
              return option(source.name, view.project, source.title || source.name);
            })
            .join("") +
          "</select>"
        : "") +
      (namespaces.length
        ? '<select data-cockpit-namespace aria-label="Namespace">' +
          option("", view.namespace, "All namespaces") +
          namespaces
            .map(function (namespace) {
              return option(namespace, view.namespace, namespace);
            })
            .join("") +
          "</select>"
        : "") +
      "</div>"
    );
  }

  function historyDays(sources) {
    return sources.reduce(function (value, source) {
      return (source.state && source.state.history_days) || value;
    }, DEFAULT_HISTORY_DAYS);
  }

  function renderBody(sources, view, now) {
    var multiple = sources.length > 1;
    var flows = filterFlows(collectFlows(sources), view);
    var days = historyDays(sources);

    if (!multiple && sourceProblem(sources[0]) && !flows.length) {
      return section("Executions", '<p class="muted">' + esc(sourceProblem(sources[0])) + "</p>");
    }
    var shownSources = view.project
      ? sources.filter(function (source) {
          return source.name === view.project;
        })
      : sources;
    return (
      staleNotice(sources) +
      unreachableNotice(flows, true) +
      kpiTiles(flows, view) +
      section("Needs attention", attentionList(flows, now, multiple)) +
      (multiple ? section("Health per project", projectsTable(shownSources, flows, now)) : "") +
      section("Runs per day, last " + days + " days (UTC)", dailyChart(flows, days)) +
      section("Latest executions", executionsTable(flows, view, now, multiple))
    );
  }

  /* ---------------------------------------------------------- longest runs */

  function runLink(flow, run, label) {
    return (
      '<a href="' +
      esc(flow.href + "/run/" + encodeURIComponent(run.flow_uid)) +
      '" title="Its execution lineage">' +
      label +
      "</a>"
    );
  }

  function timedCell(item) {
    if (!item) {
      return "—";
    }
    return (
      esc(formatDuration(item.seconds)) +
      (item.running ? '<div class="muted cell-note">running when read</div>' : "")
    );
  }

  function formatRatio(ratio) {
    return ratio === null || ratio === undefined ? "—" : "×" + (Math.round(ratio * 10) / 10).toFixed(1);
  }

  function longestTiles(rows, flows, days) {
    var top = sortFlows(rows, { key: "longest", descending: true })[0];
    var runs = 0;
    var seconds = 0;
    var partial = false;
    rows.forEach(function (row) {
      runs += row.timing.runs;
      seconds += row.timing.total;
      partial = partial || row.timing.partial;
    });
    var bound = partial ? "≥ " : "";
    return (
      '<div class="tile-row kpi-row">' +
      tile({
        value: top ? formatDuration(top.timing.longest.seconds) : "—",
        label: "Longest run",
        detail: top ? top.name : "no run timed",
        hint: top ? top.id : "",
      }) +
      tile({
        value: bound + formatDuration(seconds),
        label: "Run time, " + days + " d",
        detail: bound + formatCount(runs) + " runs timed",
        hint: "Durations of the timed runs added up, parallel runs included",
      }) +
      tile({
        value: formatCount(rows.length),
        label: "Flows timed",
        detail: "of " + formatCount(flows.length) + " flows",
        hint: "Flows with at least one run of known duration in the history read",
      }) +
      "</div>"
    );
  }

  function longestTable(rows, view, now, withProject) {
    if (!rows.length) {
      return '<div class="empty">No run of these flows can be timed in the history read.</div>';
    }
    return (
      '<div class="filter-toolbar"><span class="filter-count">' +
      formatCount(rows.length) +
      " flow(s)</span></div>" +
      "<table><thead><tr>" +
      (withProject ? "<th>Project</th>" : "") +
      sortableHeader("flow", "Flow", view.sort) +
      sortableHeader("longest", "Longest", view.sort, true) +
      "<th>Started</th>" +
      sortableHeader("typical", "Typical", view.sort, true) +
      sortableHeader("ratio", "vs typical", view.sort, true) +
      sortableHeader("latest", "Latest", view.sort, true) +
      sortableHeader("runs", "Runs", view.sort, true) +
      sortableHeader("total", "Total", view.sort, true) +
      "<th>History</th></tr></thead><tbody>" +
      sortFlows(rows, view.sort)
        .map(function (row) {
          var timing = row.timing;
          var bound = timing.partial ? "≥ " : "";
          return (
            "<tr>" +
            (withProject ? "<td>" + esc(row.projectTitle || row.project) + "</td>" : "") +
            '<td><a href="' +
            esc(row.href) +
            '">' +
            flowLabel(row) +
            '</a></td><td class="num">' +
            timedCell(timing.longest) +
            '</td><td class="nowrap">' +
            runLink(row, timing.longest.run, moment(timing.longest.run.started_at, now)) +
            '</td><td class="num">' +
            (timing.typical === null ? "—" : esc(formatDuration(timing.typical))) +
            '</td><td class="num">' +
            formatRatio(timing.ratio) +
            '</td><td class="num">' +
            timedCell(timing.latest) +
            '</td><td class="num">' +
            bound +
            formatCount(timing.runs) +
            '</td><td class="num">' +
            bound +
            esc(formatDuration(timing.total)) +
            "</td><td>" +
            historyStrip(row.history) +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table>"
    );
  }

  /* The flows whose runs take the most time, over the runs the state holds:
     the cockpit's filters apply, the rows are timeFlows'. */
  function renderLongestRuns(sources, view, now) {
    var multiple = sources.length > 1;
    var flows = filterFlows(collectFlows(sources), view);
    var days = historyDays(sources);
    if (!multiple && sourceProblem(sources[0]) && !flows.length) {
      return section("Longest runs", '<p class="muted">' + esc(sourceProblem(sources[0])) + "</p>");
    }
    var rows = timeFlows(flows, now);
    return (
      staleNotice(sources) +
      unreachableNotice(flows, false) +
      longestTiles(rows, flows, days) +
      section("Longest runs, last " + days + " days", longestTable(rows, view, now, multiple))
    );
  }

  /* --------------------------------------------------------- one flow page */

  function pair(label, value) {
    return value ? "<dt>" + esc(label) + "</dt><dd>" + value + "</dd>" : "";
  }

  /* A run's bar is as tall as it was long, in the colour of its outcome: a
     flow that slows down shows before it fails. */
  function durationChart(history) {
    var shown = history.slice(0, DURATION_CHART_RUNS);
    var runs = shown.slice().reverse();
    var longest = runs.reduce(function (value, run) {
      return Math.max(value, run.duration_seconds || 0);
    }, 0);
    if (runs.length < 2 || !longest) {
      return "";
    }
    return (
      "<h3>Duration per run" +
      (history.length > DURATION_CHART_RUNS
        ? ", latest " + DURATION_CHART_RUNS + " of " + history.length
        : "") +
      "</h3>" +
      '<div class="day-chart compact' +
      (runs.length > DENSE_CHART_COLUMNS ? " dense" : "") +
      '"><div class="day-axis" aria-hidden="true"><span>' +
      formatDuration(longest) +
      "</span><span>0s</span></div>" +
      '<div class="day-plot">' +
      runs
        .map(function (run) {
          var share = ((run.duration_seconds || 0) / longest) * 100;
          return (
            '<div class="day" tabindex="0" role="img" data-tip="' +
            esc(runSummary(run)) +
            '" aria-label="' +
            esc(runSummary(run)) +
            '"><div class="day-stack" style="height:' +
            Math.max(share, 2).toFixed(2) +
            '%"><span class="day-part run-' +
            esc(run.outcome) +
            '" style="flex-grow:1"></span></div></div>'
          );
        })
        .join("") +
      "</div></div>" +
      '<div class="legend">' +
      OUTCOMES.filter(function (outcome) {
        return runs.some(function (run) {
          return run.outcome === outcome;
        });
      })
        .map(function (outcome) {
          return (
            '<span class="legend-entry"><span class="legend-key run-' +
            outcome +
            '"></span>' +
            esc(OUTCOME_LABELS[outcome]) +
            "</span>"
          );
        })
        .join("") +
      "</div>"
    );
  }

  function stepRows(step) {
    var written = [
      "target_entries_inserted_in_success",
      "target_entries_updated_in_success",
      "target_entries_logically_deleted_in_success",
      "target_entries_deleted_in_success",
    ].reduce(function (total, key) {
      return step[key] === undefined || step[key] === null ? total : (total || 0) + step[key];
    }, null);
    return formatCount(written);
  }

  function stepsTable(steps) {
    return (
      '<h3>Steps of the latest run</h3><table><thead><tr><th>Step</th><th>Status</th><th class="num">Duration</th>' +
      '<th class="num">Rows written</th><th>Detail</th></tr></thead><tbody>' +
      steps
        .map(function (step) {
          return (
            "<tr><td>" +
            esc(step.step_name) +
            (step.step_category ? ' <span class="muted">' + esc(step.step_category) + "</span>" : "") +
            "</td><td>" +
            esc(step.step_status || "—") +
            '</td><td class="num">' +
            formatDuration(step.duration_seconds) +
            '</td><td class="num">' +
            stepRows(step) +
            "</td><td>" +
            esc(firstLine(step.step_error)) +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table>"
    );
  }

  /* `shown` is how many of the newest runs are listed, a page when unset:
     the table opens on its own once the reader asked for more. */
  function runsTable(history, flowId, shown) {
    var limit = Math.min(history.length, shown || RUNS_TABLE_PAGE);
    // The Period column only shows once a listed run recorded its period.
    var withPeriod = history.slice(0, limit).some(function (run) {
      return run.period_key;
    });
    return (
      '<details class="as-table"' +
      (limit > RUNS_TABLE_PAGE ? " open" : "") +
      "><summary>Show the " +
      history.length +
      ' run(s) as a table</summary><table><thead><tr><th>Started</th>' +
      (withPeriod ? "<th>Period</th>" : "") +
      "<th>Outcome</th><th>Strategy</th>" +
      '<th class="num">Duration</th><th class="num">Rows read</th><th class="num">Rows written</th><th>Error</th></tr></thead><tbody>' +
      history
        .slice(0, limit)
        .map(function (run) {
          return (
            '<tr><td class="nowrap"><a href="#/flow/' +
            encodeURIComponent(flowId) +
            "/run/" +
            encodeURIComponent(run.flow_uid) +
            '" title="Its execution lineage">' +
            esc(formatDate(run.started_at)) +
            "</a></td>" +
            (withPeriod
              ? '<td class="nowrap"' +
                (run.scheduled_at ? ' title="' + esc("scheduled for " + formatDate(run.scheduled_at)) + '"' : "") +
                ">" +
                esc(run.period_key || "—") +
                "</td>"
              : "") +
            "<td>" +
            healthBadge(run.outcome) +
            "</td><td>" +
            esc(run.data_load_strategy || "—") +
            '</td><td class="num">' +
            formatDuration(run.duration_seconds) +
            '</td><td class="num">' +
            formatCount(run.rows_read) +
            '</td><td class="num">' +
            formatCount(run.rows_written) +
            "</td><td>" +
            esc(firstLine(run.error)) +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table>" +
      (limit < history.length
        ? '<p class="muted note">Newest ' +
          limit +
          " of " +
          history.length +
          ' runs. <button type="button" class="inline-button" data-runs-more="' +
          esc(flowId) +
          '" data-runs-next="' +
          (limit + RUNS_TABLE_PAGE) +
          '">Show ' +
          Math.min(RUNS_TABLE_PAGE, history.length - limit) +
          " more</button></p>"
        : "") +
      "</details>"
    );
  }

  /* The executions of one flow, for its own page. Empty when the state holds
     nothing on it, which is the case of a flow that tracks no state.
     `options.runsShown` is how many runs its table lists. */
  function renderFlow(state, flowId, now, options) {
    var runsShown = options && options.runsShown;
    var flow = collectFlows([{ name: "", href: "", state: state }]).filter(function (item) {
      return item.id === flowId;
    })[0];
    if (!flow) {
      return "";
    }
    var execution = flow.execution;
    var title = "<h2>Executions " + healthBadge(flow.health) + "</h2>";
    if (!execution.started_at) {
      return (
        '<section class="card">' +
        title +
        '<p class="muted">' +
        esc(execution.message || "No execution recorded.") +
        "</p></section>"
      );
    }
    var period = windowStats([flow], (state.history_days || DEFAULT_HISTORY_DAYS) * DAY_MS);
    return (
      '<section class="card">' +
      title +
      '<dl class="kv">' +
      pair(
        "Last run",
        moment(execution.started_at, now) + ", " + formatDuration(execution.duration_seconds)
      ) +
      pair(
        "Last success",
        execution.last_success_at ? moment(execution.last_success_at, now) : "never"
      ) +
      pair(
        "Success rate, " + (state.history_days || DEFAULT_HISTORY_DAYS) + " days",
        period.completed
          ? formatRate(period.rate) +
              ' <span class="muted">(' +
              (period.partial ? "≥ " : "") +
              period.successes +
              " of " +
              period.completed +
              " runs)</span>"
          : ""
      ) +
      pair("Expected", esc(flow.frequency)) +
      pair("Load strategy", esc(execution.data_load_strategy)) +
      pair(
        "Rows read / written / in error",
        [execution.rows_read, execution.rows_written, execution.rows_in_error].map(formatCount).join(" / ")
      ) +
      pair(
        "Pull window",
        execution.pull_from || execution.pull_to
          ? esc(formatDate(execution.pull_from)) + " → " + esc(formatDate(execution.pull_to))
          : ""
      ) +
      pair(
        "Source last updated",
        execution.source_last_updated_at ? esc(formatDate(execution.source_last_updated_at)) : ""
      ) +
      pair("Requested by", esc(execution.requestor)) +
      pair(
        "Read from",
        esc(
          [
            state.environment ? "environment " + state.environment : null,
            state.connection_profile ? "profile " + state.connection_profile : null,
          ]
            .filter(Boolean)
            .join(", ")
        )
      ) +
      "</dl>" +
      (execution.execution_error ? "<h3>Error</h3><pre>" + esc(execution.execution_error) + "</pre>" : "") +
      durationChart(flow.history) +
      ((execution.steps || []).length ? stepsTable(execution.steps) : "") +
      (flow.history.length ? runsTable(flow.history, flowId, runsShown) : "") +
      "</section>"
    );
  }

  /* The flows writing or reading a structure, and how each ran last. A
     link is {id, role}; `nameOf` draws a flow's name as the page links it.
     A flow the state does not hold keeps its row, its run cells empty. */
  function renderLinkedFlows(state, links, now, nameOf) {
    var byId = {};
    collectFlows([{ name: "", href: "", state: state }]).forEach(function (flow) {
      byId[flow.id] = flow;
    });
    return (
      '<div class="table-scroll"><table class="linked-flows"><thead><tr>' +
      "<th>Flow</th><th>Role</th><th>Status</th><th>Last run</th>" +
      '<th class="num">Took</th><th class="num">Rows written</th>' +
      "<th>Last success</th><th>Expected</th><th>History</th>" +
      "</tr></thead><tbody>" +
      links
        .map(function (link) {
          var flow = byId[link.id];
          var execution = flow ? flow.execution : null;
          var latest = flow && flow.history.length ? flow.history[0] : null;
          var started = execution ? execution.started_at : null;
          var duration = latest ? runDuration(latest, flow.collectedAt) : null;
          var cells = flow
            ? [
                healthBadge(flow.health) +
                  (flow.health === "unreachable" && execution.message
                    ? '<div class="muted cell-note">' + esc(execution.message) + "</div>"
                    : ""),
                started
                  ? latest && latest.flow_uid && latest.started_at === started
                    ? runLink(flow, latest, moment(started, now))
                    : moment(started, now)
                  : "—",
                timedCell(duration),
                esc(formatCount(execution.rows_written) || "—"),
                started ? (execution.last_success_at ? moment(execution.last_success_at, now) : "never") : "—",
                esc(flow.frequency || "—"),
                historyStrip(flow.history),
              ]
            : ['<span class="muted">not in the live state</span>', "—", "—", "—", "—", "—", "—"];
          return (
            "<tr><td>" +
            nameOf(link.id) +
            "</td><td>" +
            esc(link.role) +
            "</td><td>" +
            cells[0] +
            '</td><td class="nowrap">' +
            cells[1] +
            '</td><td class="num">' +
            cells[2] +
            '</td><td class="num">' +
            cells[3] +
            '</td><td class="nowrap">' +
            cells[4] +
            "</td><td>" +
            cells[5] +
            "</td><td>" +
            cells[6] +
            "</td></tr>"
          );
        })
        .join("") +
      "</tbody></table></div>"
    );
  }

  /* The health of the project in one line, for its overview page. */
  function renderSummary(state) {
    var flows = collectFlows([{ name: "", href: "", state: state }]);
    if (!flows.length || !state.available) {
      return "";
    }
    var counts = healthCounts(flows);
    var day = windowStats(flows, DAY_MS);
    var parts = ATTENTION.concat(["running", "unreachable"])
      .filter(function (health) {
        return counts[health];
      })
      .map(function (health) {
        return healthBadge(health) + " " + formatCount(counts[health]);
      });
    return (
      '<a class="card health-strip" href="#/cockpit"><strong>Executions</strong>' +
      "<span>" +
      (parts.length ? parts.join("</span><span>") : healthBadge("succeeded") + " nothing to look at") +
      "</span><span>" +
      esc(formatRate(day.rate)) +
      ' <span class="muted">of ' +
      formatCount(day.completed) +
      " runs succeeded in 24 h</span></span>" +
      '<span class="muted">' +
      esc(
        (state.environment ? "environment " + state.environment + ", " : "") +
          "profile " +
          (state.connection_profile || "—")
      ) +
      "</span></a>"
    );
  }

  /* ----------------------------------------------------------- interaction */

  var tooltip = null;

  /* One tooltip for every mark of the page, on hover and on keyboard focus.
     Its text is an error or a flow name read from a database, so it is only
     ever set as text. */
  function attachTooltip(root) {
    if (!root || root.getAttribute("data-tooltip-ready")) {
      return;
    }
    root.setAttribute("data-tooltip-ready", "1");
    function show(event) {
      var mark = event.target.closest ? event.target.closest("[data-tip]") : null;
      if (!mark) {
        hide();
        return;
      }
      if (!tooltip) {
        tooltip = document.createElement("div");
        tooltip.className = "chart-tooltip";
        tooltip.setAttribute("role", "tooltip");
        document.body.appendChild(tooltip);
      }
      tooltip.textContent = mark.getAttribute("data-tip");
      tooltip.hidden = false;
      var box = mark.getBoundingClientRect();
      var size = tooltip.getBoundingClientRect();
      var left = box.left + box.width / 2 - size.width / 2;
      var top = box.top - size.height - 8;
      tooltip.style.left =
        Math.max(8, Math.min(left, document.documentElement.clientWidth - size.width - 8)) + "px";
      tooltip.style.top = (top < 8 ? box.bottom + 8 : top) + "px";
    }
    function hide() {
      if (tooltip) {
        tooltip.hidden = true;
      }
    }
    root.addEventListener("mouseover", show);
    root.addEventListener("focusin", show);
    root.addEventListener("mouseleave", hide);
    root.addEventListener("focusout", hide);
    window.addEventListener("scroll", hide, true);
  }

  /* Draw the cockpit in an element and keep it alive there.

     options.sources() returns the current sources, options.refresh(force)
     starts reading them again and the caller calls update() as they arrive.
     The filters keep their values and the focus across both. */
  function mount(root, options) {
    var view = options.view || createView();

    root.innerHTML =
      '<div data-cockpit-header></div><div data-cockpit-body aria-live="polite"></div>';
    var header = root.querySelector("[data-cockpit-header]");
    var body = root.querySelector("[data-cockpit-body]");

    function drawHeader() {
      var active = document.activeElement;
      var typing = active && header.contains(active) && active.hasAttribute("data-cockpit-text");
      var caret = typing ? active.selectionStart : null;
      header.innerHTML = renderHeader(options.sources(), view, Date.now());
      if (typing) {
        var input = header.querySelector("[data-cockpit-text]");
        input.focus();
        input.setSelectionRange(caret, caret);
      }
    }

    var render = options.render || renderBody;

    function drawBody() {
      body.innerHTML = render(options.sources(), view, Date.now());
      body.className = view.refreshing ? "refreshing" : "";
    }

    function update() {
      view.refreshing = options.sources().some(function (source) {
        return source.loading;
      });
      drawHeader();
      drawBody();
    }

    function refresh() {
      if (!view.refreshing) {
        options.refresh(true);
        update();
      }
    }

    root.addEventListener("input", function (event) {
      if (event.target.hasAttribute("data-cockpit-text")) {
        view.text = event.target.value;
        drawBody();
      }
    });
    root.addEventListener("change", function (event) {
      var target = event.target;
      if (target.hasAttribute("data-cockpit-project")) {
        view.project = target.value;
        view.namespace = "";
        update();
      } else if (target.hasAttribute("data-cockpit-namespace")) {
        view.namespace = target.value;
        drawBody();
      } else if (target.hasAttribute("data-cockpit-status-select")) {
        view.status = target.value;
        drawBody();
      }
    });
    root.addEventListener("click", function (event) {
      var target = event.target.closest("button");
      if (!target) {
        return;
      }
      if (target.hasAttribute("data-cockpit-refresh")) {
        refresh();
      } else if (target.hasAttribute("data-cockpit-status")) {
        var status = target.getAttribute("data-cockpit-status");
        view.status = view.status === status ? "" : status;
        drawBody();
        refocus('[data-cockpit-status="' + status + '"]');
      } else if (target.hasAttribute("data-cockpit-sort")) {
        var key = target.getAttribute("data-cockpit-sort");
        view.sort = {
          key: key,
          descending: view.sort.key === key ? !view.sort.descending : key !== "flow" && key !== "health",
        };
        drawBody();
        refocus('[data-cockpit-sort="' + key + '"]');
      }
    });

    function refocus(selector) {
      var element = body.querySelector(selector);
      if (element) {
        element.focus({ preventScroll: true });
      }
    }

    update();
    return { update: update };
  }

  /* ---------------------------------------------------------- the platform */

  /* The search of a catalog: every structure and flow of every product,
     read from the platform index, each opening the page of the product that
     declares it. `base` leads from the page to the catalog root. */
  var PLATFORM_SEARCH_LIMIT = 40;

  function platformSearch(index, query, base) {
    var terms = String(query || "")
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
    if (!index || !terms.length) {
      return [];
    }
    var projects = {};
    (index.projects || []).forEach(function (project) {
      projects[project.name] = project;
    });
    var results = [];
    [
      ["structure", index.structures || {}],
      ["flow", index.flows || {}],
    ].forEach(function (pair) {
      Object.keys(pair[1]).forEach(function (id) {
        var text = id.toLowerCase();
        if (
          !terms.every(function (term) {
            return text.indexOf(term) !== -1;
          })
        ) {
          return;
        }
        var project = projects[pair[1][id]] || { name: pair[1][id], href: "" };
        results.push({
          kind: pair[0],
          id: id,
          project: project.name,
          projectTitle: project.title || project.name,
          href: base + String(project.href).replace(/^\.\//, "") + "#/" + pair[0] + "/" + encodeURIComponent(id),
        });
      });
    });
    results.sort(function (a, b) {
      return a.id.length - b.id.length || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
    });
    return results.slice(0, PLATFORM_SEARCH_LIMIT);
  }

  /* A platform served by `nld docs catalog serve` has one synchroniser for
     all its projects: any project's Admin endpoint describes them all. */
  function syncStatusUrl(sources) {
    for (var index = 0; index < sources.length; index += 1) {
      var url = sources[index].url || "";
      if (/api\/state$/.test(url)) {
        return url.replace(/api\/state$/, "api/admin/sync");
      }
    }
    return null;
  }

  /* What the store holds, in one string: it changes when a sync stored. */
  function syncMarker(status, project) {
    return (status.projects || [])
      .filter(function (item) {
        return !project || item.name === project;
      })
      .map(function (item) {
        return item.name + "=" + (item.synced_at || "");
      })
      .join("|");
  }

  window.NLD_COCKPIT = {
    attachTooltip: attachTooltip,
    classifyHealth: classifyHealth,
    collectFlows: collectFlows,
    createView: createView,
    dailyRuns: dailyRuns,
    filterFlows: filterFlows,
    formatCompact: formatCompact,
    formatRate: formatRate,
    healthBadge: healthBadge,
    mount: mount,
    platformSearch: platformSearch,
    renderBody: renderBody,
    renderFlow: renderFlow,
    renderHeader: renderHeader,
    renderLinkedFlows: renderLinkedFlows,
    renderLongestRuns: renderLongestRuns,
    renderSummary: renderSummary,
    runDuration: runDuration,
    sortFlows: sortFlows,
    syncMarker: syncMarker,
    syncStatusUrl: syncStatusUrl,
    timeFlows: timeFlows,
    windowStats: windowStats,
  };
})();

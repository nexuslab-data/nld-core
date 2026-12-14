(function () {
  "use strict";

  var snapshot = window.NLD_DOCS_SNAPSHOT || {};
  /* Where this site reads its live state from. A site served by
     `nld docs serve` calls the local API; a published one reads a
     state.json refreshed by a scheduled job, or shows no state at all.
     Written beside the page so the same build serves from a laptop, a
     bucket or an internal host. */
  var siteConfig = window.NLD_DOCS_CONFIG || {};
  var contentEl = document.getElementById("content");
  var navEl = document.getElementById("nav");
  var searchInput = document.getElementById("search-input");

  var structureById = {};
  var flowById = {};
  var entitiesByType = snapshot.entities || {};
  var namespaceByName = {};
  var searchIndex = [];
  var liveState = null;
  var liveStateError = null;
  var liveStateLoaded = false;
  var liveStateLoading = false;
  var stateApiEnabled = null;
  // The namespace the whole site is narrowed to, picked in the sidebar; ""
  // shows everything. Kept per project, from one visit to the next.
  var scope = "";
  var SCOPE_STORAGE_KEY =
    "nld-docs-scope:" + ((snapshot.project && snapshot.project.name) || "");
  var cockpitLib = window.NLD_COCKPIT;
  var cockpitView = cockpitLib.createView();
  // The Longest runs page keeps its own filters, the longest run first.
  var longestView = cockpitLib.createView({ key: "longest", descending: true });
  var cockpitMount = null;
  var termsByDictionary = {};
  var lineageView = null;
  // The drawing the current view was set for: a new drawing gets a new view.
  var lineageViewFor = null;
  var LINEAGE_STORAGE_KEY = "nld-docs-lineage";
  // Focused on a node, the lineage goes `up` and `down` hops each way, two
  // to start with, as the execution lineage does.
  var lineageOptions = {
    selection: "",
    groupDepth: 1,
    collapsedGroups: {},
    up: 2,
    down: 2,
    structuresOnly: false,
  };
  var searchSelection = -1;
  var filterCounter = 0;

  /* ---------------------------------------------------------------- utils */

  function escapeHtml(value) {
    if (value === null || value === undefined) {
      return "";
    }
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function encodeSegment(value) {
    return encodeURIComponent(String(value === undefined ? "" : value));
  }

  function isEmpty(value) {
    if (value === null || value === undefined || value === "") {
      return true;
    }
    if (Array.isArray(value)) {
      return value.length === 0;
    }
    if (typeof value === "object") {
      return Object.keys(value).length === 0;
    }
    return false;
  }

  function formatDate(value) {
    if (!value) {
      return "—";
    }
    var parsed = new Date(value);
    if (isNaN(parsed.getTime())) {
      return String(value);
    }
    return parsed.toISOString().replace("T", " ").slice(0, 19) + " UTC";
  }

  function formatDuration(seconds) {
    if (seconds === null || seconds === undefined) {
      return "—";
    }
    var total = Math.round(Number(seconds));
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

  function namespaceLabel(namespace) {
    return !namespace || namespace === "." ? "root" : namespace;
  }

  function splitId(nodeId) {
    var value = String(nodeId === undefined || nodeId === null ? "" : nodeId);
    var separator = value.lastIndexOf(".");
    if (separator === -1) {
      return { namespace: null, name: value };
    }
    return { namespace: value.slice(0, separator), name: value.slice(separator + 1) };
  }

  /* Every identifier is displayed as "[namespace] name": the namespace reads
     as a tag and the asset name stays scannable in long lists. */
  function displayId(nodeId) {
    var parts = splitId(nodeId);
    return (
      (parts.namespace ? '<span class="ns-tag">[' + escapeHtml(parts.namespace) + "]</span> " : "") +
      escapeHtml(parts.name)
    );
  }

  /* A structure's characterisations, keys first: the primary key, then the
     business key, then the others by kind and name. */
  var CHARACTERISATION_ORDER = ["primary_key", "business_key"];

  function sortCharacterisations(items) {
    function rank(item) {
      var position = CHARACTERISATION_ORDER.indexOf(item.characterisation);
      return position === -1 ? CHARACTERISATION_ORDER.length : position;
    }
    return items.slice().sort(function (a, b) {
      return (
        rank(a) - rank(b) ||
        compareText(a.characterisation || "", b.characterisation || "") ||
        compareText(a.name || "", b.name || "")
      );
    });
  }

  /* ------------------------------------------------------------- markdown */

  function safeHref(url) {
    var trimmed = String(url || "").trim();
    var scheme = /^([a-z][a-z0-9+.-]*):/i.exec(trimmed);
    if (scheme && !/^(https?|mailto)$/i.test(scheme[1])) {
      return null;
    }
    return trimmed;
  }

  function renderInline(text) {
    var out = escapeHtml(text);
    out = out.replace(/`([^`]+)`/g, '<code class="inline">$1</code>');
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
    out = out.replace(/\[([^\]]+)\]\(((?:[^()\s]|\([^()]*\))+)\)/g, function (match, label, url) {
      var href = safeHref(url);
      if (href === null) {
        return label;
      }
      return '<a href="' + href + '" rel="noreferrer">' + label + "</a>";
    });
    return out;
  }

  function isTableRow(line) {
    return /^\s*\|.*\|\s*$/.test(line);
  }

  function isTableSeparator(line) {
    return /^\s*\|(\s*:?-{3,}:?\s*\|)+\s*$/.test(line);
  }

  function splitTableRow(line) {
    return line
      .trim()
      .replace(/^\|/, "")
      .replace(/\|$/, "")
      .split("|")
      .map(function (cell) {
        return cell.trim();
      });
  }

  function renderTable(lines) {
    var header = splitTableRow(lines[0]);
    var rows = lines.slice(2).map(splitTableRow);
    return (
      "<table><thead><tr>" +
      header
        .map(function (cell) {
          return "<th>" + renderInline(cell) + "</th>";
        })
        .join("") +
      "</tr></thead><tbody>" +
      rows
        .map(function (row) {
          return (
            "<tr>" +
            header
              .map(function (cell, index) {
                return "<td>" + renderInline(row[index] || "") + "</td>";
              })
              .join("") +
            "</tr>"
          );
        })
        .join("") +
      "</tbody></table>"
    );
  }

  function renderMarkdown(text) {
    if (!text) {
      return "";
    }
    var lines = String(text).replace(/\r\n/g, "\n").split("\n");
    var html = [];
    var listType = null;
    var inCode = false;
    var codeBuffer = [];
    var paragraph = [];

    function flushParagraph() {
      if (paragraph.length) {
        html.push("<p>" + renderInline(paragraph.join(" ")) + "</p>");
        paragraph = [];
      }
    }

    function flushList() {
      if (listType) {
        html.push("</" + listType + ">");
        listType = null;
      }
    }

    for (var index = 0; index < lines.length; index += 1) {
      var line = lines[index];

      if (/^```/.test(line.trim())) {
        if (inCode) {
          html.push("<pre><code>" + escapeHtml(codeBuffer.join("\n")) + "</code></pre>");
          codeBuffer = [];
          inCode = false;
        } else {
          flushParagraph();
          flushList();
          inCode = true;
        }
        continue;
      }

      if (inCode) {
        codeBuffer.push(line);
        continue;
      }

      if (isTableRow(line) && index + 1 < lines.length && isTableSeparator(lines[index + 1])) {
        flushParagraph();
        flushList();
        var tableLines = [line, lines[index + 1]];
        var cursor = index + 2;
        while (cursor < lines.length && isTableRow(lines[cursor])) {
          tableLines.push(lines[cursor]);
          cursor += 1;
        }
        html.push(renderTable(tableLines));
        index = cursor - 1;
        continue;
      }

      var heading = /^(#{1,6})\s+(.*)$/.exec(line);
      if (heading) {
        flushParagraph();
        flushList();
        var level = Math.min(heading[1].length + 1, 6);
        html.push("<h" + level + ">" + renderInline(heading[2]) + "</h" + level + ">");
        continue;
      }

      var bullet = /^\s*[-*+]\s+(.*)$/.exec(line);
      if (bullet) {
        flushParagraph();
        if (listType !== "ul") {
          flushList();
          html.push("<ul>");
          listType = "ul";
        }
        html.push("<li>" + renderInline(bullet[1]) + "</li>");
        continue;
      }

      var ordered = /^\s*\d+[.)]\s+(.*)$/.exec(line);
      if (ordered) {
        flushParagraph();
        if (listType !== "ol") {
          flushList();
          html.push("<ol>");
          listType = "ol";
        }
        html.push("<li>" + renderInline(ordered[1]) + "</li>");
        continue;
      }

      var quote = /^\s*>\s?(.*)$/.exec(line);
      if (quote) {
        flushParagraph();
        flushList();
        html.push("<blockquote>" + renderInline(quote[1]) + "</blockquote>");
        continue;
      }

      if (!line.trim()) {
        flushParagraph();
        flushList();
        continue;
      }

      paragraph.push(line.trim());
    }

    if (inCode && codeBuffer.length) {
      html.push("<pre><code>" + escapeHtml(codeBuffer.join("\n")) + "</code></pre>");
    }
    flushParagraph();
    flushList();
    return '<div class="markdown">' + html.join("\n") + "</div>";
  }

  /* --------------------------------------------------------------- render */

  function card(title, body) {
    return (
      '<section class="card">' +
      (title ? "<h2>" + escapeHtml(title) + "</h2>" : "") +
      body +
      "</section>"
    );
  }

  function cardWithBadge(title, badgeHtml, body) {
    return (
      '<section class="card">' +
      "<h2>" +
      escapeHtml(title) +
      " " +
      (badgeHtml || "") +
      "</h2>" +
      body +
      "</section>"
    );
  }

  function cardWithAction(title, actionHtml, body) {
    return (
      '<section class="card"><div class="card-head"><h2>' +
      escapeHtml(title) +
      "</h2>" +
      (actionHtml || "") +
      "</div>" +
      body +
      "</section>"
    );
  }

  function emptyBlock(message) {
    return '<div class="empty">' + escapeHtml(message) + "</div>";
  }

  function table(headers, rows) {
    if (!rows.length) {
      return emptyBlock("Nothing to show.");
    }
    var head = headers
      .map(function (header) {
        return "<th>" + escapeHtml(header) + "</th>";
      })
      .join("");
    var body = rows
      .map(function (row) {
        return (
          "<tr>" +
          row
            .map(function (cell) {
              return "<td>" + cell + "</td>";
            })
            .join("") +
          "</tr>"
        );
      })
      .join("");
    return "<table><thead><tr>" + head + "</tr></thead><tbody>" + body + "</tbody></table>";
  }

  function tableWithMeta(headers, rows) {
    if (!rows.length) {
      return emptyBlock("Nothing to show.");
    }
    var head = headers
      .map(function (header) {
        return "<th>" + escapeHtml(header) + "</th>";
      })
      .join("");
    var body = rows
      .map(function (row) {
        var search = [row.name, row.namespace, row.search]
          .filter(function (value) {
            return value !== null && value !== undefined && value !== "";
          })
          .join(" ")
          .toLowerCase();
        return (
          '<tr data-namespace="' +
          escapeHtml(row.namespace === null || row.namespace === undefined ? "" : row.namespace) +
          '" data-kind="' +
          escapeHtml(row.kind || "") +
          '" data-search="' +
          escapeHtml(search) +
          '">' +
          row.cells
            .map(function (cell) {
              return "<td>" + cell + "</td>";
            })
            .join("") +
          "</tr>"
        );
      })
      .join("");
    return "<table><thead><tr>" + head + "</tr></thead><tbody>" + body + "</tbody></table>";
  }

  function namespaceOptions(values) {
    var seen = {};
    values.forEach(function (value) {
      seen[value === null || value === undefined ? "." : value] = true;
    });
    return Object.keys(seen).sort();
  }

  /* A namespace matches a picker value when it is that namespace, one of
     its descendants, or simply contains the typed text: typing "wttj"
     narrows to wttj, wttj.raw, wttj.extraction… as you type. */
  function namespaceMatches(namespace, value) {
    var needle = String(value || "").trim().toLowerCase();
    if (!needle) {
      return true;
    }
    var candidate = (namespace === null || namespace === undefined || namespace === "" ? "." : namespace).toLowerCase();
    if (needle === "." || needle === "root") {
      return candidate === ".";
    }
    return candidate === needle || candidate.indexOf(needle + ".") === 0 || candidate.indexOf(needle) !== -1;
  }

  /* --------------------------------------------------------------- scope */

  function isRootNamespace(namespace) {
    return namespace === null || namespace === undefined || namespace === "" || namespace === ".";
  }

  /* In scope: the namespace picked, or one of the namespaces under it. */
  function inScope(namespace) {
    if (!scope) {
      return true;
    }
    var value = isRootNamespace(namespace) ? "." : String(namespace);
    return value === scope || (scope !== "." && value.indexOf(scope + ".") === 0);
  }

  function scoped(list, namespaceOf) {
    var items = list || [];
    if (!scope) {
      return items;
    }
    return items.filter(function (item) {
      return inScope(namespaceOf ? namespaceOf(item) : item.namespace);
    });
  }

  /* Entities declared at the project root (templates, owners, adapters)
     apply to every namespace, so a namespace view keeps them. */
  function scopedEntities(list) {
    if (!scope) {
      return list || [];
    }
    return (list || []).filter(function (entity) {
      return isRootNamespace(entity.namespace) || inScope(entity.namespace);
    });
  }

  function nodeNamespace(nodeId) {
    var known = flowById[nodeId] || structureById[nodeId];
    if (known) {
      return known.namespace;
    }
    var id = String(nodeId || "");
    var cut = id.lastIndexOf(".");
    return cut > 0 ? id.slice(0, cut) : ".";
  }

  function scopeChoices() {
    var found = {};
    (snapshot.namespaces || []).forEach(function (item) {
      if (isRootNamespace(item.namespace)) {
        found["."] = true;
        return;
      }
      var parts = String(item.namespace).split(".");
      for (var depth = 1; depth <= parts.length; depth += 1) {
        found[parts.slice(0, depth).join(".")] = true;
      }
    });
    return Object.keys(found).sort();
  }

  /* The state narrowed to the scope, so every figure drawn from it counts
     the namespace in view only. */
  function scopedLiveState() {
    return scopeState(liveState);
  }

  function scopeState(state) {
    if (!scope || !state) {
      return state;
    }
    var liveState = state;
    var copy = {};
    Object.keys(liveState).forEach(function (key) {
      copy[key] = liveState[key];
    });
    function byFlow(item) {
      return nodeNamespace(item.flow_id);
    }
    function byStructure(item) {
      return nodeNamespace(item.structure_id);
    }
    copy.executions = scoped(liveState.executions, byFlow);
    copy.sla = scoped(liveState.sla, byFlow);
    copy.flow_deployments = scoped(liveState.flow_deployments, byFlow);
    copy.structure_deployments = scoped(liveState.structure_deployments, byStructure);
    copy.freshness = scoped(liveState.freshness, byStructure);
    return copy;
  }

  function scopeSelection() {
    return scope ? '1+namespace:"' + scope + '"+1' : "";
  }

  function scopeNotice() {
    if (!scope) {
      return "";
    }
    var product = isPlatform() ? platformProduct(scope) : null;
    if (product && product.name === scope) {
      return (
        '<div class="scope-notice" role="status">Showing product <strong>' +
        escapeHtml(product.title || product.name) +
        '</strong> only. <a href="' +
        escapeHtml(product.href) +
        '">Open its own site</a> · <button type="button" class="inline-button" data-scope-clear>Show every product</button></div>'
      );
    }
    return (
      '<div class="scope-notice" role="status">Showing namespace <code class="inline">' +
      escapeHtml(namespaceLabel(scope)) +
      "</code>" +
      (scope === "." ? "" : " and the namespaces under it") +
      ' only. <button type="button" class="inline-button" data-scope-clear>Show everything</button></div>'
    );
  }

  function loadScope() {
    try {
      scope = window.localStorage.getItem(SCOPE_STORAGE_KEY) || "";
    } catch (error) {
      scope = "";
    }
    if (scope && scopeChoices().indexOf(scope) === -1) {
      scope = "";
    }
  }

  function setScope(value) {
    var next = String(value || "").trim();
    if (next && scopeChoices().indexOf(next) === -1) {
      renderScope();
      return;
    }
    if (next === scope) {
      return;
    }
    scope = next;
    adminProject = null;
    try {
      window.localStorage.setItem(SCOPE_STORAGE_KEY, scope);
    } catch (error) {
      /* a private window may refuse storage; the scope still applies */
    }
    cockpitView.namespace = "";
    longestView.namespace = "";
    renderScope();
    renderProjectSwitcher();
    buildNav();
    render();
  }

  /* --------------------------------------------------------- platform site */

  /* The root of a catalog is this application drawn from every product's
     snapshot merged (`nld docs catalog`): a product is the first segment of
     every namespace, so the namespace scope selects products too. Its state
     is each product's, read where that product publishes it and merged on
     the page. */
  function isPlatform() {
    return Boolean(siteConfig.platform);
  }

  function platformProduct(namespaceOrId) {
    var name = String(namespaceOrId || "").split(".")[0];
    return (
      (siteConfig.projects || []).filter(function (project) {
        return project.name === name;
      })[0] || null
    );
  }

  /* The product declaring an entity of the platform site. */
  function productOf(entityId) {
    var namespace = nodeNamespace(entityId);
    return namespace ? platformProduct(namespace) : null;
  }

  var platformSources = null;

  function platformStateSources() {
    if (!platformSources) {
      platformSources = (siteConfig.projects || []).map(function (project) {
        return {
          name: project.name,
          title: project.title || project.name,
          href: project.href,
          url: project.state_url || null,
          state: null,
          error: project.state_url ? null : project.state_message || "no state source for this product",
          loading: false,
        };
      });
    }
    return platformSources;
  }

  var MERGED_STATE_LISTS = ["structure_deployments", "flow_deployments", "executions", "sla", "freshness", "next_runs"];

  /* One state out of the products' own: the lists joined, available when
     one product's is, collected when the oldest was, and a section that is
     not ok in one product is not ok on the platform. */
  function mergeLiveStates(sources) {
    var read = sources.filter(function (source) {
      return source.state;
    });
    if (!read.length) {
      return null;
    }
    var merged = {
      collected_at: null,
      environment: null,
      connection_profile: null,
      history_days: null,
      available: false,
      message: null,
      backend: null,
      deployment_section: null,
      execution_section: null,
      products: [],
    };
    MERGED_STATE_LISTS.forEach(function (key) {
      merged[key] = [];
    });
    function worse(current, next, product) {
      if (!next) {
        return current;
      }
      if (!current || (current.status === "ok" && next.status !== "ok")) {
        return {
          status: next.status,
          message: next.status === "ok" ? next.message : product + ": " + (next.message || next.status),
        };
      }
      return current;
    }
    read.forEach(function (source) {
      var state = source.state;
      var at = instant(state.collected_at);
      if (at !== null && (merged.collected_at === null || at < instant(merged.collected_at))) {
        merged.collected_at = state.collected_at;
      }
      merged.environment = merged.environment || state.environment || null;
      merged.connection_profile = merged.connection_profile || state.connection_profile || null;
      merged.history_days = Math.max(merged.history_days || 0, state.history_days || 0) || null;
      merged.available = merged.available || Boolean(state.available);
      if (!state.available && state.message) {
        merged.message = (merged.message ? merged.message + "; " : "") + source.name + ": " + state.message;
      }
      if (!merged.backend || (state.backend && state.backend.section && state.backend.section.status !== "ok")) {
        merged.backend = merged.backend && merged.backend.section && merged.backend.section.status !== "ok" ? merged.backend : state.backend;
      }
      merged.deployment_section = worse(merged.deployment_section, state.deployment_section, source.name);
      merged.execution_section = worse(merged.execution_section, state.execution_section, source.name);
      MERGED_STATE_LISTS.forEach(function (key) {
        merged[key] = merged[key].concat(state[key] || []);
      });
      merged.products.push(source.name);
    });
    return merged;
  }

  function loadPlatformStates() {
    var sources = platformStateSources();
    var pending = sources.filter(function (source) {
      return source.url;
    }).length;
    if (!pending) {
      liveStateError = "no product of this catalog publishes its state";
      return;
    }
    if (liveStateLoading) {
      return;
    }
    liveStateLoading = true;
    sources.forEach(function (source) {
      if (!source.url) {
        return;
      }
      source.loading = true;
      fetch(source.url, { cache: "no-store" })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("HTTP " + response.status);
          }
          return response.json();
        })
        .then(function (state) {
          source.state = state;
          source.error = null;
        })
        .catch(function (error) {
          source.error =
            "Its state could not be loaded (" + (error && error.message ? error.message : error) + ")";
        })
        .then(function () {
          source.loading = false;
          pending -= 1;
          if (pending > 0) {
            return;
          }
          liveStateLoading = false;
          var merged = mergeLiveStates(sources);
          if (merged) {
            liveState = merged;
            liveStateError = null;
          } else {
            liveStateError = "no product's state could be read";
          }
          onLiveState();
        });
    });
  }

  /* A platform served by `nld docs catalog serve` has one synchroniser for
     every product: any product's Admin endpoint speaks for them all. */
  function platformAdminBase() {
    var url = cockpitLib.syncStatusUrl ? cockpitLib.syncStatusUrl(platformStateSources()) : null;
    return url ? url.replace(/api\/admin\/sync$/, "") : null;
  }

  function productsCard() {
    var projects = siteConfig.projects || [];
    if (!projects.length) {
      return "";
    }
    var rows = projects.map(function (project) {
      var counted = scopedFor(project.name);
      return [
        '<button type="button" class="inline-button" data-scope-set="' +
          escapeHtml(project.name) +
          '">' +
          escapeHtml(project.title || project.name) +
          "</button>" +
          (project.title && project.title !== project.name
            ? ' <span class="muted">' + escapeHtml(project.name) + "</span>"
            : ""),
        '<span class="num">' + counted.structures + "</span>",
        '<span class="num">' + counted.flows + "</span>",
        chips(project.predecessors || []),
        '<a class="cross-project" href="' + escapeHtml(project.href) + '">Its own site</a>',
      ];
    });
    return card(
      "Products",
      '<p class="muted">Every product of the catalog, in the order they read each other. ' +
        "Pick one to see only its assets, here or in the product picker; the lineage and the runs cross from one product to the next.</p>" +
        table(["Product", "Structures", "Flows", "Reads from", ""], rows)
    );
  }

  function scopedFor(product) {
    function inProduct(item) {
      var namespace = String(item.namespace || "");
      return namespace === product || namespace.indexOf(product + ".") === 0;
    }
    return {
      structures: (snapshot.structures || []).filter(inProduct).length,
      flows: (snapshot.flows || []).filter(inProduct).length,
    };
  }

  function attachScopeButtons() {
    var buttons = document.querySelectorAll ? document.querySelectorAll("[data-scope-set]") : [];
    for (var index = 0; index < buttons.length; index += 1) {
      buttons[index].addEventListener("click", function (event) {
        setScope(event.currentTarget.getAttribute("data-scope-set"));
      });
    }
  }

  function renderScope() {
    var host = document.getElementById("scope-box");
    if (!host) {
      return;
    }
    host.className =
      "scope-box" + (scope ? " active" : "") + (host === openToolEl ? " floating" : "");
    var rail = document.querySelector('[data-rail="scope"]');
    if (rail) {
      rail.className = "rail-button" + (scope ? " active" : "");
      rail.setAttribute("data-label", scope ? "Namespace: " + namespaceLabel(scope) : "Namespace");
    }
    host.innerHTML =
      '<label class="scope-label" for="scope-input">Namespace</label>' +
      namespacePicker('id="scope-input" data-scope-input', scopeChoices(), scope, "All namespaces");
    attachNamespacePickers();
    var input = host.querySelector("[data-scope-input]");
    if (input) {
      input.addEventListener("change", function () {
        setScope(input.value);
        closeTool(false);
      });
    }
  }

  function attachScopeNotice() {
    var button = document.querySelector("[data-scope-clear]");
    if (button) {
      button.addEventListener("click", function () {
        setScope("");
      });
    }
  }

  /* Type-ahead namespace picker: an input whose live option list narrows on
     every keystroke; picking an option fills the input, and the input value
     is what filters. */
  function namespacePicker(attribute, namespaces, value, placeholder) {
    return (
      '<span class="ns-picker" data-ns-options="' +
      escapeHtml(JSON.stringify(namespaces)) +
      '"><input type="text" ' +
      attribute +
      ' data-ns-input placeholder="' +
      escapeHtml(placeholder || "Namespace…") +
      '" value="' +
      escapeHtml(value || "") +
      '" autocomplete="off" spellcheck="false" />' +
      '<button type="button" class="ns-clear" data-ns-clear title="Clear the namespace" aria-label="Clear the namespace">×</button>' +
      '<div class="ns-options" hidden></div></span>'
    );
  }

  function attachNamespacePickers() {
    var pickers = document.querySelectorAll(".ns-picker");
    for (var index = 0; index < pickers.length; index += 1) {
      (function (picker) {
        // The sidebar's picker outlives the pages: bind each picker once.
        if (picker.getAttribute("data-bound") === "1") {
          return;
        }
        picker.setAttribute("data-bound", "1");
        var input = picker.querySelector("[data-ns-input]");
        var list = picker.querySelector(".ns-options");
        var clear = picker.querySelector("[data-ns-clear]");
        var namespaces = [];
        try {
          namespaces = JSON.parse(picker.getAttribute("data-ns-options") || "[]");
        } catch (error) {
          namespaces = [];
        }
        var selection = -1;

        function notify() {
          input.dispatchEvent(new Event("input", { bubbles: true }));
          input.dispatchEvent(new Event("change", { bubbles: true }));
        }

        function close() {
          list.hidden = true;
          list.innerHTML = "";
          selection = -1;
        }

        function open() {
          var needle = input.value.trim().toLowerCase();
          var matches = namespaces.filter(function (namespace) {
            return !needle || namespaceLabel(namespace).toLowerCase().indexOf(needle) !== -1;
          });
          selection = -1;
          if (!matches.length) {
            list.innerHTML = '<div class="ns-option muted">No namespace matches</div>';
            list.hidden = false;
            return;
          }
          list.innerHTML = matches
            .slice(0, 40)
            .map(function (namespace) {
              return (
                '<div class="ns-option" data-ns-value="' +
                escapeHtml(namespace) +
                '">' +
                highlight(namespaceLabel(namespace), needle) +
                "</div>"
              );
            })
            .join("") + (matches.length > 40 ? '<div class="ns-option muted">' + (matches.length - 40) + " more…</div>" : "");
          list.hidden = false;
        }

        function pick(namespace) {
          input.value = namespace === "." ? "." : namespace;
          close();
          notify();
        }

        function move(delta) {
          var options = list.querySelectorAll("[data-ns-value]");
          if (!options.length) {
            return;
          }
          selection = (selection + delta + options.length) % options.length;
          for (var optionIndex = 0; optionIndex < options.length; optionIndex += 1) {
            options[optionIndex].className = optionIndex === selection ? "ns-option selected" : "ns-option";
          }
          options[selection].scrollIntoView({ block: "nearest" });
        }

        input.addEventListener("focus", open);
        input.addEventListener("input", open);
        input.addEventListener("keydown", function (event) {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            if (list.hidden) {
              open();
            }
            move(1);
          } else if (event.key === "ArrowUp") {
            event.preventDefault();
            move(-1);
          } else if (event.key === "Enter") {
            var options = list.querySelectorAll("[data-ns-value]");
            if (selection >= 0 && options[selection]) {
              event.preventDefault();
              pick(options[selection].getAttribute("data-ns-value"));
            } else {
              close();
            }
          } else if (event.key === "Escape") {
            close();
          }
        });
        list.addEventListener("mousedown", function (event) {
          var option = event.target.closest ? event.target.closest("[data-ns-value]") : null;
          if (option) {
            event.preventDefault();
            pick(option.getAttribute("data-ns-value"));
          }
        });
        clear.addEventListener("click", function () {
          input.value = "";
          close();
          notify();
          input.focus();
        });
        document.addEventListener("click", function (event) {
          if (!picker.contains(event.target)) {
            close();
          }
        });
      })(pickers[index]);
    }
  }

  /* One toolbar filters the tables named in targetIds: a text box matching
     name and description, a namespace type-ahead and an optional kind
     drop-down. */
  function filterToolbar(targetIds, options) {
    filterCounter += 1;
    var html =
      '<div class="filter-toolbar" data-filter-targets="' +
      escapeHtml(targetIds.join(" ")) +
      '">' +
      '<input type="search" data-filter-text placeholder="' +
      escapeHtml(options.placeholder || "Filter by name or description…") +
      '" autocomplete="off" />';
    if (options.namespaces && options.namespaces.length) {
      html += namespacePicker("data-filter-namespace", options.namespaces, "", "Namespace…");
    }
    if (options.kinds && options.kinds.length) {
      html +=
        '<select data-filter-kind aria-label="Kind"><option value="">All kinds</option>' +
        options.kinds
          .map(function (kind) {
            return '<option value="' + escapeHtml(kind) + '">' + escapeHtml(kind) + "</option>";
          })
          .join("") +
        "</select>";
    }
    html += '<span class="filter-count" data-filter-count></span>' + (options.extra || "") + "</div>";
    return html;
  }

  function attachFilters() {
    var toolbars = document.querySelectorAll(".filter-toolbar");
    for (var index = 0; index < toolbars.length; index += 1) {
      (function (toolbar) {
        var targets = (toolbar.getAttribute("data-filter-targets") || "")
          .split(" ")
          .map(function (id) {
            return document.getElementById(id);
          })
          .filter(Boolean);
        var textInput = toolbar.querySelector("[data-filter-text]");
        var namespaceInput = toolbar.querySelector("[data-filter-namespace]");
        var kindSelect = toolbar.querySelector("[data-filter-kind]");
        var countEl = toolbar.querySelector("[data-filter-count]");

        function apply() {
          var needle = textInput ? textInput.value.trim().toLowerCase() : "";
          var namespace = namespaceInput ? namespaceInput.value.trim() : "";
          var kind = kindSelect ? kindSelect.value : "";
          var shown = 0;
          var total = 0;
          targets.forEach(function (container) {
            var rows = container.querySelectorAll("tbody tr");
            for (var rowIndex = 0; rowIndex < rows.length; rowIndex += 1) {
              var row = rows[rowIndex];
              var rowNamespace = row.getAttribute("data-namespace") || "";
              var visible =
                (!needle || (row.getAttribute("data-search") || "").indexOf(needle) !== -1) &&
                namespaceMatches(rowNamespace, namespace) &&
                (!kind || row.getAttribute("data-kind") === kind);
              row.hidden = !visible;
              total += 1;
              if (visible) {
                shown += 1;
              }
            }
          });
          if (countEl) {
            countEl.textContent = shown === total ? total + " row(s)" : shown + " of " + total + " row(s)";
          }
        }

        if (textInput) {
          textInput.addEventListener("input", apply);
        }
        if (namespaceInput) {
          namespaceInput.addEventListener("input", apply);
        }
        if (kindSelect) {
          kindSelect.addEventListener("change", apply);
        }
        apply();
      })(toolbars[index]);
    }
  }

  function definitionList(pairs) {
    var visible = pairs.filter(function (pair) {
      return !isEmpty(pair[1]);
    });
    if (!visible.length) {
      return emptyBlock("Nothing declared.");
    }
    return (
      '<dl class="kv">' +
      visible
        .map(function (pair) {
          return "<dt>" + escapeHtml(pair[0]) + "</dt><dd>" + pair[1] + "</dd>";
        })
        .join("") +
      "</dl>"
    );
  }

  function sensitiveMarker(isSensitive) {
    return isSensitive ? ' <span class="sensitive-marker" title="sensitive: values are masked">\uD83D\uDD12</span>' : "";
  }

  function chips(values, className) {
    if (!values || !values.length) {
      return "";
    }
    return (
      '<div class="chips">' +
      values
        .map(function (value) {
          return (
            '<span class="badge ' +
            (className || "") +
            '">' +
            escapeHtml(value) +
            "</span>"
          );
        })
        .join("") +
      "</div>"
    );
  }

  /* A structure another project declares: on a catalog site, the project
     the catalog says owns it, whose own site holds its page. */
  var externalOwners = null;
  var externalIds = {};

  function externalOwner(nodeId) {
    if (externalOwners === null) {
      externalOwners = {};
      externalIds = {};
      ((snapshot.lineage || {}).nodes || []).forEach(function (node) {
        if (node.external && node.external_project) {
          externalOwners[node.node_id] = node.external_project;
          if (node.external_id) {
            externalIds[node.node_id] = node.external_id;
          }
        }
      });
      if (platformIndex) {
        Object.keys(platformIndex.structures || {}).forEach(function (id) {
          if (!structureById[id] && !externalOwners[id]) {
            externalOwners[id] = platformIndex.structures[id];
          }
        });
      }
    }
    return externalOwners[nodeId] || null;
  }

  function projectEntry(projectName) {
    return (
      (siteConfig.projects || []).filter(function (project) {
        return project.name === projectName;
      })[0] || null
    );
  }

  /* Where a structure's page is: here, in the project that owns it, or
     nowhere this site knows of. */
  function structureHref(structureId) {
    if (structureById[structureId]) {
      return "#/structure/" + encodeSegment(structureId);
    }
    var owner = projectEntry(externalOwner(structureId));
    return owner ? owner.href + "#/structure/" + encodeSegment(externalIds[structureId] || structureId) : null;
  }

  function structureLink(structureId) {
    if (!structureId) {
      return "—";
    }
    var href = structureHref(structureId);
    if (href) {
      var owner = structureById[structureId] ? null : projectEntry(externalOwner(structureId));
      return (
        '<a href="' +
        href +
        '"' +
        (owner ? ' class="cross-project" title="In ' + escapeHtml(owner.title || owner.name) + '"' : "") +
        ">" +
        displayId(structureId) +
        "</a>"
      );
    }
    return '<span class="muted">' + displayId(structureId) + "</span>";
  }

  function flowLink(flowId) {
    if (!flowId) {
      return "—";
    }
    if (flowById[flowId]) {
      return (
        '<a href="#/flow/' + encodeSegment(flowId) + '">' + displayId(flowId) + "</a>"
      );
    }
    return '<span class="muted">' + displayId(flowId) + "</span>";
  }

  function entityLinkByName(entityType, name) {
    var candidates = (entitiesByType[entityType] || []).filter(function (entity) {
      return entity.name === name;
    });
    if (!candidates.length) {
      return "<code class='inline'>" + escapeHtml(name) + "</code>";
    }
    return (
      '<a href="#/entity/' +
      encodeSegment(entityType) +
      "/" +
      encodeSegment(candidates[0].node_id) +
      '">' +
      escapeHtml(name) +
      "</a>"
    );
  }

  function namespaceLink(namespace) {
    return (
      '<a href="#/namespace/' +
      encodeSegment(namespace) +
      '">' +
      escapeHtml(namespaceLabel(namespace)) +
      "</a>"
    );
  }

  function documentationBlocks(blocks) {
    if (!blocks || !blocks.length) {
      return "";
    }
    return blocks
      .map(function (block) {
        return card(
          block.title || "Documentation",
          renderMarkdown(block.content) +
            (block.source_path
              ? '<p class="muted" style="margin-bottom:0">' +
                escapeHtml(block.source_path) +
                "</p>"
              : "")
        );
      })
      .join("");
  }

  function jsonBlock(value) {
    return "<pre>" + escapeHtml(JSON.stringify(value, null, 2)) + "</pre>";
  }

  function jsonToggle(value) {
    return "<details><summary>Show JSON</summary>" + jsonBlock(value) + "</details>";
  }

  function isScalar(value) {
    return value === null || value === undefined || typeof value !== "object";
  }

  function isScalarArray(value) {
    return Array.isArray(value) && value.every(isScalar);
  }

  function isRecordArray(value) {
    return (
      Array.isArray(value) &&
      value.length > 0 &&
      value.every(function (item) {
        return item !== null && typeof item === "object" && !Array.isArray(item);
      })
    );
  }

  function formatScalar(value) {
    if (value === null || value === undefined) {
      return "";
    }
    if (typeof value === "boolean") {
      return value ? "yes" : "no";
    }
    return escapeHtml(value);
  }

  function recordsTable(records) {
    if (!records || !records.length) {
      return "";
    }
    var columns = [];
    records.forEach(function (record) {
      Object.keys(record).forEach(function (key) {
        if (columns.indexOf(key) === -1) {
          columns.push(key);
        }
      });
    });
    return table(
      columns,
      records.map(function (record) {
        return columns.map(function (column) {
          return nestedValue(record[column], 1);
        });
      })
    );
  }

  function nestedValue(value, depth) {
    if (isScalar(value)) {
      return formatScalar(value);
    }
    if (isScalarArray(value)) {
      return chips(
        value.map(function (item) {
          return item === null || item === undefined ? "null" : String(item);
        })
      );
    }
    if (depth > 4) {
      return jsonBlock(value);
    }
    if (isRecordArray(value)) {
      return recordsTable(value);
    }
    if (Array.isArray(value)) {
      return jsonBlock(value);
    }
    var keys = Object.keys(value);
    if (!keys.length) {
      return "";
    }
    return (
      '<dl class="kv nested">' +
      keys
        .map(function (key) {
          var item = value[key];
          return (
            "<dt>" +
            escapeHtml(key) +
            "</dt><dd>" +
            (item === null || item === undefined ? '<span class="muted">—</span>' : nestedValue(item, depth + 1)) +
            "</dd>"
          );
        })
        .join("") +
      "</dl>"
    );
  }

  function objectCard(title, value) {
    if (isEmpty(value)) {
      return "";
    }
    var body = Array.isArray(value)
      ? isRecordArray(value)
        ? recordsTable(value)
        : nestedValue(value, 0)
      : definitionList(
          Object.keys(value).map(function (key) {
            return [key, nestedValue(value[key], 1)];
          })
        );
    return card(title, body);
  }

  var SQL_KEYWORDS =
    "select from where and or not in is null as on join left right inner outer full cross " +
    "group by order having limit offset union all distinct case when then else end insert " +
    "into values update set delete merge using create table view replace with recursive " +
    "exists between like ilike cast coalesce nullif over partition window rows range " +
    "asc desc true false interval date timestamp qualify except intersect temp temporary " +
    "if drop alter add column primary key unique index truncate returning lateral unnest " +
    "array struct pivot unpivot any some fetch first next only top";
  var sqlKeywordSet = {};
  SQL_KEYWORDS.split(" ").forEach(function (word) {
    sqlKeywordSet[word] = true;
  });

  function highlightSql(sql) {
    var pattern = /(--[^\n]*|\/\*[\s\S]*?\*\/)|('(?:[^'\\]|\\.|'')*')|("(?:[^"\\]|\\.)*"|`[^`]*`)|(\b\d+(?:\.\d+)?\b)|(\{\{[\s\S]*?\}\}|\{%[\s\S]*?%\})|([A-Za-z_][A-Za-z0-9_]*)/g;
    var out = "";
    var last = 0;
    var match;
    while ((match = pattern.exec(sql)) !== null) {
      out += escapeHtml(sql.slice(last, match.index));
      var token = match[0];
      var cls = null;
      if (match[1]) {
        cls = "sql-comment";
      } else if (match[2]) {
        cls = "sql-string";
      } else if (match[3]) {
        cls = "sql-identifier";
      } else if (match[4]) {
        cls = "sql-number";
      } else if (match[5]) {
        cls = "sql-template";
      } else if (match[6] && sqlKeywordSet[token.toLowerCase()]) {
        cls = "sql-keyword";
      }
      out += cls ? '<span class="' + cls + '">' + escapeHtml(token) + "</span>" : escapeHtml(token);
      last = match.index + token.length;
    }
    out += escapeHtml(sql.slice(last));
    return '<pre class="sql">' + out + "</pre>";
  }

  function sqlCard(flow) {
    var badge = flow.sql_auto_rendered
      ? ' <span class="badge accent" title="No .sql file next to the flow: the query is rendered from target_from_sources_mapping at run time.">auto-rendered</span>'
      : "";
    var origin = flow.sql_path
      ? '<p class="muted">' + escapeHtml(flow.sql_path) + "</p>"
      : flow.sql_auto_rendered
        ? '<p class="muted">Rendered from the flow metadata; no <code class="inline">' +
          escapeHtml(flow.name + ".sql") +
          "</code> file exists next to the definition.</p>"
        : "";
    var body = "";
    if (flow.sql_rendering_error) {
      body += '<div class="empty error-text">' + escapeHtml(flow.sql_rendering_error) + "</div>";
    }
    if (flow.sql_text) {
      body += highlightSql(flow.sql_text);
    }
    var config = flow.sql || {};
    var configPairs = [
      ["Transformation", formatScalar(config.transformation)],
      ["Rendering", config.no_rendering ? "disabled (no_rendering)" : ""],
      ["Parameters", nestedValue(config.parameters, 1)],
      ["Pre-hooks", hookBlocks(config.pre_hook)],
      ["Post-hooks", hookBlocks(config.post_hook)],
    ].filter(function (pair) {
      return !isEmpty(pair[1]);
    });
    if (configPairs.length) {
      body += "<h3>SQL configuration</h3>" + definitionList(configPairs);
    }
    if (!body) {
      return "";
    }
    return cardWithBadge("SQL", badge, origin + body);
  }

  /* ---------------------------------------------------------------- pages */

  function pageOverview() {
    var project = snapshot.project || {};
    var counts = snapshot.counts || {};
    var coverage = snapshot.documentation_coverage || { documented: 0, total: 0 };
    var coveragePercent =
      coverage.total > 0
        ? Math.round((coverage.documented / coverage.total) * 100)
        : 0;

    var tiles = [
      ["#/structures", scope ? scoped(snapshot.structures).length : counts.structure || 0, "Structures"],
      ["#/flows", scope ? scoped(snapshot.flows).length : counts.flows || 0, "Flows"],
      ["#/namespaces", scoped(snapshot.namespaces).length, "Namespaces"],
      ["#/lineage", scoped(snapshot.lineage && snapshot.lineage.nodes).length, "Lineage nodes"],
      ["#/coverage", coveragePercent + "%", "Documented"],
    ]
      .map(function (tile) {
        return (
          '<a class="tile" href="' +
          tile[0] +
          '"><div class="value">' +
          escapeHtml(tile[1]) +
          '</div><div class="label">' +
          escapeHtml(tile[2]) +
          "</div></a>"
        );
      })
      .join("");

    var connectionRows = (project.connections || []).map(function (connection) {
      return [
        "<code class='inline'>" + escapeHtml(connection.name) + "</code>",
        connection.connector_type
          ? escapeHtml(connection.connector_type)
          : '<span class="muted" title="Not resolved by the local connection configuration">unresolved</span>',
        collapsedList(
          (connection.referenced_by || []).map(function (reference) {
            var flowMatch = /^flow (.+)$/.exec(reference);
            return flowMatch ? "flow " + flowLink(flowMatch[1]) : escapeHtml(reference);
          }),
          4
        ),
      ];
    });
    var brokenIssues = (snapshot.issues || []).filter(function (issue) {
      return issue.kind === "broken_reference";
    });

    var propertyRows = Object.keys(project.properties || {})
      .sort()
      .map(function (key) {
        return [escapeHtml(key), escapeHtml(project.properties[key])];
      });

    return (
      "<h1>" +
      escapeHtml(projectTitle()) +
      "</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(
        (project.display_name && project.display_name !== project.name ? project.name + " · " : "") +
          "Version " +
          (project.version || "—") +
          " · generated " +
          formatDate(snapshot.meta && snapshot.meta.generated_at)
      ) +
      "</p>" +
      (liveState ? cockpitLib.renderSummary(scopedLiveState()) : "") +
      '<div class="tile-row">' +
      tiles +
      "</div>" +
      (isPlatform() ? productsCard() : "") +
      documentationBlocks(project.documentation) +
      (isPlatform() ? "" : card(
        "Project",
        definitionList([
          ["Name", escapeHtml(project.name)],
          ["Display name", escapeHtml(project.display_name)],
          ["Version", escapeHtml(project.version)],
          ["Entity path", "<code class='inline'>" + escapeHtml(project.entity_path) + "</code>"],
          ["Default environment", escapeHtml(project.default_environment)],
          ["Environments", chips(project.environments)],
          [
            "Metadata backend",
            project.metadata_backend_connector
              ? "<code class='inline'>" +
                escapeHtml(project.metadata_backend_connector) +
                "</code>"
              : "",
          ],
          ["Snapshot schema", escapeHtml(snapshot.schema_version)],
          [
            "Generator",
            escapeHtml(snapshot.meta && snapshot.meta.generator_version ? "nld-core " + snapshot.meta.generator_version : ""),
          ],
        ])
      )) +
      (isPlatform() ? "" : card("Connections", table(["Name", "Type", "Referenced by"], connectionRows))) +
      (propertyRows.length ? card("Properties", table(["Key", "Value"], propertyRows)) : "") +
      card(
        "Documentation coverage",
        "<p>" +
          escapeHtml(
            coverage.documented +
              " of " +
              coverage.total +
              " documentable assets carry a markdown block (" +
              coveragePercent +
              "%)."
          ) +
          ' <a href="#/coverage">See what is missing</a>.</p>'
      ) +
      (brokenIssues.length
        ? cardWithBadge(
            "Broken references",
            '<span class="badge error">' + brokenIssues.length + "</span>",
            issuesTable(brokenIssues)
          )
        : "")
    );
  }

  function collapsedList(items, visibleCount) {
    if (items.length <= visibleCount + 1) {
      return items.join("<br />");
    }
    return (
      items.slice(0, visibleCount).join("<br />") +
      "<details><summary>" +
      (items.length - visibleCount) +
      " more</summary>" +
      items.slice(visibleCount).join("<br />") +
      "</details>"
    );
  }

  function assetLink(assetId) {
    var separator = assetId.indexOf(":");
    var kind = separator === -1 ? "" : assetId.slice(0, separator);
    var identifier = separator === -1 ? assetId : assetId.slice(separator + 1);
    if (kind === "structure") {
      return structureLink(identifier);
    }
    if (kind === "flow") {
      return flowLink(identifier);
    }
    if (kind && entitiesByType[kind]) {
      return (
        '<a href="#/entity/' + encodeSegment(kind) + "/" + encodeSegment(identifier) + '">' +
        displayId(identifier) +
        "</a>"
      );
    }
    return "<code class='inline'>" + escapeHtml(assetId) + "</code>";
  }

  function assetKind(assetId) {
    var separator = assetId.indexOf(":");
    return separator === -1 ? "asset" : assetId.slice(0, separator);
  }

  // A broken reference fails `nld docs check`; a scheduling finding warns.
  var ISSUE_BADGES = { broken_reference: "error", scheduling: "warn" };

  function issuesTable(issues) {
    return table(
      ["Kind", "Asset", "Detail"],
      issues.map(function (issue) {
        return [
          '<span class="badge ' + (ISSUE_BADGES[issue.kind] || "") + '">' +
            escapeHtml(issue.kind.replace(/_/g, " ")) +
            "</span>",
          assetLink(issue.asset),
          escapeHtml(issue.message),
        ];
      })
    );
  }

  function pageCoverage() {
    var coverage = snapshot.documentation_coverage || { documented: 0, total: 0, missing: [] };
    var coveragePercent =
      coverage.total > 0 ? Math.round((coverage.documented / coverage.total) * 100) : 0;
    var missing = coverage.missing || [];
    var issues = snapshot.issues || [];
    return (
      "<h1>Documentation coverage</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(
        coverage.documented +
          " of " +
          coverage.total +
          " documentable asset(s) documented (" +
          coveragePercent +
          "%). A structure counts as documented with a description or a markdown sidecar; a flow needs a sidecar."
      ) +
      "</p>" +
      filterToolbar(["coverage-table"], {
        placeholder: "Filter undocumented assets…",
        namespaces: namespaceOptions(
          missing.map(function (assetId) {
            return splitId(assetId.slice(assetId.indexOf(":") + 1)).namespace;
          })
        ),
        kinds: namespaceOptions(missing.map(assetKind)).filter(function (kind) {
          return kind !== ".";
        }),
      }) +
      card(
        "Undocumented assets (" + missing.length + ")",
        '<div id="coverage-table">' +
          (missing.length
            ? tableWithMeta(
                ["Kind", "Asset"],
                missing.map(function (assetId) {
                  var identifier = assetId.slice(assetId.indexOf(":") + 1);
                  return {
                    name: splitId(identifier).name,
                    namespace: splitId(identifier).namespace,
                    kind: assetKind(assetId),
                    search: identifier,
                    cells: [escapeHtml(assetKind(assetId)), assetLink(assetId)],
                  };
                })
              )
            : emptyBlock("Every documentable asset is documented.")) +
          "</div>"
      ) +
      card(
        "Repository issues (" + issues.length + ")",
        issues.length
          ? issuesTable(issues) +
              '<p class="muted" style="margin-bottom:0">Broken references make <code class="inline">nld docs check</code> fail; scheduling findings are warnings and unused templates are informational.</p>'
          : emptyBlock("No broken reference, no scheduling finding and no unused template.")
      )
    );
  }

  function pageStructures() {
    var structures = scoped(snapshot.structures);
    var rows = structures.map(function (structure) {
      var description = structure.short_description || structure.description || "";
      return {
        name: structure.name,
        namespace: structure.namespace,
        search: [structure.node_id, description, (structure.tags || []).join(" ")].join(" "),
        cells: [
          '<a href="#/structure/' +
            encodeSegment(structure.node_id) +
            '">' +
            displayId(structure.node_id) +
            "</a>",
          namespaceLink(structure.namespace),
          escapeHtml(structure.structure_type),
          String((structure.fields || []).length),
          escapeHtml((structure.primary_key_fields || []).join(", ") || "—"),
          chips(structure.tags),
          escapeHtml(description),
        ],
      };
    });
    return (
      "<h1>Structures</h1>" +
      '<p class="page-subtitle">' +
      structures.length +
      " structure(s) declared in this project.</p>" +
      filterToolbar(["structure-table"], {
        placeholder: "Filter structures by name, tag or description…",
        namespaces: namespaceOptions(
          structures.map(function (structure) {
            return structure.namespace;
          })
        ),
      }) +
      card(
        null,
        '<div id="structure-table">' +
          tableWithMeta(
            ["Name", "Namespace", "Type", "Fields", "Primary key", "Tags", "Description"],
            rows
          ) +
          "</div>"
      )
    );
  }

  function fieldOrigin(field) {
    if (field.declared === false) {
      return field.from_structure_template
        ? '<span class="badge">structure template</span> ' +
            entityLinkByName("structure_template", field.from_structure_template)
        : '<span class="badge">template</span>';
    }
    return '<span class="muted">declared</span>';
  }

  function fieldRows(fields, depth) {
    var rows = [];
    (fields || []).forEach(function (field) {
      var indent = depth > 0 ? ' class="nested-field"' : "";
      var description = field.description || field.short_description || "";
      rows.push({
        name: field.name,
        namespace: null,
        search: [field.data_type, description, (field.characterisations || []).join(" "), field.from_template || ""].join(" "),
        cells: {
          field:
            "<span" +
            indent +
            ' id="field-' +
            escapeHtml(field.name) +
            '">' +
            escapeHtml(field.name) +
            "</span>" +
            sensitiveMarker((field.characterisations || []).indexOf("sensitive") >= 0),
          type: escapeHtml(
            field.data_type +
              (field.length ? "(" + field.length + (field.precision ? "," + field.precision : "") + ")" : "")
          ),
          characterisations: chips(field.characterisations, "accent"),
          template: field.from_template ? entityLinkByName("field_template", field.from_template) : "",
          origin: depth > 0 ? "" : fieldOrigin(field),
          default: escapeHtml(
            field.default_value === null || field.default_value === undefined ? "" : field.default_value
          ),
          description: escapeHtml(description),
          short_description: escapeHtml(field.short_description || ""),
        },
      });
      rows = rows.concat(fieldRows(field.fields, depth + 1));
    });
    return rows;
  }

  function pageStructure(structureId) {
    var structure = structureById[structureId];
    if (!structure) {
      return notFound("structure", structureId);
    }

    var characterisationRows = sortCharacterisations(structure.characterisations || []).map(function (item) {
      return [
        escapeHtml(item.characterisation),
        escapeHtml(item.name || ""),
        escapeHtml((item.linked_fields || []).join(", ")),
      ];
    });

    var linkRows = (structure.model_links || []).map(function (link) {
      return [
        escapeHtml(link.link || ""),
        structureLink(link.left_structure),
        structureLink(link.right_structure),
        escapeHtml(link.cardinality || ""),
        escapeHtml(
          (link.left_to_right_mappings || [])
            .map(function (mapping) {
              return mapping.left + " → " + mapping.right;
            })
            .join(", ")
        ),
      ];
    });

    return (
      '<div class="breadcrumb"><a href="#/structures">Structures</a> / ' +
      namespaceLink(structure.namespace) +
      "</div>" +
      "<h1>" +
      displayId(structure.node_id) +
      "</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(structure.description || structure.short_description || "No description.") +
      "</p>" +
      documentationBlocks(structure.documentation) +
      card(
        "Definition",
        definitionList([
          ["Identifier", "<code class='inline'>" + escapeHtml(structure.node_id) + "</code>"],
          ["Namespace", namespaceLink(structure.namespace)],
          ["Type", escapeHtml(structure.structure_type)],
          ["Connector type", escapeHtml(structure.connector_type)],
          [
            "Table",
            structure.database_name && structure.schema_name
              ? "<code class='inline'>" +
                escapeHtml(structure.database_name + "." + structure.schema_name + "." + structure.name) +
                "</code>"
              : "",
          ],
          ["Short name", escapeHtml(structure.short_name)],
          [
            "Short description",
            structure.short_description && structure.short_description !== structure.description
              ? escapeHtml(structure.short_description)
              : "",
          ],
          ["Primary key", escapeHtml((structure.primary_key_fields || []).join(", "))],
          ["Tags", chips(structure.tags)],
          ["Templates", chips(structure.templates, "accent")],
        ])
      ) +
      card(
        "Governance",
        definitionList([
          ["Data owners", ownerList(structure.data_owners)],
          ["Technical owners", ownerList(structure.technical_owners)],
          ["Properties", keyValueChips(structure.properties)],
          ["Business metadata", keyValueChips(structure.business_metadata)],
        ])
      ) +
      (characterisationRows.length
        ? card(
            "Structure characterisations",
            table(["Characterisation", "Name", "Fields"], characterisationRows)
          )
        : "") +
      fieldsCard(structure) +
      linkedFlowsCard(structure) +
      auditCardFor(structure) +
      (linkRows.length || modelOf(structure.node_id)
        ? cardWithAction(
            "Model links",
            modelOf(structure.node_id)
              ? '<a class="action-button" href="' + modelHref(structure.node_id) + '">Show Model</a>'
              : "",
            linkRows.length
              ? table(["Link", "Left", "Right", "Cardinality", "Mappings"], linkRows)
              : '<p class="muted">Linked by the model files of other structures.</p>'
          )
        : "") +
      deploymentCard(structure) +
      sourceCard(structure)
    );
  }

  /* ------------------------------------------------------- structure pages */

  /* The pages under a structure (its model, its audit) open from the
     structure page and lead back to it. */
  function structureSubHeader(structureId, section, subtitle) {
    var structure = structureById[structureId];
    return (
      '<div class="breadcrumb"><a href="#/structures">Structures</a> / ' +
      namespaceLink(structure ? structure.namespace : nodeNamespace(structureId)) +
      " / " +
      structureLink(structureId) +
      " / " +
      escapeHtml(section) +
      "</div>" +
      "<h1>" +
      displayId(structureId) +
      ' <span class="page-section">' +
      escapeHtml(section) +
      "</span></h1>" +
      '<p class="page-subtitle">' +
      subtitle +
      "</p>"
    );
  }

  function compareText(left, right) {
    return left < right ? -1 : left > right ? 1 : 0;
  }

  /* An attribute name as a reader says it: allowed_attributes reads
     "Allowed attributes"; the name itself stays in the tooltip. */
  function humanise(key) {
    var text = String(key).replace(/_+$/, "").replace(/_/g, " ").trim();
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : String(key);
  }

  /* Every attribute of an entity, its defaults included: what its YAML
     says, and what it leaves to nld-core. */
  function attributeValue(value) {
    if (value === null || value === undefined) {
      return '<span class="muted">not set</span>';
    }
    if (typeof value === "boolean") {
      return value ? "yes" : "no";
    }
    if (Array.isArray(value) && !value.length) {
      return '<span class="muted">none</span>';
    }
    if (typeof value === "object" && !Array.isArray(value) && !Object.keys(value).length) {
      return '<span class="muted">none</span>';
    }
    return nestedValue(value, 1);
  }

  function attributesList(payload, skip) {
    var keys = Object.keys(payload || {}).filter(function (key) {
      return (skip || []).indexOf(key) === -1;
    });
    if (!keys.length) {
      return "";
    }
    return (
      '<dl class="kv">' +
      keys
        .map(function (key) {
          return (
            '<dt title="' +
            escapeHtml(key) +
            '">' +
            escapeHtml(humanise(key)) +
            "</dt><dd>" +
            attributeValue(payload[key]) +
            "</dd>"
          );
        })
        .join("") +
      "</dl>"
    );
  }

  // Attributes a page already shows elsewhere, by entity type.
  var ATTRIBUTES_SHOWN_ELSEWHERE = {
    business_dictionary: ["terms"],
  };

  function entityAttributes(entity) {
    var skip = ["name"].concat(ATTRIBUTES_SHOWN_ELSEWHERE[entity.entity_type] || []);
    if (entity.description) {
      skip.push("description");
    }
    return attributesList(entity.payload, skip);
  }

  /* ----------------------------------------------------- structure models */

  /* A structure model file declares the links of a structure. Followed from
     link to link, the structures they join form a model, and a reader asks
     for that model, not for the files one by one. A model declares no name:
     it is called after its most linked structure (the first by name on a
     tie), and its page is centred on the structure it is opened from. */
  var modelIndexCache = null;
  var MODEL_NODE_WIDTH = 260;
  var MODEL_NODE_MIN_WIDTH = 150;
  var MODEL_COLUMN_GAP = 150;
  var MODEL_ROW_GAP = 26;
  var MODEL_HEADER = 34;
  var MODEL_HEADER_WITH_NAMESPACE = 50;
  var MODEL_FIELD_ROW = 18;
  var MODEL_LABEL_HEIGHT = 20;
  var MODEL_ALL_HOPS_LIMIT = 20;
  // Below this scale the names in a model are no longer legible: the frame
  // scrolls sideways instead.
  var MODEL_MIN_SCALE = 0.85;
  var CARDINALITY_SIGNS = { one: "1", many: "N", zero: "0" };

  function modelMapping(mapping) {
    return typeof mapping === "string" ? { left: mapping, right: mapping } : mapping || {};
  }

  function modelIndex() {
    if (modelIndexCache) {
      return modelIndexCache;
    }
    var adjacency = {};
    var links = [];
    (entitiesByType.structure_model || []).forEach(function (entity) {
      var declared = (entity.payload && entity.payload.links) || {};
      Object.keys(declared).forEach(function (key) {
        var link = declared[key] || {};
        if (!link.left_structure || !link.right_structure) {
          return;
        }
        links.push({
          name: link.name || key,
          left: link.left_structure,
          right: link.right_structure,
          cardinality: link.cardinality || "",
          mappings: (link.left_to_right_mappings || []).map(modelMapping),
          condition: link.condition || null,
          attributes: link.attributes || null,
          entity: entity,
        });
        (adjacency[link.left_structure] = adjacency[link.left_structure] || {})[link.right_structure] = true;
        (adjacency[link.right_structure] = adjacency[link.right_structure] || {})[link.left_structure] = true;
      });
    });
    var groupOf = {};
    var groups = [];
    Object.keys(adjacency)
      .sort(compareText)
      .forEach(function (start) {
        if (groupOf[start] !== undefined) {
          return;
        }
        var number = groups.length;
        var members = [];
        var stack = [start];
        groupOf[start] = number;
        while (stack.length) {
          var current = stack.pop();
          members.push(current);
          Object.keys(adjacency[current]).forEach(function (next) {
            if (groupOf[next] === undefined) {
              groupOf[next] = number;
              stack.push(next);
            }
          });
        }
        members.sort(compareText);
        groups.push({ members: members, links: [], entities: [] });
      });
    links.forEach(function (link) {
      var group = groups[groupOf[link.left]];
      group.links.push(link);
      if (group.entities.indexOf(link.entity) === -1) {
        group.entities.push(link.entity);
      }
    });
    groups.forEach(function (group) {
      group.hub = group.members.slice().sort(function (left, right) {
        return (
          Object.keys(adjacency[right]).length - Object.keys(adjacency[left]).length ||
          compareText(left, right)
        );
      })[0];
      var namespaces = {};
      group.members.forEach(function (member) {
        namespaces[nodeNamespace(member)] = true;
      });
      group.namespaces = Object.keys(namespaces).sort(compareText);
    });
    modelIndexCache = { adjacency: adjacency, groups: groups, groupOf: groupOf };
    return modelIndexCache;
  }

  function modelOf(structureId) {
    var index = modelIndex();
    var number = index.groupOf[structureId];
    return number === undefined ? null : index.groups[number];
  }

  function modelName(group) {
    var cut = group.hub.lastIndexOf(".");
    return cut > 0 ? group.hub.slice(cut + 1) : group.hub;
  }

  function modelHref(structureId, hops) {
    return (
      "#/structure/" +
      encodeSegment(structureId) +
      "/model" +
      (hops === undefined || hops === null ? "" : "/" + encodeSegment(String(hops)))
    );
  }

  /* "N:1" for many_to_one, read from the first structure to the second;
     the declared words stay in the tooltip and the table. */
  function cardinalitySign(cardinality, reversed) {
    var sides = String(cardinality || "").split("_to_");
    if (sides.length !== 2) {
      return String(cardinality || "?");
    }
    var signs = sides.map(function (side) {
      return CARDINALITY_SIGNS[side] || side;
    });
    if (reversed) {
      signs.reverse();
    }
    return signs.join(":");
  }

  // Whether `from` points at one `to` at most: `to` is what `from` refers to.
  function refersTo(links, from, to) {
    return links.some(function (link) {
      var sides = String(link.cardinality).split("_to_");
      if (link.left === from && link.right === to) {
        return sides[1] === "one" || sides[1] === "zero";
      }
      if (link.left === to && link.right === from) {
        return sides[0] === "one" || sides[0] === "zero";
      }
      return false;
    });
  }

  function modelFields(structureId, links) {
    var fields = [];
    links.forEach(function (link) {
      link.mappings.forEach(function (mapping) {
        if (link.left === structureId && mapping.left && fields.indexOf(mapping.left) === -1) {
          fields.push(mapping.left);
        }
        if (link.right === structureId && mapping.right && fields.indexOf(mapping.right) === -1) {
          fields.push(mapping.right);
        }
      });
    });
    return fields.sort(compareText);
  }

  function modelDistances(centre) {
    var adjacency = modelIndex().adjacency;
    var distance = {};
    var parent = {};
    distance[centre] = 0;
    var queue = [centre];
    while (queue.length) {
      var current = queue.shift();
      Object.keys(adjacency[current] || {})
        .sort(compareText)
        .forEach(function (next) {
          if (distance[next] === undefined) {
            distance[next] = distance[current] + 1;
            parent[next] = current;
            queue.push(next);
          }
        });
    }
    return { distance: distance, parent: parent };
  }

  /* What every structure of a drawing shares is said once, above it: the
     start of their names, cut after an underscore, and their namespace. */
  function modelCommonPrefix(ids) {
    var names = ids.map(displayName);
    if (names.length < 2) {
      return "";
    }
    var common = names.reduce(function (prefix, name) {
      var length = 0;
      while (length < prefix.length && length < name.length && prefix.charAt(length) === name.charAt(length)) {
        length += 1;
      }
      return prefix.slice(0, length);
    });
    var cut = common.lastIndexOf("_");
    var prefix = cut > 0 ? common.slice(0, cut + 1) : "";
    var keepsEveryName = names.every(function (name) {
      return name.length > prefix.length;
    });
    return prefix.length >= 4 && keepsEveryName ? prefix : "";
  }

  /* What every structure of a model shares, said once on its page: computed
     over the whole model, so the diagram, its links and its title agree
     whatever part of the model is drawn. */
  function modelCommon(group) {
    var namespaces = {};
    group.members.forEach(function (id) {
      namespaces[nodeNamespace(id)] = true;
    });
    var names = Object.keys(namespaces);
    return {
      prefix: modelCommonPrefix(group.members),
      namespace: names.length === 1 ? names[0] : null,
    };
  }

  function modelShortName(name, common) {
    return common.prefix && name.indexOf(common.prefix) === 0 ? name.slice(common.prefix.length) : name;
  }

  function modelStructureLink(structureId, common) {
    var label =
      (common.namespace ? "" : '<span class="ns-tag">[' + escapeHtml(nodeNamespace(structureId)) + "]</span> ") +
      escapeHtml(modelShortName(displayName(structureId), common));
    var href = structureHref(structureId);
    return href
      ? '<a href="' + href + '" title="' + escapeHtml(structureId) + '">' + label + "</a>"
      : '<span class="muted" title="' + escapeHtml(structureId) + '">' + label + "</span>";
  }

  // Places a column's structures near the height they are wanted at, in that
  // order, without overlap, the column as a whole where it is wanted.
  function placeModelColumn(ids, nodes, wantedOf) {
    ids.forEach(function (id) {
      nodes[id].wanted = wantedOf(id);
    });
    ids.sort(function (a, b) {
      return nodes[a].wanted - nodes[b].wanted || compareText(a, b);
    });
    var cursor = -Infinity;
    var drift = 0;
    ids.forEach(function (id) {
      var node = nodes[id];
      var top = Math.max(node.wanted - node.height / 2, cursor);
      node.y = top + node.height / 2;
      cursor = top + node.height + MODEL_ROW_GAP;
      drift += node.y - node.wanted;
    });
    drift = drift / ids.length;
    ids.forEach(function (id) {
      nodes[id].y -= drift;
    });
  }

  /* The centre in the middle; what it refers to on its right, what refers to
     it on its left, one column per hop. A structure lists the fields its
     links join, each line going from a field to the field it is joined to;
     a structure sits level with the fields that point at it, and a list of
     fields is ordered by the height of what they point at, so lines cross
     as little as they can. */
  function modelLayout(group, centre, hops) {
    var adjacency = modelIndex().adjacency;
    var reach = modelDistances(centre);
    var distance = reach.distance;
    var visible = group.members.filter(function (id) {
      return distance[id] !== undefined && distance[id] <= hops;
    });
    var shown = {};
    visible.forEach(function (id) {
      shown[id] = true;
    });
    var links = group.links.filter(function (link) {
      return shown[link.left] && shown[link.right];
    });

    var side = {};
    side[centre] = 0;
    var right = [];
    var left = [];
    visible.forEach(function (id) {
      if (distance[id] === 1) {
        (refersTo(links, centre, id) ? right : left).push(id);
      }
    });
    while (right.length > left.length + 2) {
      left.push(right.pop());
    }
    while (left.length > right.length + 2) {
      right.push(left.pop());
    }
    right.forEach(function (id) {
      side[id] = 1;
    });
    left.forEach(function (id) {
      side[id] = -1;
    });
    visible
      .slice()
      .sort(function (a, b) {
        return distance[a] - distance[b] || compareText(a, b);
      })
      .forEach(function (id) {
        if (side[id] === undefined) {
          side[id] = side[reach.parent[id]] || 1;
        }
      });

    var common = modelCommon(group);
    var prefix = common.prefix;
    var namespace = common.namespace;
    var header = namespace === null ? MODEL_HEADER_WITH_NAMESPACE : MODEL_HEADER;

    // Which structures each field of a structure is joined to.
    var partners = {};
    links.forEach(function (link) {
      link.mappings.forEach(function (mapping) {
        [
          [link.left, mapping.left, link.right],
          [link.right, mapping.right, link.left],
        ].forEach(function (end) {
          var fields = (partners[end[0]] = partners[end[0]] || {});
          (fields[end[1]] = fields[end[1]] || []).push(end[2]);
        });
      });
    });

    var nodes = {};
    var columns = {};
    var widest = 0;
    visible.forEach(function (id) {
      var fields = modelFields(id, links);
      var label = displayName(id).slice(prefix.length);
      widest = Math.max(
        widest,
        label.length * 7.6,
        fields.reduce(function (most, field) {
          return Math.max(most, field.length * 7);
        }, 0)
      );
      var column = side[id] * distance[id];
      nodes[id] = {
        id: id,
        column: column,
        label: label,
        fields: fields,
        header: header,
        height: header + (fields.length ? fields.length * MODEL_FIELD_ROW + 8 : 0),
      };
      (columns[column] = columns[column] || []).push(id);
    });
    var width = Math.max(MODEL_NODE_MIN_WIDTH, Math.min(MODEL_NODE_WIDTH, Math.ceil(widest + 28)));
    var order = Object.keys(columns)
      .map(Number)
      .sort(function (a, b) {
        return Math.abs(a) - Math.abs(b) || b - a;
      });
    visible.forEach(function (id) {
      nodes[id].width = width;
      nodes[id].x = nodes[id].column * (width + MODEL_COLUMN_GAP);
    });

    function placedPartners(id) {
      return Object.keys(adjacency[id] || {}).filter(function (other) {
        return other !== id && nodes[other] && nodes[other].placed;
      });
    }

    function orderFields(id) {
      var node = nodes[id];
      var heights = {};
      node.fields.forEach(function (field) {
        var others = ((partners[id] || {})[field] || []).filter(function (other) {
          return nodes[other] && other !== id;
        });
        heights[field] = others.length
          ? others.reduce(function (sum, other) {
              return sum + nodes[other].y;
            }, 0) / others.length
          : node.y;
      });
      node.fields.sort(function (a, b) {
        return heights[a] - heights[b] || compareText(a, b);
      });
      node.fieldY = {};
      node.fields.forEach(function (field, position) {
        node.fieldY[field] =
          node.y - node.height / 2 + node.header + 4 + position * MODEL_FIELD_ROW + MODEL_FIELD_ROW / 2;
      });
    }

    // Where a placed structure's fields point at `id`, on average.
    function levelWith(id) {
      var heights = [];
      placedPartners(id).forEach(function (other) {
        var fields = partners[other] || {};
        Object.keys(fields).forEach(function (field) {
          if (fields[field].indexOf(id) !== -1) {
            heights.push(nodes[other].fieldY ? nodes[other].fieldY[field] : nodes[other].y);
          }
        });
      });
      if (!heights.length) {
        return 0;
      }
      var own = nodes[id];
      // The structure's own field rows sit below its name: aim them, not it.
      var offset = own.fields.length
        ? own.header + 4 + (own.fields.length * MODEL_FIELD_ROW) / 2 - own.height / 2
        : 0;
      return (
        heights.reduce(function (sum, value) {
          return sum + value;
        }, 0) /
          heights.length -
        offset
      );
    }

    // First by structure, then again level with the fields that point at
    // each structure, once every list of fields is ordered.
    order.forEach(function (column) {
      placeModelColumn(columns[column], nodes, function (id) {
        var others = placedPartners(id);
        return others.length
          ? others.reduce(function (sum, other) {
              return sum + nodes[other].y;
            }, 0) / others.length
          : 0;
      });
      columns[column].forEach(function (id) {
        nodes[id].placed = true;
      });
    });
    visible.forEach(orderFields);
    visible.forEach(function (id) {
      nodes[id].placed = false;
    });
    order.forEach(function (column) {
      if (column !== 0) {
        placeModelColumn(columns[column], nodes, levelWith);
      }
      columns[column].forEach(function (id) {
        nodes[id].placed = true;
        orderFields(id);
      });
    });
    visible.forEach(orderFields);

    // One line per pair of fields, whichever side declared the link.
    var edges = {};
    links.forEach(function (link) {
      var mappings = link.mappings.length ? link.mappings : [{ left: null, right: null }];
      mappings.forEach(function (mapping) {
        var ends = [
          [link.left, mapping.left],
          [link.right, mapping.right],
        ];
        var key = ends
          .map(function (end) {
            return end[0] + "\u0001" + (end[1] || "");
          })
          .sort(compareText)
          .join("\u0000");
        var edge = (edges[key] = edges[key] || { ends: ends, links: [] });
        if (edge.links.indexOf(link) === -1) {
          edge.links.push(link);
        }
      });
    });
    var hidden = group.members.length - visible.length;
    return {
      nodes: nodes,
      edges: edges,
      links: links,
      hidden: hidden,
      centre: centre,
      prefix: prefix,
      namespace: namespace,
    };
  }

  function modelAnchorY(end) {
    return end.field && end.node.fieldY && end.node.fieldY[end.field] !== undefined
      ? end.node.fieldY[end.field]
      : end.node.y;
  }

  function modelEdge(edge, nodes) {
    var first = { node: nodes[edge.ends[0][0]], field: edge.ends[0][1] };
    var second = { node: nodes[edge.ends[1][0]], field: edge.ends[1][1] };
    if (
      second.node.x < first.node.x ||
      (second.node.x === first.node.x && modelAnchorY(second) < modelAnchorY(first))
    ) {
      var swap = first;
      first = second;
      second = swap;
    }
    var fromY = modelAnchorY(first);
    var toY = modelAnchorY(second);
    var fromX;
    var toX;
    var path;
    var labelX;
    var labelY;
    if (first.node === second.node) {
      fromX = first.node.x + first.node.width / 2;
      toX = fromX;
      if (fromY === toY) {
        fromY -= 5;
        toY += 5;
      }
      path =
        "M" + fromX + " " + fromY +
        " C" + (fromX + 60) + " " + (fromY - 24) + " " + (toX + 60) + " " + (toY + 24) + " " + toX + " " + toY;
      labelX = fromX + 46;
      labelY = (fromY + toY) / 2;
    } else if (first.node.x === second.node.x) {
      var outward = first.node.column < 0 ? -1 : 1;
      fromX = first.node.x + (outward * first.node.width) / 2;
      toX = fromX;
      var bulge = outward * (56 + Math.abs(toY - fromY) * 0.12);
      path =
        "M" + fromX + " " + fromY +
        " C" + (fromX + bulge) + " " + fromY + " " + (toX + bulge) + " " + toY + " " + toX + " " + toY;
      labelX = fromX + bulge * 0.75;
      labelY = (fromY + toY) / 2;
    } else {
      fromX = first.node.x + first.node.width / 2;
      toX = second.node.x - second.node.width / 2;
      var crossing = first.node.column < 0 && second.node.column > 0;
      if (crossing) {
        var bend =
          Math.min(first.node.y - first.node.height / 2, second.node.y - second.node.height / 2) - 90;
        path =
          "M" + fromX + " " + fromY +
          " C" + (fromX + 80) + " " + bend + " " + (toX - 80) + " " + bend + " " + toX + " " + toY;
        labelX = (fromX + toX) / 2;
        labelY = (fromY + toY + 6 * bend) / 8;
      } else {
        var half = (toX - fromX) / 2;
        path =
          "M" + fromX + " " + fromY +
          " C" + (fromX + half) + " " + fromY + " " + (toX - half) + " " + toY + " " + toX + " " + toY;
        labelX = (fromX + toX) / 2;
        labelY = (fromY + toY) / 2;
      }
    }
    var ordered = edge.links.slice().sort(function (a, b) {
      return (a.left === first.node.id ? 0 : 1) - (b.left === first.node.id ? 0 : 1) || compareText(a.name, b.name);
    });
    // Each side may declare its link: both readings show, once each.
    var signs = [];
    ordered.forEach(function (link) {
      var sign = cardinalitySign(link.cardinality, link.left !== first.node.id);
      if (signs.indexOf(sign) === -1) {
        signs.push(sign);
      }
    });
    var label = signs.join(" / ");
    var tooltip =
      first.node.label +
      (first.field ? "." + first.field : "") +
      " = " +
      second.node.label +
      (second.field ? "." + second.field : "") +
      "\n" +
      ordered
        .map(function (link) {
          return link.name + " (" + link.cardinality + "), declared on " + displayName(link.left);
        })
        .join("\n");
    return {
      path: path,
      tooltip: tooltip,
      label: label,
      labelX: labelX,
      labelY: labelY,
      labelWidth: label.length * 7.4 + 14,
      fromX: fromX,
      fromY: fromY,
      toX: toX,
      toY: toY,
    };
  }

  /* Two lines reaching the same field meet, and so would their labels: a
     label that would cover another one moves down until it is clear. */
  function separateModelLabels(edges) {
    var placed = [];
    edges
      .slice()
      .sort(function (a, b) {
        return a.labelY - b.labelY || a.labelX - b.labelX;
      })
      .forEach(function (edge) {
        for (var attempt = 0; attempt < 30; attempt += 1) {
          var covered = placed.some(function (other) {
            return (
              Math.abs(other.labelX - edge.labelX) < (other.labelWidth + edge.labelWidth) / 2 + 4 &&
              Math.abs(other.labelY - edge.labelY) < MODEL_LABEL_HEIGHT + 2
            );
          });
          if (!covered) {
            break;
          }
          edge.labelY += MODEL_LABEL_HEIGHT + 2;
        }
        placed.push(edge);
      });
    return edges;
  }

  function modelEdgeSvg(edge) {
    var half = MODEL_LABEL_HEIGHT / 2;
    return (
      '<g class="model-edge"><title>' +
      escapeHtml(edge.tooltip) +
      '</title><path d="' +
      edge.path +
      '" /><circle cx="' +
      edge.fromX +
      '" cy="' +
      edge.fromY.toFixed(1) +
      '" r="3.5" /><circle cx="' +
      edge.toX +
      '" cy="' +
      edge.toY.toFixed(1) +
      '" r="3.5" /><rect class="model-edge-label" x="' +
      (edge.labelX - edge.labelWidth / 2).toFixed(1) +
      '" y="' +
      (edge.labelY - half).toFixed(1) +
      '" width="' +
      edge.labelWidth.toFixed(1) +
      '" height="' +
      MODEL_LABEL_HEIGHT +
      '" rx="' +
      half +
      '" /><text x="' +
      edge.labelX.toFixed(1) +
      '" y="' +
      (edge.labelY + 4).toFixed(1) +
      '" text-anchor="middle">' +
      escapeHtml(edge.label) +
      "</text></g>"
    );
  }

  function displayName(structureId) {
    var cut = String(structureId).lastIndexOf(".");
    return cut > 0 ? structureId.slice(cut + 1) : structureId;
  }

  function modelNode(node, centre, hopsParam) {
    var known = !!structureById[node.id];
    var isCentre = node.id === centre;
    var x = node.x - node.width / 2;
    var y = node.y - node.height / 2;
    var withNamespace = node.header === MODEL_HEADER_WITH_NAMESPACE;
    var nameChars = Math.max(8, Math.floor((node.width - 24) / 7.6));
    var fieldChars = Math.max(8, Math.floor((node.width - 24) / 7));
    var body =
      '<rect x="' + x + '" y="' + y + '" width="' + node.width + '" height="' + node.height + '" rx="8" />' +
      (withNamespace
        ? '<text class="model-node-namespace" x="' + (x + 12) + '" y="' + (y + 18) + '">' +
          escapeHtml(elideMiddle(namespaceLabel(nodeNamespace(node.id)), fieldChars)) +
          (known ? "" : " · not in this project") +
          "</text>"
        : "") +
      '<text class="model-node-name" x="' + (x + 12) + '" y="' + (y + (withNamespace ? 37 : 22)) + '">' +
      escapeHtml(elideMiddle(node.label, nameChars)) +
      "</text>" +
      (node.fields.length
        ? '<line x1="' + x + '" x2="' + (x + node.width) + '" y1="' + (y + node.header) + '" y2="' + (y + node.header) + '" />'
        : "") +
      node.fields
        .map(function (field) {
          return (
            '<text class="model-node-field" x="' + (x + 12) + '" y="' + (node.fieldY[field] + 4).toFixed(1) + '">' +
            escapeHtml(elideMiddle(field, fieldChars)) +
            "</text>"
          );
        })
        .join("") +
      "<title>" +
      escapeHtml(node.id + (node.fields.length ? "\nLinked by " + node.fields.join(", ") : "")) +
      "</title>";
    var className = "model-node" + (isCentre ? " centre" : "") + (known ? "" : " external");
    if (!known) {
      return '<g class="' + className + '">' + body + "</g>";
    }
    var href = isCentre ? "#/structure/" + encodeSegment(node.id) : modelHref(node.id, hopsParam);
    return (
      '<a class="' +
      className +
      '" href="' +
      href +
      '" aria-label="' +
      escapeHtml(isCentre ? "Open " + node.id : "Centre the model on " + node.id) +
      '">' +
      body +
      "</a>"
    );
  }

  function modelDiagram(layout, hopsParam) {
    var ids = Object.keys(layout.nodes);
    var minX = Infinity;
    var maxX = -Infinity;
    var minY = Infinity;
    var maxY = -Infinity;
    ids.forEach(function (id) {
      var node = layout.nodes[id];
      minX = Math.min(minX, node.x - node.width / 2);
      maxX = Math.max(maxX, node.x + node.width / 2);
      minY = Math.min(minY, node.y - node.height / 2);
      maxY = Math.max(maxY, node.y + node.height / 2);
    });
    var crosses = Object.keys(layout.edges).some(function (key) {
      var ends = layout.edges[key].ends;
      return layout.nodes[ends[0][0]].column * layout.nodes[ends[1][0]].column < 0;
    });
    var padX = 96;
    var padTop = crosses ? 110 : 28;
    var padBottom = 28;
    var width = Math.ceil(maxX - minX + 2 * padX);
    var height = Math.ceil(maxY - minY + padTop + padBottom);
    var shiftX = padX - minX;
    var shiftY = padTop - minY;
    return (
      '<div class="model-frame"><svg class="model-diagram" viewBox="0 0 ' +
      width +
      " " +
      height +
      '" width="' +
      width +
      '" height="' +
      height +
      '" style="min-width:' +
      Math.round(width * MODEL_MIN_SCALE) +
      'px" role="group" aria-label="Structures of the model and the fields their links join"><g transform="translate(' +
      shiftX.toFixed(1) +
      " " +
      shiftY.toFixed(1) +
      ')">' +
      ids
        .sort(compareText)
        .map(function (id) {
          return modelNode(layout.nodes[id], layout.centre, hopsParam);
        })
        .join("") +
      separateModelLabels(
        Object.keys(layout.edges)
          .sort(compareText)
          .map(function (key) {
            return modelEdge(layout.edges[key], layout.nodes);
          })
      )
        .map(modelEdgeSvg)
        .join("") +
      "</g></svg></div>"
    );
  }

  function modelLinkRows(links, centre, common) {
    return links
      .slice()
      .sort(function (a, b) {
        var aTouches = a.left === centre || a.right === centre ? 0 : 1;
        var bTouches = b.left === centre || b.right === centre ? 0 : 1;
        return aTouches - bTouches || compareText(a.left, b.left) || compareText(a.name, b.name);
      })
      .map(function (link) {
        return [
          "<strong>" + escapeHtml(link.name) + "</strong>",
          '<span title="' +
            escapeHtml((link.entity.source_path || link.entity.name) + "") +
            '">' +
            escapeHtml(modelShortName(link.entity.name, common)) +
            "</span>",
          modelStructureLink(link.left, common),
          modelStructureLink(link.right, common),
          '<span class="badge">' +
            escapeHtml(cardinalitySign(link.cardinality, false)) +
            "</span> " +
            escapeHtml(link.cardinality),
          escapeHtml(
            link.mappings
              .map(function (mapping) {
                return mapping.left + " = " + mapping.right;
              })
              .join(", ")
          ),
          link.condition ? "<code class='inline'>" + escapeHtml(link.condition) + "</code>" : "",
          link.attributes ? keyValueChips(link.attributes) : "",
        ];
      });
  }

  function modelSources(group) {
    var entities = group.entities.slice().sort(function (a, b) {
      return compareText(a.source_path || a.name, b.source_path || b.name);
    });
    var withText = entities.filter(function (entity) {
      return entity.source_text;
    });
    if (!withText.length) {
      return "";
    }
    return card(
      "Source (" + withText.length + " file" + (withText.length > 1 ? "s" : "") + ")",
      withText
        .map(function (entity) {
          return (
            '<details class="source-file"><summary>Show the YAML — <code class=\'inline\'>' +
            escapeHtml(entity.source_path || entity.name) +
            "</code></summary><pre>" +
            escapeHtml(entity.source_text) +
            "</pre></details>"
          );
        })
        .join("")
    );
  }

  function modelHopsChoice(maximum, hops, centre) {
    if (maximum < 2) {
      return "";
    }
    var options = [];
    for (var step = 1; step < maximum; step += 1) {
      options.push(selectOption(String(step), hops === step ? String(step) : "", step + " hop" + (step > 1 ? "s" : "")));
    }
    options.push(selectOption("all", hops >= maximum ? "all" : "", "the whole model"));
    return (
      '<label class="model-hops">Show <select data-model-hops="' +
      escapeHtml(centre) +
      '">' +
      options.join("") +
      "</select></label>"
    );
  }

  function pageStructureModel(structureId, hopsParam) {
    var group = modelOf(structureId);
    if (!structureById[structureId] && !group) {
      return notFound("structure", structureId);
    }
    if (!group) {
      return (
        structureSubHeader(structureId, "Model", "No structure model links this structure to another one.") +
        card(null, emptyBlock("Declare its links in a structure model file to see them here."))
      );
    }
    var distance = modelDistances(structureId).distance;
    var maximum = 0;
    group.members.forEach(function (member) {
      maximum = Math.max(maximum, distance[member] || 0);
    });
    var hops =
      hopsParam === "all"
        ? Infinity
        : parseInt(hopsParam, 10) > 0
          ? parseInt(hopsParam, 10)
          : group.members.length <= MODEL_ALL_HOPS_LIMIT
            ? Infinity
            : 1;
    var layout = modelLayout(group, structureId, hops);
    var linkRows = modelLinkRows(group.links, structureId, layout);
    return (
      structureSubHeader(
        structureId,
        "Model",
        'Model <strong title="' +
          escapeHtml(group.hub) +
          '">' +
          escapeHtml(modelShortName(modelName(group), layout)) +
          "</strong> · " +
          group.members.length +
          " structures · " +
          group.links.length +
          " link" +
          (group.links.length > 1 ? "s" : "") +
          " · " +
          escapeHtml(group.namespaces.map(namespaceLabel).join(", ")) +
          ' · <a href="#/entities/structure_model">all models</a>'
      ) +
      '<section class="card">' +
      '<div class="model-toolbar">' +
      modelHopsChoice(maximum, hops, structureId) +
      (layout.hidden
        ? '<span class="muted">' +
          layout.hidden +
          " structure" +
          (layout.hidden > 1 ? "s" : "") +
          " further away not shown</span>"
        : "") +
      (layout.prefix || layout.namespace
        ? '<span class="model-common">' +
          (layout.prefix
            ? "Names shown without their common start <code class='inline'>" + escapeHtml(layout.prefix) + "</code>"
            : "") +
          (layout.prefix && layout.namespace ? ", all" : layout.namespace ? "All" : "") +
          (layout.namespace ? " in namespace <strong>" + escapeHtml(namespaceLabel(layout.namespace)) + "</strong>" : "") +
          "</span>"
        : "") +
      "</div>" +
      modelDiagram(layout, hopsParam === undefined ? undefined : hopsParam) +
      '<p class="muted model-help">Each line joins a field to the field it matches. Its label reads from the structure on its left (or above): ' +
      "N:1 is many of the first to one of the second; when both sides declare the link, both readings show. " +
      "What the centre refers to is on its right, what refers to it on its left. Click a structure to centre the model on it; " +
      "the one in the centre opens its page.</p>" +
      "</section>" +
      card(
        "Links (" + linkRows.length + ")",
        '<div class="table-scroll">' +
          table(["Link", "Declared in", "From", "To", "Cardinality", "Mappings", "Condition", "Attributes"], linkRows) +
          "</div>"
      ) +
      modelSources(group)
    );
  }

  function pageModels() {
    var index = modelIndex();
    var groups = index.groups.filter(function (group) {
      return group.members.some(function (member) {
        return inScope(nodeNamespace(member));
      });
    });
    var unlinked = (entitiesByType.structure_model || []).filter(function (entity) {
      return !Object.keys((entity.payload && entity.payload.links) || {}).length;
    }).length;
    var rows = groups
      .slice()
      .sort(function (a, b) {
        return compareText(a.namespaces.join(","), b.namespaces.join(",")) || compareText(a.hub, b.hub);
      })
      .map(function (group) {
        return {
          name: modelName(group),
          namespace: group.namespaces[0],
          search: group.members.join(" "),
          cells: [
            '<a href="' + modelHref(group.hub) + '">' + escapeHtml(modelName(group)) + "</a>",
            escapeHtml(group.namespaces.map(namespaceLabel).join(", ")),
            String(group.members.length),
            String(group.links.length),
            '<span class="muted">' +
              escapeHtml(
                group.members
                  .filter(function (member) {
                    return member !== group.hub;
                  })
                  .map(displayName)
                  .join(", ")
              ) +
              "</span>",
          ],
        };
      });
    return (
      '<div class="breadcrumb"><a href="#/structures">Structures</a></div>' +
      "<h1>Structure models</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(
        groups.length +
          " model(s): structures joined by their declared links. A model is named after its most linked structure. " +
          (unlinked ? unlinked + " structure model file(s) declare no link." : "")
      ) +
      "</p>" +
      filterToolbar(["model-table"], {
        placeholder: "Filter models by structure…",
        namespaces: namespaceOptions(
          groups.map(function (group) {
            return group.namespaces[0];
          })
        ),
      }) +
      card(
        null,
        '<div id="model-table">' +
          tableWithMeta(["Model", "Namespaces", "Structures", "Links", "Also joins"], rows) +
          "</div>"
      )
    );
  }

  function attachModel(route) {
    if (route.name !== "structure" || route.params[1] !== "model") {
      return;
    }
    // A model wider than the page opens scrolled to the structure it is
    // centred on.
    var frame = contentEl.querySelector ? contentEl.querySelector(".model-frame") : null;
    var centre = frame && frame.querySelector ? frame.querySelector(".model-node.centre") : null;
    if (frame && centre && frame.scrollWidth > frame.clientWidth && centre.getBoundingClientRect) {
      var frameBox = frame.getBoundingClientRect();
      var centreBox = centre.getBoundingClientRect();
      frame.scrollLeft = Math.max(
        0,
        frame.scrollLeft + centreBox.left + centreBox.width / 2 - (frameBox.left + frameBox.width / 2)
      );
    }
    var select = contentEl.querySelector ? contentEl.querySelector("[data-model-hops]") : null;
    if (select && typeof select.addEventListener === "function") {
      select.addEventListener("change", function () {
        window.location.hash = modelHref(select.getAttribute("data-model-hops"), select.value);
      });
    }
  }

  /* ------------------------------------------------------ structure audits */

  function auditedAt(entity) {
    var metadata = (entity.payload && entity.payload.metadata) || {};
    return String(metadata.audited_at || "");
  }

  function auditsOf(structureId) {
    var structure = structureById[structureId];
    return (entitiesByType.structure_audit || [])
      .filter(function (entity) {
        return (
          (entity.payload && entity.payload.structure) === structureId ||
          (structure && structure.audit_id === entity.node_id)
        );
      })
      .sort(function (a, b) {
        return compareText(auditedAt(b), auditedAt(a)) || compareText(a.node_id, b.node_id);
      });
  }

  function auditHref(structureId, entity) {
    var structure = structureById[structureId];
    return (
      "#/structure/" +
      encodeSegment(structureId) +
      "/audit" +
      (entity && !(structure && structure.audit_id === entity.node_id)
        ? "/" + encodeSegment(entity.node_id)
        : "")
    );
  }

  // The audit YAML says `schema` and `from`; nld-core's model names them
  // `schema_` and `from_`, and the snapshot may carry either.
  function either(record, name) {
    if (!record) {
      return undefined;
    }
    return record[name] !== undefined ? record[name] : record[name + "_"];
  }

  function samplingText(sampling) {
    if (!sampling || !sampling.sampled) {
      return "full scan";
    }
    return (
      "sampled" +
      (sampling.method ? " · " + sampling.method : "") +
      (sampling.sample_size ? " · " + formatNumber(sampling.sample_size) + " rows" : "") +
      (sampling.fraction ? " · " + formatPercent(sampling.fraction * 100) : "")
    );
  }

  function dateCoverageText(dateCoverage) {
    if (!dateCoverage) {
      return "";
    }
    return (
      (dateCoverage.field_characterisation ? dateCoverage.field_characterisation + " " : "") +
      (either(dateCoverage, "from") || "?") +
      " → " +
      (dateCoverage.to || "?")
    );
  }

  function coverageBar(pct) {
    var value = Number(pct);
    if (pct === null || pct === undefined || isNaN(value)) {
      return "";
    }
    var width = Math.max(0, Math.min(100, value));
    return (
      '<span class="share"><span class="share-bar' +
      (width === 0 ? " empty" : "") +
      '"><span style="width:' +
      width.toFixed(2) +
      '%"></span></span>' +
      escapeHtml(formatPercent(value)) +
      "</span>"
    );
  }

  function auditColumnList(audit) {
    var columns = audit.columns || {};
    return Object.keys(columns).map(function (key) {
      var column = columns[key] || {};
      return {
        key: key,
        name: column.name || key,
        column: column,
        coverage: column.coverage || {},
      };
    });
  }

  function pageStructureAudit(structureId, auditNodeId) {
    var audits = auditsOf(structureId);
    var structure = structureById[structureId];
    if (!structure && !audits.length) {
      return notFound("structure", structureId);
    }
    if (!audits.length) {
      return (
        structureSubHeader(structureId, "Audit", "No audit of this structure is declared.") +
        card(null, emptyBlock("Run nld structure audit run to profile it."))
      );
    }
    var entity =
      audits.filter(function (item) {
        return item.node_id === auditNodeId;
      })[0] ||
      audits.filter(function (item) {
        return structure && item.node_id === structure.audit_id;
      })[0] ||
      audits[0];
    var audit = entity.payload || {};
    var target = audit.target || {};
    var metadata = audit.metadata || {};
    var columns = auditColumnList(audit);

    var knownMetadata = ["audited_at", "row_count", "sampling", "date_coverage"];
    var knownTarget = ["environment", "connection", "connector_type", "database", "schema", "schema_", "table"];
    var extraMetadata = {};
    Object.keys(metadata).forEach(function (key) {
      if (knownMetadata.indexOf(key) === -1) {
        extraMetadata[key] = metadata[key];
      }
    });
    Object.keys(target).forEach(function (key) {
      if (knownTarget.indexOf(key) === -1) {
        extraMetadata["target " + key] = target[key];
      }
    });

    var full = 0;
    var empty = 0;
    var partial = 0;
    var keys = 0;
    var withValues = 0;
    var withNotes = 0;
    columns.forEach(function (item) {
      var pct = Number(item.coverage.pct);
      if (item.column.primary_key) {
        keys += 1;
      }
      if (item.coverage.pct !== undefined && item.coverage.pct !== null) {
        if (pct >= 100) {
          full += 1;
        } else if (pct <= 0) {
          empty += 1;
        } else {
          partial += 1;
        }
      }
      if (item.column.distribution && (item.column.distribution.values || []).length) {
        withValues += 1;
      }
      if (item.column.notes) {
        withNotes += 1;
      }
    });

    var rows = columns.map(function (item) {
      var column = item.column;
      var coverage = item.coverage;
      var distribution = column.distribution || {};
      var top = (distribution.values || [])[0];
      var distinctRatio =
        coverage.distinct !== undefined && coverage.non_null
          ? (100 * coverage.distinct) / coverage.non_null
          : null;
      return {
        name: item.name,
        namespace: null,
        search: [column.data_type, column.notes || ""].join(" "),
        cells: [
          "<strong>" + escapeHtml(item.name) + "</strong>" + sensitiveMarker(column.sensitive),
          '<span class="nowrap">' + escapeHtml(column.data_type || "") + "</span>",
          column.nullable === null || column.nullable === undefined ? "" : column.nullable ? "yes" : "no",
          column.primary_key ? '<span class="badge accent">PK</span>' : "",
          formatNumber(coverage.non_null),
          coverageBar(coverage.pct),
          formatNumber(coverage.distinct),
          distinctRatio === null ? "" : escapeHtml(formatPercent(distinctRatio)),
          escapeHtml(coverage.min === null || coverage.min === undefined ? "" : coverage.min),
          escapeHtml(coverage.max === null || coverage.max === undefined ? "" : coverage.max),
          top
            ? (top.value === null || top.value === undefined
                ? '<span class="muted">NULL</span>'
                : escapeHtml(elideMiddle(top.value, 40))) +
              ' <span class="muted">' +
              escapeHtml(formatPercent(top.pct)) +
              "</span>"
            : "",
          escapeHtml(column.notes || ""),
        ],
      };
    });

    var distributions = columns.filter(function (item) {
      return item.column.distribution && (item.column.distribution.values || []).length;
    });

    return (
      structureSubHeader(
        structureId,
        "Audit",
        escapeHtml(audit.description || "Audit " + (audit.name || entity.name)) +
          (metadata.audited_at ? " · audited " + escapeHtml(metadata.audited_at) : "")
      ) +
      (audits.length > 1
        ? '<p class="audit-switch">Audits of this structure: ' +
          audits
            .map(function (item) {
              var label = (item.name || item.node_id) + (auditedAt(item) ? " (" + auditedAt(item) + ")" : "");
              return item === entity
                ? '<span class="badge accent">' + escapeHtml(label) + "</span>"
                : '<a class="badge" href="' + auditHref(structureId, item) + '">' + escapeHtml(label) + "</a>";
            })
            .join(" ") +
          "</p>"
        : "") +
      card(
        "Audit",
        definitionList([
          ["Name", escapeHtml(audit.name || entity.name)],
          ["Audited at", escapeHtml(metadata.audited_at)],
          ["Row count", formatNumber(metadata.row_count)],
          ["Sampling", escapeHtml(samplingText(metadata.sampling))],
          ["Date coverage", escapeHtml(dateCoverageText(metadata.date_coverage))],
          ["Environment", escapeHtml(target.environment)],
          ["Connection", escapeHtml(target.connection)],
          ["Connector type", escapeHtml(target.connector_type)],
          ["Database", escapeHtml(target.database)],
          ["Schema", escapeHtml(either(target, "schema"))],
          ["Table", escapeHtml(target.table)],
        ]) + attributesList(extraMetadata, [])
      ) +
      card(
        "Summary",
        '<div class="audit-summary">' +
          [
            ["Columns", columns.length],
            ["Primary key", keys],
            ["Always filled", full],
            ["Partly filled", partial],
            ["Never filled", empty],
            ["With top values", withValues],
            ["With notes", withNotes],
          ]
            .map(function (pair) {
              return (
                '<div class="audit-figure"><span class="audit-figure-value">' +
                formatNumber(pair[1]) +
                '</span><span class="audit-figure-label">' +
                escapeHtml(pair[0]) +
                "</span></div>"
              );
            })
            .join("") +
          "</div>"
      ) +
      card(
        "Columns (" + columns.length + ")",
        filterToolbar(["audit-columns-table"], { placeholder: "Filter columns by name, type or notes…" }) +
          '<div id="audit-columns-table" class="table-scroll">' +
          tableWithMeta(
            [
              "Column",
              "Type",
              "Nullable",
              "Key",
              "Non-null",
              "Coverage",
              "Distinct",
              "Distinct share",
              "Min",
              "Max",
              "Top value",
              "Notes",
            ],
            rows
          ) +
          "</div>"
      ) +
      (distributions.length
        ? card(
            "Top values (" + distributions.length + " column" + (distributions.length > 1 ? "s" : "") + ")",
            '<div class="distribution-grid">' +
              distributions
                .map(function (item) {
                  return (
                    '<section class="distribution-block"><h3 id="audit-column-' +
                    escapeHtml(item.name) +
                    '">' +
                    escapeHtml(item.name) +
                    sensitiveMarker(item.column.sensitive) +
                    '</h3><p class="muted">' +
                    escapeHtml(
                      "top " +
                        item.column.distribution.values.length +
                        (item.column.distribution.truncated ? " of more" : "")
                    ) +
                    "</p>" +
                    distributionTable(item.column.distribution) +
                    "</section>"
                  );
                })
                .join("") +
              "</div>"
          )
        : "") +
      foldedDocumentation(entity.documentation, "Report") +
      sourceCard(entity)
    );
  }

  /* A report written beside an asset, there when wanted: the page above
     already shows what it measured. */
  function foldedDocumentation(blocks, title) {
    if (!blocks || !blocks.length) {
      return "";
    }
    return card(
      title,
      blocks
        .map(function (block) {
          return (
            '<details class="source-file"><summary>Show the report' +
            (block.source_path
              ? " — <code class='inline'>" + escapeHtml(block.source_path) + "</code>"
              : "") +
            '</summary><div class="folded-report">' +
            renderMarkdown(block.content) +
            "</div></details>"
          );
        })
        .join("")
    );
  }

  function pageAudits() {
    var audits = (entitiesByType.structure_audit || []).filter(function (entity) {
      return inScope(entity.namespace);
    });
    var rows = audits.map(function (entity) {
      var payload = entity.payload || {};
      var structureId = payload.structure || entity.node_id;
      var metadata = payload.metadata || {};
      return {
        name: entity.name,
        namespace: entity.namespace,
        search: [structureId, payload.description || ""].join(" "),
        cells: [
          '<a href="' + auditHref(structureId, entity) + '">' + displayId(structureId) + "</a>",
          escapeHtml(metadata.audited_at || ""),
          formatNumber(metadata.row_count),
          escapeHtml(samplingText(metadata.sampling)),
          escapeHtml((payload.target || {}).environment || ""),
          String(Object.keys(payload.columns || {}).length),
        ],
      };
    });
    return (
      '<div class="breadcrumb"><a href="#/structures">Structures</a></div>' +
      "<h1>Structure audits</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(audits.length + " audit(s); each opens from its structure's page.") +
      "</p>" +
      filterToolbar(["audit-table"], {
        namespaces: namespaceOptions(
          audits.map(function (entity) {
            return entity.namespace;
          })
        ),
      }) +
      card(
        null,
        '<div id="audit-table">' +
          tableWithMeta(["Structure", "Audited at", "Rows", "Sampling", "Environment", "Columns"], rows) +
          "</div>"
      )
    );
  }

  /* A model file and an audit are read on their structure's pages: their
     own addresses lead there. */
  function entityRedirect(route) {
    if (route.name !== "entity") {
      return null;
    }
    var entity = (entitiesByType[route.params[0]] || []).filter(function (item) {
      return item.node_id === route.params[1];
    })[0];
    if (!entity) {
      return null;
    }
    if (route.params[0] === "structure_audit") {
      return auditHref((entity.payload && entity.payload.structure) || entity.node_id, entity);
    }
    if (route.params[0] === "structure_model") {
      var links = (entity.payload && entity.payload.links) || {};
      var keys = Object.keys(links);
      var centre = structureById[entity.node_id]
        ? entity.node_id
        : keys.length
          ? links[keys[0]].left_structure
          : null;
      return centre ? modelHref(centre) : null;
    }
    return null;
  }

  /* ------------------------------------------------------- fields table */

  /* The fields table is wide: a reader picks the columns it shows and their
     order, kept in the browser. Where a field comes from (template, origin)
     is asked for less often than what it is, so those start hidden. */
  var FIELD_COLUMNS_KEY = "nld-docs-field-columns";
  var FIELD_COLUMNS = [
    { key: "field", label: "Field", locked: true },
    { key: "description", label: "Description" },
    { key: "type", label: "Type" },
    { key: "characterisations", label: "Characterisations" },
    { key: "default", label: "Default" },
    { key: "template", label: "Template" },
    { key: "origin", label: "Origin" },
    { key: "short_description", label: "Short description" },
  ];
  var FIELD_COLUMNS_HIDDEN = ["template", "origin", "short_description"];
  var fieldColumnsCache = null;
  // The fields structure templates contribute, hidden on demand, kept in the browser.
  var HIDE_TEMPLATE_FIELDS_KEY = "nld-docs-hide-template-fields";
  var hideTemplateFieldsCache = null;

  function hideTemplateFields() {
    if (hideTemplateFieldsCache === null) {
      try {
        hideTemplateFieldsCache = window.localStorage.getItem(HIDE_TEMPLATE_FIELDS_KEY) === "1";
      } catch (error) {
        hideTemplateFieldsCache = false;
      }
    }
    return hideTemplateFieldsCache;
  }

  function setHideTemplateFields(hidden) {
    hideTemplateFieldsCache = Boolean(hidden);
    try {
      window.localStorage.setItem(HIDE_TEMPLATE_FIELDS_KEY, hideTemplateFieldsCache ? "1" : "0");
    } catch (error) {
      /* the choice then lasts as long as the page */
    }
  }

  function templateFieldCount(fields) {
    return (fields || []).filter(function (field) {
      return field.declared === false;
    }).length;
  }

  function templateFieldsToggle(fields) {
    var count = templateFieldCount(fields);
    if (!count) {
      return "";
    }
    return (
      '<label class="template-fields-toggle" title="Fields contributed by structure templates">' +
      '<input type="checkbox" data-hide-template-fields' +
      (hideTemplateFields() ? " checked" : "") +
      " /> Hide template fields (" +
      count +
      ")</label>"
    );
  }

  function fieldColumnByKey(key) {
    return FIELD_COLUMNS.filter(function (column) {
      return column.key === key;
    })[0];
  }

  /* The saved choice, made whole: a column added since it was saved comes
     last, shown unless hidden by default; an unknown one is dropped. */
  function normaliseFieldColumns(saved) {
    var order = [];
    var hidden = {};
    var known = saved && Array.isArray(saved.order) ? saved.order : [];
    known.forEach(function (key) {
      if (fieldColumnByKey(key) && order.indexOf(key) === -1) {
        order.push(key);
      }
    });
    var savedHidden = saved && Array.isArray(saved.hidden) ? saved.hidden : null;
    FIELD_COLUMNS.forEach(function (column) {
      if (order.indexOf(column.key) === -1) {
        order.push(column.key);
        if (FIELD_COLUMNS_HIDDEN.indexOf(column.key) !== -1) {
          hidden[column.key] = true;
        }
      }
    });
    if (savedHidden) {
      savedHidden.forEach(function (key) {
        if (fieldColumnByKey(key)) {
          hidden[key] = true;
        }
      });
    }
    FIELD_COLUMNS.forEach(function (column) {
      if (column.locked) {
        delete hidden[column.key];
      }
    });
    return {
      order: order,
      hidden: Object.keys(hidden).sort(),
    };
  }

  function fieldColumns() {
    if (fieldColumnsCache) {
      return fieldColumnsCache;
    }
    var saved = null;
    try {
      saved = JSON.parse(window.localStorage.getItem(FIELD_COLUMNS_KEY) || "null");
    } catch (error) {
      saved = null;
    }
    fieldColumnsCache = normaliseFieldColumns(saved);
    return fieldColumnsCache;
  }

  function setFieldColumns(columns) {
    fieldColumnsCache = normaliseFieldColumns(columns);
    try {
      window.localStorage.setItem(FIELD_COLUMNS_KEY, JSON.stringify(fieldColumnsCache));
    } catch (error) {
      /* the choice then lasts as long as the page */
    }
    return fieldColumnsCache;
  }

  function visibleFieldColumns(columns) {
    return columns.order.filter(function (key) {
      return columns.hidden.indexOf(key) === -1;
    });
  }

  function fieldsCard(structure) {
    var fields = structure.fields || [];
    return card(
      "Fields (" + fields.length + ")",
      fieldsNote(fields) +
        filterToolbar(["fields-table"], {
          placeholder: "Filter fields by name, type, characterisation or description…",
          extra: templateFieldsToggle(fields) + columnChooser(),
        }) +
        '<div class="table-scroll" id="fields-table" data-structure="' +
        escapeHtml(structure.node_id) +
        '">' +
        fieldsTable(fields, fieldColumns()) +
        "</div>"
    );
  }

  function fieldsTable(fields, columns) {
    var shown = hideTemplateFields()
      ? (fields || []).filter(function (field) {
          return field.declared !== false;
        })
      : fields;
    var rows = fieldRows(shown, 0);
    if (!rows.length) {
      return emptyBlock("Nothing to show.");
    }
    var keys = visibleFieldColumns(columns);
    var head = keys
      .map(function (key) {
        return '<th data-col="' + key + '">' + escapeHtml(fieldColumnByKey(key).label) + "</th>";
      })
      .join("");
    var body = rows
      .map(function (row) {
        return (
          '<tr data-namespace="" data-kind="" data-search="' +
          escapeHtml([row.name, row.search].join(" ").toLowerCase()) +
          '">' +
          keys
            .map(function (key) {
              return '<td data-col="' + key + '">' + row.cells[key] + "</td>";
            })
            .join("") +
          "</tr>"
        );
      })
      .join("");
    return (
      '<table class="fields-grid"><thead><tr>' +
      head +
      "</tr></thead><tbody>" +
      body +
      "</tbody></table>"
    );
  }

  function columnChooser() {
    return (
      '<div class="column-chooser">' +
      '<button type="button" class="inline-button" data-columns-toggle aria-expanded="false" ' +
      'aria-controls="field-columns-panel">Columns</button>' +
      '<div class="column-panel" id="field-columns-panel" role="group" aria-label="Columns of the fields table" hidden>' +
      columnPanelBody(fieldColumns()) +
      "</div></div>"
    );
  }

  function columnPanelBody(columns) {
    var last = columns.order.length - 1;
    return (
      '<p class="column-panel-title">Columns shown, in order</p><ol class="column-list">' +
      columns.order
        .map(function (key, index) {
          var column = fieldColumnByKey(key);
          var shown = columns.hidden.indexOf(key) === -1;
          return (
            '<li data-column="' +
            key +
            '"><label><input type="checkbox" data-column-visible="' +
            key +
            '"' +
            (shown ? " checked" : "") +
            (column.locked ? " disabled" : "") +
            " /> " +
            escapeHtml(column.label) +
            "</label>" +
            '<span class="column-moves">' +
            '<button type="button" class="icon-button" data-column-move="up" data-column-key="' +
            key +
            '" aria-label="Move ' +
            escapeHtml(column.label) +
            ' up"' +
            (index === 0 ? " disabled" : "") +
            ">↑</button>" +
            '<button type="button" class="icon-button" data-column-move="down" data-column-key="' +
            key +
            '" aria-label="Move ' +
            escapeHtml(column.label) +
            ' down"' +
            (index === last ? " disabled" : "") +
            ">↓</button></span></li>"
          );
        })
        .join("") +
      '</ol><button type="button" class="inline-button" data-columns-reset>Reset to default</button>'
    );
  }

  /* Changing a column draws the table again and keeps the filter typed. */
  function applyFieldColumns(columns, focusSelector) {
    var host = document.getElementById("fields-table");
    var structure = host ? structureById[host.getAttribute("data-structure")] : null;
    if (!structure) {
      return;
    }
    host.innerHTML = fieldsTable(structure.fields || [], columns);
    var panel = document.getElementById("field-columns-panel");
    if (panel) {
      panel.innerHTML = columnPanelBody(columns);
      var focus = focusSelector ? panel.querySelector(focusSelector) : null;
      if (focus) {
        focus.focus();
      }
    }
    var toolbar = document.querySelector('[data-filter-targets="fields-table"] [data-filter-text]');
    if (toolbar && typeof Event === "function") {
      toolbar.dispatchEvent(new Event("input"));
    }
  }

  function toggleColumnPanel(open) {
    var panel = document.getElementById("field-columns-panel");
    var button = document.querySelector("[data-columns-toggle]");
    if (!panel || !button) {
      return;
    }
    var show = open === undefined ? panel.hidden : open;
    panel.hidden = !show;
    button.setAttribute("aria-expanded", show ? "true" : "false");
  }

  function onColumnChooserClick(event) {
    var target = event.target;
    if (!target || !target.closest) {
      return;
    }
    if (target.closest("[data-columns-toggle]")) {
      toggleColumnPanel();
      return;
    }
    var move = target.closest("[data-column-move]");
    if (move) {
      var key = move.getAttribute("data-column-key");
      var columns = fieldColumns();
      var order = columns.order.slice();
      var index = order.indexOf(key);
      var to = move.getAttribute("data-column-move") === "up" ? index - 1 : index + 1;
      if (index !== -1 && to >= 0 && to < order.length) {
        order.splice(index, 1);
        order.splice(to, 0, key);
        var direction = move.getAttribute("data-column-move");
        var moved = setFieldColumns({ order: order, hidden: columns.hidden });
        var edge = to === 0 || to === order.length - 1;
        applyFieldColumns(
          moved,
          '[data-column-key="' +
            key +
            '"][data-column-move="' +
            (edge ? (direction === "up" ? "down" : "up") : direction) +
            '"]'
        );
      }
      return;
    }
    if (target.closest("[data-columns-reset]")) {
      applyFieldColumns(setFieldColumns(null), "[data-columns-reset]");
      return;
    }
    if (!target.closest(".column-chooser")) {
      toggleColumnPanel(false);
    }
  }

  function onColumnChooserChange(event) {
    var target = event.target;
    if (target && target.hasAttribute && target.hasAttribute("data-hide-template-fields")) {
      setHideTemplateFields(target.checked);
      applyFieldColumns(fieldColumns());
      return;
    }
    if (!target || !target.hasAttribute || !target.hasAttribute("data-column-visible")) {
      return;
    }
    var key = target.getAttribute("data-column-visible");
    var columns = fieldColumns();
    var hidden = columns.hidden.filter(function (item) {
      return item !== key;
    });
    if (!target.checked) {
      hidden.push(key);
    }
    applyFieldColumns(
      setFieldColumns({ order: columns.order, hidden: hidden }),
      '[data-column-visible="' + key + '"]'
    );
  }

  function fieldsNote(fields) {
    var fromTemplates = (fields || []).filter(function (field) {
      return field.declared === false;
    }).length;
    if (!fromTemplates) {
      return "";
    }
    return (
      '<p class="muted">The physical table as deployed: ' +
      ((fields || []).length - fromTemplates) +
      " declared field(s) and " +
      fromTemplates +
      " field(s) contributed by structure templates, in deployment order.</p>"
    );
  }

  /* ------------------------------------------------------- linked flows */

  /* The flows writing the structure, then those reading it: a flow doing
     both is listed once. */
  function linkedFlows(structure) {
    var links = [];
    var byId = {};
    function add(flowId, role) {
      if (byId[flowId]) {
        if (byId[flowId].role !== role) {
          byId[flowId].role = "writes and reads";
        }
        return;
      }
      byId[flowId] = { id: flowId, role: role };
      links.push(byId[flowId]);
    }
    (structure.produced_by || []).slice().sort().forEach(function (flowId) {
      add(flowId, "writes");
    });
    (structure.consumed_by || []).slice().sort().forEach(function (flowId) {
      add(flowId, "reads");
    });
    return links;
  }

  /* With the live state, how each flow ran last; without it, the flows and
     what they do with the structure, and why their runs are missing. */
  function linkedFlowsBody(structure) {
    var links = linkedFlows(structure);
    if (!links.length) {
      return emptyBlock("No flow writes or reads this structure.");
    }
    if (liveState) {
      return cockpitLib.renderLinkedFlows(liveState, links, Date.now(), flowLink);
    }
    var note =
      stateApiEnabled === false || stateSource() === "none"
        ? "Their runs show when the site is served with the live state (<code class='inline'>nld docs serve</code>)."
        : liveStateError
          ? "Their runs could not be read: " + escapeHtml(liveStateError) + "."
          : "Reading their runs…";
    return (
      table(
        ["Flow", "Role"],
        links.map(function (link) {
          return [flowLink(link.id), escapeHtml(link.role)];
        })
      ) +
      '<p class="muted">' +
      note +
      "</p>"
    );
  }

  function linkedFlowsCard(structure) {
    return cardWithAction(
      "Linked flows",
      '<a class="action-button secondary" href="#/lineage/' +
        encodeSegment(lineageKey("structure", structure.node_id)) +
        '">View in lineage</a>',
      '<div id="linked-flows" data-structure="' +
        escapeHtml(structure.node_id) +
        '">' +
        linkedFlowsBody(structure) +
        "</div>"
    );
  }

  /* The state read or read again redraws the card alone: the fields table
     keeps its filter and its columns. */
  function refreshLinkedFlows() {
    var host = document.getElementById("linked-flows");
    var structure = host ? structureById[host.getAttribute("data-structure")] : null;
    if (structure) {
      host.innerHTML = linkedFlowsBody(structure);
    }
  }

  function lineageKey(nodeType, nodeId) {
    return nodeType + ":" + nodeId;
  }

  function lineageLink(nodeType, nodeId) {
    return (
      '<a href="#/lineage/' +
      encodeSegment(lineageKey(nodeType, nodeId)) +
      '">View in lineage</a>'
    );
  }

  function hookBlocks(statements) {
    if (!statements || !statements.length) {
      return "";
    }
    return (
      '<div class="sql-hooks">' +
      statements
        .map(function (statement) {
          return "<pre>" + escapeHtml(statement) + "</pre>";
        })
        .join("") +
      "</div>"
    );
  }

  function valueBlock(value) {
    if (isEmpty(value)) {
      return "";
    }
    if (typeof value !== "object") {
      return escapeHtml(value);
    }
    var scalar = Object.keys(value).every(function (key) {
      return value[key] === null || typeof value[key] !== "object";
    });
    return scalar && !Array.isArray(value) ? keyValueChips(value) : jsonBlock(value);
  }

  function deploymentCard(structure) {
    var pairs = [
      ["Options", valueBlock(structure.options)],
      [
        "Enforce field order",
        structure.enforce_field_order === null || structure.enforce_field_order === undefined
          ? ""
          : structure.enforce_field_order
            ? "yes"
            : "no",
      ],
      ["Pre-deployment SQL hooks", hookBlocks(structure.pre_deployment_sql_hooks)],
      ["Post-deployment SQL hooks", hookBlocks(structure.post_deployment_sql_hooks)],
      ["Origin", valueBlock(structure.origin)],
      ["Stats", valueBlock(structure.stats)],
    ];
    var declared = pairs.filter(function (pair) {
      return !isEmpty(pair[1]);
    });
    if (!declared.length) {
      return "";
    }
    return card("Deployment", definitionList(pairs));
  }

  function formatNumber(value) {
    if (value === null || value === undefined || value === "") {
      return "";
    }
    if (typeof value === "number") {
      return Number.isInteger(value) ? value.toLocaleString("en-US") : String(value);
    }
    return String(value);
  }

  function formatPercent(value) {
    if (value === null || value === undefined) {
      return "";
    }
    return Number(value).toFixed(1) + "%";
  }

  /* The most frequent values of a column open in a dialog over the page:
     a list of ten values with their shares does not fit a table cell. */
  function distributionButton(columnName, distribution, metadata) {
    if (!distribution || !distribution.values || !distribution.values.length) {
      return "";
    }
    var count = distribution.values.length;
    var id = registerModal(
      columnName + " — top " + count + " value" + (count > 1 ? "s" : ""),
      distributionSubtitle(distribution, metadata),
      distributionTable(distribution)
    );
    return (
      '<button type="button" class="link-button" data-modal-open="' +
      id +
      '" aria-haspopup="dialog">top ' +
      count +
      (distribution.truncated ? " (truncated)" : "") +
      "</button>"
    );
  }

  function distributionSubtitle(distribution, metadata) {
    var parts = [];
    if (metadata && metadata.row_count !== null && metadata.row_count !== undefined) {
      parts.push(formatNumber(metadata.row_count) + " rows audited");
    }
    if (metadata && metadata.sampling && metadata.sampling.sampled) {
      parts.push("sampled");
    }
    if (metadata && metadata.audited_at) {
      parts.push("audited " + metadata.audited_at);
    }
    if (distribution.truncated) {
      parts.push("more values exist than the audit kept");
    }
    return parts.join(" · ");
  }

  function distributionTable(distribution) {
    return (
      '<table class="distribution-table"><thead><tr><th>Value</th><th>Count</th><th>Share</th></tr></thead><tbody>' +
      distribution.values
        .map(function (item) {
          var pct = Number(item.pct);
          var width = isNaN(pct) ? 0 : Math.max(0, Math.min(100, pct));
          return (
            "<tr><td>" +
            (item.value === null || item.value === undefined
              ? '<span class="muted">NULL</span>'
              : escapeHtml(item.value)) +
            '</td><td class="number">' +
            formatNumber(item.count) +
            '</td><td><span class="share"><span class="share-bar"><span style="width:' +
            width.toFixed(2) +
            '%"></span></span>' +
            escapeHtml(formatPercent(item.pct)) +
            "</span></td></tr>"
          );
        })
        .join("") +
      "</tbody></table>"
    );
  }

  /* ---------------------------------------------------------------- modal */

  /* A dialog over the whole page, its content registered while the page is
     drawn and shown on a click. Escape, the close button or a click beside
     it closes it, and the focus goes back where it was. */
  var modalContents = {};
  var modalCounter = 0;
  var modalOpener = null;

  function registerModal(title, subtitle, body) {
    modalCounter += 1;
    var id = "modal-" + modalCounter;
    modalContents[id] = { title: title, subtitle: subtitle, body: body };
    return id;
  }

  function openModal(id, opener) {
    var content = modalContents[id];
    if (!content || typeof document.createElement !== "function") {
      return;
    }
    closeModal(false);
    modalOpener = opener || null;
    var backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.setAttribute("data-modal-backdrop", "");
    backdrop.innerHTML =
      '<div class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">' +
      '<div class="modal-head"><div><h2 id="modal-title">' +
      escapeHtml(content.title) +
      "</h2>" +
      (content.subtitle ? '<p class="muted">' + escapeHtml(content.subtitle) + "</p>" : "") +
      '</div><button type="button" class="modal-close" data-modal-close aria-label="Close">×</button></div>' +
      '<div class="modal-body">' +
      content.body +
      "</div></div>";
    document.body.appendChild(backdrop);
    document.documentElement.classList.add("modal-open");
    backdrop.querySelector("[data-modal-close]").focus();
  }

  function closeModal(returnFocus) {
    var backdrop = document.querySelector("[data-modal-backdrop]");
    if (!backdrop) {
      return;
    }
    backdrop.parentNode.removeChild(backdrop);
    document.documentElement.classList.remove("modal-open");
    if (returnFocus !== false && modalOpener && modalOpener.isConnected) {
      modalOpener.focus();
    }
    modalOpener = null;
  }

  function onModalClick(event) {
    var target = event.target;
    if (!target || !target.closest) {
      return;
    }
    var opener = target.closest("[data-modal-open]");
    if (opener) {
      openModal(opener.getAttribute("data-modal-open"), opener);
      return;
    }
    if (target.closest("[data-modal-close]") || target.hasAttribute("data-modal-backdrop")) {
      closeModal();
    }
  }

  /* Escape closes the dialog, and Tab stays inside it. */
  function onModalKeydown(event) {
    var backdrop = document.querySelector("[data-modal-backdrop]");
    if (!backdrop) {
      if (event.key === "Escape") {
        toggleColumnPanel(false);
      }
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeModal();
      return;
    }
    if (event.key !== "Tab") {
      return;
    }
    var focusable = backdrop.querySelectorAll(
      'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])'
    );
    if (!focusable.length) {
      return;
    }
    var first = focusable[0];
    var last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function auditCardFor(structure) {
    if (!structure.audit_id) {
      return "";
    }
    var audits = entitiesByType.structure_audit || [];
    var entity = audits.filter(function (item) {
      return item.node_id === structure.audit_id;
    })[0];
    if (!entity) {
      return "";
    }
    return auditCard(entity.payload || {}, entity);
  }

  function auditCard(audit, entity) {
    var target = audit.target || {};
    var metadata = audit.metadata || {};
    var columns = audit.columns || {};
    var structureId = audit.structure || (entity && entity.payload && entity.payload.structure) || null;
    var columnRows = Object.keys(columns).map(function (key) {
      var column = columns[key] || {};
      var coverage = column.coverage || {};
      return [
        escapeHtml(column.name || key) + sensitiveMarker(column.sensitive),
        escapeHtml(column.data_type || ""),
        column.nullable === null || column.nullable === undefined
          ? ""
          : column.nullable
            ? "yes"
            : "no",
        column.primary_key ? '<span class="badge accent">PK</span>' : "",
        formatNumber(coverage.non_null),
        formatPercent(coverage.pct),
        formatNumber(coverage.distinct),
        escapeHtml(coverage.min === null || coverage.min === undefined ? "" : coverage.min),
        escapeHtml(coverage.max === null || coverage.max === undefined ? "" : coverage.max),
        distributionButton(column.name || key, column.distribution, metadata),
        escapeHtml(column.notes || ""),
      ];
    });
    return cardWithAction(
      "Latest audit" + (audit.name ? " — " + audit.name : ""),
      structureId
        ? '<a class="action-button" href="' + auditHref(structureId, entity) + '">Show Audit</a>'
        : "",
      (audit.description ? "<p>" + escapeHtml(audit.description) + "</p>" : "") +
        definitionList([
          ["Environment", escapeHtml(target.environment)],
          ["Connection", escapeHtml(target.connection)],
          ["Connector type", escapeHtml(target.connector_type)],
          ["Database", escapeHtml(target.database)],
          ["Schema", escapeHtml(either(target, "schema"))],
          ["Audited at", escapeHtml(metadata.audited_at)],
          ["Row count", formatNumber(metadata.row_count)],
          ["Sampling", escapeHtml(samplingText(metadata.sampling))],
          ["Date coverage", escapeHtml(dateCoverageText(metadata.date_coverage))],
        ]) +
        "<h3>Columns (" + columnRows.length + ")</h3>" +
        '<div class="audit-columns">' +
        table(
          [
            "Column",
            "Type",
            "Nullable",
            "Key",
            "Non-null",
            "Coverage",
            "Distinct",
            "Min",
            "Max",
            "Distribution",
            "Notes",
          ],
          columnRows
        ) +
        "</div>"
    );
  }

  function ownerList(owners) {
    if (!owners || !owners.length) {
      return "";
    }
    return owners
      .map(function (owner) {
        return (
          escapeHtml(owner.team) +
          (owner.contact ? " &lt;" + escapeHtml(owner.contact) + "&gt;" : "") +
          ' <span class="muted">(' +
          escapeHtml(namespaceLabel(owner.source_namespace)) +
          (owner.via ? ", " + escapeHtml(owner.via) : "") +
          ")</span>"
        );
      })
      .join("<br />");
  }

  function keyValueChips(mapping) {
    var keys = Object.keys(mapping || {});
    if (!keys.length) {
      return "";
    }
    return chips(
      keys.sort().map(function (key) {
        return key + ": " + mapping[key];
      })
    );
  }

  /* The YAML is what the page above was read from: there when wanted,
     folded away otherwise. */
  function sourceCard(entity) {
    if (!entity.source_text) {
      return "";
    }
    return card(
      "Source",
      '<details class="source-file"><summary>Show the YAML' +
        (entity.source_path
          ? " — <code class='inline'>" + escapeHtml(entity.source_path) + "</code>"
          : "") +
        "</summary><pre>" +
        escapeHtml(entity.source_text) +
        "</pre></details>"
    );
  }

  function pageFlows() {
    var flows = scoped(snapshot.flows);
    var rows = flows.map(function (flow) {
      return {
        name: flow.name,
        namespace: flow.namespace,
        search: [flow.node_id, flow.target_structure || "", flow.description || ""].join(" "),
        cells: [
          '<a href="#/flow/' + encodeSegment(flow.node_id) + '">' + displayId(flow.node_id) + "</a>",
          namespaceLink(flow.namespace),
          structureLink(flow.target_structure),
          escapeHtml(flow.write_strategy || "—"),
          String((flow.predecessors || []).length),
          escapeHtml(
            flow.incremental && flow.incremental.type ? flow.incremental.type : "—"
          ),
          chips(
            (flow.schedules || []).map(function (schedule) {
              return schedule.environment + ": " + (schedule.trigger_kind || "—");
            })
          ),
          escapeHtml(flow.description || ""),
        ],
      };
    });
    return (
      "<h1>Flows</h1>" +
      '<p class="page-subtitle">' +
      flows.length +
      " flow(s) declared in this project.</p>" +
      filterToolbar(["flow-table"], {
        placeholder: "Filter flows by name, target or description…",
        namespaces: namespaceOptions(
          flows.map(function (flow) {
            return flow.namespace;
          })
        ),
      }) +
      card(
        null,
        '<div id="flow-table">' +
          tableWithMeta(
            ["Name", "Namespace", "Target", "Strategy", "Sources", "Incremental", "Scheduling", "Description"],
            rows
          ) +
          "</div>"
      )
    );
  }

  /* ------------------------------------------------------ the catalog */

  /* A site built by `nld docs catalog` knows the other products through
     the platform index beside it: their structures and flows, who writes
     and reads what, and where their live state is read. Loaded after the
     page, so a project's own site never waits on it. */
  var platformIndex = null;
  var otherProjectRuns = {};

  function loadPlatformIndex() {
    var href = siteConfig.platform_index_href;
    if (!href || typeof document.createElement !== "function" || !document.head) {
      return;
    }
    var script = document.createElement("script");
    script.src = href;
    script.onload = function () {
      platformIndex = window.NLD_DOCS_PLATFORM_INDEX || null;
      externalOwners = null;
      var x = window.scrollX;
      var y = window.scrollY;
      render();
      window.scrollTo(x, y);
    };
    document.head.appendChild(script);
  }

  function otherProjectMatches(query, limit) {
    if (!platformIndex || !cockpitLib.platformSearch) {
      return [];
    }
    return cockpitLib
      .platformSearch(platformIndex, query, "../")
      .filter(function (result) {
        return result.project !== siteConfig.project_name;
      })
      .slice(0, limit);
  }

  /* The runs of another product, read once from its live state when the
     lineage of an execution reaches one of its flows. */
  function ensureProjectRuns(projectName) {
    if (otherProjectRuns[projectName]) {
      return otherProjectRuns[projectName];
    }
    var entry = projectEntry(projectName);
    var record = { loading: false, runs: null, error: null };
    otherProjectRuns[projectName] = record;
    if (!entry || !entry.state_url) {
      record.error = "its live state is not read by this site";
      return record;
    }
    if (typeof fetch !== "function") {
      record.error = "this browser cannot read it";
      return record;
    }
    record.loading = true;
    fetch(entry.state_url, { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (state) {
        record.runs = {};
        (state.executions || []).forEach(function (execution) {
          record.runs[execution.flow_id] = execution.history || [];
        });
      })
      .catch(function (error) {
        record.error = "its live state could not be read (" + (error && error.message ? error.message : error) + ")";
      })
      .then(function () {
        record.loading = false;
        if (parseRoute().name === "flow") {
          var x = window.scrollX;
          var y = window.scrollY;
          render();
          window.scrollTo(x, y);
        }
      });
    return record;
  }

  /* ---------------------------------------------------- execution lineage */

  /* No run records the run it read from. The lineage of an execution is
     inferred, flow by flow, from the static lineage of the project and the
     times every run records: a run that read a window read what upstream
     runs wrote inside it, a run that read everything read what was there
     when it started. A view moves no data, so the lineage looks through it
     to the flows writing what it selects from. */
  var RUN_LINEAGE_SHOWN = 4;
  /* The runs the picker lists; older ones open from the flow's runs table. */
  var RUN_PICKER_SHOWN = 100;
  var RUN_DELIVERED_OUTCOMES = { succeeded: true, warning: true };
  var RUN_RULES = {
    window: {
      up: "ended inside the window this run read",
      down: "this run ended inside the window it read",
    },
    before: {
      up: "the latest to end before this run started",
      down: "this run was the latest to end before it started",
    },
  };
  var RUN_LAST_WRITE = "wrote the latest data this run read";

  function splitNodeKey(key) {
    var text = String(key || "");
    var cut = text.indexOf(":");
    return cut > 0 ? { type: text.slice(0, cut), id: text.slice(cut + 1) } : { type: "", id: text };
  }

  function pushTo(map, key, value) {
    var list = (map[key] = map[key] || []);
    if (list.indexOf(value) === -1) {
      list.push(value);
    }
  }

  /* What the execution lineage reads: who writes and reads each structure,
     which flows are views, and the runs of every flow. A catalog site adds
     the other projects to it. */
  function runWorld() {
    var world = {
      reads: {},
      writes: {},
      writers: {},
      readers: {},
      views: {},
      runs: {},
      flowProject: {},
      structureOwner: {},
    };
    ((snapshot.lineage || {}).edges || []).forEach(function (edge) {
      var source = splitNodeKey(edge.source);
      var target = splitNodeKey(edge.target);
      if (source.type === "flow" && target.type === "structure") {
        pushTo(world.writes, source.id, target.id);
        pushTo(world.writers, target.id, source.id);
      } else if (source.type === "structure" && target.type === "flow") {
        pushTo(world.reads, target.id, source.id);
        pushTo(world.readers, source.id, target.id);
      }
    });
    (snapshot.flows || []).forEach(function (flow) {
      if (String(flow.write_strategy || "").toUpperCase() === "VIEW") {
        world.views[flow.node_id] = true;
      }
    });
    ((liveState && liveState.executions) || []).forEach(function (execution) {
      world.runs[execution.flow_id] = execution.history || [];
    });
    if (platformIndex) {
      var here = siteConfig.project_name;
      (platformIndex.writes || []).forEach(function (edge) {
        if (platformIndex.flows[edge[0]] !== here) {
          pushTo(world.writes, edge[0], edge[1]);
          pushTo(world.writers, edge[1], edge[0]);
        }
      });
      (platformIndex.reads || []).forEach(function (edge) {
        if (platformIndex.flows[edge[1]] !== here) {
          pushTo(world.reads, edge[1], edge[0]);
          pushTo(world.readers, edge[0], edge[1]);
        }
      });
      (platformIndex.views || []).forEach(function (flowId) {
        world.views[flowId] = true;
      });
      Object.keys(platformIndex.flows || {}).forEach(function (flowId) {
        if (platformIndex.flows[flowId] !== here) {
          world.flowProject[flowId] = platformIndex.flows[flowId];
        }
      });
      Object.keys(platformIndex.structures || {}).forEach(function (id) {
        if (platformIndex.structures[id] !== here) {
          world.structureOwner[id] = platformIndex.structures[id];
        }
      });
    }
    return world;
  }

  /* The runs of the other products' flows a lineage reaches, as far as
     they are read yet; the others say why they are missing. */
  function addOtherProjectRuns(world, flowIds) {
    var pending = {};
    flowIds.forEach(function (flowId) {
      var project = world.flowProject[flowId];
      if (!project || world.runs[flowId]) {
        return;
      }
      var record = ensureProjectRuns(project);
      if (record.runs) {
        world.runs[flowId] = record.runs[flowId] || [];
      } else {
        pending[flowId] = record.loading ? "reading the runs of " + project + "…" : record.error;
      }
    });
    return pending;
  }

  function instant(value) {
    var parsed = value ? new Date(value).getTime() : NaN;
    return isNaN(parsed) ? null : parsed;
  }

  function delivered(run) {
    return !!RUN_DELIVERED_OUTCOMES[run.outcome] && instant(run.ended_at) !== null;
  }

  /* The flows on one side of a flow whose runs move data: the writers of
     what it reads (up), or the readers of what it writes (down), looking
     through views. A structure nothing writes is reported, not dropped. */
  function dataNeighbours(world, flowId, direction) {
    var flows = [];
    var unresolved = [];
    var seen = {};
    seen[flowId] = true;
    function visit(id, through) {
      var structures = (direction === "up" ? world.reads[id] : world.writes[id]) || [];
      structures.forEach(function (structureId) {
        var next = (direction === "up" ? world.writers[structureId] : world.readers[structureId]) || [];
        // Upstream, a structure nothing writes; downstream, a view nothing
        // reads: what is past it is out of this site's reach.
        if (!next.length && (direction === "up" || through.length)) {
          unresolved.push({ structure: structureId, through: through });
        }
        next.forEach(function (other) {
          if (seen[other]) {
            return;
          }
          seen[other] = true;
          if (world.views[other]) {
            visit(other, through.concat([other]));
            return;
          }
          flows.push({ flow: other, through: through, structure: structureId });
        });
      });
    }
    visit(flowId, []);
    flows.sort(function (a, b) {
      return compareText(a.flow, b.flow);
    });
    return { flows: flows, unresolved: unresolved };
  }

  /* The runs of a flow that delivered data, as {run, ended, position},
     oldest end first. Runs ending at the same instant keep the order they
     are listed in, so a lookup picks the same one a scan of the list would. */
  function deliveredIndex(runs) {
    return (runs || [])
      .filter(delivered)
      .map(function (run, position) {
        return { run: run, ended: instant(run.ended_at), position: position };
      })
      .sort(function (a, b) {
        return a.ended - b.ended || a.position - b.position;
      });
  }

  /* The first position of `index` whose run ended after `moment`, or its
     length when none did: a binary search, as a flow may hold 1000 runs. */
  function firstEndedAfter(index, moment) {
    var low = 0;
    var high = index.length;
    while (low < high) {
      var middle = (low + high) >> 1;
      if (index[middle].ended > moment) {
        high = middle;
      } else {
        low = middle + 1;
      }
    }
    return low;
  }

  /* The delivered-run index of each flow, built once per lineage: a lineage
     looks the same flow's runs up once per run of its neighbour. */
  function deliveredIndexes(world) {
    var indexes = {};
    return function (flowId) {
      if (!indexes[flowId]) {
        indexes[flowId] = deliveredIndex(world.runs[flowId]);
      }
      return indexes[flowId];
    };
  }

  /* The runs of an upstream flow that `run` read from, newest first, each
     with the rule that found it. `index` is `deliveredIndex(upstreamRuns)`,
     built here when the caller has none. */
  function runsReadBy(run, upstreamRuns, index) {
    var from = instant(run.pull_from);
    var to = instant(run.pull_to);
    var started = instant(run.started_at);
    var items = index || deliveredIndex(upstreamRuns);
    var matched = [];
    if (from !== null && to !== null) {
      for (
        var position = firstEndedAfter(items, from);
        position < items.length && items[position].ended <= to;
        position += 1
      ) {
        matched.push({ run: items[position].run, rule: "window" });
      }
    } else if (started !== null) {
      var last = firstEndedAfter(items, started) - 1;
      // Of the runs ending at the same instant, the first listed wins.
      while (last > 0 && items[last - 1].ended === items[last].ended) {
        last -= 1;
      }
      if (last >= 0) {
        matched.push({ run: items[last].run, rule: "before" });
      }
    }
    var lastWrite = instant(run.previous_layer_last_updated_at);
    matched.forEach(function (item) {
      var begun = instant(item.run.started_at);
      var ended = instant(item.run.ended_at);
      item.lastWrite =
        lastWrite !== null && begun !== null && lastWrite >= begun - 1000 && lastWrite <= ended + 1000;
    });
    return matched.sort(function (a, b) {
      return instant(b.run.ended_at) - instant(a.run.ended_at);
    });
  }

  function findRun(runs, runUid) {
    return (
      (runs || []).filter(function (run) {
        return run.flow_uid === runUid;
      })[0] || null
    );
  }

  /* The execution lineage of one run: the runs it read from and the runs
     that read it, flow by flow, with a reason where none can be told. */
  function executionLineage(world, flowId, runUid) {
    var runs = world.runs[flowId] || [];
    var run = runUid ? findRun(runs, runUid) : runs[0] || null;
    if (!run) {
      return null;
    }
    var up = dataNeighbours(world, flowId, "up");
    var down = dataNeighbours(world, flowId, "down");
    var pending = world.pendingRuns
      ? world.pendingRuns(
          up.flows.concat(down.flows).map(function (neighbour) {
            return neighbour.flow;
          })
        )
      : {};
    var indexFor = deliveredIndexes(world);
    var upstream = up.flows.map(function (neighbour) {
      var theirRuns = world.runs[neighbour.flow];
      var found = theirRuns ? runsReadBy(run, theirRuns, indexFor(neighbour.flow)) : [];
      return {
        flow: neighbour.flow,
        through: neighbour.through,
        runs: found,
        reason: found.length
          ? null
          : pending[neighbour.flow]
            ? pending[neighbour.flow]
            : !theirRuns || !theirRuns.length
            ? "no run of it is stored"
            : instant(run.pull_from) !== null && instant(run.pull_to) !== null
              ? "none of its runs ended inside the window this run read"
              : "none of its stored runs ended before this run started",
      };
    });
    up.unresolved.forEach(function (item) {
      var owner = world.structureOwner[item.structure] || externalOwner(item.structure);
      upstream.push({
        structure: item.structure,
        through: item.through,
        runs: [],
        reason: owner
          ? "written in project " + owner + (projectEntry(owner) ? "" : ", whose runs this site does not read")
          : "no flow of this project writes it",
      });
    });
    var ownIndex = deliveredIndex(runs);
    var downstream = down.flows.map(function (neighbour) {
      var theirRuns = world.runs[neighbour.flow] || [];
      var found = [];
      if (delivered(run)) {
        theirRuns.forEach(function (candidate) {
          runsReadBy(candidate, runs, ownIndex).forEach(function (item) {
            if (item.run.flow_uid === run.flow_uid) {
              found.push({ run: candidate, rule: item.rule, lastWrite: item.lastWrite });
            }
          });
        });
      }
      return {
        flow: neighbour.flow,
        through: neighbour.through,
        runs: found,
        reason: found.length
          ? null
          : !delivered(run)
            ? "this run delivered nothing"
            : pending[neighbour.flow]
              ? pending[neighbour.flow]
              : !theirRuns.length
                ? "no run of it is stored"
                : "none of its stored runs read this one",
      };
    });
    down.unresolved.forEach(function (item) {
      downstream.push({
        structure: item.structure,
        through: item.through.slice(0, -1),
        runs: [],
        reason:
          (siteConfig.projects || []).length > 1
            ? "no flow of the catalog reads it"
            : "no flow of this project reads it; another project may, as a catalog site shows",
      });
    });
    return { flow: flowId, run: run, runs: runs, upstream: upstream, downstream: downstream };
  }

  function runHref(flowId, run) {
    return "#/flow/" + encodeSegment(flowId) + "/run/" + encodeSegment(run.flow_uid);
  }

  function runFlowLink(world, flowId) {
    var project = world.flowProject[flowId];
    var entry = project ? projectEntry(project) : null;
    if (entry) {
      return (
        '<a class="cross-project" href="' +
        entry.href +
        "#/flow/" +
        encodeSegment(flowId) +
        '" title="In ' +
        escapeHtml(entry.title || entry.name) +
        '">' +
        displayId(flowId) +
        "</a>"
      );
    }
    return flowLink(flowId);
  }

  function runChip(world, flowId, item, direction) {
    var run = item.run;
    var project = world.flowProject[flowId];
    var entry = project ? projectEntry(project) : null;
    var href = (entry ? entry.href : "") + runHref(flowId, run);
    var rows = run.rows_written === null || run.rows_written === undefined ? "" : " · " + run.rows_written + " rows";
    var duration = runDurationText(run);
    return (
      '<li><a class="run-chip" href="' +
      href +
      '">' +
      cockpitLib.healthBadge(run.outcome) +
      " " +
      escapeHtml(formatDate(run.started_at)) +
      escapeHtml(duration ? " · " + duration.text + (duration.running ? " so far" : "") : "") +
      escapeHtml(rows) +
      '</a> <span class="rule-chip">' +
      escapeHtml(RUN_RULES[item.rule][direction]) +
      "</span>" +
      (item.lastWrite && direction === "up" ? ' <span class="rule-chip strong">' + escapeHtml(RUN_LAST_WRITE) + "</span>" : "") +
      (item.lastWrite && direction === "down" ? ' <span class="rule-chip strong">it read the latest data this run wrote</span>' : "") +
      "</li>"
    );
  }

  function runPicker(flowId, lineage) {
    var shown = lineage.runs.slice(0, RUN_PICKER_SHOWN);
    if (shown.indexOf(lineage.run) === -1) {
      shown.push(lineage.run);
    }
    var older = lineage.runs.length - RUN_PICKER_SHOWN;
    return (
      '<label class="run-picker">Run <select data-run-picker="' +
      escapeHtml(flowId) +
      '">' +
      shown
        .map(function (run) {
          return (
            '<option value="' +
            escapeHtml(run.flow_uid) +
            '"' +
            (run.flow_uid === lineage.run.flow_uid ? " selected" : "") +
            ">" +
            escapeHtml(formatDate(run.started_at) + " · " + run.outcome) +
            "</option>"
          );
        })
        .join("") +
      (older > 0
        ? "<option disabled>" + older + " older run(s): open them from the runs table</option>"
        : "") +
      "</select></label>"
    );
  }

  /* ------------------------------------------------------- graph drawing */

  /* The execution lineage and the lineage graph are drawn alike, after
     Dagster's asset graph: a box per node with its short name and one line
     of status, a column per level ordered to keep the links short, curved
     links, pan and zoom, a click for the details and a right-click for the
     menu. */
  var GRAPH_NODE_WIDTH = 216;
  var GRAPH_NODE_HEIGHT = 54;
  // A column is as wide as its longest name, so names are read whole; past
  // this width the middle of a name is cut and its tooltip keeps it.
  var GRAPH_NODE_MAX_WIDTH = 520;
  var GRAPH_NAME_X = 16;
  var GRAPH_NAME_END_PAD = 14;
  var GRAPH_NAME_FONT = "600 13px";
  // Where no canvas measures text (the test-suite), a name's width is
  // estimated: the average of nld's lower-case and underscore names.
  var GRAPH_NAME_CHAR_PX = 7.4;
  // The status line holds 30 characters in the narrowest box.
  var GRAPH_STATUS_CHAR_PX = (GRAPH_NODE_WIDTH - 26) / 30;
  var GRAPH_COLUMN_GAP = 84;
  var GRAPH_ROW_GAP = 16;
  var GRAPH_PADDING = 24;
  // A namespace frame: room for its name above its first box, and between two.
  var GRAPH_GROUP_HEADER = 24;
  var GRAPH_GROUP_GAP = 18;
  var GRAPH_GROUP_PAD = 8;
  // Below this scale a box's name cannot be read: a graph opens on its
  // centre instead, and Fit still shows it all.
  var GRAPH_READABLE_SCALE = 0.7;
  var GRAPH_MIN_SCALE = 0.02;
  var GRAPH_MAX_SCALE = 3;
  // The wheel zooms by the size of each event, not by a fixed step: a
  // trackpad or a Magic Mouse sends dozens of small events in one swipe, and
  // a fixed 10 % each made the zoom race. One event zooms by 5 % at most (a
  // mouse notch, about 100 px, or Firefox's three lines); a pinch (ctrlKey,
  // small deltas) counts ten times its pixels.
  var GRAPH_WHEEL_ZOOM_PER_PIXEL = 0.001;
  var GRAPH_WHEEL_ZOOM_MAX_STEP = Math.log(1.05);

  function wheelZoomFactor(event) {
    var unit = event.deltaMode === 1 ? 40 : event.deltaMode === 2 ? 400 : 1;
    var pixels = (Number(event.deltaY) || 0) * unit * (event.ctrlKey ? 10 : 1);
    var step = Math.max(
      -GRAPH_WHEEL_ZOOM_MAX_STEP,
      Math.min(GRAPH_WHEEL_ZOOM_MAX_STEP, -pixels * GRAPH_WHEEL_ZOOM_PER_PIXEL)
    );
    return Math.exp(step);
  }
  var GRAPH_DEPTHS = [0, 1, 2, 3, "all"];
  var GRAPH_DEPTH_CHOICES = [
    [0, "None"],
    [1, "1"],
    [2, "2"],
    [3, "3"],
    ["all", "All"],
  ];
  // The graph being dragged, whichever page draws it.
  var graphDrag = null;

  var graphTextContext;
  var graphNameWidths = {};

  function graphTextMeasure() {
    if (graphTextContext === undefined) {
      graphTextContext = null;
      try {
        var canvas = document.createElement("canvas");
        var context = canvas && typeof canvas.getContext === "function" ? canvas.getContext("2d") : null;
        if (context && typeof context.measureText === "function" && document.body) {
          var family = window.getComputedStyle ? window.getComputedStyle(document.body).fontFamily : "";
          context.font = GRAPH_NAME_FONT + " " + (family || "sans-serif");
          graphTextContext = context;
        }
      } catch (error) {
        graphTextContext = null;
      }
    }
    return graphTextContext;
  }

  /* How wide a box's name is drawn, in pixels. */
  function graphNameWidth(name) {
    var text = String(name === null || name === undefined ? "" : name);
    if (graphNameWidths[text] === undefined) {
      var context = graphTextMeasure();
      graphNameWidths[text] = context ? context.measureText(text).width : text.length * GRAPH_NAME_CHAR_PX;
    }
    return graphNameWidths[text];
  }

  /* The width of a box that shows its name whole, within the bounds. */
  function graphBoxWidth(name) {
    return Math.max(
      GRAPH_NODE_WIDTH,
      Math.min(GRAPH_NODE_MAX_WIDTH, Math.ceil(GRAPH_NAME_X + graphNameWidth(name) + GRAPH_NAME_END_PAD))
    );
  }

  /* A name that does not fit is cut in the middle, to the characters the
     box has room for. */
  function graphFitName(name, width) {
    var text = String(name === null || name === undefined ? "" : name);
    var room = width - GRAPH_NAME_X - GRAPH_NAME_END_PAD;
    var drawn = graphNameWidth(text);
    if (drawn <= room || !text.length) {
      return text;
    }
    return elideMiddle(text, Math.max(8, Math.floor((text.length * room) / drawn)));
  }

  function graphBoxWidthAt(position) {
    return (position && position.width) || GRAPH_NODE_WIDTH;
  }

  /* One box: a name, one line of status with its icon, and a bar in the
     colour of that status. Everything else is in the tooltip and the panel.
     The box takes its column's width, given by the layout. */
  function graphNodeSvg(box, position) {
    var width = graphBoxWidthAt(position);
    var statusChars = Math.floor((width - 26) / GRAPH_STATUS_CHAR_PX);
    var name = String(box.name === null || box.name === undefined ? "" : box.name);
    var shown = graphFitName(name, width);
    return (
      '<g class="' +
      escapeHtml(box.className) +
      '" ' +
      box.attributes +
      ' transform="translate(' +
      position.x +
      "," +
      position.y +
      ')" tabindex="0" role="button" aria-label="' +
      escapeHtml(box.name + ", " + box.line) +
      '"' +
      (box.style ? ' style="' + escapeHtml(box.style) + '"' : "") +
      "><title>" +
      escapeHtml(box.tooltip) +
      "</title>" +
      '<rect class="graph-node-box" width="' +
      width +
      '" height="' +
      GRAPH_NODE_HEIGHT +
      '" rx="8"></rect>' +
      '<rect class="graph-node-bar" width="5" height="' +
      GRAPH_NODE_HEIGHT +
      '" rx="2"></rect>' +
      '<text class="graph-node-name" x="' +
      GRAPH_NAME_X +
      '" y="22">' +
      escapeHtml(shown) +
      "</text>" +
      '<text class="graph-node-status" x="16" y="41"><tspan class="graph-node-icon">' +
      escapeHtml(box.icon) +
      "</tspan> " +
      escapeHtml(elideMiddle(box.line, box.extra ? statusChars - 3 - box.extra.length : statusChars)) +
      "</text>" +
      (box.extra
        ? '<text class="graph-node-extra" x="' +
          (width - 10) +
          '" y="41" text-anchor="end">' +
          escapeHtml(box.extra) +
          "</text>"
        : "") +
      (shown !== name ? graphFullNameSvg(name) : "") +
      (box.chip ? graphNodeChipSvg(box.chip, width) : "") +
      "</g>"
    );
  }

  /* A name cut to fit its box is shown whole over the box while the pointer
     is on it or the box has the focus (styles.css). */
  function graphFullNameSvg(name) {
    return (
      '<g class="graph-node-fullname" aria-hidden="true"><rect x="8" y="4" width="' +
      Math.ceil(graphNameWidth(name) + 2 * (GRAPH_NAME_X - 8)) +
      '" height="26" rx="6"></rect><text x="' +
      GRAPH_NAME_X +
      '" y="22">' +
      escapeHtml(name) +
      "</text></g>"
    );
  }

  /* A link from the right side of one box to the left side of the next. */
  function graphEdgePath(from, to) {
    var x1 = from.x + graphBoxWidthAt(from);
    var y1 = from.y + GRAPH_NODE_HEIGHT / 2;
    var x2 = to.x;
    var y2 = to.y + GRAPH_NODE_HEIGHT / 2;
    var bend = Math.max(36, Math.abs(x2 - x1) / 2);
    return (
      "M" + x1 + " " + y1 + " C" + (x1 + bend) + " " + y1 + " " + (x2 - bend) + " " + y2 + " " + x2 + " " + y2
    );
  }

  function graphArrowDefs(id) {
    return (
      '<defs><marker id="' +
      id +
      '" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">' +
      '<path d="M0 0 L10 5 L0 10 z" class="graph-arrow"></path></marker></defs>'
    );
  }

  /* Columns by level. Each column is ordered so that a box sits near the
     boxes it is linked to (the mean rank of those already placed), the
     members of a group together: `anchor` is the level ordered first and
     the others follow outward from it, or left to right and back without
     one. Columns are centred on the tallest, or set at the top with
     `top`. A group's frame is returned per column. */
  function layeredLayout(nodes, edges, options) {
    var labelOf = options.labelOf;
    var groupOf =
      options.groupOf ||
      function () {
        return null;
      };
    if (!nodes.length) {
      return { positions: {}, frames: [], width: 1, height: 1 };
    }
    var columns = {};
    var levelOf = {};
    nodes.forEach(function (node) {
      (columns[node.level] = columns[node.level] || []).push(node);
      levelOf[node.key] = node.level;
    });
    var levels = Object.keys(columns)
      .map(Number)
      .sort(function (a, b) {
        return a - b;
      });
    var neighbours = {};
    edges.forEach(function (edge) {
      if (levelOf[edge.from] === undefined || levelOf[edge.to] === undefined) {
        return;
      }
      (neighbours[edge.from] = neighbours[edge.from] || []).push(edge.to);
      (neighbours[edge.to] = neighbours[edge.to] || []).push(edge.from);
    });
    levels.forEach(function (level) {
      columns[level].sort(function (a, b) {
        return compareText(groupOf(a) || "", groupOf(b) || "") || compareText(labelOf(a), labelOf(b));
      });
    });
    var rank = {};
    function order(level) {
      var column = columns[level];
      var weight = {};
      column.forEach(function (node, index) {
        var placed = (neighbours[node.key] || []).filter(function (key) {
          return rank[key] !== undefined && levelOf[key] !== level;
        });
        weight[node.key] = placed.length
          ? placed.reduce(function (total, key) {
              return total + rank[key];
            }, 0) / placed.length
          : rank[node.key] !== undefined
            ? rank[node.key]
            : index - (column.length - 1) / 2;
      });
      var groupTotal = {};
      var groupSize = {};
      column.forEach(function (node) {
        var group = groupOf(node);
        if (group !== null) {
          groupTotal[group] = (groupTotal[group] || 0) + weight[node.key];
          groupSize[group] = (groupSize[group] || 0) + 1;
        }
      });
      function blockWeight(node) {
        var group = groupOf(node);
        return group === null ? weight[node.key] : groupTotal[group] / groupSize[group];
      }
      column.sort(function (a, b) {
        return (
          blockWeight(a) - blockWeight(b) ||
          compareText(groupOf(a) || "", groupOf(b) || "") ||
          weight[a.key] - weight[b.key] ||
          compareText(labelOf(a), labelOf(b))
        );
      });
      var offset = (column.length - 1) / 2;
      column.forEach(function (node, index) {
        rank[node.key] = index - offset;
      });
    }
    var anchor = options.anchor;
    var passes = [];
    if (anchor !== undefined && anchor !== null && columns[anchor]) {
      var outward = [anchor]
        .concat(
          levels.filter(function (level) {
            return level > anchor;
          })
        )
        .concat(
          levels
            .filter(function (level) {
              return level < anchor;
            })
            .reverse()
        );
      passes = outward.concat(outward);
    } else {
      passes = levels.concat(levels.slice().reverse()).concat(levels);
    }
    passes.forEach(order);

    var local = {};
    var heights = {};
    var frames = [];
    levels.forEach(function (level) {
      var y = 0;
      var frame = null;
      columns[level].forEach(function (node) {
        var group = groupOf(node);
        if (!frame || group === null || frame.key !== group) {
          if (frame) {
            frame.bottom = y - GRAPH_ROW_GAP + GRAPH_GROUP_PAD;
            y += GRAPH_GROUP_GAP;
            frame = null;
          }
          if (group !== null) {
            frame = { key: group, level: level, top: y };
            frames.push(frame);
            y += GRAPH_GROUP_HEADER;
          }
        }
        local[node.key] = y;
        y += GRAPH_NODE_HEIGHT + GRAPH_ROW_GAP;
      });
      if (frame) {
        frame.bottom = y - GRAPH_ROW_GAP + GRAPH_GROUP_PAD;
      }
      heights[level] = y - GRAPH_ROW_GAP + (frame ? GRAPH_GROUP_PAD : 0);
    });
    var tallest = levels.reduce(function (value, level) {
      return Math.max(value, heights[level]);
    }, GRAPH_NODE_HEIGHT);
    var positions = {};
    var columnX = {};
    var columnTop = {};
    var columnWidth = {};
    var x = GRAPH_PADDING;
    levels.forEach(function (level) {
      columnWidth[level] = columns[level].reduce(function (widest, node) {
        return Math.max(widest, graphBoxWidth(labelOf(node)));
      }, GRAPH_NODE_WIDTH);
      columnX[level] = x;
      x += columnWidth[level] + GRAPH_COLUMN_GAP;
      columnTop[level] = GRAPH_PADDING + (options.top ? 0 : (tallest - heights[level]) / 2);
      columns[level].forEach(function (node) {
        positions[node.key] = {
          x: columnX[level],
          y: columnTop[level] + local[node.key],
          width: columnWidth[level],
        };
      });
    });
    return {
      positions: positions,
      frames: frames.map(function (frame) {
        return {
          key: frame.key,
          x: columnX[frame.level] - GRAPH_GROUP_PAD,
          y: columnTop[frame.level] + frame.top,
          width: columnWidth[frame.level] + 2 * GRAPH_GROUP_PAD,
          height: frame.bottom - frame.top,
        };
      }),
      width: (levels.length ? x - GRAPH_COLUMN_GAP : GRAPH_PADDING + GRAPH_NODE_WIDTH) + GRAPH_PADDING,
      height: tallest + 2 * GRAPH_PADDING,
    };
  }

  /* A row of buttons choosing one value of an option. */
  function graphOptionGroup(label, attribute, key, current, values) {
    return (
      '<span class="graph-option-group" role="group" aria-label="' +
      escapeHtml(label) +
      '"><span class="muted">' +
      escapeHtml(label) +
      "</span>" +
      values
        .map(function (value) {
          var active = String(current) === String(value[0]);
          return (
            '<button type="button" class="' +
            (active ? "active" : "") +
            '" aria-pressed="' +
            active +
            '" ' +
            attribute +
            '="' +
            key +
            '" data-value="' +
            escapeHtml(String(value[0])) +
            '">' +
            escapeHtml(value[1]) +
            "</button>"
          );
        })
        .join("") +
      "</span>"
    );
  }

  function graphZoomButtons(attribute) {
    return (
      '<div class="graph-zoom">' +
      '<button type="button" ' +
      attribute +
      '="in" title="Zoom in" aria-label="Zoom in">+</button>' +
      '<button type="button" ' +
      attribute +
      '="out" title="Zoom out" aria-label="Zoom out">−</button>' +
      '<button type="button" ' +
      attribute +
      '="fit" title="Fit the whole graph" aria-label="Fit the whole graph">Fit</button>' +
      "</div>"
    );
  }

  /* Drag to pan; the wheel and the frame's buttons zoom. A graph keeps its
     view between renders through `view` and `setView`; `reset` opens it
     legible, on its focus when it does not fit. */
  function attachPanZoom(parts) {
    var wrapper = parts.wrapper;
    function frame() {
      var rect = wrapper.getBoundingClientRect ? wrapper.getBoundingClientRect() : null;
      return {
        width: rect && rect.width ? rect.width : parts.drawing.width,
        height: rect && rect.height ? rect.height : parts.drawing.height,
      };
    }
    function apply() {
      var view = parts.view();
      parts.canvas.setAttribute(
        "transform",
        "translate(" + view.x + "," + view.y + ") scale(" + view.scale + ")"
      );
    }
    function zoomBy(factor, x, y) {
      var view = parts.view();
      var next = Math.min(GRAPH_MAX_SCALE, Math.max(GRAPH_MIN_SCALE, view.scale * factor));
      var ratio = next / view.scale;
      parts.setView({ scale: next, x: x - (x - view.x) * ratio, y: y - (y - view.y) * ratio });
      apply();
    }
    if (parts.reset || !parts.view()) {
      parts.setView(initialGraphView(frame(), parts.drawing, GRAPH_READABLE_SCALE));
    }
    apply();
    parts.svg.addEventListener(
      "wheel",
      function (event) {
        event.preventDefault();
        var rect = wrapper.getBoundingClientRect();
        zoomBy(wheelZoomFactor(event), event.clientX - rect.left, event.clientY - rect.top);
      },
      { passive: false }
    );
    // A box whose name is shown whole over it is drawn last, so the name
    // is above the boxes beside it; a focused box keeps its place and focus.
    parts.svg.addEventListener("mouseover", function (event) {
      var node = event.target && event.target.closest ? event.target.closest(".graph-node") : null;
      if (
        node &&
        node.parentNode &&
        node.parentNode.lastChild !== node &&
        node.querySelector(".graph-node-fullname") &&
        !node.contains(document.activeElement)
      ) {
        node.parentNode.appendChild(node);
      }
    });
    parts.svg.addEventListener("mousedown", function (event) {
      if (event.button !== 0) {
        return;
      }
      // The second and third press of a double or triple click select a
      // word, then the whole frame: a graph has nothing to select. The first
      // press keeps its default, so a box still takes the focus.
      if (event.detail > 1) {
        event.preventDefault();
      }
      graphDrag = {
        x: event.clientX,
        y: event.clientY,
        moved: false,
        view: parts.view,
        apply: apply,
        wrapper: wrapper,
      };
      wrapper.classList.add("panning");
    });
    var buttons = wrapper.querySelectorAll("[" + parts.zoomAttribute + "]");
    for (var index = 0; index < buttons.length; index += 1) {
      buttons[index].addEventListener("click", function (event) {
        var mode = event.currentTarget.getAttribute(parts.zoomAttribute);
        var size = frame();
        if (mode === "fit") {
          parts.setView(initialGraphView(size, parts.drawing, 0));
          apply();
        } else {
          zoomBy(mode === "in" ? 1.25 : 0.8, size.width / 2, size.height / 2);
        }
      });
    }
  }

  /* ----------------------------------------------- execution lineage graph */

  /* The lineage of a run drawn as a graph, level after level: the runs that
     fed it on the left, the runs it fed on the right, each flow a box with
     its name and the status of its run, nothing else. Following a side
     stops where no run can be told. */
  var RUN_GRAPH_STORAGE_KEY = "nld-docs-run-graph";
  var RUN_GRAPH_MAX_LEVELS = 30;
  var RUN_STATUS = {
    succeeded: { label: "Succeeded", icon: "✓" },
    warning: { label: "Warning", icon: "!" },
    failed: { label: "Failed", icon: "✕" },
    running: { label: "Running", icon: "▶" },
    interrupted: { label: "Interrupted", icon: "⊘" },
  };
  // Two levels each way to start with, as Dagster opens an asset's lineage:
  // "All" on a business flow is the whole acquisition behind it.
  var runGraphOptions = { up: 2, down: 2, status: "run" };
  var runGraphView = null;
  var runGraphViewFor = "";
  var runGraphSelected = null;

  function loadRunGraphOptions() {
    try {
      var saved = JSON.parse(window.localStorage.getItem(RUN_GRAPH_STORAGE_KEY) || "{}");
      ["up", "down"].forEach(function (key) {
        if (GRAPH_DEPTHS.indexOf(saved[key]) !== -1) {
          runGraphOptions[key] = saved[key];
        }
      });
      if (saved.status === "run" || saved.status === "latest") {
        runGraphOptions.status = saved.status;
      }
    } catch (error) {
      /* storage is a convenience: the defaults apply */
    }
  }

  function saveRunGraphOptions() {
    try {
      window.localStorage.setItem(RUN_GRAPH_STORAGE_KEY, JSON.stringify(runGraphOptions));
    } catch (error) {
      /* a private window may refuse storage; the choice holds until reload */
    }
  }

  function mergeFoundRuns(target, found) {
    var known = {};
    target.runs.forEach(function (existing) {
      known[existing.run.flow_uid] = known[existing.run.flow_uid] || existing;
    });
    found.forEach(function (item) {
      var existing = known[item.run.flow_uid];
      if (existing) {
        existing.lastWrite = existing.lastWrite || item.lastWrite;
      } else {
        known[item.run.flow_uid] = { run: item.run, rule: item.rule, lastWrite: item.lastWrite };
        target.runs.push(known[item.run.flow_uid]);
      }
    });
    target.runs.sort(function (a, b) {
      return (instant(b.run.ended_at) || 0) - (instant(a.run.ended_at) || 0);
    });
  }

  /* The flows on each side of a run, `depthUp` and `depthDown` levels away
     (0: none, "all": as far as runs can be told), each with the runs of it
     this lineage went through. A flow reached twice keeps the nearest level. */
  function executionGraph(world, flowId, runUid, depthUp, depthDown) {
    var ownRuns = world.runs[flowId] || [];
    var run = runUid ? findRun(ownRuns, runUid) : ownRuns[0] || null;
    if (!run) {
      return null;
    }
    var nodes = {};
    var order = [];
    var edges = {};
    function addNode(key, data) {
      if (!nodes[key]) {
        nodes[key] = data;
        order.push(key);
      }
      return nodes[key];
    }
    function addEdge(from, to, through, lastWrite) {
      var key = from + "|" + to;
      var edge = edges[key];
      if (!edge) {
        edge = edges[key] = { from: from, to: to, through: [], lastWrite: false };
      }
      through.forEach(function (view) {
        if (edge.through.indexOf(view) === -1) {
          edge.through.push(view);
        }
      });
      edge.lastWrite = edge.lastWrite || !!lastWrite;
    }
    var centre = addNode(flowId, {
      key: flowId,
      flow: flowId,
      level: 0,
      centre: true,
      runs: [{ run: run, rule: null, lastWrite: false }],
      reason: null,
    });
    var pending = {};
    var indexFor = deliveredIndexes(world);
    function notePending(flowIds) {
      if (!world.pendingRuns) {
        return;
      }
      var found = world.pendingRuns(flowIds);
      Object.keys(found).forEach(function (key) {
        pending[key] = found[key];
      });
    }
    function walk(direction, depth) {
      var frontier = [centre];
      var limit = depth === "all" ? RUN_GRAPH_MAX_LEVELS : depth;
      for (var level = 1; level <= limit && frontier.length; level += 1) {
        var next = [];
        frontier.forEach(function (current) {
          var ours = current.runs.map(function (item) {
            return item.run;
          });
          if (direction === "down") {
            ours = ours.filter(delivered);
          }
          if (!ours.length) {
            return;
          }
          var side = dataNeighbours(world, current.flow, direction);
          notePending(
            side.flows.map(function (neighbour) {
              return neighbour.flow;
            })
          );
          side.flows.forEach(function (neighbour) {
            var theirRuns = world.runs[neighbour.flow] || [];
            var found = [];
            if (direction === "up") {
              ours.forEach(function (reader) {
                found = found.concat(runsReadBy(reader, theirRuns, indexFor(neighbour.flow)));
              });
            } else {
              var uids = {};
              ours.forEach(function (item) {
                uids[item.flow_uid] = true;
              });
              var upstreamRuns = world.runs[current.flow] || [];
              theirRuns.forEach(function (candidate) {
                runsReadBy(candidate, upstreamRuns, indexFor(current.flow)).forEach(function (item) {
                  if (uids[item.run.flow_uid]) {
                    found.push({ run: candidate, rule: item.rule, lastWrite: item.lastWrite });
                  }
                });
              });
            }
            var isNew = !nodes[neighbour.flow];
            var target = addNode(neighbour.flow, {
              key: neighbour.flow,
              flow: neighbour.flow,
              level: direction === "up" ? -level : level,
              runs: [],
              reason: null,
            });
            mergeFoundRuns(target, found);
            if (isNew) {
              next.push(target);
            }
            var lastWrite = found.some(function (item) {
              return item.lastWrite;
            });
            if (direction === "up") {
              addEdge(neighbour.flow, current.key, neighbour.through, lastWrite);
            } else {
              addEdge(current.key, neighbour.flow, neighbour.through, lastWrite);
            }
          });
          side.unresolved.forEach(function (item) {
            var key = "structure:" + item.structure;
            addNode(key, {
              key: key,
              structure: item.structure,
              level: direction === "up" ? -level : level,
              runs: [],
              reason: null,
              edge: true,
            });
            if (direction === "up") {
              addEdge(key, current.key, item.through, false);
            } else {
              addEdge(current.key, key, item.through.slice(0, -1), false);
            }
          });
        });
        frontier = next;
      }
    }
    walk("up", depthUp);
    walk("down", depthDown);
    order.forEach(function (key) {
      var node = nodes[key];
      if (node.structure) {
        var owner = world.structureOwner[node.structure] || externalOwner(node.structure);
        node.reason =
          node.level < 0
            ? owner
              ? "written in project " + owner + (projectEntry(owner) ? "" : ", whose runs this site does not read")
              : "no flow writes it: data enters here"
            : "no flow reads it";
        return;
      }
      if (node.centre || node.runs.length) {
        return;
      }
      var theirRuns = world.runs[node.flow];
      // Beside the run, the reason says what this run read or delivered.
      node.reason = pending[node.flow]
        ? pending[node.flow]
        : !theirRuns || !theirRuns.length
          ? "no run of it is stored"
          : node.level === -1
            ? instant(run.pull_from) !== null && instant(run.pull_to) !== null
              ? "none of its runs ended inside the window this run read"
              : "none of its stored runs ended before this run started"
            : node.level < 0
              ? "no run of it was read by this lineage"
              : node.level === 1
                ? delivered(run)
                  ? "none of its stored runs read this one"
                  : "this run delivered nothing"
                : "none of its runs read this lineage";
    });
    return {
      flow: flowId,
      run: run,
      runs: ownRuns,
      nodes: order.map(function (key) {
        return nodes[key];
      }),
      edges: Object.keys(edges).map(function (key) {
        return edges[key];
      }),
    };
  }

  /* Columns by level, the run in the middle; inside a column, each box sits
     near the boxes it is linked to in the column nearer the centre. */
  function runGraphLayout(graph) {
    return layeredLayout(graph.nodes, graph.edges, { anchor: 0, labelOf: runNodeLabel });
  }

  function runNodeLabel(node) {
    var id = node.flow || node.structure || "";
    var cut = id.lastIndexOf(".");
    return cut === -1 ? id : id.slice(cut + 1);
  }

  /* The run a box speaks for: the one of this lineage, or the flow's latest
     run when the status asked for is the latest one. */
  function runNodeRun(world, node) {
    if (runGraphOptions.status === "latest" && node.flow) {
      var latest = (world.runs[node.flow] || [])[0];
      return latest || null;
    }
    return node.runs.length ? node.runs[0].run : null;
  }

  function relativeAge(value) {
    var at = instant(value);
    if (at === null) {
      return "";
    }
    var seconds = Math.max(0, (Date.now() - at) / 1000);
    if (seconds < 90) {
      return "just now";
    }
    if (seconds < 5400) {
      return Math.round(seconds / 60) + " min ago";
    }
    if (seconds < 129600) {
      return Math.round(seconds / 3600) + " h ago";
    }
    return Math.round(seconds / 86400) + " d ago";
  }

  /* How long a run took, said in seconds, minutes or hours; a run still
     going says how long it has been running. */
  function runDurationText(run) {
    var duration = run ? cockpitLib.runDuration(run, Date.now()) : null;
    return duration ? { text: formatDuration(duration.seconds), running: duration.running } : null;
  }

  function runNodeSvg(world, node, position) {
    var run = runNodeRun(world, node);
    var outcome = run ? run.outcome : "none";
    var status = RUN_STATUS[outcome] || { label: outcome === "none" ? "No run" : outcome, icon: "–" };
    var line = node.structure
      ? node.level < 0
        ? "source"
        : "not read"
      : run
        ? status.label + " · " + relativeAge(run.started_at)
        : "No run";
    var duration = node.structure ? null : runDurationText(run);
    var more =
      runGraphOptions.status === "run" && node.runs.length > 1 ? "+" + (node.runs.length - 1) : "";
    var extra = [duration ? duration.text : "", more].filter(Boolean).join(" ");
    var project = node.flow ? runWorldProject(world, node.flow) : null;
    var tooltip =
      (node.flow ? node.flow : node.structure) +
      (project ? " · " + project : "") +
      (run ? "\n" + status.label + " · started " + formatDate(run.started_at) : "") +
      (duration ? (duration.running ? " · running for " : " · took ") + duration.text : "") +
      (more ? "\n" + more + " other run(s) of this lineage" : "") +
      (node.reason ? "\n" + node.reason : "");
    return graphNodeSvg(
      {
        className:
          "graph-node run-node status-" +
          (node.structure ? "stop" : outcome) +
          (node.centre ? " centre" : "") +
          (runGraphSelected === node.key ? " selected" : ""),
        attributes: 'data-run-node="' + escapeHtml(node.key) + '"',
        name: runNodeLabel(node),
        line: line,
        icon: node.structure ? "◇" : status.icon,
        extra: extra,
        tooltip: tooltip,
        chip: node.structure ? "" : cadenceChipOf(node.flow),
      },
      position
    );
  }

  function runEdgeSvg(edge, positions, world) {
    var from = positions[edge.from];
    var to = positions[edge.to];
    if (!from || !to) {
      return "";
    }
    var external = world && runNodeProject(world, edge.from) !== runNodeProject(world, edge.to);
    return (
      '<path class="graph-edge' +
      (edge.through.length ? " through" : "") +
      (external ? " external" : "") +
      (edge.lastWrite ? " last-write" : "") +
      '" data-run-edge="' +
      escapeHtml(edge.from + "|" + edge.to) +
      '" d="' +
      graphEdgePath(from, to) +
      '" marker-end="url(#run-arrow)"><title>' +
      escapeHtml(
        (edge.through.length ? "through " + edge.through.join(", ") : "read directly") +
          (edge.lastWrite ? "\nwrote the latest data read" : "")
      ) +
      "</title></path>"
    );
  }

  function runWorldProject(world, flowId) {
    var project = world.flowProject[flowId];
    if (!project && isPlatform()) {
      var product = productOf(flowId);
      return product ? product.title || product.name : null;
    }
    if (!project) {
      return null;
    }
    var entry = projectEntry(project);
    return entry ? entry.title || entry.name : project;
  }

  function runGraphToolbar() {
    var option = "data-run-graph-option";
    return (
      '<div class="graph-toolbar run-graph-toolbar">' +
      graphOptionGroup("Upstream", option, "up", runGraphOptions.up, GRAPH_DEPTH_CHOICES) +
      graphOptionGroup("Downstream", option, "down", runGraphOptions.down, GRAPH_DEPTH_CHOICES) +
      graphOptionGroup("Status", option, "status", runGraphOptions.status, [
        ["run", "Of this lineage"],
        ["latest", "Latest run"],
      ]) +
      "</div>"
    );
  }

  function runGraphDetail(world, graph) {
    var node = graph.nodes.filter(function (item) {
      return item.key === runGraphSelected;
    })[0];
    if (!node) {
      return '<p class="muted">Click a box for its runs; right-click it for its menu.</p>';
    }
    if (node.structure) {
      return (
        '<div class="run-lineage-name">' +
        structureLink(node.structure) +
        '</div><p class="muted">' +
        escapeHtml(node.reason || "") +
        "</p>"
      );
    }
    var direction = node.level < 0 ? "up" : "down";
    return (
      '<div class="run-lineage-name">' +
      runFlowLink(world, node.flow) +
      (runWorldProject(world, node.flow) ? ' <span class="muted">' + escapeHtml(runWorldProject(world, node.flow)) + "</span>" : "") +
      "</div>" +
      (node.centre
        ? '<p class="muted">The run this lineage is drawn for.</p>'
        : node.runs.length
          ? '<ul class="run-lineage-runs">' +
            node.runs
              .slice(0, RUN_LINEAGE_SHOWN)
              .map(function (found) {
                return runChip(world, node.flow, found, direction);
              })
              .join("") +
            "</ul>" +
            (node.runs.length > RUN_LINEAGE_SHOWN
              ? '<div class="muted">and ' + (node.runs.length - RUN_LINEAGE_SHOWN) + " earlier run(s)</div>"
              : "")
          : '<p class="muted">' + escapeHtml(node.reason || "") + "</p>")
    );
  }

  function runGraphSvg(world, graph, layout) {
    return (
      '<div class="graph-wrapper run-graph-wrapper" id="run-graph-wrapper" style="height:' +
      Math.round(Math.min(640, Math.max(300, layout.height + 40))) +
      'px"><svg class="graph-svg run-graph" id="run-graph-svg" data-width="' +
      layout.width +
      '" data-height="' +
      layout.height +
      '" data-centre-x="' +
      (layout.positions[graph.flow].x + graphBoxWidthAt(layout.positions[graph.flow]) / 2) +
      '" data-centre-y="' +
      (layout.positions[graph.flow].y + GRAPH_NODE_HEIGHT / 2) +
      '" role="img" aria-label="Execution lineage graph">' +
      graphArrowDefs("run-arrow") +
      '<g id="run-graph-canvas">' +
      graph.edges
        .map(function (edge) {
          return runEdgeSvg(edge, layout.positions, world);
        })
        .join("") +
      runScheduleBadges(graph, layout.positions) +
      graph.nodes
        .map(function (node) {
          return runNodeSvg(world, node, layout.positions[node.key]);
        })
        .join("") +
      "</g></svg>" +
      graphZoomButtons("data-run-zoom") +
      "</div>"
    );
  }

  /* --------------------------------------------------------- context menu */

  /* A menu opened by a right-click on a box of a graph: what can be done
     with that flow or structure from here. */
  var contextMenu = null;

  function closeContextMenu() {
    if (contextMenu && contextMenu.parentNode) {
      contextMenu.parentNode.removeChild(contextMenu);
    }
    contextMenu = null;
  }

  function openContextMenu(x, y, title, items) {
    closeContextMenu();
    if (!document.body || typeof document.createElement !== "function") {
      return;
    }
    var menu = document.createElement("div");
    menu.className = "context-menu";
    menu.setAttribute("role", "menu");
    menu.innerHTML =
      '<div class="context-menu-title">' +
      escapeHtml(title) +
      "</div>" +
      items
        .map(function (item, index) {
          if (item.separator) {
            return '<div class="context-menu-separator" role="separator"></div>';
          }
          return (
            '<button type="button" role="menuitem" data-menu-index="' +
            index +
            '"' +
            (item.disabled ? ' disabled aria-disabled="true"' : "") +
            (item.hint ? ' title="' + escapeHtml(item.hint) + '"' : "") +
            ">" +
            escapeHtml(item.label) +
            "</button>"
          );
        })
        .join("");
    document.body.appendChild(menu);
    var width = menu.offsetWidth || 220;
    var height = menu.offsetHeight || 200;
    menu.style.left = Math.max(4, Math.min(x, window.innerWidth - width - 4)) + "px";
    menu.style.top = Math.max(4, Math.min(y, window.innerHeight - height - 4)) + "px";
    contextMenu = menu;
    var buttons = menu.querySelectorAll("button:not([disabled])");
    menu.addEventListener("click", function (event) {
      var button = event.target.closest ? event.target.closest("button[data-menu-index]") : null;
      if (!button || button.disabled) {
        return;
      }
      var item = items[Number(button.getAttribute("data-menu-index"))];
      closeContextMenu();
      if (item.href) {
        if (item.href.charAt(0) === "#") {
          window.location.hash = item.href;
        } else {
          window.location.href = item.href;
        }
      } else if (item.action) {
        item.action();
      }
    });
    menu.addEventListener("keydown", function (event) {
      var list = Array.prototype.slice.call(buttons);
      var index = list.indexOf(document.activeElement);
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        var step = event.key === "ArrowDown" ? 1 : -1;
        list[(index + step + list.length) % list.length].focus();
      } else if (event.key === "Escape") {
        closeContextMenu();
      }
    });
    if (buttons.length) {
      buttons[0].focus();
    }
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text);
    }
  }

  var PLAN_RUN_HINT =
    "Not available yet: the documentation reads the state only.";

  /* Where a flow's page is, here or in the product declaring it. */
  function flowHrefFor(world, flowId) {
    var project = world && world.flowProject ? world.flowProject[flowId] : null;
    var entry = project ? projectEntry(project) : null;
    return (entry ? entry.href : "") + "#/flow/" + encodeSegment(flowId);
  }

  function flowMenuItems(world, flowId, run) {
    var project = world && world.flowProject ? world.flowProject[flowId] : null;
    var entry = project ? projectEntry(project) : null;
    var prefix = entry ? entry.href : "";
    var items = [{ label: entry ? "View flow details in " + (entry.title || entry.name) : "View flow details", href: flowHrefFor(world, flowId) }];
    if (run) {
      items.push({ label: "Execution lineage of this run", href: prefix + runHref(flowId, run) });
    }
    items.push({ label: "Show in the lineage graph", href: prefix + "#/lineage/" + encodeSegment("flow:" + flowId) });
    var product = !entry && isPlatform() ? productOf(flowId) : null;
    if (product) {
      items.push({ label: "Open in " + (product.title || product.name), href: product.href + "#/flow/" + encodeSegment(flowId) });
    }
    items.push({ separator: true });
    items.push({ label: "Copy the flow id", action: function () { copyText(flowId); } });
    items.push({ separator: true });
    items.push({ label: "Plan a run…", disabled: true, hint: PLAN_RUN_HINT });
    return items;
  }

  function structureMenuItems(structureId) {
    var href = structureHref(structureId);
    var items = [];
    if (href) {
      items.push({ label: "View structure details", href: href });
      if (href.charAt(0) === "#") {
        items.push({ label: "Show its model", href: href + "/model" });
      }
    }
    items.push({ label: "Show in the lineage graph", href: "#/lineage/" + encodeSegment("structure:" + structureId) });
    var product = isPlatform() ? productOf(structureId) : null;
    if (product) {
      items.push({ label: "Open in " + (product.title || product.name), href: product.href + "#/structure/" + encodeSegment(structureId) });
    }
    items.push({ separator: true });
    items.push({ label: "Copy the structure id", action: function () { copyText(structureId); } });
    return items;
  }

  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("mousedown", function (event) {
      if (contextMenu && !contextMenu.contains(event.target)) {
        closeContextMenu();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        closeContextMenu();
      }
    });
    window.addEventListener("hashchange", closeContextMenu);
    window.addEventListener("mousemove", function (event) {
      if (!graphDrag || graphDrag.done) {
        return;
      }
      var deltaX = event.clientX - graphDrag.x;
      var deltaY = event.clientY - graphDrag.y;
      if (Math.abs(deltaX) + Math.abs(deltaY) > 2) {
        graphDrag.moved = true;
      }
      // The drawing is in pixels: a pixel dragged is a pixel moved.
      var view = graphDrag.view();
      view.x += deltaX;
      view.y += deltaY;
      graphDrag.x = event.clientX;
      graphDrag.y = event.clientY;
      graphDrag.apply();
    });
    window.addEventListener("mouseup", function () {
      if (graphDrag && !graphDrag.done) {
        var ending = graphDrag;
        ending.done = true;
        ending.wrapper.classList.remove("panning");
        // The click that ends a drag comes after this: it still sees `moved`.
        window.setTimeout(function () {
          if (graphDrag === ending) {
            graphDrag = null;
          }
        }, 0);
      }
    });
  }

  /* Pan, zoom, select, follow and the menu of the boxes of the graph. */
  function attachRunGraph(route, world, graph) {
    var svg = document.getElementById ? document.getElementById("run-graph-svg") : null;
    var canvas = document.getElementById ? document.getElementById("run-graph-canvas") : null;
    var wrapper = document.getElementById ? document.getElementById("run-graph-wrapper") : null;
    if (!svg || !canvas || !wrapper || typeof svg.addEventListener !== "function") {
      return;
    }
    var drawing = {
      width: Number(svg.getAttribute("data-width")) || 1,
      height: Number(svg.getAttribute("data-height")) || 1,
      focusX: svg.getAttribute("data-centre-x"),
      focusY: svg.getAttribute("data-centre-y"),
    };
    var drawingKey = location.hash + "|" + drawing.width + "x" + drawing.height;
    var reset = drawingKey !== runGraphViewFor;
    runGraphViewFor = drawingKey;
    attachPanZoom({
      svg: svg,
      canvas: canvas,
      wrapper: wrapper,
      drawing: drawing,
      reset: reset,
      zoomAttribute: "data-run-zoom",
      view: function () {
        return runGraphView;
      },
      setView: function (view) {
        runGraphView = view;
      },
    });

    var byKey = {};
    graph.nodes.forEach(function (node) {
      byKey[node.key] = node;
    });
    function select(key) {
      runGraphSelected = runGraphSelected === key ? null : key;
      var boxes = svg.querySelectorAll("[data-run-node]");
      for (var item = 0; item < boxes.length; item += 1) {
        var own = boxes[item].getAttribute("data-run-node") === runGraphSelected;
        boxes[item].classList[own ? "add" : "remove"]("selected");
      }
      var paths = svg.querySelectorAll("[data-run-edge]");
      for (var path = 0; path < paths.length; path += 1) {
        var ends = paths[path].getAttribute("data-run-edge").split("|");
        var lit = runGraphSelected && (ends[0] === runGraphSelected || ends[1] === runGraphSelected);
        paths[path].classList[lit ? "add" : "remove"]("lit");
      }
      var detail = document.getElementById("run-graph-detail");
      if (detail) {
        detail.innerHTML = runGraphDetail(world, graph);
      }
    }
    function follow(node) {
      if (node.structure) {
        var href = structureHref(node.structure);
        if (href) {
          if (href.charAt(0) === "#") {
            window.location.hash = href;
          } else {
            window.location.href = href;
          }
        }
        return;
      }
      var run = runNodeRun(world, node);
      var project = world.flowProject[node.flow];
      var entry = project ? projectEntry(project) : null;
      var target = run ? runHref(node.flow, run) : "#/flow/" + encodeSegment(node.flow);
      if (entry) {
        window.location.href = entry.href + target;
      } else {
        window.location.hash = target;
      }
    }
    function menu(node, x, y) {
      if (node.structure) {
        openContextMenu(x, y, runNodeLabel(node), structureMenuItems(node.structure));
        return;
      }
      var items = flowMenuItems(world, node.flow, runNodeRun(world, node));
      items.splice(items.length - 3, 0,
        { label: "Show only what fed it", action: function () { focusSide(node, "up"); } },
        { label: "Show only what it fed", action: function () { focusSide(node, "down"); } }
      );
      openContextMenu(x, y, runNodeLabel(node), items);
    }
    function focusSide(node, direction) {
      var run = runNodeRun(world, node);
      runGraphOptions.up = direction === "up" ? "all" : 0;
      runGraphOptions.down = direction === "down" ? "all" : 0;
      saveRunGraphOptions();
      if (node.centre || !run) {
        render();
        return;
      }
      follow(node);
    }
    var boxes = svg.querySelectorAll("[data-run-node]");
    for (var box = 0; box < boxes.length; box += 1) {
      (function (element) {
        var node = byKey[element.getAttribute("data-run-node")];
        element.addEventListener("click", function () {
          if (graphDrag && graphDrag.moved) {
            return;
          }
          select(node.key);
        });
        element.addEventListener("dblclick", function () {
          follow(node);
        });
        element.addEventListener("contextmenu", function (event) {
          event.preventDefault();
          menu(node, event.clientX, event.clientY);
        });
        element.addEventListener("keydown", function (event) {
          if (event.key === "Enter") {
            select(node.key);
          } else if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
            event.preventDefault();
            var rect = element.getBoundingClientRect();
            menu(node, rect.left + 12, rect.bottom);
          }
        });
      })(boxes[box]);
    }
  }

  var runGraphSelectedFor = "";
  var runGraphDrawn = null;

  function executionLineageCard(flowId, runUid) {
    runGraphDrawn = null;
    if (!liveState) {
      return "";
    }
    var world = runWorld();
    world.pendingRuns = function (flowIds) {
      return addOtherProjectRuns(world, flowIds);
    };
    var lineage = executionLineage(world, flowId, runUid);
    if (!lineage) {
      return "";
    }
    var run = lineage.run;
    if (runGraphSelectedFor !== flowId + "|" + run.flow_uid) {
      runGraphSelectedFor = flowId + "|" + run.flow_uid;
      runGraphSelected = null;
    }
    var summary =
      cockpitLib.healthBadge(run.outcome) +
      " started " +
      escapeHtml(formatDate(run.started_at)) +
      (run.period_key ? " · period " + escapeHtml(run.period_key) : "") +
      (run.pull_from || run.pull_to
        ? " · read " + escapeHtml(formatDate(run.pull_from)) + " → " + escapeHtml(formatDate(run.pull_to))
        : " · read everything (" + escapeHtml(run.data_load_strategy || "no window") + ")") +
      (run.rows_written === null || run.rows_written === undefined
        ? ""
        : " · " + escapeHtml(String(run.rows_written)) + " rows written");
    var graph = executionGraph(world, flowId, run.flow_uid, runGraphOptions.up, runGraphOptions.down);
    runGraphDrawn = { world: world, graph: graph };
    var body =
      runGraphSvg(world, graph, runGraphLayout(graph)) +
      '<div class="graph-detail run-graph-detail" id="run-graph-detail">' +
      runGraphDetail(world, graph) +
      "</div>";
    return (
      '<section class="card" id="execution-lineage"><div class="card-head"><h2>Execution lineage</h2>' +
      runPicker(flowId, lineage) +
      "</div>" +
      '<p class="run-graph-summary">' +
      summary +
      "</p>" +
      runGraphToolbar() +
      body +
      '<p class="muted model-help">No run records the run it read from: each link is inferred from the times the runs recorded. ' +
      "A run that read a window read the upstream runs that ended inside it; a run that read everything read the latest " +
      "upstream run to end before it started. Views move no data, so the lineage looks through them (dashed links). " +
      "Click a box for its runs, double-click it to follow its own lineage, right-click it for its menu.</p>" +
      "</section>"
    );
  }

  function attachRunLineage(route) {
    if (route.name !== "flow") {
      return;
    }
    var select = contentEl.querySelector ? contentEl.querySelector("[data-run-picker]") : null;
    if (select && typeof select.addEventListener === "function") {
      select.addEventListener("change", function () {
        window.location.hash = runHref(select.getAttribute("data-run-picker"), { flow_uid: select.value });
      });
    }
    var options = contentEl.querySelectorAll ? contentEl.querySelectorAll("[data-run-graph-option]") : [];
    for (var index = 0; index < options.length; index += 1) {
      options[index].addEventListener("click", function (event) {
        var button = event.currentTarget;
        var key = button.getAttribute("data-run-graph-option");
        var value = button.getAttribute("data-value");
        runGraphOptions[key] = key === "up" || key === "down" ? (value === "all" ? "all" : Number(value)) : value;
        saveRunGraphOptions();
        var x = window.scrollX;
        var y = window.scrollY;
        render();
        window.scrollTo(x, y);
      });
    }
    var more = contentEl.querySelectorAll ? contentEl.querySelectorAll("[data-runs-more]") : [];
    for (var position = 0; position < more.length; position += 1) {
      more[position].addEventListener("click", function (event) {
        var button = event.currentTarget;
        flowRunsShown[button.getAttribute("data-runs-more")] = Number(button.getAttribute("data-runs-next"));
        var x = window.scrollX;
        var y = window.scrollY;
        render();
        window.scrollTo(x, y);
      });
    }
    if (runGraphDrawn) {
      attachRunGraph(route, runGraphDrawn.world, runGraphDrawn.graph);
    }
    if (route.params[1] === "run") {
      var card = document.getElementById ? document.getElementById("execution-lineage") : null;
      if (card && typeof card.scrollIntoView === "function" && runGraphScrolledFor !== location.hash) {
        runGraphScrolledFor = location.hash;
        card.scrollIntoView({ block: "start" });
      }
    }
  }

  var runGraphScrolledFor = "";
  /* How many runs each flow's runs table lists, once "Show more" was used. */
  var flowRunsShown = {};

  function pageFlow(flowId, runUid) {
    var flow = flowById[flowId];
    if (!flow) {
      return notFound("flow", flowId);
    }

    var predecessorRows = (flow.predecessors || []).map(function (predecessor) {
      return [
        escapeHtml(predecessor.name),
        structureLink(predecessor.full_path),
        escapeHtml(predecessor.role || ""),
        escapeHtml(predecessor.key_field || ""),
      ];
    });

    var scheduleRows = (flow.schedules || []).map(function (schedule) {
      return [
        escapeHtml(schedule.environment),
        schedule.enabled ? '<span class="badge ok">enabled</span>' : '<span class="badge">disabled</span>',
        escapeHtml(schedule.trigger_kind || "—"),
        schedule.cron ? "<code class='inline'>" + escapeHtml(schedule.cron) + "</code>" : "—",
        escapeHtml((schedule.predecessors || []).join(", ") || "—"),
        resolvedPredecessors(schedule),
        escapeHtml(schedule.frequency ? schedule.frequency.value : "—"),
        schedule.max_attempts
          ? '<span title="' +
            escapeHtml(schedule.max_attempts_origin || "") +
            '">' +
            escapeHtml(schedule.max_attempts) +
            "</span>"
          : "—",
        keyValueChips(schedule.params) || "—",
      ];
    });

    var lineageRows = Object.keys(flow.field_lineage || {})
      .sort()
      .map(function (target) {
        var lineage = flow.field_lineage[target];
        var origin =
          typeof lineage === "string"
            ? lineage
            : (lineage && (lineage.origin || lineage.expression)) ||
              JSON.stringify(lineage);
        return [escapeHtml(target), "<code class='inline'>" + escapeHtml(origin) + "</code>"];
      });

    return (
      '<div class="breadcrumb"><a href="#/flows">Flows</a> / ' +
      namespaceLink(flow.namespace) +
      "</div>" +
      "<h1>" +
      displayId(flow.node_id) +
      "</h1>" +
      '<p class="page-subtitle">' +
      (flow.description ? escapeHtml(flow.description) : displayId(flow.node_id)) +
      "</p>" +
      documentationBlocks(flow.documentation) +
      card(
        "Definition",
        definitionList([
          ["Target structure", structureLink(flow.target_structure)],
          ["Write strategy", escapeHtml(flow.write_strategy)],
          ["Task", flow.task ? "<code class='inline'>" + escapeHtml(flow.task) + "</code>" : ""],
          ["Task type", escapeHtml(flow.task_type)],
          ["Owner", ownerList(flow.owner ? [flow.owner] : [])],
          ["Graph", lineageLink("flow", flow.node_id)],
        ])
      ) +
      flowScheduleCard(flow) +
      (liveState
        ? cockpitLib.renderFlow(liveState, flow.node_id, Date.now(), {
            runsShown: flowRunsShown[flow.node_id],
          })
        : "") +
      executionLineageCard(flow.node_id, runUid) +
      card("Sources", table(["Name", "Structure", "Role", "Key field"], predecessorRows)) +
      objectCard("Incremental", flow.incremental) +
      sqlCard(flow) +
      (lineageRows.length
        ? card("Field lineage", table(["Target field", "Origin"], lineageRows))
        : "") +
      objectCard("Quality checks", flow.quality_checks) +
      (scheduleRows.length
        ? card(
            "Scheduling",
            table(
              [
                "Environment",
                "State",
                "Trigger",
                "Cron",
                "Declared predecessors",
                "Resolved predecessors",
                "Frequency",
                "Retries",
                "Params",
              ],
              scheduleRows
            ) +
              '<p class="muted" style="margin-bottom:0">Resolved predecessors are the tasks the scheduler waits for once the automatic lineage and the declared adjustments are applied. Retries count the first attempt; hover the value for the declaration that set it.</p>'
          )
        : "") +
      ((flow.params || []).length ? card("Parameters", recordsTable(flow.params)) : "") +
      ((flow.variables || []).length ? card("Variables", recordsTable(flow.variables)) : "") +
      sourceCard(flow)
    );
  }

  function resolvedPredecessors(schedule) {
    if (schedule.resolution_error) {
      return (
        '<span class="badge error" title="' +
        escapeHtml(schedule.resolution_error) +
        '">unresolved</span>'
      );
    }
    var items = schedule.resolved_predecessors || [];
    if (!items.length) {
      return "—";
    }
    return items
      .map(function (item) {
        if (item.external) {
          return displayId(item.task_id) + ' <span class="badge">external</span>';
        }
        return item.flow_id ? flowLink(item.flow_id) : displayId(item.task_id);
      })
      .join("<br />");
  }

  /* --------------------------------------------------------- the schedule */

  // The environments the flows' schedules name, sorted: computed once.
  var scheduleEnvironmentNames = null;

  /* The environment the schedules on the graphs are those of: the one the
     live state reads, else the one the site was built for, else the first
     one a schedule names. */
  function siteEnvironment() {
    if (liveState && liveState.environment) {
      return liveState.environment;
    }
    if (snapshot.meta && snapshot.meta.environment) {
      return snapshot.meta.environment;
    }
    if (scheduleEnvironmentNames === null) {
      var names = {};
      (snapshot.flows || []).forEach(function (flow) {
        (flow.schedules || []).forEach(function (schedule) {
          names[schedule.environment] = true;
        });
      });
      scheduleEnvironmentNames = Object.keys(names).sort();
    }
    return scheduleEnvironmentNames[0] || null;
  }

  function flowScheduleOf(flow, environment) {
    return (
      ((flow && flow.schedules) || []).filter(function (schedule) {
        return schedule.environment === environment;
      })[0] || null
    );
  }

  var SCHEDULE_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  var SCHEDULE_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  /* A tick as its wall time in its own timezone, "Sun 29 Mar 03:00": read
     from the ISO string itself, never in the browser's timezone. */
  function scheduleTickLabel(iso) {
    var match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(iso || ""));
    if (!match) {
      return String(iso || "");
    }
    var year = Number(match[1]);
    var month = Number(match[2]);
    var day = Number(match[3]);
    var weekday = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
    return (
      SCHEDULE_WEEKDAYS[weekday] + " " + day + " " + SCHEDULE_MONTHS[month - 1] + " " + match[4] + ":" + match[5]
    );
  }

  var SCHEDULE_RUNS_SHOWN = 5;

  /* The next runs of a flow still to come: those the live state planned
     when it is fresher than the build, else those of the build. */
  function nextRunsOf(flowId, environment) {
    function find(list) {
      return (
        (list || []).filter(function (entry) {
          return entry.flow_id === flowId && entry.environment === environment;
        })[0] || null
      );
    }
    var meta = snapshot.meta || {};
    var entry = null;
    var computedAt = meta.generated_at || null;
    var collectedAt = liveState ? instant(liveState.collected_at) : null;
    if (collectedAt !== null && collectedAt > (instant(meta.generated_at) || 0)) {
      entry = find(liveState.next_runs);
      if (entry) {
        computedAt = liveState.collected_at;
      }
    }
    if (!entry) {
      entry = find(meta.next_runs);
    }
    var now = Date.now();
    var runs = (entry ? entry.runs || [] : [])
      .filter(function (run) {
        return instant(run.tick) > now;
      })
      .slice(0, SCHEDULE_RUNS_SHOWN);
    return { runs: runs, computedAt: computedAt };
  }

  /* The predecessor run one run waits for, in words. */
  function scheduleDependencyText(run, dependency) {
    var who = flowById[dependency.flow_id]
      ? flowLink(dependency.flow_id)
      : '<code class="inline">' + escapeHtml(dependency.task_id) + "</code>";
    if (!dependency.period_key) {
      return "the latest run of " + who;
    }
    if (dependency.tick) {
      var tick = String(dependency.tick);
      var sameDay = tick.slice(0, 10) === String(run.tick).slice(0, 10);
      return "the " + escapeHtml(sameDay ? tick.slice(11, 16) : scheduleTickLabel(tick)) + " run of " + who;
    }
    return "the run of " + who + " for period " + escapeHtml(dependency.period_key);
  }

  var SCHEDULE_DEPENDENCIES_SHOWN = 3;

  function scheduleRunItem(schedule, run) {
    var resolved = schedule.resolved || {};
    var text = escapeHtml(scheduleTickLabel(run.tick) + " · period " + run.period_key);
    var dependencies = run.dependencies || [];
    if (schedule.trigger_kind === "flow" && dependencies.length) {
      var head =
        resolved.rule === "any"
          ? " · after any of "
          : resolved.rule === "at_least"
            ? " · after " + escapeHtml(resolved.min_satisfied) + " of "
            : " · after ";
      text +=
        head +
        dependencies
          .slice(0, SCHEDULE_DEPENDENCIES_SHOWN)
          .map(function (dependency) {
            return scheduleDependencyText(run, dependency);
          })
          .join(", ") +
        (dependencies.length > SCHEDULE_DEPENDENCIES_SHOWN
          ? " and " + (dependencies.length - SCHEDULE_DEPENDENCIES_SHOWN) + " more"
          : "");
    }
    return "<li>" + text + "</li>";
  }

  /* What the schedule of a task says in one sentence: an error, disabled,
     on demand, a calendar another product holds, or the calendar itself. */
  function scheduleSentence(schedule) {
    var environment = schedule.environment;
    var resolved = schedule.resolved;
    if (schedule.resolution_error) {
      return '<span class="badge error">unresolved</span> ' + escapeHtml(schedule.resolution_error);
    }
    if (!schedule.enabled) {
      return escapeHtml("Disabled in " + environment + ": the scheduler does not start it.");
    }
    if (!schedule.trigger_kind) {
      return escapeHtml("On demand: no trigger in " + environment + ".");
    }
    if (!resolved) {
      return "—";
    }
    var external = (schedule.resolved_predecessors || []).filter(function (predecessor) {
      return predecessor.external;
    });
    if (resolved.derived_cadence === "unknown" && external.length) {
      return (
        "Calendar unknown: it waits for a task of another product (" +
        external
          .map(function (predecessor) {
            return '<code class="inline">' + escapeHtml(predecessor.task_id) + "</code>";
          })
          .join(", ") +
        '), whose schedule only the platform documentation (<code class="inline">nld docs catalog build</code>) reads.'
      );
    }
    var text = String(resolved.calendar_text || "");
    return escapeHtml(text.charAt(0).toUpperCase() + text.slice(1));
  }

  function scheduleNextRuns(flow, schedule) {
    var calendar = schedule.resolved && schedule.resolved.calendar;
    if (!calendar) {
      return "";
    }
    var next = nextRunsOf(flow.node_id, schedule.environment);
    return (
      (next.runs.length
        ? '<ul class="schedule-runs">' +
          next.runs
            .map(function (run) {
              return scheduleRunItem(schedule, run);
            })
            .join("") +
          "</ul>"
        : "") +
      '<p class="muted">Times in ' +
      escapeHtml(calendar.timezone) +
      ".</p>" +
      (next.runs.length < 3
        ? '<p class="muted">Computed at ' +
          escapeHtml(formatDate(next.computedAt)) +
          ": rebuild the site or reload the live state for later runs.</p>"
        : "")
    );
  }

  function flowScheduleRows(flow, schedule, several) {
    var environment = schedule.environment;
    var resolved = schedule.resolved;
    var cadence = "";
    if (resolved) {
      cadence =
        escapeHtml(
          "derived " +
            String(resolved.derived_cadence).replace(/_/g, " ") +
            " · declared " +
            (schedule.frequency ? schedule.frequency.value : "not declared")
        ) +
        (resolved.cadence_below_declared
          ? ' <span class="badge warn">below declared</span>' +
            (resolved.cadence_explanation
              ? ' <span class="muted">' + escapeHtml(resolved.cadence_explanation) + "</span>"
              : "")
          : "");
    }
    return [
      ["Task", several && schedule.task_id ? "<code class='inline'>" + escapeHtml(schedule.task_id) + "</code>" : ""],
      ["State", schedule.enabled ? '<span class="badge ok">enabled</span>' : '<span class="badge">disabled</span>'],
      ["Schedule", scheduleSentence(schedule)],
      [
        "Timezone",
        escapeHtml(schedule.timezone || "UTC (no scheduling timezone declared for " + environment + ")"),
      ],
      [
        "Waits for",
        schedule.trigger_kind === "flow" && resolved && resolved.rule_text
          ? escapeHtml(resolved.rule_text)
          : "",
      ],
      ["Cadence", cadence],
      ["Next runs", schedule.enabled ? scheduleNextRuns(flow, schedule) : ""],
    ];
  }

  /* When the flow is expected to run and what it waits for, environment by
     environment, the site's environment first. */
  function flowScheduleCard(flow) {
    var schedules = flow.schedules || [];
    if (!schedules.length) {
      return card(
        "Schedule",
        emptyBlock("No scheduling task declares this flow: it runs only when started by hand.")
      );
    }
    var current = siteEnvironment();
    var names = {};
    schedules.forEach(function (schedule) {
      names[schedule.environment] = true;
    });
    var environments = Object.keys(names)
      .sort()
      .sort(function (left, right) {
        return (left === current ? 0 : 1) - (right === current ? 0 : 1);
      });
    var body = environments
      .map(function (environment) {
        var own = schedules.filter(function (schedule) {
          return schedule.environment === environment;
        });
        return (
          "<h3>" +
          escapeHtml(environment) +
          "</h3>" +
          own
            .map(function (schedule) {
              return definitionList(flowScheduleRows(flow, schedule, own.length > 1));
            })
            .join("")
        );
      })
      .join("");
    var findings = (snapshot.issues || []).filter(function (issue) {
      return issue.kind === "scheduling" && issue.asset === "flow:" + flow.node_id;
    });
    if (findings.length) {
      body +=
        "<h3>Findings</h3><ul>" +
        findings
          .map(function (issue) {
            return '<li><span class="badge warn">warning</span> ' + escapeHtml(issue.message) + "</li>";
          })
          .join("") +
        "</ul>";
    }
    return card("Schedule", body);
  }

  function pageNamespaces() {
    var namespaces = scoped(snapshot.namespaces);
    var rows = namespaces.map(function (namespace) {
      var counts = namespace.entity_counts || {};
      var total = Object.keys(counts).reduce(function (sum, key) {
        return sum + counts[key];
      }, 0);
      return {
        name: namespaceLabel(namespace.namespace),
        namespace: namespace.namespace,
        search: (namespace.documentation || [])
          .map(function (block) {
            return block.content;
          })
          .join(" "),
        cells: [
          namespaceLink(namespace.namespace),
          String(total),
          chips(
            Object.keys(counts)
              .sort()
              .map(function (key) {
                return key + ": " + counts[key];
              })
          ),
          namespace.documentation && namespace.documentation.length
            ? '<span class="badge ok">documented</span>'
            : "",
        ],
      };
    });
    return (
      "<h1>Namespaces</h1>" +
      '<p class="page-subtitle">' +
      namespaces.length +
      " namespace(s) hold the assets of this project.</p>" +
      filterToolbar(["namespace-table"], { placeholder: "Filter namespaces…" }) +
      card(
        null,
        '<div id="namespace-table">' +
          tableWithMeta(["Namespace", "Assets", "Breakdown", "Docs"], rows) +
          "</div>"
      )
    );
  }

  function pageNamespace(namespace) {
    var summary = namespaceByName[namespace];
    var structures = (snapshot.structures || []).filter(function (structure) {
      return structure.namespace === namespace;
    });
    var flows = (snapshot.flows || []).filter(function (flow) {
      return flow.namespace === namespace;
    });

    return (
      '<div class="breadcrumb"><a href="#/namespaces">Namespaces</a></div>' +
      "<h1>" +
      escapeHtml(namespaceLabel(namespace)) +
      "</h1>" +
      (summary ? documentationBlocks(summary.documentation) : "") +
      filterToolbar(["ns-structures", "ns-flows", "ns-others"], {
        placeholder: "Filter the assets of this namespace…",
      }) +
      card(
        "Structures (" + structures.length + ")",
        '<div id="ns-structures">' +
          tableWithMeta(
            ["Name", "Type", "Fields", "Description"],
            structures.map(function (structure) {
              var description = structure.short_description || structure.description || "";
              return {
                name: structure.name,
                namespace: structure.namespace,
                search: description,
                cells: [
                  '<a href="#/structure/' +
                    encodeSegment(structure.node_id) +
                    '">' +
                    escapeHtml(structure.name) +
                    "</a>",
                  escapeHtml(structure.structure_type),
                  String((structure.fields || []).length),
                  escapeHtml(description),
                ],
              };
            })
          ) +
          "</div>"
      ) +
      card(
        "Flows (" + flows.length + ")",
        '<div id="ns-flows">' +
          tableWithMeta(
            ["Name", "Target", "Strategy", "Description"],
            flows.map(function (flow) {
              return {
                name: flow.name,
                namespace: flow.namespace,
                search: [flow.target_structure || "", flow.description || ""].join(" "),
                cells: [
                  '<a href="#/flow/' + encodeSegment(flow.node_id) + '">' + escapeHtml(flow.name) + "</a>",
                  structureLink(flow.target_structure),
                  escapeHtml(flow.write_strategy || "—"),
                  escapeHtml(flow.description || ""),
                ],
              };
            })
          ) +
          "</div>"
      ) +
      card(
        "Other assets",
        '<div id="ns-others">' +
          tableWithMeta(
            ["Entity type", "Name", "Description"],
            Object.keys(entitiesByType)
              .sort()
              .reduce(function (rows, entityType) {
                (entitiesByType[entityType] || []).forEach(function (entity) {
                  if (entity.namespace !== namespace) {
                    return;
                  }
                  rows.push({
                    name: entity.name,
                    namespace: entity.namespace,
                    kind: entityType,
                    search: [entity.display_name, entity.description || ""].join(" "),
                    cells: [
                      escapeHtml(entity.display_name),
                      '<a href="#/entity/' +
                        encodeSegment(entityType) +
                        "/" +
                        encodeSegment(entity.node_id) +
                        '">' +
                        escapeHtml(entity.name) +
                        "</a>",
                      escapeHtml(entity.description || ""),
                    ],
                  });
                });
                return rows;
              }, [])
          ) +
          "</div>"
      )
    );
  }

  function pageEntities(entityType) {
    var entities = scopedEntities(entitiesByType[entityType]);
    var definition = (snapshot.entity_types || []).filter(function (item) {
      return item.name === entityType;
    })[0];
    var hasUsages = entities.some(function (entity) {
      return (entity.used_by || []).length > 0;
    });
    var rows = entities.map(function (entity) {
      var cells = [
        '<a href="#/entity/' +
          encodeSegment(entityType) +
          "/" +
          encodeSegment(entity.node_id) +
          '">' +
          displayId(entity.node_id) +
          "</a>",
        namespaceLink(entity.namespace),
        escapeHtml(entity.description || ""),
        entity.source_path
          ? "<code class='inline'>" + escapeHtml(entity.source_path) + "</code>"
          : "",
      ];
      if (hasUsages) {
        cells.push(usageCount(entity));
      }
      return {
        name: entity.name,
        namespace: entity.namespace,
        search: [entity.node_id, entity.description || ""].join(" "),
        cells: cells,
      };
    });
    var headers = ["Name", "Namespace", "Description", "Source"];
    if (hasUsages) {
      headers.push("Used by");
    }
    return (
      "<h1>" +
      escapeHtml(definition ? definition.display_name : entityType) +
      "</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(
        entities.length +
          " asset(s)" +
          (definition
            ? " · folder " + definition.folder_name + " · resolved towards " + definition.search_direction
            : "")
      ) +
      "</p>" +
      filterToolbar(["entity-table"], {
        namespaces: namespaceOptions(
          entities.map(function (entity) {
            return entity.namespace;
          })
        ),
      }) +
      card(null, '<div id="entity-table">' + tableWithMeta(headers, rows) + "</div>")
    );
  }

  function usageCount(entity) {
    var usages = entity.used_by || [];
    if (!usages.length) {
      return '<span class="muted">—</span>';
    }
    var structures = {};
    usages.forEach(function (usage) {
      structures[usage.structure_id] = true;
    });
    return (
      Object.keys(structures).length +
      " structure(s)" +
      (usages.some(function (usage) {
        return usage.field_name;
      })
        ? ", " + usages.length + " field(s)"
        : "")
    );
  }

  function usageCard(entity) {
    var usages = entity.used_by || [];
    if (!usages.length) {
      return "";
    }
    return card(
      "Used by (" + usageCount(entity) + ")",
      table(
        ["Structure", "Field", "Via"],
        usages.map(function (usage) {
          return [
            structureLink(usage.structure_id),
            usage.field_name
              ? '<a href="#/structure/' +
                encodeSegment(usage.structure_id) +
                "/field/" +
                encodeSegment(usage.field_name) +
                '">' +
                escapeHtml(usage.field_name) +
                "</a>"
              : "",
            escapeHtml(usage.via || "declared on the structure"),
          ];
        })
      )
    );
  }

  function termsCard(dictionaryNodeId) {
    var terms = termsByDictionary[dictionaryNodeId] || [];
    if (!terms.length) {
      return "";
    }
    return card(
      "Terms (" + terms.length + ")",
      filterToolbar(["terms-table"], { placeholder: "Filter terms, synonyms and translations…" }) +
        '<div id="terms-table">' +
        tableWithMeta(
          ["Term", "Plural", "Description", "Synonyms", "Translations", "Related"],
          terms.map(function (term) {
            var translationNames = (term.translations || []).map(function (translation) {
              return [translation.name].concat(translation.synonyms || []).join(" ");
            });
            return {
              name: term.name,
              namespace: null,
              search: [term.plural || "", term.description || ""]
                .concat(term.synonyms || [])
                .concat(translationNames)
                .join(" "),
              cells: [
                '<strong class="term-anchor" id="term-' +
                  escapeHtml(term.name) +
                  '">' +
                  escapeHtml(term.name) +
                  "</strong>",
                escapeHtml(term.plural || ""),
                escapeHtml(term.description || ""),
                chips(term.synonyms),
                (term.translations || [])
                  .map(function (translation) {
                    return (
                      '<span class="badge accent">' +
                      escapeHtml(translation.language) +
                      "</span> " +
                      escapeHtml(translation.name) +
                      (translation.synonyms && translation.synonyms.length
                        ? ' <span class="muted">(' +
                          escapeHtml(translation.synonyms.join(", ")) +
                          ")</span>"
                        : "")
                    );
                  })
                  .join("<br />"),
                chips(term.related_terms),
              ],
            };
          })
        ) +
        "</div>"
    );
  }

  function pageEntity(entityType, nodeId) {
    var entities = entitiesByType[entityType] || [];
    var entity = entities.filter(function (item) {
      return item.node_id === nodeId;
    })[0];
    if (!entity) {
      return notFound(entityType, nodeId);
    }
    return (
      '<div class="breadcrumb"><a href="#/entities/' +
      encodeSegment(entityType) +
      '">' +
      escapeHtml(entity.display_name) +
      "</a></div>" +
      "<h1>" +
      displayId(entity.node_id) +
      "</h1>" +
      '<p class="page-subtitle">' +
      (entity.description ? escapeHtml(entity.description) : displayId(entity.node_id)) +
      "</p>" +
      documentationBlocks(entity.documentation) +
      card(
        "Definition",
        definitionList([
          ["Entity type", escapeHtml(entity.entity_type)],
          ["Namespace", namespaceLink(entity.namespace)],
          ["Category", escapeHtml(entity.category)],
        ]) + entityAttributes(entity)
      ) +
      (entityType === "business_dictionary" ? termsCard(entity.node_id) : "") +
      usageCard(entity) +
      sourceCard(entity)
    );
  }

  /* Every reachable node with the number of hops it took to get there, so
     the view can be bounded to "two hops upstream" instead of dragging in
     the whole ancestry of a consumer table. */
  function lineageNeighbourhood(lineage, focusId) {
    var upstream = {};
    var downstream = {};
    lineage.edges.forEach(function (edge) {
      (upstream[edge.target] = upstream[edge.target] || []).push(edge.source);
      (downstream[edge.source] = downstream[edge.source] || []).push(edge.target);
    });
    function walk(start, links) {
      var distances = {};
      var queue = [{ key: start, distance: 0 }];
      while (queue.length) {
        var current = queue.shift();
        (links[current.key] || []).forEach(function (next) {
          if (distances[next] !== undefined || next === start) {
            return;
          }
          distances[next] = current.distance + 1;
          queue.push({ key: next, distance: current.distance + 1 });
        });
      }
      return distances;
    }
    return {
      ancestors: walk(focusId, upstream),
      descendants: walk(focusId, downstream),
      directUpstream: upstream[focusId] || [],
      directDownstream: downstream[focusId] || [],
    };
  }

  function lineageNodeLink(node) {
    return node.node_type === "flow" ? flowLink(node.node_id) : structureLink(node.node_id);
  }

  function namespaceHue(namespace) {
    var hash = 0;
    var value = String(namespace || ".");
    for (var index = 0; index < value.length; index += 1) {
      hash = (hash * 31 + value.charCodeAt(index)) % 360;
    }
    return hash;
  }

  function selectOption(value, current, label) {
    return (
      '<option value="' +
      escapeHtml(value) +
      '"' +
      (String(current) === String(value) ? " selected" : "") +
      ">" +
      escapeHtml(label) +
      "</option>"
    );
  }

  /* Focused on a node, the toolbar chooses how far its lineage goes, as the
     execution lineage does; on the whole graph, what is selected and how it
     is grouped. */
  function lineageToolbar(allNamespaces, focus, groupCount, error) {
    var option = "data-lineage-option";
    var show = graphOptionGroup(
      "Show",
      option,
      "structuresOnly",
      lineageOptions.structuresOnly ? "structures" : "all",
      [
        ["all", "Flows and structures"],
        ["structures", "Structures only"],
      ]
    );
    if (focus) {
      return (
        '<div class="graph-toolbar lineage-toolbar">' +
        '<a class="graph-toolbar-link" href="#/lineage" title="Leave the focus: the whole lineage, as selected">' +
        "← Whole lineage</a>" +
        graphOptionGroup("Upstream", option, "up", lineageOptions.up, GRAPH_DEPTH_CHOICES) +
        graphOptionGroup("Downstream", option, "down", lineageOptions.down, GRAPH_DEPTH_CHOICES) +
        show +
        "</div>"
      );
    }
    return (
      '<div class="graph-toolbar lineage-toolbar">' +
      '<input type="search" class="lineage-selection" data-lineage-selection value="' +
      escapeHtml(lineageOptions.selection) +
      '" placeholder="Selection, e.g. 2+namespace:&quot;staging&quot;+1" ' +
      'autocomplete="off" spellcheck="false" />' +
      namespacePicker(
        "data-lineage-namespace",
        allNamespaces,
        selectionNamespacePrefix(lineageOptions.selection),
        "Namespace…"
      ) +
      graphOptionGroup("Group", option, "groupDepth", lineageOptions.groupDepth, [
        [1, "Level 1"],
        [2, "2"],
        [3, "3"],
        [0, "Leaf"],
      ]) +
      (groupCount > 1
        ? '<span class="graph-option-group">' +
          '<button type="button" data-lineage-groups="expand">Unfold all</button>' +
          '<button type="button" data-lineage-groups="collapse">Fold all</button></span>'
        : "") +
      show +
      (error ? '<span class="lineage-error">' + escapeHtml(error) + "</span>" : "") +
      "</div>"
    );
  }

  /* The key to the drawing, built from the same boxes and tokens the graph
     uses. Only what is actually drawn is listed: a project with no missing
     reference should not have to wonder what a red box would have meant. */
  function lineageLegendEntry(label, shape, title) {
    return (
      '<span class="lineage-legend-entry" title="' +
      escapeHtml(title) +
      '">' +
      '<svg width="30" height="16" viewBox="0 0 30 16" aria-hidden="true">' +
      shape +
      "</svg>" +
      escapeHtml(label) +
      "</span>"
    );
  }

  /* A box of the legend: the frame, the bar in `tone` and the icon. */
  function legendBox(tone, icon, frame) {
    return (
      '<rect x="1" y="1" width="28" height="14" rx="3" fill="var(--panel)" stroke="var(--border)"' +
      (frame || "") +
      " />" +
      '<rect x="1" y="1" width="3" height="14" rx="1" fill="' +
      tone +
      '" />' +
      (icon
        ? '<text x="16" y="12" text-anchor="middle" font-size="10" font-weight="700" fill="' +
          tone +
          '">' +
          escapeHtml(icon) +
          "</text>"
        : "")
    );
  }

  var LINEAGE_LEGEND_STATUS = {
    succeeded: "var(--run-succeeded)",
    warning: "var(--run-warning)",
    failed: "var(--run-failed)",
    running: "var(--run-running)",
    interrupted: "var(--run-interrupted)",
  };

  function lineageLegend(present) {
    var entries = [];
    if (present.table) {
      entries.push(lineageLegendEntry("table", legendBox("var(--accent)", "▦"), "A table: the data itself"));
    }
    if (present.view) {
      entries.push(lineageLegendEntry("view", legendBox("var(--accent)", "◫"), "A view: a query over other structures"));
    }
    if (present.flow) {
      entries.push(
        lineageLegendEntry(
          "flow",
          legendBox("var(--text-muted)", "▸"),
          "A flow: what reads structures and writes one; its bar and icon are the status of its latest run"
        )
      );
    }
    Object.keys(RUN_STATUS).forEach(function (outcome) {
      if (present.outcomes[outcome]) {
        entries.push(
          lineageLegendEntry(
            RUN_STATUS[outcome].label.toLowerCase(),
            legendBox(LINEAGE_LEGEND_STATUS[outcome], RUN_STATUS[outcome].icon),
            "A flow whose latest run " + RUN_STATUS[outcome].label.toLowerCase()
          )
        );
      }
    });
    if (present.drift) {
      entries.push(
        lineageLegendEntry(
          "drift",
          legendBox("var(--run-warning)", "▦"),
          "A structure whose deployed definition differs from the repository"
        )
      );
    }
    if (present.group) {
      entries.push(
        lineageLegendEntry(
          "folded namespace",
          legendBox("hsl(210, 60%, 45%)", "▸"),
          "A namespace folded into one box; click it to unfold it"
        )
      );
    }
    if (present.boundary) {
      entries.push(
        lineageLegendEntry(
          "pulled in",
          legendBox("var(--accent)", "", ' stroke-dasharray="4 3"'),
          "Outside the selection, reached by a traversal"
        )
      );
    }
    if (present.external) {
      entries.push(
        lineageLegendEntry(
          "another project",
          legendBox("var(--text-muted)", "↗", ' stroke-dasharray="2 2"'),
          "Declared by another project of the platform"
        )
      );
    }
    if (present.missing) {
      entries.push(
        lineageLegendEntry(
          "undeclared",
          legendBox("var(--error)", "?", ' stroke="var(--error)" stroke-dasharray="5 3"'),
          "Referenced by a flow but declared nowhere"
        )
      );
    }
    if (present.focused) {
      entries.push(
        lineageLegendEntry(
          "focused",
          legendBox("var(--accent)", "", ' stroke="var(--accent)" stroke-width="2"'),
          "The node whose lineage is drawn"
        )
      );
    }
    if (present.via) {
      entries.push(
        lineageLegendEntry(
          "via a flow",
          '<path d="M1,8 C10,8 20,8 29,8" fill="none" stroke="var(--text-muted)" stroke-width="1.5" />',
          "Structures only: hover the link for the flow that produces it"
        )
      );
    }
    var alignments = present.alignmentBadges || {};
    if (present.ruleBadges) {
      entries.push(
        lineageLegendEntry(
          "ANY, ≥ n",
          legendPill("ANY"),
          "The flow starts after any of, or at least n of, its predecessors"
        )
      );
    }
    if (alignments.previous) {
      entries.push(
        lineageLegendEntry("D-1, W-1, M-1", legendPill("D-1"), "Waits for the predecessor's run of the previous period")
      );
    }
    if (alignments.sinceLast) {
      entries.push(lineageLegendEntry("since last", legendPill(""), "Waits for the predecessor's latest run"));
    }
    if (present.cadenceChips) {
      entries.push(lineageLegendEntry("daily · 02:00", legendPill("", "var(--panel-alt)"), "The cadence of the flow"));
    }
    if (present.externalEdges) {
      entries.push(
        lineageLegendEntry(
          "dotted link",
          '<path d="M1,8 C10,8 20,8 29,8" fill="none" stroke="var(--text-muted)" stroke-width="1.5" stroke-dasharray="2 3" />',
          "To or from another product"
        )
      );
    }
    if ((present.ruleBadges || alignments.previous || alignments.sinceLast || present.cadenceChips) && present.scheduleEnvironment) {
      entries.push(
        '<span class="lineage-legend-entry muted">Schedules of environment ' +
          escapeHtml(present.scheduleEnvironment) +
          "</span>"
      );
    }
    if (!entries.length) {
      return "";
    }
    return '<div class="lineage-legend">' + entries.join("") + "</div>";
  }

  /* A badge or a chip of the legend: a pill, with its text when it fits. */
  function legendPill(text, fill) {
    return (
      '<rect x="1" y="2" width="28" height="12" rx="6" fill="' +
      (fill || "var(--panel)") +
      '" stroke="var(--border)" />' +
      (text
        ? '<text x="15" y="11" text-anchor="middle" font-size="8" font-weight="600" fill="var(--text)">' +
          escapeHtml(text) +
          "</text>"
        : "")
    );
  }

  /* ---------------------------------------------------- lineage: grouping */

  function loadLineagePreferences() {
    try {
      var raw = window.localStorage.getItem(LINEAGE_STORAGE_KEY);
      if (!raw) {
        return;
      }
      var stored = JSON.parse(raw);
      if (!stored || typeof stored !== "object") {
        return;
      }
      if (typeof stored.groupDepth === "number") {
        lineageOptions.groupDepth = stored.groupDepth;
      }
      if (stored.collapsedGroups && typeof stored.collapsedGroups === "object") {
        lineageOptions.collapsedGroups = stored.collapsedGroups;
      }
      if (typeof stored.structuresOnly === "boolean") {
        lineageOptions.structuresOnly = stored.structuresOnly;
      }
      ["up", "down"].forEach(function (key) {
        if (GRAPH_DEPTHS.indexOf(stored[key]) !== -1) {
          lineageOptions[key] = stored[key];
        }
      });
    } catch (error) {
      /* a private window loses the preference, and nothing else */
    }
  }

  function saveLineagePreferences() {
    try {
      window.localStorage.setItem(
        LINEAGE_STORAGE_KEY,
        JSON.stringify({
          groupDepth: lineageOptions.groupDepth,
          collapsedGroups: lineageOptions.collapsedGroups,
          structuresOnly: lineageOptions.structuresOnly,
          up: lineageOptions.up,
          down: lineageOptions.down,
        })
      );
    } catch (error) {
      /* storage is a convenience here, never a requirement */
    }
  }

  /* The grouping key is the namespace truncated to `depth` segments counted
     after the selection prefix: descending into clh.business regroups its
     assets on dwh / mart instead of repeating the prefix in every label.
     A depth of 0 means "group on the whole namespace". */
  function namespaceAtDepth(namespace, depth, prefix) {
    var value =
      namespace === null || namespace === undefined || namespace === ""
        ? "."
        : namespace;
    if (value === ".") {
      return ".";
    }
    var base = "";
    var rest = value;
    if (prefix && prefix !== ".") {
      if (value === prefix) {
        return prefix;
      }
      if (value.indexOf(prefix + ".") === 0) {
        base = prefix + ".";
        rest = value.slice(prefix.length + 1);
      }
    }
    var segments = rest.split(".");
    if (!depth || depth >= segments.length) {
      return base + rest;
    }
    return base + segments.slice(0, depth).join(".");
  }

  function groupLabel(groupKey, prefix) {
    if (groupKey === ".") {
      return "root";
    }
    if (prefix && prefix !== "." && groupKey.indexOf(prefix + ".") === 0) {
      return groupKey.slice(prefix.length + 1);
    }
    return groupKey;
  }

  /* A selection that is exactly one namespace clause sets the grouping
     baseline, so the groups of a narrowed graph are its next level down. */
  function selectionNamespacePrefix(selection) {
    var match = /^\s*\d*\+?namespace:"?([A-Za-z0-9_.-]+)"?\+?\d*\s*$/.exec(
      selection || ""
    );
    return match ? match[1] : "";
  }

  function copyLineageNode(node) {
    return {
      key: node.key,
      node_id: node.node_id,
      node_type: node.node_type,
      namespace: node.namespace,
      label: node.label,
      layer: node.layer,
      missing: node.missing,
      external: node.external,
      external_project: node.external_project,
      sublabel: node.sublabel,
      title: node.title,
    };
  }

  function lineageGroups(nodes, depth, prefix) {
    var groups = {};
    nodes.forEach(function (node) {
      var groupKey = namespaceAtDepth(node.namespace, depth, prefix);
      var group = groups[groupKey];
      if (!group) {
        group = { key: groupKey, structures: 0, flows: 0, layers: [] };
        groups[groupKey] = group;
      }
      group[node.node_type === "flow" ? "flows" : "structures"] += 1;
      group.layers.push(node.layer || 0);
    });
    return groups;
  }

  /* Collapsing one group swaps its members for a single node carrying their
     edges, which is what lets a domain stay folded while its neighbour is
     read in detail. Collapsing every group is the platform-level view. */
  function applyGroupCollapse(lineage, groupKeyByNode, groups, prefix) {
    var collapsedKeys = Object.keys(groups).filter(function (key) {
      return lineageOptions.collapsedGroups[key] === true;
    });
    if (!collapsedKeys.length) {
      return lineage;
    }
    var isCollapsed = {};
    collapsedKeys.forEach(function (key) {
      isCollapsed[key] = true;
    });

    var replacement = {};
    var nodes = [];
    lineage.nodes.forEach(function (node) {
      var groupKey = groupKeyByNode[node.key];
      if (isCollapsed[groupKey]) {
        replacement[node.key] = "group:" + groupKey;
        return;
      }
      replacement[node.key] = node.key;
      nodes.push(copyLineageNode(node));
    });
    collapsedKeys.forEach(function (key) {
      var group = groups[key];
      var label = groupLabel(key, prefix);
      var meanLayer = group.layers.length
        ? Math.round(
            group.layers.reduce(function (total, layer) {
              return total + layer;
            }, 0) / group.layers.length
          )
        : 0;
      nodes.push({
        key: "group:" + key,
        node_id: key,
        node_type: "group",
        namespace: key,
        label: "[" + label + "]",
        layer: meanLayer,
        sublabel: group.structures + " structures, " + group.flows + " flows",
        title:
          "[" +
          label +
          "] " +
          group.structures +
          " structure(s), " +
          group.flows +
          " flow(s) - click to expand",
      });
    });

    var seen = {};
    var edges = [];
    lineage.edges.forEach(function (edge) {
      var source = replacement[edge.source];
      var target = replacement[edge.target];
      if (!source || !target || source === target) {
        return;
      }
      var edgeKey = source + " -> " + target;
      if (seen[edgeKey]) {
        return;
      }
      seen[edgeKey] = true;
      edges.push({ source: source, target: target });
    });

    var layers = longestPathLayers(
      nodes.map(function (node) {
        return node.key;
      }),
      edges
    );
    if (layers) {
      nodes.forEach(function (node) {
        node.layer = layers[node.key] || 0;
      });
    }
    return { nodes: nodes, edges: edges };
  }

  /* Table-level lineage: the flows stop being nodes and become the edges
     they already are. A structure feeds another when some flow reads the
     first and writes the second, so the graph reads as the data model
     rather than as the pipeline - and the reader still sees which flow
     carries each link, on the edge itself. */
  function contractFlows(lineage) {
    var upstream = {};
    var downstream = {};
    lineage.edges.forEach(function (edge) {
      (upstream[edge.target] = upstream[edge.target] || []).push(edge.source);
      (downstream[edge.source] = downstream[edge.source] || []).push(edge.target);
    });

    var nodes = lineage.nodes
      .filter(function (node) {
        return node.node_type !== "flow";
      })
      .map(copyLineageNode);

    var viaByEdge = {};
    var order = [];
    lineage.nodes.forEach(function (node) {
      if (node.node_type !== "flow") {
        return;
      }
      (upstream[node.key] || []).forEach(function (source) {
        (downstream[node.key] || []).forEach(function (target) {
          if (source === target) {
            return;
          }
          var edgeKey = source + " -> " + target;
          if (!viaByEdge[edgeKey]) {
            viaByEdge[edgeKey] = { source: source, target: target, via: [] };
            order.push(edgeKey);
          }
          viaByEdge[edgeKey].via.push(node.node_id);
        });
      });
    });
    var edges = order.map(function (edgeKey) {
      return viaByEdge[edgeKey];
    });

    var layers = longestPathLayers(
      nodes.map(function (node) {
        return node.key;
      }),
      edges
    );
    if (layers) {
      nodes.forEach(function (node) {
        node.layer = layers[node.key] || 0;
      });
    }
    return { nodes: nodes, edges: edges };
  }

  /* Returns null when the graph holds a cycle - namespaces routinely depend
     on each other both ways once collapsed - so the caller can fall back to
     the layer the members already had. */
  function longestPathLayers(nodeIds, edges) {
    var incoming = {};
    var outgoing = {};
    nodeIds.forEach(function (id) {
      incoming[id] = 0;
      outgoing[id] = [];
    });
    edges.forEach(function (edge) {
      incoming[edge.target] += 1;
      outgoing[edge.source].push(edge.target);
    });
    var layers = {};
    var queue = nodeIds.filter(function (id) {
      return incoming[id] === 0;
    });
    var visited = 0;
    while (queue.length) {
      var current = queue.shift();
      visited += 1;
      outgoing[current].forEach(function (next) {
        layers[next] = Math.max(layers[next] || 0, (layers[current] || 0) + 1);
        incoming[next] -= 1;
        if (incoming[next] === 0) {
          queue.push(next);
        }
      });
    }
    if (visited !== nodeIds.length) {
      return null;
    }
    return layers;
  }

  /* --------------------------------------------------- lineage: selection */

  function lineageStatusIndex() {
    var index = {};
    if (!liveState) {
      return index;
    }
    function add(key, status) {
      index[key] = index[key] || {};
      index[key][status] = true;
    }
    (liveState.structure_deployments || []).forEach(function (item) {
      var key = "structure:" + item.structure_id;
      add(key, item.drift ? "drift" : "in-sync");
      if (!item.deployed) {
        add(key, "undeployed");
      }
    });
    (liveState.flow_deployments || []).forEach(function (item) {
      var key = "flow:" + item.flow_id;
      add(key, item.drift ? "drift" : "in-sync");
      if (!item.deployed) {
        add(key, "undeployed");
      }
    });
    (liveState.executions || []).forEach(function (item) {
      if (item.outcome === "succeeded" || item.outcome === "warning") {
        add("flow:" + item.flow_id, "ok");
      } else if (item.outcome) {
        add("flow:" + item.flow_id, item.outcome);
      }
    });
    (liveState.sla || []).forEach(function (item) {
      if (item.status === "late") {
        add("flow:" + item.flow_id, "late");
      }
    });
    return index;
  }

  function unquote(value) {
    var trimmed = String(value || "").trim();
    if (
      trimmed.length > 1 &&
      trimmed.charAt(0) === '"' &&
      trimmed.charAt(trimmed.length - 1) === '"'
    ) {
      return trimmed.slice(1, -1);
    }
    return trimmed;
  }

  function lineageOwners(node) {
    if (node.node_type === "flow") {
      var flow = flowById[node.node_id];
      return flow && flow.owner ? [flow.owner] : [];
    }
    var structure = structureById[node.node_id];
    if (!structure) {
      return [];
    }
    return (structure.data_owners || []).concat(structure.technical_owners || []);
  }

  function nodeMatchesClause(node, field, value, extra, statusIndex) {
    var needle = String(value || "").toLowerCase();
    if (field === "namespace") {
      return namespaceMatches(node.namespace, value);
    }
    if (field === "type") {
      return node.node_type === needle;
    }
    if (field === "key") {
      var id = node.node_id.toLowerCase();
      if (needle.charAt(needle.length - 1) === "*") {
        return id.indexOf(needle.slice(0, -1)) === 0;
      }
      return id === needle || id.slice(id.lastIndexOf(".") + 1) === needle;
    }
    if (field === "tag") {
      var tagged = structureById[node.node_id];
      return Boolean(
        tagged &&
          (tagged.tags || []).some(function (tag) {
            return String(tag).toLowerCase() === needle;
          })
      );
    }
    if (field === "owner") {
      return lineageOwners(node).some(function (owner) {
        return (
          String(owner.team || "").toLowerCase().indexOf(needle) !== -1 ||
          String(owner.contact || "").toLowerCase().indexOf(needle) !== -1
        );
      });
    }
    if (field === "property") {
      var withProperties = structureById[node.node_id];
      if (!withProperties || !extra) {
        return false;
      }
      return String((withProperties.properties || {})[extra.key]) === extra.value;
    }
    if (field === "status") {
      var statuses = statusIndex[node.key];
      return Boolean(statuses && statuses[needle]);
    }
    return node.node_id.toLowerCase().indexOf(needle) !== -1;
  }

  function tokenizeSelection(text) {
    var tokens = [];
    var value = String(text || "");
    var index = 0;
    while (index < value.length) {
      var character = value.charAt(index);
      if (/\s/.test(character)) {
        index += 1;
        continue;
      }
      if (character === "(" || character === ")") {
        tokens.push({ type: character });
        index += 1;
        continue;
      }
      var start = index;
      var quoted = false;
      while (index < value.length) {
        var current = value.charAt(index);
        if (current === '"') {
          quoted = !quoted;
          index += 1;
          continue;
        }
        if (!quoted && (/\s/.test(current) || current === "(" || current === ")")) {
          break;
        }
        index += 1;
      }
      var raw = value.slice(start, index);
      var lowered = raw.toLowerCase();
      if (lowered === "and" || lowered === "or" || lowered === "not") {
        tokens.push({ type: lowered });
      } else {
        tokens.push({ type: "atom", value: raw });
      }
    }
    return tokens;
  }

  function buildSelectionContext(lineage) {
    var upstream = {};
    var downstream = {};
    lineage.edges.forEach(function (edge) {
      (upstream[edge.target] = upstream[edge.target] || []).push(edge.source);
      (downstream[edge.source] = downstream[edge.source] || []).push(edge.target);
    });
    return {
      nodes: lineage.nodes,
      upstream: upstream,
      downstream: downstream,
      statusIndex: lineageStatusIndex(),
    };
  }

  function evaluateSelection(selection, context) {
    var tokens = tokenizeSelection(selection);
    var position = 0;

    function peek() {
      return tokens[position] || null;
    }

    function expandFrom(base, links, depth) {
      var reached = {};
      var queue = Object.keys(base).map(function (key) {
        return { key: key, distance: 0 };
      });
      while (queue.length) {
        var current = queue.shift();
        (links[current.key] || []).forEach(function (next) {
          var distance = current.distance + 1;
          if (depth && distance > depth) {
            return;
          }
          if (reached[next]) {
            return;
          }
          reached[next] = true;
          queue.push({ key: next, distance: distance });
        });
      }
      return reached;
    }

    function evaluateAtom(raw) {
      var body = raw;
      var upstreamDepth = null;
      var downstreamDepth = null;
      var prefix = /^(\d*)\+/.exec(body);
      if (prefix) {
        upstreamDepth = prefix[1] === "" ? 0 : Number(prefix[1]);
        body = body.slice(prefix[0].length);
      }
      var suffix = /\+(\d*)$/.exec(body);
      if (suffix) {
        downstreamDepth = suffix[1] === "" ? 0 : Number(suffix[1]);
        body = body.slice(0, body.length - suffix[0].length);
      }

      var field = "";
      var value = body;
      var extra = null;
      var separator = body.indexOf(":");
      if (separator !== -1) {
        field = body.slice(0, separator).toLowerCase();
        value = body.slice(separator + 1);
      }
      if (field === "property") {
        var pair = /^"?([^"=]+)"?="?([^"]*)"?$/.exec(value);
        if (!pair) {
          throw new Error('property: expects key="value"');
        }
        extra = { key: pair[1], value: pair[2] };
      }
      value = unquote(value);

      var base = {};
      if (body) {
        context.nodes.forEach(function (node) {
          if (nodeMatchesClause(node, field, value, extra, context.statusIndex)) {
            base[node.key] = true;
          }
        });
      }
      var keys = {};
      Object.keys(base).forEach(function (key) {
        keys[key] = true;
      });
      if (upstreamDepth !== null) {
        Object.keys(expandFrom(base, context.upstream, upstreamDepth)).forEach(
          function (key) {
            keys[key] = true;
          }
        );
      }
      if (downstreamDepth !== null) {
        Object.keys(expandFrom(base, context.downstream, downstreamDepth)).forEach(
          function (key) {
            keys[key] = true;
          }
        );
      }
      return { keys: keys, base: base };
    }

    function applyFunction(name, inner) {
      var links = name === "roots" ? context.upstream : context.downstream;
      var kept = {};
      Object.keys(inner.keys).forEach(function (key) {
        if (!(links[key] || []).length) {
          kept[key] = true;
        }
      });
      return { keys: kept, base: kept };
    }

    function parsePrimary() {
      var token = peek();
      if (!token) {
        throw new Error("the selection ends too early");
      }
      if (token.type === "(") {
        position += 1;
        var inner = parseExpression();
        if (!peek() || peek().type !== ")") {
          throw new Error("a ( is never closed");
        }
        position += 1;
        return inner;
      }
      if (token.type === "not") {
        position += 1;
        var negated = parsePrimary();
        var kept = {};
        context.nodes.forEach(function (node) {
          if (!negated.keys[node.key]) {
            kept[node.key] = true;
          }
        });
        return { keys: kept, base: kept };
      }
      if (token.type !== "atom") {
        throw new Error('unexpected "' + token.type + '"');
      }
      position += 1;
      var lowered = token.value.toLowerCase();
      if (
        (lowered === "roots" || lowered === "sinks") &&
        peek() &&
        peek().type === "("
      ) {
        position += 1;
        var argument = parseExpression();
        if (!peek() || peek().type !== ")") {
          throw new Error("a ( is never closed");
        }
        position += 1;
        return applyFunction(lowered, argument);
      }
      return evaluateAtom(token.value);
    }

    function combine(left, right, operator) {
      var keys = {};
      var base = {};
      if (operator === "or") {
        Object.keys(left.keys)
          .concat(Object.keys(right.keys))
          .forEach(function (key) {
            keys[key] = true;
          });
        Object.keys(left.base)
          .concat(Object.keys(right.base))
          .forEach(function (key) {
            base[key] = true;
          });
        return { keys: keys, base: base };
      }
      Object.keys(left.keys).forEach(function (key) {
        if (right.keys[key]) {
          keys[key] = true;
        }
      });
      Object.keys(keys).forEach(function (key) {
        if (left.base[key] || right.base[key]) {
          base[key] = true;
        }
      });
      return { keys: keys, base: base };
    }

    function parseExpression() {
      var left = parsePrimary();
      while (peek()) {
        var token = peek();
        if (token.type === ")") {
          break;
        }
        var operator = "and";
        if (token.type === "or" || token.type === "and") {
          operator = token.type;
          position += 1;
          if (!peek()) {
            throw new Error('the selection ends after "' + operator + '"');
          }
        }
        left = combine(left, parsePrimary(), operator);
      }
      return left;
    }

    var result = parseExpression();
    if (position < tokens.length) {
      throw new Error("the selection could not be read to its end");
    }
    return result;
  }

  /* Nodes pulled in by a traversal but not matched by the selection itself
     are the boundary of the view, drawn outlined - the same affordance the
     namespace filter had, generalised to every clause. */
  function selectLineage(lineage, selection) {
    if (!String(selection || "").trim()) {
      return {
        nodes: lineage.nodes,
        edges: lineage.edges,
        boundary: {},
        error: null,
      };
    }
    var result;
    try {
      result = evaluateSelection(selection, buildSelectionContext(lineage));
    } catch (error) {
      return {
        nodes: lineage.nodes,
        edges: lineage.edges,
        boundary: {},
        error: error && error.message ? error.message : String(error),
      };
    }
    var boundary = {};
    Object.keys(result.keys).forEach(function (key) {
      if (!result.base[key]) {
        boundary[key] = true;
      }
    });
    return {
      nodes: lineage.nodes.filter(function (node) {
        return result.keys[node.key];
      }),
      edges: lineage.edges.filter(function (edge) {
        return result.keys[edge.source] && result.keys[edge.target];
      }),
      boundary: boundary,
      error: null,
    };
  }

  /* A flow is a verb and a structure is a noun, and the drawing should say
     so without relying on hue alone: structures keep the rectangle that
     reads as a table, flows get the hexagon of the NLD mark - a wheel, with
     as few sides as still reads as one. */
  /* nld names share long prefixes by convention - v_refined_opendata_legal_
     unit_activity, _activity_class, _activity_group - so cutting the tail
     leaves a column of identical labels. Cutting the middle keeps the head
     that says what family it is and the tail that says which one. */
  function elideMiddle(value, limit) {
    var text = String(value === null || value === undefined ? "" : value);
    if (text.length <= limit) {
      return text;
    }
    var tail = Math.ceil((limit - 1) * 0.6);
    var head = limit - 1 - tail;
    return text.slice(0, head) + "\u2026" + text.slice(text.length - tail);
  }

  /* ------------------------------------------------------ lineage: drawing */

  // The box clicked last, kept while the same focus is drawn.
  var lineageSelected = null;
  var lineageSelectedFor = null;
  // What the page drew, for its clicks, its panel and its menu.
  var lineageDrawn = null;
  var LINEAGE_DETAIL_SHOWN = 12;

  function findLineageNode(lineage, id) {
    return (
      lineage.nodes.filter(function (node) {
        return node.key === id;
      })[0] ||
      lineage.nodes.filter(function (node) {
        return node.node_id === id;
      })[0] ||
      null
    );
  }

  /* The lineage of one node, `up` and `down` hops each way ("all": as far
     as it goes) and nothing else, its columns recomputed so that what feeds
     it is on the left and what it feeds on the right. */
  function focusedLineage(lineage, focusKey, up, down) {
    var neighbourhood = lineageNeighbourhood(lineage, focusKey);
    var keep = {};
    keep[focusKey] = true;
    function within(distances, depth) {
      Object.keys(distances).forEach(function (key) {
        if (depth === "all" || distances[key] <= depth) {
          keep[key] = true;
        }
      });
    }
    within(neighbourhood.ancestors, up);
    within(neighbourhood.descendants, down);
    var nodes = lineage.nodes
      .filter(function (node) {
        return keep[node.key];
      })
      .map(copyLineageNode);
    var edges = lineage.edges.filter(function (edge) {
      return keep[edge.source] && keep[edge.target];
    });
    var layers = longestPathLayers(
      nodes.map(function (node) {
        return node.key;
      }),
      edges
    );
    if (layers) {
      nodes.forEach(function (node) {
        node.layer = layers[node.key] || 0;
      });
    }
    return {
      nodes: nodes,
      edges: edges,
      ancestors: Object.keys(neighbourhood.ancestors).length,
      descendants: Object.keys(neighbourhood.descendants).length,
    };
  }

  /* What the live state says of each node: the latest run of a flow, the
     freshness and the deployment of a structure. Read from the whole state,
     not the scope's: a neighbour outside the scope keeps its status. */
  function lineageStatusContext() {
    var context = { runs: {}, freshness: {}, deployments: {}, hasState: Boolean(liveState) };
    if (!liveState) {
      return context;
    }
    (liveState.executions || []).forEach(function (execution) {
      var latest =
        execution.history && execution.history.length
          ? execution.history[0]
          : execution.reached && execution.outcome
            ? execution
            : null;
      if (latest) {
        context.runs[execution.flow_id] = latest;
      }
    });
    (liveState.freshness || []).forEach(function (item) {
      context.freshness[item.structure_id] = item;
    });
    (liveState.structure_deployments || []).forEach(function (item) {
      context.deployments[item.structure_id] = item;
    });
    return context;
  }

  /* The one line a box says, its icon and the tone of its bar: a flow's
     latest run, a structure's kind and its freshness or deployment. */
  function lineageNodeStatus(node, context) {
    if (node.node_type === "group") {
      return { tone: "group", icon: "▸", line: node.sublabel || "" };
    }
    if (node.missing) {
      return {
        tone: "missing",
        icon: "?",
        line: "declared nowhere",
        detail: "Referenced by a flow but declared nowhere.",
      };
    }
    if (node.external) {
      var entry = node.external_project ? projectEntry(node.external_project) : null;
      var owner = entry ? entry.title || entry.name : node.external_project || "another project";
      return { tone: "external", icon: "↗", line: "in " + owner, detail: "Declared by " + owner + "." };
    }
    if (node.node_type === "flow") {
      var run = context.runs[node.node_id] || null;
      if (!run) {
        return { tone: "none", icon: "▸", line: context.hasState ? "No run" : "Flow" };
      }
      var status = RUN_STATUS[run.outcome] || { label: run.outcome || "Unknown", icon: "–" };
      return {
        tone: RUN_STATUS[run.outcome] ? run.outcome : "none",
        icon: status.icon,
        line: status.label + " · " + relativeAge(run.started_at),
        run: run,
      };
    }
    var structure = structureById[node.node_id];
    var kind = structure && structure.structure_type ? String(structure.structure_type).toLowerCase() : "table";
    // A view is created by its flow, never by a structure deploy: "not
    // deployed" would be said of every one of them.
    var deployment = kind === "view" ? null : context.deployments[node.node_id] || null;
    var fresh = context.freshness[node.node_id] || null;
    var tone = "structure";
    var state = "";
    if (deployment && deployment.drift) {
      tone = "drift";
      state = "drift";
    } else if (deployment && !deployment.deployed) {
      tone = "undeployed";
      state = "not deployed";
    } else if (fresh && fresh.last_updated_at) {
      state = "updated " + relativeAge(fresh.last_updated_at);
    }
    return {
      tone: tone,
      icon: kind === "view" ? "◫" : "▦",
      line: kind + (state ? " · " + state : ""),
      kind: kind,
      fresh: fresh,
      deployment: deployment,
    };
  }

  function lineageBox(node, position, drawn) {
    var status = lineageNodeStatus(node, drawn.context);
    var isGroup = node.node_type === "group";
    var product = !isGroup && isPlatform() ? productOf(node.node_id) : null;
    var localFlow = node.node_type === "flow" && !node.external;
    var schedule = localFlow ? flowScheduleOf(flowById[node.node_id], siteEnvironment()) : null;
    var calendarText = schedule && schedule.resolved ? schedule.resolved.calendar_text : "";
    var tooltip = isGroup
      ? node.title || node.label
      : node.node_id +
        "\n" +
        (node.node_type === "flow" ? "flow" : status.kind || "structure") +
        " in [" +
        namespaceLabel(node.namespace) +
        "]" +
        (product ? " · " + (product.title || product.name) : "") +
        "\n" +
        status.line +
        (calendarText ? "\n" + calendarText : "") +
        (drawn.boundary[node.key] ? "\npulled in by a traversal" : "");
    return graphNodeSvg(
      {
        className:
          "lineage-node graph-node kind-" +
          node.node_type +
          " status-" +
          status.tone +
          (drawn.focusKey === node.key ? " focused" : "") +
          (lineageSelected === node.key ? " selected" : "") +
          (drawn.boundary[node.key] ? " boundary" : "") +
          (node.missing ? " missing" : "") +
          (node.external ? " external" : ""),
        attributes:
          'data-node-id="' + escapeHtml(node.key) + '" data-node-type="' + escapeHtml(node.node_type) + '"',
        name: node.label || node.node_id,
        line: status.line,
        icon: status.icon,
        tooltip: tooltip,
        style: isGroup ? "--tone: hsl(" + namespaceHue(node.namespace) + ", 60%, 45%)" : "",
        chip: localFlow ? cadenceChipOf(node.node_id) : "",
      },
      position
    );
  }

  function lineageEdgeSvg(edge, positions, nodeByKey) {
    var from = positions[edge.source];
    var to = positions[edge.target];
    if (!from || !to) {
      return "";
    }
    var lit = lineageSelected && (edge.source === lineageSelected || edge.target === lineageSelected);
    return (
      '<path class="graph-edge lineage-edge' +
      (lit ? " lit" : "") +
      (nodeByKey && isLineageEdgeExternal(edge, nodeByKey) ? " external" : "") +
      '" data-lineage-edge="' +
      escapeHtml(edge.source + "|" + edge.target) +
      '" d="' +
      graphEdgePath(from, to) +
      '" marker-end="url(#lineage-arrow)">' +
      (edge.via && edge.via.length ? "<title>via " + escapeHtml(edge.via.join(", ")) + "</title>" : "") +
      "</path>"
    );
  }

  /* ----------------------------------------------- schedules on the graphs */

  // A badge or a chip is as wide as its text, plus its rounded ends.
  function scheduleBadgeWidth(text) {
    return Math.ceil(String(text).length * 6 + 10);
  }

  /* The rule of a flow trigger as a badge: none for "all", the default. */
  function ruleBadgeText(rule, minSatisfied) {
    if (rule === "any") {
      return "ANY";
    }
    if (rule === "at_least") {
      return "≥ " + minSatisfied;
    }
    return "";
  }

  var PREVIOUS_PERIOD_BADGES = { daily: "D-1", weekly: "W-1", monthly: "M-1" };

  /* The alignment of a predecessor as a badge, named after the cadence of
     the task that waits: none for the same period, the default. */
  function alignmentBadgeText(alignment, cadence) {
    if (alignment === "previous_period") {
      return PREVIOUS_PERIOD_BADGES[cadence] || "P-1";
    }
    if (alignment === "since_last_run") {
      return "since last";
    }
    return "";
  }

  /* The badges of the link from one flow to another, in the environment
     the graphs draw: the target's rule and the source's alignment. */
  function scheduleBadgesOf(targetFlowId, sourceFlowId) {
    var schedule = flowScheduleOf(flowById[targetFlowId], siteEnvironment());
    var resolved = schedule && schedule.resolved;
    if (!resolved) {
      return { rule: "", ruleTitle: "", alignment: "", alignmentTitle: "" };
    }
    var predecessor = sourceFlowId
      ? (schedule.resolved_predecessors || []).filter(function (item) {
          return item.flow_id === sourceFlowId;
        })[0] || null
      : null;
    return {
      rule: ruleBadgeText(resolved.rule, resolved.min_satisfied),
      ruleTitle: resolved.rule_text || "",
      alignment: predecessor ? alignmentBadgeText(predecessor.alignment, resolved.derived_cadence) : "",
      alignmentTitle: predecessor ? predecessor.alignment_text || "" : "",
    };
  }

  /* A pill centred on (x, y), over the links: a rule or an alignment. */
  function scheduleBadgeSvg(x, y, text, title, attributes) {
    var width = scheduleBadgeWidth(text);
    return (
      '<g class="graph-edge-badge" transform="translate(' +
      x +
      "," +
      y +
      ')" ' +
      attributes +
      "><title>" +
      escapeHtml(title) +
      '</title><rect x="' +
      -width / 2 +
      '" y="-7" width="' +
      width +
      '" height="14" rx="7"></rect><text y="3.5" text-anchor="middle">' +
      escapeHtml(text) +
      "</text></g>"
    );
  }

  /* The cadence of a flow in the environment the graphs draw. */
  function cadenceChipOf(flowId) {
    var schedule = flowScheduleOf(flowById[flowId], siteEnvironment());
    return schedule && schedule.resolved ? schedule.resolved.cadence_label || "" : "";
  }

  /* A chip straddling the top border of a box, at its right. */
  function graphNodeChipSvg(chip, width) {
    var chipWidth = scheduleBadgeWidth(chip);
    return (
      '<g class="graph-node-chip" transform="translate(' +
      (width - 10) +
      ',0)"><rect x="' +
      -chipWidth +
      '" y="-7" width="' +
      chipWidth +
      '" height="14" rx="7"></rect><text x="' +
      -chipWidth / 2 +
      '" y="3.5" text-anchor="middle">' +
      escapeHtml(chip) +
      "</text></g>"
    );
  }

  /* Where a rule badge goes: right-aligned just left of the box, above the
     point where the links join it. */
  function ruleBadgeSvg(position, badges, key) {
    return scheduleBadgeSvg(
      position.x - 4 - scheduleBadgeWidth(badges.rule) / 2,
      position.y + GRAPH_NODE_HEIGHT / 2 - 9,
      badges.rule,
      badges.ruleTitle,
      'data-rule-badge="' + escapeHtml(key) + '"'
    );
  }

  /* Where an alignment badge goes: the middle of its link, whose ends are
     those graphEdgePath draws. */
  function alignmentBadgeSvg(from, to, text, title, edgeKey) {
    return scheduleBadgeSvg(
      (from.x + graphBoxWidthAt(from) + to.x) / 2,
      (from.y + to.y) / 2 + GRAPH_NODE_HEIGHT / 2,
      text,
      title,
      'data-schedule-badge="' + escapeHtml(edgeKey) + '"'
    );
  }

  /* The rule badges of the drawn local flows, and the alignment badges of
     the links from a structure to the flow that waits for its writer. */
  function lineageScheduleMarks(drawn, lineage, nodeByKey) {
    var rules = [];
    var alignments = [];
    lineage.nodes.forEach(function (node) {
      if (node.node_type === "flow" && !node.external) {
        var badges = scheduleBadgesOf(node.node_id, null);
        if (badges.rule) {
          rules.push({ key: node.key, badges: badges });
        }
      }
    });
    lineage.edges.forEach(function (edge) {
      var source = nodeByKey[edge.source];
      var target = nodeByKey[edge.target];
      if (!source || !target || source.node_type !== "structure" || target.node_type !== "flow" || target.external) {
        return;
      }
      (drawn.upstream[source.key] || []).some(function (writerKey) {
        var writer = drawn.baseByKey[writerKey];
        if (!writer || writer.node_type !== "flow") {
          return false;
        }
        var badges = scheduleBadgesOf(target.node_id, writer.node_id);
        if (!badges.alignment) {
          return false;
        }
        alignments.push({
          edge: edge,
          text: badges.alignment,
          title: writer.node_id + ": " + badges.alignmentTitle,
        });
        return true;
      });
    });
    return { rules: rules, alignments: alignments };
  }

  function lineageScheduleBadges(drawn, lineage, positions, nodeByKey) {
    var marks = lineageScheduleMarks(drawn, lineage, nodeByKey);
    return (
      marks.rules
        .map(function (mark) {
          var position = positions[mark.key];
          return position ? ruleBadgeSvg(position, mark.badges, mark.key) : "";
        })
        .join("") +
      marks.alignments
        .map(function (mark) {
          var from = positions[mark.edge.source];
          var to = positions[mark.edge.target];
          return from && to
            ? alignmentBadgeSvg(from, to, mark.text, mark.title, mark.edge.source + "|" + mark.edge.target)
            : "";
        })
        .join("")
    );
  }

  function isLineageEdgeExternal(edge, nodeByKey) {
    var source = nodeByKey[edge.source];
    var target = nodeByKey[edge.target];
    return Boolean((source && source.external) || (target && target.external));
  }

  /* The project of a box of the execution lineage: a structure belongs to
     the project that writes it. */
  function runNodeProject(world, key) {
    if (String(key).indexOf("structure:") !== 0) {
      return runWorldProject(world, key);
    }
    var structureId = String(key).slice("structure:".length);
    var owner = world.structureOwner[structureId] || externalOwner(structureId);
    if (owner) {
      var entry = projectEntry(owner);
      return entry ? entry.title || entry.name : owner;
    }
    var product = isPlatform() ? productOf(structureId) : null;
    return product ? product.title || product.name : null;
  }

  /* The rule badges of the flows of an execution lineage, and the
     alignment badges of its links from one flow to another. */
  function runScheduleBadges(graph, positions) {
    var rules = graph.nodes
      .map(function (node) {
        var position = positions[node.key];
        var badges = node.structure ? null : scheduleBadgesOf(node.flow, null);
        return position && badges && badges.rule ? ruleBadgeSvg(position, badges, node.key) : "";
      })
      .join("");
    var alignments = graph.edges
      .map(function (edge) {
        var from = positions[edge.from];
        var to = positions[edge.to];
        if (!from || !to || String(edge.from).indexOf("structure:") === 0 || String(edge.to).indexOf("structure:") === 0) {
          return "";
        }
        var badges = scheduleBadgesOf(edge.to, edge.from);
        return badges.alignment
          ? alignmentBadgeSvg(from, to, badges.alignment, edge.from + ": " + badges.alignmentTitle, edge.from + "|" + edge.to)
          : "";
      })
      .join("");
    return rules + alignments;
  }

  /* The panel beside the graph: the box clicked, or the focused one, with
     what the state says of it and its direct neighbours, drawn or not. */
  function lineageDetail(drawn) {
    var key = lineageSelected && drawn.nodeByKey[lineageSelected] ? lineageSelected : drawn.focusKey;
    var node = key ? drawn.nodeByKey[key] || drawn.baseByKey[key] : null;
    if (!node || node.node_type === "group") {
      return (
        '<p class="muted">Click a box for its details, double-click it to focus on its lineage, ' +
        "right-click it for its menu.</p>"
      );
    }
    var status = lineageNodeStatus(node, drawn.context);
    var isFlow = node.node_type === "flow";
    var product = isPlatform() ? productOf(node.node_id) : null;
    // A structure's neighbours write and read it, a flow's are what it reads
    // and writes; with structures only, a link is a flow between two tables.
    var titles = drawn.contracted
      ? ["Fed by", "Feeds"]
      : isFlow
        ? ["Reads", "Writes"]
        : ["Written by", "Read by"];
    var state;
    if (node.missing || node.external) {
      state = '<p class="muted">' + escapeHtml(status.detail) + "</p>";
    } else if (isFlow) {
      state = status.run
        ? "<p>" +
          cockpitLib.healthBadge(status.run.outcome) +
          " latest run, started " +
          escapeHtml(formatDate(status.run.started_at)) +
          (status.run.flow_uid
            ? ' · <a href="' + escapeHtml(runHref(node.node_id, status.run)) + '">its execution lineage</a>'
            : "") +
          "</p>"
        : '<p class="muted">' +
          escapeHtml(drawn.context.hasState ? "No run of it is stored." : "The live state is not loaded.") +
          "</p>";
    } else {
      var facts = [];
      if (status.fresh && status.fresh.last_updated_at) {
        facts.push(
          "Updated " +
            escapeHtml(formatDate(status.fresh.last_updated_at)) +
            (status.fresh.produced_by ? " by " + flowLink(status.fresh.produced_by) : "")
        );
      }
      if (status.deployment) {
        facts.push(
          escapeHtml(
            status.deployment.drift
              ? "Deployed, but its definition differs from the repository"
              : status.deployment.deployed
                ? "Deployed, in sync with the repository"
                : "Not deployed"
          )
        );
      }
      state = facts.length
        ? "<p>" + facts.join("<br>") + "</p>"
        : '<p class="muted">' +
          escapeHtml(drawn.context.hasState ? "The live state says nothing of it." : "The live state is not loaded.") +
          "</p>";
    }
    function neighbours(title, keys) {
      var nodes = (keys || [])
        .map(function (item) {
          return drawn.baseByKey[item];
        })
        .filter(Boolean);
      return (
        "<h3>" +
        escapeHtml(title) +
        " (" +
        nodes.length +
        ")</h3>" +
        (nodes.length
          ? "<ul>" +
            nodes
              .slice(0, LINEAGE_DETAIL_SHOWN)
              .map(function (item) {
                return "<li>" + lineageNodeLink(item) + "</li>";
              })
              .join("") +
            "</ul>" +
            (nodes.length > LINEAGE_DETAIL_SHOWN
              ? '<div class="muted">and ' + (nodes.length - LINEAGE_DETAIL_SHOWN) + " more</div>"
              : "")
          : '<p class="muted">None.</p>')
      );
    }
    return (
      '<div class="graph-detail-head"><span class="badge ' +
      (isFlow ? "flow" : "accent") +
      '">' +
      escapeHtml(isFlow ? "flow" : status.kind || "structure") +
      "</span>" +
      (product ? ' <span class="muted">' + escapeHtml(product.title || product.name) + "</span>" : "") +
      "</div>" +
      '<div class="graph-detail-name">' +
      lineageNodeLink(node) +
      "</div>" +
      state +
      (drawn.focusKey !== node.key
        ? '<p class="graph-detail-actions"><a href="#/lineage/' +
          encodeSegment(node.key) +
          '">Focus on its lineage</a></p>'
        : "") +
      neighbours(titles[0], drawn.upstream[node.key]) +
      neighbours(titles[1], drawn.downstream[node.key])
    );
  }

  function lineageItems(lineage, groupKeyByNode) {
    return lineage.nodes.map(function (node) {
      return {
        key: node.key,
        level: node.layer || 0,
        label: node.label || node.node_id,
        group: groupKeyByNode && node.node_type !== "group" ? groupKeyByNode[node.key] : null,
      };
    });
  }

  function lineageLinks(lineage) {
    return lineage.edges.map(function (edge) {
      return { from: edge.source, to: edge.target };
    });
  }

  function lineageItemLabel(item) {
    return item.label;
  }

  function lineageItemGroup(item) {
    return item.group === undefined ? null : item.group;
  }

  function lineageGraphHtml(drawn, lineage, layout, prefix) {
    var frames = layout.frames
      .map(function (frame) {
        var hue = namespaceHue(frame.key);
        var label = groupLabel(frame.key, prefix);
        return (
          '<g class="lineage-group" data-group-key="' +
          escapeHtml(frame.key) +
          '"><rect x="' +
          frame.x +
          '" y="' +
          frame.y +
          '" width="' +
          frame.width +
          '" height="' +
          frame.height +
          '" rx="10" style="fill: hsla(' +
          hue +
          ", 60%, 55%, 0.08); stroke: hsla(" +
          hue +
          ', 60%, 45%, 0.4)" />' +
          '<text class="lineage-group-label" x="' +
          (frame.x + 10) +
          '" y="' +
          (frame.y + 16) +
          '"><title>Fold [' +
          escapeHtml(label) +
          "]</title>&#9662; [" +
          escapeHtml(label) +
          "]</text></g>"
        );
      })
      .join("");
    var nodeByKey = {};
    lineage.nodes.forEach(function (node) {
      nodeByKey[node.key] = node;
    });
    var edges =
      lineage.edges
        .map(function (edge) {
          return lineageEdgeSvg(edge, layout.positions, nodeByKey);
        })
        .join("") + lineageScheduleBadges(drawn, lineage, layout.positions, nodeByKey);
    var boxes = lineage.nodes
      .map(function (node) {
        var position = layout.positions[node.key];
        return position ? lineageBox(node, position, drawn) : "";
      })
      .join("");
    var focusPosition = drawn.focusKey ? layout.positions[drawn.focusKey] : null;
    // The frame keeps the width and height the page has whatever the graph
    // holds, and draws in pixels: a small graph is not stretched, a long
    // chain is not shrunk to a thread. Pan and zoom place the drawing.
    return (
      '<div class="lineage-layout">' +
      '<div class="graph-wrapper lineage-wrapper" id="lineage-wrapper">' +
      '<svg id="lineage-svg" width="100%" height="100%" class="graph-svg" role="img" aria-label="Lineage graph" data-width="' +
      layout.width +
      '" data-height="' +
      layout.height +
      '" data-focus="' +
      escapeHtml(drawn.focusKey || "") +
      '"' +
      (focusPosition
        ? ' data-focus-x="' +
          (focusPosition.x + graphBoxWidthAt(focusPosition) / 2) +
          '" data-focus-y="' +
          (focusPosition.y + GRAPH_NODE_HEIGHT / 2) +
          '"'
        : "") +
      ">" +
      graphArrowDefs("lineage-arrow") +
      '<g id="lineage-canvas">' +
      frames +
      edges +
      boxes +
      "</g></svg>" +
      graphZoomButtons("data-lineage-zoom") +
      "</div>" +
      '<aside class="graph-detail lineage-detail" id="lineage-detail" aria-live="polite">' +
      lineageDetail(drawn) +
      "</aside></div>"
    );
  }

  function depthText(depth, side) {
    if (depth === "all") {
      return "all of it " + side;
    }
    if (!depth) {
      return "nothing " + side;
    }
    return depth + " hop" + (depth === 1 ? "" : "s") + " " + side;
  }

  /* Two views of one graph. Focused on a node (#/lineage/<key>), its own
     lineage alone, so many hops each way, as the execution lineage draws a
     run. Without a focus, the whole graph as the selection, the namespace
     scope and the folded namespaces leave it. */
  function pageLineage(focusId) {
    var fullLineage = snapshot.lineage || { nodes: [], edges: [] };
    if (!fullLineage.nodes.length) {
      return "<h1>Lineage</h1>" + card(null, emptyBlock("This project declares no flow."));
    }
    var allNamespaces = namespaceOptions(
      fullLineage.nodes.map(function (node) {
        return node.namespace;
      })
    );
    var baseLineage = lineageOptions.structuresOnly ? contractFlows(fullLineage) : fullLineage;
    var focus = focusId ? findLineageNode(baseLineage, focusId) : null;
    // A flow is no node of the structures-only graph: its lineage is drawn
    // with the flows rather than not at all.
    var flowsKept = false;
    if (focusId && !focus && lineageOptions.structuresOnly) {
      focus = findLineageNode(fullLineage, focusId);
      if (focus) {
        baseLineage = fullLineage;
        flowsKept = true;
      }
    }
    if ((focus ? focus.key : "") !== lineageSelectedFor) {
      lineageSelectedFor = focus ? focus.key : "";
      lineageSelected = null;
    }
    var drawn = {
      focusKey: focus ? focus.key : null,
      contracted: lineageOptions.structuresOnly && !flowsKept,
      boundary: {},
      context: lineageStatusContext(),
      baseByKey: {},
      nodeByKey: {},
      upstream: {},
      downstream: {},
    };
    baseLineage.nodes.forEach(function (node) {
      drawn.baseByKey[node.key] = node;
    });
    baseLineage.edges.forEach(function (edge) {
      pushTo(drawn.upstream, edge.target, edge.source);
      pushTo(drawn.downstream, edge.source, edge.target);
    });

    var lineage;
    var layout;
    var subtitle;
    var toolbar;
    var prefix = "";
    if (focus) {
      lineage = focusedLineage(baseLineage, focus.key, lineageOptions.up, lineageOptions.down);
      var focusLayer = (lineage.nodes.filter(function (node) {
        return node.key === focus.key;
      })[0] || {}).layer;
      layout = layeredLayout(lineageItems(lineage, null), lineageLinks(lineage), {
        anchor: focusLayer,
        labelOf: lineageItemLabel,
      });
      subtitle =
        lineage.nodes.length +
        " node(s), " +
        lineage.edges.length +
        " edge(s) on the lineage of “" +
        focus.node_id +
        "”: " +
        depthText(lineageOptions.up, "upstream") +
        ", " +
        depthText(lineageOptions.down, "downstream") +
        " (" +
        lineage.ancestors +
        " node(s) upstream and " +
        lineage.descendants +
        " downstream in all)" +
        (flowsKept
          ? "; a flow is no node of the structures-only graph, so its lineage keeps the flows"
          : lineageOptions.structuresOnly
            ? ", structures only: each edge carries the flow that produces it"
            : "") +
        ".";
      toolbar = lineageToolbar(allNamespaces, focus, 0, null);
    } else {
      // The sidebar's namespace narrows the graph until a selection is typed.
      var selection = lineageOptions.selection.trim() ? lineageOptions.selection : scopeSelection();
      var selected = selectLineage(baseLineage, selection);
      drawn.boundary = selected.boundary || {};
      prefix = selectionNamespacePrefix(selection);
      var groupDepth = lineageOptions.groupDepth;
      var groupKeyByNode = {};
      selected.nodes.forEach(function (node) {
        groupKeyByNode[node.key] = namespaceAtDepth(node.namespace, groupDepth, prefix);
      });
      var groups = lineageGroups(selected.nodes, groupDepth, prefix);
      var groupKeys = Object.keys(groups).sort();
      lineage = applyGroupCollapse(
        { nodes: selected.nodes, edges: selected.edges },
        groupKeyByNode,
        groups,
        prefix
      );
      var visibleGroups = {};
      lineage.nodes.forEach(function (node) {
        groupKeyByNode[node.key] =
          node.node_type === "group" ? node.node_id : namespaceAtDepth(node.namespace, groupDepth, prefix);
        visibleGroups[groupKeyByNode[node.key]] = true;
      });
      /* Groups are part of the drawing, not an option: a namespace is a
         path, and one box per leaf is no grouping at all on a real project. */
      var grouped = Object.keys(visibleGroups).length > 1;
      layout = layeredLayout(lineageItems(lineage, grouped ? groupKeyByNode : null), lineageLinks(lineage), {
        labelOf: lineageItemLabel,
        groupOf: lineageItemGroup,
        top: true,
      });
      var collapsedCount = groupKeys.filter(function (key) {
        return lineageOptions.collapsedGroups[key] === true;
      }).length;
      subtitle =
        lineage.nodes.length +
        " node(s), " +
        lineage.edges.length +
        " edge(s)" +
        (selection.trim() && !selected.error
          ? lineageOptions.selection.trim()
            ? " matching the selection"
            : " in namespace " + namespaceLabel(scope) + " and its direct neighbours"
          : "") +
        (collapsedCount ? ", " + collapsedCount + " group(s) folded" : "") +
        (lineageOptions.structuresOnly ? ", structures only: each edge carries the flow that produces it" : "") +
        ".";
      toolbar = lineageToolbar(allNamespaces, null, groupKeys.length, selected.error);
    }
    lineage.nodes.forEach(function (node) {
      drawn.nodeByKey[node.key] = node;
    });
    lineageDrawn = drawn;

    var present = {
      table: false,
      view: false,
      flow: false,
      outcomes: {},
      drift: false,
      group: false,
      boundary: Object.keys(drawn.boundary).length > 0,
      external: false,
      missing: false,
      focused: Boolean(focus),
      via: lineage.edges.some(function (edge) {
        return edge.via && edge.via.length;
      }),
    };
    lineage.nodes.forEach(function (node) {
      var status = lineageNodeStatus(node, drawn.context);
      if (node.node_type === "group") {
        present.group = true;
      } else if (node.missing) {
        present.missing = true;
      } else if (node.external) {
        present.external = true;
      } else if (node.node_type === "flow") {
        present.flow = true;
        if (RUN_STATUS[status.tone]) {
          present.outcomes[status.tone] = true;
        }
      } else {
        present[status.kind === "view" ? "view" : "table"] = true;
        present.drift = present.drift || status.tone === "drift";
      }
    });
    var scheduleMarks = lineageScheduleMarks(drawn, lineage, drawn.nodeByKey);
    present.ruleBadges = scheduleMarks.rules.length > 0;
    present.alignmentBadges = {
      previous: scheduleMarks.alignments.some(function (mark) {
        return mark.text !== "since last";
      }),
      sinceLast: scheduleMarks.alignments.some(function (mark) {
        return mark.text === "since last";
      }),
    };
    present.cadenceChips = lineage.nodes.some(function (node) {
      return node.node_type === "flow" && !node.external && Boolean(cadenceChipOf(node.node_id));
    });
    present.externalEdges = lineage.edges.some(function (edge) {
      return isLineageEdgeExternal(edge, drawn.nodeByKey);
    });
    present.scheduleEnvironment = siteEnvironment();

    return (
      "<h1>Lineage</h1>" +
      (focusId && !focus
        ? '<div class="scope-notice" role="status">Nothing called <code class="inline">' +
          escapeHtml(focusId) +
          "</code> is in the lineage: the whole graph is drawn instead.</div>"
        : "") +
      '<p class="page-subtitle">' +
      escapeHtml(subtitle) +
      "</p>" +
      toolbar +
      // Above the canvas, not below it: the graph takes the height of the
      // page, so a legend under it starts off-screen.
      lineageLegend(present) +
      lineageGraphHtml(drawn, lineage, layout, prefix) +
      '<p class="muted model-help">Click a box for its details, double-click it to focus on its lineage, ' +
      "right-click it (or press the menu key) for its menu; drag to pan, scroll to zoom." +
      (focus ? "" : " Click a namespace's name to fold it, and a folded namespace to unfold it.") +
      "</p>"
    );
  }

  /* The view a drawing opens on: the whole graph when it fits at a legible
     size, never enlarged, centred; otherwise its focus in the middle of the
     frame, or the start of the graph. ``minScale`` 0 fits everything, which
     is what the Fit button asks for. */
  function initialGraphView(frame, drawing, minScale) {
    var fit = Math.min(frame.width / drawing.width, frame.height / drawing.height);
    var scale = Math.max(Math.min(fit, 1), minScale);
    if (minScale === 0) {
      scale = Math.min(fit, 1);
    }

    function place(frameLength, drawingLength, focus) {
      var drawn = drawingLength * scale;
      if (drawn <= frameLength) {
        return (frameLength - drawn) / 2;
      }
      if (focus === null || focus === undefined || focus === "") {
        return 0;
      }
      var offset = frameLength / 2 - Number(focus) * scale;
      return Math.min(0, Math.max(frameLength - drawn, offset));
    }

    return {
      scale: scale,
      x: place(frame.width, drawing.width, drawing.focusX),
      y: place(frame.height, drawing.height, drawing.focusY),
    };
  }

  /* A click selects a box: its panel, its links lit, without drawing the
     page again, so that a double-click still finds the box it began on. */
  function selectLineageNode(svg, key) {
    lineageSelected = lineageSelected === key ? null : key;
    var boxes = svg.querySelectorAll("[data-node-id]");
    for (var index = 0; index < boxes.length; index += 1) {
      var own = boxes[index].getAttribute("data-node-id") === lineageSelected;
      boxes[index].classList[own ? "add" : "remove"]("selected");
    }
    var paths = svg.querySelectorAll("[data-lineage-edge]");
    for (var path = 0; path < paths.length; path += 1) {
      var ends = paths[path].getAttribute("data-lineage-edge").split("|");
      var lit = lineageSelected && (ends[0] === lineageSelected || ends[1] === lineageSelected);
      paths[path].classList[lit ? "add" : "remove"]("lit");
    }
    var detail = document.getElementById("lineage-detail");
    if (detail && lineageDrawn) {
      detail.innerHTML = lineageDetail(lineageDrawn);
    }
  }

  function unfoldLineageGroup(groupKey) {
    delete lineageOptions.collapsedGroups[groupKey];
    saveLineagePreferences();
    render();
  }

  function attachLineageInteractions() {
    var svg = document.getElementById("lineage-svg");
    var canvas = document.getElementById("lineage-canvas");
    var wrapper = document.getElementById("lineage-wrapper");
    if (!svg || !canvas || !wrapper) {
      return;
    }

    var drawing = {
      width: Number(svg.getAttribute("data-width")) || 1,
      height: Number(svg.getAttribute("data-height")) || 1,
      focusX: svg.getAttribute("data-focus-x"),
      focusY: svg.getAttribute("data-focus-y"),
    };
    var drawingKey =
      drawing.width + "x" + drawing.height + "|" + (svg.getAttribute("data-focus") || "");
    var reset = drawingKey !== lineageViewFor;
    lineageViewFor = drawingKey;
    attachPanZoom({
      svg: svg,
      canvas: canvas,
      wrapper: wrapper,
      drawing: drawing,
      reset: reset,
      zoomAttribute: "data-lineage-zoom",
      view: function () {
        return lineageView;
      },
      setView: function (view) {
        lineageView = view;
      },
    });

    function restoreCaret(selector, caret) {
      var refreshed = document.querySelector(selector);
      if (!refreshed) {
        return;
      }
      refreshed.focus();
      try {
        refreshed.setSelectionRange(caret, caret);
      } catch (error) {
        /* some inputs refuse a selection range; the focus is enough */
      }
    }

    var selectionInput = document.querySelector("[data-lineage-selection]");
    if (selectionInput) {
      var selectionTimer = null;
      selectionInput.addEventListener("input", function () {
        if (selectionTimer) {
          window.clearTimeout(selectionTimer);
        }
        selectionTimer = window.setTimeout(function () {
          selectionTimer = null;
          if (selectionInput.value === lineageOptions.selection) {
            return;
          }
          lineageOptions.selection = selectionInput.value;
          var caret = selectionInput.selectionStart;
          render();
          restoreCaret("[data-lineage-selection]", caret);
        }, 250);
      });
    }

    /* The namespace picker is a shortcut on the selection: picking one
       writes the clause that keeps the namespace and its direct
       neighbours, which is what the old namespace filter did. */
    var namespaceInput = document.querySelector("[data-lineage-namespace]");
    if (namespaceInput) {
      var namespaceTimer = null;
      namespaceInput.addEventListener("input", function () {
        if (namespaceTimer) {
          window.clearTimeout(namespaceTimer);
        }
        namespaceTimer = window.setTimeout(function () {
          namespaceTimer = null;
          var value = namespaceInput.value.trim();
          if (value === selectionNamespacePrefix(lineageOptions.selection)) {
            return;
          }
          lineageOptions.selection = value ? '1+namespace:"' + value + '"+1' : "";
          var caret = namespaceInput.selectionStart;
          render();
          restoreCaret("[data-lineage-namespace]", caret);
        }, 200);
      });
    }

    var options = document.querySelectorAll("[data-lineage-option]");
    for (var optionIndex = 0; optionIndex < options.length; optionIndex += 1) {
      options[optionIndex].addEventListener("click", function (event) {
        var button = event.currentTarget;
        var key = button.getAttribute("data-lineage-option");
        var value = button.getAttribute("data-value");
        if (key === "up" || key === "down") {
          lineageOptions[key] = value === "all" ? "all" : Number(value);
        } else if (key === "groupDepth") {
          lineageOptions.groupDepth = Number(value);
        } else if (key === "structuresOnly") {
          lineageOptions.structuresOnly = value === "structures";
        }
        saveLineagePreferences();
        render();
      });
    }

    var groupButtons = document.querySelectorAll("[data-lineage-groups]");
    for (var groupIndex = 0; groupIndex < groupButtons.length; groupIndex += 1) {
      groupButtons[groupIndex].addEventListener("click", function (event) {
        var mode = event.currentTarget.getAttribute("data-lineage-groups");
        if (mode === "expand") {
          lineageOptions.collapsedGroups = {};
        } else {
          var collapsed = {};
          var prefix = selectionNamespacePrefix(lineageOptions.selection);
          var fullLineage = snapshot.lineage || { nodes: [], edges: [] };
          var selected = selectLineage(
            lineageOptions.structuresOnly ? contractFlows(fullLineage) : fullLineage,
            lineageOptions.selection
          );
          Object.keys(
            lineageGroups(selected.nodes, lineageOptions.groupDepth, prefix)
          ).forEach(function (key) {
            collapsed[key] = true;
          });
          lineageOptions.collapsedGroups = collapsed;
        }
        saveLineagePreferences();
        render();
      });
    }

    var groupLabels = svg.querySelectorAll(".lineage-group");
    for (var labelIndex = 0; labelIndex < groupLabels.length; labelIndex += 1) {
      (function (element) {
        var groupKey = element.getAttribute("data-group-key");
        element.addEventListener("click", function () {
          if (graphDrag && graphDrag.moved) {
            return;
          }
          lineageOptions.collapsedGroups[groupKey] = true;
          saveLineagePreferences();
          render();
        });
      })(groupLabels[labelIndex]);
    }

    var boxes = svg.querySelectorAll("[data-node-id]");
    for (var nodeIndex = 0; nodeIndex < boxes.length; nodeIndex += 1) {
      (function (element) {
        var key = element.getAttribute("data-node-id");
        var isGroup = element.getAttribute("data-node-type") === "group";
        function activate() {
          if (isGroup) {
            unfoldLineageGroup(key.slice("group:".length));
          } else {
            selectLineageNode(svg, key);
          }
        }
        element.addEventListener("click", function () {
          if (graphDrag && graphDrag.moved) {
            return;
          }
          activate();
        });
        element.addEventListener("dblclick", function () {
          if (!isGroup) {
            window.location.hash = "#/lineage/" + encodeSegment(key);
          }
        });
        element.addEventListener("keydown", function (event) {
          if (event.key === "Enter") {
            activate();
          } else if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
            event.preventDefault();
            var rect = element.getBoundingClientRect();
            lineageNodeMenu(key, rect.left + 12, rect.bottom);
          }
        });
        element.addEventListener("contextmenu", function (event) {
          event.preventDefault();
          lineageNodeMenu(key, event.clientX, event.clientY);
        });
      })(boxes[nodeIndex]);
    }
  }

  /* The menu of a box of the lineage graph: the execution graph's, with
     focusing on its lineage where that one shows it here. */
  function lineageMenuItems(node) {
    if (node.node_type === "group") {
      var groupKey = node.node_id;
      return [
        {
          label: "Unfold it",
          action: function () {
            unfoldLineageGroup(groupKey);
          },
        },
        {
          label: "Select only this namespace",
          action: function () {
            lineageOptions.selection = '1+namespace:"' + groupKey + '"+1';
            unfoldLineageGroup(groupKey);
          },
        },
      ];
    }
    var href = "#/lineage/" + encodeSegment(node.key);
    var focused = lineageDrawn && lineageDrawn.focusKey === node.key;
    function focusOn(up, down) {
      return function () {
        lineageOptions.up = up;
        lineageOptions.down = down;
        saveLineagePreferences();
        if (window.location.hash === href) {
          render();
        } else {
          window.location.hash = href;
        }
      };
    }
    var status = lineageDrawn ? lineageNodeStatus(node, lineageDrawn.context) : {};
    var items = (
      node.node_type === "flow"
        ? flowMenuItems(null, node.node_id, status.run || null)
        : structureMenuItems(node.node_id)
    ).filter(function (item) {
      return !(focused && item.label === "Show in the lineage graph");
    });
    items = items.map(function (item) {
      return item.label === "Show in the lineage graph" ? { label: "Focus on its lineage", href: href } : item;
    });
    var cut = 0;
    while (cut < items.length && !items[cut].separator) {
      cut += 1;
    }
    items.splice(
      cut,
      0,
      { label: "Show only what feeds it", action: focusOn("all", 0) },
      { label: "Show only what it feeds", action: focusOn(0, "all") }
    );
    return items;
  }

  function lineageNodeMenu(nodeKey, x, y) {
    var node = lineageDrawn ? lineageDrawn.nodeByKey[nodeKey] : null;
    if (!node) {
      return;
    }
    openContextMenu(x, y, node.label || node.node_id, lineageMenuItems(node));
  }

  /* Assets of the project's own namespaces follow the scope strictly; what
     is declared at the root applies everywhere and stays findable. */
  var SCOPED_SEARCH_KINDS = { structure: true, field: true, flow: true, namespace: true };

  function searchEntryInScope(entry) {
    if (!scope || inScope(entry.namespace)) {
      return true;
    }
    return !SCOPED_SEARCH_KINDS[entry.kind] && isRootNamespace(entry.namespace);
  }

  function searchKinds() {
    var kinds = {};
    searchIndex.forEach(function (item) {
      if (!searchEntryInScope(item)) {
        return;
      }
      kinds[item.kind] = (kinds[item.kind] || 0) + 1;
    });
    return Object.keys(kinds).sort();
  }

  function pageSearch(query, kind) {
    var normalised = (query || "").trim();
    if (!normalised) {
      return "<h1>Search</h1>" + card(null, emptyBlock("Type something to search for."));
    }
    var allMatches = searchMatches(normalised, 500, null);
    var counts = {};
    allMatches.forEach(function (item) {
      counts[item.kind] = (counts[item.kind] || 0) + 1;
    });
    var matches = kind
      ? allMatches.filter(function (item) {
          return item.kind === kind;
        })
      : allMatches;
    var filters =
      '<div class="search-filters">' +
      '<button type="button" class="' +
      (kind ? "" : "active") +
      '" data-search-kind="">All (' +
      allMatches.length +
      ")</button>" +
      Object.keys(counts)
        .sort()
        .map(function (item) {
          return (
            '<button type="button" class="' +
            (kind === item ? "active" : "") +
            '" data-search-kind="' +
            escapeHtml(item) +
            '">' +
            escapeHtml(item) +
            " (" +
            counts[item] +
            ")</button>"
          );
        })
        .join("") +
      "</div>";
    return (
      "<h1>Search</h1>" +
      '<p class="page-subtitle">' +
      matches.length +
      ' result(s) for "' +
      escapeHtml(normalised) +
      '"</p>' +
      filters +
      card(
        null,
        table(
          ["Asset", "Kind", "Namespace", "Matched on"],
          matches.slice(0, 200).map(function (item) {
            return [
              '<a href="' + item.href + '">' + highlight(item.name, normalised) + "</a>",
              escapeHtml(item.kind),
              escapeHtml(namespaceLabel(item.namespace)),
              highlight(item.context || "", normalised),
            ];
          })
        )
      ) +
      otherProductsSearchCard(normalised)
    );
  }

  function otherProductsSearchCard(query) {
    var others = otherProjectMatches(query, 200);
    if (!others.length) {
      return "";
    }
    return card(
      "In the other products (" + others.length + ")",
      table(
        ["Asset", "Kind", "Product"],
        others.map(function (item) {
          return [
            '<a class="cross-project" href="' + escapeHtml(item.href) + '">' + highlight(item.id, query) + "</a>",
            escapeHtml(item.kind),
            escapeHtml(item.projectTitle),
          ];
        })
      )
    );
  }

  function highlight(text, query) {
    var escaped = escapeHtml(text);
    var words = String(query)
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean)
      .sort(function (left, right) {
        return right.length - left.length;
      });
    words.forEach(function (word) {
      var pattern = new RegExp("(" + word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "ig");
      escaped = escaped.replace(pattern, "<mark>$1</mark>");
    });
    return escaped;
  }

  function scoreEntry(entry, words) {
    var total = 0;
    for (var index = 0; index < words.length; index += 1) {
      var word = words[index];
      var best = 0;
      if (entry.nameLower === word) {
        best = 100;
      } else if (entry.nameLower.indexOf(word) === 0) {
        best = 60;
      } else if (entry.nameLower.indexOf(word) !== -1) {
        best = 40;
      }
      if (best < 30) {
        for (var tokenIndex = 0; tokenIndex < entry.tokens.length; tokenIndex += 1) {
          var token = entry.tokens[tokenIndex];
          if (token === word) {
            best = Math.max(best, 30);
            break;
          }
          if (token.indexOf(word) === 0) {
            best = Math.max(best, 20);
          }
        }
      }
      if (best === 0 && entry.haystack.indexOf(word) !== -1) {
        best = 10;
      }
      if (best === 0) {
        return 0;
      }
      total += best;
    }
    return total + entry.boost;
  }

  function searchMatches(query, limit, kind) {
    var words = String(query || "")
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);
    if (!words.length) {
      return [];
    }
    var scored = [];
    searchIndex.forEach(function (entry) {
      if (kind && entry.kind !== kind) {
        return;
      }
      if (!searchEntryInScope(entry)) {
        return;
      }
      var score = scoreEntry(entry, words);
      if (score > 0) {
        scored.push({ entry: entry, score: score });
      }
    });
    scored.sort(function (left, right) {
      if (right.score !== left.score) {
        return right.score - left.score;
      }
      return left.entry.name.localeCompare(right.entry.name);
    });
    return scored.slice(0, limit).map(function (item) {
      return item.entry;
    });
  }

  function stateUnavailableNotice(title, detail) {
    return (
      "<h1>" +
      escapeHtml(title) +
      "</h1>" +
      card(
        null,
        "<p>This export was generated with <code class='inline'>nld docs build</code> or " +
          "<code class='inline'>nld docs deploy</code>: it carries the project as written, with no " +
          "backend access.</p><p>Run <code class='inline'>nld docs serve</code> from the project to get " +
          "deployment state, executions, SLA and freshness read from the configured environment." +
          (detail ? ' <span class="muted">(' + escapeHtml(detail) + ")</span>" : "") +
          "</p>"
      )
    );
  }

  /* The page is drawn empty and filled by attachCockpit: the cockpit keeps
     its filters across a refresh, which a page drawn as a string cannot. */
  function pageCockpit() {
    if (stateApiEnabled === false) {
      return stateUnavailableNotice("Cockpit", liveStateError);
    }
    if (!liveStateLoaded) {
      loadLiveState(false);
    }
    if (liveStateError && !liveState) {
      return stateUnavailableNotice("Cockpit", liveStateError);
    }
    return (
      "<h1>Cockpit</h1>" +
      '<p class="page-subtitle">What ran, what failed and what is late, flow by flow. ' +
      'Deployments and data freshness are on the <a href="#/state">live state</a> page.</p>' +
      '<div id="cockpit"></div>'
    );
  }

  /* Drawn empty like the cockpit, and filled by attachCockpit from the same
     live state, with the cockpit's filters. */
  function pageLongestRuns() {
    if (stateApiEnabled === false) {
      return stateUnavailableNotice("Longest runs", liveStateError);
    }
    if (!liveStateLoaded) {
      loadLiveState(false);
    }
    if (liveStateError && !liveState) {
      return stateUnavailableNotice("Longest runs", liveStateError);
    }
    return (
      "<h1>Longest runs</h1>" +
      '<p class="page-subtitle">The flows whose runs take the most time, over the runs the live state holds. ' +
      "Typical is the median of the runs that ended, and vs typical how many times longer the longest run took; " +
      "a run still going counts with the time it had run when the state was read. " +
      "The start of the longest run opens its execution lineage.</p>" +
      '<div id="longest-runs"></div>'
    );
  }

  function cockpitSources() {
    if (isPlatform()) {
      return platformStateSources()
        .filter(function (source) {
          return !scope || scope === source.name || scope.indexOf(source.name + ".") === 0;
        })
        .map(function (source) {
          return {
            name: source.name,
            title: source.title,
            href: "",
            scope: source.name,
            state: scopeState(source.state),
            error: source.error,
            loading: source.loading,
          };
        });
    }
    return [
      {
        name: (snapshot.project && snapshot.project.name) || "",
        title: projectTitle(),
        href: "",
        state: scopedLiveState(),
        error: liveStateError,
        loading: liveStateLoading,
      },
    ];
  }

  function attachCockpit() {
    var longest = document.getElementById("longest-runs");
    var root = document.getElementById("cockpit") || longest;
    if (root && isPlatform() && typeof root.addEventListener === "function") {
      root.addEventListener("click", function (event) {
        var link = event.target && event.target.closest ? event.target.closest("[data-cockpit-scope]") : null;
        if (link) {
          event.preventDefault();
          setScope(link.getAttribute("data-cockpit-scope"));
        }
      });
    }
    cockpitMount = root
      ? cockpitLib.mount(root, {
          view: longest ? longestView : cockpitView,
          sources: cockpitSources,
          refresh: loadLiveState,
          render: longest ? cockpitLib.renderLongestRuns : null,
        })
      : null;
  }

  function pageState() {
    if (stateApiEnabled === false) {
      return stateUnavailableNotice("Live state", liveStateError);
    }
    if (!liveStateLoaded) {
      loadLiveState(false);
    }
    if (liveStateError && !liveState) {
      return stateUnavailableNotice("Live state", liveStateError);
    }
    if (!liveState) {
      return "<h1>Live state</h1>" + card(null, emptyBlock("Reading the backends…"));
    }

    var state = scopedLiveState() || {};
    var backend = state.backend || {};
    var backendSection = backend.section || {};

    var structureRows = (state.structure_deployments || []).map(function (item) {
      return [
        structureLink(item.structure_id),
        item.deployed
          ? '<span class="badge ok">deployed</span>'
          : '<span class="badge warn">not deployed</span>',
        item.drift ? '<span class="badge error">drift</span>' : '<span class="badge ok">in sync</span>',
        formatDate(item.deployed_at),
        "<code class='inline'>" + escapeHtml((item.deployed_hash || "—").slice(0, 12)) + "</code>",
        "<code class='inline'>" + escapeHtml((item.repository_hash || "—").slice(0, 12)) + "</code>",
      ];
    });

    var flowRows = (state.flow_deployments || []).map(function (item) {
      return [
        flowLink(item.flow_id),
        item.deployed
          ? '<span class="badge ok">deployed</span>'
          : '<span class="badge warn">not deployed</span>',
        item.drift ? '<span class="badge error">drift</span>' : '<span class="badge ok">in sync</span>',
        formatDate(item.deployed_at),
        "<code class='inline'>" + escapeHtml((item.deployed_yaml_hash || "—").slice(0, 12)) + "</code>",
      ];
    });

    var executionRows = (state.executions || []).map(function (item) {
      return [
        flowLink(item.flow_id),
        item.reached
          ? item.outcome
            ? cockpitLib.healthBadge(item.outcome)
            : statusBadge(item.execution_status)
          : '<span class="badge warn">unreachable</span>',
        formatDate(item.started_at),
        formatDuration(item.duration_seconds),
        escapeHtml(item.execution_error || item.message || ""),
      ];
    });

    var tolerance = null;
    var slaRows = (state.sla || []).map(function (item) {
      if (item.tolerance_ratio) {
        tolerance = item.tolerance_ratio;
      }
      return [
        flowLink(item.flow_id),
        escapeHtml(item.environment || "—"),
        escapeHtml(item.frequency || "—") +
          (item.expected_interval_seconds
            ? ' <span class="muted">(≤ ' + formatDuration(item.expected_interval_seconds * (item.tolerance_ratio || 1)) + ")</span>"
            : ""),
        slaBadge(item.status),
        statusBadge(item.last_status),
        formatDate(item.last_success_at),
        item.age_seconds === null || item.age_seconds === undefined
          ? "—"
          : formatDuration(item.age_seconds),
      ];
    });
    var slaNote = tolerance
      ? '<p class="muted" style="margin-bottom:0">A flow is late once its last success is older than ' +
        tolerance +
        "× the interval its declared frequency implies; the bracket shows that limit. Failed and running reflect the latest attempt.</p>"
      : "";

    var freshnessRows = (state.freshness || []).map(function (item) {
      return [
        structureLink(item.structure_id),
        formatDate(item.last_updated_at),
        item.age_seconds === null || item.age_seconds === undefined
          ? "—"
          : formatDuration(item.age_seconds),
        escapeHtml(item.source || ""),
        flowLink(item.produced_by),
      ];
    });

    return (
      "<h1>Live state</h1>" +
      '<p class="page-subtitle">' +
      escapeHtml(
        "Collected " +
          formatDate(state.collected_at) +
          (state.environment ? " for environment " + state.environment : "") +
          (state.connection_profile
            ? " through connection profile " + state.connection_profile
            : "")
      ) +
      ' <button type="button" class="inline-button" data-state-refresh="1" ' +
      'title="Read the state the last sync stored again">Reload</button>' +
      (hasSyncApi() ? ' <a href="#/admin">Sync from the Admin page</a>' : "") +
      "</p>" +
      (state.message ? card(null, "<p>" + escapeHtml(state.message) + "</p>") : "") +
      card(
        "Metadata backend",
        definitionList([
          ["Status", sectionBadge(backendSection)],
          ["Detail", escapeHtml(backendSection.message)],
          ["Connection", escapeHtml(backend.connection_name)],
          ["Connector type", escapeHtml(backend.connector_type)],
          ["Metadata schema", escapeHtml(backend.metadata_schema)],
        ])
      ) +
      cardWithBadge(
        "Structure deployments",
        sectionBadge(state.deployment_section || {}),
        sectionTable(
          state.deployment_section,
          ["Structure", "Deployment", "Drift", "Deployed at", "Deployed hash", "Repository hash"],
          structureRows
        )
      ) +
      card(
        "Flow deployments",
        sectionTable(
          state.deployment_section,
          ["Flow", "Deployment", "Drift", "Deployed at", "Deployed hash"],
          flowRows
        )
      ) +
      cardWithBadge(
        "Flow executions",
        sectionBadge(state.execution_section || {}),
        sectionTable(
          state.execution_section,
          ["Flow", "Status", "Started", "Duration", "Detail"],
          executionRows
        )
      ) +
      card(
        "SLA",
        table(
          ["Flow", "Environment", "Frequency", "Status", "Last run", "Last success", "Age"],
          slaRows
        ) + slaNote
      ) +
      card(
        "Data freshness",
        table(["Structure", "Last updated", "Age", "Signal", "Produced by"], freshnessRows)
      )
    );
  }

  // An empty table of an unreadable section would read as "nothing deployed".
  function sectionTable(section, headers, rows) {
    if (!rows.length && section && section.status && section.status !== "ok") {
      return emptyBlock(
        "Could not be read" + (section.message ? ": " + section.message : "") + "."
      );
    }
    return table(headers, rows);
  }

  function sectionBadge(section) {
    if (!section || !section.status) {
      return "";
    }
    if (section.status === "ok") {
      return '<span class="badge ok">ok</span>';
    }
    return (
      '<span class="badge warn" title="' +
      escapeHtml(section.message || "") +
      '">unavailable</span>'
    );
  }

  function statusBadge(status) {
    if (!status) {
      return '<span class="badge">—</span>';
    }
    var upper = String(status).toUpperCase();
    if (upper === "SUCCEEDED") {
      return '<span class="badge ok">' + escapeHtml(status) + "</span>";
    }
    if (upper === "WARNING") {
      return '<span class="badge ok" title="succeeded with warnings">' + escapeHtml(status) + "</span>";
    }
    if (upper === "FAILED" || upper.indexOf("ERROR") !== -1) {
      return '<span class="badge error">' + escapeHtml(status) + "</span>";
    }
    return '<span class="badge warn">' + escapeHtml(status) + "</span>";
  }

  function slaBadge(status) {
    if (status === "on_time") {
      return '<span class="badge ok">on time</span>';
    }
    if (status === "late") {
      return '<span class="badge error">late</span>';
    }
    if (status === "failed") {
      return '<span class="badge error">failed</span>';
    }
    if (status === "running") {
      return '<span class="badge warn">running</span>';
    }
    if (status === "interrupted") {
      return '<span class="badge error">interrupted</span>';
    }
    if (status === "never_run") {
      return '<span class="badge warn">never run</span>';
    }
    if (status === "paused") {
      return '<span class="badge" title="The schedule is disabled">paused</span>';
    }
    return '<span class="badge">unknown</span>';
  }

  function notFound(kind, identifier) {
    return (
      "<h1>Not found</h1>" +
      card(
        null,
        "<p>" +
          escapeHtml("No " + kind + " named " + identifier + " in this snapshot.") +
          "</p>"
      )
    );
  }

  /* ----------------------------------------------------------- live state */

  function stateSource() {
    return siteConfig.state_source || "api";
  }

  /* A served site reads what the server's last sync stored: reading again
     is cheap, a new sync is asked for from the Admin page. */
  function stateEndpoint() {
    if (stateSource() === "file") {
      return siteConfig.state_url || "./state.json";
    }
    return siteConfig.state_url || "./api/state";
  }

  /* The previous state stays on the page while a new one is read, and when
     reading it fails: an old answer, dated, beats an empty page. */
  function loadLiveState() {
    liveStateLoaded = true;
    if (stateSource() === "none") {
      liveStateError = "this site was published without a state source";
      return;
    }
    if (typeof fetch !== "function") {
      liveStateError = "this browser cannot call the state API";
      return;
    }
    if (isPlatform()) {
      loadPlatformStates();
      return;
    }
    if (liveStateLoading) {
      return;
    }
    liveStateLoading = true;
    fetch(stateEndpoint(), { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (payload) {
        liveState = payload;
        liveStateError = null;
      })
      .catch(function (error) {
        liveStateError = error && error.message ? error.message : String(error);
      })
      .then(function () {
        liveStateLoading = false;
        onLiveState();
      });
  }

  /* Only the pages showing the state are drawn again when it arrives, where
     the reader already was: the state is read in the background and must not
     move a page somebody is reading. */
  function onLiveState() {
    var route = parseRoute();
    if (cockpitMount && liveState) {
      cockpitMount.update();
      return;
    }
    if (route.name === "structure") {
      refreshLinkedFlows();
      return;
    }
    // The lineage's boxes say the status of their flow or structure.
    var usesState = ["overview", "flow", "cockpit", "longest-runs", "state", "lineage"].indexOf(route.name) !== -1;
    if (usesState) {
      var x = window.scrollX;
      var y = window.scrollY;
      // A reader typing a lineage selection keeps the box and the caret.
      var typing = null;
      var active = document.activeElement;
      ["data-lineage-selection", "data-lineage-namespace"].forEach(function (attribute) {
        if (active && active.hasAttribute && active.hasAttribute(attribute)) {
          typing = { selector: "[" + attribute + "]", caret: active.selectionStart };
        }
      });
      render();
      window.scrollTo(x, y);
      var input = typing ? document.querySelector(typing.selector) : null;
      if (input) {
        input.focus();
        try {
          input.setSelectionRange(typing.caret, typing.caret);
        } catch (error) {
          /* the focus is enough */
        }
      }
    }
  }

  /* A platform is several nld projects, and a reader lands in whichever one
     the link pointed at. The switcher is written by `nld docs catalog build`;
     a single-project site shows the project's name in its place. */
  /* What people call the project: its display_name, else its name. The tab
     carries it too, so several projects open side by side stay apart. */
  function projectTitle() {
    var project = snapshot.project || {};
    return project.display_name || project.name || "nld docs";
  }

  function renderProjectSwitcher() {
    var projects = siteConfig.projects || [];
    var host = document.getElementById("project-name");
    if (!host) {
      return;
    }
    if (projects.length < 2) {
      var name = (snapshot.project && snapshot.project.name) || "unknown project";
      var title = projectTitle();
      host.innerHTML = '<span class="project-title">' + escapeHtml(title) + "</span>";
      host.setAttribute("title", title !== name ? title + " (" + name + ")" : name);
      return;
    }
    if (isPlatform()) {
      var product = scope ? platformProduct(scope) : null;
      host.innerHTML =
        '<select class="project-switcher" aria-label="Product">' +
        '<option value=""' +
        (product ? "" : " selected") +
        ">All products</option>" +
        projects
          .map(function (project) {
            return (
              '<option value="' +
              escapeHtml(project.name) +
              '"' +
              (product && product.name === project.name ? " selected" : "") +
              ">" +
              escapeHtml(project.title || project.name) +
              "</option>"
            );
          })
          .join("") +
        "</select>";
      var picker = host.querySelector(".project-switcher");
      if (picker) {
        picker.addEventListener("change", function () {
          setScope(picker.value);
        });
      }
      return;
    }
    var current = siteConfig.project_name;
    host.innerHTML =
      '<select class="project-switcher" aria-label="Project">' +
      (siteConfig.platform_href
        ? '<option value="' + escapeHtml(siteConfig.platform_href) + '">All products</option>'
        : "") +
      projects
        .map(function (project) {
          return (
            '<option value="' +
            escapeHtml(project.href) +
            '"' +
            (project.name === current ? " selected" : "") +
            ">" +
            escapeHtml(project.title || project.name) +
            "</option>"
          );
        })
        .join("") +
      "</select>";
    var select = host.querySelector(".project-switcher");
    if (select) {
      select.addEventListener("change", function () {
        window.location.href = select.value;
      });
    }
  }

  function probeStateApi() {
    /* A published site declares its state source up front, so there is
       nothing to probe: only a served site has a health endpoint. */
    if (stateSource() === "none") {
      stateApiEnabled = false;
      liveStateError = "this site was published without a state source";
      buildNav();
      return;
    }
    if (stateSource() === "file") {
      stateApiEnabled = true;
      buildNav();
      highlightNav(parseRoute());
      if (!liveStateLoaded) {
        loadLiveState(false);
      }
      return;
    }
    if (typeof fetch !== "function") {
      stateApiEnabled = false;
      buildNav();
      return;
    }
    if (isPlatform()) {
      stateApiEnabled = platformStateSources().some(function (source) {
        return source.url;
      });
      if (!stateApiEnabled) {
        liveStateError = "no product of this catalog publishes its state";
      } else {
        if (!liveStateLoaded) {
          loadLiveState(false);
        }
        if (platformAdminBase() && parseRoute().name !== "admin") {
          loadAdminStatus();
        }
      }
      buildNav();
      highlightNav(parseRoute());
      return;
    }
    fetch("./api/health")
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (payload) {
        stateApiEnabled = Boolean(payload && payload.state_enabled);
        if (!stateApiEnabled) {
          liveStateError = "the server runs without the live-state layer";
        } else {
          if (!liveStateLoaded) {
            loadLiveState(false);
          }
          if (parseRoute().name !== "admin") {
            loadAdminStatus();
          }
        }
        buildNav();
        highlightNav(parseRoute());
      })
      .catch(function () {
        stateApiEnabled = false;
        buildNav();
        highlightNav(parseRoute());
      });
  }

  /* --------------------------------------------------------------- router */

  function parseRoute(target) {
    var hash = (target === undefined ? window.location.hash : target).replace(/^#/, "");
    if (!hash || hash === "/") {
      return { name: "overview", params: [] };
    }
    var parts = hash.replace(/^\//, "").split("/").map(decodeURIComponent);
    return { name: parts[0], params: parts.slice(1) };
  }

  function routeToHtml(route) {
    switch (route.name) {
      case "structures":
        return pageStructures();
      case "structure":
        if (route.params[1] === "model") {
          return pageStructureModel(route.params[0], route.params[2]);
        }
        if (route.params[1] === "audit") {
          return pageStructureAudit(route.params[0], route.params[2]);
        }
        return pageStructure(route.params[0]);
      case "lineage":
        return pageLineage(route.params[0]);
      case "flows":
        return pageFlows();
      case "flow":
        return pageFlow(route.params[0], route.params[1] === "run" ? route.params[2] : undefined);
      case "namespaces":
        return pageNamespaces();
      case "namespace":
        return pageNamespace(route.params[0]);
      case "entities":
        if (route.params[0] === "structure_model") {
          return pageModels();
        }
        if (route.params[0] === "structure_audit") {
          return pageAudits();
        }
        return pageEntities(route.params[0]);
      case "entity":
        var redirect = entityRedirect(route);
        if (redirect) {
          return routeToHtml(parseRoute(redirect));
        }
        return pageEntity(route.params[0], route.params[1]);
      case "cockpit":
        return pageCockpit();
      case "longest-runs":
        return pageLongestRuns();
      case "state":
        return pageState();
      case "admin":
        return pageAdmin();
      case "coverage":
        return pageCoverage();
      case "search":
        return pageSearch(route.params[0] || "", route.params[1] || null);
      default:
        return pageOverview();
    }
  }

  function render() {
    var route = parseRoute();
    var redirect = entityRedirect(route);
    if (redirect && window.history && typeof window.history.replaceState === "function") {
      window.history.replaceState(null, "", redirect);
      route = parseRoute();
    }
    closeModal(false);
    modalContents = {};
    // A sync is of the whole project: the Admin page is not narrowed.
    contentEl.innerHTML = (route.name === "admin" ? "" : scopeNotice()) + routeToHtml(route);
    window.scrollTo(0, 0);
    highlightNav(route);
    attachScopeNotice();
    attachScopeButtons();
    attachNamespacePickers();
    attachFilters();
    attachLineageInteractions();
    attachSearchFilters(route);
    attachStateRefresh();
    attachAdmin(route);
    attachModel(route);
    attachRunLineage(route);
    attachCockpit();
    cockpitLib.attachTooltip(contentEl);
    scrollToAnchor(route);
  }

  function attachStateRefresh() {
    var button = document.querySelector("[data-state-refresh]");
    if (!button) {
      return;
    }
    button.addEventListener("click", function () {
      button.disabled = true;
      button.textContent = "Reading…";
      loadLiveState(true);
    });
  }

  /* ---------------------------------------------------------------- admin */

  /* The documentation is static, built from the repository; the live state
     is synchronised into a store by the server, on a schedule and from
     here. A sync is asked for with a header a link or a form of another
     site cannot send. */
  var SYNC_REQUEST_HEADER = "X-NLD-Docs-Request";
  var ADMIN_BUSY_POLL_MS = 1500;
  var ADMIN_IDLE_POLL_MS = 30000;
  var adminStatus = null;
  var adminError = null;
  var adminNotice = null;
  var adminTimer = null;
  var adminWasBusy = false;
  // The current project's last stored state, to see a sync store a newer one.
  var adminSyncedAt = undefined;
  // On a platform, the product picked to be synced alone.
  var adminProject = null;
  // The schedule form's values while somebody edits them, then the outcome.
  var scheduleDraft = null;
  var scheduleNotice = null;
  var scheduleSaving = false;
  var MAX_SYNC_INTERVAL_MINUTES = 7 * 24 * 60;

  function hasSyncApi() {
    return stateApiEnabled !== false && stateSource() === "api" && (!isPlatform() || Boolean(platformAdminBase()));
  }

  /* On a platform, any product's endpoint reads the status and syncs every
     product; one product is synced alone through its own. */
  function adminEndpoint(scope) {
    if (!isPlatform()) {
      return "./api/admin/sync" + (scope === "all" ? "?scope=all" : "");
    }
    if (scope === "project") {
      return productSyncEndpoint(adminSyncProject(adminStatus));
    }
    return (platformAdminBase() || "./") + "api/admin/sync" + (scope === "all" ? "?scope=all" : "");
  }

  function productSyncEndpoint(name) {
    var source = platformStateSources().filter(function (item) {
      return item.name === name;
    })[0];
    return source ? cockpitLib.syncStatusUrl([source]) : null;
  }

  /* The product a platform's Admin page syncs alone: the one picked there,
     else the one the sidebar is scoped to, else the first. */
  function adminSyncProject(status) {
    var names = ((status && status.projects) || []).map(function (project) {
      return project.name;
    });
    var scoped = String(scope || "").split(".")[0];
    var picked = [adminProject, scoped].filter(function (name) {
      return name && names.indexOf(name) !== -1;
    })[0];
    return picked || names[0] || (status && status.project) || null;
  }

  function adminProjectPicker(projects, selected) {
    return (
      '<label class="admin-project">Project <select data-admin-project>' +
      projects
        .map(function (project) {
          return (
            '<option value="' +
            escapeHtml(project.name) +
            '"' +
            (project.name === selected ? " selected" : "") +
            ">" +
            escapeHtml(project.name) +
            "</option>"
          );
        })
        .join("") +
      "</select></label>"
    );
  }

  function scheduleEndpoint() {
    return (isPlatform() ? platformAdminBase() || "./" : "./") + "api/admin/schedule";
  }

  function pad2(value) {
    return (value < 10 ? "0" : "") + value;
  }

  /* The schedule is typed and read in the browser's time: a
     datetime-local field holds "YYYY-MM-DDTHH:MM" without a zone. */
  function toLocalInput(value) {
    var parsed = value ? new Date(value) : null;
    if (!parsed || isNaN(parsed.getTime())) {
      return "";
    }
    return (
      parsed.getFullYear() +
      "-" +
      pad2(parsed.getMonth() + 1) +
      "-" +
      pad2(parsed.getDate()) +
      "T" +
      pad2(parsed.getHours()) +
      ":" +
      pad2(parsed.getMinutes())
    );
  }

  function timeZoneLabel() {
    var offset = -new Date().getTimezoneOffset();
    var sign = offset < 0 ? "-" : "+";
    offset = Math.abs(offset);
    return "your time, UTC" + sign + pad2(Math.floor(offset / 60)) + ":" + pad2(offset % 60);
  }

  function formatLocalDateTime(value) {
    return toLocalInput(value).replace("T", " ");
  }

  function syncBusy(status) {
    return Boolean(status && (status.running || status.queued));
  }

  function relativeTime(value, now) {
    if (!value) {
      return "—";
    }
    var seconds = (now - new Date(value).getTime()) / 1000;
    if (isNaN(seconds)) {
      return String(value);
    }
    return seconds >= 0 ? formatDuration(seconds) + " ago" : "in " + formatDuration(-seconds);
  }

  function syncStatusBadge(status) {
    var kind = { succeeded: "ok", failed: "error" }[status] || "warn";
    return '<span class="badge ' + kind + '">' + escapeHtml(status || "unknown") + "</span>";
  }

  function loadAdminStatus() {
    if (typeof fetch !== "function") {
      adminError = "this browser cannot call the admin API";
      drawAdmin();
      return;
    }
    fetch(adminEndpoint(""), { cache: "no-store" })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(onAdminStatus)
      .catch(function (error) {
        adminError = error && error.message ? error.message : String(error);
        drawAdmin();
        scheduleAdminPoll(false);
      });
  }

  /* When a sync stored a newer state, the pages read it again: what they
     show is what the last sync stored, scheduled or asked for. */
  function onAdminStatus(payload) {
    var busy = syncBusy(payload);
    var current =
      (payload.projects || []).filter(function (project) {
        return project.name === payload.project;
      })[0] || {};
    var syncedAt = isPlatform() ? cockpitLib.syncMarker(payload, null) : current.synced_at || null;
    var stored = adminSyncedAt !== undefined && syncedAt !== adminSyncedAt;
    if (adminWasBusy && !busy) {
      adminNotice = { kind: "ok", text: "Sync finished: the pages now show the state it stored." };
    }
    if (stored || (adminWasBusy && !busy)) {
      loadLiveState(false);
    }
    adminSyncedAt = syncedAt;
    adminWasBusy = busy;
    adminStatus = payload;
    adminError = null;
    drawAdmin();
    scheduleAdminPoll(busy);
  }

  /* Every page asks, now and then, whether a sync stored a newer state:
     closely while one runs, every half minute otherwise, and not while the
     tab is hidden. */
  function scheduleAdminPoll(busy) {
    if (typeof window.setTimeout !== "function") {
      return;
    }
    window.clearTimeout(adminTimer);
    adminTimer = null;
    if (!hasSyncApi()) {
      return;
    }
    adminTimer = window.setTimeout(
      function () {
        if (document.hidden && parseRoute().name !== "admin") {
          scheduleAdminPoll(false);
        } else {
          loadAdminStatus();
        }
      },
      busy ? ADMIN_BUSY_POLL_MS : ADMIN_IDLE_POLL_MS
    );
  }

  function startSync(scope) {
    if (typeof fetch !== "function") {
      return;
    }
    var endpoint = adminEndpoint(scope);
    if (!endpoint) {
      adminNotice = { kind: "error", text: "This project has no sync endpoint on this server." };
      drawAdmin();
      return;
    }
    adminNotice = { kind: "muted", text: "Asking for a sync…" };
    drawAdmin();
    var headers = {};
    headers[SYNC_REQUEST_HEADER] = "sync";
    fetch(endpoint, { method: "POST", headers: headers, cache: "no-store" })
      .then(function (response) {
        return response.json().then(
          function (payload) {
            return { ok: response.ok, payload: payload || {} };
          },
          function () {
            return { ok: response.ok, payload: { message: "HTTP " + response.status } };
          }
        );
      })
      .then(function (answer) {
        adminNotice = {
          kind: answer.ok ? "ok" : "warn",
          text: answer.payload.message || (answer.ok ? "Sync started." : "The sync was not started."),
        };
        if (answer.payload.store) {
          onAdminStatus(answer.payload);
        } else {
          loadAdminStatus();
        }
      })
      .catch(function (error) {
        adminNotice = {
          kind: "error",
          text: "The sync could not be asked for (" + (error && error.message ? error.message : error) + ").",
        };
        drawAdmin();
      });
  }

  /* The status is drawn again on every poll; a schedule somebody is
     editing is left as it is. */
  function drawAdmin(withSchedule) {
    var host = document.getElementById("admin");
    if (!host || parseRoute().name !== "admin") {
      return;
    }
    var html = adminBody(Date.now());
    var form = typeof host.querySelector === "function" ? host.querySelector("[data-admin-schedule]") : null;
    var editing =
      !withSchedule && form && (scheduleDraft !== null || form.contains(document.activeElement));
    if (!editing) {
      host.innerHTML = html;
      return;
    }
    var scratch = document.createElement("div");
    scratch.innerHTML = html;
    ["sync", "log"].forEach(function (part) {
      var target = host.querySelector('[data-admin-part="' + part + '"]');
      var source = scratch.querySelector('[data-admin-part="' + part + '"]');
      if (target && source) {
        target.innerHTML = source.innerHTML;
      }
    });
  }

  function readScheduleForm(form) {
    return {
      enabled: Boolean(form.elements.enabled && form.elements.enabled.checked),
      interval: form.elements.interval ? form.elements.interval.value : "",
      start: form.elements.start ? form.elements.start.value : "",
    };
  }

  function saveSchedule(form) {
    var values = readScheduleForm(form);
    var saved = (adminStatus && adminStatus.schedule) || {};
    var minutes = Number(values.interval);
    var validMinutes = Math.floor(minutes) === minutes && minutes >= 1 && minutes <= MAX_SYNC_INTERVAL_MINUTES;
    var startAt = null;
    var problem = null;
    if (values.enabled && !validMinutes) {
      problem = "The interval is a whole number of minutes, from 1 to " + MAX_SYNC_INTERVAL_MINUTES + ".";
    } else if (values.start) {
      var parsed = new Date(values.start);
      if (isNaN(parsed.getTime())) {
        problem = "The start is not a date and time.";
      } else {
        startAt = parsed.toISOString();
      }
    }
    if (problem) {
      scheduleNotice = { kind: "warn", text: problem };
      drawAdmin(true);
      return;
    }
    scheduleSaving = true;
    scheduleNotice = null;
    drawAdmin(true);
    var headers = { "Content-Type": "application/json" };
    headers[SYNC_REQUEST_HEADER] = "sync";
    fetch(scheduleEndpoint(), {
      method: "POST",
      headers: headers,
      cache: "no-store",
      body: JSON.stringify({
        enabled: values.enabled,
        interval_minutes: validMinutes ? minutes : saved.interval_minutes || 15,
        start_at: startAt,
      }),
    })
      .then(function (response) {
        return response.json().then(
          function (payload) {
            return { ok: response.ok, payload: payload || {} };
          },
          function () {
            return { ok: response.ok, payload: { message: "HTTP " + response.status } };
          }
        );
      })
      .then(function (answer) {
        scheduleSaving = false;
        if (answer.ok) {
          scheduleDraft = null;
          var schedule = answer.payload.schedule || {};
          scheduleNotice = {
            kind: "ok",
            text: schedule.enabled
              ? "Saved: the state is synced every " +
                schedule.interval_minutes +
                " minute(s)" +
                (answer.payload.next_sync_at
                  ? ", next at " + formatLocalDateTime(answer.payload.next_sync_at)
                  : "") +
                "."
              : "Saved: the automatic sync is off.",
          };
          adminStatus = answer.payload;
          adminSyncedAt = undefined;
        } else {
          scheduleNotice = {
            kind: "warn",
            text: answer.payload.message || "The schedule was not saved.",
          };
        }
        drawAdmin(true);
        var again = document.querySelector("[data-admin-schedule] [type=submit]");
        if (again) {
          again.focus();
        }
      })
      .catch(function (error) {
        scheduleSaving = false;
        scheduleNotice = {
          kind: "error",
          text: "The schedule could not be saved (" + (error && error.message ? error.message : error) + ").",
        };
        drawAdmin(true);
      });
  }

  function attachAdmin(route) {
    if (route.name !== "admin" || !hasSyncApi()) {
      return;
    }
    var host = document.getElementById("admin");
    if (host && typeof host.addEventListener === "function") {
      host.addEventListener("click", function (event) {
        var button = event.target.closest ? event.target.closest("[data-admin-sync]") : null;
        if (button && !button.disabled) {
          startSync(button.getAttribute("data-admin-sync"));
        }
      });
      var onEdit = function (event) {
        var form = event.target.closest ? event.target.closest("[data-admin-schedule]") : null;
        if (!form) {
          return;
        }
        scheduleDraft = readScheduleForm(form);
        scheduleNotice = null;
        var fields = form.querySelector(".schedule-fields");
        if (fields) {
          fields.disabled = !scheduleDraft.enabled;
        }
        var hint = form.querySelector("[data-schedule-hint]");
        if (hint) {
          hint.textContent = "Not saved yet.";
        }
      };
      host.addEventListener("input", onEdit);
      host.addEventListener("change", onEdit);
      host.addEventListener("change", function (event) {
        var picker = event.target.closest ? event.target.closest("[data-admin-project]") : null;
        if (picker) {
          adminProject = picker.value;
          adminNotice = null;
          drawAdmin();
        }
      });
      host.addEventListener("submit", function (event) {
        var form = event.target.closest ? event.target.closest("[data-admin-schedule]") : null;
        if (form) {
          event.preventDefault();
          if (!scheduleSaving) {
            saveSchedule(form);
          }
        }
      });
    }
    loadAdminStatus();
  }

  function pageAdmin() {
    if (!hasSyncApi()) {
      var why =
        stateSource() === "file"
          ? "This site reads a state file written by <code class='inline'>nld docs state build</code>: " +
            "the job that runs that command is its sync."
          : "This site was not served with the live-state layer, so there is no state to sync.";
      return "<h1>Admin</h1>" + card(null, "<p>" + why + "</p>");
    }
    return (
      "<h1>Admin</h1>" +
      '<p class="page-subtitle">The documentation is built from the repository when the server ' +
      "starts. The live state is synchronised from the backends into a store, on a schedule and " +
      "when asked here, and every page reads that store.</p>" +
      '<div id="admin">' +
      adminBody(Date.now()) +
      "</div>"
    );
  }

  function adminBody(now) {
    var status = adminStatus;
    if (!status) {
      return card(
        null,
        emptyBlock(
          adminError ? "The sync status could not be read: " + adminError + "." : "Reading the sync status…"
        )
      );
    }
    if (!status.enabled) {
      return card(null, "<p>" + escapeHtml(status.message || "The live-state layer is disabled.") + "</p>");
    }
    var projects = status.projects || [];
    var platform = projects.length > 1;
    // A platform's own page picks the product to sync; a product's page is its own.
    var picker = platform && isPlatform();
    var selected = picker ? adminSyncProject(status) : status.project;
    var current =
      projects.filter(function (project) {
        return project.name === selected;
      })[0] || {};
    var lastSync = current.last_sync || null;
    var store = status.store || {};
    var running = status.running || null;
    var busy = syncBusy(status);

    var progress = running
      ? "Syncing " +
        (running.current || "") +
        (running.projects && running.projects.length > 1
          ? " (" + Math.min(running.done + 1, running.projects.length) + " of " + running.projects.length + ")"
          : "") +
        ", started " +
        relativeTime(running.started_at, now) +
        "…"
      : status.queued
        ? "A sync is queued…"
        : "";
    var buttons =
      '<div class="admin-actions">' +
      (picker ? adminProjectPicker(projects, selected) : "") +
      '<button type="button" class="action-button" data-admin-sync="project"' +
      (busy ? " disabled" : "") +
      ">" +
      (busy ? "Syncing…" : platform ? "Sync " + escapeHtml(selected) : "Sync now") +
      "</button>" +
      (platform
        ? '<button type="button" class="action-button secondary" data-admin-sync="all"' +
          (busy ? " disabled" : "") +
          ">Sync all " +
          projects.length +
          " projects</button>"
        : "") +
      (progress ? '<span class="muted">' + escapeHtml(progress) + "</span>" : "") +
      "</div>" +
      (adminNotice
        ? '<p class="admin-notice ' + escapeHtml(adminNotice.kind) + '" role="status">' +
          escapeHtml(adminNotice.text) +
          "</p>"
        : "");

    var schedule = status.schedule || { enabled: false };
    var summary = definitionList([
      [
        "Last sync",
        lastSync
          ? syncStatusBadge(lastSync.status) +
            " " +
            escapeHtml(
              relativeTime(lastSync.ended_at || lastSync.started_at, now) +
                ", " +
                lastSync.trigger +
                ", took " +
                formatDuration(lastSync.duration_seconds)
            ) +
            (lastSync.message ? ' <span class="muted">' + escapeHtml(lastSync.message) + "</span>" : "")
          : "never",
      ],
      ["State stored", current.synced_at ? escapeHtml(formatDate(current.synced_at)) : "nothing yet"],
      [
        "Automatic sync",
        escapeHtml(
          schedule.enabled
            ? "every " +
                schedule.interval_minutes +
                " minute(s)" +
                (status.next_sync_at ? ", next " + relativeTime(status.next_sync_at, now) : "")
            : "off"
        ),
      ],
      [
        "Kept",
        escapeHtml(
          "runs of the last " +
            store.retention_days +
            (store.retention_days === store.history_days
              ? " days, all shown on the pages"
              : " days; the pages show the last " + store.history_days) +
            (store.kind === "duckdb" ? "" : "; in memory, until the server stops")
        ),
      ],
    ]);

    var fallback = store.fallback_reason
      ? '<p class="admin-notice warn">' + escapeHtml(store.fallback_reason) + "</p>"
      : "";

    var projectTable = platform
      ? card(
          "Projects",
          table(
            ["Project", "State stored", "Last sync", "Took", "Flows read", "Runs stored", "Message"],
            projects.map(function (project) {
              var last = project.last_sync || {};
              return [
                escapeHtml(project.name),
                escapeHtml(project.synced_at ? relativeTime(project.synced_at, now) : "nothing yet"),
                last.status ? syncStatusBadge(last.status) : "—",
                escapeHtml(formatDuration(last.duration_seconds)),
                escapeHtml(last.flows_read === undefined ? "—" : String(last.flows_read)),
                escapeHtml(last.runs_stored === undefined ? "—" : String(last.runs_stored)),
                escapeHtml(last.message || ""),
              ];
            })
          )
        )
      : "";

    var history = (status.history || []).map(function (run) {
      var row = [escapeHtml(formatDate(run.started_at))];
      if (platform) {
        row.push(escapeHtml(run.project));
      }
      return row.concat([
        escapeHtml(run.trigger),
        syncStatusBadge(run.status),
        escapeHtml(formatDuration(run.duration_seconds)),
        escapeHtml(String(run.flows_read)),
        escapeHtml(String(run.runs_stored)),
        escapeHtml(run.message || ""),
      ]);
    });
    var historyHeaders = ["Started"]
      .concat(platform ? ["Project"] : [])
      .concat(["Trigger", "Status", "Took", "Flows read", "Runs stored", "Message"]);

    return (
      '<div data-admin-part="sync">' +
      card("Live state sync", buttons + fallback + summary) +
      "</div>" +
      '<div data-admin-part="schedule">' +
      scheduleCard(status, now, platform) +
      "</div>" +
      '<div data-admin-part="log">' +
      projectTable +
      card("Sync history", history.length ? table(historyHeaders, history) : emptyBlock("No sync yet.")) +
      "</div>"
    );
  }

  /* Off by default. On, the server syncs at the start time and every
     interval after it, whatever page is open, and the pages follow. */
  function scheduleCard(status, now, platform) {
    var saved = status.schedule || { enabled: false, interval_minutes: 15, start_at: null };
    var values = scheduleDraft || {
      enabled: Boolean(saved.enabled),
      interval: String(saved.interval_minutes || 15),
      start: saved.start_at ? toLocalInput(saved.start_at) : "",
    };
    var next = saved.enabled
      ? status.next_sync_at
        ? "Next automatic sync at " +
          formatLocalDateTime(status.next_sync_at) +
          " (" +
          relativeTime(status.next_sync_at, now) +
          ")."
        : ""
      : "Off: the state is synced when the server starts with an empty store, and when asked above.";
    return card(
      "Automatic sync",
      '<form class="schedule-form" data-admin-schedule novalidate>' +
        '<label class="schedule-switch"><input type="checkbox" name="enabled"' +
        (values.enabled ? " checked" : "") +
        " /> Sync the live state automatically</label>" +
        '<fieldset class="schedule-fields"' +
        (values.enabled ? "" : " disabled") +
        "><label>Every " +
        '<input type="number" name="interval" min="1" max="' +
        MAX_SYNC_INTERVAL_MINUTES +
        '" step="1" inputmode="numeric" value="' +
        escapeHtml(values.interval) +
        '" aria-label="Minutes between two syncs" /> minute(s)</label>' +
        '<label>starting <input type="datetime-local" name="start" value="' +
        escapeHtml(values.start) +
        '" aria-label="First automatic sync" /></label>' +
        '<span class="muted">' +
        escapeHtml(timeZoneLabel()) +
        "</span></fieldset>" +
        '<p class="muted schedule-help">Syncs run at the start time and every interval after it; ' +
        "one started by hand does not move them. Without a start time, the first runs one " +
        "interval after saving." +
        (platform ? " One schedule serves every project of the platform." : "") +
        "</p>" +
        '<div class="admin-actions"><button type="submit" class="action-button"' +
        (scheduleSaving ? " disabled" : "") +
        ">" +
        (scheduleSaving ? "Saving…" : "Save") +
        '</button><span class="muted" data-schedule-hint>' +
        escapeHtml(scheduleDraft ? "Not saved yet." : next) +
        "</span></div>" +
        (scheduleNotice
          ? '<p class="admin-notice ' +
            escapeHtml(scheduleNotice.kind) +
            '" role="status">' +
            escapeHtml(scheduleNotice.text) +
            "</p>"
          : "") +
        "</form>"
    );
  }

  function attachSearchFilters(route) {
    var buttons = document.querySelectorAll("[data-search-kind]");
    for (var index = 0; index < buttons.length; index += 1) {
      buttons[index].addEventListener("click", function (event) {
        var kind = event.currentTarget.getAttribute("data-search-kind");
        window.location.hash =
          "#/search/" + encodeSegment(route.params[0] || "") + (kind ? "/" + encodeSegment(kind) : "");
      });
    }
  }

  function scrollToAnchor(route) {
    var anchorId = null;
    if (route.name === "structure" && route.params[1] === "field" && route.params[2]) {
      anchorId = "field-" + route.params[2];
    }
    if (route.name === "entity" && route.params[2] === "term" && route.params[3]) {
      anchorId = "term-" + route.params[3];
    }
    if (!anchorId) {
      return;
    }
    var element = document.getElementById(anchorId);
    if (element) {
      element.scrollIntoView({ block: "center" });
      var row = element.closest("tr");
      if (row) {
        row.style.background = "var(--accent-soft)";
      }
    }
  }

  // The page of one asset lights the list it belongs to.
  var NAV_ROUTE_OF = { structure: "structures", flow: "flows", namespace: "namespaces" };

  function highlightNav(route) {
    var links = navEl.querySelectorAll("a");
    var current = NAV_ROUTE_OF[route.name] || route.name || "";
    for (var index = 0; index < links.length; index += 1) {
      var link = links[index];
      var target = link.getAttribute("href").replace(/^#/, "").replace(/^\//, "");
      var active = target.split("/")[0] === current;
      if (current === "entities" || current === "entity") {
        active = target === "entities/" + encodeSegment(route.params[0] || "");
      }
      link.className = active ? "active" : "";
    }
    // A menu is lit when the page is one of its sub-menu's.
    var menus = navEl.querySelectorAll(".nav-menu");
    for (var position = 0; position < menus.length; position += 1) {
      var button = menus[position].querySelector(".nav-menu-button");
      if (button) {
        button.className =
          "nav-menu-button" + (menus[position].querySelector("a.active") ? " active" : "");
      }
    }
  }

  /* ------------------------------------------------------------------ nav */

  /* ---------------------------------------------------------------- icons */

  /* Drawn here, stroke only, so they take the colour of the text around them
     and the page keeps no dependency and no extra file. */
  var ICON_PATHS = {
    overview: '<path d="M3.5 10.5 12 3.5l8.5 7"/><path d="M5.5 9v11.5h13V9"/><path d="M10 20.5v-6h4v6"/>',
    cockpit: '<path d="M4.6 18.5a8.5 8.5 0 1 1 14.8 0"/><path d="m12 13.5 4.2-4.2"/><circle cx="12" cy="13.5" r="1.4"/>',
    longest: '<circle cx="12" cy="13.5" r="7"/><path d="M12 13.5V9.5"/><path d="M10 3.5h4M12 3.5v3"/><path d="m18.2 7.3 1.3-1.3"/>',
    namespaces:
      '<path d="M3.5 6.5A1.5 1.5 0 0 1 5 5h4l2 2.2h8A1.5 1.5 0 0 1 20.5 8.7v9.8A1.5 1.5 0 0 1 19 20H5a1.5 1.5 0 0 1-1.5-1.5z"/>',
    flows:
      '<rect x="3.5" y="4" width="7" height="6" rx="1.5"/><rect x="13.5" y="14" width="7" height="6" rx="1.5"/><path d="M7 10v4a3 3 0 0 0 3 3h3.5"/>',
    lineage:
      '<circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="5.5" r="2.5"/><circle cx="18" cy="18.5" r="2.5"/><path d="m8.2 10.8 7.6-4.1M8.2 13.2l7.6 4.1"/>',
    state: '<path d="M3 12h4l2.5-6.5 5 13 2.5-6.5H21"/>',
    admin:
      '<circle cx="12" cy="12" r="3"/><circle cx="12" cy="12" r="6.5"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1"/>',
    governance: '<path d="M12 3 5 6v5.5c0 4.3 2.9 8 7 9.5 4.1-1.5 7-5.2 7-9.5V6z"/><path d="m9 12 2 2 4-4"/>',
    scheduling: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    structure: '<rect x="3.5" y="4.5" width="17" height="15" rx="1.5"/><path d="M3.5 9.5h17M3.5 14.5h17M9.5 9.5v10"/>',
    sliders:
      '<path d="M5 4v6M5 14v6M12 4v2M12 10v10M19 4v10M19 18v2"/><circle cx="5" cy="12" r="2"/><circle cx="12" cy="8" r="2"/><circle cx="19" cy="16" r="2"/>',
    vocabulary:
      '<path d="M3.5 5.5A1.5 1.5 0 0 1 5 4h6v16H5a1.5 1.5 0 0 1-1.5-1.5z"/><path d="M20.5 5.5A1.5 1.5 0 0 0 19 4h-6v16h6a1.5 1.5 0 0 0 1.5-1.5z"/>',
    grid:
      '<rect x="4" y="4" width="6.5" height="6.5" rx="1.2"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.2"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.2"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.2"/>',
    search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.4-4.4"/>',
    filter: '<path d="M4 5h16l-6.2 7.4V19l-3.6-1.8v-4.8z"/>',
    theme: '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 0 0 16z" fill="currentColor"/>',
    collapse: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M9 4.5v15"/><path d="m15.5 10-2 2 2 2"/>',
    expand: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M9 4.5v15"/><path d="m13.5 10 2 2-2 2"/>',
    platform: '<path d="M19 12H5"/><path d="m11 6-6 6 6 6"/>',
    chevron: '<path d="m9.5 6 6 6-6 6"/>',
  };

  function iconSvg(name) {
    return (
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" ' +
      'stroke-linecap="round" stroke-linejoin="round" focusable="false" aria-hidden="true">' +
      (ICON_PATHS[name] || ICON_PATHS.grid) +
      "</svg>"
    );
  }

  function icon(name) {
    return '<span class="nav-icon" aria-hidden="true">' + iconSvg(name) + "</span>";
  }

  /* ----------------------------------------------------------------- nav */

  /* Entity types are grouped by the category the registry gives them, in
     nld-core's display order; one the registry does not know comes after. */
  var CATEGORY_ORDER = [
    "Configuration",
    "Structure",
    "Structure Configuration",
    "Data Flow",
    "Scheduling",
    "Vocabulary",
    "Governance",
  ];
  var CATEGORY_ICONS = {
    configuration: "sliders",
    structure: "structure",
    "structure configuration": "sliders",
    "data flow": "flows",
    scheduling: "scheduling",
    vocabulary: "vocabulary",
    governance: "governance",
  };
  var OTHER_CATEGORY = "Other";

  function categoryRank(category) {
    var rank = CATEGORY_ORDER.indexOf(category);
    if (rank !== -1) {
      return rank;
    }
    return category === OTHER_CATEGORY ? CATEGORY_ORDER.length + 1 : CATEGORY_ORDER.length;
  }

  /* href comes first: the node test-suite reads the links out of the markup. */
  function navLink(href, label, iconName, count) {
    return (
      '<a href="' +
      href +
      '" data-label="' +
      escapeHtml(label) +
      '">' +
      icon(iconName) +
      '<span class="nav-text">' +
      escapeHtml(label) +
      "</span>" +
      (count === undefined ? "" : '<span class="count">' + count + "</span>") +
      "</a>"
    );
  }

  function subLink(href, label, count) {
    return (
      '<a href="' +
      href +
      '"><span>' +
      escapeHtml(label) +
      '</span><span class="count">' +
      count +
      "</span></a>"
    );
  }

  /* A menu shows its sub-menu over the page, beside the sidebar. */
  function navMenu(category, links) {
    var id = "nav-menu-" + category.toLowerCase().replace(/[^a-z0-9]+/g, "-");
    return (
      '<div class="nav-menu" data-menu="' +
      escapeHtml(category) +
      '"><button type="button" class="nav-menu-button" aria-haspopup="true" aria-expanded="false" ' +
      'aria-controls="' +
      id +
      '" data-label="' +
      escapeHtml(category) +
      '">' +
      icon(CATEGORY_ICONS[category.toLowerCase()] || "grid") +
      '<span class="nav-text">' +
      escapeHtml(category) +
      '</span><span class="nav-caret" aria-hidden="true">' +
      iconSvg("chevron") +
      '</span></button><div class="nav-submenu" id="' +
      id +
      '" role="group" aria-label="' +
      escapeHtml(category) +
      '"><div class="nav-submenu-title">' +
      escapeHtml(category) +
      "</div>" +
      links.join("") +
      "</div></div>"
    );
  }

  // Read on the pages of a structure, not listed in the sidebar.
  var OPENED_FROM_STRUCTURES = { structure_model: true, structure_audit: true };

  function buildNav() {
    var counts = snapshot.counts || {};
    var html = [
      navLink("#/", "Overview", "overview"),
      stateApiEnabled !== false ? navLink("#/cockpit", "Cockpit", "cockpit") : "",
      stateApiEnabled !== false ? navLink("#/longest-runs", "Longest runs", "longest") : "",
      navLink("#/namespaces", "Namespaces", "namespaces", scoped(snapshot.namespaces).length),
      navLink("#/flows", "Flows", "flows", scope ? scoped(snapshot.flows).length : counts.flows || 0),
      navLink("#/lineage", "Lineage", "lineage"),
      stateApiEnabled !== false ? navLink("#/state", "Live state", "state") : "",
    ];

    var structuresLink = subLink(
      "#/structures",
      "Structures",
      scope ? scoped(snapshot.structures).length : counts.structure || 0
    );
    var structureCategory = null;
    var grouped = {};
    (snapshot.entity_types || []).forEach(function (entityType) {
      if (entityType.name === "structure") {
        structureCategory = entityType.category || OTHER_CATEGORY;
        grouped[structureCategory] = grouped[structureCategory] || [];
        return;
      }
      if (entityType.name === "flows" || OPENED_FROM_STRUCTURES[entityType.name]) {
        return;
      }
      var list = scopedEntities(entitiesByType[entityType.name]);
      if (!list.length) {
        return;
      }
      var category = entityType.category || OTHER_CATEGORY;
      grouped[category] = grouped[category] || [];
      grouped[category].push(entityType);
    });
    if (structureCategory === null) {
      grouped.Structure = grouped.Structure || [];
      structureCategory = "Structure";
    }

    var menus = Object.keys(grouped)
      .sort(function (left, right) {
        return categoryRank(left) - categoryRank(right) || left.localeCompare(right);
      })
      .map(function (category) {
        // Structures are the entity of their own category: they open it.
        var links = category === structureCategory ? [structuresLink] : [];
        grouped[category].forEach(function (entityType) {
          links.push(
            subLink(
              "#/entities/" + encodeSegment(entityType.name),
              entityType.display_name,
              scopedEntities(entitiesByType[entityType.name]).length
            )
          );
        });
        return navMenu(category, links);
      });

    html.push('<div class="nav-separator" role="presentation"></div>');
    html = html.concat(menus);
    if (hasSyncApi()) {
      html.push('<div class="nav-separator" role="presentation"></div>');
      html.push(navLink("#/admin", "Admin", "admin"));
    }

    closeNavMenu(false);
    navEl.innerHTML = '<div class="nav-items">' + html.join("") + "</div>";
    highlightNav(parseRoute());
  }

  /* ------------------------------------------------------- sidebar overlay */

  var SIDEBAR_STORAGE_KEY = "nld-docs-sidebar";
  var MENU_OPEN_DELAY_MS = 60;
  var MENU_CLOSE_DELAY_MS = 220;
  var openMenuEl = null;
  var openToolEl = null;
  var menuTimer = null;
  var navTip = null;

  function appEl() {
    return document.getElementById("app");
  }

  function hasClass(element, name) {
    return Boolean(element) && (" " + element.className + " ").indexOf(" " + name + " ") !== -1;
  }

  function sidebarCollapsed() {
    return hasClass(appEl(), "sidebar-collapsed");
  }

  function narrowScreen() {
    return Boolean(window.matchMedia && window.matchMedia("(max-width: 860px)").matches);
  }

  /* An overlay is placed beside the sidebar, level with what opened it,
     and kept on the screen. On a narrow screen it opens in place. */
  function placeBesideSidebar(panel, anchor) {
    if (narrowScreen()) {
      panel.style.left = "";
      panel.style.top = "";
      return;
    }
    var sidebar = document.getElementById("sidebar").getBoundingClientRect();
    var rect = anchor.getBoundingClientRect();
    panel.style.left = Math.round(sidebar.right - 1) + "px";
    var top = Math.min(rect.top - 8, window.innerHeight - panel.offsetHeight - 8);
    panel.style.top = Math.round(Math.max(8, top)) + "px";
  }

  function openNavMenu(menu, focusFirst) {
    window.clearTimeout(menuTimer);
    if (openMenuEl && openMenuEl !== menu) {
      closeNavMenu(false);
    }
    closeTool(false);
    hideNavTip();
    menu.classList.add("open");
    var button = menu.querySelector(".nav-menu-button");
    button.setAttribute("aria-expanded", "true");
    placeBesideSidebar(menu.querySelector(".nav-submenu"), button);
    openMenuEl = menu;
    if (focusFirst) {
      var first = menu.querySelector(".nav-submenu a");
      if (first) {
        first.focus();
      }
    }
  }

  function closeNavMenu(returnFocus) {
    window.clearTimeout(menuTimer);
    if (!openMenuEl) {
      return;
    }
    var menu = openMenuEl;
    openMenuEl = null;
    menu.classList.remove("open");
    var button = menu.querySelector(".nav-menu-button");
    if (button) {
      button.setAttribute("aria-expanded", "false");
      if (returnFocus) {
        button.focus();
      }
    }
  }

  /* In the reduced sidebar the search and the namespace picker open over
     the page from their icon. */
  function toolBox(name) {
    return document.getElementById(name === "search" ? "search-box" : "scope-box");
  }

  function openTool(name) {
    closeNavMenu(false);
    hideNavTip();
    var box = toolBox(name);
    var button = document.querySelector('[data-rail="' + name + '"]');
    if (!box || !button) {
      return;
    }
    if (openToolEl && openToolEl !== box) {
      closeTool(false);
    }
    box.classList.add("floating");
    button.setAttribute("aria-expanded", "true");
    placeBesideSidebar(box, button);
    openToolEl = box;
    var input = box.querySelector("input");
    if (input) {
      input.focus();
    }
  }

  function closeTool(returnFocus) {
    if (!openToolEl) {
      return;
    }
    var box = openToolEl;
    openToolEl = null;
    box.classList.remove("floating");
    box.style.left = "";
    box.style.top = "";
    var name = box.id === "search-box" ? "search" : "scope";
    var button = document.querySelector('[data-rail="' + name + '"]');
    if (button) {
      button.setAttribute("aria-expanded", "false");
      if (returnFocus) {
        button.focus();
      }
    }
  }

  function closeOverlays() {
    closeNavMenu(false);
    closeTool(false);
    hideNavTip();
  }

  /* The reduced sidebar shows icons only: their names appear beside them. */
  function showNavTip(element) {
    if (!sidebarCollapsed() || narrowScreen()) {
      return;
    }
    var label = element.getAttribute("data-label");
    if (!label) {
      return;
    }
    if (!navTip) {
      navTip = document.createElement("div");
      navTip.className = "nav-tip";
      navTip.setAttribute("role", "tooltip");
      document.body.appendChild(navTip);
    }
    navTip.textContent = label;
    navTip.hidden = false;
    var rect = element.getBoundingClientRect();
    var sidebar = document.getElementById("sidebar").getBoundingClientRect();
    navTip.style.left = Math.round(sidebar.right + 6) + "px";
    navTip.style.top = Math.round(rect.top + rect.height / 2 - navTip.offsetHeight / 2) + "px";
  }

  function hideNavTip() {
    if (navTip) {
      navTip.hidden = true;
    }
  }

  function setSidebarCollapsed(collapsed) {
    var app = appEl();
    if (!app) {
      return;
    }
    closeOverlays();
    if (collapsed) {
      app.classList.add("sidebar-collapsed");
    } else {
      app.classList.remove("sidebar-collapsed");
    }
    var toggle = document.getElementById("sidebar-toggle");
    if (toggle) {
      var label = collapsed ? "Expand the sidebar" : "Reduce the sidebar";
      toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
      toggle.setAttribute("data-label", label);
      toggle.setAttribute("aria-label", label);
      toggle.innerHTML = icon(collapsed ? "expand" : "collapse") + '<span class="nav-text">' + label + "</span>";
    }
    try {
      window.localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "collapsed" : "expanded");
    } catch (error) {
      /* the choice then lasts for this visit only */
    }
  }

  function menuOf(target) {
    return target && target.closest ? target.closest(".nav-menu") : null;
  }

  function focusSibling(menu, step) {
    var links = Array.prototype.slice.call(menu.querySelectorAll(".nav-submenu a"));
    var index = links.indexOf(document.activeElement);
    var next = links[(index + step + links.length) % links.length];
    if (next) {
      next.focus();
    }
  }

  /* Bound once: the nav is drawn again on every scope change, the
     listeners stay on the elements that outlive it. */
  function initSidebar() {
    var app = appEl();
    var sidebar = document.getElementById("sidebar");
    if (!app || !sidebar || typeof sidebar.addEventListener !== "function") {
      return;
    }
    var nodes = document.querySelectorAll("[data-icon]");
    for (var index = 0; index < nodes.length; index += 1) {
      nodes[index].innerHTML = iconSvg(nodes[index].getAttribute("data-icon"));
    }
    var stored = null;
    try {
      stored = window.localStorage.getItem(SIDEBAR_STORAGE_KEY);
    } catch (error) {
      stored = null;
    }
    setSidebarCollapsed(stored === "collapsed");

    var toggle = document.getElementById("sidebar-toggle");
    if (toggle) {
      toggle.addEventListener("click", function () {
        setSidebarCollapsed(!sidebarCollapsed());
      });
    }

    navEl.addEventListener("mouseover", function (event) {
      var menu = menuOf(event.target);
      if (!menu || narrowScreen()) {
        return;
      }
      window.clearTimeout(menuTimer);
      if (menu !== openMenuEl) {
        menuTimer = window.setTimeout(function () {
          openNavMenu(menu, false);
        }, MENU_OPEN_DELAY_MS);
      }
    });
    navEl.addEventListener("mouseout", function (event) {
      var menu = menuOf(event.target);
      if (!menu || (event.relatedTarget && menu.contains(event.relatedTarget))) {
        return;
      }
      window.clearTimeout(menuTimer);
      if (menu === openMenuEl && menu.contains(document.activeElement)) {
        return;
      }
      menuTimer = window.setTimeout(function () {
        if (menu === openMenuEl) {
          closeNavMenu(false);
        }
      }, MENU_CLOSE_DELAY_MS);
    });
    navEl.addEventListener("click", function (event) {
      var button = event.target.closest ? event.target.closest(".nav-menu-button") : null;
      if (!button) {
        return;
      }
      var menu = menuOf(button);
      if (menu === openMenuEl && event.detail !== 0) {
        // A hover opened it: a click keeps it open rather than closing it.
        return;
      }
      if (menu === openMenuEl) {
        closeNavMenu(false);
      } else {
        // A keyboard press (detail 0) moves into the sub-menu.
        openNavMenu(menu, event.detail === 0);
      }
    });
    navEl.addEventListener("keydown", function (event) {
      var menu = menuOf(event.target);
      if (!menu) {
        return;
      }
      var onButton = hasClass(event.target, "nav-menu-button");
      if (onButton && (event.key === "ArrowRight" || event.key === "ArrowDown")) {
        event.preventDefault();
        openNavMenu(menu, true);
      } else if (!onButton && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
        event.preventDefault();
        focusSibling(menu, event.key === "ArrowDown" ? 1 : -1);
      } else if (event.key === "Escape" || (!onButton && event.key === "ArrowLeft")) {
        event.preventDefault();
        closeNavMenu(true);
      }
    });
    navEl.addEventListener("focusout", function (event) {
      var menu = menuOf(event.target);
      if (menu && menu === openMenuEl && !(event.relatedTarget && menu.contains(event.relatedTarget))) {
        closeNavMenu(false);
      }
    });

    sidebar.addEventListener("click", function (event) {
      var rail = event.target.closest ? event.target.closest("[data-rail]") : null;
      if (!rail) {
        return;
      }
      var box = toolBox(rail.getAttribute("data-rail"));
      if (box && box === openToolEl) {
        closeTool(false);
      } else {
        openTool(rail.getAttribute("data-rail"));
      }
    });
    sidebar.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && openToolEl && openToolEl.contains(event.target)) {
        closeTool(true);
      }
    });
    sidebar.addEventListener("mouseover", function (event) {
      var labelled = event.target.closest ? event.target.closest("[data-label]") : null;
      if (labelled && !hasClass(labelled, "nav-menu-button")) {
        showNavTip(labelled);
      }
    });
    sidebar.addEventListener("mouseout", function (event) {
      var labelled = event.target.closest ? event.target.closest("[data-label]") : null;
      if (labelled && !(event.relatedTarget && labelled.contains(event.relatedTarget))) {
        hideNavTip();
      }
    });

    document.addEventListener("click", function (event) {
      var target = event.target;
      if (openMenuEl && !openMenuEl.contains(target)) {
        closeNavMenu(false);
      }
      if (openToolEl && !openToolEl.contains(target) && !(target.closest && target.closest("[data-rail]"))) {
        closeTool(false);
      }
    });
    window.addEventListener("hashchange", closeOverlays);
    window.addEventListener("resize", closeOverlays);
  }

  /* ---------------------------------------------------------------- index */

  function tokenise(values) {
    var tokens = {};
    values.forEach(function (value) {
      if (value === null || value === undefined) {
        return;
      }
      String(value)
        .toLowerCase()
        .split(/[^a-z0-9]+/)
        .filter(Boolean)
        .forEach(function (token) {
          tokens[token] = true;
        });
    });
    return Object.keys(tokens);
  }

  function indexEntry(entry) {
    var keywords = entry.keywords || [];
    var haystack = [entry.name, entry.namespace || ""]
      .concat(keywords)
      .concat(entry.text || [])
      .join(" ")
      .toLowerCase();
    searchIndex.push({
      name: entry.name,
      nameLower: String(entry.name).toLowerCase(),
      kind: entry.kind,
      namespace: entry.namespace,
      href: entry.href,
      context: entry.context || "",
      tokens: tokenise([entry.name].concat(keywords)),
      haystack: haystack,
      boost: entry.boost || 0,
    });
  }

  function flattenFields(fields, collected) {
    (fields || []).forEach(function (field) {
      collected.push(field);
      flattenFields(field.fields, collected);
    });
    return collected;
  }

  function buildIndexes() {
    (snapshot.structures || []).forEach(function (structure) {
      structureById[structure.node_id] = structure;
      var fields = flattenFields(structure.fields, []);
      indexEntry({
        name: structure.name,
        kind: "structure",
        namespace: structure.namespace,
        href: "#/structure/" + encodeSegment(structure.node_id),
        context: structure.short_description || structure.description || structure.node_id,
        keywords: [structure.node_id, structure.structure_type, structure.short_name]
          .concat(structure.tags || [])
          .concat(structure.templates || [])
          .concat(structure.primary_key_fields || [])
          .concat(
            fields.map(function (field) {
              return field.name;
            })
          ),
        text: [structure.description, structure.short_description]
          .concat(
            (structure.data_owners || []).concat(structure.technical_owners || []).map(function (owner) {
              return owner.team;
            })
          )
          .concat(
            Object.keys(structure.properties || {}).map(function (key) {
              return key + " " + structure.properties[key];
            })
          )
          .concat(
            Object.keys(structure.business_metadata || {}).map(function (key) {
              return key + " " + structure.business_metadata[key];
            })
          ),
        boost: 5,
      });
      fields.forEach(function (field) {
        indexEntry({
          name: field.name,
          kind: "field",
          namespace: structure.namespace,
          href:
            "#/structure/" +
            encodeSegment(structure.node_id) +
            "/field/" +
            encodeSegment(field.name),
          context: structure.node_id + " · " + (field.data_type || ""),
          keywords: [structure.node_id, field.data_type, field.from_template].concat(
            field.characterisations || []
          ),
          text: [field.description, field.short_description],
        });
      });
    });

    (snapshot.flows || []).forEach(function (flow) {
      flowById[flow.node_id] = flow;
      indexEntry({
        name: flow.name,
        kind: "flow",
        namespace: flow.namespace,
        href: "#/flow/" + encodeSegment(flow.node_id),
        context: flow.target_structure ? "→ " + flow.target_structure : flow.node_id,
        keywords: [
          flow.node_id,
          flow.target_structure,
          flow.write_strategy,
          flow.task_type,
          flow.task,
          flow.incremental && flow.incremental.type,
        ]
          .concat(
            (flow.predecessors || []).map(function (predecessor) {
              return predecessor.full_path;
            })
          )
          .concat(
            (flow.schedules || []).map(function (schedule) {
              return schedule.environment;
            })
          )
          .concat(Object.keys(flow.field_lineage || {})),
        text: [flow.owner ? flow.owner.team : ""].concat(
          (flow.documentation || []).map(function (block) {
            return block.content;
          })
        ),
        boost: 5,
      });
    });

    (snapshot.namespaces || []).forEach(function (namespace) {
      namespaceByName[namespace.namespace] = namespace;
      indexEntry({
        name: namespaceLabel(namespace.namespace),
        kind: "namespace",
        namespace: namespace.namespace,
        href: "#/namespace/" + encodeSegment(namespace.namespace),
        context:
          Object.keys(namespace.entity_counts || {})
            .map(function (key) {
              return key + ": " + namespace.entity_counts[key];
            })
            .join(", ") || "namespace",
        keywords: [namespace.namespace],
        text: (namespace.documentation || []).map(function (block) {
          return block.content;
        }),
      });
    });

    (snapshot.entity_types || []).forEach(function (entityType) {
      if (
        entityType.name === "structure" ||
        entityType.name === "flows" ||
        OPENED_FROM_STRUCTURES[entityType.name]
      ) {
        return;
      }
      if (!(entitiesByType[entityType.name] || []).length) {
        return;
      }
      indexEntry({
        name: entityType.display_name,
        kind: "entity type",
        namespace: ".",
        href: "#/entities/" + encodeSegment(entityType.name),
        context: entityType.count + " asset(s) · " + entityType.folder_name,
        keywords: [entityType.name, entityType.category, entityType.folder_name],
      });
    });

    Object.keys(entitiesByType).forEach(function (entityType) {
      (entitiesByType[entityType] || []).forEach(function (entity) {
        var payload = entity.payload || {};
        var extra = [];
        if (payload.field && payload.field.name) {
          extra.push(payload.field.name, payload.field.data_type);
        }
        if (payload.field_templates) {
          extra = extra.concat(payload.field_templates);
        }
        if (payload.tags) {
          extra = extra.concat(payload.tags);
        }
        if (payload.team) {
          extra.push(payload.team);
        }
        var href = "#/entity/" + encodeSegment(entityType) + "/" + encodeSegment(entity.node_id);
        if (OPENED_FROM_STRUCTURES[entityType]) {
          href = entityRedirect({ name: "entity", params: [entityType, entity.node_id] });
          if (!href) {
            return;
          }
        }
        indexEntry({
          name: entity.name,
          kind: entity.display_name.toLowerCase(),
          namespace: entity.namespace,
          href: href,
          context: entity.description || entity.node_id,
          keywords: [entity.node_id, entity.category].concat(extra),
          text: [entity.description].concat(
            (entity.documentation || []).map(function (block) {
              return block.content;
            })
          ),
        });
      });
    });

    (snapshot.terms || []).forEach(function (term) {
      (termsByDictionary[term.dictionary_node_id] =
        termsByDictionary[term.dictionary_node_id] || []).push(term);
      var translationNames = [];
      (term.translations || []).forEach(function (translation) {
        translationNames.push(translation.name, translation.plural);
        translationNames = translationNames.concat(translation.synonyms || []);
      });
      indexEntry({
        name: term.name,
        kind: "business term",
        namespace: term.namespace,
        href:
          "#/entity/business_dictionary/" +
          encodeSegment(term.dictionary_node_id) +
          "/term/" +
          encodeSegment(term.name),
        context: term.description || term.dictionary,
        keywords: [term.plural, term.dictionary]
          .concat(term.synonyms || [])
          .concat(term.related_terms || [])
          .concat(translationNames),
        text: [term.description],
        boost: 3,
      });
    });
  }

  /* ----------------------------------------------------------------- boot */

  function initTheme() {
    var stored = null;
    try {
      stored = window.localStorage.getItem("nld-docs-theme");
    } catch (error) {
      stored = null;
    }
    var prefersDark =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.setAttribute(
      "data-theme",
      stored || (prefersDark ? "dark" : "light")
    );

    var toggle = document.getElementById("theme-toggle");
    toggle.addEventListener("click", function () {
      var next =
        document.documentElement.getAttribute("data-theme") === "dark"
          ? "light"
          : "dark";
      document.documentElement.setAttribute("data-theme", next);
      try {
        window.localStorage.setItem("nld-docs-theme", next);
      } catch (error) {
        /* storage is a convenience here, never a requirement */
      }
    });
  }

  function initSearch() {
    var container = searchInput.parentNode;
    var results = document.createElement("div");
    results.className = "search-results";
    results.hidden = true;
    container.appendChild(results);
    var timer = null;

    function close() {
      results.hidden = true;
      results.innerHTML = "";
      searchSelection = -1;
    }

    function renderResults() {
      var query = searchInput.value.trim();
      if (!query) {
        close();
        return;
      }
      var matches = searchMatches(query, 12, null);
      var others = otherProjectMatches(query, 6);
      searchSelection = -1;
      if (!matches.length && !others.length) {
        results.innerHTML = '<div class="result-empty">No asset matches.</div>';
        results.hidden = false;
        return;
      }
      results.innerHTML =
        matches
          .map(function (item) {
            return (
              '<a href="' +
              item.href +
              '"><span class="result-name">' +
              highlight(item.name, query) +
              '</span><span class="result-meta"><span class="result-kind">' +
              escapeHtml(item.kind) +
              "</span>" +
              escapeHtml(namespaceLabel(item.namespace)) +
              (item.context ? " · " + escapeHtml(item.context) : "") +
              "</span></a>"
            );
          })
          .join("") +
        others
          .map(function (item) {
            return (
              '<a href="' +
              escapeHtml(item.href) +
              '"><span class="result-name">' +
              highlight(displayName(item.id), query) +
              '</span><span class="result-meta"><span class="result-kind">' +
              escapeHtml(item.kind) +
              "</span>" +
              escapeHtml(item.projectTitle) +
              " ↗</span></a>"
            );
          })
          .join("") +
        '<a href="#/search/' +
        encodeSegment(query) +
        '"><span class="result-meta">All results for "' +
        escapeHtml(query) +
        '" ↵</span></a>';
      results.hidden = false;
    }

    function moveSelection(delta) {
      var links = results.querySelectorAll("a");
      if (!links.length) {
        return;
      }
      searchSelection = (searchSelection + delta + links.length) % links.length;
      for (var index = 0; index < links.length; index += 1) {
        links[index].className = index === searchSelection ? "selected" : "";
      }
      links[searchSelection].scrollIntoView({ block: "nearest" });
    }

    searchInput.addEventListener("input", function () {
      if (timer) {
        window.clearTimeout(timer);
      }
      timer = window.setTimeout(renderResults, 80);
    });
    searchInput.addEventListener("focus", renderResults);
    searchInput.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        moveSelection(1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        moveSelection(-1);
      } else if (event.key === "Escape") {
        close();
      } else if (event.key === "Enter") {
        var links = results.querySelectorAll("a");
        if (searchSelection >= 0 && links[searchSelection]) {
          var target = links[searchSelection].getAttribute("href");
          if (target.charAt(0) === "#") {
            window.location.hash = target;
          } else {
            window.location.href = target;
          }
        } else {
          window.location.hash = "#/search/" + encodeSegment(searchInput.value.trim());
        }
        close();
      }
    });
    results.addEventListener("click", function () {
      close();
    });
    document.addEventListener("click", function (event) {
      if (!container.contains(event.target)) {
        close();
      }
    });
  }

  /* A project of a platform links back to the page they all share. */
  function renderPlatformLink() {
    var link = document.getElementById("platform-link");
    if (link && siteConfig.platform_href) {
      link.setAttribute("href", siteConfig.platform_href);
      link.hidden = false;
    }
  }

  function init() {
    document.title = projectTitle();
    renderPlatformLink();
    renderProjectSwitcher();
    document.getElementById("generated-at").textContent =
      "generated " + formatDate(snapshot.meta && snapshot.meta.generated_at);
    buildIndexes();
    loadPlatformIndex();
    loadScope();
    renderScope();
    buildNav();
    initSidebar();
    loadLineagePreferences();
    loadRunGraphOptions();
    initTheme();
    initSearch();
    document.addEventListener("click", onModalClick);
    document.addEventListener("click", onColumnChooserClick);
    document.addEventListener("change", onColumnChooserChange);
    document.addEventListener("keydown", onModalKeydown, true);
    window.addEventListener("hashchange", render);
    render();
    probeStateApi();
  }

  init();

  /* The pure rendering functions are exposed for the node test-suite only;
     the page itself never reads this object. */
  window.NLD_DOCS_TEST_API = {
    escapeHtml: escapeHtml,
    scheduleTickLabel: scheduleTickLabel,
    siteEnvironment: siteEnvironment,
    ruleBadgeText: ruleBadgeText,
    alignmentBadgeText: alignmentBadgeText,
    scheduleBadgesOf: scheduleBadgesOf,
    highlightSql: highlightSql,
    parseRoute: parseRoute,
    render: render,
    renderMarkdown: renderMarkdown,
    routeToHtml: routeToHtml,
    safeHref: safeHref,
    searchMatches: searchMatches,
    displayId: displayId,
    initialLineageView: initialGraphView,
    layeredLayout: layeredLayout,
    graphNodeSvg: graphNodeSvg,
    lineageMenuItems: function (key) {
      var node = lineageDrawn ? lineageDrawn.nodeByKey[key] : null;
      return node ? lineageMenuItems(node) : null;
    },
    namespaceMatches: namespaceMatches,
    setLineageOptions: function (options) {
      Object.keys(options).forEach(function (key) {
        lineageOptions[key] = options[key];
      });
    },
    setHideTemplateFields: function (hidden) {
      setHideTemplateFields(hidden);
    },
    setAdminStatus: function (payload, error) {
      adminStatus = payload;
      adminError = error || null;
    },
    adminEndpoint: adminEndpoint,
    setAdminProject: function (name) {
      adminProject = name || null;
    },
    setScope: function (value) {
      scope = value || "";
      buildNav();
    },
    setStateApiEnabled: function (enabled) {
      stateApiEnabled = enabled;
      buildNav();
    },
    auditCard: auditCard,
    cardinalitySign: cardinalitySign,
    humanise: humanise,
    modelCommonPrefix: modelCommonPrefix,
    separateModelLabels: separateModelLabels,
    executionLineage: executionLineage,
    executionGraph: executionGraph,
    mergeLiveStates: mergeLiveStates,
    runGraphLayout: runGraphLayout,
    flowMenuItems: flowMenuItems,
    wheelZoomFactor: wheelZoomFactor,
    setRunGraphSelected: function (key) {
      runGraphSelected = key || null;
    },
    setRunGraphOptions: function (options) {
      Object.keys(options).forEach(function (key) {
        runGraphOptions[key] = options[key];
      });
    },
    setPlatformIndex: function (index) {
      platformIndex = index;
      externalOwners = null;
      otherProjectRuns = {};
    },
    runWorld: runWorld,
    runsReadBy: runsReadBy,
    sortCharacterisations: sortCharacterisations,
    modelOf: modelOf,
    fieldColumns: fieldColumns,
    fieldsTable: fieldsTable,
    modalContent: function (id) {
      return modalContents[id] || null;
    },
    normaliseFieldColumns: normaliseFieldColumns,
    projectTitle: projectTitle,
    setFieldColumns: setFieldColumns,
    setLiveState: function (state, error) {
      liveState = state;
      liveStateError = error || null;
      liveStateLoaded = true;
    },
  };
})();

/* ClickThrough — Frontend v1.2
   A desktop program interface built on the YZ Programs · Desktop system.
   Data comes from the exported snapshot in data.js; no build step. */

(function () {
  "use strict";

  var DATA = window.CT_DATA || { projects: [], scenarios: {} };
  var indexRows = [];
  var selectedProject = "";
  var liveTimer = null;
  var liveSignature = "";

  function $(selector, root) {
    return (root || document).querySelector(selector);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function append(parent) {
    for (var i = 1; i < arguments.length; i++) {
      if (arguments[i]) parent.appendChild(arguments[i]);
    }
    return parent;
  }

  function num(value) {
    var n = Number(value);
    return isFinite(n) ? n.toLocaleString("en-AU") : "—";
  }

  function pct(value) {
    var n = Number(value);
    return isFinite(n) ? Math.round(n * 100) + "%" : "—";
  }

  function severity(value) {
    var n = Number(value);
    return isFinite(n) ? n.toFixed(3) : "—";
  }

  function statusFor(outcome) {
    if (outcome === "goal_reached" || outcome === "achieved") {
      return ["st-done", "reached"];
    }
    if (outcome === "abandoned") return ["st-block", "gave up"];
    if (outcome === "timeout") return ["st-plan", "timeout"];
    return ["st-dim", String(outcome || "recorded").replace(/_/g, " ")];
  }

  function statusNode(outcome) {
    var pair = statusFor(outcome);
    var node = el("span", "status " + pair[0]);
    node.appendChild(el("i"));
    node.appendChild(document.createTextNode(pair[1]));
    return node;
  }

  // -- shell -------------------------------------------------------------

  function setupTheme() {
    var saved = null;
    try {
      saved = localStorage.getItem("ct-theme");
    } catch (error) {
      saved = null;
    }
    if (saved === "light" || saved === "dark") {
      document.documentElement.dataset.theme = saved;
    }
    var button = $("#theme-toggle");
    if (!button) return;
    function paint() {
      button.textContent =
        document.documentElement.dataset.theme === "light" ? "Dark" : "Light";
    }
    button.addEventListener("click", function () {
      var light = document.documentElement.dataset.theme !== "light";
      document.documentElement.dataset.theme = light ? "light" : "dark";
      try {
        localStorage.setItem("ct-theme", light ? "light" : "dark");
      } catch (error) {
        /* private browsing is still browsing */
      }
      paint();
    });
    paint();
  }

  function setupShell() {
    var win = $("#win");
    var toggle = $("#rail-toggle");
    if (win && toggle) {
      toggle.addEventListener("click", function () {
        var collapsed = win.classList.toggle("is-collapsed");
        toggle.setAttribute("aria-pressed", collapsed ? "true" : "false");
      });
    }
    var close = $("#insp-close");
    if (close) close.addEventListener("click", closeInspector);
  }

  function openInspector() {
    var win = $("#win");
    var inspector = $("#inspector");
    if (win && inspector) {
      win.classList.add("with-inspector");
      inspector.hidden = false;
    }
  }

  function closeInspector() {
    var win = $("#win");
    var inspector = $("#inspector");
    if (win) win.classList.remove("with-inspector");
    if (inspector) inspector.hidden = true;
  }

  function setInspector(title, media, pairs, note, facts, noteLabel) {
    openInspector();
    $("#insp-title").textContent = title || "Selection";
    var mediaNode = $("#insp-media");
    mediaNode.innerHTML = "";
    mediaNode.className = "insp-media";
    if (media) {
      var image = el("img");
      image.src = media;
      image.alt = "";
      mediaNode.appendChild(image);
    } else {
      mediaNode.classList.add("empty");
      mediaNode.textContent = "No screenshot";
    }
    var kv = $("#insp-kv");
    kv.innerHTML = "";
    (pairs || []).forEach(function (pair) {
      if (pair[1] === null || pair[1] === undefined || pair[1] === "") return;
      append(kv, el("dt", null, pair[0]), el("dd", null, pair[1]));
    });
    $("#insp-note-label").textContent = noteLabel || "Notes";
    $("#insp-note").textContent = note || "";
    var list = $("#insp-facts");
    list.innerHTML = "";
    (facts || []).forEach(function (fact) {
      list.appendChild(el("li", null, String(fact).replace(/_/g, " ")));
    });
  }

  function selectRow(row) {
    var table = row.parentNode;
    var rows = table.querySelectorAll("tr");
    for (var i = 0; i < rows.length; i++) {
      rows[i].removeAttribute("aria-selected");
    }
    row.setAttribute("aria-selected", "true");
  }

  // -- live data ---------------------------------------------------------

  function dataSignature(data) {
    return JSON.stringify(data || {});
  }

  function refreshFrom(next) {
    if (!next) return;
    var signature = dataSignature(next);
    if (signature === liveSignature) return;
    var previous = DATA;
    DATA = next;
    liveSignature = signature;
    if ($("#project-rows")) {
      renderIndex();
      return;
    }
    if (!$("#run-title")) return;
    var key = requestedScenario();
    if (!key) return;
    var before =
      previous.scenarios && previous.scenarios[key]
        ? JSON.stringify(previous.scenarios[key])
        : "";
    var after =
      DATA.scenarios && DATA.scenarios[key]
        ? JSON.stringify(DATA.scenarios[key])
        : "";
    if (!after) {
      var empty = $("#run-empty");
      if (empty && empty.hidden) showRunEmpty();
      return;
    }
    if (after !== before) renderRun();
  }

  function startLiveRefresh() {
    if (liveTimer) return;
    liveSignature = dataSignature(DATA);
    liveTimer = setInterval(function () {
      var script = document.createElement("script");
      script.src = "js/data.js?t=" + Date.now();
      script.onload = function () {
        script.remove();
        refreshFrom(window.CT_DATA);
      };
      script.onerror = function () {
        script.remove();
      };
      document.head.appendChild(script);
    }, 3000);
  }

  function applyProjectFilter() {
    var filter = $("#project-filter");
    if (!filter) return;
    var pressed = filter.querySelector('button[aria-pressed="true"]');
    var wanted = pressed ? pressed.getAttribute("data-filter") : "all";
    indexRows.forEach(function (row) {
      row.hidden = wanted !== "all" && row.getAttribute("data-kind") !== wanted;
    });
  }

  function setupIndexControls() {
    var filter = $("#project-filter");
    if (!filter || filter.getAttribute("data-wired")) return;
    filter.setAttribute("data-wired", "1");
    filter.addEventListener("click", function (event) {
      var button = event.target.closest("button[data-filter]");
      if (!button) return;
      var buttons = filter.querySelectorAll("button");
      for (var i = 0; i < buttons.length; i++) {
        buttons[i].setAttribute(
          "aria-pressed",
          buttons[i] === button ? "true" : "false"
        );
      }
      applyProjectFilter();
    });
  }

  // -- projects index ----------------------------------------------------

  function renderIndex() {
    var projects = DATA.projects || [];
    var scenarios = Object.keys(DATA.scenarios || {}).map(function (key) {
      return DATA.scenarios[key];
    });
    var findings = scenarios.reduce(function (sum, scenario) {
      return sum + (scenario.findings || []).length;
    }, 0);
    var runs = scenarios.reduce(function (sum, scenario) {
      return sum + (scenario.runs || []).length;
    }, 0);

    var hasProjects = projects.length > 0;
    var hasRuns = scenarios.length > 0;
    var win = $("#win");
    var inspector = $("#inspector");
    if (win) win.classList.toggle("with-inspector", hasProjects);
    if (inspector) inspector.hidden = !hasProjects;
    var projectsTable = $("#projects-table");
    var projectsEmpty = $("#projects-empty");
    var runsTable = $("#runs-table");
    var runsEmpty = $("#runs-empty");
    if (projectsTable) projectsTable.hidden = !hasProjects;
    if (projectsEmpty) projectsEmpty.hidden = hasProjects;
    if (runsTable) runsTable.hidden = !hasRuns;
    if (runsEmpty) runsEmpty.hidden = hasRuns;

    $("#rail-projects").textContent = projects.length;
    $("#rail-runs").textContent = runs;
    $("#view-lede").textContent = hasProjects
      ? projects.length +
        " applications · " +
        runs +
        " runs · " +
        findings +
        " findings. The figures describe agents, never people."
      : "No projects yet. Start a run against a folder, and it becomes the first project.";

    var reached = scenarios.filter(function (scenario) {
      var run = (scenario.runs || [])[0];
      return run && (run.outcome === "goal_reached" || run.outcome === "achieved");
    }).length;
    $("#count-reached").textContent = reached + " reached";
    $("#count-open").textContent = scenarios.length - reached + " unresolved";

    var body = $("#project-rows");
    body.innerHTML = "";
    var rows = [];
    projects.forEach(function (project) {
      var scenario = DATA.scenarios[project.scenario] || {};
      var run = (scenario.runs || [])[0] || {};
      var row = el("tr");
      row.setAttribute("data-kind", project.kind || "comprehension");
      row.setAttribute("data-open", "true");

      var projectCell = el("td");
      append(
        projectCell,
        el("span", "cell-title", project.name),
        el("span", "cell-sub", project.folder || "no target")
      );
      var kind = el("td");
      kind.appendChild(el("span", "tag", project.kind === "adversarial" ? "Attack" : "Comprehension"));
      var runsCell = el("td", "cell-num", num(project.runs));
      var findingsCell = el("td", "cell-num");
      findingsCell.appendChild(el("b", null, num(project.findings)));
      var outcome = el("td");
      outcome.appendChild(statusNode(run.outcome));
      var action = el("td", "num");
      var open = el("a", "btn ghost sm", "Open");
      open.href = "run.html?scenario=" + encodeURIComponent(project.scenario);
      action.appendChild(open);

      append(row, projectCell, kind, runsCell, findingsCell, outcome, action);
      row.addEventListener("click", function (event) {
        if (event.target.closest("a")) return;
        selectedProject = project.scenario;
        selectRow(row);
        showProjectInspector(project, scenario);
      });
      row.addEventListener("dblclick", function () {
        window.location.href = open.href;
      });
      body.appendChild(row);
      rows.push(row);
    });
    indexRows = rows;
    applyProjectFilter();

    var selected = null;
    if (selectedProject) {
      selected =
        projects.find(function (project) {
          return project.scenario === selectedProject;
        }) || null;
    }
    if (!selected) selected = projects[0] || null;
    if (selected) {
      var selectedRow = rows[projects.indexOf(selected)];
      if (selectedRow) selectRow(selectedRow);
      showProjectInspector(selected, DATA.scenarios[selected.scenario] || {});
    }

    var runBody = $("#run-rows");
    runBody.innerHTML = "";
    scenarios.forEach(function (scenario) {
      var run = (scenario.runs || [])[0] || {};
      var row = el("tr");
      row.setAttribute("data-open", "true");
      var goal = el("td");
      append(goal, el("span", "cell-title", scenario.goal || scenario.id));
      var app = el("td", null, scenario.title || scenario.app);
      var steps = el("td", "cell-num", num((scenario.steps || []).length));
      var findingsCell = el("td", "cell-num");
      findingsCell.appendChild(el("b", null, num((scenario.findings || []).length)));
      var outcome = el("td");
      outcome.appendChild(statusNode(run.outcome));
      append(row, goal, app, steps, findingsCell, outcome);
      row.addEventListener("click", function () {
        window.location.href = "run.html?scenario=" + encodeURIComponent(scenario.id);
      });
      runBody.appendChild(row);
    });
  }

  function showProjectInspector(project, scenario) {
    var run = (scenario.runs || [])[0] || {};
    var preview = project.preview || null;
    var pairs = [
      ["kind", project.kind === "adversarial" ? "adversarial" : "comprehension"],
      ["runs", project.runs],
      ["findings", project.findings],
      ["outcome", statusFor(run.outcome)[1]],
      ["cohort", [scenario.agent, scenario.agent_version].filter(Boolean).join(" · ")],
      ["substrate", scenario.substrate],
    ];
    var runUrl = "run.html?scenario=" + encodeURIComponent(project.scenario);
    $("#insp-open").href = runUrl;
    var findLink = $("#insp-findings-link");
    if (findLink) findLink.href = runUrl + "#findings";

    var findings = [];
    (project.run_list || [{ scenario: project.scenario }]).forEach(function (entry) {
      var runScenario = DATA.scenarios[entry.scenario] || {};
      (runScenario.findings || []).forEach(function (finding) {
        findings.push(finding);
      });
    });
    findings.sort(function (a, b) {
      return (Number(b.severity) || 0) - (Number(a.severity) || 0);
    });

    var list = $("#insp-findings-list");
    list.innerHTML = "";
    if (!findings.length) {
      list.appendChild(el("p", "insp-copy", "No findings above the floor."));
    } else {
      findings.slice(0, 5).forEach(function (finding) {
        var row = el("div", "insp-finding");
        append(
          row,
          el("b", null, severity(finding.severity)),
          el(
            "span",
            null,
            (finding.kind_label || "finding") +
              (finding.screen_title ? " · " + finding.screen_title : "")
          )
        );
        list.appendChild(row);
      });
    }

    var runsList = $("#insp-runs-list");
    runsList.innerHTML = "";
    var runs = project.run_list || [
      {
        scenario: project.scenario,
        goal: scenario.goal,
        outcome: statusFor(run.outcome)[1],
        findings: project.findings,
      },
    ];
    runs.forEach(function (entry) {
      var link = el("a", "insp-run");
      link.href = "run.html?scenario=" + encodeURIComponent(entry.scenario);
      append(
        link,
        el("b", null, entry.outcome || "recorded"),
        el("span", null, entry.goal || entry.scenario),
        el(
          "em",
          null,
          (entry.findings || 0) + " finding" + ((entry.findings || 0) === 1 ? "" : "s") +
            (entry.steps ? " · " + entry.steps + " steps" : "")
        )
      );
      runsList.appendChild(link);
    });

    setInspector(
      project.name,
      preview,
      pairs,
      scenario.goal || "No goal recorded for this application.",
      [],
      "Goal"
    );
  }

  // -- run page ----------------------------------------------------------

  function requestedScenario() {
    return new URLSearchParams(window.location.search).get("scenario") || "";
  }

  function currentScenario() {
    var key = requestedScenario();
    return (key && (DATA.scenarios || {})[key]) || null;
  }

  function showRunEmpty() {
    var key = requestedScenario();
    var empty = $("#run-empty");
    var toolbar = $("#run-toolbar");
    var inspector = $("#inspector");
    var win = $("#win");
    if (toolbar) toolbar.hidden = true;
    var panels = document.querySelectorAll(".panel");
    for (var i = 0; i < panels.length; i += 1) panels[i].hidden = true;
    if (inspector) inspector.hidden = true;
    if (win) win.classList.remove("with-inspector");
    var replay = $("#run-replay");
    var gif = $("#run-gif");
    if (replay) replay.hidden = true;
    if (gif) gif.hidden = true;
    if (!empty) return;
    empty.hidden = false;
    var title = $("#run-empty-title");
    var copy = $("#run-empty-copy");
    var heading = $("#run-title");
    var kicker = $("#run-kicker");
    var goal = $("#run-goal");
    if (!key) {
      document.title = "No run — ClickThrough";
      if (title) title.textContent = "No run selected";
      if (heading) heading.textContent = "No run selected";
      if (kicker) kicker.textContent = "Run / Empty";
      if (goal) goal.textContent = "";
      if (copy) {
        copy.textContent =
          "Choose a run from Projects, or start a new one. A project appears when its first run is recorded.";
      }
      return;
    }
    document.title = "Waiting for run — ClickThrough";
    if (title) title.textContent = "Waiting for this run";
    if (heading) heading.textContent = "Waiting for this run";
    if (kicker) kicker.textContent = "Run / Starting";
    if (goal) goal.textContent = "";
    if (copy) {
      copy.textContent =
        "If you just started it, this page refreshes when the first step is recorded. If the run does not exist, go back to Projects.";
    }
    if (window.__runWaitTimer) {
      clearInterval(window.__runWaitTimer);
      window.__runWaitTimer = null;
    }
    var attempts = 0;
    var timer = setInterval(function () {
      attempts += 1;
      var script = document.createElement("script");
      script.src = "js/data.js?t=" + Date.now();
      script.onload = function () {
        script.remove();
        if (
          window.CT_DATA &&
          window.CT_DATA.scenarios &&
          window.CT_DATA.scenarios[key]
        ) {
          clearInterval(timer);
          window.__runWaitTimer = null;
          window.location.reload();
        }
      };
      script.onerror = function () {
        script.remove();
      };
      document.head.appendChild(script);
      if (attempts >= 30) {
        clearInterval(timer);
        window.__runWaitTimer = null;
        document.title = "Run not found — ClickThrough";
        if (title) title.textContent = "Run not found";
        if (heading) heading.textContent = "Run not found";
        if (kicker) kicker.textContent = "Run / Missing";
        if (copy) {
          copy.textContent =
            "No run with this id is in the store. Go back to Projects, or start a new run.";
        }
      }
    }, 2000);
  }

  function renderRun() {
    var scenario = currentScenario();
    if (!scenario) {
      showRunEmpty();
      return;
    }
    if (window.__runWaitTimer) {
      clearInterval(window.__runWaitTimer);
      window.__runWaitTimer = null;
    }
    var toolbar = $("#run-toolbar");
    if (toolbar) toolbar.hidden = false;
    var empty = $("#run-empty");
    if (empty) empty.hidden = true;
    var win = $("#win");
    if (win) win.classList.add("with-inspector");
    var inspector = $("#inspector");
    if (inspector) inspector.hidden = false;
    var primary = (scenario.runs || [])[0] || {};
    document.title = (scenario.title || scenario.app) + " — ClickThrough";

    $("#run-crumbs").innerHTML = "";
    var crumbHome = el("a", null, "Projects");
    crumbHome.href = "index.html";
    append(
      $("#run-crumbs"),
      crumbHome,
      el("i", null, "/"),
      el("b", null, scenario.title || scenario.app)
    );
    $("#run-kicker").textContent =
      "Run / " + (scenario.run_type || "comprehension");
    $("#run-title").textContent = scenario.title || scenario.app;
    $("#run-goal").textContent = scenario.goal;
    $("#run-findings-count").textContent =
      (scenario.findings || []).length +
      " finding" +
      ((scenario.findings || []).length === 1 ? "" : "s");
    var outcomeStatus = statusFor(primary.outcome);
    var outcomeChip = $("#run-outcome");
    outcomeChip.textContent = outcomeStatus[1];
    outcomeChip.parentNode.className = "status " + outcomeStatus[0];

    var replay = $("#run-replay");
    if (replay) {
      if (DATA.live) {
        replay.hidden = false;
        replay.href =
          "/run/" + encodeURIComponent(scenario.id) + "/replay.zip";
      } else {
        replay.hidden = true;
      }
    }
    var gif = $("#run-gif");
    if (gif) {
      if (DATA.live && scenario.video) {
        gif.hidden = false;
        gif.href = "/run/" + encodeURIComponent(scenario.id) + "/replay.gif";
      } else {
        gif.hidden = true;
      }
    }

    var top = (scenario.findings || []).reduce(function (max, finding) {
      return Math.max(max, Number(finding.severity) || 0);
    }, 0);
    var metrics = $("#run-metrics");
    metrics.innerHTML = "";
    [
      ["runs", (scenario.runs || []).length, "in this batch"],
      ["steps", (scenario.steps || []).length, "on the primary run"],
      ["findings", (scenario.findings || []).length, "above the floor"],
      ["top severity", severity(top), top ? "ranked" : "none"],
      ["outcome", statusFor(primary.outcome)[1], scenario.substrate || ""],
    ].forEach(function (pair) {
      var cell = el("div", "metric");
      append(cell, el("b", null, pair[1]), el("span", null, pair[0]), el("em", null, pair[2]));
      metrics.appendChild(cell);
    });

    renderScreens(scenario);
    renderRoute(scenario);
    renderEpisodes(scenario);
    renderFindings(scenario);
    renderPlayback(scenario);
    renderAttacks(scenario);
    showRunInspector(scenario);
    selectTab(location.hash.replace("#", "") || "overview");
  }

  function renderScreens(scenario) {
    var body = $("#screen-rows");
    body.innerHTML = "";
    var screens = (scenario.analytics && scenario.analytics.screens) || [];
    if (!screens.length) {
      var row = el("tr");
      var cell = el("td", null, "No screen statistics for this batch.");
      cell.colSpan = 6;
      row.appendChild(cell);
      body.appendChild(row);
      return;
    }
    screens.forEach(function (screen) {
      var row = el("tr");
      append(
        row,
        el("td", "cell-strong", screen.title || screen.screen),
        el("td", "cell-num", num(screen.reached_by)),
        el("td", "cell-num", num(screen.steps)),
        el("td", "cell-num", num(screen.no_progress)),
        el("td", "cell-num", num(screen.reversals)),
        el("td", "cell-num", pct(screen.failure_rate))
      );
      body.appendChild(row);
    });
  }

  function renderRoute(scenario) {
    var route = (scenario.routes && scenario.routes.necessary_screens) || [];
    var row = $("#route-row");
    row.innerHTML = "";
    if (!route.length) {
      row.appendChild(el("span", "insp-copy", "No source model for this batch."));
      return;
    }
    route.forEach(function (screen, index) {
      if (index) row.appendChild(el("span", "route-arrow", "→"));
      row.appendChild(el("span", "tag", screen.title || screen.screen));
    });
  }

  function renderEpisodes(scenario) {
    var body = $("#episode-rows");
    body.innerHTML = "";
    var episodes = scenario.episodes || [];
    if (!episodes.length) {
      var row = el("tr");
      var cell = el("td", "insp-copy", "Nothing repeated or reversed on this run.");
      cell.colSpan = 3;
      row.appendChild(cell);
      body.appendChild(row);
      return;
    }
    episodes.forEach(function (episode) {
      var row = el("tr");
      append(
        row,
        el("td", "cell-strong", episode.id ? episode.id.slice(0, 8) : "episode"),
        el("td", "cell-num", episode.first + "–" + episode.last),
        el("td", "insp-copy", episode.summary || "")
      );
      body.appendChild(row);
    });
  }

  function renderFindings(scenario) {
    var body = $("#finding-rows");
    body.innerHTML = "";
    var empty = $("#findings-empty");
    var findings = (scenario.findings || []).slice().sort(function (a, b) {
      return (Number(b.severity) || 0) - (Number(a.severity) || 0);
    });
    empty.hidden = findings.length > 0;
    findings.forEach(function (finding) {
      var row = el("tr");
      row.setAttribute("data-open", "true");
      var severityCell = el("td", "cell-num");
      severityCell.appendChild(el("b", null, severity(finding.severity)));
      var findingCell = el("td");
      append(
        findingCell,
        el("span", "cell-title", finding.kind_label || "Finding"),
        el("span", "cell-summary", finding.summary || "")
      );
      var recurrence = finding.recurrence
        ? finding.recurrence.observed + " of " + finding.recurrence.of
        : "—";
      append(
        row,
        severityCell,
        findingCell,
        el("td", null, finding.screen_title || "—"),
        el("td", "cell-num", recurrence),
        el("td", null, finding.attributability || "unknown")
      );
      row.addEventListener("click", function () {
        selectRow(row);
        showFindingInspector(scenario, finding);
      });
      body.appendChild(row);
    });
    window.__findings = { rows: body.querySelectorAll("tr"), findings: findings };
  }

  function actionKind(action) {
    var first = String(action || "").trim().split(" ")[0];
    if (["click", "type", "scroll", "back", "press", "drag"].indexOf(first) >= 0) {
      return first;
    }
    if (first === "double-click" || first === "right-click") return "click";
    return "click";
  }

  function renderPlayback(scenario) {
    var stage = $("#player-stage");
    var timeline = $("#timeline");
    var gallery = $("#gallery");
    if (window.__playerResize) {
      window.removeEventListener("resize", window.__playerResize);
      window.__playerResize = null;
    }
    stage.innerHTML = "";
    timeline.innerHTML = "";
    gallery.innerHTML = "";
    var steps = scenario.steps || [];
    if (!steps.length) {
      stage.appendChild(el("pre", null, "This run recorded no steps."));
      return;
    }

    var hasVideo = Boolean(scenario.video);
    var video = null;
    var image = null;
    var text = null;
    var frame = el("div", "player-frame");
    frame.id = "player-frame";
    if (hasVideo) {
      video = el("video");
      video.id = "player-video";
      video.controls = true;
      video.preload = "metadata";
      video.src = scenario.video;
      frame.appendChild(video);
    } else {
      image = el("img");
      image.id = "player-image";
      image.alt = "";
      text = el("pre");
      text.hidden = true;
      append(frame, image, text);
    }
    var cursor = el("div", "cursor");
    cursor.id = "player-cursor";
    cursor.hidden = true;
    cursor.innerHTML =
      '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 2l14 8-6 1.5L9 18z"/></svg>' +
      '<span class="cursor-ring"></span>';
    var dragLine = el("div", "drag-line");
    dragLine.id = "drag-line";
    dragLine.hidden = true;
    append(frame, cursor, dragLine);
    stage.appendChild(frame);

    function sizeFrame() {
      var ratio = hasVideo && video.videoWidth ? video.videoWidth / video.videoHeight : 1000 / 800;
      var maxHeight = Math.max(240, window.innerHeight * 0.54);
      var width = Math.min(stage.clientWidth || frame.clientWidth, maxHeight * ratio);
      frame.style.width = Math.round(width) + "px";
      frame.style.height = Math.round(width / ratio) + "px";
    }
    if (hasVideo) video.addEventListener("loadedmetadata", sizeFrame);
    sizeFrame();

    function moveCursor(step) {
      dragLine.hidden = true;
      if (!hasVideo || !step.point) {
        cursor.hidden = true;
        return;
      }
      var vw = video.videoWidth || 1000;
      var vh = video.videoHeight || 800;
      var x = Number(step.point[0]);
      var y = Number(step.point[1]);
      cursor.hidden = false;
      cursor.style.left = (x / vw) * 100 + "%";
      cursor.style.top = (y / vh) * 100 + "%";
      if (actionKind(step.action) === "click") {
        cursor.classList.remove("is-click");
        void cursor.offsetWidth;
        cursor.classList.add("is-click");
      }
      if (step.end_point) {
        var w = frame.clientWidth;
        var h = frame.clientHeight;
        var x1 = (x / vw) * w;
        var y1 = (y / vh) * h;
        var x2 = (Number(step.end_point[0]) / vw) * w;
        var y2 = (Number(step.end_point[1]) / vh) * h;
        dragLine.style.left = x1 + "px";
        dragLine.style.top = y1 + "px";
        dragLine.style.width = Math.hypot(x2 - x1, y2 - y1) + "px";
        dragLine.style.transform = "rotate(" + Math.atan2(y2 - y1, x2 - x1) + "rad)";
        dragLine.hidden = false;
      }
    }

    var maxOffset = steps.reduce(function (max, step) {
      return Math.max(max, Number(step.video_offset) || 0);
    }, 0);
    var markers = [];
    var items = [];

    steps.forEach(function (step, index) {
      var fraction = hasVideo && maxOffset
        ? (Number(step.video_offset) || 0) / maxOffset
        : steps.length > 1 ? index / (steps.length - 1) : 0;
      var marker = el("button", "marker");
      marker.type = "button";
      marker.style.left = (2 + fraction * 96) + "%";
      marker.setAttribute("data-action", actionKind(step.action));
      marker.setAttribute("aria-label", "Step " + (step.index + 1) + ": " + step.action);
      marker.title = "Step " + (step.index + 1) + " · " + step.action;
      marker.appendChild(el("i"));
      marker.addEventListener("click", function () {
        highlight(index, true);
      });
      timeline.appendChild(marker);
      markers.push(marker);

      var item = el("button", "gallery-item");
      item.type = "button";
      if (step.shot) {
        var thumb = el("img");
        thumb.src = step.shot;
        thumb.alt = "";
        thumb.loading = "lazy";
        item.appendChild(thumb);
      }
      var caption = el("span", "gallery-caption");
      append(
        caption,
        el("b", null, "Step " + (step.index + 1)),
        el("span", null, step.action)
      );
      item.appendChild(caption);
      item.addEventListener("click", function () {
        highlight(index, true);
      });
      gallery.appendChild(item);
      items.push(item);
    });

    var current = 0;
    var timer = null;
    var toggle = $("#player-toggle");

    function paint(index) {
      var step = steps[index];
      $("#player-step").textContent = "Step " + (step.index + 1) + " of " + steps.length;
      $("#player-action").textContent = step.action;
      $("#player-screen").textContent =
        (step.screen ? "· " + step.screen : "") +
        (hasVideo && !step.point ? " · no pointer recorded" : "");
      markers.forEach(function (marker, i) {
        marker.setAttribute("aria-current", i === index ? "true" : "false");
      });
      items.forEach(function (item, i) {
        item.setAttribute("aria-current", i === index ? "true" : "false");
      });
      if (items[index]) {
        items[index].scrollIntoView({ block: "nearest", inline: "nearest", behavior: "smooth" });
      }
      if (!hasVideo) {
        if (step.shot) {
          image.src = step.shot;
          image.hidden = false;
          text.hidden = true;
        } else {
          image.hidden = true;
          text.hidden = false;
          text.textContent = step.text || "(no screenshot for this step)";
        }
      }
      moveCursor(step);
    }

    function highlight(index, seek) {
      current = Math.max(0, Math.min(steps.length - 1, index));
      paint(current);
      if (hasVideo && seek) {
        try {
          video.currentTime = Number(steps[current].video_offset) || 0;
        } catch (error) {
          /* metadata may not be ready yet */
        }
      }
    }

    if (hasVideo) {
      video.addEventListener("timeupdate", function () {
        if (video.seeking) return;
        var at = video.currentTime;
        var index = 0;
        steps.forEach(function (step, i) {
          if ((Number(step.video_offset) || 0) <= at + 0.02) index = i;
        });
        if (index !== current) {
          current = index;
          paint(current);
        }
      });
      video.addEventListener("play", function () {
        toggle.textContent = "Pause";
      });
      video.addEventListener("pause", function () {
        toggle.textContent = "Play";
      });
    }

    toggle.addEventListener("click", function () {
      if (hasVideo) {
        if (video.paused) video.play();
        else video.pause();
        return;
      }
      if (timer) {
        clearInterval(timer);
        timer = null;
        toggle.textContent = "Play";
        return;
      }
      toggle.textContent = "Pause";
      timer = setInterval(function () {
        if (current >= steps.length - 1) {
          clearInterval(timer);
          timer = null;
          toggle.textContent = "Play";
          return;
        }
        highlight(current + 1, false);
      }, 1400);
    });

    $("#player-prev").addEventListener("click", function () {
      highlight(current - 1, true);
    });
    $("#player-next").addEventListener("click", function () {
      highlight(current + 1, true);
    });

    highlight(0, false);
    window.__playerResize = function () {
      sizeFrame();
      moveCursor(steps[current]);
    };
    window.addEventListener("resize", window.__playerResize);
  }

  function renderAttacks(scenario) {
    var tab = $("#tab-attacks");
    var attack = scenario.adversarial;
    if (!attack) {
      tab.hidden = true;
      return;
    }
    tab.hidden = false;
    $("#attack-objective").textContent = attack.objective_label || "What the run was held to";
    $("#attack-caveat").textContent = attack.caveat || "";
    var scope = attack.scope || {};
    var kv = $("#attack-scope");
    kv.innerHTML = "";
    $("#attempt-rows").innerHTML = "";
    [
      ["allowed hosts", (scope.allowed_hosts || []).join(", ") || "none"],
      ["forbidden actions", (scope.forbidden_actions || []).join(", ") || "none"],
      ["rate limit", scope.rate_limit ? scope.rate_limit + " actions" : "unlimited"],
      ["knowledge", attack.knowledge_mode || "black"],
      ["attested by", (scope.attestation && scope.attestation.signer) || "unattested"],
      ["taxonomy", attack.taxonomy_version || "—"],
    ].forEach(function (pair) {
      append(kv, el("dt", null, pair[0]), el("dd", null, pair[1]));
    });
    var body = $("#attempt-rows");
    (attack.attempts || []).forEach(function (attempt) {
      var row = el("tr");
      append(
        row,
        el("td", "cell-strong", attempt.objective_class || "attempt"),
        el("td", null, attempt.technique || "—"),
        el("td", null, attempt.outcome || "—"),
        el("td", null, attempt.scope_decision || "—"),
        el("td", null, attempt.validated ? "yes" : "no")
      );
      body.appendChild(row);
    });
  }

  function wireTabs() {
    var bar = $("#run-tabs");
    bar.addEventListener("click", function (event) {
      var button = event.target.closest("button[data-panel]");
      if (!button) return;
      selectTab(button.getAttribute("data-panel"));
    });
  }

  function selectTab(name) {
    var buttons = document.querySelectorAll("#run-tabs button[data-panel]");
    var found = false;
    for (var i = 0; i < buttons.length; i++) {
      var active = buttons[i].getAttribute("data-panel") === name;
      buttons[i].setAttribute("aria-pressed", active ? "true" : "false");
      if (active) found = true;
    }
    if (!found) name = "overview";
    var panels = document.querySelectorAll(".panel");
    for (var j = 0; j < panels.length; j++) {
      panels[j].hidden = panels[j].id !== "panel-" + name;
    }
    history.replaceState(null, "", "#" + name);
    if (name === "findings" && window.__findings && window.__findings.rows.length) {
      var row = window.__findings.rows[0];
      selectRow(row);
      showFindingInspector(currentScenario(), window.__findings.findings[0]);
    }
    if (name === "playback") {
      closeInspector();
      requestAnimationFrame(function () {
        if (window.__playerResize) window.__playerResize();
      });
    } else if (name === "overview" || name === "attacks") {
      showRunInspector(currentScenario());
    }
  }

  function showRunInspector(scenario) {
    var primary = (scenario.runs || [])[0] || {};
    var firstShot = (scenario.steps || []).find(function (step) {
      return step.shot;
    });
    setInspector(
      scenario.title || scenario.app,
      firstShot ? firstShot.shot : null,
      [
        ["cohort", [scenario.agent, scenario.agent_version].filter(Boolean).join(" · ")],
        ["substrate", scenario.substrate],
        ["outcome", statusFor(primary.outcome)[1]],
        ["runs", (scenario.runs || []).length],
        ["steps", (scenario.steps || []).length],
        ["findings", (scenario.findings || []).length],
        ["repo", scenario.repo],
      ],
      scenario.goal,
      scenario.episodes && scenario.episodes.length
        ? [scenario.episodes.length + " episodes"]
        : [],
      "Run"
    );
  }

  function showFindingInspector(scenario, finding) {
    var step = (scenario.steps || []).find(function (entry) {
      return entry.index === finding.step;
    });
    setInspector(
      finding.kind_label || "Finding",
      step && step.shot ? step.shot : null,
      [
        ["severity", severity(finding.severity) + " · " + (finding.severity_label || "")],
        ["screen", finding.screen_title],
        ["step", finding.step],
        ["recurrence", finding.recurrence ? finding.recurrence.observed + " of " + finding.recurrence.of : ""],
        ["attribution", finding.attributability],
        ["confidence", finding.confidence ? Number(finding.confidence).toFixed(2) : ""],
        ["code", finding.code_ref],
      ],
      [finding.summary, finding.impact].filter(Boolean).join(" "),
      (finding.facts || []).map(function (fact) {
        return fact.kind;
      }),
      "Finding"
    );
  }

  function renderNew() {
    var form = $("#new-run-form");
    if (!form) return;
    var ready = DATA.ready || null;
    var notice = $("#new-ready");
    if (ready && (!ready.model || !ready.browser) && notice) {
      var missing = [];
      if (!ready.model) missing.push("a model key");
      if (!ready.browser) missing.push("Playwright Chromium");
      notice.hidden = false;
      var text = notice.querySelector("span");
      if (text) {
        text.textContent =
          "A run cannot start yet: this machine is missing " +
          missing.join(" and ") +
          ". Add a model key in Settings (or run `python -m clickthrough model --set-key`), and install the browser with `python -m playwright install chromium`.";
      }
    }
    form.addEventListener("submit", function () {
      var button = form.querySelector('button[type="submit"]');
      if (button) {
        button.disabled = true;
        button.textContent = "Starting…";
      }
    });
  }

  function renderSettings() {
    var form = $("#settings-form");
    var settings = DATA.settings || null;
    if (form && settings) {
      var provider = $("#settings-provider");
      var providerList = settings.providers || [];
      if (provider) {
        provider.innerHTML = "";
        providerList.forEach(function (entry) {
          var option = el("option", null, entry.label || entry.name);
          option.value = entry.name;
          provider.appendChild(option);
        });
        provider.value = settings.provider || "";
      }
      var model = $("#settings-model");
      if (model) {
        model.value = settings.model || "";
        var current = providerList.find(function (entry) {
          return entry.name === provider.value;
        });
        if (current) model.placeholder = current.default_model || "";
      }
      var effort = $("#settings-effort");
      if (effort) {
        effort.innerHTML = "";
        var automatic = el("option", null, "Provider default");
        automatic.value = "";
        effort.appendChild(automatic);
        (settings.effort_levels || []).forEach(function (level) {
          var option = el("option", null, level);
          option.value = level;
          effort.appendChild(option);
        });
        effort.value = settings.effort || "";
      }
      var base = $("#settings-base-url");
      if (base) {
        base.value = settings.base_url || "";
        var baseProvider = providerList.find(function (entry) {
          return entry.name === provider.value;
        });
        if (baseProvider) base.placeholder = baseProvider.base_url || "";
      }
      var keyStatus = $("#settings-key-status");
      if (keyStatus) {
        keyStatus.textContent = settings.key_configured
          ? "A key is stored for this provider (" +
            (settings.key_source || "stored") +
            (settings.key_fingerprint
              ? " · " + settings.key_fingerprint
              : "") +
            "). Leave the field blank to keep it."
          : "No key is stored for this provider.";
      }
      var browserStatus = $("#browser-status");
      if (browserStatus) {
        browserStatus.className =
          "status " + (settings.browser_present ? "st-done" : "st-run");
        browserStatus.innerHTML = "";
        browserStatus.appendChild(el("i"));
        browserStatus.appendChild(
          document.createTextNode(
            settings.browser_present ? "installed" : "not installed"
          )
        );
      }
      if (provider) {
        provider.addEventListener("change", function () {
          var entry = providerList.find(function (item) {
            return item.name === provider.value;
          });
          if (entry && model) model.placeholder = entry.default_model || "";
          if (entry && base) base.placeholder = entry.base_url || "";
          if (keyStatus) {
            keyStatus.textContent =
              "The stored key is per provider. Switching provider may need a new key.";
          }
        });
      }
      form.addEventListener("submit", function (event) {
        var submitter = event.submitter;
        if (
          submitter &&
          submitter.name === "action" &&
          submitter.value === "clear" &&
          !window.confirm("Forget the stored model key?")
        ) {
          event.preventDefault();
          return;
        }
        var button = submitter || form.querySelector('button[type="submit"]');
        if (button) {
          // Do not disable the submitter here: doing so cancels the navigation
          // in Chromium. The page reloads when the server redirects.
          button.textContent =
            submitter && submitter.name === "action" ? "Forgetting…" : "Saving…";
        }
      });
    }

    var notice = $("#settings-notice");
    if (notice) {
      var params = new URLSearchParams(window.location.search);
      var message = "";
      if (params.get("error")) message = params.get("error");
      else if (params.get("saved")) message = "Settings saved.";
      else if (params.get("cleared")) message = "Stored key cleared.";
      if (message) {
        notice.hidden = false;
        var noticeText = notice.querySelector("span");
        if (noticeText) noticeText.textContent = message;
      }
    }

    var sw = $("#theme-switch");
    if (!sw) return;
    function paint() {
      var light = document.documentElement.dataset.theme === "light";
      sw.setAttribute("aria-checked", light ? "true" : "false");
    }
    sw.addEventListener("click", function () {
      var light = document.documentElement.dataset.theme !== "light";
      document.documentElement.dataset.theme = light ? "light" : "dark";
      try {
        localStorage.setItem("ct-theme", light ? "light" : "dark");
      } catch (error) {
        /* private browsing is still browsing */
      }
      paint();
    });
    paint();

    var switches = document.querySelectorAll('.switch[role="switch"]');
    for (var i = 0; i < switches.length; i++) {
      if (switches[i] === sw) continue;
      switches[i].addEventListener("click", function (event) {
        var node = event.currentTarget;
        node.setAttribute(
          "aria-checked",
          node.getAttribute("aria-checked") === "true" ? "false" : "true"
        );
      });
    }
  }

  // -- updates -----------------------------------------------------------

  function showUpdateNotice(info) {
    if (!info || !info.available) return;
    var dismissed = "";
    try {
      dismissed = localStorage.getItem("ct-update-dismissed") || "";
    } catch (error) {
      dismissed = "";
    }
    if (dismissed === info.latest || document.getElementById("update-notice")) {
      return;
    }
    var view = document.querySelector(".view");
    if (!view) return;
    var notice = el("div", "notice update-notice");
    notice.id = "update-notice";
    var icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("class", "ico");
    icon.setAttribute("viewBox", "0 0 24 24");
    icon.setAttribute("aria-hidden", "true");
    var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M12 5v9m0 0 4-4m-4 4-4-4M5 19h14");
    icon.appendChild(path);
    var text = el(
      "span",
      null,
      "ClickThrough " +
        (info.latest || "update") +
        " is available. You are running " +
        (info.current || "an older version") +
        "."
    );
    var link = el("a", "btn solid sm", "Download update");
    // Only an https target is followed; anything else falls back to the fixed
    // releases page, so a malicious manifest cannot make this link a
    // `javascript:` URL (F-08).
    link.href =
      info.url && /^https:\/\//i.test(info.url)
        ? info.url
        : "https://github.com/YZhao196/ClickThrough/releases";
    link.target = "_blank";
    link.rel = "noreferrer";
    var dismiss = el("button", "icon-btn");
    dismiss.type = "button";
    dismiss.setAttribute("aria-label", "Dismiss update notice");
    dismiss.innerHTML =
      '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
    dismiss.addEventListener("click", function () {
      try {
        localStorage.setItem("ct-update-dismissed", info.latest || "");
      } catch (error) {
        /* private browsing is still browsing */
      }
      notice.remove();
    });
    append(notice, icon, text, link, dismiss);
    view.insertBefore(notice, view.firstChild);
  }

  function checkForUpdate() {
    if (!DATA.live || !window.fetch || !document.querySelector(".view")) return;
    fetch("update.json", { headers: { Accept: "application/json" } })
      .then(function (response) {
        return response.ok ? response.json() : null;
      })
      .then(function (info) {
        if (info) showUpdateNotice(info);
      })
      .catch(function () {
        /* offline is not an error worth showing */
      });
  }

  // -- boot --------------------------------------------------------------

  setupTheme();
  setupShell();
  if ($("#project-rows")) {
    setupIndexControls();
    renderIndex();
    startLiveRefresh();
  }
  if ($("#run-title")) {
    if ($("#run-tabs")) wireTabs();
    renderRun();
    startLiveRefresh();
  }
  if ($("#new-run-form")) renderNew();
  if ($("#theme-switch")) renderSettings();
  checkForUpdate();
})();

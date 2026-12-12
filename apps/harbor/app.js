(function () {
  "use strict";

  var Schema = window.HarborSchema;
  var SampleData = window.HarborSampleData;

  if (!Schema || !SampleData) {
    return;
  }

  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const picker = document.getElementById("appearance");
  function theme(animate) {
    const next = picker.value === "system" ? (dark.matches ? "dark" : "light") : picker.value;
    const apply = () => { document.documentElement.dataset.theme = next; };
    if (animate && !reduced.matches && document.startViewTransition) document.startViewTransition(apply);
    else apply();
  }
  try {
    const saved = localStorage.getItem("emda.harbor.theme");
    if (["system","light","dark"].includes(saved)) picker.value = saved;
  } catch {}
  picker.addEventListener("change", () => {
    theme(true);
    try { localStorage.setItem("emda.harbor.theme", picker.value); } catch {}
  });
  dark.addEventListener("change", () => { if (picker.value === "system") theme(false); });
  theme(false);

  var STATUS_ORDER = ["all", "critical", "elevated", "nominal", "idle"];
  var STATUS_LABELS = {
    all: "All",
    critical: "Critical",
    elevated: "Elevated",
    nominal: "Nominal",
    idle: "Idle",
  };

  function el(tag, props, children) {
    var node = document.createElement(tag);
    if (props) {
      var keys = Object.keys(props);
      for (var i = 0; i < keys.length; i += 1) {
        var key = keys[i];
        var val = props[key];
        if (val === undefined || val === null || val === false) {
          continue;
        }
        if (key === "className") {
          node.className = val;
        } else if (key === "text") {
          node.textContent = String(val);
        } else if (key === "type" || key === "disabled" || key === "open" || key === "hidden") {
          node[key] = val;
        } else if (key === "tabIndex") {
          node.tabIndex = val;
        } else if (key === "onClick") {
          node.addEventListener("click", val);
        } else if (key === "onKeyDown") {
          node.addEventListener("keydown", val);
        } else {
          node.setAttribute(key, String(val));
        }
      }
    }
    if (children !== undefined && children !== null) {
      var list = Array.isArray(children) ? children : [children];
      for (var j = 0; j < list.length; j += 1) {
        var child = list[j];
        if (child === undefined || child === null || child === false) {
          continue;
        }
        if (typeof child === "string" || typeof child === "number") {
          node.appendChild(document.createTextNode(String(child)));
        } else {
          node.appendChild(child);
        }
      }
    }
    return node;
  }

  function hydrateRecord(record, isSample) {
    return {
      project: record.project,
      usage: record.usage,
      sourceFile: record.sourceFile,
      format: record.format,
      capturedAt: record.capturedAt || null,
      note: record.note || null,
      isSample: Boolean(isSample),
      analysis: Schema.analyzeUsage(record.usage),
    };
  }

  function loadValidatedSamples() {
    var list = [];
    for (var i = 0; i < SampleData.SAMPLE_PROJECTS.length; i += 1) {
      var entry = SampleData.SAMPLE_PROJECTS[i];
      var checked = Schema.validateUsageObject(entry.usage, "sample[" + i + "]");
      if (checked.ok) {
        list.push(
          hydrateRecord(
            {
              project: entry.project,
              usage: checked.usage,
              sourceFile: entry.sourceFile,
              format: "sample",
              capturedAt: entry.capturedAt,
              note: entry.note,
            },
            true
          )
        );
      }
    }
    return list;
  }

  var state = {
    mode: "sample",
    sampleProjects: loadValidatedSamples(),
    importedProjects: [],
    selectedByMode: {
      sample: null,
      imported: null,
    },
    searchQuery: "",
    statusFilter: "all",
    feedback: null,
  };

  if (state.sampleProjects.length > 0) {
    state.selectedByMode.sample = state.sampleProjects[0].project;
  }

  var dom = {
    modeSampleBtn: document.getElementById("mode-sample-btn"),
    modeImportedBtn: document.getElementById("mode-imported-btn"),
    sampleCountBadge: document.getElementById("sample-count-badge"),
    importedCountBadge: document.getElementById("imported-count-badge"),
    fileInput: document.getElementById("usage-file-input"),
    importTriggerBtn: document.getElementById("import-trigger-btn"),
    clearImportedBtn: document.getElementById("clear-imported-btn"),
    modeBanner: document.getElementById("mode-banner"),
    modeBannerTag: document.getElementById("mode-banner-tag"),
    modeBannerText: document.getElementById("mode-banner-text"),
    modeBannerActions: document.getElementById("mode-banner-actions"),
    importFeedback: document.getElementById("import-feedback"),
    kpiProjectsValue: document.getElementById("kpi-projects-value"),
    kpiProjectsSub: document.getElementById("kpi-projects-sub"),
    kpiStorageValue: document.getElementById("kpi-storage-value"),
    kpiStorageSub: document.getElementById("kpi-storage-sub"),
    kpiPeakValue: document.getElementById("kpi-peak-value"),
    kpiPeakSub: document.getElementById("kpi-peak-sub"),
    kpiWorkersValue: document.getElementById("kpi-workers-value"),
    kpiWorkersSub: document.getElementById("kpi-workers-sub"),
    searchInput: document.getElementById("project-search"),
    searchClearBtn: document.getElementById("search-clear-btn"),
    statusFilterGroup: document.getElementById("status-filter-group"),
    railCountText: document.getElementById("rail-count-text"),
    resetFiltersBtn: document.getElementById("reset-filters-btn"),
    projectList: document.getElementById("project-list"),
    detailPane: document.getElementById("detail-pane"),
  };

  function getActiveRecords() {
    return state.mode === "imported" ? state.importedProjects : state.sampleProjects;
  }

  function matchesSearch(record, query) {
    if (!query) {
      return true;
    }
    var haystack = [
      record.project,
      record.analysis.profile,
      record.analysis.statusLabel,
      record.analysis.statusReason,
      record.sourceFile || "",
    ]
      .join(" ")
      .toLowerCase();
    return haystack.indexOf(query) !== -1;
  }

  function getFilteredRecords() {
    var active = getActiveRecords();
    var query = state.searchQuery.trim().toLowerCase();
    return active.filter(function (record) {
      if (state.statusFilter !== "all" && record.analysis.status !== state.statusFilter) {
        return false;
      }
      return matchesSearch(record, query);
    });
  }

  function getSelectedRecord(filtered) {
    if (filtered.length === 0) {
      return null;
    }
    var desiredId = state.selectedByMode[state.mode];
    for (var i = 0; i < filtered.length; i += 1) {
      if (filtered[i].project === desiredId) {
        return filtered[i];
      }
    }
    state.selectedByMode[state.mode] = filtered[0].project;
    return filtered[0];
  }

  function meterToneClass(ratio) {
    if (ratio >= Schema.THRESHOLDS.critical) {
      return "meter-fill meter-fill-critical";
    }
    if (ratio >= Schema.THRESHOLDS.elevated) {
      return "meter-fill meter-fill-elevated";
    }
    return "meter-fill";
  }

  function buildMeterBar(ratio, large) {
    var clamped = Math.max(0, Math.min(1, ratio));
    var fill = el("div", { className: meterToneClass(ratio) });
    fill.style.width = (clamped * 100).toFixed(1) + "%";
    return el("div", { className: large ? "meter-track meter-track-lg" : "meter-track" }, fill);
  }

  function buildStatusPill(analysis) {
    return el("span", { className: "status-pill status-" + analysis.status }, [
      el("span", { className: "status-dot", "aria-hidden": "true" }),
      analysis.statusLabel,
    ]);
  }

  function buildKvItem(label, value, sub) {
    return el("div", { className: "kv-item" }, [
      el("dt", { className: "kv-label", text: label }),
      el("dd", { className: "kv-value", text: value }),
      sub ? el("span", { className: "kv-sub", text: sub }) : null,
    ]);
  }

  function renderTopbarAndBanner() {
    dom.sampleCountBadge.textContent = String(state.sampleProjects.length);
    dom.importedCountBadge.textContent = String(state.importedProjects.length);

    var isImported = state.mode === "imported";
    dom.modeSampleBtn.setAttribute("aria-pressed", String(!isImported));
    dom.modeImportedBtn.setAttribute("aria-pressed", String(isImported));
    dom.clearImportedBtn.disabled = state.importedProjects.length === 0;

    dom.modeBanner.className = isImported
      ? "mode-banner mode-banner-imported"
      : "mode-banner mode-banner-sample";

    dom.modeBannerTag.textContent = isImported ? "Local" : "Sample";
    dom.modeBannerText.textContent = isImported
      ? "Local snapshots · No live connection"
      : "Demo projects · No live connection";
    dom.clearImportedBtn.hidden = !isImported || !state.importedProjects.length;
  }

  function renderFeedback() {
    if (!state.feedback) {
      dom.importFeedback.hidden = true;
      dom.importFeedback.replaceChildren();
      return;
    }

    dom.importFeedback.hidden = false;
    dom.importFeedback.className =
      "feedback-region " +
      (state.feedback.kind === "error" ? "feedback-error" : "feedback-success");
    dom.importFeedback.setAttribute(
      "role",
      state.feedback.kind === "error" ? "alert" : "status"
    );

    var header = el("div", { className: "feedback-header" }, [
      el("p", { className: "feedback-title", text: state.feedback.title }),
      el("button", {
        type: "button",
        className: "feedback-dismiss",
        text: "Dismiss",
        "aria-label": "Dismiss notification",
        onClick: function () {
          state.feedback = null;
          renderFeedback();
        },
      }),
    ]);

    var children = [header];
    if (state.feedback.details && state.feedback.details.length > 0) {
      var listItems = state.feedback.details.map(function (line) {
        return el("li", { text: line });
      });
      children.push(el("ul", { className: "feedback-list" }, listItems));
    }
    dom.importFeedback.replaceChildren.apply(dom.importFeedback, children);
  }

  function renderSummary(activeRecords) {
    var total = activeRecords.length;
    if (total === 0) {
      dom.kpiProjectsValue.textContent = "0";
      dom.kpiProjectsSub.textContent =
        state.mode === "imported" ? "Import JSON to populate view" : "No projects available";
      dom.kpiStorageValue.textContent = "0 B";
      dom.kpiStorageSub.textContent = "No metered stores in view";
      dom.kpiPeakValue.textContent = "0.0%";
      dom.kpiPeakSub.textContent = "No active quota meters";
      dom.kpiWorkersValue.textContent = "0 / 0";
      dom.kpiWorkersSub.textContent = "No worker snapshots";
      return;
    }

    var counts = { critical: 0, elevated: 0, nominal: 0, idle: 0 };
    var totalBytes = 0;
    var workerCount = 0;
    var economyCount = 0;
    var peakProject = activeRecords[0];

    for (var i = 0; i < total; i += 1) {
      var rec = activeRecords[i];
      counts[rec.analysis.status] += 1;
      totalBytes += rec.analysis.meteredBytes;
      if (rec.analysis.hasWorker) {
        workerCount += 1;
      }
      if (rec.analysis.hasEconomy) {
        economyCount += 1;
      }
      if (rec.analysis.peakMeter.ratio > peakProject.analysis.peakMeter.ratio) {
        peakProject = rec;
      }
    }

    var parts = [];
    if (counts.critical > 0) parts.push(counts.critical + " critical");
    if (counts.elevated > 0) parts.push(counts.elevated + " elevated");
    if (counts.nominal > 0) parts.push(counts.nominal + " nominal");
    if (counts.idle > 0) parts.push(counts.idle + " idle");

    dom.kpiProjectsValue.textContent = Schema.formatInteger(total);
    dom.kpiProjectsSub.textContent = parts.join(" · ");

    dom.kpiStorageValue.textContent = Schema.formatBytes(totalBytes);
    dom.kpiStorageSub.textContent =
      economyCount > 0
        ? "Across all projects"
        : "Combined data and SQL log bytes";

    dom.kpiPeakValue.textContent = Schema.formatPercent(peakProject.analysis.peakMeter.ratio);
    dom.kpiPeakSub.textContent =
      peakProject.project + " · " + peakProject.analysis.peakMeter.label;

    dom.kpiWorkersValue.textContent = workerCount + " / " + total;
    dom.kpiWorkersSub.textContent =
      workerCount === 0
        ? "No process metrics"
        : workerCount + " with resource data";
  }

  function renderFilters(activeRecords, filteredRecords) {
    var query = state.searchQuery.trim().toLowerCase();
    var queryMatched = activeRecords.filter(function (rec) {
      return matchesSearch(rec, query);
    });

    var counts = {
      all: queryMatched.length,
      critical: 0,
      elevated: 0,
      nominal: 0,
      idle: 0,
    };
    for (var i = 0; i < queryMatched.length; i += 1) {
      counts[queryMatched[i].analysis.status] += 1;
    }

    var pills = STATUS_ORDER.map(function (statusKey) {
      var active = state.statusFilter === statusKey;
      return el(
        "button",
        {
          type: "button",
          className: "filter-pill",
          "aria-pressed": String(active),
          onClick: function () {
            state.statusFilter = statusKey;
            render();
            dom.statusFilterGroup.querySelector('[aria-pressed="true"]').focus({preventScroll:true});
          },
        },
        [
          STATUS_LABELS[statusKey],
          el("span", {
            className: "filter-pill-count",
            text: String(counts[statusKey]),
          }),
        ]
      );
    });
    dom.statusFilterGroup.replaceChildren.apply(dom.statusFilterGroup, pills);

    dom.searchClearBtn.hidden = state.searchQuery.length === 0;
    var hasActiveFilters = state.searchQuery.trim().length > 0 || state.statusFilter !== "all";
    dom.resetFiltersBtn.hidden = !hasActiveFilters;

    if (activeRecords.length === 0) {
      dom.railCountText.textContent = "0 projects";
    } else if (filteredRecords.length === activeRecords.length) {
      dom.railCountText.textContent =
        activeRecords.length + (activeRecords.length === 1 ? " project" : " projects");
    } else {
      dom.railCountText.textContent =
        "Showing " + filteredRecords.length + " of " + activeRecords.length;
    }
  }

  function moveSelection(filteredRecords, nextIndex) {
    if (filteredRecords.length === 0) {
      return;
    }
    var bounded = Math.max(0, Math.min(filteredRecords.length - 1, nextIndex));
    var target = filteredRecords[bounded];
    state.selectedByMode[state.mode] = target.project;
    render();
    var optionEl = dom.projectList.querySelector('[data-project-id="' + target.project + '"]');
    if (optionEl) {
      optionEl.focus();
    }
  }

  function renderProjectList(activeRecords, filteredRecords, selectedRecord) {
    if (activeRecords.length === 0) {
      dom.projectList.replaceChildren(
        el("div", { className: "rail-empty" }, [
          el("span", {
            text:
              state.mode === "imported"
                ? "No imported usage JSON snapshots loaded."
                : "No sample snapshots available.",
          }),
          state.mode === "imported"
            ? el("button", {
                type: "button",
                className: "btn btn-primary btn-sm",
                text: "Import Usage JSON",
                onClick: function () {
                  dom.fileInput.click();
                },
              })
            : null,
        ])
      );
      return;
    }

    if (filteredRecords.length === 0) {
      dom.projectList.replaceChildren(
        el("div", { className: "rail-empty" }, [
          el("span", { text: "No projects match the current search or status filter." }),
          el("button", {
            type: "button",
            className: "btn btn-secondary btn-sm",
            text: "Reset filters",
            onClick: resetFilters,
          }),
        ])
      );
      return;
    }

    var items = filteredRecords.map(function (record, index) {
      var isSelected = selectedRecord && selectedRecord.project === record.project;
      var primary = record.analysis.peakMeter;

      return el(
        "button",
        {
          type: "button",
          role: "option",
          className: "project-item",
          "aria-selected": String(Boolean(isSelected)),
          "data-project-id": record.project,
          tabIndex: isSelected ? 0 : -1,
          onClick: function () {
            state.selectedByMode[state.mode] = record.project;
            render();
            if (window.matchMedia("(max-width: 920px)").matches) {
              dom.detailPane.scrollIntoView({behavior: reduced.matches ? "auto" : "smooth"});
            } else {
              dom.projectList.querySelector('[aria-selected="true"]').focus({preventScroll:true});
            }
          },
          onKeyDown: function (event) {
            if (event.key === "ArrowDown") {
              event.preventDefault();
              moveSelection(filteredRecords, index + 1);
            } else if (event.key === "ArrowUp") {
              event.preventDefault();
              moveSelection(filteredRecords, index - 1);
            } else if (event.key === "Home") {
              event.preventDefault();
              moveSelection(filteredRecords, 0);
            } else if (event.key === "End") {
              event.preventDefault();
              moveSelection(filteredRecords, filteredRecords.length - 1);
            }
          },
        },
        [
          el("div", { className: "project-item-top" }, [
            el("span", { className: "project-item-id", text: record.project }),
            buildStatusPill(record.analysis),
          ]),
          el("div", { className: "project-item-sub" }, [
            el("span", { text: record.analysis.profile }),
            el("span", {
              className: "project-item-pct",
              text: Schema.formatPercent(primary.ratio),
            }),
          ]),
          buildMeterBar(primary.ratio, false),
          el("div", { className: "project-item-bytes" }, [
            primary.label +
              ": " +
              Schema.formatBytes(primary.used) +
              " / " +
              Schema.formatBytes(primary.limit),
          ]),
        ]
      );
    });

    dom.projectList.replaceChildren.apply(dom.projectList, items);
  }

  function buildLogCard(title, logUsage) {
    var ratio =
      logUsage.log_limit_bytes > 0
        ? logUsage.records_file_bytes / logUsage.log_limit_bytes
        : logUsage.records_file_bytes > 0
        ? 1
        : 0;
    var headroom = Math.max(0, logUsage.log_limit_bytes - logUsage.records_file_bytes);
    var allocationDelta = logUsage.records_allocated_bytes - logUsage.records_file_bytes;
    var allocNote =
      allocationDelta > 0
        ? "+" + Schema.formatBytes(allocationDelta) + " fs block overhead"
        : allocationDelta < 0
        ? "Sparse / compressed blocks"
        : "Matches logical file length";

    return el("article", { className: "metric-card" }, [
      el("div", { className: "metric-card-header" }, [
        el("h3", { className: "metric-card-title", text: title }),
      ]),
      el("div", { className: "meter-headline" }, [
        el("div", null, [
          el("span", {
            className: "meter-primary",
            text: Schema.formatBytes(logUsage.records_file_bytes),
          }),
          el("span", {
            className: "meter-limit",
            text: " / " + Schema.formatBytes(logUsage.log_limit_bytes),
          }),
        ]),
        el("span", { className: "meter-pct", text: Schema.formatPercent(ratio) }),
      ]),
      buildMeterBar(ratio, true),
      el("dl", { className: "kv-list" }, [
        buildKvItem(
          "Logical file",
          Schema.formatBytes(logUsage.records_file_bytes),
          Schema.formatRawBytes(logUsage.records_file_bytes)
        ),
        buildKvItem(
          "Allocated blocks",
          Schema.formatBytes(logUsage.records_allocated_bytes),
          allocNote
        ),
        buildKvItem(
          "Engine log limit",
          Schema.formatBytes(logUsage.log_limit_bytes),
          Schema.formatRawBytes(logUsage.log_limit_bytes)
        ),
        buildKvItem(
          "Space remaining",
          Schema.formatBytes(headroom),
          logUsage.records_file_bytes > logUsage.log_limit_bytes ? "Exceeds configured limit" : "Within log limit"
        ),
      ]),

    ]);
  }

  function buildVolumeCard(volume) {
    if (!volume) {
      return el("article", { className: "metric-card" }, [
        el("div", { className: "metric-card-header" }, [
          el("h3", { className: "metric-card-title", text: "Dedicated volume" }),
        ]),
        el("div", {
          className: "null-state",
          text:
            "This snapshot has no dedicated volume metrics.",
        }),
      ]);
    }

    var ratio = volume.capacity_bytes > 0 ? volume.used_bytes / volume.capacity_bytes : 0;
    var reserved = Math.max(0, volume.capacity_bytes - volume.used_bytes - volume.available_bytes);

    return el("article", { className: "metric-card" }, [
      el("div", { className: "metric-card-header" }, [
        el("h3", { className: "metric-card-title", text: "Dedicated volume" }),
      ]),
      el("div", { className: "meter-headline" }, [
        el("div", null, [
          el("span", {
            className: "meter-primary",
            text: Schema.formatBytes(volume.used_bytes),
          }),
          el("span", {
            className: "meter-limit",
            text: " / " + Schema.formatBytes(volume.capacity_bytes) + " fs capacity",
          }),
        ]),
        el("span", { className: "meter-pct", text: Schema.formatPercent(ratio) }),
      ]),
      buildMeterBar(ratio, true),
      el("dl", { className: "kv-list" }, [
        buildKvItem(
          "Used bytes",
          Schema.formatBytes(volume.used_bytes),
          Schema.formatRawBytes(volume.used_bytes)
        ),
        buildKvItem(
          "Available to writer",
          Schema.formatBytes(volume.available_bytes),
          Schema.formatRawBytes(volume.available_bytes)
        ),
        buildKvItem(
          "Filesystem capacity",
          Schema.formatBytes(volume.capacity_bytes),
          Schema.formatRawBytes(volume.capacity_bytes)
        ),
        buildKvItem(
          "Configured ceiling",
          Schema.formatBytes(volume.limit_bytes),
          Schema.formatRawBytes(volume.limit_bytes)
        ),
      ]),
      reserved > 0
        ? el("p", {
            className: "card-note",
            text:
              "Includes " +
              Schema.formatBytes(reserved) +
              " in filesystem-reserved blocks (capacity minus used and unprivileged available bytes).",
          })
        : null,
    ]);
  }

  function buildEconomyCard(economy) {
    var ratio =
      economy.limit_bytes > 0
        ? economy.used_bytes / economy.limit_bytes
        : economy.used_bytes > 0
        ? 1
        : 0;
    var remaining = Math.max(0, economy.limit_bytes - economy.used_bytes);
    var overflow = Math.max(0, economy.used_bytes - economy.limit_bytes);

    var diagNode;
    if (economy.diagnostics) {
      var d = economy.diagnostics;
      var cacheLookups = d.index_cache_hits + d.index_cache_misses;
      var hitRate = cacheLookups > 0 ? Schema.formatPercent(d.index_cache_hits / cacheLookups) : "—";
      var cacheRatio =
        d.index_cache_limit_bytes > 0 ? d.index_cache_bytes / d.index_cache_limit_bytes : 0;

      diagNode = el("div", { className: "diagnostics-block" }, [
        el("div", { className: "diag-group" }, [
          el("h4", { className: "diag-title", text: "Index Block Cache" }),
          buildMeterBar(cacheRatio, false),
          el("dl", { className: "kv-list" }, [
            buildKvItem(
              "Cache resident",
              Schema.formatBytes(d.index_cache_bytes),
              "Limit " + Schema.formatBytes(d.index_cache_limit_bytes)
            ),
            buildKvItem("Derived hit rate", hitRate, Schema.formatInteger(cacheLookups) + " lookups"),
            buildKvItem("Cache hits", Schema.formatInteger(d.index_cache_hits), "index_cache_hits"),
            buildKvItem(
              "Cache misses",
              Schema.formatInteger(d.index_cache_misses),
              "index_cache_misses"
            ),
          ]),
        ]),
        el("div", { className: "diag-group" }, [
          el("h4", { className: "diag-title", text: "Maintenance Worker I/O" }),
          el("dl", { className: "kv-list" }, [
            buildKvItem(
              "Worker read",
              Schema.formatBytes(d.worker_read_bytes),
              Schema.formatRawBytes(d.worker_read_bytes)
            ),
            buildKvItem(
              "Worker write",
              Schema.formatBytes(d.worker_write_bytes),
              Schema.formatRawBytes(d.worker_write_bytes)
            ),
            buildKvItem("Merges completed", Schema.formatInteger(d.worker_merges), "worker_merges"),
            buildKvItem("Folds completed", Schema.formatInteger(d.worker_folds), "worker_folds"),
          ]),
        ]),
      ]);
    } else {
      diagNode = el("p", {
        className: "card-note",
        text:
          "economy_data.diagnostics omitted — emda-server reports index block cache and maintenance worker counters only while the economy store is open.",
      });
    }

    return el("article", { className: "metric-card metric-card-full" }, [
      el("div", { className: "metric-card-header" }, [
        el("h3", { className: "metric-card-title", text: "Economy data" }),
      ]),
      el("div", { className: "meter-headline" }, [
        el("div", null, [
          el("span", {
            className: "meter-primary",
            text: Schema.formatBytes(economy.used_bytes),
          }),
          el("span", {
            className: "meter-limit",
            text: " / " + Schema.formatBytes(economy.limit_bytes),
          }),
        ]),
        el("span", { className: "meter-pct", text: Schema.formatPercent(ratio) }),
      ]),
      buildMeterBar(ratio, true),
      el("dl", { className: "kv-list" }, [
        buildKvItem(
          "Directory tree used",
          Schema.formatBytes(economy.used_bytes),
          Schema.formatRawBytes(economy.used_bytes)
        ),
        buildKvItem(
          "Configured quota",
          Schema.formatBytes(economy.limit_bytes),
          Schema.formatRawBytes(economy.limit_bytes)
        ),
        buildKvItem(
          overflow > 0 ? "Quota overflow" : "Headroom remaining",
          Schema.formatBytes(overflow > 0 ? overflow : remaining),
          overflow > 0
            ? "Above economy_data_bytes ceiling"
            : "Includes reclaim reserve when enabled"
        ),
        buildKvItem(
          "Store diagnostics",
          economy.diagnostics ? "Present (store open)" : "Omitted (store closed)",
          "economy_data.diagnostics"
        ),
      ]),
      diagNode,
    ]);
  }

  function buildWorkerCard(worker) {
    if (!worker) {
      return el("article", { className: "metric-card" }, [
        el("div", { className: "metric-card-header" }, [
          el("h3", { className: "metric-card-title", text: "Worker resources" }),
        ]),
        el("div", {
          className: "null-state",
          text:
            "No worker metrics reported. Shared servers keep process totals private.",
        }),
      ]);
    }

    var totalCpu = worker.user_cpu_microseconds + worker.system_cpu_microseconds;
    var rssDisplay =
      worker.resident_bytes === null
        ? "Unavailable"
        : Schema.formatBytes(worker.resident_bytes);
    var rssSub =
      worker.resident_bytes === null
        ? "procfs RSS unavailable on host"
        : Schema.formatRawBytes(worker.resident_bytes);

    return el("article", { className: "metric-card" }, [
      el("div", { className: "metric-card-header" }, [
        el("h3", { className: "metric-card-title", text: "Worker resources" }),
      ]),
      el("dl", { className: "kv-list" }, [
        buildKvItem(
          "User CPU",
          Schema.formatMicroseconds(worker.user_cpu_microseconds),
          Schema.formatInteger(worker.user_cpu_microseconds) + " µs"
        ),
        buildKvItem(
          "System CPU",
          Schema.formatMicroseconds(worker.system_cpu_microseconds),
          Schema.formatInteger(worker.system_cpu_microseconds) + " µs"
        ),
        buildKvItem("Current RSS", rssDisplay, rssSub),
        buildKvItem(
          "Peak RSS",
          Schema.formatBytes(worker.peak_resident_bytes),
          Schema.formatRawBytes(worker.peak_resident_bytes)
        ),
      ]),
      el("p", {
        className: "card-note",
        text:
          "Cumulative process CPU since worker launch: " +
          Schema.formatMicroseconds(totalCpu) +
          " (user + system, all threads). Counters and peak RSS reset when the worker restarts.",
      }),
    ]);
  }

  function buildRequestCpuCard(requestCpu) {
    if (!requestCpu) {
      return el("article", { className: "metric-card" }, [
        el("div", { className: "metric-card-header" }, [
          el("h3", { className: "metric-card-title", text: "Request CPU" }),
        ]),
        el("div", {
          className: "null-state",
          text:
            "Per-project handler CPU metering is not present in this snapshot. Enable measure_request_cpu: true in the project configuration to report request_cpu.",
        }),
      ]);
    }

    var meanUs =
      requestCpu.sampled_requests > 0
        ? requestCpu.cpu_microseconds / requestCpu.sampled_requests
        : null;

    return el("article", { className: "metric-card" }, [
      el("div", { className: "metric-card-header" }, [
        el("h3", { className: "metric-card-title", text: "Request CPU" }),
      ]),
      el("dl", { className: "kv-list" }, [
        buildKvItem(
          "Handler CPU",
          Schema.formatMicroseconds(requestCpu.cpu_microseconds),
          Schema.formatInteger(requestCpu.cpu_microseconds) + " µs"
        ),
        buildKvItem(
          "Sampled requests",
          Schema.formatInteger(requestCpu.sampled_requests),
          "Admitted requests since start"
        ),
        buildKvItem(
          "Derived mean CPU / request",
          meanUs === null ? "—" : Schema.formatMicroseconds(meanUs),
          meanUs === null ? "No sampled requests yet" : "cpu_microseconds / sampled_requests"
        ),
      ]),
      el("p", {
        className: "card-note",
        text:
          "Measures synchronous handler-thread CPU after authentication and admission. project_usage and project_status calls do not advance these counters.",
      }),
    ]);
  }

  function renderEmptyDetail(activeRecords) {
    if (activeRecords.length === 0 && state.mode === "imported") {
      dom.detailPane.replaceChildren(
        el("div", { className: "empty-detail" }, [
          el("h2", { className: "empty-detail-title", text: "Open a project snapshot" }),
          el("p", {
            className: "empty-detail-copy",
            text:
              "Choose one or more project usage JSON files. Your snapshots stay in this tab and are kept separate from sample projects.",
          }),
          el("div", { className: "empty-detail-actions" }, [
            el("button", {
              type: "button",
              className: "btn btn-primary",
              text: "Choose Usage JSON file…",
              onClick: function () {
                dom.fileInput.click();
              },
            }),
            el("button", {
              type: "button",
              className: "btn btn-secondary",
              text: "Switch to Sample mode",
              onClick: function () {
                setMode("sample");
              },
            }),
          ]),
        ])
      );
      return;
    }

    dom.detailPane.replaceChildren(
      el("div", { className: "empty-detail" }, [
        el("h2", { className: "empty-detail-title", text: "No matching projects" }),
        el("p", {
          className: "empty-detail-copy",
          text:
            "Adjust or reset the search query and status filter to inspect project storage, quota, and worker telemetry.",
        }),
        el("div", { className: "empty-detail-actions" }, [
          el("button", {
            type: "button",
            className: "btn btn-secondary",
            text: "Reset search & filters",
            onClick: resetFilters,
          }),
        ]),
      ])
    );
  }

  var activePage = "Overview";
  var lastDetail = null;

  function overview(record) {
    const { peakMeter, meters, hasEconomy } = record.analysis;
    const remaining = peakMeter.limit - peakMeter.used;
    const ring = el("div", { className: "gauge", "aria-hidden": "true" }, [
      el("strong", { text: Schema.formatPercent(peakMeter.ratio) }),
      el("span", { text: "used" }),
    ]);
    ring.style.setProperty("--usage", Math.min(1, peakMeter.ratio));
    const focus = el("div", { className: "focus-meter " + "tone-" + record.analysis.status }, [
      ring,
      el("div", {className:"gauge-caption"}, [
        el("span", { className:"eyebrow", text:"Highest usage" }),
        el("h3", { text:peakMeter.label }),
        el("p", { text:Schema.formatBytes(peakMeter.used)+" of "+Schema.formatBytes(peakMeter.limit) }),
        el("strong", {text:Schema.formatBytes(Math.abs(remaining)) + (remaining < 0 ? " over the limit" : " below the limit")}),
      ]),
    ]);
    const resources = meters.filter(m => !(hasEconomy && m.key === "sql")).map(m =>
      el("div", { className:"resource" }, [
        el("div", {className:"resource-info"}, [
          el("span", {text:m.label}),
          el("span", {text:Schema.formatBytes(m.used)+" / "+Schema.formatBytes(m.limit)}),
          el("b", {text:Schema.formatPercent(m.ratio)}),
        ]),
        buildMeterBar(m.ratio, true),
      ])
    );
    return el("section", {className:"overview"}, [
      focus,
      el("div", {className:"resource-list"}, [
        el("h3", {text:"Storage breakdown"}), ...resources,
        el("p", {className:"detail-note",text:hasEconomy
          ? "The data log counts toward the economy quota. Space reserved for maintenance may limit writes sooner."
          : "Each log has its own limit. Volume usage includes other files on the same disk."}),
      ]),
    ]);
  }

  function renderDetail(activeRecords, record) {
    if (!record) {
      lastDetail = null;
      renderEmptyDetail(activeRecords);
      return;
    }
    if (lastDetail === record) return;
    lastDetail = record;
    const {usage,analysis} = record;
    const header = el("header", { className:"project-heading" }, [
      el("div", {className:"detail-title-group"}, [
        el("h2", {className:"detail-project-id",text:record.project}),
        buildStatusPill(analysis),
      ]),
      el("div", {className:"detail-note",text:[analysis.profile,record.isSample ? "Sample snapshot" : record.sourceFile,record.isSample ? null : record.capturedAt].filter(Boolean).join("   ·   ")}),
    ]);
    const pages = {
      Overview: () => overview(record),
      Storage: () => el("div", {className:"cards-grid"}, [
        usage.economy_data ? buildEconomyCard(usage.economy_data) : null,
        buildLogCard("Data log",usage.data),
        usage.economy_data ? null : buildLogCard("SQL log",usage.sql),
        buildVolumeCard(usage.volume),
      ]),
      Compute: () => el("div",{className:"cards-grid"},[
        buildWorkerCard(usage.worker), buildRequestCpuCard(usage.request_cpu || null),
      ]),
      JSON: () => el("pre",{className:"raw-json-pre",text:JSON.stringify(usage,null,2)}),
    };
    const panel = el("div", {className:"page-body"});
    const controls = el("div",{className:"page-nav",role:"group","aria-label":"Project details"});
    function show(page) {
      activePage = page;
      for (const button of controls.children) {
        button.setAttribute("aria-pressed", String(button.textContent === page));
      }
      panel.replaceChildren(pages[page]());
    }
    for (const page of Object.keys(pages)) {
      controls.appendChild(el("button",{type:"button",text:page,onClick:()=>show(page)}));
    }
    dom.detailPane.replaceChildren(header,controls,panel);
    show(activePage);
  }

  function render() {
    renderTopbarAndBanner();
    renderFeedback();
    var activeRecords = getActiveRecords();
    var filteredRecords = getFilteredRecords();
    var selectedRecord = getSelectedRecord(filteredRecords);
    renderSummary(activeRecords);
    renderFilters(activeRecords, filteredRecords);
    renderProjectList(activeRecords, filteredRecords, selectedRecord);
    renderDetail(activeRecords, selectedRecord);
  }

  function setMode(nextMode) {
    if (nextMode !== "sample" && nextMode !== "imported") {
      return;
    }
    state.mode = nextMode;
    render();
  }

  function resetFilters() {
    state.searchQuery = "";
    state.statusFilter = "all";
    dom.searchInput.value = "";
    render();
  }

  let importVersion = 0;
  function clearImportedData() {
    importVersion++;
    var removedCount = state.importedProjects.length;
    state.importedProjects = [];
    state.selectedByMode.imported = null;
    state.searchQuery = "";
    state.statusFilter = "all";
    dom.searchInput.value = "";
    state.feedback = {
      kind: "success",
      title:
        "Cleared " +
        removedCount +
        " imported snapshot" +
        (removedCount === 1 ? "" : "s") +
        " from memory.",
      details: ["Bundled sample data remains available separately in Sample mode."],
    };
    render();
  }

  function readFileAsText(file) {
    return new Promise(function (resolve, reject) {
      if (file.size > Schema.MAX_IMPORT_BYTES) {
        reject(
          new Error(
            "File exceeds the 2 MiB import limit (" + Schema.formatBytes(file.size) + ")."
          )
        );
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        resolve(typeof reader.result === "string" ? reader.result : "");
      };
      reader.onerror = function () {
        reject(new Error("Could not read local file."));
      };
      reader.readAsText(file);
    });
  }

  function upsertImportedRecords(records) {
    var added = 0;
    var updated = 0;
    var firstProjectId = null;

    for (var i = 0; i < records.length; i += 1) {
      var hydrated = hydrateRecord(records[i], false);
      if (!firstProjectId) {
        firstProjectId = hydrated.project;
      }
      var existingIdx = -1;
      for (var j = 0; j < state.importedProjects.length; j += 1) {
        if (state.importedProjects[j].project === hydrated.project) {
          existingIdx = j;
          break;
        }
      }
      if (existingIdx !== -1) {
        state.importedProjects[existingIdx] = hydrated;
        updated += 1;
      } else {
        state.importedProjects.push(hydrated);
        added += 1;
      }
    }

    return { added: added, updated: updated, firstProjectId: firstProjectId };
  }

  function handleFileSelection(fileList) {
    if (!fileList || fileList.length === 0) {
      return;
    }
    var files = Array.prototype.slice.call(fileList);
    const version = ++importVersion;
    var importedBatch = [];
    var errorLines = [];

    Promise.all(
      files.map(function (file) {
        return readFileAsText(file)
          .then(function (text) {
            var parsed = Schema.parseUsageImport(text, file.name);
            if (!parsed.ok) {
              for (var e = 0; e < parsed.errors.length; e += 1) {
                errorLines.push(file.name + ": " + parsed.errors[e]);
              }
            } else {
              for (var r = 0; r < parsed.records.length; r += 1) {
                importedBatch.push(parsed.records[r]);
              }
            }
          })
          .catch(function (err) {
            errorLines.push(file.name + ": " + (err && err.message ? err.message : "Read failed."));
          });
      })
    ).then(function () {
      if (version !== importVersion) return;
      if (importedBatch.length > 0) {
        var result = upsertImportedRecords(importedBatch);
        state.mode = "imported";
        state.searchQuery = "";
        state.statusFilter = "all";
        dom.searchInput.value = "";
        state.selectedByMode.imported = result.firstProjectId;

        var summaryParts = [];
        if (result.added > 0) {
          summaryParts.push(result.added + " added");
        }
        if (result.updated > 0) {
          summaryParts.push(result.updated + " updated");
        }

        if (errorLines.length > 0) {
          state.feedback = {
            kind: "error",
            title:
              "Imported " +
              importedBatch.length +
              " valid snapshot" +
              (importedBatch.length === 1 ? "" : "s") +
              " (" +
              summaryParts.join(", ") +
              "), with " +
              errorLines.length +
              " validation error" +
              (errorLines.length === 1 ? "" : "s") +
              ":",
            details: errorLines.slice(0, 10),
          };
        } else {
          state.feedback = {
            kind: "success",
            title:
              "Imported " +
              importedBatch.length +
              " validated project_usage snapshot" +
              (importedBatch.length === 1 ? "" : "s") +
              " (" +
              summaryParts.join(", ") +
              ").",
            details: [],
          };
        }
      } else {
        state.feedback = {
          kind: "error",
          title:
            "Import rejected — JSON did not match the emda-server project_usage schema:",
          details: errorLines.slice(0, 10),
        };
      }
      render();
    });
  }

  dom.modeSampleBtn.addEventListener("click", function () {
    setMode("sample");
  });

  dom.modeImportedBtn.addEventListener("click", function () {
    setMode("imported");
  });

  dom.importTriggerBtn.addEventListener("click", function () {
    dom.fileInput.click();
  });

  dom.fileInput.addEventListener("change", function () {
    handleFileSelection(dom.fileInput.files);
    dom.fileInput.value = "";
  });

  dom.clearImportedBtn.addEventListener("click", clearImportedData);

  dom.searchInput.addEventListener("input", function () {
    state.searchQuery = dom.searchInput.value;
    render();
  });

  dom.searchClearBtn.addEventListener("click", function () {
    state.searchQuery = "";
    dom.searchInput.value = "";
    dom.searchInput.focus();
    render();
  });

  dom.resetFiltersBtn.addEventListener("click", resetFilters);

  document.addEventListener("keydown", function (event) {
    var activeTag =
      document.activeElement && document.activeElement.tagName
        ? document.activeElement.tagName.toLowerCase()
        : "";
    var typing = activeTag === "input" || activeTag === "textarea" || activeTag === "select";

    if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !event.altKey) {
      event.preventDefault();
      dom.searchInput.focus();
      dom.searchInput.select();
      return;
    }

    if (event.key === "Escape") {
      if (document.activeElement === dom.searchInput && state.searchQuery.length > 0) {
        event.preventDefault();
        state.searchQuery = "";
        dom.searchInput.value = "";
        render();
      } else if (state.feedback) {
        event.preventDefault();
        state.feedback = null;
        renderFeedback();
      } else if (state.searchQuery.trim().length > 0 || state.statusFilter !== "all") {
        event.preventDefault();
        resetFilters();
      }
    }
  });

  render();
})();

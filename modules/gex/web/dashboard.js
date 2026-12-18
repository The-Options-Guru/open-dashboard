// The GEX tab's main script: fetches the snapshot, keeps it fresh, and has
// each chart draw it. common.js and one file per chart run before this (see
// module.toml). Split out of index.html 2026-09-11, and into those files
// 2026-10-24. Kept plain IIFEs run in order: no module, no defer, so
// execution order and DOM readiness are exactly what they were inline.

(function () {
  "use strict";

  var G = window.ODGex, S = G.state;
  var todayET = G.todayET,
      etClock = G.etClock,
      el = G.el,
      qs = G.qs,
      isMarketHoursET = G.isMarketHoursET,
      STALE_SNAPSHOT_MS = G.STALE_SNAPSHOT_MS,
      isStalled = G.isStalled,
      renderStats = G.renderStats,
      metricTitle = G.metricTitle,
      renderLegend = G.renderLegend,
      renderChart = G.renderChart,
      renderTable = G.renderTable,
      loadPriceHistory = G.loadPriceHistory,
      renderPriceChart = G.renderPriceChart,
      loadGexHistory = G.loadGexHistory,
      renderGexHistoryChart = G.renderGexHistoryChart,
      renderIvSkewChart = G.renderIvSkewChart,
      renderHeatmap = G.renderHeatmap;

  // How often the page checks its snapshot's age (a read from this PC, not a
  // vendor call); a vendor call is made only once it's STALE_SNAPSHOT_MS old.
  var REFRESH_MS = 15000;
  var subtitle = document.getElementById("subtitle");
  var content = document.getElementById("content");
  var strikeRangeSel = document.getElementById("strikeRange");
  var allExpirationsCheck = document.getElementById("allExpirationsCheck");
  var gexModeSelect = document.getElementById("gexModeSelect");
  var strikeChartTitle = document.getElementById("strikeChartTitle");
  var loadStatus = document.getElementById("loadStatus");
  var autoState = document.getElementById("autoState");

  var statusEl = null;
  var refreshTimer = null;
  // A load still out: the timer skips its tick rather than send another.
  // A rate-limited refresh can take minutes, and ticks piling up behind it
  // took every one of the page's connections to the server, freezing every
  // tab (Mint, 2026-11-09).
  var loading = false;

  function showStatus(msg, isError) {
    content.style.display = "none";
    if (statusEl) statusEl.remove();
    statusEl = el("div", "status" + (isError ? " error" : ""), msg);
    content.parentNode.insertBefore(statusEl, content);
  }

  function hideStatus() {
    if (statusEl) { statusEl.remove(); statusEl = null; }
    content.style.display = "";
  }

  function render(snap) {
    S.snapshot = snap;
    hideStatus();
    var todayEt = todayET();
    var isAll = snap.expiration === "ALL";
    var isZeroDte = !isAll && snap.expiration === todayEt;
    var expirationLabel = isAll
      ? (snap.expirationsIncluded || []).length + " expirations combined"
      : snap.expiration + (isZeroDte ? " (0DTE)" : "");
    subtitle.textContent =
      snap.underlying + " · " + snap.optionRoot + " · " + expirationLabel +
      " — as of " + etClock(new Date(snap.asOf).getTime()) + " ET" +
      (isAll ? " (" + snap.expirationsIncluded[0] + " → " + snap.expirationsIncluded[snap.expirationsIncluded.length - 1] + ")" : "");
    renderLegend();
    if (strikeChartTitle) strikeChartTitle.textContent = metricTitle();
    renderStats(snap);
    renderChart(snap);
    renderIvSkewChart(snap);
    renderHeatmap(snap);
    renderTable(snap);
    renderPriceChart();
    renderGexHistoryChart();
    announceOpenInterest(snap);
  }

  // Per-strike open interest for the flow tab's ">OI" tag (flags.js), over a
  // DOM event. Single-expiration snapshots only: a merged one sums
  // OI across ten dates, which can't say whether one 0DTE order exceeded its
  // own contract's book. Covers the stored strike window (nearest 160), so a
  // far-OTM flag outside it simply gets no tag.
  function announceOpenInterest(snap) {
    if (!snap || snap.expiration === "ALL" || !Array.isArray(snap.strikes)) return;
    document.dispatchEvent(
      new CustomEvent("gex:snapshot-loaded", {
        detail: {
          symbol: snap.underlying,
          root: snap.optionRoot,
          expiration: snap.expiration,
          strikes: snap.strikes.map(function (s) { return [s.strike, s.callOi, s.putOi]; }),
        },
      })
    );
  }

  function fetchSnapshot(query) {
    return fetch("/api/m/gex/snapshot?" + query, { cache: "no-store" }).then(function (res) {
      if (!res.ok) {
        return res.json().then(function (b) {
          var e = new Error(b.error || ("HTTP " + res.status));
          e.status = res.status;
          throw e;
        });
      }
      return res.json();
    });
  }

  // One round trip, not two. /api/m/gex/refresh computes and stores the snapshot
  // anyway, so `withSnapshot=1` asks it to hand back what it just built instead
  // of us re-fetching the identical bytes from /api/m/gex/snapshot.
  //
  // The fallback is not defensive padding — it is the live path in three real
  // cases: the write limiter refusing (429), an upstream failure (502), and a
  // tab whose cached copy of this file is newer than the deployed server. In
  // all three we behave exactly as before, which is what makes this change
  // safe to ship without coordinating the two halves.
  //
  // Falling back must not be silent, though: the stored copy can be stale, and
  // a refresh that keeps failing looked like nothing more than a climbing age.
  // onFailure gets the server's reason so the caller can show it.
  function fetchRefreshThenSnapshot(query, onFailure) {
    return fetch("/api/m/gex/refresh?" + query + "&withSnapshot=1", { cache: "no-store" })
      .then(function (res) {
        return res.json().catch(function () { return null; }).then(function (body) {
          if (res.ok) return body;
          throw new Error((body && (body.reason || body.error)) || "HTTP " + res.status);
        });
      })
      .then(null, function (err) {
        // fetch itself rejects with a TypeError when the server can't be reached.
        if (onFailure) onFailure(err instanceof TypeError ? "couldn't reach the server" : err.message);
        return null;
      })
      .then(function (body) {
        if (body && body.snapshot) return body.snapshot;
        return fetchSnapshot(query);
      });
  }

  function showLoadProblem(text) {
    loadStatus.textContent = text;
    loadStatus.title = text;
    loadStatus.classList.toggle("error", !!text);
  }

  // Cold-start retry backoff: only used when there's truly nothing cached
  // yet for this symbol (first-ever request landing during an upstream rate
  // limit). Once a symbol has been fetched successfully even once, the store holds
  // onto that snapshot indefinitely, so a later failed refresh just falls
  // through to serving the old data instead of hitting this path at all.
  var coldStartRetryDelay = 3000;
  var coldStartRetryTimer = null;

  // Pull a snapshot for the current symbol/root/expiration, identically for
  // every selection: read what the store has, and only hit the data provider if that snapshot
  // is missing or older than STALE_SNAPSHOT_MS. Refreshes are additionally
  // throttled server-side, so simultaneous requests for the same symbol
  // collapse into one upstream call rather than one per viewer.
  //
  // This function is the USER-INITIATED path — page load, and symbol / root /
  // expiration changes. It always honours the age rule, at any hour, so a
  // reload after the bell fetches current data. There is no market-hours gate
  // here on purpose; that gate lives solely in the auto-refresh interval (see
  // restartAutoRefresh), which is the thing we want silent after hours.
  //
  // So: reloading the page is the manual refresh. Nothing polls on its own
  // once the market closes, but anything you actually do fetches.
  function refreshAndLoad() {
    if (!S.params.expiration) return;
    if (coldStartRetryTimer) { clearTimeout(coldStartRetryTimer); coldStartRetryTimer = null; }
    showLoadProblem("");
    loadStatus.textContent = "Loading…";
    loading = true;
    var query = qs(S.params);
    var requestedQuery = query; // compared by value at retry time: the selection may have moved on
    var refreshFailure = null;
    function noteFailure(reason) { refreshFailure = reason; }

    var promise = fetchSnapshot(query)
      .then(function (snap) {
        return isStalled(snap) ? fetchRefreshThenSnapshot(query, noteFailure) : snap;
      })
      .catch(function (err) {
        // Nothing stored for this combo yet — first ever view of this symbol.
        if (err.status === 404) return fetchRefreshThenSnapshot(query, noteFailure);
        throw err;
      });

    promise
      .then(function (snap) {
        if (snap.error) throw new Error(snap.error);
        coldStartRetryDelay = 3000;
        render(snap);
        showLoadProblem(refreshFailure ? "Couldn't refresh: " + refreshFailure + " — showing the last stored snapshot" : "");
      })
      .catch(function (err) {
        if (S.snapshot) {
          // We have something on screen already (possibly for a different
          // selection mid-switch) — a failed refresh just means it didn't
          // update this cycle, not that anything is broken.
          var reason = refreshFailure ||
            (err instanceof TypeError ? "couldn't reach the server" : err.message || "the server didn't answer");
          showLoadProblem("Couldn't refresh: " + reason + " — showing cached data");
          return;
        }
        // Nothing cached yet for this exact selection — likely a brand new
        // symbol landing during an upstream rate-limit window. Retry with
        // backoff rather than dead-ending on a scary error; the throttle
        // and the 120/min window both clear within seconds to low tens of
        // seconds, so this self-heals quickly. The reason is shown when there
        // is one: a slow or refusing connection isn't "high demand".
        var why = refreshFailure ||
          (err instanceof TypeError ? "couldn't reach the server" : err.message || "");
        loadStatus.textContent = "";
        showStatus(why ? "Not loaded yet (" + why + ") — retrying automatically…"
                       : "High demand right now — retrying automatically…", false);
        coldStartRetryTimer = setTimeout(function () {
          coldStartRetryTimer = null;
          if (qs(S.params) === requestedQuery) refreshAndLoad();
        }, coldStartRetryDelay);
        coldStartRetryDelay = Math.min(coldStartRetryDelay * 2, 20000);
      })
      .then(function () { loading = false; }, function () { loading = false; });
    loadPriceHistory(S.params.symbol);
    loadGexHistory({ symbol: S.params.symbol, root: S.params.root, expiration: S.params.expiration });
  }

  // Only rendered when paused. Without it a frozen "Snapshot age" that keeps
  // climbing looks like the bug we just fixed rather than a deliberate pause,
  // and it names reload as the way to update since that is now the only
  // manual trigger.
  function updateAutoState() {
    autoState.textContent = isMarketHoursET()
      ? ""
      : "Market closed — auto-refresh paused, reload to update";
  }

  function restartAutoRefresh() {
    if (refreshTimer) clearInterval(refreshTimer);
    // The interval keeps ticking around the clock but only *acts* during
    // market hours. Deliberately not clearInterval'd after the bell: the tick
    // is what notices the market reopening, so a tab left open overnight goes
    // live again at 9:30 on its own instead of needing a reload. A tick
    // outside market hours costs one Date comparison — no fetch of any kind.
    refreshTimer = setInterval(function () {
      updateAutoState();
      if (isMarketHoursET() && !loading) refreshAndLoad();
    }, REFRESH_MS);
    updateAutoState();
  }

  // The symbol, root and expiration come from the shell's selection bar
  // (web/js/selection.js), shared by every tab. "All expirations" is this
  // tab's own: it swaps the selected date for every listed one.
  var selection = null;
  function applySelection() {
    if (!selection) return;
    var symbolChanged = selection.symbol !== S.params.symbol;
    S.params = {
      symbol: selection.symbol,
      root: selection.root,
      expiration: allExpirationsCheck.checked ? "ALL" : selection.expiration,
    };
    refreshAndLoad();
    if (symbolChanged) restartAutoRefresh();
  }
  document.addEventListener("od:selection", function (ev) {
    selection = ev.detail;
    applySelection();
  });

  strikeRangeSel.addEventListener("change", function () {
    if (S.snapshot) {
      renderChart(S.snapshot);
      renderIvSkewChart(S.snapshot);
      renderHeatmap(S.snapshot);
      renderTable(S.snapshot);
    }
  });

  function onChartMetricChange() {
    renderLegend();
    if (strikeChartTitle) strikeChartTitle.textContent = metricTitle();
    if (S.snapshot) { renderStats(S.snapshot); renderChart(S.snapshot); renderHeatmap(S.snapshot); renderTable(S.snapshot); }
  }

  gexModeSelect.addEventListener("change", function () {
    S.gexMode = gexModeSelect.value;
    onChartMetricChange();
  });

  // Vertical or horizontal by-strike bars, kept per browser. A cached
  // panel.html without the picker stays vertical.
  var barsLayoutSelect = document.getElementById("gexBarsLayout");
  var BARS_KEY = "gexBarsLayout";
  if (barsLayoutSelect) {
    try { if (localStorage.getItem(BARS_KEY) === "horizontal") barsLayoutSelect.value = "horizontal"; } catch (e) { /* vertical */ }
    S.barsLayout = barsLayoutSelect.value;
    barsLayoutSelect.addEventListener("change", function () {
      S.barsLayout = barsLayoutSelect.value;
      try { localStorage.setItem(BARS_KEY, S.barsLayout); } catch (e) { /* not kept */ }
      renderLegend();
      if (S.snapshot) renderChart(S.snapshot);
    });
  }

  // GEX, DEX, vanna or charm (common.js metricConfig), kept per browser.
  var greekSelect = document.getElementById("gexGreek");
  var GREEK_KEY = "gexGreek";
  if (greekSelect) {
    try {
      var kept = localStorage.getItem(GREEK_KEY);
      if (kept && greekSelect.querySelector('option[value="' + kept + '"]')) greekSelect.value = kept;
    } catch (e) { /* GEX */ }
    S.greek = greekSelect.value;
    greekSelect.addEventListener("change", function () {
      S.greek = greekSelect.value;
      try { localStorage.setItem(GREEK_KEY, S.greek); } catch (e) { /* not kept */ }
      onChartMetricChange();
    });
  }

  allExpirationsCheck.addEventListener("change", applySelection);

  // Redraw on resize, but **debounced** — `resize` fires continuously while a
  // window is dragged, and this handler rebuilds every chart from scratch.
  //
  // Measured 2026-09-16 on a full session's volume-flow grid at "All" strikes
  // (60 rows x 78 intervals, 6,531 SVG elements page-wide): **243 ms per event**,
  // so ten events cost 2.4 s of blocked main thread. The handler was already
  // undebounced before the volume-flow chart existed; that chart is ~70% of the
  // page's SVG by the close, so it turned a bad case into an unusable one.
  //
  // Trailing-only: nothing redraws mid-drag, then one redraw settles it. The SVGs
  // carry a viewBox with preserveAspectRatio, so they scale smoothly on their own
  // in the meantime and the delay is invisible — what is being recomputed is
  // label density and cell fitting, not the geometry.
  var RESIZE_DEBOUNCE_MS = 150;
  var resizeTimer = null;
  window.addEventListener("resize", function () {
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function () {
      resizeTimer = null;
      if (S.snapshot) {
        renderChart(S.snapshot);
        renderIvSkewChart(S.snapshot);
        renderHeatmap(S.snapshot);
        renderPriceChart();
        renderGexHistoryChart();
      }
    }, RESIZE_DEBOUNCE_MS);
  });

  // Charts measure their width when drawn, and a hidden tab measures 0:
  // redraw those that do once the tab is on screen.
  document.addEventListener("od:tab-shown", function (ev) {
    if (!ev.detail || ev.detail.name !== "gex" || !S.snapshot) return;
    renderIvSkewChart(S.snapshot);
    renderHeatmap(S.snapshot);
    renderGexHistoryChart();
  });

  renderLegend();
  selection = window.OpenDashboard && window.OpenDashboard.selection();
  applySelection();
})();

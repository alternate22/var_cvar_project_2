(function () {
  const state = document.getElementById("analytics-run-state");
  if (!state) return;
  const statusUrl = state.dataset.statusUrl;
  const btn = document.getElementById("run-analytics-btn");
  const msg = document.getElementById("analytics-running-message");
  const summary = document.getElementById("execution-summary");
  const startedAtEl = document.getElementById("analytics-started-at");
  const elapsedEl = document.getElementById("analytics-elapsed");
  let ticks = 0;
  let runStartedTs = null;

  const formatElapsed = (seconds) => {
    const s = Math.max(0, Math.floor(seconds));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    const mm = String(m).padStart(2, "0");
    const ss = String(sec).padStart(2, "0");
    return h > 0 ? `${String(h).padStart(2, "0")}:${mm}:${ss}` : `${mm}:${ss}`;
  };

  const renderTiming = () => {
    if (!runStartedTs) return;
    const startedMs = runStartedTs * 1000;
    if (startedAtEl) startedAtEl.textContent = new Date(startedMs).toLocaleString();
    if (elapsedEl) elapsedEl.textContent = formatElapsed((Date.now() - startedMs) / 1000);
  };

  const poll = async () => {
    try {
      const res = await fetch(statusUrl, { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      ticks += 1;
      if (msg) msg.textContent = "Analytics is running" + ".".repeat((ticks % 3) + 1);
      if (summary && data.execution_log) summary.textContent = data.execution_log;
      if (typeof data.run_started_ts === "number") {
        runStartedTs = data.run_started_ts;
        renderTiming();
      }
      if (data.run_status && data.run_status !== "running") window.location.reload();
    } catch (err) {
      // Keep polling while the run is active.
    }
  };

  if (btn) btn.disabled = true;
  setInterval(renderTiming, 1000);
  setInterval(poll, 2000);
  poll();
})();

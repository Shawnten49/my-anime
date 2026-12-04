(() => {
  const shell = document.querySelector("[data-download-id]");
  if (!shell) return;
  const downloadId = shell.dataset.downloadId;
  const toast = document.querySelector("#admin-toast");
  let timer = null;

  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.setTimeout(() => toast.classList.remove("is-visible"), 3000);
  };

  const formatBytes = (value) => {
    let size = Number(value || 0);
    if (!size) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let index = 0;
    while (size >= 1024 && index < units.length - 1) {
      size /= 1024;
      index += 1;
    }
    return `${size.toFixed(index ? 1 : 0)} ${units[index]}`;
  };

  const setStatus = (row, status) => {
    row.dataset.status = status;
    const badge = row.querySelector(".status");
    if (!badge) return;
    badge.className = `status status-${status}`;
    badge.textContent = status;
  };

  const updateRow = (item) => {
    const row = document.querySelector(
      `[data-episode-id="${item.id}"]`
    );
    if (!row) return;
    setStatus(row, item.status);
    const progress = row.querySelector(".progress-track span");
    if (progress) progress.style.width = `${item.progress_percent || 0}%`;
    const percent = row.querySelector(".episode-progress");
    if (percent) percent.textContent = `${Number(item.progress_percent || 0).toFixed(1)}%`;
    const bytes = row.querySelector(".episode-bytes");
    if (bytes) {
      bytes.textContent = item.file_size_bytes
        ? `${formatBytes(item.downloaded_bytes)} / ${formatBytes(item.file_size_bytes)}`
        : formatBytes(item.downloaded_bytes);
    }
    const speed = row.querySelector(".episode-speed");
    if (speed) {
      speed.textContent = item.speed_bytes_per_second
        ? `${formatBytes(item.speed_bytes_per_second)}/s`
        : "—";
    }
    const eta = row.querySelector(".episode-eta");
    if (eta) {
      eta.textContent = item.eta_seconds == null
        ? "—"
        : `${Math.round(item.eta_seconds)} 秒`;
    }
  };

  const refresh = async () => {
    try {
      const parameters = new URLSearchParams(window.location.search);
      if (!parameters.has("page")) parameters.set("page", "1");
      if (!parameters.has("per_page")) parameters.set("per_page", "30");
      const response = await fetch(
        `/api/admin/downloads/${downloadId}/episodes?${parameters.toString()}`,
        {cache: "no-store"},
      );
      if (!response.ok) return;
      const data = await response.json();
      data.items.forEach(updateRow);
      if (!["running", "queued", "cancel_requested"].includes(data.download.status)) {
        window.clearInterval(timer);
        timer = null;
      }
    } catch (_) {
      // Keep the page usable if a single polling request fails.
    }
  };

  if (["running", "queued", "cancel_requested"].includes(shell.dataset.downloadStatus)) {
    timer = window.setInterval(refresh, 2000);
  }

  document.querySelectorAll(".retry-episode").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/admin/downloads/${button.dataset.downloadId}/episodes/${button.dataset.episodeId}/retry`,
          {method: "POST"},
        );
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.detail || "重试失败");
        window.location.reload();
      } catch (error) {
        button.disabled = false;
        showToast(error.message || "重试失败");
      }
    });
  });

  document.querySelectorAll(".admin-page-size").forEach((select) => {
    select.addEventListener("change", () => select.form?.submit());
  });
})();

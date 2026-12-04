(() => {
  const modal = document.querySelector("#download-modal");
  const openButton = document.querySelector("#open-download-modal");
  const closeButton = document.querySelector("#close-download-modal");
  const cancelButton = document.querySelector("#cancel-download-modal");
  const analyzeButton = document.querySelector("#analyze-download");
  const confirmButton = document.querySelector("#confirm-download");
  const urlInput = document.querySelector("#download-url");
  const errorBox = document.querySelector("#analysis-error");
  const loading = document.querySelector("#analysis-loading");
  const result = document.querySelector("#analysis-result");
  const title = document.querySelector("#analysis-title");
  const mode = document.querySelector("#analysis-mode");
  const count = document.querySelector("#analysis-count");
  const list = document.querySelector("#analysis-list");
  const toast = document.querySelector("#admin-toast");
  let analysisToken = "";

  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.setTimeout(() => toast.classList.remove("is-visible"), 3000);
  };

  const resetModal = () => {
    analysisToken = "";
    if (urlInput) urlInput.value = "";
    if (errorBox) errorBox.textContent = "";
    if (loading) loading.hidden = true;
    if (result) result.hidden = true;
    if (list) list.replaceChildren();
    if (analyzeButton) {
      analyzeButton.hidden = false;
      analyzeButton.disabled = false;
    }
    if (confirmButton) confirmButton.hidden = true;
  };

  const closeModal = () => {
    resetModal();
    modal?.close();
  };

  openButton?.addEventListener("click", () => {
    resetModal();
    modal?.showModal();
    urlInput?.focus();
  });
  closeButton?.addEventListener("click", closeModal);
  cancelButton?.addEventListener("click", closeModal);
  modal?.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeModal();
  });

  urlInput?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      analyzeButton?.click();
    }
  });

  analyzeButton?.addEventListener("click", async () => {
    const url = urlInput?.value.trim() || "";
    errorBox.textContent = "";
    result.hidden = true;
    if (!url) {
      errorBox.textContent = "请输入下载 URL";
      return;
    }
    loading.hidden = false;
    analyzeButton.disabled = true;
    try {
      const response = await fetch("/api/admin/downloads/analyze", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({url}),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "分析失败");
      analysisToken = body.analysis_token;
      title.textContent = body.title;
      mode.textContent = body.download_mode === "single" ? "单页视频" : "播放清单";
      count.textContent = `${body.items.length} 集`;
      list.replaceChildren();
      body.items.forEach((item) => {
        const row = document.createElement("li");
        const index = document.createElement("span");
        index.className = "analysis-index";
        index.textContent = String(item.index).padStart(2, "0");
        const label = document.createElement("span");
        label.textContent = item.title;
        row.append(index, label);
        list.append(row);
      });
      result.hidden = false;
      analyzeButton.hidden = true;
      confirmButton.hidden = false;
    } catch (error) {
      errorBox.textContent = error.message || "分析失败";
    } finally {
      loading.hidden = true;
      analyzeButton.disabled = false;
    }
  });

  confirmButton?.addEventListener("click", async () => {
    if (!analysisToken) return;
    confirmButton.disabled = true;
    try {
      const response = await fetch("/api/admin/downloads", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({analysis_token: analysisToken}),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "创建任务失败");
      modal.close();
      window.location.reload();
    } catch (error) {
      errorBox.textContent = error.message || "创建任务失败";
      confirmButton.disabled = false;
    }
  });

  document.querySelectorAll(".cancel-task").forEach((button) => {
    button.addEventListener("click", async () => {
      const taskId = button.dataset.taskId;
      button.disabled = true;
      try {
        const response = await fetch(`/api/admin/downloads/${taskId}/cancel`, {
          method: "POST",
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.detail || "取消失败");
        window.location.reload();
      } catch (error) {
        button.disabled = false;
        showToast(error.message || "取消任务失败");
      }
    });
  });

  document.querySelectorAll(".admin-page-size").forEach((select) => {
    select.addEventListener("change", () => select.form?.submit());
  });

  document.querySelectorAll(".series-access-level").forEach((select) => {
    select.dataset.previous = select.value;
    select.addEventListener("change", async () => {
      const previous = select.dataset.previous;
      select.disabled = true;
      try {
        const response = await fetch(
          `/api/admin/series/${select.dataset.seriesId}/access-level`,
          {
            method: "PATCH",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({access_level: Number(select.value)}),
          },
        );
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.detail || "修改访问级别失败");
        select.dataset.previous = select.value;
        showToast("访问级别已更新");
      } catch (error) {
        select.value = previous;
        showToast(error.message || "修改访问级别失败");
      } finally {
        select.disabled = false;
      }
    });
  });
})();

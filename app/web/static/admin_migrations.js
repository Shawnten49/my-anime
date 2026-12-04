(() => {
  const toast = document.querySelector("#admin-toast");
  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.setTimeout(() => toast.classList.remove("is-visible"), 3200);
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

  document.querySelectorAll(".retry-migration").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/admin/migrations/${button.dataset.migrationId}/retry`,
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

  document.querySelectorAll(".cancel-migration").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/admin/migrations/${button.dataset.migrationId}/cancel`,
          {method: "POST"},
        );
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.detail || "取消失败");
        window.location.reload();
      } catch (error) {
        button.disabled = false;
        showToast(error.message || "取消失败");
      }
    });
  });

  document.querySelectorAll(".cleanup-migration").forEach((button) => {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/admin/migrations/${button.dataset.migrationId}/cleanup`,
          {method: "POST"},
        );
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.detail || "清理失败");
        window.location.reload();
      } catch (error) {
        button.disabled = false;
        showToast(error.message || "清理失败");
      }
    });
  });

  if (document.querySelector(
    'tr[data-status="queued"], tr[data-status="running"]'
  )) {
    window.setTimeout(() => window.location.reload(), 2500);
  }

  const volumeSelect = document.querySelector("#migration-volume");
  const directoryInput = document.querySelector("#migration-directory");
  const chooseDirectoryButton = document.querySelector("#choose-migration-directory");
  const directoryModal = document.querySelector("#directory-modal");
  const directoryPath = document.querySelector("#directory-current-path");
  const directoryList = document.querySelector("#directory-list");
  const directoryParent = document.querySelector("#directory-parent");
  const closeDirectoryButton = document.querySelector("#close-directory-modal");
  const cancelDirectoryButton = document.querySelector("#cancel-directory-modal");
  const selectCurrentButton = document.querySelector("#select-current-directory");
  const newDirectoryName = document.querySelector("#new-directory-name");
  const createDirectoryButton = document.querySelector("#create-directory");
  let selectedDirectory = volumeSelect?.value || "";
  let currentDirectory = selectedDirectory;
  let currentParent = "";

  const updateDirectoryDisplay = () => {
    if (directoryInput && selectedDirectory) {
      directoryInput.value = selectedDirectory;
    }
  };

  const renderDirectory = (data) => {
    currentDirectory = data.current;
    currentParent = data.parent;
    if (directoryPath) directoryPath.textContent = data.current;
    if (directoryParent) directoryParent.disabled = !data.parent;
    if (directoryList) {
      directoryList.replaceChildren();
      data.directories.forEach((directory) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "directory-item";
        button.disabled = !directory.writable;
        const icon = document.createElement("span");
        icon.textContent = "▸";
        const label = document.createElement("span");
        label.textContent = directory.name;
        button.append(icon, label);
        button.addEventListener("click", () => loadDirectory(directory.path));
        directoryList.append(button);
      });
      if (!data.directories.length) {
        const empty = document.createElement("p");
        empty.className = "directory-empty";
        empty.textContent = "当前目录没有子文件夹";
        directoryList.append(empty);
      }
    }
  };

  const loadDirectory = async (path) => {
    if (!path) return;
    try {
      const response = await fetch(
        `/api/admin/migrations/directories?path=${encodeURIComponent(path)}`,
        {cache: "no-store"},
      );
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "无法读取目录");
      renderDirectory(body);
    } catch (error) {
      showToast(error.message || "无法读取目录");
    }
  };

  chooseDirectoryButton?.addEventListener("click", () => {
    const start = selectedDirectory || volumeSelect?.value || "";
    if (!start) {
      showToast("请先选择移动硬盘");
      return;
    }
    currentDirectory = start;
    directoryModal?.showModal();
    loadDirectory(start);
  });
  closeDirectoryButton?.addEventListener("click", () => directoryModal?.close());
  cancelDirectoryButton?.addEventListener("click", () => directoryModal?.close());
  directoryModal?.addEventListener("cancel", (event) => {
    event.preventDefault();
    directoryModal.close();
  });
  directoryParent?.addEventListener("click", () => {
    if (currentParent) loadDirectory(currentParent);
  });
  selectCurrentButton?.addEventListener("click", () => {
    selectedDirectory = currentDirectory;
    updateDirectoryDisplay();
    directoryModal?.close();
  });
  createDirectoryButton?.addEventListener("click", async () => {
    const name = newDirectoryName?.value.trim() || "";
    if (!name) {
      showToast("请输入文件夹名称");
      return;
    }
    createDirectoryButton.disabled = true;
    try {
      const response = await fetch("/api/admin/migrations/directories", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({parent: currentDirectory, name}),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "新建文件夹失败");
      if (newDirectoryName) newDirectoryName.value = "";
      selectedDirectory = body.path;
      updateDirectoryDisplay();
      loadDirectory(body.path);
    } catch (error) {
      showToast(error.message || "新建文件夹失败");
    } finally {
      createDirectoryButton.disabled = false;
    }
  });
  volumeSelect?.addEventListener("change", () => {
    selectedDirectory = volumeSelect.value;
    updateDirectoryDisplay();
  });
  if (volumeSelect?.value) {
    selectedDirectory = volumeSelect.value;
    updateDirectoryDisplay();
  }

  const checkboxes = Array.from(
    document.querySelectorAll(".migration-series-checkbox")
  );
  if (!checkboxes.length) return;

  const storageKey = "anime-migration-selected-series";
  const selected = new Set(
    JSON.parse(window.sessionStorage.getItem(storageKey) || "[]").map(Number)
  );
  const selectPage = document.querySelector("#select-migration-page");
  const startButton = document.querySelector("#start-migration");
  const clearButton = document.querySelector("#clear-migration-selection");
  const confirmModal = document.querySelector("#migration-confirm-modal");
  const confirmDestination = document.querySelector("#confirm-migration-destination");
  const confirmSeries = document.querySelector("#confirm-migration-series");
  const confirmFiles = document.querySelector("#confirm-migration-files");
  const confirmSize = document.querySelector("#confirm-migration-size");
  const closeConfirmButton = document.querySelector("#close-migration-confirm");
  const cancelConfirmButton = document.querySelector("#cancel-migration-confirm");
  const createMigrationButton = document.querySelector("#confirm-create-migration");
  let pendingMigrationPayload = null;

  const closeConfirmModal = () => {
    pendingMigrationPayload = null;
    confirmModal?.close();
    if (startButton) {
      startButton.disabled = selected.size === 0;
      startButton.textContent = "确定迁移";
    }
  };

  closeConfirmButton?.addEventListener("click", closeConfirmModal);
  cancelConfirmButton?.addEventListener("click", closeConfirmModal);
  confirmModal?.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeConfirmModal();
  });

  const updateSummary = () => {
    let episodes = 0;
    let size = 0;
    document.querySelectorAll(".migration-series-checkbox").forEach((checkbox) => {
      if (!selected.has(Number(checkbox.value))) return;
      episodes += Number(checkbox.dataset.episodes || 0);
      size += Number(checkbox.dataset.size || 0);
    });
    const seriesCount = document.querySelector("#migration-selected-series");
    const episodeCount = document.querySelector("#migration-selected-episodes");
    const totalSize = document.querySelector("#migration-selected-size");
    if (seriesCount) seriesCount.textContent = String(selected.size);
    if (episodeCount) episodeCount.textContent = String(episodes);
    if (totalSize) totalSize.textContent = formatBytes(size);
    if (startButton) startButton.disabled = selected.size === 0;
    if (selectPage) {
      selectPage.checked = checkboxes.length > 0 && checkboxes.every(
        (checkbox) => selected.has(Number(checkbox.value))
      );
    }
    window.sessionStorage.setItem(storageKey, JSON.stringify([...selected]));
  };

  checkboxes.forEach((checkbox) => {
    const id = Number(checkbox.value);
    checkbox.checked = selected.has(id);
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) selected.add(id);
      else selected.delete(id);
      updateSummary();
    });
  });

  selectPage?.addEventListener("change", () => {
    checkboxes.forEach((checkbox) => {
      const id = Number(checkbox.value);
      checkbox.checked = selectPage.checked;
      if (selectPage.checked) selected.add(id);
      else selected.delete(id);
    });
    updateSummary();
  });

  clearButton?.addEventListener("click", () => {
    selected.clear();
    checkboxes.forEach((checkbox) => {
      checkbox.checked = false;
    });
    updateSummary();
  });

  startButton?.addEventListener("click", async () => {
    const destinationBase = selectedDirectory || volumeSelect?.value || "";
    if (!destinationBase) {
      showToast("请选择移动硬盘上的目标目录");
      return;
    }
    const payload = {
      series_ids: [...selected],
      destination_base: destinationBase,
      verify_sha256: Boolean(document.querySelector("#migration-verify-sha256")?.checked),
    };
    startButton.disabled = true;
    startButton.textContent = "正在检查…";
    try {
      const preflightResponse = await fetch("/api/admin/migrations/preflight", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      const preflight = await preflightResponse.json().catch(() => ({}));
      if (!preflightResponse.ok) throw new Error(preflight.detail || "迁移检查失败");
      pendingMigrationPayload = payload;
      if (confirmDestination) confirmDestination.textContent = destinationBase;
      if (confirmSeries) confirmSeries.textContent = `${preflight.series_count} 个`;
      if (confirmFiles) confirmFiles.textContent = `${preflight.episode_count} 个`;
      if (confirmSize) confirmSize.textContent = formatBytes(preflight.total_bytes);
      confirmModal?.showModal();
    } catch (error) {
      showToast(error.message || "迁移检查失败");
    } finally {
      startButton.disabled = selected.size === 0;
      startButton.textContent = "确定迁移";
    }
  });

  createMigrationButton?.addEventListener("click", async () => {
    if (!pendingMigrationPayload) {
      showToast("迁移分析结果已失效，请重新检查");
      closeConfirmModal();
      return;
    }
    createMigrationButton.disabled = true;
    createMigrationButton.textContent = "正在创建…";
    try {
      const createResponse = await fetch("/api/admin/migrations", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(pendingMigrationPayload),
      });
      const result = await createResponse.json().catch(() => ({}));
      if (!createResponse.ok) throw new Error(result.detail || "创建迁移任务失败");
      window.sessionStorage.removeItem(storageKey);
      window.location.href = "/admin/migrations";
    } catch (error) {
      showToast(error.message || "创建迁移任务失败");
    } finally {
      createMigrationButton.disabled = false;
      createMigrationButton.textContent = "确认迁移";
    }
  });

  document.querySelectorAll(".admin-page-size").forEach((select) => {
    select.addEventListener("change", () => select.form?.submit());
  });

  updateSummary();
})();

(() => {
  const toast = document.querySelector("#toast");

  document.querySelectorAll(".series-cover img").forEach((image) => {
    image.addEventListener("error", () => image.classList.add("is-broken"), { once: true });
  });

  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => {
      toast.classList.remove("is-visible");
    }, 3200);
  };

  const refreshButton = document.querySelector("#refresh-library");
  if (refreshButton) {
    refreshButton.addEventListener("click", async () => {
      refreshButton.disabled = true;
      const previousText = refreshButton.textContent;
      refreshButton.textContent = "正在扫描…";
      try {
        const response = await fetch("/api/library/refresh", { method: "POST" });
        if (!response.ok) {
          const body = await response.json().catch(() => ({}));
          throw new Error(body.detail || "扫描失败");
        }
        window.location.reload();
      } catch (error) {
        refreshButton.disabled = false;
        refreshButton.textContent = previousText;
        showToast(error.message || "媒体库扫描失败");
      }
    });
  }

  const pageSizeSelect = document.querySelector("#page-size-select");
  if (pageSizeSelect) {
    pageSizeSelect.addEventListener("change", () => {
      pageSizeSelect.form?.submit();
    });
  }

  document.querySelectorAll(".logout-button").forEach((button) => {
    button.addEventListener("click", async () => {
      await fetch("/api/auth/logout", {method: "POST"});
      window.location.href = "/";
    });
  });
})();

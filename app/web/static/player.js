(() => {
  const player = document.querySelector("#video-player");
  if (!player) return;

  const episodeButtons = [...document.querySelectorAll(".episode-button")];
  const title = document.querySelector("#current-episode-title");
  const previousLink = document.querySelector("#previous-episode");
  const nextLink = document.querySelector("#next-episode");
  const toast = document.querySelector("#toast");
  const seriesId = player.dataset.seriesId;
  const favoriteButton = document.querySelector("#favorite-toggle");
  const favoriteLabel = document.querySelector("#favorite-label");
  const preparing = document.querySelector("#video-preparing");
  const preparingProgress = document.querySelector("#video-preparing-progress");
  const useCurrentCover = document.querySelector("#use-current-cover");
  let preparationSequence = 0;

  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => {
      toast.classList.remove("is-visible");
    }, 3600);
  };

  const setFavoriteState = (isFavorite) => {
    if (!favoriteButton) return;
    favoriteButton.dataset.favorite = String(isFavorite);
    favoriteButton.setAttribute("aria-pressed", String(isFavorite));
    favoriteButton.classList.toggle("is-active", isFavorite);
    const symbol = favoriteButton.querySelector(".favorite-symbol");
    if (symbol) symbol.textContent = isFavorite ? "★" : "☆";
    if (favoriteLabel) favoriteLabel.textContent = isFavorite ? "已收藏" : "添加收藏";
  };

  const updateAdjacentLinks = (index) => {
    const previous = episodeButtons[index - 1];
    const next = episodeButtons[index + 1];
    [
      [previousLink, previous],
      [nextLink, next],
    ].forEach(([link, episode]) => {
      if (!link) return;
      if (!episode) {
        link.classList.add("is-disabled");
        link.setAttribute("aria-disabled", "true");
        link.removeAttribute("href");
        return;
      }
      link.classList.remove("is-disabled");
      link.removeAttribute("aria-disabled");
      const target = new URL(`/series/${seriesId}`, window.location.origin);
      target.searchParams.set(
        "episode",
        episode.dataset.routeEpisodeId || episode.dataset.episodeId,
      );
      const returnTo = new URLSearchParams(window.location.search).get("return_to");
      if (returnTo) target.searchParams.set("return_to", returnTo);
      link.href = `${target.pathname}${target.search}`;
    });
  };

  const setPreparing = (visible, message = "") => {
    if (preparing) preparing.hidden = !visible;
    if (preparingProgress) {
      preparingProgress.textContent = message
        || "首次播放旧格式视频需要转换，请稍候。";
    }
  };

  const waitForCompatibleVideo = async (
    button,
    shouldPlay,
    sequence,
  ) => {
    const statusUrl = button.dataset.episodeStatusUrl;
    const prepareUrl = button.dataset.episodePrepareUrl;
    const mediaUrl = button.dataset.episodeSrc;
    setPreparing(true);
    try {
      await fetch(prepareUrl, { method: "POST" });
      while (sequence === preparationSequence) {
        const response = await fetch(statusUrl, { cache: "no-store" });
        const status = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(status.detail || "无法查询视频准备状态");
        }
        if (status.state === "ready") {
          button.dataset.playbackState = "ready";
          if (status.source) button.dataset.episodeSrc = status.source;
          if (status.episode_id) {
            button.dataset.episodeId = status.episode_id;
            player.dataset.episodeId = status.episode_id;
            button.dataset.episodeStatusUrl = `/api/media/${status.episode_id}/status`;
            button.dataset.episodePrepareUrl = `/api/media/${status.episode_id}/prepare`;
          }
          setPreparing(false);
          player.src = status.source || mediaUrl;
          player.load();
          if (shouldPlay) player.play().catch(() => {});
          return;
        }
        if (status.state === "failed") {
          throw new Error(status.error || "视频转换失败");
        }
        const progress = Number(status.progress || 0);
        setPreparing(
          true,
          progress > 0
            ? `正在转换为浏览器兼容格式 ${progress}%`
            : "正在转换为浏览器兼容格式…",
        );
        await new Promise((resolve) => window.setTimeout(resolve, 1500));
      }
    } catch (error) {
      if (sequence === preparationSequence) {
        setPreparing(false);
        showToast(error.message || "视频准备失败");
      }
    }
  };

  const selectEpisode = (button, shouldPlay = true) => {
    const index = Number(button.dataset.episodeIndex);
    preparationSequence += 1;
    const sequence = preparationSequence;
    if (title) title.textContent = button.dataset.episodeTitle;
    player.dataset.episodeId = button.dataset.episodeId;
    episodeButtons.forEach((item) => item.classList.toggle("is-active", item === button));
    updateAdjacentLinks(index);
    const routeEpisodeId = button.dataset.routeEpisodeId || button.dataset.episodeId;
    const parameters = new URLSearchParams({ episode: routeEpisodeId });
    if (useCurrentCover) parameters.set("cover", "select");
    const returnTo = new URLSearchParams(window.location.search).get("return_to");
    if (returnTo) parameters.set("return_to", returnTo);
    const url = `/series/${seriesId}?${parameters.toString()}`;
    window.history.replaceState({ episodeId: routeEpisodeId }, "", url);
    const playbackState = button.dataset.playbackState;
    if (playbackState === "native" || playbackState === "ready") {
      setPreparing(false);
      player.src = button.dataset.episodeSrc;
      player.load();
      if (shouldPlay) {
        player.play().catch(() => {});
      }
    } else {
      player.removeAttribute("src");
      player.load();
      waitForCompatibleVideo(button, shouldPlay, sequence);
    }
  };

  episodeButtons.forEach((button) => {
    button.addEventListener("click", (event) => {
      if (
        event.defaultPrevented
        || event.button !== 0
        || event.metaKey
        || event.ctrlKey
        || event.shiftKey
      ) {
        return;
      }
      event.preventDefault();
      selectEpisode(button);
    });
  });

  [previousLink, nextLink].forEach((link) => {
    if (!link) return;
    link.addEventListener("click", (event) => {
      if (link.getAttribute("aria-disabled") === "true") {
        event.preventDefault();
        return;
      }
      const id = new URL(link.href, window.location.href).searchParams.get("episode");
      const button = episodeButtons.find(
        (item) => (item.dataset.routeEpisodeId || item.dataset.episodeId) === id,
      );
      if (!button) return;
      event.preventDefault();
      selectEpisode(button);
    });
  });

  document.querySelectorAll("[data-seek]").forEach((button) => {
    button.addEventListener("click", () => {
      const delta = Number(button.dataset.seek);
      const duration = Number.isFinite(player.duration) ? player.duration : 0;
      player.currentTime = Math.max(0, Math.min(player.currentTime + delta, duration));
    });
  });

  document.addEventListener("keydown", (event) => {
    const target = event.target;
    if (
      target instanceof HTMLInputElement
      || target instanceof HTMLTextAreaElement
      || target instanceof HTMLSelectElement
    ) {
      return;
    }
    if (event.code === "Space") {
      event.preventDefault();
      if (player.paused) player.play().catch(() => {});
      else player.pause();
    } else if (event.key === "ArrowLeft") {
      player.currentTime = Math.max(0, player.currentTime - 5);
    } else if (event.key === "ArrowRight") {
      const duration = Number.isFinite(player.duration) ? player.duration : player.currentTime + 5;
      player.currentTime = Math.min(duration, player.currentTime + 5);
    } else if (event.key.toLowerCase() === "f") {
      if (document.fullscreenElement) document.exitFullscreen();
      else player.requestFullscreen?.();
    }
  });

  if (favoriteButton) {
    favoriteButton.addEventListener("click", async () => {
      const wasFavorite = favoriteButton.dataset.favorite === "true";
      const nextState = !wasFavorite;
      favoriteButton.disabled = true;
      try {
        const response = await fetch(
          `/api/favorites/${encodeURIComponent(seriesId)}`,
          {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ favorite: nextState }),
          },
        );
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(payload.detail || "收藏操作失败");
        }
        setFavoriteState(payload.favorite);
        showToast(payload.favorite ? "已添加到我的收藏" : "已取消收藏");
      } catch (error) {
        setFavoriteState(wasFavorite);
        showToast(error.message || "收藏操作失败");
      } finally {
        favoriteButton.disabled = false;
      }
    });
  }

  if (useCurrentCover) {
    useCurrentCover.addEventListener("click", async () => {
      if (!Number.isFinite(player.currentTime)) {
        showToast("当前视频尚未准备完成");
        return;
      }
      useCurrentCover.disabled = true;
      const originalText = useCurrentCover.textContent;
      useCurrentCover.textContent = "正在生成封面…";
      try {
        const response = await fetch(useCurrentCover.dataset.coverApiUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            episode_id: player.dataset.episodeId,
            timestamp: player.currentTime,
          }),
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(payload.detail || "封面生成失败");
        }
        showToast("封面已更新");
        window.setTimeout(() => {
          window.location.href = useCurrentCover.dataset.returnUrl || "/";
        }, 700);
      } catch (error) {
        showToast(error.message || "封面生成失败");
        useCurrentCover.disabled = false;
        useCurrentCover.textContent = originalText;
      }
    });
  }

  const currentEpisodeId = player.dataset.episodeId;
  const currentEpisodeButton = episodeButtons.find(
    (button) => button.dataset.episodeId === currentEpisodeId,
  );
  if (
    player.dataset.playbackState !== "native"
    && player.dataset.playbackState !== "ready"
    && currentEpisodeButton
  ) {
    preparationSequence += 1;
    waitForCompatibleVideo(
      currentEpisodeButton,
      false,
      preparationSequence,
    );
  }

  player.addEventListener("error", () => {
    showToast("视频加载失败。请检查文件格式是否受浏览器支持。");
  });
})();

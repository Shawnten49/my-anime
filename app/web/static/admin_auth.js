(() => {
  document.querySelectorAll(".logout-button").forEach((button) => {
    button.addEventListener("click", async () => {
      await fetch("/api/auth/logout", {method: "POST"});
      window.location.href = "/";
    });
  });
})();

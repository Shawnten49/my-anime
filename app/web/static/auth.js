(() => {
  const loginForm = document.querySelector("#login-form");
  loginForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = document.querySelector("#login-error");
    error.textContent = "";
    const button = loginForm.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          username: document.querySelector("#login-username").value,
          password: document.querySelector("#login-password").value,
          next: document.querySelector("#login-next").value,
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "登录失败");
      window.location.href = body.next || "/";
    } catch (err) {
      error.textContent = err.message || "登录失败";
    } finally {
      button.disabled = false;
    }
  });

  const passwordForm = document.querySelector("#password-form");
  passwordForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = document.querySelector("#password-error");
    error.textContent = "";
    const newPassword = document.querySelector("#new-password").value;
    const confirmPassword = document.querySelector("#confirm-password").value;
    if (newPassword !== confirmPassword) {
      error.textContent = "两次输入的新密码不一致";
      return;
    }
    try {
      const response = await fetch("/api/auth/password", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          current_password: document.querySelector("#current-password").value,
          new_password: newPassword,
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "修改密码失败");
      window.location.href = "/";
    } catch (err) {
      error.textContent = err.message || "修改密码失败";
    }
  });
})();

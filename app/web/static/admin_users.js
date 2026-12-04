(() => {
  const toast = document.querySelector("#admin-toast");
  const showToast = (message) => {
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-visible");
    window.setTimeout(() => toast.classList.remove("is-visible"), 3200);
  };

  const formModal = document.querySelector("#user-form-modal");
  const resetModal = document.querySelector("#reset-password-modal");
  const deleteModal = document.querySelector("#delete-user-modal");
  const formTitle = document.querySelector("#user-form-title");
  const userId = document.querySelector("#user-form-id");
  const username = document.querySelector("#user-username");
  const password = document.querySelector("#user-password");
  const passwordField = document.querySelector("#user-password-field");
  const role = document.querySelector("#user-role");
  const active = document.querySelector("#user-active");
  const mustChange = document.querySelector("#user-must-change");
  const formError = document.querySelector("#user-form-error");
  let editingId = null;

  const resetForm = () => {
    editingId = null;
    if (userId) userId.value = "";
    if (username) username.value = "";
    if (password) password.value = "";
    if (role) role.value = "user";
    if (active) active.checked = true;
    if (mustChange) mustChange.checked = true;
    if (formError) formError.textContent = "";
  };

  document.querySelector("#create-user-button")?.addEventListener("click", () => {
    resetForm();
    if (formTitle) formTitle.textContent = "新增用户";
    if (passwordField) passwordField.hidden = false;
    formModal?.showModal();
    username?.focus();
  });

  document.querySelectorAll(".edit-user").forEach((button) => {
    button.addEventListener("click", () => {
      resetForm();
      editingId = Number(button.dataset.id);
      if (userId) userId.value = String(editingId);
      if (username) username.value = button.dataset.username || "";
      if (role) role.value = button.dataset.role || "user";
      if (active) active.checked = button.dataset.active === "1";
      if (mustChange) mustChange.checked = button.dataset.mustChange === "1";
      if (formTitle) formTitle.textContent = "编辑用户";
      if (passwordField) passwordField.hidden = true;
      formModal?.showModal();
    });
  });

  const closeForm = () => formModal?.close();
  document.querySelector("#close-user-form")?.addEventListener("click", closeForm);
  document.querySelector("#cancel-user-form")?.addEventListener("click", closeForm);
  document.querySelector("#save-user")?.addEventListener("click", async () => {
    const button = document.querySelector("#save-user");
    const payload = {
      username: username?.value.trim() || "",
      role: role?.value || "user",
      active: Boolean(active?.checked),
      must_change_password: Boolean(mustChange?.checked),
    };
    if (!editingId) payload.password = password?.value || "";
    button.disabled = true;
    try {
      const response = await fetch(
        editingId ? `/api/admin/users/${editingId}` : "/api/admin/users",
        {
          method: editingId ? "PATCH" : "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(payload),
        },
      );
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "保存失败");
      window.location.reload();
    } catch (error) {
      if (formError) formError.textContent = error.message || "保存失败";
    } finally {
      button.disabled = false;
    }
  });

  document.querySelectorAll(".reset-user-password").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelector("#reset-user-id").value = button.dataset.id;
      document.querySelector("#reset-username").textContent = button.dataset.username;
      document.querySelector("#reset-password-value").value = "";
      document.querySelector("#reset-password-confirm").value = "";
      document.querySelector("#reset-password-error").textContent = "";
      resetModal?.showModal();
    });
  });
  const closeReset = () => resetModal?.close();
  document.querySelector("#close-reset-password")?.addEventListener("click", closeReset);
  document.querySelector("#cancel-reset-password")?.addEventListener("click", closeReset);
  document.querySelector("#save-reset-password")?.addEventListener("click", async () => {
    const error = document.querySelector("#reset-password-error");
    const value = document.querySelector("#reset-password-value").value;
    const confirmation = document.querySelector("#reset-password-confirm").value;
    if (value !== confirmation) {
      error.textContent = "两次输入的密码不一致";
      return;
    }
    const button = document.querySelector("#save-reset-password");
    button.disabled = true;
    try {
      const id = document.querySelector("#reset-user-id").value;
      const response = await fetch(`/api/admin/users/${id}/reset-password`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          password: value,
          must_change_password: document.querySelector("#reset-must-change").checked,
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "重置密码失败");
      window.location.reload();
    } catch (err) {
      error.textContent = err.message || "重置密码失败";
    } finally {
      button.disabled = false;
    }
  });

  let deletingId = null;
  document.querySelectorAll(".delete-user").forEach((button) => {
    button.addEventListener("click", () => {
      deletingId = Number(button.dataset.id);
      document.querySelector("#delete-username").textContent = button.dataset.username;
      deleteModal?.showModal();
    });
  });
  const closeDelete = () => deleteModal?.close();
  document.querySelector("#close-delete-user")?.addEventListener("click", closeDelete);
  document.querySelector("#cancel-delete-user")?.addEventListener("click", closeDelete);
  document.querySelector("#confirm-delete-user")?.addEventListener("click", async () => {
    if (!deletingId) return;
    const button = document.querySelector("#confirm-delete-user");
    button.disabled = true;
    try {
      const response = await fetch(`/api/admin/users/${deletingId}`, {
        method: "DELETE",
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || "删除失败");
      window.location.reload();
    } catch (error) {
      button.disabled = false;
      showToast(error.message || "删除失败");
    }
  });
})();

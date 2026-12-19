(() => {
  "use strict";

  document.querySelectorAll("[data-open-form]").forEach((button) => {
    button.addEventListener("click", () => {
      const form = document.getElementById(button.dataset.openForm);
      if (!form) return;
      form.classList.remove("hidden");
      form.querySelector("input:not([type=hidden]), select")?.focus();
    });
  });

  document.querySelectorAll(".cancel-form").forEach((button) => {
    button.addEventListener("click", () => {
      const form = button.closest("form");
      form.reset();
      form.classList.add("hidden");
    });
  });

  document.querySelectorAll("[data-auto-submit]").forEach((select) => {
    select.addEventListener("change", () => select.form.submit());
  });

  document.querySelectorAll(".navigation a").forEach((link) => {
    link.addEventListener("click", () => {
      document.querySelectorAll(".navigation a").forEach((item) => item.classList.remove("active"));
      link.classList.add("active");
    });
  });

  document.querySelectorAll("[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) {
        event.preventDefault();
      }
    });
  });

  document.querySelectorAll('input[type="password"]').forEach((input) => {
    if (input.nextElementSibling?.matches("[data-password-toggle]")) return;
    input.parentElement?.classList.add("password-input-wrap");
    const showLabel = document.body.dataset.showPassword || "Show";
    const hideLabel = document.body.dataset.hidePassword || "Hide";
    const showPasswordLabel = document.body.dataset.showPasswordLabel || `${showLabel} password`;
    const hidePasswordLabel = document.body.dataset.hidePasswordLabel || `${hideLabel} password`;

    const button = document.createElement("button");
    button.type = "button";
    button.className = "password-toggle";
    button.dataset.passwordToggle = "";
    button.textContent = showLabel;
    button.setAttribute("aria-label", showPasswordLabel);
    button.setAttribute("aria-pressed", "false");
    input.insertAdjacentElement("afterend", button);

    button.addEventListener("click", () => {
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? hideLabel : showLabel;
      button.setAttribute("aria-label", show ? hidePasswordLabel : showPasswordLabel);
      button.setAttribute("aria-pressed", show ? "true" : "false");
      input.focus();
    });
  });

  const menuButton = document.querySelector("[data-mobile-menu]");
  const mobileNav = document.querySelector("#mobile-navigation");
  const closeButton = document.querySelector("[data-mobile-menu-close]");
  if (menuButton && mobileNav) {
    menuButton.addEventListener("click", () => {
      mobileNav.classList.add("open");
      mobileNav.setAttribute("aria-hidden", "false");
      closeButton?.focus();
    });
    closeButton?.addEventListener("click", () => {
      mobileNav.classList.remove("open");
      mobileNav.setAttribute("aria-hidden", "true");
      menuButton.focus();
    });
    mobileNav.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => mobileNav.classList.remove("open"));
    });
  }
})();

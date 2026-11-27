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
})();

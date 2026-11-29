(() => {
  const key = "job-finder-theme";
  let theme = "dark";
  try {
    const saved = localStorage.getItem(key);
    if (saved === "light" || saved === "dark") theme = saved;
  } catch (_) { /* The theme still works when browser storage is unavailable. */ }
  document.documentElement.dataset.theme = theme;

  document.addEventListener("DOMContentLoaded", () => {
    const button = document.querySelector("#themeToggle");
    if (!button) return;
    const updateLabel = () => {
      const next = theme === "dark" ? "light" : "dark";
      button.textContent = `${next === "light" ? "Light" : "Dark"} mode`;
      button.setAttribute("aria-label", `Switch to ${next} theme`);
    };
    updateLabel();
    button.addEventListener("click", () => {
      theme = theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = theme;
      try { localStorage.setItem(key, theme); } catch (_) { /* Keep this session's choice. */ }
      updateLabel();
    });
  });
})();

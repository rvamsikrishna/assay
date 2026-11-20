// Applies a forced Light or Dark theme before the first paint, so the page never flashes the
// other one. A separate file because the Content-Security-Policy allows no inline scripts.
// Kept in step with src/lib/theme.ts (key "assay.theme").
try {
  var theme = localStorage.getItem("assay.theme");
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
    var icon = document.querySelector('link[rel="icon"]');
    if (icon) icon.href = theme === "light" ? "/assay-mark.svg" : "/assay-mark-dark.svg";
  }
} catch (e) {
  // Storage unavailable: the system theme applies.
}

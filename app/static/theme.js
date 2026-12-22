// Light or dark. Loaded in <head> so the page never flashes the wrong colors.
// Follows the computer's setting until someone picks one with the button; the
// choice is kept in that browser only.
(function () {
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  let chosen = null;
  try { chosen = localStorage.getItem('printbridge-theme'); } catch (e) { /* storage is blocked */ }

  function apply() {
    document.documentElement.dataset.theme = chosen || (system.matches ? 'dark' : 'light');
  }

  window.toggleTheme = function () {
    chosen = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem('printbridge-theme', chosen); } catch (e) { /* storage is blocked */ }
    apply();
  };

  system.addEventListener('change', apply);
  apply();
})();

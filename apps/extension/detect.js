// Runs on every page only to notice an EmbAId widget the site embeds itself, so the
// toolbar icon can show a badge. It reads nothing else and sends nothing off the device.
(() => {
  const found = () =>
    Boolean(document.querySelector("[data-embaid-widget]:not([data-embaid-guest])"));

  function report() {
    if (!found()) return false;
    chrome.runtime.sendMessage({ type: "embaid-site-widget", present: true }).catch(() => undefined);
    return true;
  }

  // Widgets mount after their config loads, so look again for a few seconds.
  if (report()) return;
  const observer = new MutationObserver(() => {
    if (report()) observer.disconnect();
  });
  observer.observe(document.documentElement, { childList: true, subtree: true });
  setTimeout(() => observer.disconnect(), 8000);
})();

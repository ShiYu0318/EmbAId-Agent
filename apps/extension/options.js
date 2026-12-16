import { DEFAULT_PREFERENCES, DEFAULT_SERVER, hostPattern, privateStorage, readSettings, serverOrigin } from "./connection.js";

const ZH = {
  lead: "對任何網站提問，不用登入。",
  color: "主題色",
  theme: "外觀",
  auto: "跟隨系統",
  light: "淺色",
  dark: "深色",
  advanced: "進階設定",
  server: "EmbAId 伺服器",
  save: "儲存",
  serverHint: "問題與頁面文字會送到這台伺服器。請用 HTTPS，或 localhost 的 HTTP。",
  reset: "改回預設伺服器",
  saved: "已儲存。",
  invalidServer: "請輸入 HTTPS 網址，或 localhost 的 HTTP 網址，不含路徑。",
  declined: "沒有取得這台伺服器的存取權限，設定未變更。",
  unavailable: "擴充功能的儲存空間無法使用，請重新載入擴充功能。",
};
const EN = {
  saved: "Saved.",
  invalidServer: "Enter an HTTPS address, or an HTTP localhost address, without a path.",
  declined: "Access to that server was declined. Nothing changed.",
  unavailable: "Extension storage is unavailable. Reload the extension and try again.",
};
const zh = /^zh/i.test(navigator.language);
const t = (key) => (zh ? ZH[key] : EN[key]);

if (zh) {
  document.documentElement.lang = "zh-TW";
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = ZH[node.dataset.i18n];
}

const status = document.querySelector("#status");
const color = document.querySelector("#color");
const colorText = document.querySelector("#color-text");
const serverInput = document.querySelector("#server");
const HEX = /^#[0-9a-f]{6}$/i;

function flash(message) {
  status.textContent = message;
}

try {
  const storage = await privateStorage();
  const { server, preferences } = await readSettings();

  const paint = (value) => document.documentElement.style.setProperty("--accent", value);
  color.value = colorText.value = preferences.themeColor;
  paint(preferences.themeColor);
  document.querySelector(`input[name="theme"][value="${preferences.theme}"]`).checked = true;
  serverInput.value = server;

  async function savePreferences(patch) {
    const { preferences: current } = await readSettings();
    await storage.set({ preferences: { ...DEFAULT_PREFERENCES, ...current, ...patch } });
    flash(t("saved"));
  }

  color.addEventListener("input", () => {
    colorText.value = color.value;
    paint(color.value);
  });
  color.addEventListener("change", () => void savePreferences({ themeColor: color.value }));
  colorText.addEventListener("change", () => {
    if (!HEX.test(colorText.value)) {
      colorText.value = color.value;
      return;
    }
    color.value = colorText.value.toLowerCase();
    paint(color.value);
    void savePreferences({ themeColor: color.value });
  });
  for (const radio of document.querySelectorAll('input[name="theme"]')) {
    radio.addEventListener("change", () => void savePreferences({ theme: radio.value }));
  }

  async function useServer(value) {
    let origin;
    try {
      origin = serverOrigin(value);
    } catch {
      flash(t("invalidServer"));
      return;
    }
    // Stays inside the user's gesture so Chrome can show its permission prompt.
    if (!(await chrome.permissions.request({ origins: [hostPattern(origin)] }))) {
      flash(t("declined"));
      return;
    }
    await storage.set({ server: origin });
    serverInput.value = origin;
    flash(t("saved"));
  }

  document.querySelector("#server-form").addEventListener("submit", (event) => {
    event.preventDefault();
    void useServer(serverInput.value.trim());
  });
  document.querySelector("#reset").addEventListener("click", () => void useServer(DEFAULT_SERVER));
} catch {
  flash(t("unavailable"));
}

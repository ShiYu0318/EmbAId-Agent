// The EmbAId server the extension asks. It is preset; advanced options can change it.
export const DEFAULT_SERVER = "http://localhost:8000";

export const DEFAULT_PREFERENCES = { themeColor: "#0033ff", theme: "auto" };

export function serverOrigin(value) {
  const url = new URL(value);
  const loopback = url.hostname === "localhost" || url.hostname === "127.0.0.1";
  if (
    (url.protocol !== "https:" && !(loopback && url.protocol === "http:")) ||
    url.username || url.password || (url.pathname !== "/" && url.pathname !== "") || url.search || url.hash
  ) {
    throw new Error("Enter an HTTPS server address, or an HTTP localhost address, without a path.");
  }
  return url.origin;
}

export function hostPattern(origin) {
  const { protocol, hostname } = new URL(origin);
  return protocol + "//" + hostname + "/*";
}

export async function privateStorage() {
  const storage = chrome.storage.local;
  await storage.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
  return storage;
}

export async function readSettings() {
  const storage = await privateStorage();
  const { server, preferences } = await storage.get(["server", "preferences"]);
  return {
    server: server || DEFAULT_SERVER,
    preferences: { ...DEFAULT_PREFERENCES, ...preferences },
  };
}

/** A device token for this install and server, minted anonymously on first use. */
export async function deviceToken(server, { renew = false } = {}) {
  const storage = await privateStorage();
  const { tokens = {} } = await storage.get("tokens");
  if (tokens[server] && !renew) return tokens[server];
  const response = await fetch(server + "/v1/guest/device", {
    method: "POST",
    credentials: "omit",
    cache: "no-store",
  });
  if (!response.ok) throw new GuestError(response.status);
  const { token } = await response.json();
  await storage.set({ tokens: { ...tokens, [server]: token } });
  return token;
}

const MESSAGES = {
  401: "This server did not accept the extension's device token. Try again.",
  413: "This page is too large to send.",
  422: "This page or question could not be read.",
  429: "You have reached the question limit for now. Try again later.",
  503: "This server does not answer guest questions right now.",
};

export class GuestError extends Error {
  constructor(status, retryAfter = null) {
    const wait = status === 429 && retryAfter ? ` (about ${Math.ceil(retryAfter / 60)} min)` : "";
    super((MESSAGES[status] ?? "The EmbAId server could not answer. Try again.") + wait);
    this.status = status;
  }
}

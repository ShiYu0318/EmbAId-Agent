/** Only an in-app destination outside the authentication flow can follow sign-in. */
export function safeNext(value: string | null | undefined): string | null {
  if (!value?.startsWith("/") || value.startsWith("//")) return null;
  // Check the path before handing it to Next. URL parsers may normalize control
  // characters, backslashes and dot segments during navigation.
  const path = value.split(/[?#]/, 1)[0];
  if (path.includes("\\") || [...value].some((char) => char.charCodeAt(0) < 32)) return null;
  const url = new URL(value, "https://dashboard.invalid");
  if (url.pathname.startsWith("//") || /^\/(login|oauth)(\/|$)/i.test(url.pathname)) return null;
  return value;
}

/**
 * Where to go after signing in, from the login page's `next` parameter.
 * Only a path inside this app is accepted, so a crafted link cannot bounce the user to another site.
 */
export function safeNext(value: string | null): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\")) return null;
  if (value.startsWith("/login")) return null;
  return value;
}

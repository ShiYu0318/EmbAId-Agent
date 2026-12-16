/** Whether a sidebar link is the current page: the path itself or a page below it, never a
 * sibling that only shares a prefix (/knowledge must not match /knowledge-gaps). */
export function isNavItemActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

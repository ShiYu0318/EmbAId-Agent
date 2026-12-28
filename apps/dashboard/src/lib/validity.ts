/**
 * A document's validity period is picked as whole days in the owner's time zone, both included.
 * The API stores two moments, and the second is the first one no longer covered.
 */
function localDay(moment: Date): string {
  const two = (value: number) => String(value).padStart(2, "0");
  return `${moment.getFullYear()}-${two(moment.getMonth() + 1)}-${two(moment.getDate())}`;
}

export function firstDay(validFrom: string | null | undefined): string {
  return validFrom ? localDay(new Date(validFrom)) : "";
}

export function lastDay(validUntil: string | null | undefined): string {
  return validUntil ? localDay(new Date(new Date(validUntil).getTime() - 1)) : "";
}

export function startOf(day: string): string | null {
  return day ? new Date(`${day}T00:00:00`).toISOString() : null;
}

export function endOf(day: string): string | null {
  if (!day) return null;
  const next = new Date(`${day}T00:00:00`);
  next.setDate(next.getDate() + 1);
  return next.toISOString();
}

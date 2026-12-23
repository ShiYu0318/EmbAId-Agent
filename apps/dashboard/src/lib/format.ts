import type { Locale, TranslateFn } from "@/lib/i18n";

// The API stores UTC; SQLite drops the offset, so treat bare timestamps as UTC.
export function parseTimestamp(value: string): Date {
  const zoned = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) || !value.includes("T");
  return new Date(zoned ? value : `${value}Z`);
}

const pad = (value: number) => String(value).padStart(2, "0");

function validDate(value: string | null): Date | null {
  if (!value) return null;
  const date = parseTimestamp(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

// One unambiguous format in every locale: 2026/12/17, 24-hour clock, local time.
export function formatDate(value: string | null): string {
  const date = validDate(value);
  if (!date) return "—";
  return `${date.getFullYear()}/${pad(date.getMonth() + 1)}/${pad(date.getDate())}`;
}

export function formatDateTime(value: string | null): string {
  const date = validDate(value);
  if (!date) return "—";
  return `${formatDate(value)} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatRelative(value: string | null, locale: Locale, justNow: string): string {
  if (!value) return "—";
  const date = parseTimestamp(value);
  if (Number.isNaN(date.getTime())) return "—";
  const diffMs = date.getTime() - Date.now();
  const absSeconds = Math.abs(diffMs) / 1000;
  if (absSeconds < 45) return justNow;

  const rtf = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ["year", 31536000],
    ["month", 2592000],
    ["week", 604800],
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
  ];
  for (const [unit, seconds] of units) {
    if (absSeconds >= seconds) {
      return rtf.format(Math.round(diffMs / 1000 / seconds), unit);
    }
  }
  return justNow;
}

export function formatNumber(value: number, locale: Locale): string {
  return new Intl.NumberFormat(locale).format(value);
}

export function formatCompact(value: number, locale: Locale): string {
  return new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

export function formatPercent(value: number | null, locale: Locale, fractionDigits = 0): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat(locale, {
    style: "percent",
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(value);
}

export function formatDecimal(value: number | null, digits = 2): string {
  if (value === null || value === undefined) return "—";
  return value.toFixed(digits);
}

/** "p. 4" or "p. 4–5" for a passage of a PDF. */
export function pageLabel(t: TranslateFn, page: number, pageEnd?: number | null): string {
  const range = pageEnd && pageEnd > page ? `${page}–${pageEnd}` : String(page);
  return t("common.page", { page: range });
}

import type { LauncherIcon } from "./types";

const DARK_TEXT = "#1d1c22";
const LIGHT_TEXT = "#ffffff";

/** Relative luminance (WCAG) of a #rgb or #rrggbb colour; null when it cannot be read. */
export function luminance(hex: string): number | null {
  const match = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim());
  if (!match) return null;
  const digits = match[1]!.length === 3 ? [...match[1]!].map((d) => d + d).join("") : match[1]!;
  const channel = (offset: number): number => {
    const value = parseInt(digits.slice(offset, offset + 2), 16) / 255;
    return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(0) + 0.7152 * channel(2) + 0.0722 * channel(4);
}

function contrast(a: number, b: number): number {
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

/** Whichever of near-black or white reads better on the colour. */
export function readableOn(hex: string): string {
  const lum = luminance(hex);
  if (lum === null) return LIGHT_TEXT;
  return contrast(lum, luminance(DARK_TEXT)!) >= contrast(lum, 1) ? DARK_TEXT : LIGHT_TEXT;
}

export function isDark(hex: string): boolean {
  return readableOn(hex) === LIGHT_TEXT;
}

export const LAUNCHER_ICON_PATHS: Record<LauncherIcon, string> = {
  chat: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
  sparkle:
    "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z",
  help: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.5-3 4 M12 17.5h.01",
  bot: "M5 9h14a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-6a2 2 0 0 1 2-2z M12 5v4 M12 4h.01 M9 14h.01 M15 14h.01",
};

export const PANEL_BOUNDS = { minWidth: 320, maxWidth: 720, minHeight: 420, maxHeight: 900 };

export function clampSize(width: number, height: number): { width: number; height: number } {
  return {
    width: Math.round(Math.min(PANEL_BOUNDS.maxWidth, Math.max(PANEL_BOUNDS.minWidth, width))),
    height: Math.round(Math.min(PANEL_BOUNDS.maxHeight, Math.max(PANEL_BOUNDS.minHeight, height))),
  };
}

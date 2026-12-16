import { describe, expect, it } from "vitest";

import {
  formatDate,
  formatDateTime,
  formatDecimal,
  formatNumber,
  formatPercent,
  parseTimestamp,
} from "@/lib/format";

describe("format helpers", () => {
  it("formats an integer", () => {
    expect(formatNumber(1234, "en")).toBe("1,234");
  });

  it("formats a percent", () => {
    expect(formatPercent(0.5, "en")).toBe("50%");
  });

  it("returns a dash for a null percent", () => {
    expect(formatPercent(null, "en")).toBe("—");
  });

  it("formats a decimal with two digits", () => {
    expect(formatDecimal(0.827)).toBe("0.83");
  });
});

describe("parseTimestamp", () => {
  it("reads bare API timestamps as UTC", () => {
    expect(parseTimestamp("2026-11-02T03:40:10").toISOString()).toBe("2026-11-02T03:40:10.000Z");
  });

  it("keeps an explicit offset", () => {
    expect(parseTimestamp("2026-11-02T11:40:10+08:00").toISOString()).toBe("2026-11-02T03:40:10.000Z");
    expect(parseTimestamp("2026-11-02T03:40:10Z").toISOString()).toBe("2026-11-02T03:40:10.000Z");
  });
});

describe("absolute dates", () => {
  const pad = (n: number) => String(n).padStart(2, "0");
  const local = (iso: string) => {
    const d = new Date(iso);
    return {
      date: `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())}`,
      time: `${pad(d.getHours())}:${pad(d.getMinutes())}`,
    };
  };

  it("renders YYYY/MM/DD HH:mm in local time", () => {
    const { date, time } = local("2026-12-16T16:05:00Z");
    expect(formatDateTime("2026-12-16T16:05:00Z")).toBe(`${date} ${time}`);
  });

  it("uses a 24-hour clock just after midnight", () => {
    const midnight = new Date(2026, 11, 17, 0, 5);
    expect(formatDateTime(midnight.toISOString())).toBe("2026/12/17 00:05");
  });

  it("renders a date alone as YYYY/MM/DD", () => {
    expect(formatDate(new Date(2026, 0, 3, 9).toISOString())).toBe("2026/01/03");
  });

  it("shows a dash when there is no time", () => {
    expect(formatDateTime(null)).toBe("—");
    expect(formatDate(null)).toBe("—");
  });
});

import type { TranslateFn } from "@/lib/i18n";

/** Where a conversation came from, in the reader's language. */
export function channelLabel(t: TranslateFn, channel: string): string {
  if (channel === "widget") return t("analytics.channelWidget");
  if (channel === "dashboard") return t("analytics.channelDashboard");
  return t("analytics.channelApi");
}

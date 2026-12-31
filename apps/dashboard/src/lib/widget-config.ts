import type { WidgetConfig } from "@/lib/api/types";

export const DEFAULT_WIDGET_CONFIG: WidgetConfig = {
  greeting: "",
  suggested_questions: [],
  bot_name: "",
  bot_avatar_url: null,
  persona: "",
  accent_color: "#0033ff",
  theme: "auto",
  position: "bottom-right",
  panel_background: null,
  launcher_kind: "icon",
  launcher_icon: "chat",
  launcher_emoji: "",
  launcher_color: null,
  mascot_url: null,
  mascot_size: 120,
  window_width: 400,
  window_height: 640,
  conversation_memory: "tab",
  contact_form_enabled: false,
  contact_privacy_notice: "",
  contact_privacy_url: null,
};

export function isWidgetCustomized(config: WidgetConfig): boolean {
  return Object.entries(DEFAULT_WIDGET_CONFIG).some(([field, defaultValue]) => {
    const value = config[field as keyof WidgetConfig];
    if (Array.isArray(value)) return value.some((question) => question.trim());
    if (typeof value === "string" && defaultValue === "") return Boolean(value.trim());
    return value !== defaultValue;
  });
}

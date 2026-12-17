"use client";

import { useEffect, useRef } from "react";
import { IconChat } from "@/components/icons";
import { useChatWidget } from "@/components/live-widget";
import { apiBaseUrl } from "@/lib/api/config";
import { useI18n } from "@/lib/i18n";
import { useProjectKey } from "@/lib/project-key";

export const OPEN_DASHBOARD_BOT_EVENT = "embaid:open-dashboard-bot";

// The sidebar runs down the left edge and its account buttons sit in the bottom-left
// corner, so a launcher placed there for the website would cover them here.
export const DASHBOARD_BOT_CONFIG = { position: "bottom-right" } as const;

/**
 * Floating test bot pinned to the dashboard. Once the project is deployed it
 * is the real embeddable widget, talking to the API with the deployed key, so it looks
 * and behaves exactly like it will on the user's site.
 *
 * Until then the launcher stays locked: /v1/chat only accepts X-API-Key, and full keys
 * are visible just once at creation, so the key deployed on /embed is the only one this
 * bot can use.
 */
export function DashboardBot({ projectId }: { projectId: string }) {
  const { t, locale } = useI18n();
  const { key } = useProjectKey(projectId, "embed");

  const openWhenMounted = useRef(false);
  const widget = useChatWidget(
    key ? { apiKey: key, projectId, apiUrl: apiBaseUrl(), persist: false } : null,
    () => document.body,
    // The server keeps no language, and the widget falls back to Chinese: follow the dashboard's.
    { ...DASHBOARD_BOT_CONFIG, locale },
    (instance) => {
      if (openWhenMounted.current) {
        openWhenMounted.current = false;
        instance.openPanel();
      }
    },
  );

  useEffect(() => {
    if (!key) return;
    function open() {
      if (widget.current) widget.current.openPanel();
      else openWhenMounted.current = true;
    }
    window.addEventListener(OPEN_DASHBOARD_BOT_EVENT, open);
    return () => window.removeEventListener(OPEN_DASHBOARD_BOT_EVENT, open);
  }, [key, widget]);

  if (key) return null;
  return (
    <div className="dashboard-bot">
      <button
        type="button"
        className="dashboard-bot__launcher"
        disabled
        aria-label={t("bot.locked")}
        title={t("bot.lockedHint")}
      >
        <IconChat size={22} />
      </button>
    </div>
  );
}

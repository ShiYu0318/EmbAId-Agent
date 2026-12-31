"use client";

import { useEffect, useRef } from "react";
import { ChatWidget } from "@embaid/widget/widget";
import type { EmbedOptions, Transport, WidgetConfig as EmbedConfig } from "@embaid/widget/types";

import type { WidgetConfig } from "@/lib/api/types";
import type { Locale } from "@/lib/i18n";

import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";

/** Map the dashboard's widget settings onto what the embeddable widget reads. */
export function toEmbedConfig(config: WidgetConfig, locale: Locale): Partial<EmbedConfig> {
  return {
    primaryColor: config.accent_color || DEFAULT_WIDGET_CONFIG.accent_color,
    greeting: config.greeting,
    starterQuestions: config.suggested_questions.map((q) => q.trim()).filter(Boolean),
    botName: config.bot_name,
    botAvatarUrl: config.bot_avatar_url,
    theme: config.theme ?? "auto",
    position: config.position ?? "bottom-right",
    locale,
    panelBackground: config.panel_background ?? null,
    launcher: {
      kind: config.launcher_kind ?? "icon",
      icon: config.launcher_icon ?? "chat",
      emoji: config.launcher_emoji ?? "",
      color: config.launcher_color ?? null,
      mascotUrl: config.mascot_url ?? null,
      mascotSize: config.mascot_size ?? DEFAULT_WIDGET_CONFIG.mascot_size,
    },
    windowSize: {
      width: config.window_width ?? DEFAULT_WIDGET_CONFIG.window_width,
      height: config.window_height ?? DEFAULT_WIDGET_CONFIG.window_height,
    },
    conversationMemory: config.conversation_memory ?? "tab",
    contactForm: {
      enabled: config.contact_form_enabled ?? false,
      privacyNotice: config.contact_privacy_notice ?? "",
      privacyUrl: config.contact_privacy_url ?? null,
    },
  };
}

/**
 * Mounts the real embeddable widget (the same code visitors get) and tears it down
 * on unmount. `config` changes are applied in place.
 */
export function useChatWidget(
  options: EmbedOptions | null,
  target: () => HTMLElement | null,
  config?: Partial<EmbedConfig>,
  onMount?: (widget: ChatWidget) => void,
) {
  const widget = useRef<ChatWidget | null>(null);
  const latest = useRef(config);
  const mountCallback = useRef(onMount);
  latest.current = config;
  mountCallback.current = onMount;
  const key = options ? `${options.apiUrl}|${options.apiKey}|${options.mode ?? "floating"}` : "";

  useEffect(() => {
    if (!options) return;
    const host = target();
    if (!host) return;
    let cancelled = false;
    const instance = new ChatWidget({ ...options, config: { ...options.config, ...latest.current } });
    void instance.mount(host).then(() => {
      if (cancelled) instance.destroy();
      else {
        widget.current = instance;
        mountCallback.current?.(instance);
      }
    });
    return () => {
      cancelled = true;
      instance.destroy();
      widget.current = null;
    };
    // options are keyed so a re-render with equal values does not remount
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  const serialized = JSON.stringify(config ?? {});
  useEffect(() => {
    if (config) widget.current?.update(config);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serialized]);
  return widget;
}

/** A canned reply so the studio preview shows thinking, citations, confidence and follow-ups. */
export function previewTransport(sample: {
  answer: string;
  source: string;
  query: string;
  followUps: [string, string];
}): Transport {
  const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
  return async (_message, _id, h) => {
    h.onConversation?.("preview", "");
    h.onStatus?.("understand", {});
    await wait(350);
    h.onStatus?.("search", { query: sample.query });
    await wait(450);
    h.onStatus?.("rerank", { candidates: 12 });
    await wait(400);
    h.onStatus?.("compose", { sources: 1 });
    await wait(350);
    for (const piece of sample.answer.match(/.{1,6}/gsu) ?? []) {
      h.onToken?.(piece);
      await wait(30);
    }
    h.onCitations?.([{ chunkId: "", documentId: "", title: sample.source, url: null, snippet: "" }]);
    h.onDone?.({ answered: true, confidence: 0.86, flagged: false });
    await wait(500);
    h.onFollowUps?.(sample.followUps);
  };
}

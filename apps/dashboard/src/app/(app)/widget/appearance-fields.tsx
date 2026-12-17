"use client";

import { useId, useRef, useState, type ReactNode } from "react";

import { IconTrash, IconUpload } from "@/components/icons";
import { Button, Field, Input } from "@/components/ui";
import type { WidgetConfig } from "@/lib/api/types";
import { errorMessage } from "@/lib/hooks";
import type { TranslateFn } from "@/lib/i18n";

type SetField = <K extends keyof WidgetConfig>(key: K, value: WidgetConfig[K]) => void;
type Upload = (file: File) => Promise<string>;

const HEX = /^#[0-9a-f]{6}$/i;
const ICONS = ["chat", "sparkle", "help", "bot"] as const;
const KINDS = ["icon", "emoji", "mascot"] as const;
// Same paths as the widget's launcher, so the picker shows exactly what visitors get.
const ICON_PATHS: Record<(typeof ICONS)[number], string> = {
  chat: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
  sparkle:
    "M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z",
  help: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M9.1 9a3 3 0 0 1 5.8 1c0 2-3 2.5-3 4 M12 17.5h.01",
  bot: "M5 9h14a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-6a2 2 0 0 1 2-2z M12 5v4 M12 4h.01 M9 14h.01 M15 14h.01",
};

/** A swatch plus hex input. With clearLabel, the colour is optional and can go back to null. */
export function ColorField({
  label,
  value,
  onChange,
  fallback = "#0033ff",
  clearLabel,
  t,
}: {
  label: string;
  value: string | null;
  onChange: (value: string | null) => void;
  fallback?: string;
  clearLabel?: string;
  t: TranslateFn;
}) {
  return (
    <Field label={label}>
      <div className="color-field">
        <input
          type="color"
          className="color-field__swatch"
          value={value && HEX.test(value) ? value : fallback}
          onChange={(e) => onChange(e.target.value)}
          aria-label={label}
          data-empty={value ? undefined : "true"}
        />
        <Input
          value={value ?? ""}
          maxLength={7}
          spellCheck={false}
          placeholder={clearLabel ? t("widget.colorUnset") : undefined}
          aria-label={`${label} (hex)`}
          onChange={(e) => onChange(e.target.value.trim() || (clearLabel ? null : ""))}
        />
        {clearLabel && value ? (
          <Button type="button" size="sm" variant="ghost" onClick={() => onChange(null)}>
            {clearLabel}
          </Button>
        ) : null}
      </div>
    </Field>
  );
}

/** Pick an image, upload it, and keep its public URL. */
export function ImageUpload({
  label,
  value,
  onChange,
  upload,
  hint,
  t,
}: {
  label: string;
  value: string | null;
  onChange: (url: string | null) => void;
  upload: Upload;
  hint?: ReactNode;
  t: TranslateFn;
}) {
  const inputId = useId();
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function choose(file: File | undefined) {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      onChange(await upload(file));
    } catch (err) {
      setError(errorMessage(t, err) || t("widget.uploadFailed"));
    } finally {
      setBusy(false);
      if (input.current) input.current.value = "";
    }
  }

  return (
    <Field label={label} hint={hint ?? t("widget.imageHint")} error={error}>
      <div className="image-upload">
        <span className="image-upload__preview" data-empty={value ? undefined : "true"}>
          {value ? (
            // An owner's image on any host: next/image would need every host listed in advance.
            // eslint-disable-next-line @next/next/no-img-element
            <img src={value} alt="" />
          ) : (
            <IconUpload size={18} aria-hidden="true" />
          )}
        </span>
        <input
          ref={input}
          id={inputId}
          type="file"
          accept="image/png,image/webp,image/gif,image/svg+xml"
          className="sr-only"
          aria-label={t("widget.uploadImageFor", { label })}
          onChange={(e) => void choose(e.target.files?.[0])}
        />
        <Button type="button" size="sm" loading={busy} onClick={() => input.current?.click()}>
          {value ? t("widget.replaceImage") : t("widget.uploadImage")}
        </Button>
        {value ? (
          <Button type="button" size="sm" variant="ghost" aria-label={t("widget.removeImage")} onClick={() => onChange(null)}>
            <IconTrash size={15} aria-hidden="true" />
          </Button>
        ) : null}
      </div>
    </Field>
  );
}

export function Segment<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: ReactNode; name: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <span className="set-segment" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-label={option.name}
          aria-checked={value === option.value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </span>
  );
}

/** What visitors click to open the chat: an icon, an emoji, or a mascot standing on the page. */
export function LauncherFields({
  config,
  set,
  upload,
  t,
}: {
  config: WidgetConfig;
  set: SetField;
  upload: Upload;
  t: TranslateFn;
}) {
  const kindNames = { icon: t("widget.launcherIcon"), emoji: t("widget.launcherEmoji"), mascot: t("widget.launcherMascot") };
  const iconNames = {
    chat: t("widget.iconChat"),
    sparkle: t("widget.iconSparkle"),
    help: t("widget.iconHelp"),
    bot: t("widget.iconBot"),
  };
  return (
    <>
      <Field label={t("widget.launcher")} info={t("widget.launcherHint")}>
        <Segment
          label={t("widget.launcher")}
          value={config.launcher_kind}
          options={KINDS.map((kind) => ({ value: kind, label: kindNames[kind], name: kindNames[kind] }))}
          onChange={(kind) => set("launcher_kind", kind)}
        />
      </Field>

      {config.launcher_kind === "icon" ? (
        <Field label={t("widget.launcherIconPick")}>
          <Segment
            label={t("widget.launcherIconPick")}
            value={config.launcher_icon}
            options={ICONS.map((icon) => ({
              value: icon,
              name: iconNames[icon],
              label: (
                <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d={ICON_PATHS[icon]} />
                </svg>
              ),
            }))}
            onChange={(icon) => set("launcher_icon", icon)}
          />
        </Field>
      ) : null}

      {config.launcher_kind === "emoji" ? (
        <Field label={t("widget.launcherEmojiChar")}>
          <Input
            value={config.launcher_emoji}
            maxLength={16}
            placeholder="🦊"
            className="emoji-input"
            onChange={(e) => set("launcher_emoji", e.target.value)}
          />
        </Field>
      ) : null}

      {config.launcher_kind !== "mascot" ? (
        <ColorField
          label={t("widget.launcherColor")}
          value={config.launcher_color}
          fallback={HEX.test(config.accent_color) ? config.accent_color : undefined}
          onChange={(value) => set("launcher_color", value)}
          clearLabel={t("widget.useAccent")}
          t={t}
        />
      ) : (
        <>
          <ImageUpload
            label={t("widget.mascotImage")}
            value={config.mascot_url}
            onChange={(url) => set("mascot_url", url)}
            upload={upload}
            hint={t("widget.mascotHint")}
            t={t}
          />
          <Field label={t("widget.mascotSize")} hint={`${config.mascot_size}px`}>
            <input
              type="range"
              className="range"
              min={64}
              max={240}
              step={4}
              value={config.mascot_size}
              onChange={(e) => set("mascot_size", Number(e.target.value))}
            />
          </Field>
        </>
      )}
    </>
  );
}

/** The owner's default chat window size; visitors can still drag to resize. */
export function WindowSizeFields({ config, set, t }: { config: WidgetConfig; set: SetField; t: TranslateFn }) {
  return (
    <div className="size-fields">
      <Field label={t("widget.windowWidth")} hint={`${config.window_width}px`}>
        <input
          type="range"
          className="range"
          min={320}
          max={720}
          step={10}
          value={config.window_width}
          onChange={(e) => set("window_width", Number(e.target.value))}
        />
      </Field>
      <Field label={t("widget.windowHeight")} hint={`${config.window_height}px`}>
        <input
          type="range"
          className="range"
          min={420}
          max={900}
          step={10}
          value={config.window_height}
          onChange={(e) => set("window_height", Number(e.target.value))}
        />
      </Field>
    </div>
  );
}

const POSITIONS = ["top-left", "top-right", "bottom-left", "bottom-right"] as const;
const POSITION_LABEL = {
  "top-left": "widget.positionTopLeft",
  "top-right": "widget.positionTopRight",
  "bottom-left": "widget.positionBottomLeft",
  "bottom-right": "widget.positionBottomRight",
} as const;

/** A tiny page with a corner to click: where the chat opens is easier to see than to read. */
export function PositionPicker({
  value,
  onChange,
  t,
}: {
  value: WidgetConfig["position"];
  onChange: (value: WidgetConfig["position"]) => void;
  t: TranslateFn;
}) {
  return (
    <div className="position-picker" role="radiogroup" aria-label={t("widget.position")}>
      <span className="position-picker__chrome" aria-hidden="true">
        <i />
        <i />
        <i />
      </span>
      {POSITIONS.map((position) => (
        <button
          key={position}
          type="button"
          role="radio"
          aria-checked={value === position}
          aria-label={t(POSITION_LABEL[position])}
          title={t(POSITION_LABEL[position])}
          className="position-picker__spot"
          data-position={position}
          onClick={() => onChange(position)}
        >
          <span />
        </button>
      ))}
    </div>
  );
}

"use client";

import {
  cloneElement,
  isValidElement,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { useI18n } from "@/lib/i18n";
import { passwordStrength, STRENGTH_LEVEL } from "@/lib/password";
import { IconAlert, IconCheck, IconChevronDown, IconEye, IconEyeOff, IconInfo, IconSparkle, IconX } from "./icons";
import styles from "./ui.module.css";

type ButtonVariant = "primary" | "secondary" | "ghost" | "danger" | "dangerSolid";
type ButtonSize = "sm" | "md" | "lg";

const sizeClass: Record<ButtonSize, string> = {
  sm: styles.sizeSm,
  md: "",
  lg: styles.sizeLg,
};

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  fullWidth?: boolean;
  loading?: boolean;
}

export function Button({
  variant = "secondary",
  size = "md",
  fullWidth,
  loading,
  disabled,
  children,
  className,
  ...props
}: ButtonProps) {
  return (
    <button
      className={[styles.button, styles[variant], sizeClass[size], fullWidth ? styles.fullWidth : "", className ?? ""]
        .filter(Boolean)
        .join(" ")}
      disabled={disabled || loading}
      {...props}
    >
      {loading ? <Spinner size={15} /> : null}
      {children}
    </button>
  );
}

interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  label: string;
}

export function IconButton({ label, children, className, ...props }: IconButtonProps) {
  return (
    <button className={[styles.iconButton, className ?? ""].join(" ")} aria-label={label} title={label} {...props}>
      {children}
    </button>
  );
}

export function InfoHint({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const id = useId();
  const [preview, setPreview] = useState(false);
  const [pinned, setPinned] = useState(false);
  const open = preview || pinned;
  const position = useRef<HTMLSpanElement>(null);
  const popup = useRef<HTMLSpanElement>(null);

  useLayoutEffect(() => {
    if (!open) return;
    const anchor = position.current;
    const content = popup.current;
    if (!anchor || !content) return;
    function align() {
      if (!anchor || !content) return;
      const rect = anchor.getBoundingClientRect();
      const gutter = 8;
      const rightEdge = window.innerWidth - gutter - content.offsetWidth;
      const left = Math.max(gutter, Math.min(rect.left, rightEdge));
      content.style.left = `${left - rect.left}px`;
      content.style.top = rect.bottom + content.offsetHeight > window.innerHeight - gutter && rect.top > content.offsetHeight
        ? `${-content.offsetHeight}px`
        : "100%";
    }
    align();
    window.addEventListener("resize", align);
    window.addEventListener("scroll", align, true);
    return () => {
      window.removeEventListener("resize", align);
      window.removeEventListener("scroll", align, true);
    };
  }, [open]);

  return (
    <span
      className={styles.infoHint}
      ref={position}
      onPointerEnter={(event) => { if (event.pointerType === "mouse") setPreview(true); }}
      onPointerLeave={() => setPreview(false)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setPreview(false);
          setPinned(false);
        }
      }}
    >
      <button
        type="button"
        className={styles.infoButton}
        aria-label={t("common.moreInfo")}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-describedby={open ? id : undefined}
        onFocus={() => setPreview(true)}
        onClick={() => {
          setPinned(!pinned);
          setPreview(false);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape" && open) {
            event.stopPropagation();
            setPreview(false);
            setPinned(false);
          }
        }}
      >
        <IconInfo size={16} aria-hidden="true" />
      </button>
      {open ? <span className={styles.infoText} id={id} ref={popup}>{children}</span> : null}
    </span>
  );
}

export function Spinner({ size = 20 }: { size?: number }) {
  return <span className={styles.spinner} style={{ width: size, height: size }} aria-hidden />;
}

export function Skeleton({
  width,
  height = 14,
  radius = 6,
  className,
}: {
  width?: string | number;
  height?: string | number;
  radius?: number;
  className?: string;
}) {
  return (
    <span
      className={[styles.skeleton, className ?? ""].join(" ")}
      style={{ width, height, borderRadius: radius }}
      aria-hidden
    />
  );
}

export function SkeletonTable({ rows = 5, cols = 3 }: { rows?: number; cols?: number }) {
  return (
    <div className={styles.skeletonTable} aria-hidden>
      {Array.from({ length: rows }).map((_, r) => (
        <div className={styles.skeletonRow} key={r}>
          {Array.from({ length: cols }).map((_, c) => (
            <Skeleton key={c} height={13} width={c === 0 ? "42%" : c === cols - 1 ? "12%" : "20%"} />
          ))}
        </div>
      ))}
    </div>
  );
}

export function SkeletonCards({ count = 6 }: { count?: number }) {
  return (
    <div className={styles.skeletonCards} aria-hidden>
      {Array.from({ length: count }).map((_, i) => (
        <div className={styles.skeletonCard} key={i}>
          <Skeleton width="55%" height={12} />
          <Skeleton width="45%" height={26} radius={8} />
        </div>
      ))}
    </div>
  );
}

export function SkeletonLines({ count = 4 }: { count?: number }) {
  return (
    <div className={styles.skeletonLines} aria-hidden>
      {Array.from({ length: count }).map((_, i) => (
        <Skeleton key={i} height={12} width={i === count - 1 ? "60%" : "100%"} />
      ))}
    </div>
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={[styles.card, className ?? ""].join(" ")}>{children}</div>;
}

export function CardHeader({
  title,
  subtitle,
  info,
  action,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  info?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className={styles.cardHeader}>
      <div>
        <div className={styles.titleWithInfo}>
          <div className={styles.cardTitle}>{title}</div>
          {info ? <InfoHint>{info}</InfoHint> : null}
        </div>
        {subtitle ? <div className={styles.cardSubtitle}>{subtitle}</div> : null}
      </div>
      {action}
    </div>
  );
}

export function CardBody({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={[styles.cardPad, className ?? ""].join(" ")}>{children}</div>;
}

type BadgeTone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

const badgeToneClass: Record<BadgeTone, string> = {
  neutral: styles.badgeNeutral,
  accent: styles.badgeAccent,
  success: styles.badgeSuccess,
  warning: styles.badgeWarning,
  danger: styles.badgeDanger,
  info: styles.badgeInfo,
};

export function Badge({ tone = "neutral", dot, children }: { tone?: BadgeTone; dot?: boolean; children: ReactNode }) {
  return (
    <span className={[styles.badge, badgeToneClass[tone]].join(" ")}>
      {dot ? <span className={styles.dot} /> : null}
      {children}
    </span>
  );
}

export function Field({
  label,
  htmlFor,
  optional,
  hint,
  info,
  error,
  children,
}: {
  label?: ReactNode;
  htmlFor?: string;
  optional?: string;
  hint?: ReactNode;
  info?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
}) {
  const id = useId();
  const control = isValidElement<InputHTMLAttributes<HTMLInputElement>>(children)
    && (children.type === Input || children.type === PasswordInput || children.type === Select || children.type === Textarea
      || children.type === "input" || children.type === "select" || children.type === "textarea")
    && children.props.type !== "hidden"
    ? children : null;
  const controlId = control ? control.props.id ?? htmlFor ?? `${id}-control` : htmlFor;
  const labelId = `${id}-label`;
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const description = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  const group = Boolean(label && !controlId);
  const labelContent = (
    <>
      {label}
      {optional ? <span className={styles.optional}>{optional}</span> : null}
    </>
  );

  return (
    <div
      className={styles.field}
      role={group ? "group" : undefined}
      aria-labelledby={group ? labelId : undefined}
      aria-describedby={group ? description : undefined}
    >
      {label ? (
        <div className={styles.titleWithInfo}>
          {controlId ? (
            <label className={styles.label} htmlFor={controlId}>{labelContent}</label>
          ) : (
            <span className={styles.label} id={labelId}>{labelContent}</span>
          )}
          {info ? <InfoHint>{info}</InfoHint> : null}
        </div>
      ) : null}
      {control ? cloneElement(control, {
        id: controlId,
        "aria-describedby": control.props["aria-describedby"] ?? description,
        "aria-invalid": control.props["aria-invalid"] ?? (error ? true : undefined),
      }) : children}
      {hint ? <span className={styles.hint} id={hintId}>{hint}</span> : null}
      {error ? <span className={styles.fieldError} id={errorId}>{error}</span> : null}
    </div>
  );
}

export function Input({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={[styles.input, className ?? ""].join(" ")} {...props} />;
}

/**
 * A password field with a show/hide switch, a Caps Lock warning, and, for new passwords,
 * a strength meter. Field passes it the same id and descriptions as any other input.
 */
export function PasswordInput({
  className,
  meter = false,
  onKeyDown,
  onKeyUp,
  onBlur,
  ...props
}: Omit<InputHTMLAttributes<HTMLInputElement>, "type"> & { meter?: boolean }) {
  const { t } = useI18n();
  const [visible, setVisible] = useState(false);
  const [capsLock, setCapsLock] = useState(false);
  const strength = passwordStrength(String(props.value ?? ""));
  const level = STRENGTH_LEVEL[strength];
  const readCaps = (event: ReactKeyboardEvent<HTMLInputElement>) => setCapsLock(event.getModifierState?.("CapsLock") ?? false);

  return (
    <div className={styles.password}>
      <div className={styles.passwordBox}>
        <input
          {...props}
          type={visible ? "text" : "password"}
          className={[styles.input, styles.passwordInput, className ?? ""].join(" ")}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          onKeyDown={(event) => { readCaps(event); onKeyDown?.(event); }}
          onKeyUp={(event) => { readCaps(event); onKeyUp?.(event); }}
          onBlur={(event) => { setCapsLock(false); onBlur?.(event); }}
        />
        <button
          type="button"
          className={styles.passwordReveal}
          aria-label={visible ? t("password.hide") : t("password.show")}
          aria-pressed={visible}
          title={visible ? t("password.hide") : t("password.show")}
          // Keep focus (and the caret) in the field while toggling.
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => setVisible((value) => !value)}
          disabled={props.disabled}
        >
          {visible ? <IconEyeOff size={17} /> : <IconEye size={17} />}
        </button>
      </div>
      {capsLock ? (
        <span className={styles.passwordCaps} role="status">
          <IconAlert size={13} aria-hidden />
          {t("password.capsLock")}
        </span>
      ) : null}
      {meter && strength !== "empty" ? (
        <div className={styles.passwordMeter} data-strength={strength}>
          <span className={styles.passwordBars} aria-hidden>
            {[1, 2, 3, 4].map((n) => <i key={n} data-on={n <= level || undefined} />)}
          </span>
          <span className={styles.passwordLabel} aria-live="polite">{t(`password.${strength}`)}</span>
        </div>
      ) : null}
    </div>
  );
}

export function Textarea({ className, ...props }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={[styles.textarea, className ?? ""].join(" ")} {...props} />;
}

export function Select({ className, children, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <span className={styles.selectWrap}>
      <select className={[styles.select, className ?? ""].join(" ")} {...props}>
        {children}
      </select>
      <IconChevronDown className={styles.selectArrow} size={16} aria-hidden="true" />
    </span>
  );
}

export function Toggle({
  checked,
  onChange,
  label,
  ariaLabel,
  disabled,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label?: ReactNode;
  ariaLabel?: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      className={styles.toggle}
      onClick={() => onChange(!checked)}
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      disabled={disabled}
    >
      <span className={[styles.toggleTrack, checked ? styles.toggleOn : ""].join(" ")}>
        <span className={[styles.toggleThumb, checked ? styles.toggleThumbOn : ""].join(" ")} />
      </span>
      {label}
    </button>
  );
}

export function Tabs<T extends string>({
  value,
  onChange,
  options,
}: {
  value: T;
  onChange: (value: T) => void;
  options: { value: T; label: string }[];
}) {
  return (
    <div className={styles.tabs} role="tablist">
      {options.map((option) => (
        <button
          key={option.value}
          role="tab"
          aria-selected={value === option.value}
          className={[styles.tab, value === option.value ? styles.tabActive : ""].join(" ")}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export type StateTone = "empty" | "error" | "done";

const STATE_ICONS: Record<StateTone, ReactNode> = {
  empty: <IconSparkle size={20} aria-hidden="true" />,
  error: <IconAlert size={20} aria-hidden="true" />,
  done: <IconCheck size={20} aria-hidden="true" />,
};

/** An empty, failed or all-clear state: an icon badge, a title, a line of help and an optional action. */
export function StateBlock({
  icon,
  title,
  text,
  action,
  tone = "empty",
}: {
  icon?: ReactNode;
  title?: ReactNode;
  text?: ReactNode;
  action?: ReactNode;
  tone?: StateTone;
}) {
  return (
    <div className={styles.state} data-tone={tone}>
      <span className={styles.stateIcon}>{icon ?? STATE_ICONS[tone]}</span>
      {title ? <div className={styles.stateTitle}>{title}</div> : null}
      {text ? <div className={styles.stateText}>{text}</div> : null}
      {action ? <div className={styles.stateAction}>{action}</div> : null}
    </div>
  );
}

export function LoadingBlock({ label }: { label: string }) {
  return (
    <div className={styles.state}>
      <Spinner />
      <div className={styles.stateText}>{label}</div>
    </div>
  );
}

export function InlineError({ children }: { children: ReactNode }) {
  return (
    <div className={styles.inlineError} role="alert">
      <IconAlert size={16} />
      <span>{children}</span>
    </div>
  );
}

export function InlineNotice({ children }: { children: ReactNode }) {
  return (
    <div className={styles.inlineNotice}>
      <IconAlert size={16} />
      <span>{children}</span>
    </div>
  );
}

export function InlineSuccess({ children }: { children: ReactNode }) {
  return (
    <div className={styles.inlineSuccess}>
      <IconCheck size={16} />
      <span>{children}</span>
    </div>
  );
}

export function Dialog({
  title,
  onClose,
  children,
  footer,
  wide,
  closeLabel,
}: {
  title: ReactNode;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
  closeLabel: string;
}) {
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [onClose]);

  return (
    <div className={styles.overlay} onMouseDown={onClose}>
      <div
        className={[styles.dialog, wide ? styles.dialogWide : ""].join(" ")}
        role="dialog"
        aria-modal="true"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className={styles.dialogHeader}>
          <h2 className={styles.dialogTitle}>{title}</h2>
          <IconButton label={closeLabel} onClick={onClose}>
            <IconX size={18} />
          </IconButton>
        </div>
        <div className={styles.dialogBody}>{children}</div>
        {footer ? <div className={styles.dialogFooter}>{footer}</div> : null}
      </div>
    </div>
  );
}

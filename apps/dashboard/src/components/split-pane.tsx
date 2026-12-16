"use client";

import { useCallback, useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

import styles from "./split-pane.module.css";

const MIN = 0.25;
const MAX = 0.75;
const STEP = 0.02;

function storageKey(id: string) {
  return `embaid.split.${id}`;
}

function clamp(value: number) {
  return Math.min(MAX, Math.max(MIN, value));
}

function readRatio(id: string): number | null {
  try {
    const value = Number.parseFloat(window.localStorage.getItem(storageKey(id)) ?? "");
    return Number.isFinite(value) ? clamp(value) : null;
  } catch {
    return null;
  }
}

/**
 * Two panes side by side with a draggable divider. The ratio is remembered per `id`;
 * below the stacking breakpoint the panes sit on top of each other and the divider hides.
 */
export function SplitPane({
  id,
  label,
  initial = 0.55,
  className,
  children,
}: {
  id: string;
  label: string;
  initial?: number;
  className?: string;
  children: [ReactNode, ReactNode];
}) {
  const root = useRef<HTMLDivElement>(null);
  const [ratio, setRatio] = useState(() => (typeof window === "undefined" ? initial : readRatio(id) ?? clamp(initial)));
  const [dragging, setDragging] = useState(false);

  useEffect(() => {
    try {
      window.localStorage.setItem(storageKey(id), ratio.toFixed(3));
    } catch {
      // Private mode or a full quota: the split still works, it just is not remembered.
    }
  }, [id, ratio]);

  const fromPointer = useCallback((clientX: number) => {
    const box = root.current?.getBoundingClientRect();
    if (!box || box.width === 0) return;
    setRatio(clamp((clientX - box.left) / box.width));
  }, []);

  function onPointerDown(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture?.(event.pointerId);
    setDragging(true);
  }

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    if (dragging) fromPointer(event.clientX);
  }

  function onPointerUp(event: PointerEvent<HTMLDivElement>) {
    event.currentTarget.releasePointerCapture?.(event.pointerId);
    setDragging(false);
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const next =
      event.key === "ArrowLeft" ? ratio - STEP
      : event.key === "ArrowRight" ? ratio + STEP
      : event.key === "Home" ? MIN
      : event.key === "End" ? MAX
      : null;
    if (next === null) return;
    event.preventDefault();
    setRatio(clamp(Math.round(next * 100) / 100));
  }

  const [first, second] = children;
  return (
    <div
      ref={root}
      className={[styles.split, className].filter(Boolean).join(" ")}
      data-dragging={dragging || undefined}
      style={{ "--split": `${ratio * 100}%` } as CSSProperties}
    >
      <div className={styles.pane}>{first}</div>
      <div
        role="separator"
        tabIndex={0}
        aria-label={label}
        aria-orientation="vertical"
        aria-valuemin={MIN * 100}
        aria-valuemax={MAX * 100}
        aria-valuenow={Math.round(ratio * 100)}
        className={styles.handle}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onKeyDown={onKeyDown}
        onDoubleClick={() => setRatio(clamp(initial))}
      />
      <div className={styles.pane}>{second}</div>
    </div>
  );
}

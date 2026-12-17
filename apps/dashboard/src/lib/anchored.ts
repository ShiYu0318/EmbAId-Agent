"use client";

import { useLayoutEffect, useState, type CSSProperties, type RefObject } from "react";

export type Placement = "below" | "above" | "beside";

const GAP = 6;
const SIDE_GAP = 12;

/**
 * Where a popover sits next to the control that opened it. The panel is position: fixed so a
 * scrolling or narrow container (the collapsed sidebar is 64px wide) never clips it.
 */
export function anchoredStyle(rect: DOMRect, placement: Placement, minWidth: number, viewport: number): CSSProperties {
  if (placement === "beside") {
    const left = rect.right + SIDE_GAP;
    // Grow away from the nearer edge: down from a trigger near the top, up from one near the bottom.
    return rect.top < viewport / 2
      ? { position: "fixed", left, top: rect.top, width: minWidth }
      : { position: "fixed", left, bottom: viewport - rect.bottom, width: minWidth };
  }
  const width = Math.max(rect.width, minWidth);
  if (placement === "above") {
    return { position: "fixed", left: rect.left, bottom: viewport - rect.top + GAP, width };
  }
  return { position: "fixed", left: rect.left, top: rect.bottom + GAP, width };
}

export function useAnchoredStyle(
  anchor: RefObject<HTMLElement | null>,
  open: boolean,
  placement: Placement,
  minWidth = 0,
): CSSProperties | undefined {
  const [style, setStyle] = useState<CSSProperties>();

  useLayoutEffect(() => {
    if (!open) return;
    const place = () => {
      const node = anchor.current;
      if (node) setStyle(anchoredStyle(node.getBoundingClientRect(), placement, minWidth, window.innerHeight));
    };
    place();
    window.addEventListener("resize", place);
    window.addEventListener("scroll", place, true);
    return () => {
      window.removeEventListener("resize", place);
      window.removeEventListener("scroll", place, true);
    };
  }, [anchor, open, placement, minWidth]);

  return open ? style : undefined;
}

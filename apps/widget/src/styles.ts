export const STYLES = `
:host {
  --paw-primary: #0033ff;
  --paw-on-primary: #ffffff;
  --paw-surface: #ffffff;
  --paw-surface-alt: #f4f4f7;
  --paw-surface-raised: #ffffff;
  --paw-text: #1d1c22;
  --paw-muted: #63626d;
  --paw-faint: #8c8b96;
  --paw-border: rgba(29, 28, 34, 0.09);
  --paw-border-strong: rgba(29, 28, 34, 0.15);
  --paw-good: #12a26a;
  --paw-warn: #c58a12;
  --paw-radius: 20px;
  --paw-sheen: inset 0 1px 0 rgba(255, 255, 255, 0.9);
  --paw-shadow: 0 1px 2px rgba(20, 20, 40, 0.06), 0 24px 60px -24px rgba(20, 24, 60, 0.32);
  --paw-ease: cubic-bezier(0.23, 1, 0.32, 1);
  --paw-spring: cubic-bezier(0.34, 1.56, 0.64, 1);
  all: initial;
  font-family: "General Sans", system-ui, -apple-system, "PingFang TC", "Noto Sans TC", "Microsoft JhengHei", sans-serif;
  line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}

:host([data-theme="dark"]) {
  --paw-surface: #0d0c10;
  --paw-surface-alt: #141318;
  --paw-surface-raised: #18171d;
  --paw-text: #f4f4f6;
  --paw-muted: #a3a2ad;
  --paw-faint: #74737e;
  --paw-border: rgba(255, 255, 255, 0.075);
  --paw-border-strong: rgba(255, 255, 255, 0.13);
  --paw-good: #3ccf8e;
  --paw-warn: #f0b443;
  --paw-sheen: inset 0 1px 0 rgba(255, 255, 255, 0.06);
  --paw-shadow: 0 1px 0 rgba(255, 255, 255, 0.04) inset, 0 30px 80px -30px rgba(0, 0, 0, 0.9);
}

* { box-sizing: border-box; }

.root {
  position: fixed;
  z-index: 2147483000;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 14px;
  pointer-events: none;
}
.root[data-position="bottom-right"] { right: 20px; bottom: 20px; }
.root[data-position="bottom-left"] { left: 20px; bottom: 20px; align-items: flex-start; }
.root[data-position="top-right"] { right: 20px; top: 20px; flex-direction: column-reverse; }
.root[data-position="top-left"] { left: 20px; top: 20px; align-items: flex-start; flex-direction: column-reverse; }

/* ---------- launcher ---------- */

.launcher {
  position: relative;
  width: 56px;
  height: 56px;
  border-radius: 18px;
  border: none;
  background: var(--paw-launcher, var(--paw-primary));
  color: var(--paw-on-launcher, var(--paw-on-primary));
  cursor: pointer;
  display: grid;
  place-items: center;
  pointer-events: auto;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.24),
    0 12px 32px -10px color-mix(in srgb, var(--paw-launcher, var(--paw-primary)) 75%, transparent);
  transition: transform 180ms var(--paw-ease), box-shadow 240ms ease;
}
.launcher:active { transform: scale(0.94); }
.launcher:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 3px; }
.launcher svg {
  position: absolute;
  transition: transform 300ms var(--paw-ease), opacity 200ms ease;
}
.launcher .icon-close { opacity: 0; transform: rotate(-90deg) scale(0.6); }
.launcher-emoji {
  position: absolute;
  font-size: 28px;
  line-height: 1;
  font-family: "Apple Color Emoji", "Segoe UI Emoji", "Noto Color Emoji", sans-serif;
  transition: transform 300ms var(--paw-ease), opacity 200ms ease;
}

/* A mascot stands on the page edge itself: no button shape, no swap to a close icon. */
.root[data-launcher="mascot"][data-position^="bottom"] { bottom: 0; }
.launcher.mascot {
  width: auto;
  height: var(--paw-mascot, 120px);
  padding: 0;
  border-radius: 0;
  background: none;
  box-shadow: none;
  transform-origin: bottom center;
  transition: transform 260ms var(--paw-ease);
}
.launcher.mascot img, .launcher.mascot canvas {
  position: static;
  height: 100%;
  width: auto;
  max-width: 40vw;
  object-fit: contain;
  user-select: none;
  -webkit-user-drag: none;
}
.launcher.mascot:active { transform: scale(0.96); }
.launcher.mascot[aria-expanded="true"] { transform: translateY(4px) scale(0.94); }
@media (hover: hover) and (pointer: fine) {
  /* No glow or shadow behind a mascot: it is a character, not a button. */
  .launcher.mascot:hover { transform: translateY(-4px) rotate(-2deg); box-shadow: none; }
}

/* The grip sits on the panel corner away from the launcher. It stays invisible until the
   pointer finds the corner (the cursor already says "resize"), then shows as an arc that
   follows the panel's own rounded corner rather than a square bracket. */
.resize-handle {
  position: absolute;
  z-index: 3;
  width: 22px;
  height: 22px;
  touch-action: none;
  opacity: 0;
  transition: opacity 160ms ease;
}
.resize-handle::before {
  content: "";
  position: absolute;
  inset: 3px auto auto 3px;
  width: 16px;
  height: 16px;
  border: solid var(--paw-primary);
  border-width: 2.5px 0 0 2.5px;
  border-top-left-radius: calc(var(--paw-radius) - 3px);
}
.resize-handle:hover, .resize-handle:focus-visible, .panel[data-resizing] .resize-handle { opacity: 0.7; }
.resize-handle:focus-visible { outline: none; opacity: 1; }
.root[data-position="bottom-right"] .resize-handle { top: 0; left: 0; cursor: nwse-resize; }
.root[data-position="bottom-left"] .resize-handle { top: 0; right: 0; cursor: nesw-resize; transform: scaleX(-1); }
.root[data-position="top-right"] .resize-handle { bottom: 0; left: 0; cursor: nesw-resize; transform: scaleY(-1); }
.root[data-position="top-left"] .resize-handle { bottom: 0; right: 0; cursor: nwse-resize; transform: scale(-1); }
.panel[data-resizing] { transition: none; user-select: none; }
.launcher[aria-expanded="true"] .icon-chat { opacity: 0; transform: rotate(90deg) scale(0.6); }
.launcher[aria-expanded="true"] .icon-close { opacity: 1; transform: none; }
@media (hover: hover) and (pointer: fine) {
  .launcher:hover {
    transform: translateY(-2px);
    box-shadow:
      inset 0 1px 0 rgba(255, 255, 255, 0.28),
      0 16px 40px -10px color-mix(in srgb, var(--paw-primary) 85%, transparent);
  }
}

/* ---------- panel ---------- */

.panel {
  position: relative;
  width: min(var(--paw-w, 400px), calc(100vw - 32px));
  height: min(var(--paw-h, 640px), calc(100vh - 120px));
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.025), transparent 120px),
    var(--paw-surface);
  color: var(--paw-text);
  border: 1px solid var(--paw-border);
  border-radius: var(--paw-radius);
  box-shadow: var(--paw-shadow);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  transform-origin: bottom right;
  opacity: 0;
  transform: translateY(12px) scale(0.96);
  filter: blur(4px);
  visibility: hidden;
  pointer-events: none;
  transition:
    opacity 160ms ease,
    transform 180ms var(--paw-ease),
    filter 180ms ease,
    visibility 0s linear 180ms;
}
.root[data-position="bottom-left"] .panel { transform-origin: bottom left; }
.root[data-position="top-right"] .panel { transform-origin: top right; }
.root[data-position="top-left"] .panel { transform-origin: top left; }
.panel[data-open="true"] {
  opacity: 1;
  transform: none;
  filter: none;
  visibility: visible;
  pointer-events: auto;
  transition:
    opacity 220ms ease,
    transform 320ms var(--paw-ease),
    filter 220ms ease,
    visibility 0s;
}

/* ---------- header ---------- */

.header {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 14px 14px 16px;
  border-bottom: 1px solid var(--paw-border);
}
.avatar {
  position: relative;
  flex: none;
  width: 36px;
  height: 36px;
  border-radius: 12px;
  background: linear-gradient(160deg, color-mix(in srgb, var(--paw-primary) 70%, #fff), var(--paw-primary) 60%, color-mix(in srgb, var(--paw-primary) 70%, #000));
  color: var(--paw-on-primary);
  display: grid;
  place-items: center;
  font-size: 14px;
  font-weight: 600;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.25);
}
.avatar img { width: 100%; height: 100%; object-fit: cover; border-radius: inherit; }
.avatar .dot {
  position: absolute;
  right: -2px;
  bottom: -2px;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: var(--paw-good);
  border: 2px solid var(--paw-surface);
}
.title-wrap { flex: 1; min-width: 0; }
.title {
  font-size: 14.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.presence {
  font-size: 12px;
  color: var(--paw-faint);
  transition: color 200ms ease;
}
.presence[data-busy="true"] { color: color-mix(in srgb, var(--paw-primary) 55%, var(--paw-text)); }

.icon-button {
  width: 32px;
  height: 32px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--paw-muted);
  cursor: pointer;
  display: grid;
  place-items: center;
  transition: background-color 150ms ease, color 150ms ease;
}
.icon-button[hidden] { display: none; }
.icon-button:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; }
@media (hover: hover) and (pointer: fine) {
  .icon-button:hover { background: var(--paw-surface-alt); color: var(--paw-text); }
}

/* ---------- log ---------- */

.log {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 18px 16px 8px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  scrollbar-width: thin;
  scrollbar-color: var(--paw-border-strong) transparent;
}

.message {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-width: 88%;
  animation: paw-in 360ms var(--paw-ease) both;
}
.message[data-role="user"] { align-self: flex-end; align-items: flex-end; transform-origin: bottom right; }
.message[data-role="assistant"] {
  align-self: flex-start;
  transform-origin: top left;
  /* avatar in the first column; the bubble and everything under it in the second */
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  column-gap: 8px;
  row-gap: 4px;
  justify-items: start;
}
.message[data-role="assistant"] > :not(.who) { grid-column: 2; }
.who {
  grid-column: 1;
  grid-row: 1 / span 8;
  align-self: start;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  background: linear-gradient(160deg, color-mix(in srgb, var(--paw-primary) 70%, #fff), var(--paw-primary) 60%, color-mix(in srgb, var(--paw-primary) 70%, #000));
  color: var(--paw-on-primary);
  display: grid;
  place-items: center;
  font-size: 12px;
  font-weight: 600;
  overflow: hidden;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.25);
}
.who img { width: 100%; height: 100%; object-fit: cover; }
/* thinking and typing belong to the assistant too: line them up with its bubbles */
.thought, .typing { margin-left: 36px; }
@keyframes paw-in {
  from { opacity: 0; transform: translateY(8px) scale(0.97); }
}

.bubble {
  padding: 10px 14px;
  border-radius: 18px;
  font-size: 14px;
  line-height: 1.65;
  word-break: break-word;
}
.message[data-role="user"] .bubble {
  position: relative;
  background: var(--paw-primary);
  color: var(--paw-on-primary);
  border-top-right-radius: 4px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.16);
  white-space: pre-wrap;
}
.message[data-role="assistant"] .bubble {
  position: relative;
  background: var(--paw-surface-alt);
  border: 1px solid var(--paw-border);
  border-top-left-radius: 4px;
  box-shadow: var(--paw-sheen);
}
/* speech-bubble tails pointing at whoever is talking */
.message[data-role="assistant"] .bubble::before {
  content: "";
  position: absolute;
  top: 9px;
  left: -5px;
  width: 9px;
  height: 9px;
  background: var(--paw-surface-alt);
  border-left: 1px solid var(--paw-border);
  border-bottom: 1px solid var(--paw-border);
  transform: rotate(45deg);
}
.message[data-role="user"] .bubble::after {
  content: "";
  position: absolute;
  top: 9px;
  right: -4px;
  width: 9px;
  height: 9px;
  background: var(--paw-primary);
  transform: rotate(45deg);
}
.bubble:empty { display: none; }
.bubble p { margin: 0 0 8px; }
.bubble p:last-child { margin-bottom: 0; }
.bubble ul, .bubble ol { margin: 4px 0 8px; padding-left: 20px; }
/* Links in answers: accent text and a hairline that grows in, never the browser's underline. */
.bubble a {
  color: color-mix(in srgb, var(--paw-primary) 70%, var(--paw-text));
  font-weight: 550;
  text-decoration: none;
  background-image: linear-gradient(currentColor, currentColor);
  background-position: 0 100%;
  background-repeat: no-repeat;
  background-size: 0% 1.5px;
  transition: background-size 220ms var(--paw-ease);
}
.bubble a:hover, .bubble a:focus-visible { background-size: 100% 1.5px; }
.message[data-role="user"] .bubble a { color: inherit; }
.bubble code {
  font-family: ui-monospace, "SFMono-Regular", Menlo, monospace;
  font-size: 12.5px;
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--paw-border);
}
.bubble pre {
  margin: 8px 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--paw-surface);
  border: 1px solid var(--paw-border);
  overflow-x: auto;
}
.bubble pre code { padding: 0; background: none; }

.caret {
  display: inline-block;
  width: 6px;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: -2px;
  border-radius: 2px;
  background: var(--paw-primary);
  animation: paw-caret 1s steps(2) infinite;
}
@keyframes paw-caret { 50% { opacity: 0; } }

.receipt {
  font-size: 11px;
  color: var(--paw-faint);
  animation: paw-fade 300ms ease both;
}
@keyframes paw-fade { from { opacity: 0; } }

/* typing dots (before the first status arrives) */
.typing {
  align-self: flex-start;
  display: inline-flex;
  gap: 4px;
  padding: 13px 15px;
  border-radius: 18px;
  border-top-left-radius: 4px;
  background: var(--paw-surface-alt);
  border: 1px solid var(--paw-border);
  animation: paw-in 300ms var(--paw-ease) both;
}
.typing i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--paw-faint);
  animation: paw-bounce 1.2s var(--paw-ease) infinite;
}
.typing i:nth-child(2) { animation-delay: 0.15s; }
.typing i:nth-child(3) { animation-delay: 0.3s; }
@keyframes paw-bounce {
  0%, 60%, 100% { transform: none; opacity: 0.5; }
  30% { transform: translateY(-4px); opacity: 1; }
}

/* ---------- thinking ---------- */

.thought {
  align-self: flex-start;
  /* the margin that lines the row up with the bubbles is not part of its width */
  width: min(100% - 36px, 320px);
  border: 1px solid var(--paw-border);
  border-radius: 14px;
  background: color-mix(in srgb, var(--paw-surface-alt) 55%, transparent);
  font-size: 12.5px;
  color: var(--paw-muted);
  animation: paw-in 320ms var(--paw-ease) both;
  overflow: hidden;
  /* overflow: hidden drops the flex min-height to 0, so without this a long
     conversation squeezes the open steps out of view instead of scrolling */
  flex-shrink: 0;
}
.thought summary {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  cursor: pointer;
  list-style: none;
  user-select: none;
}
.thought summary::-webkit-details-marker { display: none; }
/* Where supported, the steps slide open and shut instead of jumping. */
.thought { interpolate-size: allow-keywords; }
.thought::details-content {
  block-size: 0;
  overflow: hidden;
  transition: block-size 280ms var(--paw-ease), content-visibility 280ms allow-discrete;
}
.thought[open]::details-content { block-size: auto; }
.thought summary:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: -2px; border-radius: 14px; }
.thought .chev {
  margin-left: auto;
  width: 7px;
  height: 7px;
  border: solid var(--paw-faint);
  border-width: 0 1.5px 1.5px 0;
  transform: rotate(45deg) translateY(-2px);
  transition: transform 200ms var(--paw-ease);
}
.thought[open] .chev { transform: rotate(-135deg) translateY(-1px); }
.orb {
  flex: none;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: conic-gradient(from 0deg, var(--paw-primary), color-mix(in srgb, var(--paw-primary) 40%, #fff), transparent 70%, var(--paw-primary));
  -webkit-mask: radial-gradient(circle, transparent 3.5px, #000 4px);
  mask: radial-gradient(circle, transparent 3.5px, #000 4px);
  animation: paw-spin 0.9s linear infinite;
}
.thought[data-state="done"] .orb {
  animation: none;
  background: var(--paw-good);
  -webkit-mask: none;
  mask: none;
  transform: scale(0.55);
}
.thought[data-state="warn"] .orb {
  animation: none;
  background: var(--paw-warn);
  -webkit-mask: none;
  mask: none;
  transform: scale(0.55);
}
@keyframes paw-spin { to { transform: rotate(360deg); } }
.thought[data-state="active"] .thought-title {
  background: linear-gradient(90deg, var(--paw-faint) 0%, var(--paw-text) 45%, var(--paw-faint) 90%);
  background-size: 200% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: paw-shimmer 1.6s linear infinite;
}
@keyframes paw-shimmer { from { background-position: 100% 0; } to { background-position: -100% 0; } }
.steps {
  display: grid;
  gap: 1px;
  margin: 0;
  padding: 0 12px 10px;
  list-style: none;
}
.step {
  display: grid;
  grid-template-columns: 16px 1fr;
  gap: 8px;
  padding: 3px 0;
  animation: paw-step 280ms var(--paw-ease) both;
}
@keyframes paw-step { from { opacity: 0; transform: translateY(-3px); } }
.step small {
  display: block;
  color: var(--paw-faint);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tick {
  position: relative;
  width: 13px;
  height: 13px;
  margin-top: 3px;
  border-radius: 50%;
  border: 1.5px solid var(--paw-border-strong);
}
.step[data-state="active"] .tick {
  border-color: var(--paw-primary);
  border-right-color: transparent;
  animation: paw-spin 0.8s linear infinite;
}
.step[data-state="done"] .tick { border-color: var(--paw-good); background: var(--paw-good); }
.step[data-state="done"] .tick::after {
  content: "";
  position: absolute;
  left: 3px;
  top: 0.5px;
  width: 3px;
  height: 6px;
  border: solid var(--paw-surface);
  border-width: 0 1.5px 1.5px 0;
  transform: rotate(45deg);
}
.step[data-state="warn"] .tick { border-color: var(--paw-warn); background: var(--paw-warn); }

/* ---------- citations & feedback ---------- */

.cite {
  margin-inline-start: 2px;
  font-size: 0.72em;
  line-height: 0;
  color: color-mix(in srgb, var(--paw-primary) 70%, var(--paw-text));
}
.cite a, .cite button {
  display: inline-block;
  min-width: 24px;
  margin: -6px -7px;
  padding: 6px 0;
  border: 0;
  background: none;
  font: inherit;
  line-height: 1;
  color: inherit;
  text-align: center;
  text-decoration: none;
  cursor: pointer;
}
.cite a:hover, .cite button:hover { text-decoration: underline; }
.cite a:focus-visible, .cite button:focus-visible { outline: 2px solid currentColor; outline-offset: -2px; border-radius: 4px; }

/* Fill the message column instead of sizing to the chips: a nowrap title would otherwise set
   the row's min-content width and push long chips past the panel edge. */
.citations {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
  justify-self: stretch;
  min-width: 0;
}
.citation {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
  padding: 4px 10px 4px 6px;
  border-radius: 9px;
  background: color-mix(in srgb, var(--paw-primary) 10%, transparent);
  color: color-mix(in srgb, var(--paw-primary) 65%, var(--paw-text));
  font-size: 12px;
  text-decoration: none;
  animation: paw-chip 320ms var(--paw-ease) both;
  transition: background-color 150ms ease;
}
.citation span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.citation .n {
  flex: none;
  display: grid;
  place-items: center;
  width: 17px;
  height: 17px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--paw-primary) 18%, transparent);
  font-size: 10.5px;
  font-weight: 600;
}
@media (hover: hover) and (pointer: fine) {
  a.citation:hover { background: color-mix(in srgb, var(--paw-primary) 18%, transparent); }
}
@keyframes paw-chip { from { opacity: 0; transform: scale(0.92); } }

/* Confidence, sources and feedback share one quiet row under the answer. */
.meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  margin-top: 4px;
  min-width: 0;
  animation: paw-fade 300ms ease 120ms both;
}
.feedback { display: flex; gap: 2px; margin-left: auto; }
.sources-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border: none;
  border-radius: 999px;
  background: color-mix(in srgb, var(--paw-primary) 10%, transparent);
  color: color-mix(in srgb, var(--paw-primary) 65%, var(--paw-text));
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  transition: background-color 150ms ease;
}
.sources-toggle .chev {
  width: 6px;
  height: 6px;
  border: solid currentColor;
  border-width: 0 1.5px 1.5px 0;
  transform: rotate(45deg) translateY(-2px);
  transition: transform 220ms var(--paw-ease);
}
.sources-toggle[aria-expanded="true"] .chev { transform: rotate(-135deg) translateY(-1px); }
.sources-toggle:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; }
@media (hover: hover) and (pointer: fine) {
  .sources-toggle:hover { background: color-mix(in srgb, var(--paw-primary) 18%, transparent); }
}

/* Folds animate grid rows 0fr -> 1fr, so content unfolds to its natural height. */
.fold {
  display: grid;
  grid-template-rows: 0fr;
  opacity: 0;
  transition: grid-template-rows 260ms var(--paw-ease), opacity 200ms ease;
  justify-self: stretch;
  min-width: 0;
}
.fold[data-open="true"] { grid-template-rows: 1fr; opacity: 1; }
.fold-inner { min-height: 0; overflow: hidden; }
.fold .citation { animation: none; }
.fold[data-open="true"] .citation { animation: paw-chip 280ms var(--paw-ease) both; animation-delay: calc(var(--i, 0) * 40ms); }
.feedback button {
  position: relative;
  width: 30px;
  height: 30px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--paw-faint);
  cursor: pointer;
  display: grid;
  place-items: center;
  transition: color 180ms ease, background-color 180ms ease, transform 160ms var(--paw-ease);
}
.feedback button svg { transition: transform 420ms var(--paw-spring); }
.feedback button svg path { fill: currentColor; fill-opacity: 0; transition: fill-opacity 220ms ease; }
.feedback button:active { transform: scale(0.88); }
.feedback button[aria-pressed="true"] { color: var(--paw-primary); background: color-mix(in srgb, var(--paw-primary) 13%, transparent); }
.feedback button[aria-pressed="true"] svg path { fill-opacity: 1; }
.feedback button[aria-pressed="true"] svg path { stroke: var(--paw-primary); }
@media (hover: hover) and (pointer: fine) {
  .feedback button:hover { color: var(--paw-text); background: var(--paw-surface-alt); }
  .feedback button[data-value="up"]:hover svg { transform: rotate(-10deg) scale(1.08); }
  .feedback button[data-value="down"]:hover svg { transform: rotate(10deg) scale(1.08); }
  .feedback button[aria-pressed="true"]:hover { color: var(--paw-primary); background: color-mix(in srgb, var(--paw-primary) 16%, transparent); }
}

/* The press: the thumb springs, a ring ripples out, and a thumbs-up throws a few sparks. */
.feedback button::before,
.feedback button::after {
  content: "";
  position: absolute;
  pointer-events: none;
  opacity: 0;
}
.feedback button::before {
  inset: -2px;
  border-radius: 12px;
  border: 1.5px solid var(--paw-primary);
}
.feedback button::after {
  top: 50%;
  left: 50%;
  width: 4px;
  height: 4px;
  margin: -2px 0 0 -2px;
  border-radius: 50%;
  box-shadow:
    0 -17px 0 0 var(--paw-primary),
    15px -9px 0 -0.5px color-mix(in srgb, var(--paw-primary) 70%, #ffb020),
    15px 9px 0 0 var(--paw-primary),
    0 17px 0 -0.5px color-mix(in srgb, var(--paw-primary) 60%, #ff4d8d),
    -15px 9px 0 0 var(--paw-primary),
    -15px -9px 0 -0.5px color-mix(in srgb, var(--paw-primary) 70%, #22c3ee);
}
.feedback button[data-pop="up"] svg { animation: paw-thumb-up 620ms var(--paw-spring); }
.feedback button[data-pop="down"] svg { animation: paw-thumb-down 620ms var(--paw-spring); }
.feedback button[data-pop]::before { animation: paw-ring 560ms var(--paw-ease); }
.feedback button[data-pop="up"]::after { animation: paw-sparks 640ms var(--paw-ease); }
@keyframes paw-thumb-up {
  0% { transform: none; }
  25% { transform: scale(0.72) rotate(8deg); }
  55% { transform: scale(1.32) rotate(-16deg) translateY(-2px); }
  100% { transform: none; }
}
@keyframes paw-thumb-down {
  0% { transform: none; }
  25% { transform: scale(0.78) rotate(-6deg); }
  55% { transform: scale(1.2) rotate(14deg) translateY(2px); }
  75% { transform: scale(0.96) rotate(-4deg); }
  100% { transform: none; }
}
@keyframes paw-ring {
  0% { opacity: 0.55; transform: scale(0.6); }
  100% { opacity: 0; transform: scale(1.55); }
}
@keyframes paw-sparks {
  0% { opacity: 1; transform: scale(0.3) rotate(0deg); }
  70% { opacity: 1; }
  100% { opacity: 0; transform: scale(1.1) rotate(24deg); }
}

.retry {
  align-self: flex-start;
  margin-top: 2px;
  padding: 5px 12px;
  border-radius: 9px;
  border: 1px solid var(--paw-border-strong);
  background: transparent;
  color: var(--paw-text);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

/* ---------- starters ---------- */

/* Keep the suggestions and composer together while the transcript scrolls. */
.composer-footer {
  display: flex;
  flex-direction: column;
  max-height: 65%;
  min-height: 0;
}
.composer-footer > :not(.suggestions) { flex: none; }
/* Folded while a reply is written, so the transcript gets the room; unfolds with the next set. */
.suggestions {
  display: grid;
  grid-template-rows: 1fr;
  min-height: 0;
  transition: grid-template-rows 280ms var(--paw-ease), opacity 220ms ease;
}
.suggestions[data-folded="true"] { grid-template-rows: 0fr; opacity: 0; pointer-events: none; }
.suggestions-inner {
  max-height: min(128px, 24vh);
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.tray[hidden] { display: none; }
.tray {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 8px;
  padding: 3px 12px 5px;
}
.tray--clarify .starter { border-style: dashed; }
/* Follow-ups lead the eye: filled with the accent tint rather than outlined. */
.tray--follow .starter { background: color-mix(in srgb, var(--paw-primary) 9%, transparent); }
.tray:empty { display: none; }
.starter {
  max-width: 100%;
  overflow-wrap: anywhere;
  padding: 7px 12px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--paw-primary) 35%, var(--paw-border));
  background: transparent;
  color: color-mix(in srgb, var(--paw-primary) 60%, var(--paw-text));
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  text-align: left;
  animation: paw-chip 320ms var(--paw-ease) both;
  animation-delay: calc(var(--i, 0) * 60ms + 120ms);
  transition: background-color 150ms ease, color 150ms ease, transform 150ms var(--paw-ease);
}
.starter:disabled { opacity: 0.6; cursor: wait; }
.starter:enabled:active { transform: scale(0.97); }
.starter:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; }
@media (hover: hover) and (pointer: fine) {
  .starter:enabled:hover { background: var(--paw-primary); color: var(--paw-on-primary); border-color: var(--paw-primary); }
}

/* ---------- confidence and knowledge gaps ---------- */

.confidence {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px 3px 6px;
  border-radius: 999px;
  font-size: 11.5px;
  color: var(--paw-muted);
  background: var(--paw-surface-alt);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.confidence-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--paw-good);
}
.confidence[data-level="mid"] .confidence-dot { background: color-mix(in srgb, var(--paw-good) 45%, var(--paw-warn)); }
.confidence[data-level="low"] .confidence-dot { background: var(--paw-warn); }
.stopped-note { margin-top: 4px; font-size: 12px; color: var(--paw-muted); }
.reasons { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; animation: paw-fade 200ms ease both; }
.reasons-label { flex-basis: 100%; font-size: 12px; color: var(--paw-muted); }
.reasons button {
  padding: 4px 10px;
  border: 1px solid var(--paw-border-strong);
  border-radius: 999px;
  background: transparent;
  color: var(--paw-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.reasons button[aria-pressed="true"] {
  border-color: var(--paw-primary);
  background: color-mix(in srgb, var(--paw-primary) 13%, transparent);
}
.reasons button:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; }
@media (hover: hover) and (pointer: fine) {
  .reasons button:hover { background: var(--paw-surface-alt); }
}

.gap-note {
  margin-top: 6px;
  padding: 6px 10px;
  border-radius: 10px;
  font-size: 12px;
  color: color-mix(in srgb, var(--paw-warn) 80%, var(--paw-text));
  background: color-mix(in srgb, var(--paw-warn) 12%, transparent);
  animation: paw-fade 300ms ease 120ms both;
}

/* ---------- asking for a person after a declined answer ---------- */

.contact { margin-top: 6px; animation: paw-fade 300ms ease 120ms both; }
.contact button {
  padding: 6px 12px;
  border-radius: 9px;
  border: 1px solid var(--paw-border-strong);
  background: transparent;
  color: var(--paw-text);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.contact button:disabled { opacity: 0.6; cursor: wait; }
.contact button:focus-visible, .contact a:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; }
.contact .contact-send {
  border-color: var(--paw-primary);
  background: var(--paw-primary);
  color: var(--paw-on-primary);
}
.contact-form {
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--paw-border-strong);
  border-radius: 12px;
  background: var(--paw-surface-alt);
}
.contact-form label { display: grid; gap: 4px; min-width: 0; }
.contact-label { font-size: 12px; color: var(--paw-muted); }
.contact-form input, .contact-form textarea {
  box-sizing: border-box;
  width: 100%;
  padding: 7px 10px;
  border: 1px solid var(--paw-border-strong);
  border-radius: 9px;
  background: var(--paw-surface);
  color: var(--paw-text);
  font: inherit;
  /* 16px keeps iOS from zooming the page when the field gets focus. */
  font-size: 16px;
  resize: vertical;
}
@media (hover: hover) and (pointer: fine) {
  .contact-form input, .contact-form textarea { font-size: 13.5px; }
}
.contact-form input:focus-visible, .contact-form textarea:focus-visible {
  outline: 2px solid var(--paw-primary);
  outline-offset: 1px;
}
.contact-form input::placeholder { color: var(--paw-faint); }
.contact-notice, .contact-error { margin: 0; font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.contact-notice { color: var(--paw-muted); }
.contact-notice a { color: inherit; text-decoration: underline; }
.contact-error { color: color-mix(in srgb, var(--paw-warn) 80%, var(--paw-text)); }
.contact-error:empty { display: none; }
.contact-actions { display: flex; justify-content: flex-end; gap: 8px; }
.contact-sent { font-size: 12.5px; color: var(--paw-muted); }

/* ---------- inline mode: fills its container, always open, no launcher ---------- */

.root[data-mode="inline"] {
  position: static;
  z-index: auto;
  height: 100%;
  display: block;
  pointer-events: auto;
}
.root[data-mode="inline"] .panel {
  width: 100%;
  height: 100%;
  opacity: 1;
  transform: none;
  filter: none;
  visibility: visible;
  pointer-events: auto;
  transition: none;
}

/* ---------- composer ---------- */

.status {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}

.composer {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  margin: 8px 12px 0;
  padding: 6px 6px 6px 14px;
  border: 1px solid var(--paw-border-strong);
  border-radius: 16px;
  background: var(--paw-surface-alt);
  transition: border-color 150ms ease, box-shadow 200ms ease;
}
.composer:focus-within {
  border-color: color-mix(in srgb, var(--paw-primary) 60%, transparent);
  box-shadow: 0 0 0 4px color-mix(in srgb, var(--paw-primary) 14%, transparent);
}
.composer textarea {
  flex: 1;
  min-height: 34px;
  max-height: 120px;
  padding: 7px 0;
  border: none;
  outline: none;
  resize: none;
  background: transparent;
  color: var(--paw-text);
  font: inherit;
  font-size: 14px;
  line-height: 1.45;
}
.composer textarea::placeholder { color: var(--paw-faint); }
.send {
  flex: none;
  width: 34px;
  height: 34px;
  border: none;
  border-radius: 11px;
  background: var(--paw-primary);
  color: var(--paw-on-primary);
  cursor: pointer;
  display: grid;
  place-items: center;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22);
  transition: opacity 150ms ease, transform 150ms var(--paw-ease);
}
.send:active { transform: scale(0.92); }
.send:disabled { opacity: 0.35; cursor: default; transform: none; }
.send:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; }

.branding {
  padding: 8px 0 10px;
  text-align: center;
  font-size: 11px;
  color: var(--paw-faint);
}
/* EmbAId's own brand colours, whatever accent the site chose. */
.branding .brand {
  font-weight: 700;
  text-decoration: none;
  color: oklch(0.485 0.291 264);
  background: linear-gradient(90deg, oklch(0.485 0.291 264), oklch(0.62 0.22 263));
  -webkit-background-clip: text;
  background-clip: text;
  -webkit-text-fill-color: transparent;
  transition: filter 150ms ease;
}
:host([data-theme="dark"]) .branding .brand {
  background-image: linear-gradient(90deg, oklch(0.7 0.17 262), oklch(0.78 0.12 262));
}
.branding .brand:hover { filter: brightness(1.15); }
.branding .brand:focus-visible { outline: 2px solid var(--paw-primary); outline-offset: 2px; border-radius: 3px; }

@media (max-width: 480px) {
  .root[data-position] { right: 12px; left: auto; bottom: 12px; }
  .panel { width: calc(100vw - 24px); height: calc(100dvh - 96px); }
  .resize-handle { display: none; }
  .launcher.mascot { height: min(var(--paw-mascot, 120px), 96px); }
}

@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.001ms !important;
    animation-iteration-count: 1 !important;
  }
  .panel, .panel[data-open="true"] { transform: none; filter: none; transition: opacity 150ms ease, visibility 0s; }
  .orb, .tick { animation: none !important; }
  .fold, .suggestions, .sources-toggle .chev, .thought::details-content { transition: none; }
  .feedback button svg { transition: none; transform: none !important; }
}
`;

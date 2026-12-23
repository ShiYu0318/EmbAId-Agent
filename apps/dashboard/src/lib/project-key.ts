"use client";

import { useCallback, useSyncExternalStore } from "react";

// Holds the publishable key the user deployed on /embed, which unlocks the
// dashboard's floating bot.
export type KeyScope = "embed";

const KEY_CHANGE_EVENT = "embaid:project-key-change";

function storageKey(projectId: string, scope: KeyScope): string {
  return `embaid.${scope}.${projectId}`;
}

function subscribe(callback: () => void): () => void {
  window.addEventListener("storage", callback);
  window.addEventListener(KEY_CHANGE_EVENT, callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener(KEY_CHANGE_EVENT, callback);
  };
}

/** The key as stored right now, for code that waited and may hold an older render's value. */
export function readProjectKey(projectId: string, scope: KeyScope = "embed"): string | null {
  return window.localStorage.getItem(storageKey(projectId, scope));
}

export function useProjectKey(
  projectId: string | null,
  scope: KeyScope = "embed",
): {
  key: string | null;
  setKey: (value: string) => void;
  clearKey: (expected?: string) => boolean;
} {
  const key = useSyncExternalStore(
    subscribe,
    () => (projectId ? readProjectKey(projectId, scope) : null),
    () => null,
  );

  const setKey = useCallback(
    (value: string) => {
      if (!projectId) return;
      const trimmed = value.trim();
      window.localStorage.setItem(storageKey(projectId, scope), trimmed);
      window.dispatchEvent(new Event(KEY_CHANGE_EVENT));
    },
    [projectId, scope],
  );

  const clearKey = useCallback((expected?: string) => {
    if (!projectId) return false;
    const storage = storageKey(projectId, scope);
    if (expected !== undefined && window.localStorage.getItem(storage) !== expected) return false;
    window.localStorage.removeItem(storage);
    window.dispatchEvent(new Event(KEY_CHANGE_EVENT));
    return true;
  }, [projectId, scope]);

  return { key, setKey, clearKey };
}

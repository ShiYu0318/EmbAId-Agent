"use client";

import { useCallback } from "react";

import { ApiError } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/context";
import { refreshLaunchStatus } from "@/lib/launch";
import { useProjectKey } from "@/lib/project-key";

function isGone(error: unknown) {
  return error instanceof ApiError && (error.status === 401 || error.status === 403 || error.status === 404);
}

/**
 * The publishable key the setup flow tests with and deploys. It is minted on first use,
 * restricted to the dashboard and the site's own origin, and remembered like a key
 * deployed from the embed page, so both screens show the same snippet.
 */
export function useSetupKey(projectId: string, keyName: string) {
  const { api } = useAuth();
  const { key, setKey, clearKey } = useProjectKey(projectId);

  const ensure = useCallback(
    async (origins: (string | null)[]): Promise<string> => {
      const wanted = [...new Set([window.location.origin, ...origins.filter((o): o is string => Boolean(o))])];
      if (key) {
        try {
          const info = await api.apiKeys.verifyPublishable(projectId, key);
          const missing = wanted.filter((origin) => !info.allowed_origins.includes(origin));
          // An empty list already allows every origin; adding to it would narrow the key.
          if (info.allowed_origins.length > 0 && missing.length > 0) {
            await api.apiKeys.update(projectId, info.id, { allowed_origins: [...info.allowed_origins, ...missing] });
            refreshLaunchStatus(projectId);
          }
          return key;
        } catch (err) {
          if (!isGone(err)) throw err;
          clearKey(key);
        }
      }
      const created = await api.apiKeys.create(projectId, {
        type: "publishable",
        name: keyName,
        allowed_origins: wanted,
      });
      setKey(created.key);
      refreshLaunchStatus(projectId);
      return created.key;
    },
    [api, projectId, key, keyName, setKey, clearKey],
  );

  return { key, ensure };
}

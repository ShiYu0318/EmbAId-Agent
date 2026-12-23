"use client";

import { useState } from "react";

import { Button, Dialog, Field, InlineError, Input } from "@/components/ui";
import { errorMessage } from "@/lib/hooks";
import { useAuth } from "@/lib/auth/context";
import { useI18n } from "@/lib/i18n";
import { normalizeSiteUrl, setupHref, siteOrigin } from "@/lib/setup";
import { DEFAULT_CRAWL_PAGES } from "@/app/(app)/knowledge/crawl-progress";
import { useProjects } from "@/lib/project-context";

/**
 * Step one of the setup flow: a name and, optionally, the website to learn from.
 * With an address the crawl starts at once and the user lands on the try step.
 */
export function ProjectWizard({ onClose, onCreated }: { onClose: () => void; onCreated?: (next: string) => void }) {
  const { t, locale } = useI18n();
  const { create, rename } = useProjects();
  const { api } = useAuth();

  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const origin = siteOrigin(url);
  const urlInvalid = url.trim() !== "" && !origin;
  const [busy, setBusy] = useState(false);
  // Set once the project exists, so retrying a failed crawl never creates a second project.
  const [created, setCreated] = useState<{ id: string; name: string } | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    if (!name.trim() || urlInvalid || busy) return;
    setBusy(true);
    setError(null);
    try {
      const wanted = name.trim();
      let projectId: string;
      if (created) {
        projectId = created.id;
        // A retry may come with a corrected name: apply it rather than keep the first one.
        if (created.name !== wanted) await rename(projectId, wanted);
      } else {
        projectId = (await create({ name: wanted, default_locale: locale })).id;
      }
      setCreated({ id: projectId, name: wanted });
      if (origin) {
        const address = normalizeSiteUrl(url) as string;
        await api.sources.create(projectId, { type: "url_crawl", config: { url: address, max_pages: DEFAULT_CRAWL_PAGES } });
      }
      onCreated?.(setupHref(origin ? 2 : 1));
      onClose();
    } catch (err) {
      setError(errorMessage(t, err));
      setBusy(false);
    }
  }

  return (
    <Dialog
      title={t("project.newProject")}
      onClose={onClose}
      closeLabel={t("common.close")}
      footer={
        <>
          <Button onClick={onClose}>{t("common.cancel")}</Button>
          <Button variant="primary" loading={busy} disabled={!name.trim() || urlInvalid} onClick={() => void submit()}>
            {t("project.createCta")}
          </Button>
        </>
      }
    >
      <Field label={t("project.projectName")}>
        <Input
          autoFocus
          value={name}
          placeholder={t("project.projectNamePlaceholder")}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void submit();
          }}
        />
      </Field>
      <Field
        label={t("project.siteUrl")}
        htmlFor="wizard-url"
        hint={t("project.siteUrlHint")}
        error={urlInvalid ? <span role="alert">{t("project.siteUrlInvalid")}</span> : undefined}
      >
        <Input
          id="wizard-url"
          inputMode="url"
          value={url}
          placeholder="https://www.example.edu"
          aria-invalid={urlInvalid}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void submit();
          }}
        />
      </Field>

      {error && <InlineError>{error}</InlineError>}
    </Dialog>
  );
}

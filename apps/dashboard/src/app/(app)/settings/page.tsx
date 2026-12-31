"use client";

import { useEffect, useState } from "react";

import { PageHeader } from "@/components/page";
import { useI18n, type TranslateFn } from "@/lib/i18n";
import { useProjects } from "@/lib/project-context";
import {
  AppearanceSection,
  OrganizationSection,
  PasswordSection,
  ProfileSection,
} from "./account-sections";
import {
  AnswersSection,
  DangerSection,
  DataSection,
  GeneralSection,
  ModelSection,
  RetrievalSection,
} from "./project-sections";
import { Webhooks } from "./webhooks";

const PROJECT_SECTIONS = ["general", "model", "answers", "retrieval", "data", "webhooks", "danger"] as const;
const ACCOUNT_SECTIONS = ["profile", "password", "organization", "appearance"] as const;
type Section = (typeof PROJECT_SECTIONS)[number] | (typeof ACCOUNT_SECTIONS)[number];
const ALL: readonly string[] = [...PROJECT_SECTIONS, ...ACCOUNT_SECTIONS];

function sectionFromHash(): Section | null {
  const hash = typeof window === "undefined" ? "" : window.location.hash.slice(1);
  return ALL.includes(hash) ? (hash as Section) : null;
}

function SectionBody({ section, t }: { section: Section; t: TranslateFn }) {
  const { current } = useProjects();
  switch (section) {
    case "profile":
      return <ProfileSection t={t} />;
    case "password":
      return <PasswordSection t={t} />;
    case "organization":
      return <OrganizationSection t={t} />;
    case "appearance":
      return <AppearanceSection t={t} />;
  }
  if (!current) return <p className="set-empty">{t("settings.noProject")}</p>;
  // Keyed on the project so switching projects resets every draft.
  switch (section) {
    case "general":
      return <GeneralSection key={current.id} project={current} t={t} />;
    case "model":
      return <ModelSection key={current.id} project={current} t={t} />;
    case "answers":
      return <AnswersSection key={current.id} project={current} t={t} />;
    case "retrieval":
      return <RetrievalSection key={current.id} project={current} t={t} />;
    case "data":
      return <DataSection key={current.id} project={current} t={t} />;
    case "webhooks":
      return <Webhooks key={current.id} projectId={current.id} />;
    case "danger":
      return <DangerSection key={current.id} project={current} t={t} />;
  }
}

export default function SettingsPage() {
  const { t } = useI18n();
  const { current } = useProjects();
  // Null until the hash is read, so a deep link never flashes the general section first.
  const [section, setSection] = useState<Section | null>(null);

  useEffect(() => {
    const sync = () => setSection((prev) => sectionFromHash() ?? prev ?? "general");
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  const go = (next: Section) => {
    setSection(next);
    window.history.replaceState(null, "", `#${next}`);
  };

  const group = (title: string, items: readonly Section[], note?: string) => (
    <div className="set-nav__group">
      <span className="set-nav__heading">{title}</span>
      {note ? <span className="set-nav__note">{note}</span> : null}
      {items.map((item) => (
        <button
          key={item}
          type="button"
          className={item === "danger" ? "set-nav__item set-nav__item--danger" : "set-nav__item"}
          aria-current={section === item ? "page" : undefined}
          onClick={() => go(item)}
        >
          {t(`settings.nav_${item}`)}
        </button>
      ))}
    </div>
  );

  return (
    <>
      <PageHeader title={t("settings.title")} subtitle={t("settings.subtitle")} />
      <div className="set-layout">
        <nav className="set-nav" aria-label={t("settings.title")}>
          {group(t("settings.groupProject"), PROJECT_SECTIONS, current?.name)}
          {group(t("settings.groupAccount"), ACCOUNT_SECTIONS)}
        </nav>
        <div className="set-main">
          {section ? <SectionBody section={section} t={t} /> : null}
        </div>
      </div>
    </>
  );
}

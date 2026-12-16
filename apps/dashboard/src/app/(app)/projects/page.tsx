"use client";

import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { Sparkline } from "@/components/motion";
import { PageHeader, NEW_PROJECT_EVENT } from "@/components/page";
import { projectInitial } from "@/components/project-switcher";
import { Button, Input, Select, SkeletonCards, StateBlock } from "@/components/ui";
import type { Project } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/context";
import { formatNumber, formatPercent } from "@/lib/format";
import { useAsyncData } from "@/lib/hooks";
import { useI18n, type Locale, type TranslateFn } from "@/lib/i18n";
import { useProjects } from "@/lib/project-context";
import { sortProjects, type ProjectSort } from "@/lib/projects";

const ACTIVITY_DAYS = 14;

function ProjectCard({
  project,
  current,
  onOpen,
  t,
  locale,
}: {
  project: Project;
  current: boolean;
  onOpen: () => void;
  t: TranslateFn;
  locale: Locale;
}) {
  const { api } = useAuth();
  const { data, loading } = useAsyncData(
    () => api.analytics.get(project.id, ACTIVITY_DAYS, false),
    [project.id],
  );
  const active = (data?.conversations ?? 0) > 0;
  const created = new Date(project.created_at).toLocaleDateString(locale, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });

  return (
    <button
      type="button"
      className="project-card"
      aria-current={current ? "true" : undefined}
      onClick={onOpen}
    >
      <span className="project-card__head">
        <span className="project-card__mark" aria-hidden>
          {projectInitial(project.name)}
        </span>
        <span className="project-card__title">
          <span className="project-card__name">{project.name}</span>
          <span className="project-card__model">{project.chat_model}</span>
        </span>
        <span className={active ? "project-card__state is-active" : "project-card__state"}>
          {loading ? "…" : active ? t("projects.active") : t("projects.quiet")}
        </span>
      </span>

      <span className="project-card__stats">
        <span>
          <strong>{data ? formatNumber(data.conversations, locale) : "–"}</strong>
          {t("projects.conversations", { days: ACTIVITY_DAYS })}
        </span>
        <span>
          <strong>
            {data && data.questions > 0 ? formatPercent(data.refusal_rate, locale) : "–"}
          </strong>
          {t("projects.refusalRate")}
        </span>
      </span>

      <span className="project-card__trend">
        {data && data.conversations > 0 ? (
          <Sparkline
            values={data.conversations_by_day.map((point) => point.value)}
            label={t("projects.trend")}
          />
        ) : (
          <span className="project-card__hint">{t("projects.noTraffic")}</span>
        )}
      </span>

      <span className="project-card__foot">
        {current ? t("projects.current") : t("projects.createdOn", { date: created })}
      </span>
    </button>
  );
}

export default function ProjectsPage() {
  const { t, locale } = useI18n();
  const router = useRouter();
  const { projects, currentId, setCurrentId, loading } = useProjects();
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<ProjectSort>("recent");
  const shown = useMemo(() => sortProjects(projects, query, sort), [projects, query, sort]);
  const newProject = () => window.dispatchEvent(new Event(NEW_PROJECT_EVENT));

  return (
    <>
      <PageHeader
        title={t("projects.title")}
        subtitle={t("projects.subtitle", { count: projects.length })}
        actions={
          <Button variant="primary" onClick={newProject}>
            {t("project.newProject")}
          </Button>
        }
      />

      <div className="projects-toolbar">
        <Input
          type="search"
          value={query}
          placeholder={t("projects.search")}
          aria-label={t("projects.search")}
          onChange={(event) => setQuery(event.target.value)}
        />
        <Select
          value={sort}
          aria-label={t("projects.sort")}
          onChange={(event) => setSort(event.target.value as ProjectSort)}
        >
          <option value="recent">{t("projects.sortRecent")}</option>
          <option value="name">{t("projects.sortName")}</option>
        </Select>
      </div>

      {loading ? (
        <SkeletonCards count={3} />
      ) : (
        <div className="project-grid">
          {shown.map((project) => (
            <ProjectCard
              key={project.id}
              project={project}
              current={project.id === currentId}
              t={t}
              locale={locale}
              onOpen={() => {
                setCurrentId(project.id);
                router.push("/");
              }}
            />
          ))}
          {!query && (
            <button type="button" className="project-card project-card--new" onClick={newProject}>
              <span className="project-card__plus" aria-hidden>
                +
              </span>
              <span className="project-card__name">{t("project.newProject")}</span>
              <span className="project-card__hint">{t("projects.newHint")}</span>
            </button>
          )}
          {query && shown.length === 0 && (
            <StateBlock title={t("projects.noMatch")} text={t("projects.noMatchHint")} />
          )}
        </div>
      )}
    </>
  );
}

"use client";

import Link from "next/link";
import { useEffect, useId, useMemo, useRef, useState } from "react";

import { useAnchoredStyle } from "@/lib/anchored";
import { useI18n } from "@/lib/i18n";
import { useProjects } from "@/lib/project-context";

export function projectInitial(name: string): string {
  return (name.trim().charAt(0) || "?").toUpperCase();
}

/** The sidebar's scope switcher: the current project, and a searchable list of the others. */
export function ProjectSwitcher({ onNew, collapsed = false }: { onNew: () => void; collapsed?: boolean }) {
  const { t } = useI18n();
  const { projects, current, currentId, setCurrentId, loading } = useProjects();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const panelStyle = useAnchoredStyle(trigger, open, collapsed ? "beside" : "below", collapsed ? 260 : 0);
  const listId = useId();

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return needle ? projects.filter((p) => p.name.toLowerCase().includes(needle)) : projects;
  }, [projects, query]);

  useEffect(() => {
    if (!open) return;
    search.current?.focus();
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const close = () => {
    setOpen(false);
    setQuery("");
  };

  return (
    <div className="switcher" ref={root}>
      <button
        ref={trigger}
        type="button"
        className="switcher__trigger"
        title={collapsed ? current?.name : undefined}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={t("project.picker")}
        onClick={() => (open ? close() : setOpen(true))}
      >
        <span className="switcher__mark" aria-hidden>
          {current ? projectInitial(current.name) : "+"}
        </span>
        <span className="switcher__name">{current?.name ?? t(loading ? "common.loading" : "project.noProjects")}</span>
        <svg className="switcher__chevron" viewBox="0 0 16 16" width="14" height="14" aria-hidden>
          <path d="m5 6 3-3 3 3M5 10l3 3 3-3" fill="none" stroke="currentColor" strokeWidth="1.5" />
        </svg>
      </button>

      {open && (
        <div className="switcher__panel" style={panelStyle} role="dialog" aria-label={t("project.picker")}>
          <input
            ref={search}
            className="switcher__search"
            type="search"
            value={query}
            placeholder={t("projects.search")}
            aria-controls={listId}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && matches[0]) {
                setCurrentId(matches[0].id);
                close();
              }
            }}
          />
          <ul className="switcher__list" id={listId}>
            {matches.map((project) => (
              <li key={project.id}>
                <button
                  type="button"
                  className="switcher__item"
                  aria-current={project.id === currentId ? "true" : undefined}
                  onClick={() => {
                    setCurrentId(project.id);
                    close();
                  }}
                >
                  <span className="switcher__mark switcher__mark--small" aria-hidden>
                    {projectInitial(project.name)}
                  </span>
                  <span className="switcher__name">{project.name}</span>
                  {project.id === currentId && (
                    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden>
                      <path d="m3.5 8.5 3 3 6-7" fill="none" stroke="currentColor" strokeWidth="1.6" />
                    </svg>
                  )}
                </button>
              </li>
            ))}
            {matches.length === 0 && <li className="switcher__empty">{t("projects.noMatch")}</li>}
          </ul>
          <div className="switcher__foot">
            <Link href="/projects" className="switcher__action" onClick={close}>
              {t("projects.viewAll")}
            </Link>
            <button
              type="button"
              className="switcher__action"
              onClick={() => {
                close();
                onNew();
              }}
            >
              {t("project.newProject")}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

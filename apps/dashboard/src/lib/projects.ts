import type { Project } from "@/lib/api/types";

export type ProjectSort = "recent" | "name";

/** The projects overview's list: filtered by name, newest first or alphabetical. */
export function sortProjects(projects: Project[], query: string, sort: ProjectSort): Project[] {
  const needle = query.trim().toLowerCase();
  const matches = needle
    ? projects.filter((project) => project.name.toLowerCase().includes(needle))
    : [...projects];
  return matches.sort((a, b) =>
    sort === "name" ? a.name.localeCompare(b.name) : b.created_at.localeCompare(a.created_at),
  );
}

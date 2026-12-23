import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectSwitcher } from "./project-switcher";
import { sortProjects } from "@/lib/projects";
import type { Project } from "@/lib/api/types";
import { I18nProvider } from "@/lib/i18n";

const state = vi.hoisted(() => ({ setCurrentId: vi.fn(), currentId: "p1", loading: false }));

function project(id: string, name: string, created_at: string): Project {
  return { id, name, created_at } as Project;
}

const projects = [
  project("p1", "中央資工", "2026-12-01T00:00:00Z"),
  project("p2", "光年書店", "2026-12-10T00:00:00Z"),
  project("p3", "Acme Support", "2026-11-01T00:00:00Z"),
];

vi.mock("@/lib/project-context", () => ({
  useProjects: () => ({
    projects,
    current: projects.find((p) => p.id === state.currentId) ?? null,
    currentId: state.currentId,
    setCurrentId: state.setCurrentId,
    loading: state.loading,
  }),
}));
vi.mock("next/link", () => ({
  default: ({ children, href, ...rest }: { children: React.ReactNode; href: string }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

beforeEach(() => {
  state.setCurrentId.mockReset();
  window.localStorage.setItem("embaid.locale", "en");
});

describe("project switcher", () => {
  it("does not claim there are no projects while they load", () => {
    Object.assign(state, { currentId: "", loading: true });
    const view = <I18nProvider><ProjectSwitcher onNew={vi.fn()} /></I18nProvider>;
    const { rerender } = render(view);
    expect(screen.queryByText("You don't have any projects yet.")).toBeNull();
    state.loading = false;
    rerender(<I18nProvider><ProjectSwitcher onNew={vi.fn()} /></I18nProvider>);
    expect(screen.getByText("You don't have any projects yet.")).toBeInTheDocument();
    state.currentId = "p1";
  });

  it("opens a searchable list and switches to the picked project", () => {
    render(
      <I18nProvider>
        <ProjectSwitcher onNew={vi.fn()} />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Select project" }));
    fireEvent.change(screen.getByPlaceholderText("Search projects…"), {
      target: { value: "光年" },
    });

    expect(screen.queryByRole("button", { name: /Acme Support/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /光年書店/ }));

    expect(state.setCurrentId).toHaveBeenCalledWith("p2");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("links to every project and starts a new one", () => {
    const onNew = vi.fn();
    render(
      <I18nProvider>
        <ProjectSwitcher onNew={onNew} />
      </I18nProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Select project" }));
    expect(screen.getByRole("link", { name: "All projects" })).toHaveAttribute("href", "/projects");
    fireEvent.click(screen.getByRole("button", { name: "New project" }));

    expect(onNew).toHaveBeenCalled();
  });
});

describe("projects overview order", () => {
  it("lists the newest first, or by name, and filters by the search", () => {
    expect(sortProjects(projects, "", "recent").map((p) => p.id)).toEqual(["p2", "p1", "p3"]);
    expect(sortProjects(projects, "", "name").map((p) => p.name)[0]).toBe("Acme Support");
    expect(sortProjects(projects, "acme", "recent").map((p) => p.id)).toEqual(["p3"]);
  });
});

"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
} from "react";

import {
  IconBook,
  IconChart,
  IconChat,
  IconChevronUp,
  IconFlag,
  IconCheck,
  IconGap,
  IconInbox,
  IconGrid,
  IconKey,
  IconLogOut,
  IconMenu,
  IconMoon,
  IconSettings,
  IconSparkle,
  IconSun,
  IconTranslate,
} from "@/components/icons";
import { CommandPalette, type Command } from "@/components/command-palette";
import { DashboardBot } from "@/components/dashboard-bot";
import { OnboardingBar } from "@/components/onboarding-bar";
import { NEW_PROJECT_EVENT } from "@/components/page";
import { ProjectSwitcher } from "@/components/project-switcher";
import { ProjectWizard } from "@/components/project-wizard";
import { LoadingBlock } from "@/components/ui";
import { useAnchoredStyle } from "@/lib/anchored";
import { useAuth } from "@/lib/auth/context";
import { LOCALE_LABELS, LOCALES, useI18n } from "@/lib/i18n";
import { isNavItemActive } from "@/lib/nav";
import { useProjects } from "@/lib/project-context";
import { useTheme } from "@/lib/theme";

interface NavItem {
  href: string;
  labelKey: string;
  icon: ReactNode;
}

const NAV: { sectionKey: string; items: NavItem[] }[] = [
  {
    sectionKey: "nav.sectionMain",
    items: [
      { href: "/projects", labelKey: "nav.projects", icon: <IconGrid size={17} /> },
      { href: "/setup", labelKey: "nav.setup", icon: <IconFlag size={17} /> },
      { href: "/", labelKey: "nav.overview", icon: <IconChart size={17} /> },
      { href: "/knowledge", labelKey: "nav.knowledge", icon: <IconBook size={17} /> },
    ],
  },
  {
    sectionKey: "nav.sectionInsight",
    items: [
      { href: "/conversations", labelKey: "nav.conversations", icon: <IconChat size={17} /> },
      { href: "/contact-requests", labelKey: "nav.contactRequests", icon: <IconInbox size={17} /> },
      { href: "/knowledge-gaps", labelKey: "nav.knowledgeGaps", icon: <IconGap size={17} /> },
      { href: "/quality", labelKey: "nav.quality", icon: <IconCheck size={17} /> },
      { href: "/analytics", labelKey: "nav.analytics", icon: <IconChart size={17} /> },
    ],
  },
  {
    sectionKey: "nav.sectionConfig",
    items: [
      { href: "/widget", labelKey: "nav.widgetStudio", icon: <IconSparkle size={17} /> },
      { href: "/embed", labelKey: "nav.embed", icon: <IconKey size={17} /> },
      { href: "/settings", labelKey: "nav.settings", icon: <IconSettings size={17} /> },
    ],
  },
];

const MIN_WIDTH = 240;
const MAX_WIDTH = 480;
const DEFAULT_WIDTH = 300;
const WIDTH_KEY = "embaid.sidebar.width.v2";

// Roughly a 1:5 split — the sidebar takes about one sixth of the viewport.
function proportionalWidth(): number {
  if (typeof window === "undefined") return DEFAULT_WIDTH;
  return Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, Math.round(window.innerWidth / 6)));
}
const COLLAPSED_KEY = "embaid.sidebar.collapsed";

function AccountMenu({ collapsed, onLogout }: { collapsed: boolean; onLogout: () => void }) {
  const { user } = useAuth();
  const { t, locale, setLocale } = useI18n();
  const { theme, toggle } = useTheme();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const panelStyle = useAnchoredStyle(trigger, open, collapsed ? "beside" : "above", 220);

  const name = user?.display_name?.trim() || user?.email || "";
  const initial = (name.charAt(0) || "?").toUpperCase();
  const avatar = user?.avatar_url ?? null;

  useEffect(() => {
    if (!open) return;
    root.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    const onPointer = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      trigger.current?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const cycleLocale = () => {
    const index = LOCALES.indexOf(locale);
    setLocale(LOCALES[(index + 1) % LOCALES.length]);
  };

  // Arrow keys move between items, as in any menu.
  const onMenuKey = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>("[role=menuitem]")];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const step = event.key === "ArrowDown" ? 1 : -1;
    items[(at + step + items.length) % items.length]?.focus();
  };

  return (
    <div className="app-account" ref={root}>
      <button
        ref={trigger}
        type="button"
        className="app-account__trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={t("nav.account")}
        title={collapsed ? name : undefined}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="app-account__avatar" aria-hidden>
          {avatar ? <img src={avatar} alt="" referrerPolicy="no-referrer" /> : initial}
        </span>
        <span className="app-account__name">{name}</span>
        <IconChevronUp className="app-account__chevron" size={14} aria-hidden />
      </button>

      {open && (
        <div id={menuId} className="app-account__menu" role="menu" style={panelStyle} onKeyDown={onMenuKey}>
          <div className="app-account__who" aria-hidden>
            <b>{user?.display_name?.trim() || name}</b>
            {user?.display_name?.trim() ? <small>{user.email}</small> : null}
          </div>
          <button type="button" role="menuitem" className="app-account__item" onClick={toggle}>
            {theme === "dark" ? <IconSun size={16} /> : <IconMoon size={16} />}
            <span>{t("nav.theme")}</span>
            <em>{theme === "dark" ? t("nav.themeDark") : t("nav.themeLight")}</em>
          </button>
          <button type="button" role="menuitem" className="app-account__item" onClick={cycleLocale}>
            <IconTranslate size={16} />
            <span>{t("nav.language")}</span>
            <em>{LOCALE_LABELS[locale]}</em>
          </button>
          <hr />
          <button type="button" role="menuitem" className="app-account__item" onClick={onLogout}>
            <IconLogOut size={16} />
            <span>{t("auth.logout")}</span>
          </button>
        </div>
      )}
    </div>
  );
}

export default function AppLayout({ children }: { children: ReactNode }) {
  const { ready, user, logout } = useAuth();
  const signedOut = useRef(false);
  const { t, locale, setLocale } = useI18n();
  const { projects, current, currentId, setCurrentId } = useProjects();
  const { toggle: toggleTheme } = useTheme();
  const [wizardOpen, setWizardOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  const [collapsed, setCollapsed] = useState(false);
  const [dragging, setDragging] = useState(false);
  const widthRef = useRef(DEFAULT_WIDTH);
  const asideRef = useRef<HTMLElement>(null);
  const pathname = usePathname();
  const router = useRouter();

  // Signing out on purpose goes to a plain login page; losing the session sends the user
  // back to where they were once they sign in again.
  useEffect(() => {
    if (!ready || user) return;
    if (signedOut.current) {
      router.replace("/login");
      return;
    }
    const here = window.location.pathname + window.location.search;
    router.replace(here === "/" ? "/login" : `/login?next=${encodeURIComponent(here)}`);
  }, [ready, user, router]);

  useEffect(() => {
    const open = () => setWizardOpen(true);
    window.addEventListener(NEW_PROJECT_EVENT, open);
    return () => window.removeEventListener(NEW_PROJECT_EVENT, open);
  }, []);

  useEffect(() => {
    const stored = Number(window.localStorage.getItem(WIDTH_KEY));
    const next =
      Number.isFinite(stored) && stored >= MIN_WIDTH && stored <= MAX_WIDTH
        ? stored
        : proportionalWidth();
    widthRef.current = next;
    setWidth(next);
    setCollapsed(window.localStorage.getItem(COLLAPSED_KEY) === "1");
  }, []);

  useEffect(() => {
    if (!dragging) return;
    const onMove = (event: MouseEvent) => {
      const left = asideRef.current?.getBoundingClientRect().left ?? 0;
      const next = Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, Math.round(event.clientX - left)));
      widthRef.current = next;
      setWidth(next);
    };
    const onUp = () => {
      setDragging(false);
      window.localStorage.setItem(WIDTH_KEY, String(widthRef.current));
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
  }, [dragging]);

  const startResize = useCallback((event: ReactMouseEvent) => {
    event.preventDefault();
    setDragging(true);
  }, []);

  const toggleCollapsed = useCallback(() => {
    setCollapsed((value) => {
      const next = !value;
      window.localStorage.setItem(COLLAPSED_KEY, next ? "1" : "0");
      return next;
    });
  }, []);

  const commands = useMemo<Command[]>(() => {
    const navigate = t("palette.groupNavigate");
    const actions = t("palette.groupActions");
    const list: Command[] = NAV.flatMap((section) =>
      section.items.map((item) => ({
        id: `nav:${item.href}`,
        label: t(item.labelKey),
        group: navigate,
        keywords: item.href,
        icon: item.icon,
        run: () => router.push(item.href),
      })),
    );
    list.push(
      {
        id: "action:new-project",
        label: t("palette.newProject"),
        group: actions,
        keywords: `create project new ${t("palette.newProjectKeywords")}`,
        icon: <span className="palette__glyph">+</span>,
        run: () => setWizardOpen(true),
      },
      {
        id: "action:verify",
        label: t("palette.verifyInstall"),
        group: actions,
        keywords: `install live embed verify ${t("palette.verifyInstallKeywords")}`,
        icon: <IconKey size={17} />,
        run: () => router.push("/embed#verify"),
      },
      {
        id: "action:theme",
        label: t("palette.toggleTheme"),
        group: actions,
        keywords: `dark light theme ${t("palette.toggleThemeKeywords")}`,
        icon: <IconMoon size={17} />,
        run: toggleTheme,
      },
      {
        id: "action:language",
        label: t("palette.toggleLanguage"),
        group: actions,
        keywords: `language locale english 中文 ${t("palette.toggleLanguageKeywords")}`,
        icon: <IconTranslate size={17} />,
        run: () => setLocale(LOCALES[(LOCALES.indexOf(locale) + 1) % LOCALES.length]),
      },
    );
    for (const project of projects) {
      list.push({
        id: `project:${project.id}`,
        label: project.name,
        group: t("palette.groupProjects"),
        hint: project.id === currentId ? t("palette.current") : undefined,
        icon: <span className="palette__glyph">{project.name.slice(0, 1).toUpperCase()}</span>,
        run: () => setCurrentId(project.id),
      });
    }
    return list;
  }, [t, router, projects, currentId, setCurrentId, toggleTheme, setLocale, locale]);

  if (!ready || !user) {
    return (
      <div className="app-loading">
        <LoadingBlock label={t("common.loading")} />
      </div>
    );
  }

  const shellStyle = {
    "--app-sidebar-w": `${collapsed ? 64 : width}px`,
  } as CSSProperties;

  return (
    <div className={dragging ? "app-shell is-dragging" : "app-shell"} style={shellStyle}>
      <aside ref={asideRef} className={collapsed ? "app-sidebar is-collapsed" : "app-sidebar"}>
        <div className="app-sidebar-inner">
          <div className="app-brand">
            <button
              type="button"
              className="app-sidebar-toggle"
              onClick={toggleCollapsed}
              aria-label={collapsed ? t("nav.expandSidebar") : t("nav.collapseSidebar")}
              title={collapsed ? t("nav.expandSidebar") : t("nav.collapseSidebar")}
            >
              <IconMenu size={18} />
            </button>
            <Image className="app-brand-logo" src="/logo-mark.png" alt="" width={22} height={22} priority />
            <span className="app-brand-mark">EmbAId</span>
            <span className="app-brand-sub">Agent</span>
          </div>

          <ProjectSwitcher collapsed={collapsed} onNew={() => setWizardOpen(true)} />

          <button type="button" className="app-search" onClick={() => setPaletteOpen(true)}>
            <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
              <circle cx="11" cy="11" r="7" />
              <path d="m20 20-3.5-3.5" />
            </svg>
            <span>{t("palette.trigger")}</span>
            <kbd>⌘K</kbd>
          </button>

          <nav className="app-nav">
            {NAV.map((section) => (
              <div key={section.sectionKey} className="app-nav-section">
                <span className="app-nav-heading">
                  <span className="app-nav-heading-label">{t(section.sectionKey)}</span>
                </span>
                {section.items.map((item) => {
                  const active = isNavItemActive(pathname, item.href);
                  return (
                    <Link
                      key={item.href}
                      href={item.href}
                      className={active ? "app-nav-link active" : "app-nav-link"}
                      aria-current={active ? "page" : undefined}
                      title={t(item.labelKey)}
                    >
                      {item.icon}
                      <span>{t(item.labelKey)}</span>
                    </Link>
                  );
                })}
              </div>
            ))}
          </nav>

          <AccountMenu collapsed={collapsed} onLogout={() => {
            signedOut.current = true;
            logout();
          }} />
        </div>

        <div
          className="app-sidebar-resize"
          role="separator"
          aria-orientation="vertical"
          aria-label={t("nav.resizeSidebar")}
          onMouseDown={startResize}
        />
      </aside>

      <main className="app-main">
        {current ? <OnboardingBar key={current.id} projectId={current.id} /> : null}
        {children}
      </main>

      {/* Keyed on the project so switching projects resets the conversation and
          re-reads that project's deployed key and widget config. */}
      {/* The setup page carries its own live test widget; a second one would cover it. */}
      {current && pathname !== "/setup" ? <DashboardBot key={current.id} projectId={current.id} /> : null}

      <CommandPalette commands={commands} open={paletteOpen} onOpenChange={setPaletteOpen} />

      {wizardOpen && (
        <ProjectWizard onClose={() => setWizardOpen(false)} onCreated={(next) => router.push(next)} />
      )}
    </div>
  );
}

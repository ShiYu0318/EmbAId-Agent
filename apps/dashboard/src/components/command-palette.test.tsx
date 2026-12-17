import { describe, expect, it } from "vitest";

import { matches, type Command } from "./command-palette";
import en from "@/lib/i18n/messages/en";
import type { LocaleMessages as Messages } from "@/lib/i18n/messages/schema";
import zh from "@/lib/i18n/messages/zh-TW";


// Mirrors how the app layout builds its action commands.
function actions(m: Messages): Command[] {
  const p = m.palette;
  return [
    { id: "theme", label: p.toggleTheme, group: p.groupActions, keywords: `dark light theme ${p.toggleThemeKeywords}`, run: () => {} },
    { id: "language", label: p.toggleLanguage, group: p.groupActions, keywords: `language locale english 中文 ${p.toggleLanguageKeywords}`, run: () => {} },
    { id: "new", label: p.newProject, group: p.groupActions, keywords: `create project new ${p.newProjectKeywords}`, run: () => {} },
    { id: "verify", label: p.verifyInstall, group: p.groupActions, keywords: `install live embed verify ${p.verifyInstallKeywords}`, run: () => {} },
  ];
}

function find(m: Messages, query: string): string[] {
  return actions(m).filter((c) => matches(c, query)).map((c) => c.id);
}

describe("command palette search words", () => {
  it.each([
    ["深色", "theme"],
    ["淺色", "theme"],
    ["暗色", "theme"],
    ["英文", "language"],
    ["新增", "new"],
    ["嵌入", "verify"],
  ])("finds an action from the Chinese word %s", (query, id) => {
    expect(find(zh, query)).toContain(id);
  });

  it("still answers English words in the Chinese UI", () => {
    expect(find(zh, "dark")).toContain("theme");
  });

  it("answers everyday English words in the English UI", () => {
    expect(find(en, "mode")).toContain("theme");
    expect(find(en, "snippet")).toContain("verify");
  });
});

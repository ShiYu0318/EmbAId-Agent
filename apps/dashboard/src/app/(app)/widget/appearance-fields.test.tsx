import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { WidgetConfig } from "@/lib/api/types";
import { createTranslator, I18nProvider } from "@/lib/i18n";
import { DEFAULT_WIDGET_CONFIG } from "@/lib/widget-config";

import { ColorField, ImageUpload, LauncherFields, WindowSizeFields } from "./appearance-fields";

const t = createTranslator("en");

function renderLauncher(config: Partial<WidgetConfig> = {}) {
  const set = vi.fn();
  const upload = vi.fn(async () => "https://api.example/v1/assets/fox.gif");
  window.localStorage.setItem("embaid.locale", "en");
  render(
    <I18nProvider>
      <LauncherFields config={{ ...DEFAULT_WIDGET_CONFIG, ...config }} set={set} upload={upload} t={t} />
    </I18nProvider>,
  );
  return { set, upload };
}

describe("ColorField", () => {
  it("clears an optional colour back to the theme", () => {
    const onChange = vi.fn();
    render(<ColorField label="Background" value="#fdf6e3" onChange={onChange} clearLabel="Follow theme" t={t} />);

    fireEvent.click(screen.getByRole("button", { name: "Follow theme" }));

    expect(onChange).toHaveBeenCalledWith(null);
  });
});

describe("ImageUpload", () => {
  it("uploads the chosen file and shows it", async () => {
    const onChange = vi.fn();
    const upload = vi.fn(async () => "https://api.example/v1/assets/bot.png");
    render(<ImageUpload label="Avatar" value={null} onChange={onChange} upload={upload} t={t} />);

    const file = new File(["x"], "bot.png", { type: "image/png" });
    fireEvent.change(screen.getByLabelText("Upload image for Avatar"), { target: { files: [file] } });

    await waitFor(() => expect(onChange).toHaveBeenCalledWith("https://api.example/v1/assets/bot.png"));
    expect(upload).toHaveBeenCalledWith(file);
  });

  it("shows the server's reason when an upload is refused", async () => {
    const upload = vi.fn(async () => {
      throw new Error("Images are limited to 2 MB.");
    });
    render(<ImageUpload label="Avatar" value={null} onChange={vi.fn()} upload={upload} t={t} />);

    fireEvent.change(screen.getByLabelText("Upload image for Avatar"), {
      target: { files: [new File(["x"], "big.png", { type: "image/png" })] },
    });

    expect(await screen.findByText("Images are limited to 2 MB.")).toBeVisible();
  });

  it("removes the current image", () => {
    const onChange = vi.fn();
    render(<ImageUpload label="Avatar" value="https://x/bot.png" onChange={onChange} upload={vi.fn()} t={t} />);

    fireEvent.click(screen.getByRole("button", { name: "Remove image" }));

    expect(onChange).toHaveBeenCalledWith(null);
  });
});

describe("LauncherFields", () => {
  it("switches between icon, emoji and mascot launchers", () => {
    const { set } = renderLauncher();

    expect(screen.getByRole("radio", { name: "Icon" })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(screen.getByRole("radio", { name: "Emoji" }));
    expect(set).toHaveBeenCalledWith("launcher_kind", "emoji");
  });

  it("picks one of the built-in icons", () => {
    const { set } = renderLauncher();

    fireEvent.click(screen.getByRole("radio", { name: "Sparkle" }));

    expect(set).toHaveBeenCalledWith("launcher_icon", "sparkle");
  });

  it("edits the emoji of an emoji launcher", () => {
    const { set } = renderLauncher({ launcher_kind: "emoji", launcher_emoji: "🦊" });

    fireEvent.change(screen.getByLabelText("Emoji character"), { target: { value: "🐱" } });

    expect(set).toHaveBeenCalledWith("launcher_emoji", "🐱");
  });

  it("uploads a mascot and sizes it", async () => {
    const { set } = renderLauncher({ launcher_kind: "mascot", mascot_url: null });

    fireEvent.change(screen.getByLabelText("Upload image for Mascot image"), {
      target: { files: [new File(["x"], "fox.gif", { type: "image/gif" })] },
    });
    await waitFor(() => expect(set).toHaveBeenCalledWith("mascot_url", "https://api.example/v1/assets/fox.gif"));

    fireEvent.change(screen.getByLabelText("Mascot height"), { target: { value: "180" } });
    expect(set).toHaveBeenCalledWith("mascot_size", 180);
  });
});

describe("WindowSizeFields", () => {
  it("sets the default window size", () => {
    const set = vi.fn();
    render(<WindowSizeFields config={DEFAULT_WIDGET_CONFIG} set={set} t={t} />);

    fireEvent.change(screen.getByLabelText("Window width"), { target: { value: "480" } });

    expect(set).toHaveBeenCalledWith("window_width", 480);
  });
});

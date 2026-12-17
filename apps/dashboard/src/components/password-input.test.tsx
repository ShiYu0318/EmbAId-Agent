import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it } from "vitest";

import { Field, PasswordInput } from "./ui";
import { I18nProvider } from "@/lib/i18n";

function NewPassword() {
  const [value, setValue] = useState("");
  return (
    <I18nProvider>
      <Field label="新密碼" hint="至少 10 個字元">
        <PasswordInput meter value={value} onChange={(event) => setValue(event.target.value)} />
      </Field>
    </I18nProvider>
  );
}

beforeEach(() => {
  window.localStorage.setItem("embaid.locale", "zh-TW");
});

describe("PasswordInput", () => {
  it("is labelled and described by its Field like any other input", () => {
    render(<NewPassword />);
    const input = screen.getByLabelText("新密碼");
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAccessibleDescription("至少 10 個字元");
  });

  it("shows and hides what was typed", () => {
    render(<NewPassword />);
    const input = screen.getByLabelText("新密碼");
    fireEvent.click(screen.getByRole("button", { name: "顯示密碼" }));
    expect(input).toHaveAttribute("type", "text");
    expect(screen.getByRole("button", { name: "隱藏密碼" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "隱藏密碼" }));
    expect(input).toHaveAttribute("type", "password");
  });

  it("warns while Caps Lock is on and forgets it on blur", () => {
    render(<NewPassword />);
    const input = screen.getByLabelText("新密碼");
    fireEvent.keyDown(input, { key: "A", modifierCapsLock: true });
    expect(screen.getByRole("status")).toHaveTextContent("Caps Lock 已開啟");
    fireEvent.blur(input);
    expect(screen.queryByText("Caps Lock 已開啟")).toBeNull();
  });

  it("rates a new password as it is typed", () => {
    render(<NewPassword />);
    const input = screen.getByLabelText("新密碼");
    fireEvent.change(input, { target: { value: "short" } });
    expect(screen.getByText("太短")).toBeInTheDocument();
    fireEvent.change(input, { target: { value: "Lightyear-2026!" } });
    expect(screen.getByText("很強")).toBeInTheDocument();
  });
});

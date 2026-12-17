import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { SplitPane } from "./split-pane";

function pane(id = "studio") {
  return (
    <SplitPane id={id} label="調整欄寬" initial={0.6}>
      <div>Left</div>
      <div>Right</div>
    </SplitPane>
  );
}

beforeEach(() => window.localStorage.clear());

describe("SplitPane", () => {
  it("starts at the initial ratio and exposes it on the separator", () => {
    render(pane());
    const handle = screen.getByRole("separator", { name: "調整欄寬" });
    expect(handle).toHaveAttribute("aria-valuenow", "60");
    expect(handle).toHaveAttribute("aria-orientation", "vertical");
  });

  it("moves with the arrow keys within its bounds and remembers the result", () => {
    const { unmount } = render(pane());
    const handle = screen.getByRole("separator");
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(handle).toHaveAttribute("aria-valuenow", "58");
    fireEvent.keyDown(handle, { key: "End" });
    expect(handle).toHaveAttribute("aria-valuenow", "75");
    unmount();

    render(pane());
    expect(screen.getByRole("separator")).toHaveAttribute("aria-valuenow", "75");
  });

  it("keeps each split's width separately and ignores corrupt storage", () => {
    window.localStorage.setItem("embaid.split.studio", "not-a-number");
    window.localStorage.setItem("embaid.split.other", "0.4");
    render(pane());
    expect(screen.getByRole("separator")).toHaveAttribute("aria-valuenow", "60");
  });

  it("resets to the initial ratio on double click", () => {
    window.localStorage.setItem("embaid.split.studio", "0.3");
    render(pane());
    const handle = screen.getByRole("separator");
    fireEvent.doubleClick(handle);
    expect(handle).toHaveAttribute("aria-valuenow", "60");
  });
});

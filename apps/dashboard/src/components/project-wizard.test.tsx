import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api/errors";
import { I18nProvider } from "@/lib/i18n";

import { ProjectWizard } from "./project-wizard";

const mocks = vi.hoisted(() => ({ create: vi.fn(), rename: vi.fn(), createSource: vi.fn() }));

vi.mock("@/lib/project-context", () => ({ useProjects: () => ({ create: mocks.create, rename: mocks.rename }) }));
vi.mock("@/lib/auth/context", () => ({ useAuth: () => ({ api: { sources: { create: mocks.createSource } } }) }));

function wizard(onCreated = vi.fn()) {
  render(
    <I18nProvider>
      <ProjectWizard onClose={vi.fn()} onCreated={onCreated} />
    </I18nProvider>,
  );
  return onCreated;
}

beforeEach(() => {
  window.localStorage.setItem("embaid.locale", "zh-TW");
  mocks.create.mockReset().mockResolvedValue({ id: "proj_new" });
  mocks.rename.mockReset().mockResolvedValue(undefined);
  mocks.createSource.mockReset();
});

describe("ProjectWizard", () => {
  it("creates the project, starts the crawl and opens the try step", async () => {
    mocks.createSource.mockResolvedValue({});
    const onCreated = wizard();
    fireEvent.change(screen.getByLabelText("專案名稱"), { target: { value: "系辦" } });
    fireEvent.change(screen.getByLabelText("網站網址（選填）"), { target: { value: "www.example.edu" } });
    fireEvent.click(screen.getByRole("button", { name: "建立專案" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("/setup?step=2"));
    expect(mocks.createSource).toHaveBeenCalledWith("proj_new", {
      type: "url_crawl",
      config: { url: "https://www.example.edu/", max_pages: 25 },
    });
  });

  it.each(["en", "zh-TW"])("starts the project in the language of the dashboard (%s)", async (locale) => {
    window.localStorage.setItem("embaid.locale", locale);
    const onCreated = wizard();
    fireEvent.change(screen.getAllByRole("textbox")[0], { target: { value: "Library" } });
    fireEvent.click(screen.getByRole("button", { name: /^(Create project|建立專案)$/ }));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(mocks.create).toHaveBeenCalledWith({ name: "Library", default_locale: locale });
  });

  it("without an address, opens the content step", async () => {
    const onCreated = wizard();
    fireEvent.change(screen.getByLabelText("專案名稱"), { target: { value: "系辦" } });
    fireEvent.click(screen.getByRole("button", { name: "建立專案" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("/setup?step=1"));
    expect(mocks.createSource).not.toHaveBeenCalled();
  });

  it("retries only the crawl when the address was refused", async () => {
    mocks.createSource
      .mockRejectedValueOnce(new ApiError(422, "invalid_source_url", "source url rejected"))
      .mockResolvedValueOnce({});
    const onCreated = wizard();
    fireEvent.change(screen.getByLabelText("專案名稱"), { target: { value: "系辦" } });
    fireEvent.change(screen.getByLabelText("網站網址（選填）"), { target: { value: "intranet" } });
    fireEvent.click(screen.getByRole("button", { name: "建立專案" }));
    expect(await screen.findByText(/source url rejected/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("網站網址（選填）"), { target: { value: "www.example.edu" } });
    fireEvent.click(screen.getByRole("button", { name: "建立專案" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("/setup?step=2"));
    expect(mocks.create).toHaveBeenCalledTimes(1);
    expect(mocks.rename).not.toHaveBeenCalled();
  });

  it("explains a refused address and keeps a corrected name on retry", async () => {
    mocks.createSource
      .mockRejectedValueOnce(new ApiError(400, "unsafe_url", "source url rejected: url points to an internal hostname"))
      .mockResolvedValueOnce({});
    const onCreated = wizard();
    fireEvent.change(screen.getByLabelText("專案名稱"), { target: { value: "書店" } });
    fireEvent.change(screen.getByLabelText("網站網址（選填）"), { target: { value: "localhost:4191" } });
    fireEvent.click(screen.getByRole("button", { name: "建立專案" }));
    expect(await screen.findByText(/指向本機或內部網路/)).toBeInTheDocument();
    expect(screen.queryByText(/source url rejected/)).toBeNull();

    fireEvent.change(screen.getByLabelText("專案名稱"), { target: { value: "中央資工系" } });
    fireEvent.change(screen.getByLabelText("網站網址（選填）"), { target: { value: "www.csie.ncu.edu.tw" } });
    fireEvent.click(screen.getByRole("button", { name: "建立專案" }));
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("/setup?step=2"));
    expect(mocks.create).toHaveBeenCalledTimes(1);
    expect(mocks.rename).toHaveBeenCalledWith("proj_new", "中央資工系");
  });

  it("keeps the existing project when a rename fails and the user skips the crawl", async () => {
    mocks.createSource.mockRejectedValueOnce(new ApiError(400, "unsafe_url", "refused"));
    mocks.rename.mockRejectedValueOnce(new ApiError(409, "conflict", "Name already taken"));
    const onCreated = wizard();
    const name = screen.getByLabelText("專案名稱");
    const url = screen.getByLabelText("網站網址（選填）");
    const submit = screen.getByRole("button", { name: "建立專案" });
    fireEvent.change(name, { target: { value: "系辦" } });
    fireEvent.change(url, { target: { value: "localhost" } });
    fireEvent.click(submit);
    await screen.findByText(/指向本機或內部網路/);

    fireEvent.change(name, { target: { value: "新系辦" } });
    fireEvent.change(url, { target: { value: "" } });
    fireEvent.click(submit);
    await screen.findByText("Name already taken");
    expect(onCreated).not.toHaveBeenCalled();

    fireEvent.click(submit);
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith("/setup?step=1"));
    expect(mocks.rename).toHaveBeenCalledTimes(2);
    expect(mocks.create).toHaveBeenCalledTimes(1);
    expect(mocks.createSource).toHaveBeenCalledTimes(1);
  });

  it("refuses an address a browser could not open", () => {
    wizard();
    fireEvent.change(screen.getByLabelText("專案名稱"), { target: { value: "系辦" } });
    fireEvent.change(screen.getByLabelText("網站網址（選填）"), { target: { value: "ftp://files.example.edu" } });
    expect(screen.getByRole("alert")).toHaveTextContent("請輸入 http 或 https 開頭的網址。");
    expect(screen.getByRole("button", { name: "建立專案" })).toBeDisabled();
  });
});

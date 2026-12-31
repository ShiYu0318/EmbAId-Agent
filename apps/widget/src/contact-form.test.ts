import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiClient } from "./api";
import type { ContactFormConfig, EmbedOptions, Transport } from "./types";
import { ChatWidget } from "./widget";

const widgets: ChatWidget[] = [];
const contactForm: ContactFormConfig = { enabled: true, privacyNotice: "", privacyUrl: null };

beforeEach(() => {
  const attachShadow = Element.prototype.attachShadow;
  vi.spyOn(Element.prototype, "attachShadow").mockImplementation(function (this: Element, options: ShadowRootInit) {
    return attachShadow.call(this, { ...options, mode: "open" });
  });
  vi.spyOn(window, "matchMedia").mockImplementation((query) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false,
  }));
  sessionStorage.clear();
});

afterEach(() => {
  for (const widget of widgets.splice(0)) widget.destroy();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function reply(flagged: boolean): Transport {
  return async (_text, _id, handlers) => {
    handlers.onConversation?.("conv-1", "msg-1");
    handlers.onToken?.("I could not find that.");
    handlers.onDone?.({ answered: !flagged, confidence: null, flagged });
  };
}

async function asked(
  settings: Partial<ContactFormConfig> = {},
  { flagged = true, ...overrides }: Partial<EmbedOptions> & { flagged?: boolean } = {},
): Promise<ShadowRoot> {
  const root = await mount(settings, { transport: reply(flagged), ...overrides });
  await widgets.at(-1)!.ask("Can I change my address?");
  return root;
}

async function mount(settings: Partial<ContactFormConfig>, overrides: Partial<EmbedOptions>): Promise<ShadowRoot> {
  const widget = new ChatWidget({
    apiKey: "pub_test",
    projectId: "contact",
    apiUrl: "https://example.test",
    fetchConfig: false,
    mode: "inline",
    config: { locale: "en", contactForm: { ...contactForm, ...settings } },
    ...overrides,
  });
  widgets.push(widget);
  await widget.mount(document.body);
  return widget.element.shadowRoot!;
}

const button = (root: ShadowRoot, name: string) =>
  root.querySelector<HTMLButtonElement>(`.contact-${name}`);

function fill(root: ShadowRoot, contact: string, note = ""): void {
  root.querySelector<HTMLInputElement>(".contact-form input")!.value = contact;
  root.querySelector<HTMLTextAreaElement>(".contact-form textarea")!.value = note;
  root.querySelector("form.contact-form")!.dispatchEvent(new Event("submit", { cancelable: true }));
}

function respond(...statuses: number[]) {
  const fetch = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", { status: statuses.shift() ?? 201 }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

describe("asking for a person", () => {
  it("is offered only on a declined answer, and only when the owner turned it on", async () => {
    expect(button(await asked(), "open")?.textContent).toBe("Ask a person to reply");
    expect(button(await asked({ enabled: false }), "open")).toBeNull();
    expect(button(await asked({}, { flagged: false }), "open")).toBeNull();
  });

  it("sends the details for the declined message and thanks the visitor", async () => {
    const fetch = respond(201);
    const root = await asked();
    button(root, "open")!.click();
    expect(root.querySelector(".contact-notice")!.textContent).toContain("go to the site's owner");

    fill(root, "  me@example.com ", " before Friday ");

    await vi.waitFor(() => expect(root.querySelector(".contact-sent")).not.toBeNull());
    expect(root.querySelector(".contact-form")).toBeNull();
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("https://example.test/v1/messages/msg-1/contact-request");
    expect((init.headers as Record<string, string>)["X-API-Key"]).toBe("pub_test");
    expect(JSON.parse(String(init.body))).toEqual({ contact: "me@example.com", note: "before Friday" });
  });

  it("keeps what was typed when sending fails, and can be sent again", async () => {
    const fetch = respond(500, 201);
    const root = await asked();
    button(root, "open")!.click();

    fill(root, "me@example.com");

    await vi.waitFor(() => expect(root.querySelector(".contact-error")!.textContent).toContain("Not sent"));
    expect(root.querySelector<HTMLInputElement>(".contact-form input")!.value).toBe("me@example.com");
    expect(button(root, "send")!.disabled).toBe(false);
    fill(root, "me@example.com");
    await vi.waitFor(() => expect(root.querySelector(".contact-sent")).not.toBeNull());
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("asks for usable details instead of sending an empty form", async () => {
    const fetch = respond();
    const root = await asked();
    button(root, "open")!.click();

    fill(root, "  a ");

    expect(root.querySelector(".contact-error")!.textContent).toBe("Enter a way to reach you.");
    expect(root.querySelector(".contact-form input")!.getAttribute("aria-invalid")).toBe("true");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("can be cancelled", async () => {
    const root = await asked();
    button(root, "open")!.click();
    button(root, "cancel")!.click();

    expect(root.querySelector(".contact-form")).toBeNull();
    expect(button(root, "open")).not.toBeNull();
  });

  it("shows the owner's own notice as text, with a link to the privacy policy", async () => {
    const root = await asked({ privacyNotice: "Only <b>for replies</b>.", privacyUrl: "https://shop.test/privacy" });
    button(root, "open")!.click();

    const notice = root.querySelector(".contact-notice")!;
    expect(notice.textContent).toBe("Only <b>for replies</b>. Privacy policy");
    expect(notice.querySelector("b")).toBeNull();
    expect(notice.querySelector("a")!.href).toBe("https://shop.test/privacy");
    expect(notice.querySelector("a")!.rel).toContain("noopener");
  });

  it("is still there after a reload, and remembers that it was sent without storing the details", async () => {
    respond(201);
    await asked({}, { persist: true });
    const reloaded = await mount({}, { persist: true, transport: reply(true) });
    button(reloaded, "open")!.click();
    fill(reloaded, "me@example.com");
    await vi.waitFor(() => expect(reloaded.querySelector(".contact-sent")).not.toBeNull());

    const again = await mount({}, { persist: true, transport: reply(true) });

    expect(again.querySelector(".contact-sent")).not.toBeNull();
    expect(button(again, "open")).toBeNull();
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("me@example.com");
  });
});

describe("the contact form settings from the server", () => {
  const load = async (body: unknown) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body))));
    return (await new ApiClient({ apiKey: "pub", projectId: "p", apiUrl: "" }).loadConfig()).contactForm;
  };

  it("are off for a server that does not send them", async () => {
    expect(await load({})).toEqual({ enabled: false, privacyNotice: "", privacyUrl: null });
  });

  it("drop a privacy link that is not a web address", async () => {
    expect(await load({ contact_form: { enabled: true, privacy_notice: "Hi", privacy_url: "javascript:alert(1)" } }))
      .toEqual({ enabled: true, privacyNotice: "Hi", privacyUrl: null });
  });
});

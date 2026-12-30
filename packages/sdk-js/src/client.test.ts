import { describe, expect, it, vi } from "vitest";

import { EmbAId } from "./client";
import { EmbAIdNotFoundError, EmbAIdPermissionError, EmbAIdRateLimitError } from "./errors";

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

function sseResponse(frames: string[]): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      const encoder = new TextEncoder();
      for (const frame of frames) controller.enqueue(encoder.encode(frame));
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

describe("EmbAId key detection", () => {
  it("detects key type from prefix", () => {
    expect(new EmbAId({ apiKey: "pub_abc", projectId: "proj_1" }).keyType).toBe("publishable");
    expect(new EmbAId({ apiKey: "sk_abc", projectId: "proj_1" }).keyType).toBe("secret");
    expect(new EmbAId({ apiKey: "sbx_abc", projectId: "proj_1" }).keyType).toBe("sandbox");
  });

  it("rejects an unrecognized key prefix", () => {
    expect(() => new EmbAId({ apiKey: "nope_abc", projectId: "proj_1" })).toThrow();
  });
});

describe("permission gating", () => {
  it("blocks management access with a publishable key", () => {
    const client = new EmbAId({ apiKey: "pub_abc", projectId: "proj_1" });
    expect(() => client.projects).toThrow(EmbAIdPermissionError);
    expect(() => client.webhooks).toThrow(EmbAIdPermissionError);
  });

  it("allows management access with a secret key", () => {
    const client = new EmbAId({ apiKey: "sk_abc", projectId: "proj_1" });
    expect(() => client.projects).not.toThrow();
  });

  it("revokes a key under its project, where the API serves it", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => jsonResponse(204, null));
    const client = new EmbAId({
      apiKey: "sk_abc",
      projectId: "proj_1",
      baseUrl: "https://api.example.com",
      fetch: fetchMock as unknown as typeof fetch,
    });

    await client.apiKeys.revoke("key_1");

    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe("https://api.example.com/v1/projects/proj_1/api-keys/key_1");
    expect(init?.method).toBe("DELETE");
  });

  it("lists contact requests by status and marks one handled", async () => {
    const page = { items: [], total: 0, limit: 50, offset: 0 };
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => jsonResponse(200, page));
    const client = new EmbAId({
      apiKey: "sk_abc",
      projectId: "proj_1",
      baseUrl: "https://api.example.com",
      fetch: fetchMock as unknown as typeof fetch,
    });

    expect(await client.contactRequests.list({ status: "open" })).toEqual(page);
    await client.contactRequests.setStatus("contact_1", "handled");

    const [listed, updated] = fetchMock.mock.calls;
    expect(String(listed![0])).toBe(
      "https://api.example.com/v1/projects/proj_1/contact-requests?status=open",
    );
    expect(String(updated![0])).toBe("https://api.example.com/v1/contact-requests/contact_1");
    expect(updated![1]?.method).toBe("PATCH");
    expect(JSON.parse(String(updated![1]?.body))).toEqual({ status: "handled" });
  });

  it("deletes a visitor whose id holds a slash", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => jsonResponse(200, { conversations: 2 }));
    const client = new EmbAId({
      apiKey: "sk_abc",
      projectId: "proj_1",
      baseUrl: "https://api.example.com",
      fetch: fetchMock as unknown as typeof fetch,
    });

    expect(await client.visitors.remove("users/42")).toEqual({ conversations: 2 });

    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).toBe("https://api.example.com/v1/projects/proj_1/visitors/users%2F42");
    expect(init?.method).toBe("DELETE");
  });

  it("sends the reason of a thumbs down in the body", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => jsonResponse(200, {}));
    const client = new EmbAId({
      apiKey: "pub_abc",
      projectId: "proj_1",
      baseUrl: "https://api.example.com",
      fetch: fetchMock as unknown as typeof fetch,
    });

    await client.chat.feedback("msg_1", "down", { reason: "outdated" });
    await client.chat.feedback("msg_1", "up");

    expect(fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)))).toEqual([
      { value: "down", reason: "outdated" },
      { value: "up" },
    ]);
  });

  it("sends the tags of a question and no option that the API does not know", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => sseResponse([]));
    const client = new EmbAId({ apiKey: "pub_abc", projectId: "proj_1", fetch: fetchMock as unknown as typeof fetch });

    await client.chat.send({ message: "hi", tags: ["fees"], channel: "api", systemPrompt: "x", includeTrace: true });

    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toEqual({ message: "hi", tags: ["fees"] });
  });

  it("reads the trace of a message inside its envelope", async () => {
    const body = {
      message_id: "msg_1",
      conversation_id: "conv_1",
      confidence_score: 0.8,
      created_at: "2026-12-30T00:00:00Z",
      trace: { answered: true },
      chunks: { c1: { document_title: "Fees", excerpt: "…" } },
    };
    const fetchMock = vi.fn(async () => jsonResponse(200, body));
    const client = new EmbAId({ apiKey: "sk_abc", projectId: "proj_1", fetch: fetchMock });

    const result = await client.chat.trace("msg_1");

    expect(result.trace.answered).toBe(true);
    expect(result.chunks.c1?.document_title).toBe("Fees");
  });

  it("starts a quality run and reads it next to an earlier one", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => jsonResponse(202, { id: "run_2" }));
    const client = new EmbAId({
      apiKey: "sk_abc",
      projectId: "proj_1",
      baseUrl: "https://api.example.com",
      fetch: fetchMock as unknown as typeof fetch,
    });

    const run = await client.quality.start();
    await client.quality.run(run.id, { compare_to: "run_1" });

    const [started, read] = fetchMock.mock.calls;
    expect(String(started![0])).toBe("https://api.example.com/v1/projects/proj_1/quality-runs");
    expect(started![1]?.method).toBe("POST");
    expect(String(read![0])).toBe("https://api.example.com/v1/quality-runs/run_2?compare_to=run_1");
  });
});

describe("chat.send", () => {
  it("assembles a full result from an SSE stream", async () => {
    const fetchMock = vi.fn(async () =>
      sseResponse([
        'event: conversation\ndata: {"conversation_id":"conv_1","message_id":"msg_1"}\n\n',
        'event: token\ndata: {"text":"hel"}\n\n',
        'event: token\ndata: {"text":"lo"}\n\n',
        'event: citations\ndata: {"items":[{"chunk_id":"c1","document_id":"d1","title":"T","url":null,"snippet":"s"}]}\n\n',
        'event: quick_replies\ndata: {"items":["Pricing","Refunds"]}\n\n',
        'event: done\ndata: {"answered":true,"confidence":0.8,"flagged":false}\n\n',
      ]),
    );
    const client = new EmbAId({ apiKey: "pub_abc", projectId: "proj_1", fetch: fetchMock });

    const result = await client.chat.send({ message: "hi" });

    expect(result.answer).toBe("hello");
    expect(result.conversationId).toBe("conv_1");
    expect(result.citations).toHaveLength(1);
    expect(result.confidenceScore).toBe(0.8);
    expect(result.answered).toBe(true);
    expect(result.flagged).toBe(false);
    expect(result.quickReplies).toEqual(["Pricing", "Refunds"]);
  });

  it("reports a refusal that was logged as a knowledge gap", async () => {
    const fetchMock = vi.fn(async () =>
      sseResponse([
        'event: status\ndata: {"stage":"searching"}\n\n',
        'event: token\ndata: {"text":"I do not know."}\n\n',
        'event: trace\ndata: {"refusal_reason":"low_confidence"}\n\n',
        'event: done\ndata: {"answered":false,"confidence":0.12,"flagged":true}\n\n',
      ]),
    );
    const client = new EmbAId({ apiKey: "pub_abc", projectId: "proj_1", fetch: fetchMock });

    const events = [];
    for await (const event of client.chat.stream({ message: "hi" })) events.push(event);
    expect(events[0]).toEqual({ type: "status", stage: "searching", detail: { stage: "searching" } });
    expect(events.at(-1)).toEqual({ type: "done", answered: false, confidence: 0.12, flagged: true });

    const result = await client.chat.send({ message: "hi" });
    expect(result.answered).toBe(false);
    expect(result.flagged).toBe(true);
    expect(result.refusalReason).toBe("low_confidence");
  });
});

describe("retry behaviour", () => {
  it("retries on 429 then succeeds", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(429, { detail: { message: "slow down" } }, { "retry-after": "0" }))
      .mockResolvedValueOnce(jsonResponse(200, [{ id: "proj_1" }]));

    const client = new EmbAId({ apiKey: "sk_abc", projectId: "proj_1", fetch: fetchMock });
    const projects = await client.projects.list();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(projects).toHaveLength(1);
  });

  it("surfaces a rate limit error after exhausting retries", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(429, { detail: { message: "slow down" } }, { "retry-after": "0" }),
    );
    const client = new EmbAId({ apiKey: "sk_abc", projectId: "proj_1", fetch: fetchMock, maxRetries: 1 });

    await expect(client.projects.list()).rejects.toBeInstanceOf(EmbAIdRateLimitError);
  });

  it("maps 404 to the not-found error", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(404, { detail: { message: "missing" } }));
    const client = new EmbAId({ apiKey: "sk_abc", projectId: "proj_1", fetch: fetchMock });

    await expect(client.projects.get("nope")).rejects.toBeInstanceOf(EmbAIdNotFoundError);
  });
});

describe("documents", () => {
  it("updates only the fields given, and clears a date with null", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(200, { id: "doc_1", in_effect: true }));
    const client = new EmbAId({ apiKey: "sk_abc", projectId: "proj_1", fetch: fetchMock });

    const updated = await client.documents.update("doc_1", { valid_until: null });

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/v1\/documents\/doc_1$/);
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body as string)).toEqual({ valid_until: null });
    expect(updated.in_effect).toBe(true);
  });
});

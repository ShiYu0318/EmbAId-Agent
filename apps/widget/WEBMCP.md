# WebMCP draft tool

The widget can let a browser agent open support chat and prepare a question for
the visitor. The tool is off by default. Enable it on one widget per page by adding
`data-webmcp="true"` to the existing embed script or passing `webMcp: true` to
`new ChatWidget(...)`. This is a host option, independent of server-side appearance
settings. Use only the widget's publishable key.

The widget registers `embaid_draft_question` with
[document.modelContext](https://developer.chrome.com/docs/ai/webmcp/imperative-api).
It accepts one nonblank question of up to 4,000 Unicode code points. For example,
a tool call can supply `{"question":"What are the library opening hours?"}`.

- The floating panel opens with editable text. Inline mode already shows the composer.
  No chat request runs until the visitor submits. The tool returns a status message
  without the draft, transcript, credentials or project details.
- An active reply, disconnected widget or nonempty composer blocks staging. A
  cancelled call leaves the composer unchanged. Destroying the widget aborts its
  registration. A second registration using the same tool name may be rejected.
- The widget still works when the API is unavailable or registration fails. Browser
  support is experimental. See [Chrome's API updates](https://developer.chrome.com/docs/ai/webmcp/updates).
  No cross-origin tool exposure is requested.

Run `pnpm --filter @embaid/widget test` and `pnpm --filter @embaid/widget typecheck`.
For a browser smoke test, use a secure test page with one opted-in widget and a
WebMCP-enabled build. After mount, run this in the page console.

```js
const tool = (await document.modelContext.getTools()).find(t => t.name === "embaid_draft_question")
await document.modelContext.executeTool(tool, { question: "What are your hours?" })
await document.modelContext.executeTool(tool, { question: "Replace this draft" })
```

The first draft should remain visible after both calls. Inspect the network panel
for the absence of chat submissions. If using a programmatic instance, call
`widget.destroy()` and confirm the tool disappears from `getTools()`.

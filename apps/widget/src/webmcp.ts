/** Local shape of the experimental document.modelContext API. */
interface ModelContext {
  registerTool(
    tool: {
      name: string;
      description: string;
      inputSchema: object;
      execute: (input: { question?: unknown }, options?: { signal?: AbortSignal }) => Promise<string>;
    },
    options: { signal: AbortSignal },
  ): Promise<void> | void;
}

export async function registerDraftTool(
  doc: Document,
  lifetime: AbortSignal,
  stage: (question: string) => boolean,
): Promise<void> {
  try {
    const context = (doc as Document & { modelContext?: ModelContext }).modelContext;
    if (!context?.registerTool || lifetime.aborted) return;
    await context.registerTool({
      name: "embaid_draft_question",
      description: "Open support chat and draft a question for the visitor to edit and send. Never submits.",
      inputSchema: {
        type: "object",
        properties: { question: { type: "string", minLength: 1, maxLength: 4000 } },
        required: ["question"],
        additionalProperties: false,
      },
      async execute(input, options) {
        if (lifetime.aborted || options?.signal?.aborted) return "Cancelled.";
        const question = input?.question;
        if (typeof question !== "string" || !question.trim() || [...question].length > 4000) {
          return "Provide a question of 1 to 4000 characters.";
        }
        return stage(question)
          ? "Draft ready for the visitor to review and send."
          : "Could not stage a draft. Nothing was sent.";
      },
    }, { signal: lifetime });
  } catch {
    // Policy, name collisions or partial browser implementations must not break chat.
  }
}

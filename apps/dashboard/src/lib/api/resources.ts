import type { ApiClient } from "./client";
import type {
  AuthUser,
  Organization,
  Analytics,
  ApiKey,
  ApiKeyCreateBody,
  ApiKeyCreated,
  ApiKeyUpdateBody,
  ContactRequest,
  ContactRequestPage,
  ContactStatus,
  ConversationDetail,
  ConversationPage,
  ConversationQuery,
  DocumentDetail,
  DocumentSummary,
  DocumentUpdateBody,
  GapApproved,
  GapDraft,
  GeneratedQuestions,
  KnowledgeGap,
  LoginBody,
  Project,
  ProjectCreateBody,
  ProjectTemplate,
  ProjectUpdateBody,
  QualityCase,
  QualityExpected,
  QualityRun,
  QualityRunDetail,
  SignupBody,
  Source,
  SourceCreateBody,
  SourceSchedule,
  Tag,
  TokenResponse,
  TracePayload,
  UploadResult,
  Webhook,
  WebhookCreateBody,
  WebhookCreated,
  WebhookDelivery,
  WebhookUpdateBody,
  WidgetConfig,
  Usage,
} from "./types";

export function createApi(client: ApiClient) {
  return {
    auth: {
      signup: (body: SignupBody) => client.post<TokenResponse>("/auth/signup", body),
      login: (body: LoginBody) => client.post<TokenResponse>("/auth/login", body),
      me: () => client.get<TokenResponse["user"]>("/auth/me"),
      updateMe: (body: { display_name?: string; locale?: string }) =>
        client.patch<AuthUser>("/auth/me", body),
      changePassword: (body: { current_password?: string; new_password: string }) =>
        client.post<void>("/auth/password", body),
      organization: () => client.get<Organization>("/auth/organization"),
      renameOrganization: (name: string) =>
        client.patch<Organization>("/auth/organization", { name }),
    },

    system: {
      status: () =>
        client.get<{
          search_backend?: string;
          providers?: Record<string, boolean>;
          embeddings?: {
            status: "pending" | "ok" | "mismatch" | "unavailable";
            configured_dimensions?: number;
            actual_dimensions?: number;
            model?: string;
          };
        }>("/v1/system/status"),
    },

    projects: {
      list: () => client.get<Project[]>("/v1/projects"),
      get: (id: string) => client.get<Project>(`/v1/projects/${id}`),
      create: (body: ProjectCreateBody) => client.post<Project>("/v1/projects", body),
      update: (id: string, body: ProjectUpdateBody) => client.patch<Project>(`/v1/projects/${id}`, body),
      remove: (id: string) => client.delete<void>(`/v1/projects/${id}`),
      templates: () => client.get<ProjectTemplate[]>("/v1/project-templates"),
      getWidgetConfig: (id: string) => client.get<WidgetConfig>(`/v1/projects/${id}/widget-config`),
      putWidgetConfig: (id: string, body: WidgetConfig) =>
        client.put<WidgetConfig>(`/v1/projects/${id}/widget-config`, body),
      /** An avatar or mascot image; resolves to its public URL. */
      uploadAsset: (id: string, file: File) => {
        const form = new FormData();
        form.append("file", file);
        return client.request<{ url: string }>(`/v1/projects/${id}/assets`, { method: "POST", body: form });
      },
      generatedQuestions: (id: string) =>
        client.get<GeneratedQuestions>(`/v1/projects/${id}/generated-questions`),
      regenerateQuestions: (id: string) =>
        client.post<GeneratedQuestions>(`/v1/projects/${id}/generated-questions`),
      reindex: (id: string) => client.post<{ project_id: string; status: string }>(`/v1/projects/${id}/reindex`),
    },

    apiKeys: {
      list: (projectId: string) => client.get<ApiKey[]>(`/v1/projects/${projectId}/api-keys`),
      create: (projectId: string, body: ApiKeyCreateBody) =>
        client.post<ApiKeyCreated>(`/v1/projects/${projectId}/api-keys`, body),
      verifyPublishable: (projectId: string, key: string) =>
        client.request<ApiKey>(`/v1/projects/${projectId}/api-keys/verify-publishable`, {
          method: "POST",
          headers: { "X-API-Key": key },
        }),
      update: (projectId: string, keyId: string, body: ApiKeyUpdateBody) =>
        client.patch<ApiKey>(`/v1/projects/${projectId}/api-keys/${keyId}`, body),
      revoke: (projectId: string, keyId: string) =>
        client.delete<void>(`/v1/projects/${projectId}/api-keys/${keyId}`),
    },

    sources: {
      list: (projectId: string) => client.get<Source[]>(`/v1/projects/${projectId}/sources`),
      create: (projectId: string, body: SourceCreateBody) =>
        client.post<Source>(`/v1/projects/${projectId}/sources`, body),
      get: (id: string) => client.get<Source>(`/v1/sources/${id}`),
      update: (id: string, body: { schedule: SourceSchedule | null }) =>
        client.patch<Source>(`/v1/sources/${id}`, body),
      remove: (id: string) => client.delete<void>(`/v1/sources/${id}`),
      reindex: (id: string) => client.post<Source>(`/v1/sources/${id}/reindex`),
    },

    documents: {
      list: (
        projectId: string,
        query?: { status?: string; stale_only?: boolean; limit?: number; offset?: number },
      ) => client.get<DocumentSummary[]>(`/v1/projects/${projectId}/documents`, query),
      get: (id: string) => client.get<DocumentDetail>(`/v1/documents/${id}`),
      update: (id: string, body: DocumentUpdateBody) =>
        client.patch<DocumentSummary>(`/v1/documents/${id}`, body),
      remove: (id: string) => client.delete<void>(`/v1/documents/${id}`),
      verify: (id: string) => client.post<DocumentSummary>(`/v1/documents/${id}/verify`),
      setTags: (id: string, tagIds: string[]) =>
        client.put<DocumentSummary>(`/v1/documents/${id}/tags`, { tag_ids: tagIds }),
      upload: (projectId: string, file: File, title?: string) => {
        const form = new FormData();
        form.append("file", file);
        if (title) form.append("title", title);
        return client.request<UploadResult>(`/v1/projects/${projectId}/documents/upload`, {
          method: "POST",
          body: form,
        });
      },
    },

    tags: {
      list: (projectId: string) => client.get<Tag[]>(`/v1/projects/${projectId}/tags`),
      create: (projectId: string, name: string) => client.post<Tag>(`/v1/projects/${projectId}/tags`, { name }),
      update: (id: string, name: string) => client.patch<Tag>(`/v1/tags/${id}`, { name }),
      remove: (id: string) => client.delete<void>(`/v1/tags/${id}`),
    },

    conversations: {
      list: (query: ConversationQuery, signal?: AbortSignal) =>
        client.get<ConversationPage>("/v1/conversations", { ...query }, signal),
      get: (id: string, signal?: AbortSignal) =>
        client.get<ConversationDetail>(`/v1/conversations/${encodeURIComponent(id)}`, undefined, signal),
      exportCsv: (query: Omit<ConversationQuery, "limit" | "offset" | "completed_only">) =>
        client.get<string>("/v1/conversations/export", { ...query }),
      remove: (id: string) => client.delete<void>(`/v1/conversations/${id}`),
      exportUrl: (query: ConversationQuery) => query,
      /** Every conversation of one visitor. */
      removeVisitor: (projectId: string, visitorId: string) =>
        client.delete<{ conversations: number }>(
          `/v1/projects/${projectId}/visitors/${encodeURIComponent(visitorId)}`,
        ),
    },

    messages: {
      trace: (messageId: string, signal?: AbortSignal) =>
        client.get<TracePayload>(`/v1/messages/${encodeURIComponent(messageId)}/trace`, undefined, signal),
    },

    knowledgeGaps: {
      list: (projectId: string, status?: string) =>
        client.get<KnowledgeGap[]>(`/v1/projects/${projectId}/knowledge-gaps`, status ? { status } : undefined),
      draft: (id: string) => client.post<GapDraft>(`/v1/knowledge-gaps/${id}/draft-answer`),
      approve: (id: string, body: { answer?: string; title?: string }) =>
        client.post<GapApproved>(`/v1/knowledge-gaps/${id}/approve`, body),
      dismiss: (id: string) => client.delete<void>(`/v1/knowledge-gaps/${id}`),
      resolve: (id: string) => client.post<KnowledgeGap>(`/v1/knowledge-gaps/${id}/resolve`),
      recheck: (projectId: string) =>
        client.post<{ questions: number }>(`/v1/projects/${projectId}/knowledge-gaps/recheck`),
    },

    contactRequests: {
      list: (projectId: string, query: { status?: ContactStatus; limit?: number; offset?: number } = {}) =>
        client.get<ContactRequestPage>(`/v1/projects/${projectId}/contact-requests`, query),
      setStatus: (id: string, status: ContactStatus) =>
        client.patch<ContactRequest>(`/v1/contact-requests/${id}`, { status }),
      remove: (id: string) => client.delete<void>(`/v1/contact-requests/${id}`),
    },

    quality: {
      cases: (projectId: string) => client.get<QualityCase[]>(`/v1/projects/${projectId}/quality-cases`),
      addCase: (
        projectId: string,
        body: { question: string; expected: QualityExpected; document_id?: string | null },
      ) => client.post<QualityCase>(`/v1/projects/${projectId}/quality-cases`, body),
      removeCase: (id: string) => client.delete<void>(`/v1/quality-cases/${id}`),
      runs: (projectId: string) => client.get<QualityRun[]>(`/v1/projects/${projectId}/quality-runs`),
      start: (projectId: string) => client.post<QualityRun>(`/v1/projects/${projectId}/quality-runs`),
      run: (id: string) => client.get<QualityRunDetail>(`/v1/quality-runs/${id}`),
    },

    usage: {
      get: (projectId: string) => client.get<Usage>(`/v1/projects/${projectId}/usage`),
    },

    analytics: {
      get: (projectId: string, days: number, includeSandbox: boolean) =>
        client.get<Analytics>(`/v1/projects/${projectId}/analytics`, {
          days,
          include_sandbox: includeSandbox,
        }),
    },

    webhooks: {
      list: (projectId: string) => client.get<Webhook[]>(`/v1/projects/${projectId}/webhooks`),
      create: (projectId: string, body: WebhookCreateBody) =>
        client.post<WebhookCreated>(`/v1/projects/${projectId}/webhooks`, body),
      update: (id: string, body: WebhookUpdateBody) => client.patch<Webhook>(`/v1/webhooks/${id}`, body),
      remove: (id: string) => client.delete<void>(`/v1/webhooks/${id}`),
      test: (id: string) => client.post<WebhookDelivery>(`/v1/webhooks/${id}/test`),
      deliveries: (id: string, signal?: AbortSignal) =>
        client.get<WebhookDelivery[]>(`/v1/webhooks/${id}/deliveries`, undefined, signal),
      events: () => client.get<string[]>("/v1/webhook-events"),
    },
  };
}

export type Api = ReturnType<typeof createApi>;

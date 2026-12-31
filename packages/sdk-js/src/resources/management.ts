import type { HttpClient } from "../http";
import type { RequestOptions } from "../types/common";
import type {
  Analytics,
  ApiKey,
  ApiKeyCreated,
  ApiKeyCreateParams,
  ContactRequest,
  ContactRequestPage,
  DocumentSummary,
  DocumentUpdateParams,
  KnowledgeGap,
  Project,
  ProjectCreateParams,
  ProjectTemplate,
  ProjectUpdateParams,
  QualityCase,
  QualityExpected,
  QualityRun,
  QualityRunDetail,
  Source,
  SourceCreateParams,
  Tag,
  Usage,
  Webhook,
  WebhookCreated,
  WebhookCreateParams,
  WidgetConfig,
} from "../types/resources";

export class ManagementResources {
  constructor(
    private readonly http: HttpClient,
    private readonly projectId: string,
  ) {}

  /** Creating and deleting a project need a signed-in account; the API answers 403 to a key. */
  readonly projects = {
    list: (o?: RequestOptions) => this.http.get<Project[]>("/v1/projects", undefined, o),
    get: (id: string, o?: RequestOptions) => this.http.get<Project>(`/v1/projects/${id}`, undefined, o),
    create: (params: ProjectCreateParams, o?: RequestOptions) =>
      this.http.post<Project>("/v1/projects", params, o),
    update: (id: string, params: ProjectUpdateParams, o?: RequestOptions) =>
      this.http.patch<Project>(`/v1/projects/${id}`, params, o),
    remove: (id: string, o?: RequestOptions) => this.http.delete<void>(`/v1/projects/${id}`, o),
    templates: (o?: RequestOptions) =>
      this.http.get<ProjectTemplate[]>("/v1/project-templates", undefined, o),
    getWidgetConfig: (id: string, o?: RequestOptions) =>
      this.http.get<WidgetConfig>(`/v1/projects/${id}/widget-config`, undefined, o),
    updateWidgetConfig: (id: string, config: WidgetConfig, o?: RequestOptions) =>
      this.http.put<WidgetConfig>(`/v1/projects/${id}/widget-config`, config, o),
  };

  /** Creating a key needs a signed-in account; the API answers 403 to a key. */
  readonly apiKeys = {
    list: (o?: RequestOptions) =>
      this.http.get<ApiKey[]>(`/v1/projects/${this.projectId}/api-keys`, undefined, o),
    create: (params: ApiKeyCreateParams, o?: RequestOptions) =>
      this.http.post<ApiKeyCreated>(`/v1/projects/${this.projectId}/api-keys`, params, o),
    revoke: (keyId: string, o?: RequestOptions) => 
      this.http.delete<void>(`/v1/projects/${this.projectId}/api-keys/${keyId}`, o),
  };

  readonly sources = {
    list: (o?: RequestOptions) =>
      this.http.get<Source[]>(`/v1/projects/${this.projectId}/sources`, undefined, o),
    create: (params: SourceCreateParams, o?: RequestOptions) =>
      this.http.post<Source>(`/v1/projects/${this.projectId}/sources`, params, o),
    get: (id: string, o?: RequestOptions) => this.http.get<Source>(`/v1/sources/${id}`, undefined, o),
    remove: (id: string, o?: RequestOptions) => this.http.delete<void>(`/v1/sources/${id}`, o),
    reindex: (id: string, o?: RequestOptions) => this.http.post<Source>(`/v1/sources/${id}/reindex`, undefined, o),
  };

  readonly documents = {
    list: (query?: { status?: string; stale_only?: boolean }, o?: RequestOptions) =>
      this.http.get<DocumentSummary[]>(`/v1/projects/${this.projectId}/documents`, query, o),
    get: (id: string, o?: RequestOptions) =>
      this.http.get<DocumentSummary>(`/v1/documents/${id}`, undefined, o),
    update: (id: string, params: DocumentUpdateParams, o?: RequestOptions) =>
      this.http.patch<DocumentSummary>(`/v1/documents/${id}`, params, o),
    remove: (id: string, o?: RequestOptions) => this.http.delete<void>(`/v1/documents/${id}`, o),
    verify: (id: string, o?: RequestOptions) =>
      this.http.post<DocumentSummary>(`/v1/documents/${id}/verify`, undefined, o),
    setTags: (id: string, tagIds: string[], o?: RequestOptions) =>
      this.http.put<DocumentSummary>(`/v1/documents/${id}/tags`, { tag_ids: tagIds }, o),
  };

  readonly tags = {
    list: (o?: RequestOptions) =>
      this.http.get<Tag[]>(`/v1/projects/${this.projectId}/tags`, undefined, o),
    create: (name: string, o?: RequestOptions) =>
      this.http.post<Tag>(`/v1/projects/${this.projectId}/tags`, { name }, o),
    remove: (id: string, o?: RequestOptions) => this.http.delete<void>(`/v1/tags/${id}`, o),
  };

  readonly knowledgeGaps = {
    list: (status?: string, o?: RequestOptions) =>
      this.http.get<KnowledgeGap[]>(
        `/v1/projects/${this.projectId}/knowledge-gaps`,
        status ? { status } : undefined,
        o,
      ),
    draftAnswer: (id: string, o?: RequestOptions) =>
      this.http.post<{ id: string; draft_answer: string; status: string }>(
        `/v1/knowledge-gaps/${id}/draft-answer`,
        undefined,
        o,
      ),
    approve: (id: string, params: { answer?: string; title?: string }, o?: RequestOptions) =>
      this.http.post<{ id: string; status: string; document_id: string }>(
        `/v1/knowledge-gaps/${id}/approve`,
        params,
        o,
      ),
    dismiss: (id: string, o?: RequestOptions) =>
      this.http.delete<void>(`/v1/knowledge-gaps/${id}`, o),
    resolve: (id: string, o?: RequestOptions) =>
      this.http.post<KnowledgeGap>(`/v1/knowledge-gaps/${id}/resolve`, undefined, o),
    recheck: (o?: RequestOptions) =>
      this.http.post<{ questions: number }>(
        `/v1/projects/${this.projectId}/knowledge-gaps/recheck`,
        undefined,
        o,
      ),
  };

  readonly contactRequests = {
    list: (
      query?: { status?: ContactRequest["status"]; limit?: number; offset?: number },
      o?: RequestOptions,
    ) =>
      this.http.get<ContactRequestPage>(
        `/v1/projects/${this.projectId}/contact-requests`,
        query,
        o,
      ),
    get: (id: string, o?: RequestOptions) =>
      this.http.get<ContactRequest>(`/v1/contact-requests/${id}`, undefined, o),
    setStatus: (id: string, status: ContactRequest["status"], o?: RequestOptions) =>
      this.http.patch<ContactRequest>(`/v1/contact-requests/${id}`, { status }, o),
    remove: (id: string, o?: RequestOptions) =>
      this.http.delete<void>(`/v1/contact-requests/${id}`, o),
  };

  /** Saved questions, and the runs that ask them again after a change. */
  readonly quality = {
    cases: (o?: RequestOptions) =>
      this.http.get<QualityCase[]>(`/v1/projects/${this.projectId}/quality-cases`, undefined, o),
    addCase: (
      params: { question: string; expected?: QualityExpected; document_id?: string | null },
      o?: RequestOptions,
    ) => this.http.post<QualityCase>(`/v1/projects/${this.projectId}/quality-cases`, params, o),
    removeCase: (id: string, o?: RequestOptions) =>
      this.http.delete<void>(`/v1/quality-cases/${id}`, o),
    runs: (o?: RequestOptions) =>
      this.http.get<QualityRun[]>(`/v1/projects/${this.projectId}/quality-runs`, undefined, o),
    /** Returns at once; read the run until its status is "done" or "failed". */
    start: (o?: RequestOptions) =>
      this.http.post<QualityRun>(`/v1/projects/${this.projectId}/quality-runs`, undefined, o),
    run: (id: string, query?: { compare_to?: string }, o?: RequestOptions) =>
      this.http.get<QualityRunDetail>(`/v1/quality-runs/${id}`, query, o),
  };

  readonly usage = {
    get: (o?: RequestOptions) =>
      this.http.get<Usage>(`/v1/projects/${this.projectId}/usage`, undefined, o),
  };

  readonly visitors = {
    /** Delete every conversation started with this `visitorId`. */
    remove: (visitorId: string, o?: RequestOptions) =>
      this.http.delete<{ conversations: number }>(
        `/v1/projects/${this.projectId}/visitors/${encodeURIComponent(visitorId)}`,
        o,
      ),
  };

  readonly analytics = {
    get: (params?: { days?: number; include_sandbox?: boolean }, o?: RequestOptions) =>
      this.http.get<Analytics>(`/v1/projects/${this.projectId}/analytics`, params, o),
  };

  readonly webhooks = {
    list: (o?: RequestOptions) =>
      this.http.get<Webhook[]>(`/v1/projects/${this.projectId}/webhooks`, undefined, o),
    create: (params: WebhookCreateParams, o?: RequestOptions) =>
      this.http.post<WebhookCreated>(`/v1/projects/${this.projectId}/webhooks`, params, o),
    remove: (id: string, o?: RequestOptions) => this.http.delete<void>(`/v1/webhooks/${id}`, o),
    test: (id: string, o?: RequestOptions) =>
      this.http.post<unknown>(`/v1/webhooks/${id}/test`, undefined, o),
  };
}

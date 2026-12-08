export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export class NetworkError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "NetworkError";
  }
}

interface ErrorEnvelope {
  detail?:
    | { code?: string; message?: string }
    | string
    | Array<{ msg?: string }>;
}

export function parseError(status: number, body: unknown): ApiError {
  if (body && typeof body === "object") {
    const detail = (body as ErrorEnvelope).detail;

    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => item.msg?.replace(/^Value error,\s*/i, ""))
        .filter((message): message is string => Boolean(message));

      if (messages.length > 0) {
        return new ApiError(status, "validation_error", messages.join("; "));
      }
    } else if (typeof detail === "string") {
      return new ApiError(status, "error", detail);
    } else if (detail && typeof detail === "object") {
      return new ApiError(
        status,
        detail.code ?? "error",
        detail.message ?? "request failed",
      );
    }
  }

  return new ApiError(status, "error", `request failed with status ${status}`);
}


import type { ErrorBody, ErrorCode } from "./types";

const STATUS_BY_CODE: Record<ErrorCode, number> = {
  unauthorized: 401,
  forbidden: 403,
  not_found: 404,
  conflict: 409,
  review_pending: 409,
  session_archived: 409,
  stage_changed: 409,
  selection_changed: 409,
  validation_error: 422,
  rate_limited: 429,
  llm_error: 502,
  backend_unavailable: 503,
};

/**
 * Brand shared by every copy of the class: Next.js may bundle this module more than
 * once (route handlers, Auth.js callbacks), so `instanceof` checks the brand, not the
 * prototype chain of one particular copy.
 */
const BRAND = Symbol.for("brainstorm-agent.BackendError");

/** Error raised by the backend client; carries the HTTP status relayed to the browser. */
export class BackendError extends Error {
  static [Symbol.hasInstance](value: unknown): value is BackendError {
    return typeof value === "object" && value !== null && BRAND in value;
  }

  readonly [BRAND] = true;
  readonly code: ErrorCode;
  readonly status: number;
  readonly retryAfterSeconds?: number;

  constructor(code: ErrorCode, message: string, options: { retryAfterSeconds?: number } = {}) {
    super(message);
    this.name = "BackendError";
    this.code = code;
    this.status = STATUS_BY_CODE[code];
    this.retryAfterSeconds = options.retryAfterSeconds;
  }

  toBody(): ErrorBody {
    return {
      error: {
        code: this.code,
        message: this.message,
        ...(this.retryAfterSeconds === undefined
          ? {}
          : { retryAfterSeconds: this.retryAfterSeconds }),
      },
    };
  }
}

/** Map an HTTP status returned by the backend to a proxy error code. */
export function codeForStatus(status: number): ErrorCode {
  switch (status) {
    case 401:
      return "unauthorized";
    case 403:
      return "forbidden";
    case 404:
      return "not_found";
    case 409:
      return "conflict";
    case 400:
    case 422:
      return "validation_error";
    case 429:
      return "rate_limited";
    case 502:
    case 504:
      return "llm_error";
    default:
      return "backend_unavailable";
  }
}

/** Conflict reasons the backend names, with the code the interface reacts to. */
const CODE_BY_REASON: Partial<Record<string, ErrorCode>> = {
  review_pending: "review_pending",
  session_archived: "session_archived",
  stage_changed: "stage_changed",
  selection_changed: "selection_changed",
};

/** Map the reason a backend conflict gives (HTTP 409 body or stream error) to its code. */
export function codeForConflict(reason: unknown): ErrorCode {
  return (typeof reason === "string" ? CODE_BY_REASON[reason] : undefined) ?? "conflict";
}

/** Whether the session changed elsewhere: the stored state must be read again. */
export function isConflict(code: ErrorCode): boolean {
  return STATUS_BY_CODE[code] === 409;
}

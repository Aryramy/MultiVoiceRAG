export type Role = "admin" | "staff" | "client";
export const roles: Role[] = ["admin", "staff", "client"];

export type Me = {
  email: string;
  operator: boolean;
  two_step_enabled: boolean;
  next_step: "verify" | "setup" | null;
  workspaces: { id: string; name: string; role: Role }[];
};

export type Provider = "openai" | "gemini" | "openrouter" | "compatible";
export const providers: Provider[] = ["openai", "gemini", "openrouter", "compatible"];
export type Capability = "llm" | "stt" | "tts" | "vision";

export type ProviderKey = {
  provider: Provider;
  endpoint: string | null;
  masked_key: string;
  allowed: boolean;
  capabilities: Capability[];
  models: { id: string; capabilities: Capability[] }[];
  voices: string[];
  checked_at: string;
  error: string | null;
};

export type Providers = {
  allowed: Provider[];
  keys: ProviderKey[];
  features: Record<"llm" | "stt" | "tts" | "chat" | "voice", boolean>;
};

export type Visibility = "public" | "internal" | "admin_only";
export const visibilities: Visibility[] = ["public", "internal", "admin_only"];

export type VersionState =
  | "awaiting_upload"
  | "receiving"
  | "expired"
  | "rejected"
  | "queued"
  | "processing"
  | "awaiting_ocr"
  | "failed"
  | "searchable"
  | "superseded";

/** One version of a document, as the API lists it. */
export type DocumentVersion = {
  id: string;
  version_id: string;
  title: string;
  visibility: Visibility;
  kind: "pdf" | "docx" | "txt" | "md";
  state: VersionState;
  size_bytes: number | null;
  page_count: number | null;
  pages_read: number;
  ocr_waiting: number;
  ocr_low: number;
  ocr_approved: boolean;
  error: string | null;
  created_at: string;
};

export type Reservation = {
  document_id: string;
  version_id: string;
  expires_at: string;
  max_bytes: number;
};

export type OcrEstimate = {
  pages: number;
  cached: number;
  to_bill: number;
  provider: Provider | null;
  model: string | null;
  month: string;
  month_cap: number;
  month_left: number;
  blocked: string | null;
  low_confidence_pages: number[];
};

export type Deletion = {
  target_type: string;
  target_id: string;
  requested_at: string;
  attempts: number;
  error: string | null;
  stuck: boolean;
};

export type OcrSettings = {
  provider: Provider | null;
  model: string | null;
  paid_tier_confirmed: boolean;
  choices: { provider: Provider; models: string[] }[];
  month: string;
  month_cap: number;
  month_reserved: number;
  month_used: number;
};

/** `code` is a short error name that lib/i18n translates. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
  ) {
    super(code);
  }
}

/** Sends the file itself as the request body, so the server can count and check it as it
 * arrives. `fetch` cannot report upload progress, so this uses a request object. */
export function uploadFile(
  path: string,
  file: File,
  onProgress: (sent: number, total: number) => void,
): Promise<DocumentVersion> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("PUT", `/api${path}`);
    request.setRequestHeader("Content-Type", "application/octet-stream");
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded, event.total);
    };
    request.onerror = () => reject(new ApiError(0, "upload_interrupted"));
    request.onload = () => {
      let data: { detail?: unknown } | null = null;
      try {
        data = JSON.parse(request.responseText);
      } catch {
        // Not from our API, for example a proxy error page.
      }
      if (request.status >= 200 && request.status < 300) resolve(data as unknown as DocumentVersion);
      else reject(new ApiError(request.status, typeof data?.detail === "string" ? data.detail : "unknown"));
    };
    request.send(file);
  });
}

export async function api<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  let data: unknown = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    // Not from our API, for example a proxy error page.
  }
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(response.status, typeof detail === "string" ? detail : "unknown");
  }
  return data as T;
}

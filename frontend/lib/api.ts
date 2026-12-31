export type Role = "admin" | "staff" | "client";
export const roles: Role[] = ["admin", "staff", "client"];

export type Me = {
  email: string;
  operator: boolean;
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
  kind: "pdf" | "docx" | "txt" | "md" | "xlsx" | "csv";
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

export type ChatSettings = {
  provider: Provider | null;
  model: string | null;
  paid_tier_confirmed: boolean;
  retention_days: number;
  daily_question_quota: number;
  choices: { provider: Provider; models: string[] }[];
  verification_mode: "standard" | "strict";
  check_provider: Provider | null;
  check_model: string | null;
  check_paid_tier_confirmed: boolean;
  check_choices: { provider: Provider; models: string[] }[];
};

export type Preset = {
  name_en: string;
  name_ar: string;
  welcome_en: string;
  welcome_ar: string;
  disclaimer_en: string;
  disclaimer_ar: string;
  starters_en: string[];
  starters_ar: string[];
  strict: boolean;
  /** False until strict values are measured for the models in use. */
  strict_available: boolean;
};

export type Usage = {
  days: number;
  questions_today: number;
  questions_period: number;
  former_members_period: number;
  providers: { provider: string; answers: number }[];
  members: { email: string; today: number; period: number; daily_quota: number }[];
  pages: number;
  page_limit: number;
  people: number;
  invited: number;
  member_limit: number;
  ocr_used: number;
  ocr_reserved: number;
  ocr_limit: number;
};

export type AuditEntry = {
  id: string;
  created_at: string;
  action: string;
  actor: "member" | "former_member" | "operator" | "system";
  actor_email: string | null;
  target: string | null;
};
/** `next` goes into `before` for the following page. */
export type AuditPage = { entries: AuditEntry[]; next: string | null };

export type VoiceChoice = {
  provider: Provider;
  stt_models: string[];
  tts_models: string[];
  /** For each speaking model, only its own. Empty when the provider publishes none: a name may be
   * typed or left out. Null when the key must be tested again to know them. */
  voices: Record<string, string[] | null>;
};

export type VoiceSettings = {
  /** The server reads answers aloud by itself, so there is no speaking model to choose. */
  local_speaker: boolean;
  stt_provider: Provider | null;
  stt_model: string | null;
  tts_provider: Provider | null;
  tts_model: string | null;
  tts_voice: string | null;
  paid_tier_confirmed: boolean;
  choices: VoiceChoice[];
};

export type Citation = {
  /** Empty when the member can no longer open the source. */
  id: string | null;
  marker: number;
  document_id: string | null;
  title: string | null;
  /** The sheet of a spreadsheet. */
  sheet: string | null;
  page_start: number;
  page_end: number;
  available: boolean;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  language: string;
  refusal: string | null;
  stopped: boolean;
  /** A spoken answer that ended early. The text is what was played. */
  interrupted: boolean;
  /** On an answer to a follow-up question: the complete question it was made from. */
  understood_as: string | null;
  reported: boolean;
  created_at: string;
  citations: Citation[];
};

export type Conversation = { id: string; title: string; updated_at: string };
export type ConversationWithMessages = Conversation & { messages: ChatMessage[] };

export type CitationView = {
  id: string;
  marker: number;
  document_id: string;
  title: string;
  page_start: number;
  page_end: number;
  passage: string;
  page_text: string;
  current: boolean;
};

export type ReportReason = "wrong" | "not_supported" | "harmful" | "other";
export const reportReasons: ReportReason[] = ["wrong", "not_supported", "harmful", "other"];

export type Report = {
  id: string;
  reason: ReportReason;
  note: string | null;
  created_at: string;
  reviewed: boolean;
  question: string | null;
  understood_as: string | null;
  answer: string;
  citations: Citation[];
};

/** One event of a streamed answer (backend app/api/chat.py). */
export type AnswerEvent =
  | { kind: "conversation"; id: string }
  | { kind: "started"; language: string }
  | { kind: "understood"; text: string }
  | { kind: "sentence"; text: string }
  | { kind: "refusal"; code: string; text: string }
  | { kind: "stopped"; text: string }
  | { kind: "done"; message_id: string };

/** Sends a question and calls `onEvent` for each part of the answer as it arrives. */
export async function streamAnswer(
  path: string,
  body: unknown,
  onEvent: (event: AnswerEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await fetch(`/api${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) {
    let detail: unknown = null;
    try {
      detail = ((await response.json()) as { detail?: unknown }).detail;
    } catch {
      // Not from our API.
    }
    throw new ApiError(response.status, typeof detail === "string" ? detail : "unknown");
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    pending += value;
    let end = pending.indexOf("\n\n");
    while (end >= 0) {
      const block = pending.slice(0, end);
      pending = pending.slice(end + 2);
      let kind = "";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) kind = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (kind && data) onEvent({ kind, ...JSON.parse(data) } as AnswerEvent);
      end = pending.indexOf("\n\n");
    }
  }
}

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

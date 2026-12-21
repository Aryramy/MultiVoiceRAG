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

/** `code` is a short error name that lib/i18n translates. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
  ) {
    super(code);
  }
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

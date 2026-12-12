import type { SupabaseClient } from "@supabase/supabase-js";

const apiOrigin = (process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

export type Language = "en" | "hi";
export type Difficulty = "easy" | "medium" | "hard";
export type SourceKind = "pdf" | "text" | "url";
export type StudyDocument = {
  id: string;
  title: string;
  kind: SourceKind;
  status: "pending" | "processing" | "needs_review" | "failed" | "ready";
};
export type ReviewSpan = { start: number; end: number };
export type ReviewPage = {
  page_number: number;
  status: "needs_review" | "confirmed" | "skipped" | "failed";
  draft_text: string;
  uncertain_spans: ReviewSpan[];
  confirmed_text: string | null;
};
export type ReviewState = { document_id: string; pages: ReviewPage[] };
export type Topic = { id: string; title: string; difficulty: Difficulty };
export type Mastery = {
  topic_id: string;
  document_id: string;
  topic_title: string;
  document_title: string;
  low_score_count: number;
  graded_attempt_count: number;
  is_weak: boolean;
  difficulty: Difficulty;
};
export type QuestionKind = "causal" | "counterfactual" | "paraphrase" | "error_diagnosis";
export type QuestionMode = "practice" | "review";
export type Question = {
  id: string;
  prompt: string;
  language: Language;
  difficulty: Difficulty;
  kind: QuestionKind;
  mode: QuestionMode;
};
export type Review = {
  topic_id: string;
  document_id: string;
  topic_title: string;
  document_title: string;
  difficulty: Difficulty;
  stage: number;
  interval_days: number;
  due_at: string;
  is_due: boolean;
};
export type Evidence = {
  chunk_id: string;
  quote: string;
  page_number: number | null;
  paragraph_number: number | null;
};
export type Attempt = { score: number | null; feedback: string; evidence: Evidence[] };
export type AskResult = { status: "answered" | "outside_source"; answer: string; evidence: Evidence[] };
export type SourceChunk = { id: string; paragraph_number: number; content: string };
export type AuthConfig = { supabase_url: string; supabase_publishable_key: string };
export type Transcript = { text: string };

export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function request(path: string, init: RequestInit = {}) {
  let response: Response;
  try {
    response = await fetch(`${apiOrigin}${path}`, { cache: "no-store", ...init });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError("Could not connect to GroundTutor. Check your connection and try again.", 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    let message = "Something went wrong. Try again.";
    let code: string | undefined;
    if (response.status === 401) {
      message = "Your study session expired. Reconnect or reload to continue.";
      code = "session_expired";
    } else if (typeof detail === "string") {
      message = detail;
    } else if (typeof detail?.message === "string") {
      message = detail.message;
      if (typeof detail?.code === "string") code = detail.code;
    } else if (response.status === 422) {
      message = "Check the fields and try again.";
    }
    throw new ApiError(message, response.status, code);
  }
  return response;
}

export async function authConfig(signal: AbortSignal): Promise<AuthConfig> {
  return (await request("/auth/config", { signal })).json();
}

export function tutorApi(auth: SupabaseClient) {
  async function authorized(path: string, signal?: AbortSignal, body?: object, method?: string) {
    const runWithToken = (accessToken: string) => {
      const headers: Record<string, string> = { Authorization: `Bearer ${accessToken}` };
      if (body) headers["Content-Type"] = "application/json";
      return request(path, {
        method: method ?? (body ? "POST" : "GET"),
        headers,
        signal,
        body: body && JSON.stringify(body),
      });
    };
    const { data: { session } } = await auth.auth.getSession();
    if (!session) throw new ApiError("Your study session expired. Reload or reconnect to continue.", 401, "session_expired");
    try {
      return await runWithToken(session.access_token);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        const refreshed = await auth.auth.refreshSession();
        if (refreshed.data.session?.access_token) {
          return await runWithToken(refreshed.data.session.access_token);
        }
      }
      throw error;
    }
  }

  return {
    async get<T>(path: string, signal?: AbortSignal): Promise<T> {
      return (await authorized(path, signal)).json();
    },
    async post<T>(path: string, body?: object, signal?: AbortSignal): Promise<T> {
      return (await authorized(path, signal, body, "POST")).json();
    },
    async deleteDocument(documentId: string) {
      await authorized(`/documents/${documentId}`, undefined, undefined, "DELETE");
    },
    async pdf(documentId: string, signal: AbortSignal): Promise<Blob> {
      return (await authorized(`/documents/${documentId}/pdf`, signal)).blob();
    },
    async reviewImage(documentId: string, page: number, signal: AbortSignal): Promise<Blob> {
      return (await authorized(`/documents/${documentId}/review/${page}/image`, signal)).blob();
    },
  };
}

export type TutorApi = ReturnType<typeof tutorApi>;

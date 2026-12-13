"use client";

import { createClient, type Session, type SupabaseClient } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { BooksMark, HeroBooksIllustration } from "@/components/ui/books-brand";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import {
  IconArrowRight,
  IconBooks,
  IconCalendarClock,
  IconCamera,
  IconChart,
  IconCheckCircle,
  IconFileText,
  IconGlobe,
  IconNote,
  IconPlus,
} from "@/components/ui/icons";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";

import DeleteMaterial from "./delete-material";
import DueReviews from "./due-reviews";
import ErrorNotice from "./error-notice";
import MasteryDashboard from "./mastery-dashboard";
import ReviewPanel from "./review-panel";
import StudySession from "./study-session";
import {
  authConfig,
  tutorApi,
  type AuthConfig,
  type QuestionMode,
  type Review,
  type SourceKind,
  type StudyDocument,
  type TutorApi,
} from "./tutor-api";

const kinds = { text: "Pasted notes", pdf: "PDF", url: "Web page" } satisfies Record<SourceKind, string>;
type ImportKind = SourceKind | "photo";
const importKinds = { ...kinds, photo: "Handwritten photo" } satisfies Record<ImportKind, string>;
const states = {
  pending: "Awaiting preparation", processing: "Preparing", needs_review: "Needs review",
  failed: "Needs attention", ready: "Ready",
};
const pageSize = 25;

function SourceKindBadgeIcon({ kind, active }: { kind: SourceKind; active?: boolean }) {
  const tone =
    active
      ? "bg-white text-accent border border-accent/20"
      : kind === "pdf"
        ? "bg-surface-sky text-sky-ink"
        : kind === "url"
          ? "bg-surface-mint text-positive"
          : "bg-surface-lavender text-accent";
  return (
    <span className={cn("source-kind-chip", tone)} aria-hidden="true">
      {kind === "pdf" ? <IconFileText /> : kind === "url" ? <IconGlobe /> : <IconNote />}
    </span>
  );
}

export default function TutorWorkspace() {
  const [queries] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false } } }));
  return <QueryClientProvider client={queries}><Connect /></QueryClientProvider>;
}

function Connect() {
  const config = useQuery({ queryKey: ["auth-config"], queryFn: ({ signal }) => authConfig(signal), staleTime: Infinity });
  if (config.data) return <StudyAccess config={config.data} />;
  return (
    <main id="main-content" tabIndex={-1} className="mx-auto flex min-h-[60dvh] w-full max-w-xl flex-col items-start justify-center gap-4 px-4 outline-none sm:px-8">
      {config.isPending ? <p role="status">Connecting to your workspace…</p> :
        <><ErrorNotice error={config.error} /><Button onClick={() => config.refetch()}>Reconnect</Button></>}
    </main>
  );
}

function StudyAccess({ config }: { config: AuthConfig }) {
  const [auth] = useState(() => createClient(config.supabase_url, config.supabase_publishable_key));
  const [session, setSession] = useState<Session | null>();
  const previousLearnerRef = useRef<string | null>(null);
  const queries = useQueryClient();
  useEffect(() => {
    const { data: { subscription } } = auth.auth.onAuthStateChange((_event, value) => {
      const nextId = value?.user?.id ?? null;
      if (!value || (previousLearnerRef.current && previousLearnerRef.current !== nextId)) {
        queries.removeQueries({ queryKey: ["learner"] });
      }
      previousLearnerRef.current = nextId;
      setSession(value);
    });
    return () => subscription.unsubscribe();
  }, [auth, queries]);
  const start = useMutation({
    mutationFn: async () => {
      const result = await auth.auth.signInAnonymously();
      if (result.error) throw new Error("Could not start a study session. Try again in a moment.");
    },
  });

  if (session) return <Library key={session.user.id} auth={auth} learnerId={session.user.id} />;
  return (
    <main id="main-content" tabIndex={-1} className="landing-shell">
      <section className="landing">
        <div className="landing-copy animate-enter">
          <BooksMark size="lg" />
          <h1>Study from your own material</h1>
          <p className="landing-sub">
            Add a PDF, a handwritten photo, paste your notes, or import a web page. Practice in English or Hindi and open the exact source behind your feedback.
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <Button size="lg" className="min-h-11 px-7" disabled={session === undefined || start.isPending} onClick={() => start.mutate()}>
              {session === undefined ? "Connecting…" : start.isPending ? "Starting…" : "Start studying"}
            </Button>
            <span
              className="grid size-11 shrink-0 place-items-center rounded-full bg-surface-lavender text-accent"
              aria-hidden="true"
            >
              <IconArrowRight />
            </span>
          </div>
          <ErrorNotice error={start.error} />
        </div>
        <div className="landing-visual animate-enter" style={{ "--enter-delay": "80ms" } as CSSProperties} aria-hidden="true">
          <div className="landing-illustration-wrap">
            <HeroBooksIllustration />
          </div>
          <div className="preview-card">
            <p className="preview-kind">Cause and effect</p>
            <p className="preview-prompt">Why do plants release oxygen during photosynthesis?</p>
            <p className="preview-answer">Light reactions split water in the thylakoid membranes, releasing oxygen as a byproduct…</p>
            <div className="preview-row">
              <span className="preview-score">92 / 100</span>
              <span className="citation-locator">Page 3 <span aria-hidden="true">↗</span></span>
            </div>
          </div>
        </div>
      </section>
      <section className="landing-steps" aria-label="How studying works">
        <div className="landing-step animate-enter" style={{ "--enter-delay": "120ms" } as CSSProperties}>
          <span className="landing-step-badge bg-surface-sky text-sky-ink">01</span>
          <h2>Add your material</h2>
          <p>Import a PDF, a handwritten photo, pasted notes, or a public page</p>
        </div>
        <div className="landing-step animate-enter" style={{ "--enter-delay": "170ms" } as CSSProperties}>
          <span className="landing-step-badge bg-surface-lavender text-accent">02</span>
          <h2>Answer real questions</h2>
          <p>Cause and effect, what-ifs, explanations, and error spotting in English or Hindi</p>
        </div>
        <div className="landing-step animate-enter" style={{ "--enter-delay": "220ms" } as CSSProperties}>
          <span className="landing-step-badge bg-surface-mint text-positive">03</span>
          <h2>Open the evidence</h2>
          <p>Every score links to the exact page or passage it came from</p>
        </div>
      </section>
    </main>
  );
}

function Library({ auth, learnerId }: { auth: SupabaseClient; learnerId: string }) {
  const api = useMemo(() => tutorApi(auth), [auth]);
  const queries = useQueryClient();
  const [selectedId, setSelectedId] = useState<string>();
  const [page, setPage] = useState(0);
  const [showImport, setShowImport] = useState(false);
  const [view, setView] = useState<"study" | "reviews" | "mastery">("study");
  const [practiceTarget, setPracticeTarget] = useState<{
    documentId: string;
    topicId: string;
    mode: QuestionMode;
    launch: number;
  }>();
  const [libraryMessage, setLibraryMessage] = useState("");
  const libraryHeadingRef = useRef<HTMLHeadingElement>(null);
  const studyHeadingRef = useRef<HTMLHeadingElement>(null);
  const pendingFocusRef = useRef<"study" | "library" | null>(null);
  const libraryKey = ["learner", learnerId, "documents"];
  const reconnect = () => {
    void auth.auth.signOut();
  };

  const reviewsSummary = useQuery({
    queryKey: ["learner", learnerId, "reviews", "summary"],
    queryFn: ({ signal }) => api.get<Review[]>("/reviews?limit=51&offset=0", signal),
    staleTime: 10_000,
  });
  const hasOverflowReviews = (reviewsSummary.data?.length ?? 0) > 50;
  const dueReviewsOverflow = useQuery({
    queryKey: ["learner", learnerId, "reviews", "count"],
    queryFn: ({ signal }) => api.get<Review[]>("/reviews?due_only=true&limit=51&offset=0", signal),
    enabled: hasOverflowReviews,
    staleTime: 10_000,
  });
  const dueCountLabel = hasOverflowReviews
    ? (dueReviewsOverflow.data
        ? (dueReviewsOverflow.data.length > 50 ? "50+" : String(dueReviewsOverflow.data.length))
        : null)
    : (reviewsSummary.data
        ? String(reviewsSummary.data.filter((row) => row.is_due).length)
        : null);

  const documents = useQuery({
    queryKey: [...libraryKey, "page", page],
    queryFn: ({ signal }) => api.get<StudyDocument[]>(`/documents?limit=${pageSize + 1}&offset=${page * pageSize}`, signal),
    staleTime: 10_000,
  });
  const activeId = selectedId ?? documents.data?.[0]?.id;
  const listedDoc = documents.data?.find((item) => item.id === activeId);
  const current = useQuery({
    queryKey: [...libraryKey, activeId],
    queryFn: ({ signal }) => api.get<StudyDocument>(`/documents/${activeId}`, signal),
    initialData: listedDoc,
    enabled: !!activeId && (!listedDoc || listedDoc.status === "processing"),
    refetchInterval: (query) => query.state.data?.status === "processing" ? 3000 : false,
    staleTime: 10_000,
  });
  const prepare = useMutation({
    mutationFn: (id: string) => api.post<StudyDocument>(`/documents/${id}/prepare`),
    onSuccess: (prepared) => {
      queries.setQueryData([...libraryKey, prepared.id], prepared);
      queries.setQueriesData<StudyDocument[]>({ queryKey: [...libraryKey, "page"] }, (rows) =>
        rows?.map((row) => row.id === prepared.id ? prepared : row),
      );
      void queries.invalidateQueries({ queryKey: [...libraryKey, "page"] });
    },
    onError: async (_error, id) => {
      await queries.invalidateQueries({ queryKey: [...libraryKey, "page"] });
      queries.removeQueries({ queryKey: [...libraryKey, id], exact: true });
    },
  });
  const document = listedDoc && listedDoc.status !== "processing" && (!current.data || current.data.id !== listedDoc.id)
    ? listedDoc
    : current.data;
  const importing = document?.id === prepare.variables && prepare.isPending;
  const visible = documents.data?.slice(0, pageSize) ?? [];
  const [language, setLanguage] = useState<"en" | "hi">("en");

  useEffect(() => {
    const target = pendingFocusRef.current;
    if (!target) return;
    if (target === "study" && view === "study") {
      if (studyHeadingRef.current) {
        pendingFocusRef.current = null;
        studyHeadingRef.current.focus();
      } else if (!activeId && documents.isSuccess) {
        pendingFocusRef.current = null;
        libraryHeadingRef.current?.focus();
      }
    } else if (target === "library" && view === "study") {
      pendingFocusRef.current = null;
      const fallbackInput = window.document.getElementById("material-kind");
      if (!activeId && fallbackInput instanceof HTMLElement) {
        fallbackInput.focus();
      } else {
        libraryHeadingRef.current?.focus();
      }
    }
  }, [view, document?.id, activeId, documents.isSuccess]);

  async function removeFromLibrary(documentId: string) {
    const pages = { queryKey: [...libraryKey, "page"] };
    await queries.cancelQueries(pages);
    queries.setQueriesData<StudyDocument[]>(pages, (rows) => rows?.filter((row) => row.id !== documentId));
    queries.removeQueries({
      predicate: ({ queryKey }) => queryKey[0] === "learner" && queryKey[1] === learnerId && queryKey.includes(documentId),
    });
    queries.removeQueries({ queryKey: ["learner", learnerId, "mastery"] });
    queries.removeQueries({ queryKey: ["learner", learnerId, "reviews", "due"] });
    setSelectedId((selected) => selected === documentId ? undefined : selected);
    setPracticeTarget((target) => target?.documentId === documentId ? undefined : target);
    setPage(0);
    setLibraryMessage("Material deleted.");
    pendingFocusRef.current = "library";
    void queries.invalidateQueries(pages);
    void queries.invalidateQueries({ queryKey: ["learner", learnerId, "mastery"] });
    void queries.invalidateQueries({ queryKey: ["learner", learnerId, "reviews"] });
  }

  return (
    <main id="main-content" tabIndex={-1} className="workspace">
      <div className="workspace-heading">
        <div><h1>Your study desk</h1><p>Practice with answers grounded in your material.</p></div>
        <Field className="language-field">
          <FieldLabel htmlFor="language">Tutor language</FieldLabel>
          <select id="language" value={language} onChange={(event) => setLanguage(event.target.value === "hi" ? "hi" : "en")}>
            <option value="en">English</option><option value="hi" lang="hi">हिन्दी</option>
          </select>
        </Field>
      </div>
      <nav className="mb-6 flex flex-wrap gap-2" aria-label="Workspace view">
        <Button variant={view === "study" ? "default" : "outline"} className="min-h-9" aria-pressed={view === "study"} onClick={() => setView("study")}>
          <IconBooks />
          <span>Study desk</span>
        </Button>
        <Button variant={view === "reviews" ? "default" : "outline"} className="min-h-9" aria-pressed={view === "reviews"} onClick={() => setView("reviews")}>
          <IconCalendarClock />
          <span>Due reviews</span>
          {dueCountLabel !== null && (
            <Badge
              variant={view === "reviews" ? "secondary" : "outline"}
              className={cn(
                "ml-1",
                dueCountLabel !== "0" && view !== "reviews" && "border-transparent bg-surface-apricot text-warning-ink",
              )}
            >
              {dueCountLabel}
            </Badge>
          )}
        </Button>
        <Button variant={view === "mastery" ? "default" : "outline"} className="min-h-9" aria-pressed={view === "mastery"} onClick={() => setView("mastery")}>
          <IconChart />
          <span>Mastery</span>
        </Button>
      </nav>
      <p role="status" className="sr-only">{libraryMessage}</p>
      {view === "reviews" && (
        <DueReviews
          api={api}
          learnerId={learnerId}
          summaryData={reviewsSummary.data}
          summaryPending={reviewsSummary.isPending}
          summaryError={reviewsSummary.error}
          onRetrySummary={() => void reviewsSummary.refetch()}
          onReconnect={reconnect}
          onStartReview={(review) => {
            pendingFocusRef.current = "study";
            setSelectedId(review.document_id);
            setPracticeTarget((previous) => ({
              documentId: review.document_id,
              topicId: review.topic_id,
              mode: "review",
              launch: (previous?.launch ?? 0) + 1,
            }));
            setView("study");
          }}
          onReturnToStudy={() => {
            pendingFocusRef.current = "study";
            setPracticeTarget((previous) =>
              previous ? { ...previous, mode: "practice" } : undefined,
            );
            setView("study");
          }}
        />
      )}
      {view === "mastery" && <MasteryDashboard api={api} learnerId={learnerId} onReconnect={reconnect} onPractice={(topic) => {
        pendingFocusRef.current = "study";
        setSelectedId(topic.document_id);
        setPracticeTarget((previous) => ({
          documentId: topic.document_id,
          topicId: topic.topic_id,
          mode: "practice",
          launch: (previous?.launch ?? 0) + 1,
        }));
        setView("study");
      }} />}
      <div className={cn("workspace-grid", view !== "study" && "hidden!")}>
        <Card className="library">
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
            <CardTitle ref={libraryHeadingRef} id="library-heading" tabIndex={-1} role="heading" aria-level={2} className="outline-none">Your material</CardTitle>
            {visible.length > 0 && <Button variant="outline" size="sm" className="min-h-9" aria-expanded={showImport} onClick={() => setShowImport(!showImport)}>
              {!showImport && <IconPlus />}
              <span>{showImport ? "Close import" : "Add material"}</span>
            </Button>}
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {documents.isPending && <p role="status">Loading your material…</p>}
            <ErrorNotice error={documents.error} onReconnect={reconnect} />
            {documents.isError && <Button variant="outline" className="min-h-9 self-start" onClick={() => documents.refetch()}>Reload library</Button>}
            {(showImport || (documents.isSuccess && !visible.length && page === 0)) &&
              <ImportForm api={api} onReconnect={reconnect} onImported={(added) => {
                queries.setQueryData([...libraryKey, added.id], added);
                queries.setQueriesData<StudyDocument[]>({ queryKey: [...libraryKey, "page", 0] }, (rows) =>
                  rows ? [added, ...rows.filter((row) => row.id !== added.id)] : [added],
                );
                setSelectedId(added.id);
                setPage(0);
                setShowImport(false);
                prepare.mutate(added.id);
              }} preparing={prepare.isPending} />}
            {visible.length > 0 && <ul className="source-list">
              {visible.map((item) => {
                const status = states[item.id === document?.id ? document.status : item.status];
                const isActive = item.id === activeId;
                return (
                  <li key={item.id}>
                    <button type="button" className={cn("source-item", isActive && "source-item-active")}
                      aria-current={isActive ? "true" : undefined} onClick={() => {
                        setSelectedId(item.id);
                        setPracticeTarget(undefined);
                      }}>
                      <SourceKindBadgeIcon kind={item.kind} active={isActive} />
                      <span className="flex min-w-0 flex-col gap-1">
                        <span className="source-item-title">{item.title}</span>
                        <span className="source-item-meta">{kinds[item.kind]}</span>
                        <span className="source-item-status" data-ready={status === states.ready}>{status}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>}
            {(page > 0 || (documents.data?.length ?? 0) > pageSize) && <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
              <Button size="sm" variant="outline" disabled={(documents.data?.length ?? 0) <= pageSize} onClick={() => setPage(page + 1)}>Next</Button>
            </div>}
          </CardContent>
        </Card>
        <div className="study-column">
          <ErrorNotice error={current.error} onReconnect={reconnect} />
          {current.isError && <Button variant="outline" className="min-h-9 self-start" onClick={() => current.refetch()}>Reload material</Button>}
          {activeId && !document && current.isPending && <p role="status">Opening material…</p>}
          {!activeId && documents.isSuccess && <Card className="workspace-empty">
            <CardHeader className="items-center sm:items-start">
              <span className="mb-2 grid size-12 place-items-center rounded-2xl bg-surface-periwinkle text-foreground" aria-hidden="true">
                <IconBooks className="size-6" />
              </span>
              <CardTitle role="heading" aria-level={2}>Add your first source</CardTitle>
              <CardDescription>Once your material is ready, choose a topic, answer a practice question, or ask about the source.</CardDescription>
            </CardHeader>
          </Card>}
          {document && <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="secondary">{kinds[document.kind]}</Badge>
                <span className={cn(
                  "inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium",
                  document.status === "ready"
                    ? "bg-surface-mint text-positive"
                    : document.status === "failed"
                      ? "bg-surface-orchid text-orchid-ink"
                      : "bg-surface-apricot text-warning-ink",
                )}>
                  {document.status === "ready" && <IconCheckCircle className="size-3.5" />}
                  <span>{states[document.status]}</span>
                </span>
                <div className="ml-auto"><DeleteMaterial key={document.id} api={api} document={document} onDeleted={removeFromLibrary} onReconnect={reconnect} /></div>
              </div>
              <CardTitle ref={studyHeadingRef} id="study-document-heading" tabIndex={-1} role="heading" aria-level={2} className="document-title outline-none">{document.title}</CardTitle>
            </CardHeader>
            {document.status !== "ready" && document.status !== "needs_review" && <CardContent className="flex flex-col items-start gap-3">
              {importing ? <p role="status">Reading your material and finding study topics. This can take a minute.</p> :
                <Button className="min-h-10" disabled={prepare.isPending} onClick={() => prepare.mutate(document.id)}>
                  {document.status === "pending" ? "Prepare material" : document.status === "failed" ? "Retry preparation" : "Check or resume preparation"}
                </Button>}
              {document.id === prepare.variables && <ErrorNotice error={prepare.error} onReconnect={reconnect} />}
            </CardContent>}
            {document.status === "needs_review" &&
              <ReviewPanel api={api} learnerId={learnerId} document={document}
                onContinue={() => prepare.mutate(document.id)} continuing={prepare.isPending}
                continueError={document.id === prepare.variables ? prepare.error : null}
                onReconnect={reconnect} />}
            {document.status === "ready" &&
              <StudySession
                key={`${document.id}:${language}:${practiceTarget?.launch ?? 0}`}
                document={document}
                language={language}
                learnerId={learnerId}
                api={api}
                reviewsSummary={reviewsSummary.data}
                onReconnect={reconnect}
                preferredTopicId={practiceTarget?.documentId === document.id ? practiceTarget.topicId : undefined}
                initialQuestionMode={practiceTarget?.documentId === document.id ? practiceTarget.mode : "practice"}
                onOpenReviews={() => setView("reviews")}
                onExitReviewMode={() =>
                  setPracticeTarget((previous) =>
                    previous ? { ...previous, mode: "practice" } : undefined,
                  )
                }
              />}
          </Card>}
        </div>
      </div>
    </main>
  );
}

function ImportForm({
  api,
  onImported,
  preparing,
  onReconnect,
}: {
  api: TutorApi;
  onImported: (document: StudyDocument) => void;
  preparing: boolean;
  onReconnect?: () => void;
}) {
  const [kind, setKind] = useState<ImportKind>("text");
  const upload = useMutation({
    mutationFn: async (form: FormData) => {
      const input = { title: String(form.get("title")).trim(), kind };
      if (kind === "text") return api.post<StudyDocument>("/documents", { ...input, text: String(form.get("notes")).trim() });
      if (kind === "url") return api.post<StudyDocument>("/documents", { ...input, url: String(form.get("url")).trim() });
      const field = kind === "photo" ? "photo" : "pdf";
      const label = kind === "photo" ? "photo" : "PDF";
      const file = form.get(field);
      if (!(file instanceof File) || !file.size) throw new Error(`Choose a ${label} to upload.`);
      if (file.size > 8 * 1024 * 1024) throw new Error(`Choose a ${label} smaller than 8 MiB.`);
      const url = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(new Error(`Could not read this ${label}.`));
        reader.readAsDataURL(file);
      });
      return api.post<StudyDocument>("/documents", { ...input, content_base64: url.slice(url.indexOf(",") + 1) });
    },
    onSuccess: onImported,
  });
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!upload.isPending) upload.mutate(new FormData(event.currentTarget));
  }

  return (
    <form onSubmit={submit} className="rounded-2xl border border-border bg-deep/55 p-4">
      <fieldset disabled={upload.isPending || preparing}>
        <FieldGroup className="gap-4">
          <Field><FieldLabel htmlFor="material-kind">Source type</FieldLabel>
            <select id="material-kind" value={kind} onChange={(event) => {
              setKind(event.target.value as ImportKind);
              if (upload.error) upload.reset();
            }}>
              {Object.entries(importKinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </Field>
          <Field><FieldLabel htmlFor="material-title">Title</FieldLabel>
            <Input id="material-title" name="title" required maxLength={160} placeholder="e.g. Plant biology" />
          </Field>
          {kind === "text" && <Field><FieldLabel htmlFor="notes">Study notes</FieldLabel>
            <Textarea id="notes" name="notes" required maxLength={100000} rows={5} placeholder="Paste your material here" />
          </Field>}
          {kind === "url" && <Field><FieldLabel htmlFor="url">Public page URL</FieldLabel>
            <Input id="url" name="url" type="url" required placeholder="https://example.com/article" />
          </Field>}
          {kind === "pdf" && <Field><FieldLabel htmlFor="source-pdf">PDF file (up to 8 MiB)</FieldLabel>
            <Input id="source-pdf" name="pdf" type="file" accept=".pdf,application/pdf" required />
          </Field>}
          {kind === "photo" && <Field><FieldLabel htmlFor="source-photo" className="items-center">
            <IconCamera className="size-3.5 text-accent" />
            <span>Handwritten photo, PNG, JPEG, or WebP (up to 8 MiB)</span>
          </FieldLabel>
            <Input id="source-photo" name="photo" type="file" accept="image/png,image/jpeg,image/webp" required />
          </Field>}
          <Button type="submit" className="min-h-10">{upload.isPending ? "Uploading…" : "Import material"}</Button>
          <ErrorNotice error={upload.error} onReconnect={onReconnect} />
        </FieldGroup>
      </fieldset>
    </form>
  );
}

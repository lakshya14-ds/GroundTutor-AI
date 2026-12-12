"use client";

import { createClient, type Session, type SupabaseClient } from "@supabase/supabase-js";
import { QueryClient, QueryClientProvider, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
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

export default function TutorWorkspace() {
  const [queries] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false } } }));
  return <QueryClientProvider client={queries}><Connect /></QueryClientProvider>;
}

function Connect() {
  const config = useQuery({ queryKey: ["auth-config"], queryFn: ({ signal }) => authConfig(signal), staleTime: Infinity });
  if (config.data) return <StudyAccess config={config.data} />;
  return (
    <main className="welcome">
      {config.isPending ? <p role="status">Connecting to your workspace…</p> :
        <><ErrorNotice error={config.error} /><Button onClick={() => config.refetch()}>Reconnect</Button></>}
    </main>
  );
}

function StudyAccess({ config }: { config: AuthConfig }) {
  const [auth] = useState(() => createClient(config.supabase_url, config.supabase_publishable_key));
  const [session, setSession] = useState<Session | null>();
  const queries = useQueryClient();
  useEffect(() => {
    const { data: { subscription } } = auth.auth.onAuthStateChange((_event, value) => {
      if (!value) queries.removeQueries({ queryKey: ["learner"] });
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
    <main className="welcome">
      <span className="brand-icon brand-icon-large" aria-hidden="true">G</span>
      <h1>Study from your own material</h1>
      <p className="max-w-md text-muted-foreground">
        Add a PDF, a handwritten photo, paste your notes, or import a web page. Practice in English or Hindi and open the exact source behind your feedback.
      </p>
      <Button size="lg" disabled={session === undefined || start.isPending} onClick={() => start.mutate()}>
        {session === undefined ? "Connecting…" : start.isPending ? "Starting…" : "Start studying"}
      </Button>
      <ErrorNotice error={start.error} />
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
  const libraryKey = ["learner", learnerId, "documents"];
  const dueReviews = useQuery({
    queryKey: ["learner", learnerId, "reviews", "count"],
    queryFn: ({ signal }) => api.get<Review[]>("/reviews?due_only=true&limit=51&offset=0", signal),
  });
  const dueCountLabel = dueReviews.data
    ? (dueReviews.data.length > 50 ? "50+" : String(dueReviews.data.length))
    : null;
  const documents = useQuery({
    queryKey: [...libraryKey, "page", page],
    queryFn: ({ signal }) => api.get<StudyDocument[]>(`/documents?limit=${pageSize + 1}&offset=${page * pageSize}`, signal),
  });
  const activeId = selectedId ?? documents.data?.[0]?.id;
  const current = useQuery({
    queryKey: [...libraryKey, activeId],
    queryFn: ({ signal }) => api.get<StudyDocument>(`/documents/${activeId}`, signal),
    enabled: !!activeId,
    refetchInterval: (query) => query.state.data?.status === "processing" ? 3000 : false,
  });
  const prepare = useMutation({
    mutationFn: (id: string) => api.post<StudyDocument>(`/documents/${id}/prepare`),
    onSuccess: (document) => { queries.setQueryData([...libraryKey, document.id], document); },
    onSettled: () => { void queries.invalidateQueries({ queryKey: libraryKey }); },
  });
  const importing = current.data?.id === prepare.variables && prepare.isPending;
  const visible = documents.data?.slice(0, pageSize) ?? [];
  const document = current.data;
  const [language, setLanguage] = useState<"en" | "hi">("en");

  async function removeFromLibrary(documentId: string) {
    const pages = { queryKey: [...libraryKey, "page"] };
    await queries.cancelQueries(pages);
    queries.setQueriesData<StudyDocument[]>(pages, (rows) => rows?.filter((row) => row.id !== documentId));
    queries.removeQueries({
      predicate: ({ queryKey }) => queryKey[0] === "learner" && queryKey[1] === learnerId && queryKey.includes(documentId),
    });
    setSelectedId((selected) => selected === documentId ? undefined : selected);
    setPracticeTarget((target) => target?.documentId === documentId ? undefined : target);
    setPage(0);
    setLibraryMessage("Material deleted.");
    void queries.invalidateQueries(pages);
    void queries.invalidateQueries({ queryKey: ["learner", learnerId, "mastery"] });
    void queries.invalidateQueries({ queryKey: ["learner", learnerId, "reviews"] });
  }

  return (
    <main className="workspace">
      <div className="workspace-heading">
        <div><h1>Your study desk</h1><p>Practice with answers grounded in your material.</p></div>
        <Field className="language-field">
          <FieldLabel htmlFor="language">Tutor language</FieldLabel>
          <select id="language" value={language} onChange={(event) => setLanguage(event.target.value === "hi" ? "hi" : "en")}>
            <option value="en">English</option><option value="hi" lang="hi">हिन्दी</option>
          </select>
        </Field>
      </div>
      <nav className="mb-5 flex flex-wrap gap-2" aria-label="Workspace view">
        <Button variant={view === "study" ? "default" : "outline"} aria-pressed={view === "study"} onClick={() => setView("study")}>
          Study desk
        </Button>
        <Button variant={view === "reviews" ? "default" : "outline"} aria-pressed={view === "reviews"} onClick={() => setView("reviews")}>
          <span>Due reviews</span>
          {dueCountLabel !== null && (
            <Badge variant={view === "reviews" ? "secondary" : "outline"} className="ml-1.5">
              {dueCountLabel}
            </Badge>
          )}
        </Button>
        <Button variant={view === "mastery" ? "default" : "outline"} aria-pressed={view === "mastery"} onClick={() => setView("mastery")}>
          Mastery
        </Button>
      </nav>
      <p role="status" className="sr-only">{libraryMessage}</p>
      {view === "reviews" && (
        <DueReviews
          api={api}
          learnerId={learnerId}
          onStartReview={(review) => {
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
            setPracticeTarget((previous) =>
              previous ? { ...previous, mode: "practice" } : undefined,
            );
            setView("study");
          }}
        />
      )}
      {view === "mastery" && <MasteryDashboard api={api} learnerId={learnerId} onPractice={(topic) => {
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
            <CardTitle role="heading" aria-level={2}>Your material</CardTitle>
            {visible.length > 0 && <Button variant="outline" size="sm" aria-expanded={showImport} onClick={() => setShowImport(!showImport)}>
              {showImport ? "Close import" : "Add material"}
            </Button>}
          </CardHeader>
          <CardContent className="flex flex-col gap-4">
            {documents.isPending && <p role="status">Loading your material…</p>}
            <ErrorNotice error={documents.error} />
            {documents.isError && <Button variant="outline" onClick={() => documents.refetch()}>Reload library</Button>}
            {(showImport || (documents.isSuccess && !visible.length && page === 0)) &&
              <ImportForm api={api} onImported={(added) => {
                queries.setQueryData([...libraryKey, added.id], added);
                setSelectedId(added.id);
                setPage(0);
                setShowImport(false);
                prepare.mutate(added.id);
              }} preparing={prepare.isPending} />}
            {visible.length > 0 && <ul className="source-list">
              {visible.map((item) => <li key={item.id}>
                <button type="button" className={cn("source-item", item.id === activeId && "source-item-active")}
                  aria-current={item.id === activeId ? "true" : undefined} onClick={() => {
                    setSelectedId(item.id);
                    setPracticeTarget(undefined);
                  }}>
                  <span className="source-item-title">{item.title}</span>
                  <span className="source-item-meta">{kinds[item.kind]} · {states[item.id === document?.id ? document.status : item.status]}</span>
                </button>
              </li>)}
            </ul>}
            {(page > 0 || (documents.data?.length ?? 0) > pageSize) && <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</Button>
              <Button size="sm" variant="outline" disabled={(documents.data?.length ?? 0) <= pageSize} onClick={() => setPage(page + 1)}>Next</Button>
            </div>}
          </CardContent>
        </Card>
        <div className="study-column">
          <ErrorNotice error={current.error} />
          {current.isError && <Button variant="outline" onClick={() => current.refetch()}>Reload material</Button>}
          {activeId && current.isPending && <p role="status">Opening material…</p>}
          {!activeId && documents.isSuccess && <Card className="workspace-empty">
            <CardHeader>
              <CardTitle role="heading" aria-level={2}>Add your first source</CardTitle>
              <CardDescription>Once your material is ready, choose a topic, answer a practice question, or ask about the source.</CardDescription>
            </CardHeader>
          </Card>}
          {document && <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="secondary">{kinds[document.kind]}</Badge>
                <span className="text-sm text-muted-foreground">{states[document.status]}</span>
                <div className="ml-auto"><DeleteMaterial key={document.id} api={api} document={document} onDeleted={removeFromLibrary} /></div>
              </div>
              <CardTitle role="heading" aria-level={2} className="document-title">{document.title}</CardTitle>
            </CardHeader>
            {document.status !== "ready" && document.status !== "needs_review" && <CardContent className="flex flex-col items-start gap-3">
              {importing ? <p role="status">Reading your material and finding study topics. This can take a minute.</p> :
                <Button disabled={prepare.isPending} onClick={() => prepare.mutate(document.id)}>
                  {document.status === "pending" ? "Prepare material" : document.status === "failed" ? "Retry preparation" : "Check or resume preparation"}
                </Button>}
              {document.id === prepare.variables && <ErrorNotice error={prepare.error} />}
            </CardContent>}
            {document.status === "needs_review" &&
              <ReviewPanel api={api} learnerId={learnerId} document={document}
                onContinue={() => prepare.mutate(document.id)} continuing={prepare.isPending}
                continueError={document.id === prepare.variables ? prepare.error : null} />}
            {document.status === "ready" &&
              <StudySession
                key={`${document.id}:${language}:${practiceTarget?.launch ?? 0}`}
                document={document}
                language={language}
                learnerId={learnerId}
                api={api}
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

function ImportForm({ api, onImported, preparing }: { api: TutorApi; onImported: (document: StudyDocument) => void; preparing: boolean }) {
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
    upload.mutate(new FormData(event.currentTarget));
  }

  return (
    <form onSubmit={submit}>
      <fieldset disabled={upload.isPending || preparing}>
        <FieldGroup className="gap-4">
          <Field><FieldLabel htmlFor="material-kind">Source type</FieldLabel>
            <select id="material-kind" value={kind} onChange={(event) => setKind(event.target.value as ImportKind)}>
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
          {kind === "photo" && <Field><FieldLabel htmlFor="source-photo">Handwritten photo, PNG, JPEG, or WebP (up to 8 MiB)</FieldLabel>
            <Input id="source-photo" name="photo" type="file" accept="image/png,image/jpeg,image/webp" required />
          </Field>}
          <Button type="submit">{upload.isPending ? "Uploading…" : "Import material"}</Button>
          <ErrorNotice error={upload.error} />
        </FieldGroup>
      </fieldset>
    </form>
  );
}

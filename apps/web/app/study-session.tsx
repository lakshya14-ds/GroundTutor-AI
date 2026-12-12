"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import dynamic from "next/dynamic";
import { useEffect, useRef, useState } from "react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Textarea } from "@/components/ui/textarea";

import ErrorNotice from "./error-notice";
import VoiceRecorder from "./voice-recorder";
import type {
  AskResult, Attempt, Difficulty, Evidence, Language, Mastery, Question, QuestionKind, SourceChunk, StudyDocument, Topic, TutorApi,
} from "./tutor-api";

const PdfSource = dynamic(() => import("./pdf-source"), {
  ssr: false, loading: () => <p role="status">Loading PDF viewer…</p>,
});
const kinds = {
  causal: "Cause and effect", counterfactual: "What if?", paraphrase: "Explain in your own words",
  error_diagnosis: "Spot the error",
} satisfies Record<QuestionKind, string>;
const difficulties = {
  easy: "Easy", medium: "Medium", hard: "Hard",
} satisfies Record<Difficulty, string>;

type Props = { document: StudyDocument; language: Language; learnerId: string; api: TutorApi };

export default function StudySession({ api, document, language, learnerId, preferredTopicId }: Props & { preferredTopicId?: string }) {
  const [mode, setMode] = useState<"practice" | "ask">("practice");
  const [citation, setCitation] = useState<Evidence>();
  const openCitation = (item: Evidence) => setCitation({ ...item });
  return (
    <CardContent className="flex flex-col gap-6">
      <div className="study-actions" role="group" aria-label="Study mode">
        <Button variant={mode === "practice" ? "default" : "outline"} aria-pressed={mode === "practice"}
          onClick={() => { setMode("practice"); setCitation(undefined); }}>Practice</Button>
        <Button variant={mode === "ask" ? "default" : "outline"} aria-pressed={mode === "ask"}
          onClick={() => { setMode("ask"); setCitation(undefined); }}>Ask the source</Button>
      </div>
      <div hidden={mode !== "practice"}><Practice {...{ document, language, learnerId, api, openCitation, preferredTopicId }} /></div>
      <div hidden={mode !== "ask"}><Ask {...{ document, language, api, openCitation }} /></div>
      {citation && <SourceViewer api={api} learnerId={learnerId} document={document} citation={citation}
        close={() => setCitation(undefined)} />}
    </CardContent>
  );
}

function Practice({ api, document, language, learnerId, openCitation, preferredTopicId }: Props & {
  openCitation: (item: Evidence) => void;
  preferredTopicId?: string;
}) {
  const queries = useQueryClient();
  const topics = useQuery({
    queryKey: ["learner", learnerId, "topics", document.id],
    queryFn: ({ signal }) => api.get<Topic[]>(`/documents/${document.id}/topics`, signal),
  });
  const mastery = useQuery({
    queryKey: ["learner", learnerId, "mastery", document.id],
    queryFn: ({ signal }) => api.get<Mastery[]>(`/mastery?document_id=${document.id}`, signal),
  });
  const weak = new Set(mastery.data?.filter((row) => row.is_weak).map((row) => row.topic_id));
  const ranked = (topics.data ?? []).toSorted((first, second) => Number(weak.has(second.id)) - Number(weak.has(first.id)));
  const [topicId, setTopic] = useState(preferredTopicId ?? "");
  const selectedTopic = ranked.find((topic) => topic.id === topicId) ?? ranked[0];
  const [kind, setKind] = useState<QuestionKind>("causal");
  const [answer, setAnswer] = useState("");
  const [pendingTranscript, setPendingTranscript] = useState<string | null>(null);
  const question = useMutation({
    mutationFn: () => api.post<Question>("/questions", { document_id: document.id, topic_id: selectedTopic?.id, kind, language }),
    onSuccess: () => { setAnswer(""); setPendingTranscript(null); attempt.reset(); },
  });
  const attempt = useMutation({
    mutationFn: (data: { question_id: string; answer: string }) => api.post<Attempt>("/attempts", data),
    onSuccess: (result) => {
      if (result.score !== null) {
        void queries.invalidateQueries({ queryKey: ["learner", learnerId, "mastery"] });
        void queries.invalidateQueries({ queryKey: ["learner", learnerId, "topics", document.id] });
      }
    },
  });
  const activeQuestion = question.data;
  const feedback = attempt.data;
  const topicDifficulty: Difficulty =
    mastery.data?.find((row) => row.topic_id === selectedTopic?.id)?.difficulty ??
    selectedTopic?.difficulty ??
    "medium";
  return (
    <div className="flex flex-col gap-5">
      <form onSubmit={(event) => { event.preventDefault(); question.mutate(); }}>
        <fieldset disabled={!selectedTopic || mastery.isPending || question.isPending || attempt.isPending}>
          <FieldGroup className="practice-controls">
            <Field>
              <FieldLabel htmlFor="topic">Topic</FieldLabel>
              <select id="topic" value={selectedTopic?.id ?? ""} onChange={(event) => setTopic(event.target.value)}>
                {!topics.data?.length && <option value="">{topics.isPending ? "Loading topics…" : "No topics available"}</option>}
                {ranked.map((topic) => <option key={topic.id} value={topic.id}>{topic.title}{weak.has(topic.id) ? " · Needs practice" : ""}</option>)}
              </select>
            </Field>
            <Field>
              <FieldLabel htmlFor="question-kind">Question type</FieldLabel>
              <select id="question-kind" value={kind} onChange={(event) => setKind(event.target.value as QuestionKind)}>
                {Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </Field>
            <Button type="submit">{question.isPending ? "Writing question…" : activeQuestion ? "New question" : "Generate question"}</Button>
          </FieldGroup>
        </fieldset>
      </form>
      {selectedTopic && (
        <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground" aria-live="polite">
          <span>Topic difficulty:</span>
          <Badge variant="secondary">{difficulties[topicDifficulty]}</Badge>
          {activeQuestion && feedback && feedback.score !== null && topicDifficulty !== activeQuestion.difficulty && (
            <span>Updated after your graded answer</span>
          )}
        </div>
      )}
      <ErrorNotice error={topics.error ?? question.error} />
      {topics.isError && <Button variant="outline" className="self-start" onClick={() => topics.refetch()}>Reload topics</Button>}
      {question.isPending && <p role="status">Writing and checking a question against your source…</p>}
      {activeQuestion && <form className="question-area" onSubmit={(event) => {
        event.preventDefault();
        if (answer.trim()) attempt.mutate({ question_id: activeQuestion.id, answer: answer.trim() });
      }}>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="outline">Difficulty: {difficulties[activeQuestion.difficulty]}</Badge>
          <span className="text-xs text-muted-foreground">{kinds[activeQuestion.kind]}</span>
        </div>
        <p className="question-prompt" lang={activeQuestion.language}>{activeQuestion.prompt}</p>
        <Field><FieldLabel htmlFor="practice-answer">Your answer</FieldLabel>
          <Textarea id="practice-answer" value={answer} lang={activeQuestion.language}
            onChange={(event) => { setAnswer(event.target.value); if (feedback || attempt.error) attempt.reset(); }}
            rows={5} required maxLength={10000} disabled={attempt.isPending || question.isPending} />
        </Field>
        <VoiceRecorder key={activeQuestion.id} api={api} documentId={document.id}
          language={activeQuestion.language} currentAnswer={answer}
          disabled={question.isPending || attempt.isPending}
          onTranscript={(text, base) => {
            if (answer === base) {
              setAnswer(text);
              attempt.reset();
            } else {
              setPendingTranscript(text);
            }
          }} />
        {pendingTranscript !== null && (
          <Alert>
            <AlertTitle>Your typed text changed while recording</AlertTitle>
            <AlertDescription className="flex flex-col items-start gap-2">
              <span>Choose which text to keep in your answer. Nothing is submitted until you press Submit answer.</span>
              <span className="flex flex-wrap gap-2">
                <Button type="button" size="sm" onClick={() => {
                  setAnswer(pendingTranscript);
                  setPendingTranscript(null);
                  attempt.reset();
                }}>Use recording</Button>
                <Button type="button" size="sm" variant="outline" onClick={() => setPendingTranscript(null)}>
                  Keep my text
                </Button>
              </span>
            </AlertDescription>
          </Alert>
        )}
        <Button type="submit" className="self-start" disabled={!answer.trim() || question.isPending || attempt.isPending || !!feedback}>
          {attempt.isPending ? "Checking answer…" : "Submit answer"}
        </Button>
      </form>}
      <ErrorNotice error={attempt.error} />
      {attempt.isPending && <p role="status">Checking your answer and verifying the evidence…</p>}
      {feedback && <Card className="feedback-card" aria-live="polite">
        <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
          <CardTitle role="heading" aria-level={3}>Feedback</CardTitle>
          <span className="score">{feedback.score === null ? "Ungraded" : `${feedback.score} / 100`}</span>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <p className="readable-text" lang={language}>{feedback.feedback}</p>
          <EvidenceList evidence={feedback.evidence} open={openCitation} />
        </CardContent>
      </Card>}
    </div>
  );
}

function Ask({ api, document, language, openCitation }: Omit<Props, "learnerId"> & { openCitation: (item: Evidence) => void }) {
  const [prompt, setPrompt] = useState("");
  const ask = useMutation({
    mutationFn: (question: string) => api.post<AskResult>("/ask", { document_id: document.id, question, language }),
  });
  return (
    <div className="flex flex-col gap-5">
      <form className="flex flex-col items-start gap-3" onSubmit={(event) => {
        event.preventDefault();
        if (prompt.trim()) ask.mutate(prompt.trim());
      }}>
        <Field><FieldLabel htmlFor="ask-prompt">Ask about this material</FieldLabel>
          <Textarea id="ask-prompt" value={prompt} onChange={(event) => setPrompt(event.target.value)}
            lang={language} rows={3} required maxLength={10000} disabled={ask.isPending} />
        </Field>
        <Button type="submit" disabled={!prompt.trim() || ask.isPending}>{ask.isPending ? "Checking the source…" : "Ask question"}</Button>
      </form>
      <ErrorNotice error={ask.error} />
      {ask.isPending && <p role="status">Looking for an answer in this source…</p>}
      {ask.data?.status === "outside_source" && <Alert role="status">
        <AlertTitle>Outside this source</AlertTitle><AlertDescription lang={language}>{ask.data.answer}</AlertDescription>
      </Alert>}
      {ask.data?.status === "answered" && <Card className="feedback-card" aria-live="polite">
        <CardHeader><CardTitle role="heading" aria-level={3}>Source-grounded answer</CardTitle></CardHeader>
        <CardContent className="flex flex-col gap-4">
          <p className="readable-text" lang={language}>{ask.data.answer}</p>
          <EvidenceList evidence={ask.data.evidence} open={openCitation} />
        </CardContent>
      </Card>}
    </div>
  );
}

function locator(item: Evidence) {
  return item.page_number !== null ? `Page ${item.page_number}` : `Paragraph ${item.paragraph_number}`;
}

function EvidenceList({ evidence, open }: { evidence: Evidence[]; open: (item: Evidence) => void }) {
  if (!evidence.length) return null;
  return (
    <section aria-label="Original source evidence">
      <h4 className="mb-2 text-sm font-semibold">Original source evidence</h4>
      <ul className="flex flex-col gap-2">
        {evidence.map((item) => <li key={`${item.chunk_id}:${item.quote}`} className="citation">
          <Button variant="link" size="sm" className="self-start px-0" onClick={() => open(item)}>
            {locator(item)} <span aria-hidden="true">↗</span>
          </Button>
          <blockquote className="readable-text">{item.quote}</blockquote>
        </li>)}
      </ul>
    </section>
  );
}

function SourceViewer({ api, document, learnerId, citation, close }: Omit<Props, "language"> & { citation: Evidence; close: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const pdf = useQuery({
    queryKey: ["learner", learnerId, "pdf", document.id],
    queryFn: ({ signal }) => api.pdf(document.id, signal),
    enabled: citation.page_number !== null,
    staleTime: Infinity,
  });
  const chunk = useQuery({
    queryKey: ["learner", learnerId, "chunk", document.id, citation.chunk_id],
    queryFn: ({ signal }) => api.get<SourceChunk>(`/documents/${document.id}/chunks/${citation.chunk_id}`, signal),
    enabled: citation.paragraph_number !== null,
    staleTime: Infinity,
  });
  useEffect(() => {
    const previous = window.document.activeElement;
    heading.current?.focus();
    heading.current?.scrollIntoView({ block: "nearest" });
    return () => { if (previous instanceof HTMLElement) previous.focus({ preventScroll: true }); };
  }, [citation]);
  const passage = chunk.data?.content;
  const position = passage?.indexOf(citation.quote) ?? -1;
  const sourceQuery = citation.page_number !== null ? pdf : chunk;
  return (
    <section className="source-viewer" aria-labelledby="source-location">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 ref={heading} tabIndex={-1} id="source-location">Source · {locator(citation)}</h3>
        <Button variant="outline" size="sm" onClick={close}>Close source</Button>
      </div>
      <blockquote className="readable-text">{citation.quote}</blockquote>
      {sourceQuery.isPending && <p role="status">Loading the original source…</p>}
      <ErrorNotice error={sourceQuery.error} />
      {sourceQuery.isError && <Button variant="outline" className="self-start" onClick={() => sourceQuery.refetch()}>Reload source</Button>}
      {citation.page_number !== null && pdf.data && <PdfSource file={pdf.data} page={citation.page_number} />}
      {passage && <p className="source-passage readable-text">
        {position < 0 ? passage : <>{passage.slice(0, position)}
          <mark>{citation.quote}</mark>{passage.slice(position + citation.quote.length)}</>}
      </p>}
    </section>
  );
}

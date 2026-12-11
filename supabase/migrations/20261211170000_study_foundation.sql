create extension if not exists vector with schema extensions;

create schema if not exists private;
revoke all on schema private from public, anon, authenticated;

create table public.documents (
    id uuid primary key default gen_random_uuid(),
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    title text not null check (char_length(btrim(title)) between 1 and 160),
    kind text not null check (kind in ('pdf', 'text', 'url')),
    status text not null default 'pending' check (status in ('pending', 'processing', 'ready', 'failed')),
    source_text text,
    source_url text,
    created_at timestamptz not null default now(),
    unique (id, owner_id),
    check (
        (kind = 'pdf' and source_text is null and source_url is null)
        or (kind = 'text' and source_text is not null
            and char_length(btrim(source_text)) between 1 and 100000 and source_url is null)
        or (kind = 'url' and source_text is null and source_url is not null
            and char_length(source_url) <= 2083 and source_url ~ '^https?://')
    )
);

create table public.chunks (
    id uuid primary key default gen_random_uuid(),
    document_id uuid not null,
    owner_id uuid not null,
    ordinal integer not null check (ordinal >= 0),
    page_number integer check (page_number > 0),
    paragraph_number integer check (paragraph_number > 0),
    content text not null check (char_length(btrim(content)) > 0),
    embedding extensions.vector(384),
    unique (document_id, ordinal),
    unique (id, document_id, owner_id),
    foreign key (document_id, owner_id) references public.documents(id, owner_id) on delete cascade,
    check (page_number is not null or paragraph_number is not null)
);

create table public.topics (
    id uuid primary key default gen_random_uuid(),
    document_id uuid not null,
    owner_id uuid not null,
    title text not null check (char_length(btrim(title)) between 1 and 160),
    unique (id, document_id, owner_id),
    foreign key (document_id, owner_id) references public.documents(id, owner_id) on delete cascade
);

create table public.questions (
    id uuid primary key default gen_random_uuid(),
    document_id uuid not null,
    owner_id uuid not null,
    topic_id uuid not null,
    kind text not null check (kind in ('causal', 'counterfactual', 'paraphrase', 'error_diagnosis')),
    language text not null check (language in ('en', 'hi')),
    prompt text not null check (char_length(btrim(prompt)) > 0),
    created_at timestamptz not null default now(),
    unique (id, document_id, owner_id),
    foreign key (topic_id, document_id, owner_id) references public.topics(id, document_id, owner_id)
        on delete cascade
);

create table private.question_rubrics (
    question_id uuid primary key references public.questions(id) on delete cascade,
    rubric jsonb not null check (jsonb_typeof(rubric) = 'object')
);
revoke all on private.question_rubrics from public, anon, authenticated;

create table public.attempts (
    id uuid primary key default gen_random_uuid(),
    document_id uuid not null,
    owner_id uuid not null,
    question_id uuid not null,
    answer text not null check (char_length(btrim(answer)) between 1 and 10000),
    score numeric(5, 2) check (score between 0 and 100),
    feedback jsonb check (jsonb_typeof(feedback) = 'object'),
    created_at timestamptz not null default now(),
    foreign key (question_id, document_id, owner_id) references public.questions(id, document_id, owner_id)
        on delete cascade
);

create table public.mastery (
    topic_id uuid primary key,
    document_id uuid not null,
    owner_id uuid not null,
    low_score_count integer not null default 0 check (low_score_count >= 0),
    is_weak boolean not null default false,
    updated_at timestamptz not null default now(),
    foreign key (topic_id, document_id, owner_id) references public.topics(id, document_id, owner_id)
        on delete cascade
);

create table public.reviews (
    topic_id uuid primary key,
    document_id uuid not null,
    owner_id uuid not null,
    due_at timestamptz not null,
    foreign key (topic_id, document_id, owner_id) references public.topics(id, document_id, owner_id)
        on delete cascade
);

create index documents_by_owner_date on public.documents(owner_id, created_at desc, id);
create index chunks_by_owner_document on public.chunks(owner_id, document_id);
create index topics_by_owner_document on public.topics(owner_id, document_id);
create index questions_by_owner_topic on public.questions(owner_id, topic_id, document_id);
create index attempts_by_owner_question on public.attempts(owner_id, question_id, document_id);
create index mastery_by_owner_document on public.mastery(owner_id, document_id);
create index reviews_by_owner_due on public.reviews(owner_id, due_at, topic_id);

-- Explicit privileges keep Supabase defaults from exposing learner data or derived writes.
do $$
declare
    relation text;
begin
    foreach relation in array array['documents', 'chunks', 'topics', 'questions', 'attempts', 'mastery', 'reviews']
    loop
        execute format('alter table public.%I enable row level security', relation);
        execute format('revoke all on public.%I from public, anon, authenticated', relation);
        execute format('grant select on public.%I to authenticated', relation);
        execute format(
            'create policy learner_reads_own on public.%I for select to authenticated using (owner_id = (select auth.uid()))',
            relation
        );
    end loop;
end
$$;

alter table private.question_rubrics enable row level security;

grant insert (id, title, kind, source_text, source_url) on public.documents to authenticated;
grant delete on public.documents to authenticated;

create policy learner_creates_own on public.documents
    for insert to authenticated with check (owner_id = (select auth.uid()));

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('study-materials', 'study-materials', false, 8388608, array['application/pdf']);

create policy learner_reads_own_material on storage.objects
    for select to authenticated using (
        bucket_id = 'study-materials' and (storage.foldername(name))[1] = (select auth.uid())::text
    );

create policy learner_uploads_own_material on storage.objects
    for insert to authenticated with check (
        bucket_id = 'study-materials'
        and array_length(storage.foldername(name), 1) = 2
        and storage.filename(name) = 'source.pdf'
        and (storage.foldername(name))[1] = (select auth.uid())::text
        and exists (
            select from public.documents d
            where d.id::text = (storage.foldername(name))[2]
                and d.owner_id = (select auth.uid()) and d.kind = 'pdf'
        )
    );

create policy learner_deletes_own_material on storage.objects
    for delete to authenticated using (
        bucket_id = 'study-materials' and (storage.foldername(name))[1] = (select auth.uid())::text
    );

create policy learner_deletes_own on public.documents
    for delete to authenticated using (
        owner_id = (select auth.uid())
        and not exists (
            select from storage.objects o
            where o.bucket_id = 'study-materials'
                and o.name = documents.owner_id::text || '/' || documents.id::text || '/source.pdf'
        )
    );

-- Retrieval milestone: lexical search index and topic evidence mapping.
-- Vector search starts exact over the scoped document set; no approximate
-- index until measured requirements justify one.

create index if not exists chunks_content_fts
    on public.chunks using gin (to_tsvector('simple', content));

create table if not exists public.topic_evidence (
    topic_id uuid not null,
    chunk_id uuid not null,
    document_id uuid not null,
    owner_id uuid not null,
    primary key (topic_id, chunk_id),
    foreign key (topic_id, document_id, owner_id)
        references public.topics (id, document_id, owner_id) on delete cascade,
    foreign key (chunk_id, document_id, owner_id)
        references public.chunks (id, document_id, owner_id) on delete cascade
);

alter table public.topic_evidence enable row level security;
revoke all on public.topic_evidence from public, anon, authenticated;
grant select on public.topic_evidence to authenticated;

drop policy if exists learner_reads_own on public.topic_evidence;
create policy learner_reads_own on public.topic_evidence
    for select to authenticated using (owner_id = (select auth.uid()));

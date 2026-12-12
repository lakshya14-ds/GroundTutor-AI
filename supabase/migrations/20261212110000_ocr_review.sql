-- Scans and handwriting: learner review state for OCR pages.
--
-- Adds a needs_review document status and a per-page review table. Only
-- learner-confirmed text leaves this table for the chunk pipeline; skipped
-- pages contribute nothing. Derived rows stay read-only to learners and
-- cascade with the owning document.

alter table public.documents drop constraint if exists documents_status_check;
alter table public.documents
    add check (status in ('pending', 'processing', 'needs_review', 'ready', 'failed'));

create table if not exists public.ocr_pages (
    document_id uuid not null,
    owner_id uuid not null,
    page_number integer not null check (page_number > 0),
    status text not null default 'needs_review'
        check (status in ('needs_review', 'confirmed', 'skipped', 'failed')),
    draft_text text not null default '',
    uncertain_spans jsonb not null default '[]'::jsonb
        check (jsonb_typeof(uncertain_spans) = 'array'),
    confirmed_text text,
    updated_at timestamptz not null default now(),
    primary key (document_id, page_number),
    foreign key (document_id, owner_id)
        references public.documents(id, owner_id) on delete cascade,
    check (
        (status = 'confirmed' and confirmed_text is not null
            and char_length(btrim(confirmed_text)) > 0)
        or (status <> 'confirmed' and confirmed_text is null)
    )
);

create index if not exists ocr_pages_by_owner_document
    on public.ocr_pages(owner_id, document_id);

alter table public.ocr_pages enable row level security;
revoke all on public.ocr_pages from public, anon, authenticated;
grant select on public.ocr_pages to authenticated;

drop policy if exists learner_reads_own on public.ocr_pages;
create policy learner_reads_own on public.ocr_pages
    for select to authenticated using (owner_id = (select auth.uid()));

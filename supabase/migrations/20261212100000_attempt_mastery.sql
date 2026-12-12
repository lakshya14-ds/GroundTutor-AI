begin;

-- Serialize the historical count with installing the trigger for new attempts.
lock table public.attempts in share row exclusive mode;

alter table public.mastery add column graded_attempt_count integer not null default 0;

insert into public.mastery (
    topic_id, document_id, owner_id, low_score_count, graded_attempt_count, is_weak, updated_at
)
select q.topic_id, a.document_id, a.owner_id, count(*) filter (where a.score < 60),
       count(*), count(*) filter (where a.score < 60) >= 2, max(a.created_at)
from public.attempts a
join public.questions q
    on (q.id, q.document_id, q.owner_id) = (a.question_id, a.document_id, a.owner_id)
where a.score is not null
group by q.topic_id, a.document_id, a.owner_id
on conflict (topic_id) do update
set low_score_count = excluded.low_score_count,
    graded_attempt_count = excluded.graded_attempt_count,
    is_weak = excluded.is_weak,
    updated_at = excluded.updated_at;

delete from public.mastery where graded_attempt_count = 0;

create function private.record_attempt_mastery()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
    insert into public.mastery as m (
        topic_id, document_id, owner_id, low_score_count, graded_attempt_count, is_weak, updated_at
    )
    select q.topic_id, new.document_id, new.owner_id, (new.score < 60)::integer, 1, false, new.created_at
    from public.questions q
    where (q.id, q.document_id, q.owner_id) = (new.question_id, new.document_id, new.owner_id)
    on conflict (topic_id) do update
    set low_score_count = m.low_score_count + excluded.low_score_count,
        graded_attempt_count = m.graded_attempt_count + 1,
        is_weak = m.low_score_count + excluded.low_score_count >= 2,
        updated_at = greatest(m.updated_at, excluded.updated_at);
    return new;
end
$$;

revoke execute on function private.record_attempt_mastery() from public, anon, authenticated;

create trigger record_attempt_mastery
after insert on public.attempts
for each row when (new.score is not null)
execute function private.record_attempt_mastery();

commit;

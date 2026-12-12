-- Spaced repetition: persistent review stages, cycle guards, historical weak-topic
-- backfill, and atomic trigger transitions on scored attempts.

begin;

lock table public.attempts in share row exclusive mode;
lock table public.mastery in share row exclusive mode;
lock table public.reviews in share row exclusive mode;

alter table public.reviews
    add column if not exists stage integer not null default 1
    check (stage in (1, 2, 3));

alter table public.reviews
    add column if not exists cycle_id uuid not null default gen_random_uuid();

alter table public.reviews
    add column if not exists updated_at timestamptz not null default now();

create index if not exists reviews_by_owner_document
    on public.reviews (owner_id, document_id);

alter table public.questions
    add column if not exists review_cycle_id uuid;

create index if not exists questions_by_review_cycle
    on public.questions (review_cycle_id)
    where review_cycle_id is not null;

-- Backfill weak topics that do not yet have a scheduled review row.
-- Deterministic due-time rule: 1 day after the timestamp of the 2nd scored
-- attempt below 60 (falling back to mastery.updated_at if absent).
with second_low as (
    select
        q.topic_id,
        a.document_id,
        a.owner_id,
        a.created_at as weak_at,
        row_number() over (
            partition by q.topic_id, a.document_id, a.owner_id
            order by a.created_at asc, a.id asc
        ) as low_rank
    from public.attempts a
    join public.questions q
        on (q.id, q.document_id, q.owner_id) = (a.question_id, a.document_id, a.owner_id)
    where a.score is not null
      and a.score < 60
),
weak_timestamps as (
    select
        m.topic_id,
        m.document_id,
        m.owner_id,
        coalesce(s.weak_at, m.updated_at) as weak_at
    from public.mastery m
    left join second_low s
        on (s.topic_id, s.document_id, s.owner_id) = (m.topic_id, m.document_id, m.owner_id)
       and s.low_rank = 2
    where m.is_weak
)
insert into public.reviews (topic_id, document_id, owner_id, due_at, stage, cycle_id, updated_at)
select
    w.topic_id,
    w.document_id,
    w.owner_id,
    w.weak_at + interval '1 day',
    1,
    gen_random_uuid(),
    w.weak_at
from weak_timestamps w
on conflict (topic_id) do nothing;

create or replace function private.record_attempt_mastery()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
    v_topic_id uuid;
    v_review_cycle_id uuid;
    v_was_weak boolean;
    v_is_weak boolean;
    v_rev_stage integer;
    v_rev_due_at timestamptz;
    v_rev_cycle uuid;
    v_next_stage integer;
    v_interval interval;
begin
    select q.topic_id, q.review_cycle_id
    into v_topic_id, v_review_cycle_id
    from public.questions q
    where (q.id, q.document_id, q.owner_id) = (new.question_id, new.document_id, new.owner_id);

    if v_topic_id is null then
        return new;
    end if;

    select coalesce(
        (select m.is_weak from public.mastery m where m.topic_id = v_topic_id),
        false
    ) into v_was_weak;

    insert into public.mastery as m (
        topic_id, document_id, owner_id, low_score_count, graded_attempt_count, is_weak,
        difficulty, high_streak, low_streak, updated_at
    )
    values (
        v_topic_id,
        new.document_id,
        new.owner_id,
        (new.score < 60)::integer,
        1,
        false,
        'medium',
        case when new.counted_for_adaptation and new.score >= 80 then 1 else 0 end,
        case when new.counted_for_adaptation and new.score < 60 then 1 else 0 end,
        new.created_at
    )
    on conflict (topic_id) do update
    set low_score_count = m.low_score_count + excluded.low_score_count,
        graded_attempt_count = m.graded_attempt_count + 1,
        is_weak = m.low_score_count + excluded.low_score_count >= 2,
        difficulty = case
            when not new.counted_for_adaptation then m.difficulty
            when new.score >= 80 and m.high_streak + 1 >= 2 then
                case m.difficulty
                    when 'easy' then 'medium'
                    when 'medium' then 'hard'
                    else 'hard'
                end
            when new.score < 60 and m.low_streak + 1 >= 2 then
                case m.difficulty
                    when 'hard' then 'medium'
                    when 'medium' then 'easy'
                    else 'easy'
                end
            else m.difficulty
        end,
        high_streak = case
            when not new.counted_for_adaptation then m.high_streak
            when new.score >= 80 then
                case when m.high_streak + 1 >= 2 then 0 else m.high_streak + 1 end
            else 0
        end,
        low_streak = case
            when not new.counted_for_adaptation then m.low_streak
            when new.score < 60 then
                case when m.low_streak + 1 >= 2 then 0 else m.low_streak + 1 end
            else 0
        end,
        updated_at = greatest(m.updated_at, excluded.updated_at)
    returning is_weak into v_is_weak;

    -- Schedule first review 1 day after the topic first becomes weak.
    if not v_was_weak and v_is_weak then
        insert into public.reviews (
            topic_id, document_id, owner_id, due_at, stage, cycle_id, updated_at
        )
        values (
            v_topic_id,
            new.document_id,
            new.owner_id,
            new.created_at + interval '1 day',
            1,
            gen_random_uuid(),
            new.created_at
        )
        on conflict (topic_id) do nothing;
    end if;

    -- Advance or reset spaced-repetition schedule only for a graded review question
    -- matching the active review cycle and due by the attempt timestamp.
    if v_review_cycle_id is not null then
        select r.stage, r.due_at, r.cycle_id
        into v_rev_stage, v_rev_due_at, v_rev_cycle
        from public.reviews r
        where (r.topic_id, r.document_id, r.owner_id) = (v_topic_id, new.document_id, new.owner_id)
        for update;

        if not found or v_rev_cycle <> v_review_cycle_id or v_rev_due_at > new.created_at then
            raise exception 'review_stale' using errcode = 'P0001';
        end if;

        if new.score >= 60 then
            v_next_stage := least(v_rev_stage + 1, 3);
            v_interval := case
                when v_next_stage = 2 then interval '3 days'
                else interval '7 days'
            end;
        else
            v_next_stage := 1;
            v_interval := interval '1 day';
        end if;

        update public.reviews
        set stage = v_next_stage,
            due_at = new.created_at + v_interval,
            cycle_id = gen_random_uuid(),
            updated_at = new.created_at
        where (topic_id, document_id, owner_id) = (v_topic_id, new.document_id, new.owner_id);
    end if;

    return new;
end
$$;

revoke execute on function private.record_attempt_mastery() from public, anon, authenticated;

commit;

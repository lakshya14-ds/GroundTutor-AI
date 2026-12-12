-- Adaptive difficulty: persist question difficulty, topic adaptation state,
-- and one-adaptation-per-question enforcement in the attempt mastery trigger.

begin;

lock table public.attempts in share row exclusive mode;
lock table public.mastery in share row exclusive mode;

alter table public.questions
    add column if not exists difficulty text not null default 'medium'
    check (difficulty in ('easy', 'medium', 'hard'));

create index if not exists questions_by_owner_topic_recent
    on public.questions (owner_id, document_id, topic_id, created_at desc, id desc);

alter table public.mastery
    add column if not exists difficulty text not null default 'medium'
    check (difficulty in ('easy', 'medium', 'hard'));

alter table public.mastery
    add column if not exists high_streak integer not null default 0
    check (high_streak >= 0);

alter table public.mastery
    add column if not exists low_streak integer not null default 0
    check (low_streak >= 0);

alter table public.attempts
    add column if not exists counted_for_adaptation boolean not null default false;

alter table public.attempts
    drop constraint if exists attempts_counted_requires_score;
alter table public.attempts
    add constraint attempts_counted_requires_score
    check (score is not null or not counted_for_adaptation);

-- Backfill historical adaptation eligibility: first scored attempt per question.
update public.attempts set counted_for_adaptation = false where counted_for_adaptation;

with first_scored as (
    select distinct on (a.question_id) a.id
    from public.attempts a
    where a.score is not null
    order by a.question_id, a.created_at asc, a.id asc
)
update public.attempts a
set counted_for_adaptation = true
from first_scored f
where a.id = f.id;

create unique index if not exists attempts_one_adaptation_per_question
    on public.attempts (question_id)
    where (counted_for_adaptation);

-- Reset and replay historical adaptation transitions in chronological order.
update public.mastery
set difficulty = 'medium',
    high_streak = 0,
    low_streak = 0;

do $$
declare
    rec record;
    v_diff text;
    v_high integer;
    v_low integer;
begin
    for rec in
        select q.topic_id, a.score
        from public.attempts a
        join public.questions q
            on (q.id, q.document_id, q.owner_id) = (a.question_id, a.document_id, a.owner_id)
        where a.counted_for_adaptation
          and a.score is not null
        order by a.created_at asc, a.id asc
    loop
        select m.difficulty, m.high_streak, m.low_streak
        into v_diff, v_high, v_low
        from public.mastery m
        where m.topic_id = rec.topic_id;

        if not found then
            continue;
        end if;

        if rec.score >= 80 then
            v_low := 0;
            v_high := v_high + 1;
            if v_high >= 2 then
                v_diff := case v_diff when 'easy' then 'medium' when 'medium' then 'hard' else 'hard' end;
                v_high := 0;
            end if;
        elsif rec.score < 60 then
            v_high := 0;
            v_low := v_low + 1;
            if v_low >= 2 then
                v_diff := case v_diff when 'hard' then 'medium' when 'medium' then 'easy' else 'easy' end;
                v_low := 0;
            end if;
        else
            v_high := 0;
            v_low := 0;
        end if;

        update public.mastery
        set difficulty = v_diff,
            high_streak = v_high,
            low_streak = v_low
        where topic_id = rec.topic_id;
    end loop;
end
$$;

create or replace function private.mark_attempt_adaptation()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
    v_topic_id uuid;
begin
    if new.score is null then
        new.counted_for_adaptation := false;
        return new;
    end if;

    select q.topic_id into v_topic_id
    from public.questions q
    where (q.id, q.document_id, q.owner_id) = (new.question_id, new.document_id, new.owner_id);

    if v_topic_id is null then
        new.counted_for_adaptation := false;
        return new;
    end if;

    -- Lock topic then question in strict documents -> topics -> questions order.
    perform 1
    from public.topics t
    where (t.id, t.document_id, t.owner_id) = (v_topic_id, new.document_id, new.owner_id)
    for update;

    perform 1
    from public.questions q
    where (q.id, q.document_id, q.owner_id) = (new.question_id, new.document_id, new.owner_id)
    for update;

    new.counted_for_adaptation := not exists (
        select 1
        from public.attempts a
        where (a.question_id, a.document_id, a.owner_id) = (new.question_id, new.document_id, new.owner_id)
          and a.score is not null
    );
    return new;
end
$$;

revoke execute on function private.mark_attempt_adaptation() from public, anon, authenticated;

drop trigger if exists mark_attempt_adaptation on public.attempts;
create trigger mark_attempt_adaptation
before insert on public.attempts
for each row
execute function private.mark_attempt_adaptation();

create or replace function private.record_attempt_mastery()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
    insert into public.mastery as m (
        topic_id, document_id, owner_id, low_score_count, graded_attempt_count, is_weak,
        difficulty, high_streak, low_streak, updated_at
    )
    select
        q.topic_id,
        new.document_id,
        new.owner_id,
        (new.score < 60)::integer,
        1,
        false,
        'medium',
        case when new.counted_for_adaptation and new.score >= 80 then 1 else 0 end,
        case when new.counted_for_adaptation and new.score < 60 then 1 else 0 end,
        new.created_at
    from public.questions q
    where (q.id, q.document_id, q.owner_id) = (new.question_id, new.document_id, new.owner_id)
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
        updated_at = greatest(m.updated_at, excluded.updated_at);
    return new;
end
$$;

revoke execute on function private.record_attempt_mastery() from public, anon, authenticated;

commit;

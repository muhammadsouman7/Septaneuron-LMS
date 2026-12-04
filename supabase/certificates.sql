-- ------------------------------------------------------------------ certificates
alter table public.users add column if not exists signature_path text;

create table if not exists public.certificates (
    id           uuid primary key default gen_random_uuid(),
    code         text not null unique,
    user_id      uuid not null references public.users(id)   on delete cascade,
    domain_id    uuid not null references public.domains(id) on delete cascade,
    full_name    text not null,          -- snapshot: a later rename never changes an issued certificate
    domain_name  text not null,
    signer_id    uuid references public.users(id) on delete set null,
    signer_name  text,
    signer_title text default 'Co-founder',
    signer_sig   text,                   -- storage path of the signer's signature
    starts_on    date,
    ends_on      date,
    issued_at    timestamptz not null default now(),
    revoked      boolean not null default false,
    unique (user_id, domain_id)
);
-- if you already created the first version of this table, these add the new columns:
alter table public.certificates add column if not exists signer_id    uuid references public.users(id) on delete set null;
alter table public.certificates add column if not exists signer_name  text;
alter table public.certificates add column if not exists signer_title text default 'Co-founder';
alter table public.certificates add column if not exists signer_sig   text;
alter table public.certificates add column if not exists starts_on    date;
alter table public.certificates add column if not exists ends_on      date;
create index if not exists certificates_domain_idx on public.certificates (domain_id);
alter table public.certificates enable row level security;
alter table public.certificates add column if not exists letter_date date;
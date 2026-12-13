-- Authentication tables for the program server (D2, D3).
-- Run once in the apply database, then they arrive on ai.local with the next
-- restored production dump.  New tables take the p_ prefix.
--
--   mysql apply-pace < server/auth_schema.sql

create table if not exists p_users (
  email         varchar(255) not null primary key,
  access_level  varchar(16)  not null default 'FC',
  last_activity timestamp    null,
  created       timestamp    not null default current_timestamp
) engine=InnoDB default charset=utf8mb3;

-- A sign-in link.  The table stores only the hash of the token, so a copy of
-- the database cannot be used to sign in.  A link is single use (used_at) and
-- short lived (expires, seconds since the epoch).
create table if not exists p_login_tokens (
  token_hash char(64)     not null primary key,
  email      varchar(255) not null,
  created    timestamp    not null default current_timestamp,
  expires    bigint       not null,
  used_at    bigint       null,
  key email_created (email, created)
) engine=InnoDB default charset=utf8mb3;

-- A signed-in browser.  The cookie holds a random id; the table stores its
-- hash, so a stolen database cannot be turned into a session.  The CSRF token
-- is per session and is what every write must repeat back.
create table if not exists p_sessions (
  session_hash char(64)     not null primary key,
  email        varchar(255) not null,
  access_level varchar(16)  not null,
  csrf         char(64)     not null,
  created      timestamp    not null default current_timestamp,
  expires      bigint       not null,
  seen         bigint       not null,
  key email (email)
) engine=InnoDB default charset=utf8mb3;

-- The shared committee password signs in as this non-admin placeholder account
-- while the email accounts are introduced.  See legacy_email in settings.py.
--
-- The access levels are the page's own "Working as" identifiers (see ROLES in
-- auth_store.py): A is the Program Chair, T/P/R/J/F/M are the track chairs, AD
-- is the All Dance chair, and FC and FAM are read-only.  A chair role is held
-- with FC, so the read-only All Tracks view stays available.  program@neffa.org
-- belongs to Lynn, the Program Chair.
insert ignore into p_users (email, access_level)
values ('program@neffa.org', 'A'),
       ('pace.willisson@gmail.com', 'admin'),
       ('anonymous', 'FC');

-- A database seeded before the chair levels holds 'admin' and 'user' in these
-- two rows.  Move them once.  The guards make a second run a no-op and leave a
-- deliberate later change alone.
update p_users set access_level = 'A'
  where email = 'program@neffa.org' and access_level = 'admin';
update p_users set access_level = 'FC'
  where email = 'anonymous' and access_level = 'user';

-- A person may hold several roles (decided 2026-12-06).  The role in
-- p_users.access_level is the main one: the role a sign-in starts on.  Every
-- chair role is normally held with FC, and AD only with a dance track role;
-- the server checks both when a change is saved.
create table if not exists p_user_roles (
  email varchar(255) not null,
  role  varchar(16)  not null,
  primary key (email, role)
) engine=InnoDB default charset=utf8mb3;

-- A database seeded before the role set holds one role per row: make it that
-- person's only role.  Re-running this file is harmless.
insert ignore into p_user_roles (email, role)
select email, access_level from p_users;

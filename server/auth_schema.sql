-- Authentication tables for the program server (D2, D3).
-- Run once in the apply database, then they arrive on ai.local with the next
-- restored production dump.  New tables take the p_ prefix.
--
--   mysql apply-pace < server/auth_schema.sql

create table if not exists p_users (
  email         varchar(255) not null primary key,
  access_level  varchar(16)  not null default 'user',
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
insert ignore into p_users (email, access_level)
values ('program@neffa.org', 'admin'),
       ('pace.willisson@gmail.com', 'admin'),
       ('anonymous', 'user');

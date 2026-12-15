-- The shared grid store (decided 2026-12-06).  Run after auth_schema.sql.
--
--   mysql apply-pace < server/grid_schema.sql
--
-- One row set per year and test.  This first cut holds the events and their
-- audit rows; the companions (overrides, marks, workflow, review, tags and
-- pairs) arrive next.  Re-running the file is harmless.
--
-- A database created before wi and del arrived needs, once:
--   alter table p_events add column wi varchar(64) not null default '',
--     add column del tinyint not null default 0;

create table if not exists p_events (
  id          bigint auto_increment primary key,
  year        smallint    not null,
  test        tinyint     not null default 0,
  day         char(1)     not null,
  hall_id     varchar(16) not null,
  start       int         not null,
  length      int         not null,
  evids       text        not null,
  na          varchar(8)  not null default '',
  note        varchar(200) not null default '',
  lk          tinyint     not null default 0,
  l           text        null,
  fam         tinyint     not null default 0,
  o           int         null,
  ap          text        null,
  wi          varchar(64) not null default '',
  del         tinyint     not null default 0,
  version     int         not null default 1,
  deleted     tinyint     not null default 0,
  updated_at  timestamp   not null default current_timestamp on update current_timestamp,
  updated_by  varchar(255) not null,
  updated_role varchar(16) not null,
  key year_test (year, test)
) engine=InnoDB default charset=utf8mb3;

-- One row per write: who, as which role, what, when, before and after.  The
-- row's number is the change sequence the page reads with the grid.  No
-- applicant name, email or phone ever goes in here.
create table if not exists p_audit (
  seq         bigint auto_increment primary key,
  at          timestamp   not null default current_timestamp,
  year        smallint    not null,
  test        tinyint     not null default 0,
  by_email    varchar(255) not null,
  role        varchar(16) not null,
  entity      varchar(16) not null,
  entity_id   varchar(64) not null,
  op          varchar(16) not null,
  before_json mediumtext  null,
  after_json  mediumtext  null,
  key year_test (year, test)
) engine=InnoDB default charset=utf8mb3;

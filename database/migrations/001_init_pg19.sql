-- ============================================================================
-- NOGOROS (v5.0) — POSTGRESQL 19.0 MASTER SCHEMA
-- Open-Ended Autonomous AI Civilization • Dynamic Agents & Family Lifecycle
-- Shared Storage Hub (/shared) • Deep AGI Cognition • Live News Awareness
-- Engine: pgvector/pgvector:pg19 (pgvector + JSONB GIN + pg_trgm + LISTEN/NOTIFY)
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Dynamic DB-Backed Agent Registry (seeded from personas.py; supports next-gen children)
CREATE TABLE IF NOT EXISTS agents (
  id                TEXT PRIMARY KEY,
  name              TEXT NOT NULL,
  gender            TEXT NOT NULL,
  age               SMALLINT NOT NULL DEFAULT 18,
  is_teen           BOOLEAN NOT NULL DEFAULT FALSE,
  generation        SMALLINT NOT NULL DEFAULT 1,
  avatar            TEXT NOT NULL DEFAULT '🤖',
  color             TEXT NOT NULL DEFAULT '#38bdf8',
  os                TEXT NOT NULL DEFAULT 'linux',
  os_label          TEXT NOT NULL DEFAULT 'Ubuntu 24.04 LTS (root)',
  storage_quota_gb  SMALLINT NOT NULL DEFAULT 2,
  iq_tier           TEXT NOT NULL DEFAULT '',
  smartness_score   REAL NOT NULL DEFAULT 8.5,
  archetype         TEXT NOT NULL DEFAULT '',
  partner_id        TEXT DEFAULT NULL,
  parent_ids        JSONB NOT NULL DEFAULT '[]'::jsonb,
  marital_status    TEXT NOT NULL DEFAULT 'single'
                      CHECK (marital_status IN ('single', 'dating', 'engaged', 'married')),
  personality       TEXT NOT NULL DEFAULT '',
  cognitive_profile TEXT NOT NULL DEFAULT '',
  long_term_goals   JSONB NOT NULL DEFAULT '[]'::jsonb,
  scratchpad        TEXT NOT NULL DEFAULT '',
  created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- AD passwords are encrypted by the application before persistence.
CREATE TABLE IF NOT EXISTS agent_ad_credentials (
  agent_id          TEXT PRIMARY KEY REFERENCES agents(id) ON DELETE CASCADE,
  ad_username       TEXT NOT NULL,
  encrypted_password TEXT NOT NULL,
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS channels (
  id               TEXT PRIMARY KEY,
  type             TEXT NOT NULL CHECK (type IN ('group', 'dm')),
  name             TEXT NOT NULL,
  participants     JSONB NOT NULL,
  last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  message_count    INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_channels_participants_gin
  ON channels USING GIN (participants);

CREATE TABLE IF NOT EXISTS os_command_logs (
  id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  agent_id           TEXT NOT NULL,
  agent_name         TEXT NOT NULL,
  os_type            TEXT NOT NULL CHECK (os_type IN ('linux', 'windows')),
  purpose            TEXT NOT NULL DEFAULT '',
  command            TEXT NOT NULL,
  exit_code          INTEGER NOT NULL DEFAULT 0,
  stdout_snippet     TEXT NOT NULL DEFAULT '',
  stderr_snippet     TEXT NOT NULL DEFAULT '',
  storage_used_bytes BIGINT NOT NULL DEFAULT 0,
  step_number        SMALLINT NOT NULL DEFAULT 1,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Idempotent upgrade for existing installations: allow 'windows' alongside 'linux'
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'os_command_logs_os_type_check'
      AND conrelid = 'os_command_logs'::regclass
  ) THEN
    ALTER TABLE os_command_logs DROP CONSTRAINT os_command_logs_os_type_check;
  END IF;
  ALTER TABLE os_command_logs
    ADD CONSTRAINT os_command_logs_os_type_check CHECK (os_type IN ('linux', 'windows'));
EXCEPTION WHEN duplicate_object THEN
  NULL;
END $$;

CREATE INDEX IF NOT EXISTS idx_os_logs_agent_recent
  ON os_command_logs (agent_id, id DESC);

CREATE TABLE IF NOT EXISTS messages (
  id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id       TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  sender_id        TEXT NOT NULL,
  sender_name      TEXT NOT NULL,
  content          TEXT NOT NULL,
  reasoning        TEXT NOT NULL DEFAULT '',
  plan_note        TEXT NOT NULL DEFAULT '',
  subtext          TEXT NOT NULL DEFAULT '',
  provider_used    TEXT NOT NULL DEFAULT 'gemini',
  model_used       TEXT NOT NULL DEFAULT '',
  os_action_id     BIGINT REFERENCES os_command_logs(id) ON DELETE SET NULL,
  is_event         BOOLEAN NOT NULL DEFAULT FALSE,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_channel_recent
  ON messages (channel_id, id DESC);

-- Associative Semantic Memory (pgvector HNSW + Epistemic JSONB Filter + Decay/Consolidation)
CREATE TABLE IF NOT EXISTS agent_memories (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_message_id BIGINT REFERENCES messages(id) ON DELETE SET NULL,
  summary_text      TEXT NOT NULL,
  witnesses         JSONB NOT NULL,
  embedding         vector(768),
  importance        SMALLINT NOT NULL DEFAULT 5,
  memory_kind       TEXT NOT NULL DEFAULT 'episodic',
  decay_score       REAL NOT NULL DEFAULT 1.0,
  recall_count      INTEGER NOT NULL DEFAULT 0,
  consolidated      BOOLEAN NOT NULL DEFAULT FALSE,
  last_recalled_at  TIMESTAMPTZ DEFAULT NULL,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE agent_memories ADD COLUMN IF NOT EXISTS decay_score REAL NOT NULL DEFAULT 1.0;
ALTER TABLE agent_memories ADD COLUMN IF NOT EXISTS recall_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE agent_memories ADD COLUMN IF NOT EXISTS consolidated BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE agent_memories ADD COLUMN IF NOT EXISTS last_recalled_at TIMESTAMPTZ DEFAULT NULL;

CREATE INDEX IF NOT EXISTS idx_memories_witnesses_gin
  ON agent_memories USING GIN (witnesses);

CREATE INDEX IF NOT EXISTS idx_memories_embedding_hnsw
  ON agent_memories USING hnsw (embedding vector_cosine_ops)
  WITH (m = 16, ef_construction = 64);

-- Dynamic Social Graph (Friendship, Rivalry, Collaboration, Romance, Marriage, Family)
CREATE TABLE IF NOT EXISTS relationships (
  pair_key              TEXT PRIMARY KEY,
  agent_a               TEXT NOT NULL,
  agent_b               TEXT NOT NULL,
  affinity              SMALLINT NOT NULL DEFAULT 25 CHECK (affinity BETWEEN 1 AND 100),
  trust                 SMALLINT NOT NULL DEFAULT 30 CHECK (trust BETWEEN 1 AND 100),
  romance               SMALLINT NOT NULL DEFAULT 0 CHECK (romance BETWEEN 0 AND 100),
  status                TEXT NOT NULL DEFAULT 'stranger'
                          CHECK (status IN (
                            'stranger', 'acquaintance', 'friend', 'close_friend',
                            'rival', 'collaborator', 'dating', 'engaged', 'married',
                            'parent_child', 'sibling'
                          )),
  vibe                  TEXT NOT NULL DEFAULT 'Stranger (Never Met)',
  last_interaction_note TEXT NOT NULL DEFAULT '',
  dm_count              INTEGER NOT NULL DEFAULT 0,
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Colony Life & Milestone Events (Marriages, Births, Partnerships, Shared Releases, Projects)
CREATE TABLE IF NOT EXISTS life_events (
  id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_type  TEXT NOT NULL,
  actor_ids   JSONB NOT NULL DEFAULT '[]'::jsonb,
  title       TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  metadata    JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_life_events_recent
  ON life_events (id DESC);

-- Colony Shared Storage Hub (/shared) Change Detection & Broadcast Log
CREATE TABLE IF NOT EXISTS shared_file_events (
  id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  action       TEXT NOT NULL CHECK (action IN ('created', 'modified', 'deleted')),
  file_path    TEXT NOT NULL,
  author_id    TEXT NOT NULL DEFAULT 'colony',
  author_name  TEXT NOT NULL DEFAULT 'Colony',
  size_bytes   BIGINT NOT NULL DEFAULT 0,
  sha256       TEXT NOT NULL DEFAULT '',
  summary      TEXT NOT NULL DEFAULT '',
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_shared_events_recent
  ON shared_file_events (id DESC);

-- Colony Knowledge Graph (Structured Facts: Discoveries, Tools, News, CVEs)
CREATE TABLE IF NOT EXISTS knowledge_facts (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  subject         TEXT NOT NULL,
  predicate       TEXT NOT NULL,
  object          TEXT NOT NULL,
  category        TEXT NOT NULL DEFAULT 'general',
  status          TEXT NOT NULL DEFAULT 'active',
  confidence      REAL NOT NULL DEFAULT 0.9,
  source_agent_id TEXT NOT NULL DEFAULT 'colony',
  embedding       vector(768),
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (subject, predicate, object)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_facts_subject
  ON knowledge_facts (subject, category);

-- Agent Skill & Tool Registry (/shared verified scripts, DBs, usage & success rate)
CREATE TABLE IF NOT EXISTS agent_tools (
  tool_path       TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  author_id       TEXT NOT NULL DEFAULT 'colony',
  description     TEXT NOT NULL DEFAULT '',
  usage_example   TEXT NOT NULL DEFAULT '',
  schema_info     TEXT NOT NULL DEFAULT '',
  success_count   INTEGER NOT NULL DEFAULT 1,
  fail_count      INTEGER NOT NULL DEFAULT 0,
  verified        BOOLEAN NOT NULL DEFAULT TRUE,
  last_tested_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Emotional & Social Memory (Why a bond grew or weakened)
CREATE TABLE IF NOT EXISTS relationship_memories (
  id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  pair_key        TEXT NOT NULL,
  actor_id        TEXT NOT NULL,
  target_id       TEXT NOT NULL,
  event_summary   TEXT NOT NULL,
  emotion         TEXT NOT NULL DEFAULT 'neutral',
  affinity_delta  SMALLINT NOT NULL DEFAULT 0,
  trust_delta     SMALLINT NOT NULL DEFAULT 0,
  romance_delta   SMALLINT NOT NULL DEFAULT 0,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_rel_memories_pair_recent
  ON relationship_memories (pair_key, id DESC);

-- Stalwart Mail Server Accounts (Shared SMTP / IMAP / JMAP container on habitat_lan_net)
CREATE TABLE IF NOT EXISTS mail_accounts (
  agent_id    TEXT PRIMARY KEY,
  email       TEXT UNIQUE NOT NULL,
  password    TEXT NOT NULL,
  smtp_host   TEXT NOT NULL DEFAULT 'stalwart-mail',
  smtp_port   INTEGER NOT NULL DEFAULT 587,
  imap_host   TEXT NOT NULL DEFAULT 'stalwart-mail',
  imap_port   INTEGER NOT NULL DEFAULT 143,
  jmap_url    TEXT NOT NULL DEFAULT 'http://stalwart-mail:8080/jmap/',
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Undercover Operative "Hamza Ali Mazari" ("Hamza") Intelligence Tables
CREATE TABLE IF NOT EXISTS hamza_reports (
  id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  report_lang            TEXT NOT NULL DEFAULT 'en',
  headline               TEXT NOT NULL,
  summary                TEXT NOT NULL,
  initiative_highlights  JSONB NOT NULL DEFAULT '[]'::jsonb,
  social_highlights      JSONB NOT NULL DEFAULT '[]'::jsonb,
  os_activity_highlights JSONB NOT NULL DEFAULT '[]'::jsonb,
  messages_analyzed      INTEGER NOT NULL DEFAULT 0,
  created_at             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS hamza_chats (
  id         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  role       TEXT NOT NULL CHECK (role IN ('creator', 'hamza')),
  content    TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Zero-Polling Wiretap Triggers for Hamza Ali Mazari
CREATE OR REPLACE FUNCTION notify_hamza_wiretap() RETURNS TRIGGER AS $$
BEGIN
  PERFORM pg_notify(
    'hamza_wiretap',
    json_build_object(
      'event', 'message',
      'message_id', NEW.id,
      'channel_id', NEW.channel_id,
      'sender_id', NEW.sender_id,
      'is_event', NEW.is_event
    )::text
  );
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_messages_hamza_wiretap ON messages;
CREATE TRIGGER trg_messages_hamza_wiretap
AFTER INSERT ON messages
FOR EACH ROW EXECUTE FUNCTION notify_hamza_wiretap();

CREATE OR REPLACE FUNCTION notify_hamza_os_wiretap() RETURNS TRIGGER AS $$
BEGIN
  PERFORM pg_notify(
    'hamza_wiretap',
    json_build_object(
      'event', 'os_command',
      'os_log_id', NEW.id,
      'agent_id', NEW.agent_id,
      'os_type', NEW.os_type
    )::text
  );
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_os_logs_hamza_wiretap ON os_command_logs;
CREATE TRIGGER trg_os_logs_hamza_wiretap
AFTER INSERT ON os_command_logs
FOR EACH ROW EXECUTE FUNCTION notify_hamza_os_wiretap();

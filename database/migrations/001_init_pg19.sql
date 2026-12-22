-- ============================================================================
-- PROJECT BABEL (v4.0) — POSTGRESQL 19.0 MASTER SCHEMA
-- Engine: pgvector/pgvector:pg19 (pgvector + JSONB GIN + pg_trgm + LISTEN/NOTIFY)
-- ============================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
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
  created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_os_logs_agent_recent
  ON os_command_logs (agent_id, id DESC);

CREATE TABLE IF NOT EXISTS messages (
  id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id       TEXT NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
  sender_id        TEXT NOT NULL,
  sender_name      TEXT NOT NULL,
  content          TEXT NOT NULL,
  bangla_gloss     TEXT NOT NULL DEFAULT '',
  english_gloss    TEXT NOT NULL DEFAULT '',
  subtext          TEXT NOT NULL DEFAULT '',
  provider_used    TEXT NOT NULL DEFAULT 'gemini',
  model_used       TEXT NOT NULL DEFAULT '',
  evolution_stage  SMALLINT NOT NULL DEFAULT 1,
  coined_token     TEXT DEFAULT NULL,
  os_action_id     BIGINT REFERENCES os_command_logs(id) ON DELETE SET NULL,
  is_event         BOOLEAN NOT NULL DEFAULT FALSE,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_channel_recent
  ON messages (channel_id, id DESC);

-- 4-Tier Associative Semantic Memory (pgvector HNSW + Epistemic JSONB Filter)
CREATE TABLE IF NOT EXISTS agent_memories (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source_message_id BIGINT REFERENCES messages(id) ON DELETE SET NULL,
  summary_text      TEXT NOT NULL,
  witnesses         JSONB NOT NULL,
  embedding         vector(768),
  importance        SMALLINT NOT NULL DEFAULT 5,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_memories_witnesses_gin
  ON agent_memories USING GIN (witnesses);

CREATE INDEX IF NOT EXISTS idx_memories_embedding_hnsw
  ON agent_memories USING hnsw (embedding vector_cosine_ops)
  WITH (m = 16, ef_construction = 64);

-- Unrestricted Emergent Lexicon (Words, Banglish Slang, Bits, Hex, Symbols, Ciphers)
CREATE TABLE IF NOT EXISTS lexicon (
  token            TEXT PRIMARY KEY,
  normalized       TEXT NOT NULL UNIQUE,
  token_kind       TEXT NOT NULL DEFAULT 'slang',
  meaning_bn       TEXT NOT NULL DEFAULT '',
  meaning_en       TEXT NOT NULL,
  etymology        TEXT NOT NULL DEFAULT '',
  coined_by        TEXT NOT NULL,
  origin_channel   TEXT NOT NULL,
  known_by         JSONB NOT NULL,
  usage_count      INTEGER NOT NULL DEFAULT 1,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_lexicon_known_by_gin
  ON lexicon USING GIN (known_by);

CREATE INDEX IF NOT EXISTS idx_lexicon_normalized_trgm
  ON lexicon USING GIN (normalized gin_trgm_ops);

CREATE TABLE IF NOT EXISTS grammar_rules (
  id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  pattern        TEXT NOT NULL UNIQUE,
  explanation_bn TEXT NOT NULL DEFAULT '',
  explanation_en TEXT NOT NULL,
  discovered_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS relationships (
  pair_key              TEXT PRIMARY KEY,
  agent_a               TEXT NOT NULL,
  agent_b               TEXT NOT NULL,
  affinity              SMALLINT NOT NULL DEFAULT 50 CHECK (affinity BETWEEN 1 AND 100),
  vibe                  TEXT NOT NULL DEFAULT 'Colony Peers',
  last_interaction_note TEXT NOT NULL DEFAULT '',
  dm_count              INTEGER NOT NULL DEFAULT 0,
  updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Undercover Operative "Hamza Ali Mazari" ("Hamza") Intelligence Tables
CREATE TABLE IF NOT EXISTS hamza_reports (
  id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  report_lang            TEXT NOT NULL DEFAULT 'bn',
  headline               TEXT NOT NULL,
  summary                TEXT NOT NULL,
  decoded_highlights     JSONB NOT NULL DEFAULT '[]'::jsonb,
  os_activity_highlights JSONB NOT NULL DEFAULT '[]'::jsonb,
  language_drift_percent SMALLINT NOT NULL DEFAULT 0,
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
      'coined_token', NEW.coined_token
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

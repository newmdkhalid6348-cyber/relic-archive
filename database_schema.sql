-- ============================================================
-- Relic Archive — Supabase PostgreSQL Schema & Storage Setup
-- Run this in your NEW Supabase project's SQL Editor.
-- ============================================================

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 1. Dashboard Settings
CREATE TABLE IF NOT EXISTS dashboard_settings (
    id TEXT PRIMARY KEY DEFAULT 'global',
    brand_name TEXT NOT NULL DEFAULT 'Relic Archive',
    niche TEXT NOT NULL DEFAULT 'Ancient History & Lost Civilizations',
    active_platforms TEXT NOT NULL DEFAULT 'all',
    stagger_minutes INTEGER NOT NULL DEFAULT 5,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO dashboard_settings (id, brand_name, niche, active_platforms, stagger_minutes)
VALUES ('global', 'Relic Archive', 'Ancient History & Lost Civilizations', 'all', 5)
ON CONFLICT (id) DO NOTHING;

-- 2. Used Topics (Anti-Duplicate Engine)
CREATE TABLE IF NOT EXISTS used_topics (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    topic TEXT NOT NULL UNIQUE,
    normalized_topic TEXT NOT NULL,
    format_type TEXT NOT NULL DEFAULT 'short',
    region TEXT NOT NULL DEFAULT 'all',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_used_topics_normalized ON used_topics (normalized_topic);

-- 3. Videos & Publishing Tracking
CREATE TABLE IF NOT EXISTS videos (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    run_id TEXT NOT NULL,
    topic TEXT NOT NULL,
    language TEXT NOT NULL,
    format_type TEXT NOT NULL,
    title TEXT NOT NULL,
    duration_seconds NUMERIC(10, 2) DEFAULT 0,
    youtube_video_id TEXT,
    youtube_status TEXT DEFAULT 'pending',
    youtube_publish_at TIMESTAMPTZ,
    facebook_video_id TEXT,
    facebook_status TEXT DEFAULT 'pending',
    facebook_publish_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_videos_run_id ON videos (run_id);
CREATE INDEX IF NOT EXISTS idx_videos_language ON videos (language);

-- 4. Used Media IDs (Pixabay / External Media Deduplication)
CREATE TABLE IF NOT EXISTS used_media_ids (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    source TEXT NOT NULL DEFAULT 'pixabay',
    media_id TEXT NOT NULL,
    language TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (source, media_id)
);

-- 5. Job Locks (Prevent Concurrent Duplicate Runs)
CREATE TABLE IF NOT EXISTS job_locks (
    lock_key TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    acquired_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL
);

-- 6. Activity Logs
CREATE TABLE IF NOT EXISTS activity_logs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    run_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    component TEXT NOT NULL,
    message TEXT NOT NULL,
    metadata JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_activity_logs_created_at ON activity_logs (created_at DESC);

-- 7. Storage Bucket for Temporary/Audit Media (Optional)
INSERT INTO storage.buckets (id, name, public)
VALUES ('relic-archive-media', 'relic-archive-media', false)
ON CONFLICT (id) DO NOTHING;

-- 8. Grant API role privileges (required when auto-grant is disabled)
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO service_role;

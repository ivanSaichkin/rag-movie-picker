-- main already created this table at v3. Keep its analytics in place.
CREATE TABLE IF NOT EXISTS search_events (
    id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id         text NOT NULL CHECK (length(btrim(request_id)) > 0),
    user_id            uuid NULL REFERENCES users (id) ON DELETE SET NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),

    query              text NOT NULL,
    query_norm         text NOT NULL CHECK (length(btrim(query_norm)) > 0),
    filters            jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(filters) = 'object'),

    strategy_requested text NULL,
    strategy_used      text NOT NULL DEFAULT '',
    mode               text NOT NULL DEFAULT '',
    limit_requested    integer NULL CHECK (limit_requested IS NULL OR limit_requested > 0),

    result_count       integer NOT NULL DEFAULT 0 CHECK (result_count >= 0),
    result_items       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(result_items) = 'array'),
    warnings           text[] NOT NULL DEFAULT '{}',

    status             text NOT NULL CHECK (status IN ('ok', 'error')),
    error_code         text NULL,
    latency_ms         integer NOT NULL CHECK (latency_ms >= 0),
    rag_duration_ms    integer NULL CHECK (rag_duration_ms IS NULL OR rag_duration_ms >= 0),

    history_id         uuid NULL REFERENCES search_history (id) ON DELETE SET NULL,
    source             text NOT NULL CHECK (source IN ('guest', 'authenticated'))
);

CREATE INDEX IF NOT EXISTS search_events_created_idx
    ON search_events (created_at DESC);
CREATE INDEX IF NOT EXISTS search_events_query_norm_idx
    ON search_events (query_norm);
CREATE INDEX IF NOT EXISTS search_events_status_idx
    ON search_events (status);
CREATE INDEX IF NOT EXISTS search_events_result_count_idx
    ON search_events (result_count);
CREATE INDEX IF NOT EXISTS search_events_user_id_idx
    ON search_events (user_id);
CREATE INDEX IF NOT EXISTS search_events_request_id_idx
    ON search_events (request_id);

DO $$
BEGIN
    IF to_regclass('search_events_v5_backup') IS NOT NULL THEN
        UPDATE search_events_v5_backup b SET user_id = NULL
        WHERE user_id IS NOT NULL AND NOT EXISTS (SELECT FROM users WHERE id = b.user_id);
        UPDATE search_events_v5_backup b SET history_id = NULL
        WHERE history_id IS NOT NULL AND NOT EXISTS (SELECT FROM search_history WHERE id = b.history_id);
        INSERT INTO search_events SELECT * FROM search_events_v5_backup;
        DROP TABLE search_events_v5_backup;
    END IF;
END $$;

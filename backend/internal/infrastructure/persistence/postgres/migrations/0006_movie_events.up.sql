-- Both branches shipped v3/v4. Only the card-open table has event_id.
-- PostgreSQL keeps movie_activity bound to the original table on rename.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_attribute WHERE attrelid = to_regclass('movie_events')
               AND attname = 'event_id' AND NOT attisdropped) THEN
        ALTER TABLE movie_events RENAME TO movie_card_opens;
        ALTER TABLE movie_card_opens RENAME CONSTRAINT movie_events_pkey TO movie_card_opens_pkey;
    END IF;
END $$;

-- Databases upgraded from main do not have the attribution tables yet.
CREATE INDEX IF NOT EXISTS search_history_recommendation_idx
    ON search_history (user_id, (response->>'recommendation_id'));

CREATE TABLE IF NOT EXISTS movie_card_opens (
    user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    event_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    action text NOT NULL CHECK (action IN ('card_open')),
    movie_id bigint NOT NULL CHECK (movie_id > 0),
    recommendation_id uuid,
    PRIMARY KEY (user_id, event_id)
);

CREATE INDEX IF NOT EXISTS movie_events_source_idx ON movie_card_opens (recommendation_id, movie_id);

CREATE TABLE IF NOT EXISTS movie_list_changes (
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    request_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    movie_id bigint NOT NULL CHECK (movie_id > 0),
    recommendation_id uuid,
    old_status text,
    old_liked boolean,
    new_status text,
    new_liked boolean,
    actions text[] NOT NULL,
    PRIMARY KEY (user_id, request_id)
);

-- A PUT can change both status and rating. Empty arrays are only retry receipts.
CREATE OR REPLACE VIEW movie_activity AS
SELECT user_id, event_id AS request_id, 0::bigint AS action_index, occurred_at,
       movie_id, recommendation_id, action, NULL::text AS old_status,
       NULL::boolean AS old_liked, NULL::text AS new_status, NULL::boolean AS new_liked
FROM movie_card_opens
UNION ALL
SELECT user_id, request_id, action_index, occurred_at, movie_id, recommendation_id,
       action, old_status, old_liked, new_status, new_liked
FROM movie_list_changes CROSS JOIN LATERAL unnest(actions) WITH ORDINALITY AS a(action, action_index);

CREATE TABLE IF NOT EXISTS movie_events (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    request_id      text NOT NULL CHECK (length(btrim(request_id)) > 0),
    user_id         uuid NULL REFERENCES users (id) ON DELETE SET NULL,
    movie_id        bigint NOT NULL,
    movie_title     text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),

    operation       text NOT NULL CHECK (operation IN ('set', 'delete')),

    status_before   text NULL CHECK (status_before IN ('want_to_watch', 'watched')),
    status_after    text NULL CHECK (status_after IN ('want_to_watch', 'watched')),

    liked_before    boolean NULL,
    liked_after     boolean NULL,

    CHECK (status_before IS NOT NULL OR status_after IS NOT NULL),
    CHECK (status_before IS NULL OR liked_before IS NULL OR status_before = 'watched'),
    CHECK (status_after IS NULL OR liked_after IS NULL OR status_after = 'watched')
);

CREATE INDEX IF NOT EXISTS movie_events_created_idx
    ON movie_events (created_at DESC);
CREATE INDEX IF NOT EXISTS movie_events_movie_idx
    ON movie_events (movie_id, created_at DESC);
CREATE INDEX IF NOT EXISTS movie_events_user_idx
    ON movie_events (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS movie_events_request_idx
    ON movie_events (request_id);
CREATE INDEX IF NOT EXISTS movie_events_operation_idx
    ON movie_events (operation);

DO $$
BEGIN
    IF to_regclass('movie_events_v6_backup') IS NOT NULL THEN
        UPDATE movie_events_v6_backup b SET user_id = NULL
        WHERE user_id IS NOT NULL AND NOT EXISTS (SELECT FROM users WHERE id = b.user_id);
        INSERT INTO movie_events SELECT * FROM movie_events_v6_backup;
        DROP TABLE movie_events_v6_backup;
    END IF;
END $$;

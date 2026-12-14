CREATE INDEX search_history_recommendation_idx
    ON search_history (user_id, (response->>'recommendation_id'));

CREATE TABLE movie_events (
    user_id uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    event_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    action text NOT NULL CHECK (action IN ('card_open')),
    movie_id bigint NOT NULL CHECK (movie_id > 0),
    recommendation_id uuid,
    PRIMARY KEY (user_id, event_id)
);

CREATE INDEX movie_events_source_idx ON movie_events (recommendation_id, movie_id);

-- Restore raw events after a temporary application rollback to schema v2.
DO $$
BEGIN
    IF to_regclass('movie_events_v3_backup') IS NOT NULL THEN
        INSERT INTO movie_events
        SELECT b.* FROM movie_events_v3_backup b JOIN users u ON u.id = b.user_id;
        DROP TABLE movie_events_v3_backup;
    END IF;
END $$;

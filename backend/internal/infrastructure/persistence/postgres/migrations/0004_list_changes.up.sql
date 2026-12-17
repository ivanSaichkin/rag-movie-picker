CREATE TABLE movie_list_changes (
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

DO $$
BEGIN
    IF to_regclass('movie_list_changes_v4_backup') IS NOT NULL THEN
        INSERT INTO movie_list_changes SELECT b.* FROM movie_list_changes_v4_backup b
            JOIN users u ON u.id = b.user_id;
        DROP TABLE movie_list_changes_v4_backup;
    END IF;
END $$;

-- An installation at main's v3 only has search_events. The combined
-- migration creates the view once its card-open table is available.
DO $$
BEGIN
    IF to_regclass('movie_events') IS NOT NULL THEN
        -- A PUT can change both status and rating. Empty arrays are only retry receipts.
        CREATE VIEW movie_activity AS
        SELECT user_id, event_id AS request_id, 0::bigint AS action_index, occurred_at,
               movie_id, recommendation_id, action, NULL::text AS old_status,
               NULL::boolean AS old_liked, NULL::text AS new_status, NULL::boolean AS new_liked
        FROM movie_events
        UNION ALL
        SELECT user_id, request_id, action_index, occurred_at, movie_id, recommendation_id,
               action, old_status, old_liked, new_status, new_liked
        FROM movie_list_changes CROSS JOIN LATERAL unnest(actions) WITH ORDINALITY AS a(action, action_index);
    END IF;
END $$;

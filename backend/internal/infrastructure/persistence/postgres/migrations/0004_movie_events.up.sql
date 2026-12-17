CREATE TABLE movie_events (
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

CREATE INDEX movie_events_created_idx
    ON movie_events (created_at DESC);
CREATE INDEX movie_events_movie_idx
    ON movie_events (movie_id, created_at DESC);
CREATE INDEX movie_events_user_idx
    ON movie_events (user_id, created_at DESC);
CREATE INDEX movie_events_request_idx
    ON movie_events (request_id);
CREATE INDEX movie_events_operation_idx
    ON movie_events (operation);

-- The previous binary requires version 2 for readiness.
DO $$
BEGIN
    LOCK TABLE movie_events IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM movie_events) THEN
        CREATE TABLE movie_events_v3_backup AS TABLE movie_events;
    END IF;
END $$;
DROP TABLE movie_events;
DROP INDEX search_history_recommendation_idx;

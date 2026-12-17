DO $$
BEGIN
    LOCK TABLE movie_events IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM movie_events) THEN
        CREATE TABLE movie_events_v6_backup AS TABLE movie_events;
    END IF;
END $$;
DROP TABLE movie_events;
ALTER TABLE movie_card_opens RENAME TO movie_events;
ALTER TABLE movie_events RENAME CONSTRAINT movie_card_opens_pkey TO movie_events_pkey;

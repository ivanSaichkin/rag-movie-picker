DO $$
BEGIN
    LOCK TABLE search_events IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM search_events) THEN
        CREATE TABLE search_events_v5_backup AS TABLE search_events;
    END IF;
END $$;
DROP TABLE search_events;

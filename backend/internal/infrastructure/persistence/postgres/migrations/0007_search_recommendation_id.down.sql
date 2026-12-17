DO $$
BEGIN
    LOCK TABLE search_events IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM search_events WHERE recommendation_id IS NOT NULL) THEN
        CREATE TABLE search_recommendations_v7_backup AS
        SELECT id, recommendation_id FROM search_events WHERE recommendation_id IS NOT NULL;
    END IF;
END $$;
ALTER TABLE search_events DROP COLUMN recommendation_id;

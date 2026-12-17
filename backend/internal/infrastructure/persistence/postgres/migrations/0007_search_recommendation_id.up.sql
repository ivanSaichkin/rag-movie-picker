ALTER TABLE search_events ADD COLUMN recommendation_id uuid;

-- Existing events and failures before the RAG call have no verified ID.
CREATE UNIQUE INDEX search_events_recommendation_idx
    ON search_events (recommendation_id) WHERE recommendation_id IS NOT NULL;

DO $$
BEGIN
    IF to_regclass('search_recommendations_v7_backup') IS NOT NULL THEN
        UPDATE search_events e SET recommendation_id = b.recommendation_id
        FROM search_recommendations_v7_backup b WHERE b.id = e.id;
        DROP TABLE search_recommendations_v7_backup;
    END IF;
END $$;

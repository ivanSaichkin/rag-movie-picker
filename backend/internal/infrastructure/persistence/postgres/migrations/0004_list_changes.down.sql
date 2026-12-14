DROP VIEW movie_activity;
DO $$
BEGIN
    LOCK TABLE movie_list_changes IN ACCESS EXCLUSIVE MODE;
    IF EXISTS (SELECT FROM movie_list_changes) THEN
        CREATE TABLE movie_list_changes_v4_backup AS TABLE movie_list_changes;
    END IF;
END $$;
DROP TABLE movie_list_changes;

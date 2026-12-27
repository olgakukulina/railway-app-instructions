-- Separate source parts of a technical passport:
-- text part (already stored in minio_object_name) plus optional plan/profile.

ALTER TABLE tasks DROP CONSTRAINT IF EXISTS chk_tasks_status;
ALTER TABLE tasks ADD CONSTRAINT chk_tasks_status CHECK (status IN (
    'CREATED',
    'PARSING',
    'NEEDS_PARTS',
    'PARSED',
    'GENERATING',
    'GENERATED',
    'ASSEMBLING',
    'COMPLETED',
    'FAILED'
));

ALTER TABLE tasks
    ADD COLUMN IF NOT EXISTS plan_file_name VARCHAR(500),
    ADD COLUMN IF NOT EXISTS plan_minio_object_name VARCHAR(500),
    ADD COLUMN IF NOT EXISTS profile_file_name VARCHAR(500),
    ADD COLUMN IF NOT EXISTS profile_minio_object_name VARCHAR(500),
    ADD COLUMN IF NOT EXISTS parts_skipped BOOLEAN NOT NULL DEFAULT FALSE;

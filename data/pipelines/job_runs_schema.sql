BEGIN;

CREATE TABLE IF NOT EXISTS public.job_runs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_name TEXT NOT NULL,
    target_date DATE NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT job_runs_job_name_target_date_key UNIQUE (job_name, target_date)
);

CREATE INDEX IF NOT EXISTS job_runs_job_name_target_date_idx
    ON public.job_runs (job_name, target_date);
CREATE UNIQUE INDEX IF NOT EXISTS job_runs_one_processing_per_job_idx
    ON public.job_runs (job_name)
    WHERE status = 'processing';

REVOKE ALL ON TABLE public.job_runs FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON TABLE public.job_runs TO telemetry_owner;
GRANT USAGE, SELECT ON SEQUENCE public.job_runs_id_seq TO telemetry_owner;

COMMIT;
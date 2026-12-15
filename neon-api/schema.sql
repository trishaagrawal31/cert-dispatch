CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS cert_dispatch_student_archive (
    record_id TEXT PRIMARY KEY,
    row_data JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE OR REPLACE VIEW cert_dispatch_public_credentials
WITH (security_barrier = true) AS
WITH credential_rows AS (
    SELECT
        encode(
            digest(upper(btrim(credential.value)), 'sha256'),
            'hex'
        ) AS credential_hash,
        btrim(status.value) AS source_status
    FROM cert_dispatch_student_archive AS archive
    CROSS JOIN LATERAL (
        SELECT archive.row_data -> 'values' ->> (header.ordinality::int - 1) AS value
        FROM jsonb_array_elements_text(archive.row_data -> 'headers')
            WITH ORDINALITY AS header(name, ordinality)
        WHERE lower(btrim(header.name)) = 'credential id'
        ORDER BY header.ordinality
        LIMIT 1
    ) AS credential
    CROSS JOIN LATERAL (
        SELECT archive.row_data -> 'values' ->> (header.ordinality::int - 1) AS value
        FROM jsonb_array_elements_text(archive.row_data -> 'headers')
            WITH ORDINALITY AS header(name, ordinality)
        WHERE lower(btrim(header.name)) = 'status'
        ORDER BY header.ordinality
        LIMIT 1
    ) AS status
    WHERE btrim(credential.value) <> ''
      AND btrim(status.value) IN ('Sent', 'Revoked')
)
SELECT
    credential_hash,
    CASE
        WHEN bool_or(source_status = 'Revoked') THEN 'revoked'
        ELSE 'valid'
    END AS status
FROM credential_rows
GROUP BY credential_hash;

-- Run as the database owner, replacing the example password with a strong,
-- unique value. Give this role only the view access required by the Vercel verification API.
CREATE ROLE cert_dispatch_verify_reader LOGIN PASSWORD 'REPLACE_WITH_STRONG_PASSWORD';
GRANT USAGE ON SCHEMA public TO cert_dispatch_verify_reader;
GRANT SELECT ON cert_dispatch_public_credentials TO cert_dispatch_verify_reader;

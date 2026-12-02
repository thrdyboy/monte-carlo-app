-- Staging view over raw.tma_input
{% set raw_tma = adapter.get_relation(
    database=target.database,
    schema='raw',
    identifier='tma_input'
) %}

{% if raw_tma is not none %}
SELECT *
FROM {{ raw_tma }}
{% else %}
SELECT
    CAST(NULL AS BIGINT) AS "Tahun",
    CAST(NULL AS TEXT) AS "Bulan_Nama",
    CAST(NULL AS BIGINT) AS "Hari",
    CAST(NULL AS TEXT) AS "Waktu",
    CAST(NULL AS DOUBLE PRECISION) AS "TMA (m)",
    CAST(NULL AS TEXT) AS run_id,
    CAST(NULL AS TIMESTAMPTZ) AS ingested_at
WHERE FALSE
{% endif %}

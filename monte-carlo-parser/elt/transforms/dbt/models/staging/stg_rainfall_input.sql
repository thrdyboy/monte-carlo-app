-- Staging view over raw.rainfall_input
{% set raw_rainfall = adapter.get_relation(
    database=target.database,
    schema='raw',
    identifier='rainfall_input'
) %}

{% if raw_rainfall is not none %}
SELECT *
FROM {{ raw_rainfall }}
{% else %}
SELECT
    CAST(NULL AS BIGINT) AS "Tahun",
    CAST(NULL AS TEXT) AS run_id,
    CAST(NULL AS TIMESTAMPTZ) AS ingested_at
WHERE FALSE
{% endif %}

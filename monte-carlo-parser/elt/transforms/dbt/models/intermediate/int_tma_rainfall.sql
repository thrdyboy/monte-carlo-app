-- Intermediate model combining TMA summary metrics by run_id
{% set mc_tma = adapter.get_relation(
    database=target.database,
    schema='intermediate',
    identifier='mc_tma_summary'
) %}

{% if mc_tma is not none %}
SELECT
    t."Mean" AS tma_mean,
    t."P05" AS tma_p05,
    t."P95" AS tma_p95,
    t."Max_Sim" AS tma_max_sim,
    t.run_id,
    t.ingested_at
FROM {{ mc_tma }} t
{% else %}
SELECT
    CAST(NULL AS DOUBLE PRECISION) AS tma_mean,
    CAST(NULL AS DOUBLE PRECISION) AS tma_p05,
    CAST(NULL AS DOUBLE PRECISION) AS tma_p95,
    CAST(NULL AS DOUBLE PRECISION) AS tma_max_sim,
    CAST(NULL AS TEXT) AS run_id,
    CAST(NULL AS TIMESTAMPTZ) AS ingested_at
WHERE FALSE
{% endif %}

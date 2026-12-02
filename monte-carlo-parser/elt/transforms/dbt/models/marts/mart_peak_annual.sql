-- Mart exposing annual peak TMA statistics per run_id
{{ config(alias='peak_annual') }}

{% set mc_tma = adapter.get_relation(
    database=target.database,
    schema='intermediate',
    identifier='mc_tma_summary'
) %}

{% if mc_tma is not none %}
SELECT
    run_id,
    MAX("Max_Sim") AS peak_max_sim,
    MAX("P95") AS peak_p95,
    MAX("Mean") AS peak_mean,
    MAX(ingested_at) AS ingested_at
FROM {{ mc_tma }}
GROUP BY run_id
{% else %}
SELECT
    CAST(NULL AS TEXT) AS run_id,
    CAST(NULL AS DOUBLE PRECISION) AS peak_max_sim,
    CAST(NULL AS DOUBLE PRECISION) AS peak_p95,
    CAST(NULL AS DOUBLE PRECISION) AS peak_mean,
    CAST(NULL AS TIMESTAMPTZ) AS ingested_at
WHERE FALSE
{% endif %}

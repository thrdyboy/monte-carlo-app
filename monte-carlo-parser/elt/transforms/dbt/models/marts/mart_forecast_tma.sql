-- Mart promoting intermediate.mc_tma_summary to marts.forecast_tma_daily
{{ config(alias='forecast_tma_daily') }}

{% set mc_tma = adapter.get_relation(
    database=target.database,
    schema='intermediate',
    identifier='mc_tma_summary'
) %}

{% if mc_tma is not none %}
SELECT
    "Mean",
    "P05",
    "P95",
    "Max_Sim",
    run_id,
    ingested_at
FROM {{ mc_tma }}
{% else %}
SELECT
    CAST(NULL AS DOUBLE PRECISION) AS "Mean",
    CAST(NULL AS DOUBLE PRECISION) AS "P05",
    CAST(NULL AS DOUBLE PRECISION) AS "P95",
    CAST(NULL AS DOUBLE PRECISION) AS "Max_Sim",
    CAST(NULL AS TEXT) AS run_id,
    CAST(NULL AS TIMESTAMPTZ) AS ingested_at
WHERE FALSE
{% endif %}

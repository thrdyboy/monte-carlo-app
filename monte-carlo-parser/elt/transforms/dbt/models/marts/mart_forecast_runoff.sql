-- Mart exposing runoff forecasts from intermediate models (mc and markov)
{{ config(alias='forecast_runoff') }}

{% set mc_runoff = adapter.get_relation(
    database=target.database,
    schema='intermediate',
    identifier='mc_runoff_details'
) %}
{% set markov_runoff = adapter.get_relation(
    database=target.database,
    schema='intermediate',
    identifier='markov_runoff_details'
) %}

{% if mc_runoff is not none and markov_runoff is not none %}
SELECT
    run_id,
    ingested_at,
    'mc' AS model_type,
    to_jsonb(mc) AS details
FROM {{ mc_runoff }} mc
UNION ALL
SELECT
    run_id,
    ingested_at,
    'markov' AS model_type,
    to_jsonb(mk) AS details
FROM {{ markov_runoff }} mk
{% elif mc_runoff is not none %}
SELECT
    *,
    'mc' AS model_type
FROM {{ mc_runoff }}
{% elif markov_runoff is not none %}
SELECT
    *,
    'markov' AS model_type
FROM {{ markov_runoff }}
{% else %}
SELECT
    CAST(NULL AS TEXT) AS run_id,
    CAST(NULL AS TIMESTAMPTZ) AS ingested_at,
    CAST(NULL AS TEXT) AS model_type
WHERE FALSE
{% endif %}

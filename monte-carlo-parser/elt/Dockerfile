FROM mambaorg/micromamba:1.5.8

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app/airflow/logs /app/airflow/plugins /app/airflow/dags /app/data \
    && chown -R $MAMBA_USER:$MAMBA_USER /app

USER $MAMBA_USER

COPY --chown=$MAMBA_USER:$MAMBA_USER environment.yml /tmp/environment.yml
COPY --chown=$MAMBA_USER:$MAMBA_USER elt/environment.yml /tmp/elt-environment.yml

RUN micromamba install -y -n base -f /tmp/environment.yml \
    && micromamba install -y -n base -f /tmp/elt-environment.yml \
    && micromamba clean --all --yes

ARG MAMBA_DOCKERFILE_ACTIVATE=1
ENV AIRFLOW_HOME=/app/airflow \
    PATH="/opt/conda/bin:${PATH}" \
    PYTHONPATH="/app"

WORKDIR /app
COPY --chown=$MAMBA_USER:$MAMBA_USER elt/orchestration/dags /app/airflow/dags
COPY --chown=$MAMBA_USER:$MAMBA_USER elt /app/elt

RUN chown -R $MAMBA_USER:$MAMBA_USER /app/airflow/logs
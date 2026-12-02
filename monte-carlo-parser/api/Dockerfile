FROM mambaorg/micromamba:1.5.8

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app/data \
    && chown -R $MAMBA_USER:$MAMBA_USER /app

USER $MAMBA_USER

COPY --chown=$MAMBA_USER:$MAMBA_USER environment.yml /tmp/environment.yml
COPY --chown=$MAMBA_USER:$MAMBA_USER api/environment.yml /tmp/api-environment.yml

RUN micromamba install -y -n base -f /tmp/environment.yml \
    && micromamba install -y -n base -f /tmp/api-environment.yml \
    && micromamba clean --all --yes

ARG MAMBA_DOCKERFILE_ACTIVATE=1
ENV PATH="/opt/conda/bin:${PATH}" \
    PYTHONPATH="/app"

WORKDIR /app
COPY --chown=$MAMBA_USER:$MAMBA_USER api /app/api
COPY --chown=$MAMBA_USER:$MAMBA_USER elt /app/elt

EXPOSE 8000
CMD ["sh", "-c", "uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]

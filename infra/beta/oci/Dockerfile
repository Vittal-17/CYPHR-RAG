ARG PYTHON_IMAGE
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHON_DOTENV_DISABLED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY backend/requirements-runtime.txt /tmp/cyphr-requirements.txt
RUN --network=none --mount=type=bind,from=wheels,source=.,target=/wheels,ro \
    python -m pip install --no-compile --no-cache-dir --no-index --only-binary=:all: \
        --find-links=/wheels --require-hashes -r /wheels/requirements.lock \
    && python -m pip check \
    && python -m pip install --dry-run --no-cache-dir --no-index --only-binary=:all: \
        -r /tmp/cyphr-requirements.txt \
    && rm /tmp/cyphr-requirements.txt \
    && python -m pip uninstall --yes pip \
    && rm -r /usr/local/lib/python3.12/ensurepip

COPY backend/app/ ./app/
COPY backend/auth.py backend/config.py backend/database.py backend/embeddings.py \
     backend/llm_providers.py backend/main.py backend/provider_privacy.py backend/services.py ./

USER 10001:10001

ARG PYTHON_IMAGE=python@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f
FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY sources/auth/server.py /app/auth/server.py
COPY sources/fixtures/server.py /app/fixtures/server.py
COPY sources/fixtures/openapi.json /app/fixtures/openapi.json

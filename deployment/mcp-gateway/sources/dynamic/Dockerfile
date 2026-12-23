ARG PYTHON_IMAGE=python@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f
FROM ${PYTHON_IMAGE}

RUN python -m venv /opt/venv
COPY requirements.lock.txt /tmp/requirements.lock.txt
RUN /opt/venv/bin/pip install \
    --index-url https://pypi.tuna.tsinghua.edu.cn/simple \
    --require-hashes \
    --only-binary=:all: \
    --no-cache-dir \
    -r /tmp/requirements.lock.txt

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY source /app/source

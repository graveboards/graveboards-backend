FROM python:3.14-slim AS builder

ENV DEBIAN_FRONTEND=noninteractive

WORKDIR /build

# Remove once psycopg2 publishes a 3.14 wheel
RUN apt-get update && apt-get install -y --no-install-recommends libpq-dev build-essential && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
COPY app/version.py app/version.py
COPY README.md .
COPY LICENSE .

# Install runtime dependencies from the lockfile: `pip install .` alone resolves every
# floor-only constraint to whatever is newest, so the image and CI can disagree.
RUN pip install --no-cache-dir --prefix=/usr/local --root-user-action=ignore uv hatchling && \
    uv export --frozen --no-emit-project -o /tmp/requirements.txt && \
    pip install --no-cache-dir --prefix=/usr/local --root-user-action=ignore \
        -r /tmp/requirements.txt && \
    pip install --no-cache-dir --prefix=/usr/local --root-user-action=ignore \
        --no-deps --no-build-isolation .

FROM python:3.14-slim AS test-builder

ENV DEBIAN_FRONTEND=noninteractive

WORKDIR /build

# Remove once psycopg2 publishes a 3.14 wheel
RUN apt-get update && apt-get install -y --no-install-recommends libpq-dev build-essential && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
COPY app/version.py app/version.py
COPY README.md .
COPY LICENSE .

RUN pip install --no-cache-dir --prefix=/usr/local --root-user-action=ignore uv hatchling && \
    uv export --frozen --all-extras --no-emit-project -o /tmp/requirements.txt && \
    pip install --no-cache-dir --prefix=/usr/local --root-user-action=ignore \
        -r /tmp/requirements.txt && \
    pip install --no-cache-dir --prefix=/usr/local --root-user-action=ignore \
        --no-deps --no-build-isolation .

FROM python:3.14-slim AS runner

ENV DEBIAN_FRONTEND=noninteractive

# Set via --build-arg from the host's git checkout (see deploy.sh/deploy.ps1);
# the container itself has no .git directory or git binary to introspect.
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=${GIT_COMMIT}

WORKDIR /app

# The container root is read-only in production; point temp files at the
# writable instance volume so ffmpeg and tempfile have somewhere to work.
ENV TMPDIR=/app/instance/audio/.tmp

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ffmpeg \
    libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

COPY --from=builder /usr/local /usr/local

COPY . .

COPY entrypoint.sh /app
COPY wait-for-it.sh /app

RUN sed -i 's/\r$//' /app/entrypoint.sh /app/wait-for-it.sh && \
    chmod +x /app/entrypoint.sh /app/wait-for-it.sh

EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]

CMD [ \
    "uvicorn", \
    "app.connexion_app:create_connexion_app", \
    "--factory", \
    "--host", "0.0.0.0", \
    "--port", "8000" \
]

FROM python:3.14-slim AS test-runner

ENV DEBIAN_FRONTEND=noninteractive

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ffmpeg \
    libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

COPY --from=test-builder /usr/local /usr/local

COPY --chmod=755 . .

RUN sed -i 's/\r$//' /app/entrypoint.sh /app/wait-for-it.sh \
    && chmod -R a+rwX /app

EXPOSE 8000

ENTRYPOINT ["/app/entrypoint.sh"]

CMD [ "pytest", "-v" ]

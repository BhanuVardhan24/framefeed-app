# ==========================================
# Stage 1 - Build application dependencies
# ==========================================

FROM python:3.13-slim AS builder

WORKDIR /build

COPY requirements.txt .

RUN python -m pip install \
    --no-cache-dir \
    --upgrade pip setuptools wheel

RUN python -m pip install \
    --no-cache-dir \
    --target=/opt/dependencies \
    -r requirements.txt


# ==========================================
# Stage 2 - Runtime image
# ==========================================

FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/dependencies

WORKDIR /srv

RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
       ffmpeg \
       ca-certificates \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Remove packaging tools bundled with the base image
RUN python -m pip uninstall -y pip setuptools wheel \
    && rm -rf /usr/local/lib/python3.13/ensurepip

# Copy application dependencies from the builder
COPY --from=builder /opt/dependencies /opt/dependencies

# Copy application source
COPY app ./app

# Run as a non-root user
USER 10001

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "app.main:api", "--host", "0.0.0.0", "--port", "8000"]
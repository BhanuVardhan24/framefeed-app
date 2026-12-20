import os
import time
from contextlib import contextmanager

from prometheus_client import Counter, Histogram, start_http_server

ROLE = os.getenv("ROLE", "web")


HTTP_REQUESTS = Counter(
    "framefeed_http_requests_total",
    "Completed HTTP requests",
    ["service_role", "method", "status"],
)

HTTP_DURATION = Histogram(
    "framefeed_http_duration_seconds",
    "HTTP request duration in seconds",
    ["service_role", "method"],
    buckets=(
        0.005,
        0.01,
        0.025,
        0.05,
        0.1,
        0.25,
        0.5,
        1,
        2,
        5,
        10,
        30,
    ),
)

CACHE_REQUESTS = Counter(
    "framefeed_cache_requests_total",
    "Timeline cache lookup results",
    ["result"],
)

MEDIA_PROCESSED = Counter(
    "framefeed_media_processed_total",
    "Media processing attempts",
    ["result"],
)

MEDIA_DURATION = Histogram(
    "framefeed_media_duration_seconds",
    "Media processing duration",
    buckets=(
        0.1,
        0.5,
        1,
        2,
        5,
        10,
        20,
        30,
        60,
        90,
        120,
        180,
        300,
    ),
)


def start_metrics():
    start_http_server(
        port=9102,
        addr="0.0.0.0",
    )


class HTTPMetricsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope["path"] in ("/health", "/ready"):
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status = "500"

        async def observe_response(message):
            nonlocal status

            if message["type"] == "http.response.start":
                status = str(message["status"])

            await send(message)

        try:
            await self.app(scope, receive, observe_response)

        finally:
            elapsed = time.perf_counter() - started

            HTTP_REQUESTS.labels(
                ROLE,
                scope["method"],
                status,
            ).inc()

            HTTP_DURATION.labels(
                ROLE,
                scope["method"],
            ).observe(elapsed)


@contextmanager
def observe_media():
    started = time.perf_counter()
    result = "failure"

    try:
        yield
        result = "success"

    finally:
        MEDIA_PROCESSED.labels(result).inc()

        MEDIA_DURATION.observe(time.perf_counter() - started)


for outcome in ("hit", "miss", "error"):
    CACHE_REQUESTS.labels(outcome)

for outcome in ("success", "failure"):
    MEDIA_PROCESSED.labels(outcome)

"""Prometheus metrics shared by the API and the worker."""

from prometheus_client import Counter, Histogram

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
REQUESTS = Histogram("http_request_seconds", "Response time", ["method", "route", "status"], buckets=BUCKETS)
AI_CALLS = Counter("ai_calls_total", "Model calls", ["product", "outcome"])

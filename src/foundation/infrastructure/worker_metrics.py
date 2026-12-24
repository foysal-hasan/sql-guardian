"""Metrics of the worker. Kept apart, so that API processes do not report empty copies of them."""

from prometheus_client import Gauge, Histogram

JOBS = Histogram(
    "job_seconds", "Job run time", ["kind", "outcome"], buckets=(0.05, 0.25, 1, 5, 15, 30, 60, 120, 300)
)
JOBS_DUE = Gauge("jobs_due", "Jobs that should be running now")
JOBS_AGE = Gauge("jobs_oldest_seconds", "How long the oldest due job has waited")
JOBS_FAILED = Gauge("jobs_failed", "Jobs that used all their attempts")
AI_SPENT = Gauge("ai_spent_dollars", "AI cost of the whole service this month")
AI_LIMIT = Gauge("ai_limit_dollars", "Most the service may spend on AI in a month")

"""Locust load test script targeting p95 < 800ms at 50 concurrent users (P13)."""

from __future__ import annotations

from locust import HttpUser, between, task


class RipApiUser(HttpUser):
    wait_time = between(0.5, 1.5)

    @task(3)
    def health_check(self) -> None:
        self.client.get("/healthz")

    @task(1)
    def public_verify_invalid(self) -> None:
        self.client.get("/verify/nonexistent-token", name="/verify/[token]")

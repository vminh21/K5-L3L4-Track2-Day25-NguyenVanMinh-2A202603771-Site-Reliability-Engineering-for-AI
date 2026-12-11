"""Signal-based reliability hooks for the frozen AI gateway.

Bound retries, respect provider cooldown, isolate tenants, and keep the queue
short. All decisions use gateway inputs and local monotonic state; this module
does not read the harness, scenario names, environment, or result files.
Only Python's standard library is used. Measurements and tradeoffs: REPORT.md.
"""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",  # degraded service when primary fails
    "max_attempts": 2,               # one initial call + at most one retry per model
    "request_timeout_s": 1.0,        # socket timeout; not an end-to-end deadline
    "max_inflight": 10,              # soft admission bound: six slots + short queue
    "tenant_rate_per_s": 10.0,       # bound sustained demand from any one tenant
    "tenant_burst": 12,              # normal bursts; inflight bound still limits queue
    "breaker_failure_threshold": 4,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Full jitter for transient failures, with retry-after as a lower bound.

    Ordinary backoff is capped at 200 ms. A provider-directed wait can exceed
    that cap: silently shortening retry-after would violate its rate limit.
    Such a retry may recover availability while missing the TTFT objective.
    """
    exponent = min(8, max(0, attempt - 1))
    delay = rng.uniform(0.0, min(0.2, 0.05 * (2 ** exponent)))
    if retry_after_s is not None:
        delay += max(0.0, retry_after_s)
    return delay


def is_retryable(status: int) -> bool:
    """Retry throttling and transient server failures for this read-only mock.

    Validation/auth errors and unsupported operations need a caller/config
    change. Production retries of side effects require idempotency support.
    """
    return status in (429, 500, 502, 503, 504)


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """One admitted probe request after cooldown, with synchronized state.

    Calls already in flight when the breaker opens must not close it again.
    Only the thread admitted as the half-open probe can resolve that probe.
    The gateway checks allow() once per model, not once per retry attempt.
    """

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self.lock = threading.Lock()
        self._failures = 0
        self._opened_at = 0.0
        self._probe_owner: int | None = None

    def allow(self) -> bool:
        with self.lock:
            if self.state == "closed":
                return True
            if self.state == "open" and now() - self._opened_at >= self.reset_s:
                self.state = "half-open"
                self._probe_owner = threading.get_ident()
                return True
            return False

    def record(self, success: bool) -> None:
        with self.lock:
            if self.state == "open":
                return
            if self.state == "half-open":
                if threading.get_ident() != self._probe_owner:
                    return
                self._probe_owner = None
                if success:
                    self.state = "closed"
                    self._failures = 0
                else:
                    self.state = "open"
                    self._opened_at = now()
                return
            if success:
                self._failures = 0
            else:
                self._failures += 1
                if self._failures >= self.failure_threshold:
                    self.state = "open"
                    self._opened_at = now()


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Thread-safe request bucket; monotonic refill, bounded idle credit."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.lock = threading.Lock()
        self._tokens = float(burst)
        self._updated_at = now()

    def allow(self) -> bool:
        with self.lock:
            current = now()
            elapsed = max(0.0, current - self._updated_at)
            self._tokens = min(float(self.burst), self._tokens + elapsed * self.rate_per_s)
            self._updated_at = current
            if self._tokens < 1.0:
                return False
            self._tokens -= 1.0
            return True


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Bound admitted work rather than keep growing the provider's queue.

    The latency sample contains only completed successes and can stay stale
    while shedding. Using it as a global stop condition risks never reopening.
    Inflight gives a cold-start-safe signal and recovers as work completes.
    The frozen gateway snapshots/increments separately, so this is a soft cap.
    """
    return inflight >= CONFIG["max_inflight"]


def now() -> float:
    return time.monotonic()

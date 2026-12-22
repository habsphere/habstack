"""Pipeline configuration."""

# Intentional bug: threshold is in seconds (2) while events use milliseconds,
# and active_status is uppercase while loader emits lowercase.
MAX_LATENCY_MS = 2
ACTIVE_STATUS = "OK"

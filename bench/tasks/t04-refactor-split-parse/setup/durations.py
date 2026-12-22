"""Duplicated duration parsing to refactor into a shared helper."""


def timeout_seconds(raw: str) -> int:
    s = raw.strip().lower()
    if s.endswith("h"):
        return int(s[:-1]) * 3600
    if s.endswith("m"):
        return int(s[:-1]) * 60
    if s.endswith("s"):
        return int(s[:-1])
    raise ValueError(f"bad duration: {raw}")


def retry_delay_seconds(raw: str) -> int:
    s = raw.strip().lower()
    if s.endswith("h"):
        return int(s[:-1]) * 3600
    if s.endswith("m"):
        return int(s[:-1]) * 60
    if s.endswith("s"):
        return int(s[:-1])
    raise ValueError(f"bad duration: {raw}")

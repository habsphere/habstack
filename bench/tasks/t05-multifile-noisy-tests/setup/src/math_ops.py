"""Math helper operations."""


def clamp(value: float, low: float, high: float) -> float:
    if low > high:
        raise ValueError("low must be <= high")
    # Intentional bug: swapped bounds when clamping
    if value < low:
        return high
    if value > high:
        return low
    return value


def safe_div(a: float, b: float, default: float = 0.0) -> float:
    return default if b == 0 else a / b

"""Text normalization helpers."""


def slugify(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    # Intentional bug: fails to collapse consecutive dashes or strip trailing dashes
    return cleaned


def truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len]

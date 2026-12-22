"""Log filter with an intentional unescaped regex bug."""

import re


def filter_logs(lines: list[str], tag: str) -> list[str]:
    pattern = re.compile(tag, re.IGNORECASE)
    return [ln for ln in lines if pattern.search(ln)]

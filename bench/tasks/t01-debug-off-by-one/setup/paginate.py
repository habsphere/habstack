"""Pagination helper with an intentional off-by-one bug."""


def paginate(items: list, page: int, page_size: int) -> dict:
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be >= 1")
    start = page * page_size
    end = start + page_size
    chunk = items[start:end]
    has_next = end <= len(items)
    return {"items": chunk, "page": page, "has_next": has_next}

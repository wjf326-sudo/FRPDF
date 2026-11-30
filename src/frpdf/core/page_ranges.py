"""Parse one-based page selections into zero-based document order."""

from __future__ import annotations

import re

_TOKEN = re.compile(r"(?:(\d+)|\s*(\d*)\s*-\s*(\d*)\s*)", flags=re.ASCII)


def parse_page_ranges(text: str, page_count: int) -> tuple[int, ...]:
    """Accept selections such as 1-3,5,8- and return unique pages."""
    selected: set[int] = set()
    for token in text.split(","):
        match = _TOKEN.fullmatch(token.strip())
        if match is None:
            raise ValueError("请输入有效页码范围，例如 1-3,5,8-")
        single, first, last = match.groups()
        if single is not None:
            start = stop = int(single)
        elif first or last:
            start, stop = int(first or "1"), int(last) if last else page_count
        else:
            raise ValueError("请输入至少一个页码")
        if not 1 <= start <= stop <= page_count:
            raise ValueError(f"页码范围须位于 1 到 {page_count} 页之间")
        selected.update(range(start - 1, stop))
    return tuple(sorted(selected))

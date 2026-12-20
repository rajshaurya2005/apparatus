# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27"]
# ///
"""PEP 723 single-file @tool plugin: fetch a page's HTTP status and HTML title."""

from __future__ import annotations

import asyncio
import importlib
import re
import sys

from harness import tool

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


@tool
async def fetch_title(url: str, timeout: float = 10.0) -> str:
    """Fetch a web page and return its HTTP status and HTML title."""
    httpx = importlib.import_module("httpx")
    async with httpx.AsyncClient(follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(url)
    match = _TITLE_RE.search(resp.text)
    title = " ".join(match.group(1).split()) if match else "(no title)"
    return f"{resp.status_code} {title}"


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
    print(asyncio.run(fetch_title.run(url=target)))

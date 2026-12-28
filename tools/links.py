"""Follow every link and picture of a running practice copy, without pressing any button.

    python tools/links.py http://127.0.0.1:8486 path/to/its/data

It signs in with the data folder, not with a password, and signs out at the end.
"""

import re
import sys
from contextlib import contextmanager
from html import unescape
from pathlib import Path
from urllib.parse import urldefrag, urljoin

import httpx

from mediasleuth.login import Login
from mediasleuth.store import Store

MOST = 400


@contextmanager
def signed_in(data: str):
    login = Login(Store(Path(data) / "app.db"))
    token = login.open()
    try:
        yield {login.cookie: token}
    finally:
        login.sign_out(token)


def check(start: str, cookies: dict[str, str]) -> list[str]:
    faults, seen, waiting, pages = [], set(), [(start + "/", "start")], {}
    with httpx.Client(follow_redirects=True, timeout=30, cookies=cookies) as client:
        while waiting and len(seen) < MOST:
            address, source = waiting.pop(0)
            url, part = urldefrag(address)
            if url not in seen:
                seen.add(url)
                answer = client.get(url)
                if answer.url.path == "/signin":
                    faults.append(f"not signed in at {url}")
                if answer.status_code != 200:
                    faults.append(f"{answer.status_code} {url}, on {source}")
                pages[url] = answer.text if "text/html" in answer.headers.get("content-type", "") else ""
                for found in re.findall(r'\s(?:href|src|srcset)="([^"]+)"', pages[url]):
                    to = urljoin(str(answer.url), unescape(found))
                    if to.startswith(start) and "/browse" not in to:
                        waiting.append((to, url))
            if part and pages[url] and f'id="{part}"' not in pages[url]:
                faults.append(f"no #{part} in {url}, on {source}")
    print(f"{len(seen)} addresses, {len(set(faults))} faults")
    return sorted(set(faults))


if __name__ == "__main__":
    with signed_in(sys.argv[2]) as cookies:
        print("\n".join(check(sys.argv[1].rstrip("/"), cookies)))

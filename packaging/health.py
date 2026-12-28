"""Whether the app in this container answers. Asked by the container itself."""

import http.client
import sys

try:
    asked = http.client.HTTPConnection("127.0.0.1", 8484, timeout=8)
    asked.request("GET", "/signin", headers={"X-Forwarded-Proto": "https"})
    sys.exit(asked.getresponse().status >= 400)
except OSError:
    sys.exit(1)

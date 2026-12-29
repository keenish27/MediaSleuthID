"""Whether the app in this container answers. Asked by the container itself."""

import http.client
import os
import ssl
import sys

try:
    if os.environ.get("MEDIASLEUTH_GATEWAY", "").strip():
        asked = http.client.HTTPConnection("127.0.0.1", 8484, timeout=8)
    else:  # the app's own certificate, which nobody vouches for
        asked = http.client.HTTPSConnection("127.0.0.1", 8484, timeout=8, context=ssl._create_unverified_context())
    asked.request("GET", "/signin", headers={"X-Forwarded-Proto": "https"})
    sys.exit(asked.getresponse().status >= 400)
except OSError:
    sys.exit(1)

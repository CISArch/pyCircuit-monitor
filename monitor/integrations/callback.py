"""HTTP result callbacks for locally-submitted test requests."""

from __future__ import annotations

import json
import time
import urllib.error as urllib_error
import urllib.request as urllib_request

from ..engine.security import redact


def post_callback(url, payload, *, attempts=3, timeout_s=15):
    """POST one JSON result to the requester callback URL.

    Retries with exponential backoff; returns an empty string on success
    or a redacted error description.
    """

    last_error = ""
    for attempt in range(attempts):
        try:
            request = urllib_request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            with urllib_request.urlopen(request, timeout=timeout_s) as response:
                response.read()
                if 200 <= response.status < 300:
                    return ""
                last_error = "callback HTTP " + str(response.status)
        except (OSError, ValueError, urllib_error.URLError) as exc:
            last_error = "callback failed: " + type(exc).__name__
        if attempt + 1 < attempts:
            time.sleep(2 ** attempt)
    return redact(last_error)

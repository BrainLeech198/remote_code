"""Probe one application registered on the computer accepting assistance."""

import http.client
import json


def probe(port):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/api/health", headers={"Connection": "close"})
        response = connection.getresponse()
        if response.status != 200:
            return "unhealthy"
        if response.length is None or not 0 < response.length <= 4096:
            return "invalid_response"
        body = json.loads(response.read())
        if not isinstance(body, dict):
            return "invalid_response"
        return "ready" if body.get("status") == "ok" else "unhealthy"
    except (OSError, http.client.HTTPException):
        return "unreachable"
    except (ValueError, RecursionError):
        return "invalid_response"
    finally:
        connection.close()

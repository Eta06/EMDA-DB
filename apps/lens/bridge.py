"""One read-only Lens operation. Credentials travel only via the stdin pipe."""

import json
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdk" / "python"))
from emda_db import Client, ConnectError, ResponseUnknownError, ServerError


def execute(request):
    if not isinstance(request, dict) or request.get("op") not in ("connect", "get"):
        raise ValueError
    client = Client(
        host=request["host"], port=request["port"], server_name=request["server_name"],
        ca_file=request["ca_file"], project=request["project"],
        credential=request["credential"], token=request["api_key"], timeout=5,
    )
    if request["op"] == "connect":
        # project_status requires admin. A read-only probe also checks KV access.
        client.kv_get("lens-probe-" + secrets.token_hex(16))
        return {"ok": True}
    key = request["key"]
    if not isinstance(key, str) or not 1 <= len(key.encode("utf-8")) <= 1023:
        return {"ok": False, "error": "Enter a key of 1 to 1,023 UTF-8 bytes."}
    data = client.kv_get(key)
    if data is None:
        return {"ok": True, "value": None}
    try:
        return {"ok": True, "value": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {"ok": False, "error": "The value is binary. Lens currently displays UTF-8 text."}


def handle(raw):
    if sys.version_info < (3, 15):
        return {"ok": False, "error": "Lens requires Python 3.15 or later."}
    try:
        return execute(json.loads(raw))
    except ServerError as exc:
        message = {
            "unauthorized": "Check your project, credential ID and token.",
            "forbidden": "This credential cannot read this key.",
            "busy": "The project is busy. Try again shortly.",
        }.get(exc.code, "The server declined the request: " + exc.code)
    except (KeyError, TypeError, ValueError, RecursionError):
        message = "Check the server IP, port, TLS name, project, credential ID and 64-digit hex token."
    except (ConnectError, OSError):
        message = "Connection failed. Check the endpoint, TLS name and CA certificate."
    except ResponseUnknownError:
        message = "The server did not return a complete, valid response."
    except AttributeError:
        message = "This Python build lacks the required TLS features."
    return {"ok": False, "error": message}


if __name__ == "__main__":
    print(json.dumps(handle(sys.stdin.buffer.read(65537))))

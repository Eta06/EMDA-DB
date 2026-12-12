"""One Lens operation. Credentials and values travel only via the stdin pipe.

Reads (check, connect, get, keys) never change the store. Writes (put, delete)
change exactly one key and are attempted at most once: this bridge never retries
a write, so a write whose outcome is unknown is reported as such, not repeated.
"""

import json
from pathlib import Path
import secrets
import sys

# A bridge inside an app uses only the bundled SDK in python/; a checkout uses sdk/python.
HERE = Path(__file__).resolve().parent
SDK = HERE / "python" if HERE.parts[-2:] == ("Contents", "Resources") else HERE.parents[1] / "sdk" / "python"
if not (SDK / "emda_db.py").is_file():
    # Fail closed: never import another emda_db from elsewhere on sys.path.
    print(json.dumps({"ok": False, "error": "Lens cannot find its SDK. Rebuild the app."}))
    sys.exit(1)
sys.path.insert(0, str(SDK))
sys.dont_write_bytecode = True  # Importing must not modify the app bundle.
import emda_db
from emda_db import Client, ConnectError, ResponseUnknownError, ServerError


# The SDK rejects a value above half the frame limit; Lens stops a text value here too.
MAX_VALUE_BYTES = 128 * 1024


def _key(request):
    key = request["key"]
    if not isinstance(key, str) or not 1 <= len(key.encode("utf-8")) <= 1023:
        return None
    return key


def execute(request):
    if not isinstance(request, dict) or request.get("op") not in (
        "check", "connect", "get", "keys", "put", "delete"
    ):
        raise ValueError
    if request["op"] == "check":
        # No network: build the SDK's own TLS setup, trusting the macOS root bundle.
        try:
            emda_db._tls_context("/etc/ssl/cert.pem", session=True)
        except (OSError, ValueError, AttributeError):
            return {"ok": False, "error": "This Python build lacks the required TLS features."}
        return {"ok": True}
    client = Client(
        host=request["host"], port=request["port"], server_name=request["server_name"],
        ca_file=request["ca_file"], project=request["project"],
        credential=request["credential"], token=request["api_key"], timeout=5,
    )
    if request["op"] == "connect":
        # project_status requires admin. A read-only probe also checks KV access.
        prefix = request.get("prefix", "")
        if not isinstance(prefix, str) or len(prefix.encode()) > 1023:
            raise ValueError
        client.kv_get(prefix or "lens-probe-" + secrets.token_hex(16))
        return {"ok": True}
    if request["op"] == "keys":
        page = client.kv_keys(prefix=request["prefix"], after=request.get("after"), limit=40)
        return {"ok": True, "keys": page["keys"], "next": page["next_after"]}
    if request["op"] == "put":
        key = _key(request)
        if key is None:
            return {"ok": False, "error": "Enter a key of 1 to 1,023 UTF-8 bytes."}
        value = request.get("value")
        if not isinstance(value, str):
            raise ValueError
        encoded = value.encode("utf-8")
        if len(encoded) > MAX_VALUE_BYTES:
            return {"ok": False, "error": "The value is larger than Lens can store (128 KiB maximum)."}
        # One attempt only. A ServerError or any lower-level failure is handled by handle().
        client.kv_put(key, encoded)
        return {"ok": True}
    if request["op"] == "delete":
        key = _key(request)
        if key is None:
            return {"ok": False, "error": "Enter a key of 1 to 1,023 UTF-8 bytes."}
        client.kv_delete(key)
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
        request = json.loads(raw)
        return execute(request)
    except ServerError as exc:
        if request.get("op") == "keys" and exc.code in ("invalid_request", "invalid_operation"):
            return {"ok": False, "error": "Browsing needs an unsharded EMDA-DB 0.7 or later project. You can still look up an exact key."}
        if request.get("op") == "keys" and exc.code == "forbidden":
            return {"ok": False, "error": "Choose a prefix your credential can read in full."}
        if request.get("op") in ("put", "delete"):
            # The server could not confirm the write either way. Never retry; report it.
            if exc.code == "outcome_unknown":
                return {"ok": False, "indeterminate": True,
                        "error": "The change may or may not have applied. "
                                 "Re-read the key before editing it again."}
            message = {
                "unauthorized": "Check your project, credential ID and token.",
                "forbidden": "This credential cannot write this key.",
                "limit": "The project is full: it has reached its key or storage limit.",
                "write_frozen": "The project is not accepting writes right now.",
                "busy": "The project is busy. The change was not made.",
            }.get(exc.code, "The server declined the change: " + exc.code)
            return {"ok": False, "error": message}
        message = {
            "unauthorized": "Check your project, credential ID and token.",
            "forbidden": "This credential cannot read this key.",
            "busy": "The project is busy. Try again shortly.",
        }.get(exc.code, "The server declined the request: " + exc.code)
    except (KeyError, TypeError, ValueError, RecursionError):
        # A malformed request is rejected before anything is sent: no write occurred.
        message = "Check the server IP, port, TLS name, project, credential ID and 64-digit hex token."
    except ConnectError:
        # Raised only before the request frame is transmitted, so a write did not happen.
        message = "Connection failed. Check the endpoint, TLS name and CA certificate."
    except (OSError, ResponseUnknownError):
        # The frame may already have been sent, so a write's outcome is unknown.
        if isinstance(request, dict) and request.get("op") in ("put", "delete"):
            return {"ok": False, "indeterminate": True,
                    "error": "The change may or may not have applied. "
                             "Re-read the key before editing it again."}
        message = "The server did not return a complete, valid response."
    except AttributeError:
        message = "This Python build lacks the required TLS features."
    return {"ok": False, "error": message}


if __name__ == "__main__":
    print(json.dumps(handle(sys.stdin.buffer.read(65537))))

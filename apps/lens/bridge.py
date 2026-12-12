"""One Lens operation. Credentials and values travel only via the stdin pipe.

Reads (check, connect, get, keys, document_get, sql_read) never change the
store. Writes (put, delete, document_create, document_insert,
document_replace, document_delete, sql) change the store and are attempted at
most once: this bridge never retries a write, so a write whose outcome is
unknown is reported as such, not repeated.

Values cross to Swift so that an int64 can never be silently rounded: SQL cells
and document bodies are re-encoded as text here, not left as JSON numbers for a
lossy f64 parse on the far side.
"""

import json
import math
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
# A single document body and a single SQL statement, capped locally before any network call.
MAX_DOCUMENT_BYTES = 256 * 1024
MAX_STATEMENT_BYTES = 64 * 1024

READ_OPS = ("check", "connect", "get", "keys", "document_get", "sql_read")
WRITE_OPS = (
    "put", "delete", "document_create", "document_insert", "document_replace",
    "document_delete", "sql",
)
VALID_OPS = READ_OPS + WRITE_OPS


class Refused(Exception):
    """A definite, local rejection: nothing was sent, so no write could have happened."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _key(request):
    key = request["key"]
    if not isinstance(key, str) or not 1 <= len(key.encode("utf-8")) <= 1023:
        raise Refused("Enter a key of 1 to 1,023 UTF-8 bytes.")
    return key


def _collection(request):
    name = request.get("collection")
    if not isinstance(name, str) or not 1 <= len(name.encode("utf-8")) <= 128:
        raise Refused("Enter a collection name of 1 to 128 UTF-8 bytes.")
    return name


def _id(request):
    value = request.get("id")
    if not isinstance(value, str) or not 1 <= len(value.encode("utf-8")) <= 256:
        raise Refused("Enter a document ID of 1 to 256 UTF-8 bytes.")
    return value


def _no_duplicate_keys(pairs):
    seen = set()
    for name, _ in pairs:
        if name in seen:
            raise Refused("The JSON has a duplicate key.")
        seen.add(name)
    return dict(pairs)


def _finite_number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise Refused("Use finite JSON numbers.")
    return value


def _document_body(request):
    raw = request.get("document")
    if not isinstance(raw, str):
        raise Refused("Enter the document as JSON text.")
    if len(raw.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise Refused("The document is larger than Lens can store (256 KiB maximum).")
    try:
        document = json.loads(raw, object_pairs_hook=_no_duplicate_keys, parse_float=_finite_number, parse_constant=_finite_number)
    except Refused:
        raise
    except (ValueError, RecursionError):
        raise Refused("The document is not valid JSON.")
    if not isinstance(document, dict):
        raise Refused("A document must be a JSON object, for example {\"name\": \"Pınar\"}.")
    return document


def _params(request):
    raw = request.get("params")
    if raw is None or raw == "":
        return []
    if not isinstance(raw, str):
        raise Refused("Enter the parameters as a JSON array.")
    try:
        params = json.loads(raw, parse_float=_finite_number, parse_constant=_finite_number)
    except (ValueError, RecursionError):
        raise Refused("The parameters are not valid JSON.")
    if not isinstance(params, list):
        raise Refused("Parameters must be a JSON array, for example [42, \"İzmir\", true, null].")
    if len(params) > 256:
        raise Refused("A statement takes at most 256 parameters.")
    for value in params:
        if isinstance(value, (dict, list)):
            raise Refused("Each parameter must be a string, number, boolean or null.")
        if isinstance(value, int) and not isinstance(value, bool) and not -(1 << 63) <= value < (1 << 63):
            raise Refused("An integer parameter must fit in signed 64 bits.")
    return params


def _statement(request):
    statement = request.get("statement")
    if not isinstance(statement, str) or not statement.strip():
        raise Refused("Enter a SQL statement.")
    if len(statement.encode("utf-8")) > MAX_STATEMENT_BYTES:
        raise Refused("The statement is larger than Lens sends (64 KiB maximum).")
    return statement


def _encode_cell(value):
    """Re-encode one SQL cell so Swift never parses a bare int64 as a float."""
    if value is None:
        return {"k": "null"}
    if value is True or value is False:
        return {"k": "bool", "b": value}
    if isinstance(value, int):
        return {"k": "int", "v": str(value)}
    if isinstance(value, float):
        return {"k": "real", "r": value}
    if isinstance(value, str):
        return {"k": "text", "v": value}
    raise ResponseUnknownError("Unexpected SQL cell type")


def _sql_reply(result):
    if isinstance(result, dict) and isinstance(result.get("columns"), list) and isinstance(result.get("rows"), list):
        columns = [c for c in result["columns"] if isinstance(c, str)]
        if len(columns) != len(result["columns"]):
            raise ResponseUnknownError("Invalid SQL columns")
        if not all(isinstance(row, list) for row in result["rows"]):
            raise ResponseUnknownError("Invalid SQL row")
        table = [[_encode_cell(cell) for cell in row] for row in result["rows"]]
        if any(len(row) != len(columns) for row in table):
            raise ResponseUnknownError("Ragged SQL rows")
        return {"ok": True, "columns": columns, "table": table}
    if isinstance(result, dict):
        status = result.get("status")
        changed = result.get("rows")
        if status in ("inserted", "deleted", "updated") and type(changed) is int and changed >= 0:
            return {"ok": True, "changed": changed, "status": status}
        if status in ("table_created", "table_altered", "table_dropped", "index_created", "index_dropped"):
            return {"ok": True, "changed": 0, "status": status}
    raise ResponseUnknownError("Unrecognized SQL result")


def _connect(client, request):
    """Confirm the credential with a no-scope project_ping, falling back for older servers."""
    try:
        reply = client.request({"op": "project_ping"})
        if isinstance(reply, dict) and reply.get("authenticated") is True:
            return {"ok": True}
        raise ResponseUnknownError("Unexpected project_ping reply")
    except ServerError as exc:
        # An older server does not know project_ping; a current one never refuses it for scope.
        if exc.code not in ("invalid_request", "invalid_operation"):
            raise
    prefix = request.get("prefix", "")
    if not isinstance(prefix, str) or len(prefix.encode()) > 1023:
        raise Refused("A prefix is at most 1,023 UTF-8 bytes.")
    client.kv_get(prefix or "lens-probe-" + secrets.token_hex(16))
    return {"ok": True}


def execute(request):
    if not isinstance(request, dict) or request.get("op") not in VALID_OPS:
        raise ValueError
    op = request["op"]
    if op == "check":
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

    if op == "connect":
        return _connect(client, request)
    if op == "keys":
        page = client.kv_keys(prefix=request["prefix"], after=request.get("after"), limit=40)
        return {"ok": True, "keys": page["keys"], "next": page["next_after"]}
    if op == "put":
        key = _key(request)
        value = request.get("value")
        if not isinstance(value, str):
            raise ValueError
        encoded = value.encode("utf-8")
        if len(encoded) > MAX_VALUE_BYTES:
            raise Refused("The value is larger than Lens can store (128 KiB maximum).")
        expected = request.get("expected")
        client.kv_compare_put(key, None if expected is None else expected.encode("utf-8"), encoded)
        return {"ok": True}
    if op == "delete":
        client.kv_compare_delete(_key(request), request["expected"].encode("utf-8"))
        return {"ok": True}
    if op == "get":
        key = _key(request)
        data = client.kv_get(key)
        if data is None:
            return {"ok": True, "value": None}
        try:
            return {"ok": True, "value": data.decode("utf-8")}
        except UnicodeDecodeError:
            return {"ok": False, "error": "The value is binary. Lens currently displays UTF-8 text."}

    if op == "document_create":
        if client.document_create(_collection(request), {"fields": []}) is not None:
            raise ResponseUnknownError("Invalid document create result")
        return {"ok": True}
    if op == "document_get":
        document = client.document_get(_collection(request), _id(request))
        if document is None:
            return {"ok": True, "found": False}
        return {"ok": True, "found": True,
                "document": json.dumps(document, ensure_ascii=False, indent=2)}
    if op == "document_insert":
        collection, doc_id, body = _collection(request), _id(request), _document_body(request)
        if client.document_insert(collection, doc_id, body) is not None:
            raise ResponseUnknownError("Invalid document insert result")
        return {"ok": True}
    if op == "document_replace":
        collection, doc_id, body = _collection(request), _id(request), _document_body(request)
        if client.document_replace(collection, doc_id, body) is not None:
            raise ResponseUnknownError("Invalid document replace result")
        return {"ok": True}
    if op == "document_delete":
        deleted = client.document_delete(_collection(request), _id(request))
        if not isinstance(deleted, bool):
            raise ResponseUnknownError("Invalid delete result")
        return {"ok": True, "deleted": deleted}

    if op == "sql_read":
        return _sql_reply(client.sql_read(_statement(request), _params(request)))
    # op == "sql": an explicit, confirmed write path.
    return _sql_reply(client.sql(_statement(request), _params(request)))


def _unknown(op):
    """A write whose frame may already have reached the server: never guess."""
    return {"ok": False, "indeterminate": True,
            "error": "The change may or may not have applied. "
                     "Re-read it before changing it again."}


def _server_message(op, code):
    if op in ("document_create",):
        return {
            "invalid_operation": "A collection with that name already exists, or the name is invalid.",
            "forbidden": "This credential cannot create collections.",
        }.get(code)
    if op in ("document_insert",):
        return {
            "invalid_operation": "A document with that ID already exists, or the collection name or ID "
                                 "is invalid. Use Replace to overwrite an existing document.",
            "not_found": "That collection does not exist. Create it first.",
            "forbidden": "This credential cannot write this collection.",
        }.get(code)
    if op in ("document_replace",):
        return {
            "not_found": "No document with that ID exists in this collection. Use Insert to add it.",
            "forbidden": "This credential cannot write this collection.",
        }.get(code)
    if op in ("document_delete",):
        return {
            "not_found": "No such collection in this project.",
            "forbidden": "This credential cannot write this collection.",
        }.get(code)
    if op == "document_get":
        return {
            "not_found": "No such collection in this project.",
            "forbidden": "This credential cannot read this collection.",
        }.get(code)
    if op == "sql_read":
        return {
            "invalid_operation": "This is not a read-only query, or it is not valid SQL. "
                                 "Use the write button, with a confirmation, to change data.",
            "not_found": "The query refers to a table or column that does not exist.",
            "forbidden": "This credential cannot read that table.",
        }.get(code)
    if op == "sql":
        return {
            "invalid_operation": "The server could not run this statement. One statement at a time, "
                                 "and some values (such as booleans) must be passed as parameters.",
            "not_found": "The statement refers to a table or column that does not exist.",
            "forbidden": "This credential cannot write that table.",
            "limit": "A server limit was reached. Check the request size and project quota.",
            "write_frozen": "The project is not accepting writes right now.",
            "busy": "The project is busy. The change was not made.",
        }.get(code)
    return None


def handle(raw):
    if sys.version_info < (3, 15):
        return {"ok": False, "error": "Lens requires Python 3.15 or later."}
    request = None
    try:
        request = json.loads(raw)
        return execute(request)
    except Refused as exc:
        # Checked locally before anything was sent: a definite rejection, never indeterminate.
        return {"ok": False, "error": exc.message}
    except ServerError as exc:
        op = request.get("op") if isinstance(request, dict) else None
        if op in ("put", "delete") and exc.code == "conflict":
            return {"ok": False, "error": "The key changed. Close this dialog and re-read the key before editing."}
        if op in ("put", "delete") and exc.code == "invalid_request":
            return {"ok": False, "error": "Conditional edits require an unsharded EMDA-DB 0.8 or later project."}
        if op == "keys" and exc.code in ("invalid_request", "invalid_operation"):
            return {"ok": False, "error": "Browsing needs an unsharded EMDA-DB 0.7 or later project. You can still look up an exact key."}
        if op == "keys" and exc.code == "forbidden":
            return {"ok": False, "error": "Choose a prefix your credential can read in full."}
        if op in WRITE_OPS and exc.code == "outcome_unknown":
            return _unknown(op)
        specific = _server_message(op, exc.code)
        if specific is not None:
            return {"ok": False, "error": specific}
        if op in WRITE_OPS:
            message = {
                "unauthorized": "Check your project, credential ID and token.",
                "forbidden": "This credential cannot make this change.",
                "limit": "A server limit was reached. Check the request size and project quota.",
                "write_frozen": "The project is not accepting writes right now.",
                "busy": "The project is busy. The change was not made.",
            }.get(exc.code, "The server declined the change: " + exc.code)
            return {"ok": False, "error": message}
        message = {
            "unauthorized": "Check your project, credential ID and token.",
            "forbidden": "This credential cannot read this.",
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
        if isinstance(request, dict) and request.get("op") in WRITE_OPS:
            return _unknown(request.get("op"))
        message = "The server did not return a complete, valid response."
    except AttributeError:
        message = "This Python build lacks the required TLS features."
    return {"ok": False, "error": message}


if __name__ == "__main__":
    # One request per process. A valid request fits well inside this cap even when a
    # 256 KiB document escapes to its largest JSON form; anything larger is truncated
    # and rejected as malformed rather than read without bound.
    print(json.dumps(handle(sys.stdin.buffer.read(2 * 1024 * 1024 + 1))))

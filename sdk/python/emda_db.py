"""Client for the version 1 EMDA-DB service protocol over hybrid TLS."""

import hashlib
import ipaddress
import json
import math
import re
import socket
import ssl
import struct
import time

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 256 * 1024
_GROUP = "X25519MLKEM768"
_CIPHER = "TLS_AES_256_GCM_SHA384"
_ERROR_CODE = re.compile(r"[a-z_]{1,48}")
_KV_LAYOUT = re.compile(r"[a-z0-9-]{1,48}")


class ConnectError(Exception):
    """No application request was transmitted."""


class ResponseUnknownError(Exception):
    """The connection failed after request transmission began."""


class ServerError(Exception):
    """A verified error response from EMDA-DB."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("EMDA-DB deadline expired")
    return remaining


def _read_exact(stream, length, deadline):
    body = bytearray(length)
    remaining = memoryview(body)
    while remaining:
        stream.settimeout(_remaining(deadline))
        received = stream.recv_into(remaining)
        if received == 0:
            raise EOFError("EMDA-DB response was truncated")
        remaining = remaining[received:]
    return body


def _decode_response(stream, deadline):
    (length,) = struct.unpack("!I", _read_exact(stream, 4, deadline))
    if not 0 < length <= MAX_FRAME_BYTES:
        raise ValueError("Invalid EMDA-DB response size")
    envelope = json.loads(_read_exact(stream, length, deadline).decode("utf-8"))
    if isinstance(envelope, dict):
        if envelope.get("ok") is True and "result" in envelope:
            return envelope["result"]
        error = envelope.get("error")
        if envelope.get("ok") is False and isinstance(error, str) and _ERROR_CODE.fullmatch(error):
            raise ServerError(error)
    raise ValueError("Invalid EMDA-DB response envelope")


def _validate_sql_value(value):
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int) and -(1 << 63) <= value < (1 << 63):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    raise ValueError("Invalid SQL parameter, expected a scalar with a supported numeric range")


class Client:
    """Reusable configuration for one authenticated TLS exchange per operation."""

    def __init__(self, *, host, port, server_name, project, credential, token, ca_file, timeout=3):
        self._ip = ipaddress.ip_address(host)
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("Invalid EMDA-DB port")
        if not all(isinstance(value, str) and value for value in (server_name, project, credential)):
            raise ValueError("Server name, project and credential are required")
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", token):
            raise ValueError("Invalid EMDA-DB token")
        if not 0 < timeout <= 60:
            raise ValueError("Invalid EMDA-DB timeout")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
        context.load_verify_locations(cafile=ca_file)
        context.set_groups(_GROUP)
        context.set_ciphersuites(_CIPHER)
        self._tls = context
        self._port = port
        self._server_name = server_name
        self._project = project
        self._credential = credential
        self._token = token
        self._timeout = timeout

    def request(self, operation, *, kv_layout=None):
        """Execute an operation and return its decoded result. Never retries."""
        envelope = {
            "version": PROTOCOL_VERSION,
            "project": self._project,
            "credential": self._credential,
            "token": self._token,
            "operation": operation,
        }
        if kv_layout is not None:
            if not isinstance(kv_layout, str) or not _KV_LAYOUT.fullmatch(kv_layout):
                raise ValueError("Invalid KV shard layout")
            envelope["kv_layout"] = kv_layout
        body = json.dumps(envelope, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
        if len(body) > MAX_FRAME_BYTES:
            raise ValueError("EMDA-DB request exceeds the frame limit")
        frame = struct.pack("!I", len(body)) + body
        family = socket.AF_INET if self._ip.version == 4 else socket.AF_INET6
        deadline = time.monotonic() + self._timeout
        try:
            with socket.socket(family, socket.SOCK_STREAM) as tcp:
                tcp.settimeout(_remaining(deadline))
                tcp.connect((str(self._ip), self._port))
                tcp.settimeout(_remaining(deadline))
                with self._tls.wrap_socket(tcp, server_hostname=self._server_name) as stream:
                    if (stream.group() or "").upper() != _GROUP or stream.cipher()[0] != _CIPHER:
                        raise ConnectError("Unexpected EMDA-DB TLS parameters")
                    try:
                        stream.settimeout(_remaining(deadline))
                    except TimeoutError as error:
                        raise ConnectError("EMDA-DB deadline expired before transmission") from error
                    try:
                        stream.sendall(frame)
                        return _decode_response(stream, deadline)
                    except (EOFError, OSError, ValueError, RecursionError) as error:
                        raise ResponseUnknownError("EMDA-DB response unknown") from error
        except OSError as error:
            raise ConnectError("EMDA-DB connection failed") from error

    def project_status(self):
        return self.request({"op": "project_status"})

    def kv_get(self, key, *, kv_layout=None):
        result = self.request({"op": "kv_get", "key": key}, kv_layout=kv_layout)
        if result is None:
            return result
        if not isinstance(result, str) or not re.fullmatch(r"(?:[0-9a-f]{2})*", result):
            raise ResponseUnknownError("Invalid EMDA-DB KV response")
        return bytes.fromhex(result)

    def kv_put(self, key, value, *, kv_layout=None):
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError("KV value must be bytes")
        if len(value) > MAX_FRAME_BYTES // 2:
            raise ValueError("KV value exceeds the frame limit")
        return self.request({"op": "kv_put", "key": key, "value_hex": value.hex()}, kv_layout=kv_layout)

    def kv_delete(self, key, *, kv_layout=None):
        return self.request({"op": "kv_delete", "key": key}, kv_layout=kv_layout)

    def document_create(self, collection, schema):
        return self.request({"op": "document_create", "collection": collection, "schema": schema})

    def document_get(self, collection, id):
        return self.request({"op": "document_get", "collection": collection, "id": id})

    def document_insert(self, collection, id, document):
        return self.request({"op": "document_insert", "collection": collection, "id": id,
                             "document": document})

    def document_replace(self, collection, id, document):
        return self.request({"op": "document_replace", "collection": collection, "id": id,
                             "document": document})

    def document_delete(self, collection, id):
        return self.request({"op": "document_delete", "collection": collection, "id": id})

    def sql(self, statement, params=()):
        if not isinstance(params, (tuple, list)) or len(params) > 256:
            raise ValueError("Invalid SQL parameter list")
        for value in params:
            _validate_sql_value(value)
        return self.request({"op": "sql", "statement": statement, "params": params})


class ShardedKv:
    """Routes each KV operation to one client in immutable shard-index order."""

    def __init__(self, layout, shards):
        if not isinstance(layout, str) or not _KV_LAYOUT.fullmatch(layout):
            raise ValueError("Invalid KV shard layout")
        if (not isinstance(shards, (tuple, list)) or not 2 <= len(shards) <= 256
                or any(not isinstance(shard, Client) for shard in shards)):
            raise ValueError("Expected 2 to 256 clients in shard-index order")
        self._layout = layout
        self._shards = tuple(shards)

    def _route(self, key):
        if not isinstance(key, str):
            raise TypeError("KV key must be a string")
        encoded = key.encode("utf-8")
        if not 1 <= len(encoded) <= 1023:
            raise ValueError("Invalid KV key length")
        index = int.from_bytes(hashlib.sha256(encoded).digest()[:8], "big") % len(self._shards)
        return self._shards[index]

    def kv_get(self, key):
        return self._route(key).kv_get(key, kv_layout=self._layout)

    def kv_put(self, key, value):
        return self._route(key).kv_put(key, value, kv_layout=self._layout)

    def kv_delete(self, key):
        return self._route(key).kv_delete(key, kv_layout=self._layout)

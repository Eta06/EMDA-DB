"""Client for the version 1 EMDA-DB service protocol over hybrid TLS."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
import binascii
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import struct
import threading
import time

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 256 * 1024
_GROUP = "X25519MLKEM768"
_CIPHER = "TLS_AES_256_GCM_SHA384"
_SESSION_ALPN = "emda-session-v1"
_MAX_SESSION_REQUESTS = 8192
_STRING_RESULT_PREFIX = b'{"ok":true,"result":"'
_MAX_KV_KEY_BYTES = 1023
_MAX_KV_KEYS_LIMIT = 128
_ERROR_CODE = re.compile(r"[a-z_]{1,48}")
_KV_LAYOUT = re.compile(r"[a-z0-9-]{1,48}")
# Reuse only codec configuration. The envelope and credentials stay per call.
_REQUEST_ENCODER = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))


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
    offset = 0
    while offset < length:
        stream.settimeout(_remaining(deadline))
        # Only fragmented reads need a view into the unfilled suffix.
        received = stream.recv_into(body if not offset else memoryview(body)[offset:])
        if received == 0:
            raise EOFError("EMDA-DB response was truncated")
        offset += received
    return body


def _canonical_batch(body, count):
    # Only accept the server's exact compact array. Any other spelling goes
    # through JSON, including escaped hex, whitespace and reordered fields.
    prefix = b'{"ok":true,"result":['
    if not 1 <= count <= 64 or not body.startswith(prefix) or not body.endswith(b']}'):
        return None
    start = len(prefix)
    view = memoryview(body)
    values = []
    for i in range(count):
        end = body.find(b',', start) if i + 1 < count else len(body) - 2
        if end - start == 4 and body.startswith(b'null', start):
            values.append(None)
        elif end - start >= 2 and body[start] == body[end - 1] == ord('"'):
            try:
                value = binascii.unhexlify(view[start + 1:end - 1])
            except binascii.Error:
                return None
            # unhexlify consumes exactly two digits per byte, but also
            # accepts uppercase. Compare the entire field without slicing.
            if not body.startswith(binascii.hexlify(value), start + 1):
                return None
            values.append(value)
        else:
            return None
        start = end + 1
    return values


def _decode_response(stream, deadline, batch=None):
    (length,) = struct.unpack("!I", _read_exact(stream, 4, deadline))
    if not 0 < length <= MAX_FRAME_BYTES:
        raise ValueError("Invalid EMDA-DB response size")
    body = _read_exact(stream, length, deadline)
    if batch is not None:
        if length >= 32768:
            values = _canonical_batch(body, len(batch["keys"]))
            if values is not None:
                return _check_batch_size(values)
        return _kv_batch_result(batch, _decode_envelope(body))
    return _decode_envelope(body)


def _decode_envelope(body):
    # Match only the complete canonical write ACK or missing-key reply.
    if body == b'{"ok":true,"result":null}':
        return None
    # bytearray.isalnum permits only ASCII letters and digits, excluding
    # escapes, quotes and controls. kv_get still checks canonical hex.
    if body.startswith(_STRING_RESULT_PREFIX) and body.endswith(b'"}'):
        value = body[len(_STRING_RESULT_PREFIX):-2]
        if value.isalnum():
            return value.decode("ascii")
    envelope = json.loads(body.decode("utf-8"))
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


def _tls_context(ca_file, session=False, *, check_server_crl=False, check_server_crl_chain=False):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.load_verify_locations(cafile=ca_file)
    if check_server_crl_chain:
        context.verify_flags |= ssl.VERIFY_CRL_CHECK_CHAIN
    elif check_server_crl:
        context.verify_flags |= ssl.VERIFY_CRL_CHECK_LEAF
    context.set_groups(_GROUP)
    context.set_ciphersuites(_CIPHER)
    if session:
        context.set_alpn_protocols([_SESSION_ALPN])
    return context


def _prepare_exchange(stream, deadline):
    try:
        stream.settimeout(_remaining(deadline))
    except TimeoutError as error:
        raise ConnectError("EMDA-DB deadline expired before transmission") from error


def _exchange(stream, frame, deadline, batch=None):
    try:
        stream.sendall(frame)
        return _decode_response(stream, deadline, batch)
    except (EOFError, OSError, ValueError, RecursionError) as error:
        raise ResponseUnknownError("EMDA-DB response unknown") from error


def _write_result(operation, result):
    valid = isinstance(result, bool) if operation["op"] == "document_delete" else result is None
    if not valid:
        raise ResponseUnknownError("Invalid EMDA-DB write response")
    return result


def _decode_kv_value(result):
    if result is None:
        return result
    # fromhex accepts whitespace and uppercase. Require a canonical
    # round trip without retaining a regex match stack per byte.
    if isinstance(result, str):
        try:
            value = bytes.fromhex(result)
        except ValueError:
            pass
        else:
            if value.hex() == result:
                return value
    raise ResponseUnknownError("Invalid EMDA-DB KV response")

def _kv_batch_result(operation, result):
    if not isinstance(result, list) or len(result) != len(operation["keys"]):
        raise ResponseUnknownError("Invalid EMDA-DB KV batch response")
    return _check_batch_size([_decode_kv_value(value) for value in result])


def _check_batch_size(values):
    if sum(len(v) for v in values if v is not None) > 127 * 1024:
        raise ResponseUnknownError("Oversized EMDA-DB KV batch response")
    return values


class _LargePut(dict):
    """Private PUT with an immutable byte payload for direct hex encoding."""


def _frame_body(body):
    if len(body) > MAX_FRAME_BYTES:
        raise ValueError("EMDA-DB request exceeds the frame limit")
    return struct.pack("!I", len(body)) + body


def _put_frame(envelope, fields, raw):
    # Only generated hex or checked ASCII alphanumerics bypass JSON escaping.
    envelope["operation"] = fields
    try:
        prefix = _REQUEST_ENCODER.encode(envelope)[:-2].encode("utf-8")
    except UnicodeEncodeError:
        # Preserve the full source document on the encoding error.
        fields["value_hex"] = raw.decode("ascii")
        body = _REQUEST_ENCODER.encode(envelope).encode("utf-8")
        return _frame_body(body)
    middle, suffix = b',"value_hex":"', b'"}}'
    size = len(prefix) + len(middle) + len(raw) + len(suffix)
    if size > MAX_FRAME_BYTES:
        raise ValueError("EMDA-DB request exceeds the frame limit")
    return b"".join((struct.pack("!I", size), prefix, middle, raw, suffix))


class _OperationMethods:
    def _checked_request(self, operation, kv_layout, validate):
        return validate(operation, self.request(operation, kv_layout=kv_layout))

    def _write(self, operation, *, kv_layout=None):
        return self._checked_request(operation, kv_layout, _write_result)

    def project_status(self):
        return self.request({"op": "project_status"})

    def project_wake(self):
        """Open project storage and refresh the idle timer (project admin)."""
        return self.request({"op": "project_wake"})

    def project_usage(self):
        return self.request({"op": "project_usage"})

    def kv_keys(self, prefix="", after=None, limit=64):
        """List live KV keys with prefix in unsigned UTF-8 byte order.

        Pages are not backed by a cross-page snapshot: keys added, updated, or
        deleted between pages may appear or disappear on subsequent pages.
        Never retries.
        """
        operation, prefix_bytes, after_bytes, validated_limit = _validate_kv_keys_query(
            prefix, after, limit
        )
        result = self.request(operation)
        try:
            return _validate_kv_keys_result(result, prefix_bytes, after_bytes, validated_limit)
        except ResponseUnknownError:
            if isinstance(self, Session):
                self.close()
            raise

    def kv_get(self, key, *, kv_layout=None):
        return self._checked_request({"op": "kv_get", "key": key}, kv_layout, lambda _, v: _decode_kv_value(v))

    def kv_get_many(self, keys):
        """Read 1–64 keys in order, returning bytes or None for each key."""
        if not isinstance(keys, (list, tuple)):
            raise TypeError("KV keys must be a list or tuple")
        # Bound the snapshot before checking its size, even for subclasses
        # whose iterator and reported length disagree.
        if type(keys) is list:
            keys = keys[:65]
        elif type(keys) is tuple:
            keys = list(keys[:65])
        else:
            keys = list(islice(keys, 65))
        if not 1 <= len(keys) <= 64:
            raise ValueError("Expected 1–64 KV keys")
        for key in keys:
            # ASCII length already counts UTF-8 bytes.
            if not isinstance(key, str):
                raise TypeError("KV key must be a string")
            try:
                size = len(key) if type(key) is str and key.isascii() else len(key.encode("utf-8"))
            except UnicodeEncodeError as error:
                raise ValueError("KV key must be valid UTF-8") from error
            if not 1 <= size <= _MAX_KV_KEY_BYTES:
                raise ValueError("Invalid KV key length")
        return self._checked_request({"op": "kv_get_many", "keys": keys}, None, _kv_batch_result)

    def kv_put(self, key, value, *, kv_layout=None):
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError("KV value must be bytes")
        if len(value) > MAX_FRAME_BYTES // 2:
            raise ValueError("KV value exceeds the frame limit")
        if (kv_layout is None and type(value) is bytes and len(value) >= 512
                and type(key) is str and type(self) in (Client, Session)):
            return self._write(_LargePut(op="kv_put", key=key, value=value))
        return self._write({"op": "kv_put", "key": key, "value_hex": value.hex()}, kv_layout=kv_layout)

    def kv_put_many(self, entries):
        """Write 1–64 unique KV entries in order. Never retries."""
        return self._write(_kv_put_many_operation(entries))

    def kv_compare_put(self, key, expected, value):
        """Store only if bytes match, or only if absent when expected is None."""
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError("KV value must be bytes")
        if len(value) > MAX_FRAME_BYTES // 2:
            raise ValueError("KV value exceeds the frame limit")
        self._compare(key, expected, value)

    def kv_compare_delete(self, key, expected):
        """Remove only if the key exists and its bytes match."""
        self._compare(key, expected, None)

    def _compare(self, key, expected, value):
        if expected is None and value is not None:
            digest = "missing"
        elif isinstance(expected, (bytes, bytearray)):
            digest = hashlib.sha256(expected).hexdigest()
        else:
            raise TypeError("Expected KV value must be bytes")
        operation = {"key": key, "expected_sha256": digest, "op": "kv_compare_delete"}
        if value is not None:
            operation.update(op="kv_compare_put", value_hex=value.hex())
        self._write(operation)

    def kv_delete(self, key, *, kv_layout=None):
        return self._write({"op": "kv_delete", "key": key}, kv_layout=kv_layout)

    def document_create(self, collection, schema):
        return self._write({"op": "document_create", "collection": collection, "schema": schema})

    def document_get(self, collection, id):
        return self.request({"op": "document_get", "collection": collection, "id": id})

    def document_insert(self, collection, id, document):
        return self._write({"op": "document_insert", "collection": collection, "id": id,
                            "document": document})

    def document_replace(self, collection, id, document):
        return self._write({"op": "document_replace", "collection": collection, "id": id,
                            "document": document})

    def document_delete(self, collection, id):
        return self._write({"op": "document_delete", "collection": collection, "id": id})

    def sql(self, statement, params=()):
        return self.request(_sql_operation("sql", statement, params))

    def sql_read(self, statement, params=()):
        """Execute a server-enforced read-only SQL statement."""
        return self.request(_sql_operation("sql_read", statement, params))



class Client(_OperationMethods):
    """Reusable configuration for one authenticated TLS exchange per operation."""

    def __init__(self, *, host, port, server_name, project, credential, token, ca_file, timeout=3,
                 check_server_crl=False, check_server_crl_chain=False):
        self._ip = ipaddress.ip_address(host)
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("Invalid EMDA-DB port")
        if not all(isinstance(value, str) and value for value in (server_name, project, credential)):
            raise ValueError("Server name, project and credential are required")
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", token):
            raise ValueError("Invalid EMDA-DB token")
        if not 0 < timeout <= 60:
            raise ValueError("Invalid EMDA-DB timeout")
        if not isinstance(check_server_crl, bool):
            raise TypeError("check_server_crl must be a boolean")
        if not isinstance(check_server_crl_chain, bool):
            raise TypeError("check_server_crl_chain must be a boolean")
        self._crl_options = dict(check_server_crl=check_server_crl,
                                 check_server_crl_chain=check_server_crl_chain)
        self._ca_file = os.path.abspath(ca_file)
        self._tls = _tls_context(self._ca_file, **self._crl_options)
        self._port = port
        self._server_name = server_name
        self._project = project
        self._credential = credential
        self._token = token
        self._timeout = timeout

    def request(self, operation, *, kv_layout=None):
        """Execute an operation and return its decoded result. Never retries."""
        return self._request_until(operation, kv_layout, time.monotonic() + self._timeout)

    def open_session(self):
        """Open a sequential session without sending or retrying any operation."""
        deadline = time.monotonic() + self._timeout
        try:
            context = _tls_context(self._ca_file, session=True, **self._crl_options)
        except OSError as error:
            raise ConnectError("Could not configure EMDA-DB session TLS") from error
        return Session(self, self._connect(context, deadline, session=True))

    def _request_until(self, operation, kv_layout, deadline):
        deadline = min(deadline, time.monotonic() + self._timeout)
        frame = self._encode_request(operation, kv_layout)
        with self._connect(self._tls, deadline) as stream:
            _prepare_exchange(stream, deadline)
            return _exchange(stream, frame, deadline)

    def _encode_request(self, operation, kv_layout):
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
        elif type(operation) is _LargePut:
            fields = {"op": "kv_put", "key": operation["key"]}
            return _put_frame(envelope, fields, binascii.hexlify(operation["value"]))
        elif type(operation) is _LargePutMany:
            # Raw request dictionaries always take the regular JSON path.
            envelope["operation"] = {"op": "kv_put_many", "entries": []}
            try:
                # Keep the opening bracket, dropping the closing ]}}.
                prefix = _REQUEST_ENCODER.encode(envelope)[:-3].encode("utf-8")
            except UnicodeEncodeError:
                # Preserve the full document on a credential encoding error.
                envelope["operation"] = _put_many_json(operation["entries"])
            else:
                return operation.frame(prefix)
        elif (type(operation) is dict and len(operation) == 3
              and type(value := operation.get("value_hex")) is str and len(value) >= 1024):
            # A large unsharded PUT ends in value_hex. Serialize the key and
            # credentials normally, then append the payload outside the JSON
            # encoder. Raw request() calls can supply arbitrary strings, so
            # only splice immutable ASCII alphanumerics (no JSON escapes).
            fields = operation.copy()
            last, payload = fields.popitem()
            if (type(last) is str and last == "value_hex" and payload is value
                    and type(fields.get("op")) is str and fields["op"] == "kv_put"
                    and value.isascii() and (raw := value.encode("ascii")).isalnum()):
                return _put_frame(envelope, fields, raw)
        body = _REQUEST_ENCODER.encode(envelope).encode("utf-8")
        return _frame_body(body)

    def _connect(self, context, deadline, session=False):
        family = socket.AF_INET if self._ip.version == 4 else socket.AF_INET6
        try:
            with socket.socket(family, socket.SOCK_STREAM) as tcp:
                tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                tcp.settimeout(_remaining(deadline))
                tcp.connect((str(self._ip), self._port))
                tcp.settimeout(_remaining(deadline))
                stream = context.wrap_socket(tcp, server_hostname=self._server_name)
        except OSError as error:
            raise ConnectError("EMDA-DB connection failed") from error
        try:
            if (stream.group() or "").upper() != _GROUP or stream.cipher()[0] != _CIPHER:
                raise ConnectError("Unexpected EMDA-DB TLS parameters")
            if session and stream.selected_alpn_protocol() != _SESSION_ALPN:
                raise ConnectError("Server did not negotiate an EMDA-DB session")
        except BaseException:
            stream.close()
            raise
        return stream


class Session(_OperationMethods):
    """A bounded TLS connection opened by Client.open_session()."""

    def __init__(self, client, stream):
        self._client = client
        self._stream = stream
        self._remaining_requests = _MAX_SESSION_REQUESTS
        self._lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        """Close the session and release its connection."""
        with self._lock:
            self._close_stream()

    def _close_stream(self):
        if self._stream is not None:
            stream, self._stream = self._stream, None
            stream.close()

    def request(self, operation, *, kv_layout=None):
        """Execute a request on this session. Never reconnects or retries."""
        return self._checked_request(operation, kv_layout, None)

    def _checked_request(self, operation, kv_layout, validate):
        with self._lock:
            if self._stream is None:
                raise ConnectError("EMDA-DB session closed")
            deadline = time.monotonic() + self._client._timeout
            frame = self._client._encode_request(operation, kv_layout)
            _prepare_exchange(self._stream, deadline)
            self._remaining_requests -= 1
            try:
                if validate is _kv_batch_result:
                    return _exchange(self._stream, frame, deadline, operation)
                result = _exchange(self._stream, frame, deadline)
                # Retire a malformed session before another caller can acquire the lock.
                return validate(operation, result) if validate else result
            except ServerError as error:
                # The peer may have rejected the frame before dispatch and closed TLS.
                if error.code in ("invalid_request", "unsupported_version"):
                    self._close_stream()
                raise
            except BaseException:
                self._close_stream()
                raise
            finally:
                if self._remaining_requests == 0:
                    self._close_stream()


def _encode_kv_utf8(value, *, allow_empty, label):
    if not isinstance(value, str):
        raise TypeError(f"{label} must be a string")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError(f"{label} must be valid UTF-8") from error
    minimum = 0 if allow_empty else 1
    if not minimum <= len(encoded) <= _MAX_KV_KEY_BYTES:
        raise ValueError(f"Invalid {label} length")
    return encoded


def _put_many_json(rows):
    return {"op": "kv_put_many", "entries": [
        {"key": key, "value_hex": bytes.hex(value)} for key, value in rows
    ]}


class _LargePutMany(dict):
    """Internal batch with validated keys and immutable byte snapshots."""

    def frame(self, prefix):
        # Only hex produced here bypasses JSON escaping. Keep large ASCII
        # values out of Unicode buffers even for non-BMP keys.
        parts = [b"", prefix]
        start = b'{"key":'
        for key, value in self["entries"]:
            # Larger hex buffers showed unstable Linux allocation costs.
            # For subclasses also avoid invoking a custom buffer exporter.
            if type(value) is bytes and len(value) <= 64 * 1024:
                payload = binascii.hexlify(value)
            else:
                payload = bytes.hex(value).encode("ascii")
            parts.extend((start, json.encoder.encode_basestring(key).encode("utf-8"),
                          b',"value_hex":"', payload))
            start = b'"},{"key":'
        parts.append(b'"}]}}')
        size = sum(map(len, parts))
        if size > MAX_FRAME_BYTES:
            raise ValueError("EMDA-DB request exceeds the frame limit")
        parts[0] = struct.pack("!I", size)
        return b"".join(parts)


def _kv_put_many_operation(entries):
    if not isinstance(entries, (list, tuple)):
        raise TypeError("KV entries must be a list or tuple")
    # Bound the snapshot before checking its size, even for subclasses
    # whose iterator and reported length disagree.
    if type(entries) is list:
        entries = entries[:65]
    elif type(entries) is tuple:
        entries = list(entries[:65])
    else:
        entries = list(islice(entries, 65))
    if not 1 <= len(entries) <= 64:
        raise ValueError("Expected 1–64 KV entries")
    seen = set()
    wire_entries = []
    large = False
    total_value_bytes = 0
    for entry in entries:
        if not isinstance(entry, (list, tuple)):
            raise TypeError("Each KV entry must be a [key, value] pair")
        if type(entry) is tuple or type(entry) is list:
            if len(entry) != 2:
                raise ValueError("Each KV entry must contain a key and value")
            key, value = entry
        else:
            pair = list(islice(entry, 3))
            if len(pair) != 2:
                raise ValueError("Each KV entry must contain a key and value")
            key, value = pair
        if not isinstance(key, str):
            raise TypeError("KV key must be a string")
        if type(key) is not str:
            key = str.__str__(key)
        key_bytes = _encode_kv_utf8(key, allow_empty=False, label="KV key")
        if key_bytes in seen:
            raise ValueError("Duplicate KV key")
        seen.add(key_bytes)
        if isinstance(value, bytes):
            size = bytes.__len__(value)
        elif isinstance(value, bytearray):
            size = bytearray.__len__(value)
        else:
            raise TypeError("KV value must be bytes")
        total_value_bytes += size
        if total_value_bytes > MAX_FRAME_BYTES // 2:
            raise ValueError("EMDA-DB request exceeds the frame limit")
        if not large and size >= 512:
            # Convert only the preceding small entries, at most 63 * 511
            # bytes. All-small requests keep their single-pass JSON path.
            wire_entries = [(e["key"], bytes.fromhex(e["value_hex"])) for e in wire_entries]
            large = True
        if large:
            if isinstance(value, bytearray):
                value = bytes(value) if type(value) is bytearray else bytes(bytearray.copy(value))
            wire_entries.append((key, value))
        else:
            value_hex = bytes.hex(value) if isinstance(value, bytes) else bytearray.hex(value)
            wire_entries.append({"key": key, "value_hex": value_hex})
    if large:
        return _LargePutMany(op="kv_put_many", entries=wire_entries)
    return {"op": "kv_put_many", "entries": wire_entries}


def _validate_kv_keys_query(prefix, after, limit):
    prefix_bytes = _encode_kv_utf8(prefix, allow_empty=True, label="KV prefix")
    after_bytes = None
    if after is not None:
        after_bytes = _encode_kv_utf8(after, allow_empty=False, label="KV after key")
        if not after_bytes.startswith(prefix_bytes):
            raise ValueError("KV after key must start with prefix")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_KV_KEYS_LIMIT:
        raise ValueError("KV keys limit must be an integer between 1 and 128")
    operation = {"op": "kv_keys", "prefix": prefix, "after": after, "limit": limit}
    return operation, prefix_bytes, after_bytes, limit


def _validate_kv_keys_result(result, prefix_bytes, after_bytes, limit):
    if not isinstance(result, dict) or set(result.keys()) != {"keys", "next_after"}:
        raise ResponseUnknownError("Invalid EMDA-DB KV keys response")
    keys = result["keys"]
    next_after = result["next_after"]
    if not isinstance(keys, list) or len(keys) > limit:
        raise ResponseUnknownError("Invalid EMDA-DB KV keys response")
    validated = []
    previous = after_bytes
    for key in keys:
        if not isinstance(key, str):
            raise ResponseUnknownError("Invalid EMDA-DB KV keys response")
        try:
            key_bytes = key.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ResponseUnknownError("Invalid EMDA-DB KV keys response") from error
        if not 1 <= len(key_bytes) <= _MAX_KV_KEY_BYTES or not key_bytes.startswith(prefix_bytes):
            raise ResponseUnknownError("Invalid EMDA-DB KV keys response")
        if previous is not None and key_bytes <= previous:
            raise ResponseUnknownError("Invalid EMDA-DB KV keys response")
        previous = key_bytes
        validated.append(key)
    if next_after is not None:
        if not isinstance(next_after, str) or not validated or next_after != validated[-1]:
            raise ResponseUnknownError("Invalid EMDA-DB KV keys response")
    return {"keys": validated, "next_after": next_after}


def _sql_operation(operation, statement, params):
    if not isinstance(params, (tuple, list)) or len(params) > 256:
        raise ValueError("Invalid SQL parameter list")
    for value in params:
        _validate_sql_value(value)
    return {"op": operation, "statement": statement, "params": params}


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


def document_partition_index(collection, id, count):
    """Return the fixed partition index of a collection and UTF-8 document ID."""
    if type(count) is not int or not 2 <= count <= 256:
        raise ValueError("Invalid document partition count")
    if not isinstance(collection, str) or not isinstance(id, str):
        raise TypeError("Collection and document ID must be strings")
    collection, id = collection.encode("utf-8"), id.encode("utf-8")
    if not 1 <= len(collection) <= 128 or not 1 <= len(id) <= 256:
        raise ValueError("Invalid collection name or document ID length")
    framed = struct.pack("!H", len(collection)) + collection + struct.pack("!H", len(id)) + id
    return int.from_bytes(hashlib.sha256(framed).digest()[:8], "big") % count


class _PartitionReadBudget:
    def __init__(self, timeout, max_response_bytes):
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= 60
                or type(max_response_bytes) is not int or not 2 <= max_response_bytes <= 8 * 1024 * 1024):
            raise ValueError("Invalid partition read limits")
        self.deadline = time.monotonic() + timeout
        self.left = max_response_bytes - 2
        self.first = True

    def request(self, shard, operation):
        return self.admit(shard._request_until(operation, None, self.deadline))

    def admit(self, result):
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self.left -= len(encoded) + (not self.first)
        if self.left < 0:
            raise ValueError("Partition read exceeds the response limit")
        self.first = False
        return result


class PartitionedProject:
    """Route Document points and SQL across provisioned worker projects."""

    def __init__(self, shards):
        if (not isinstance(shards, (tuple, list)) or not 2 <= len(shards) <= 256
                or any(not isinstance(shard, Client) for shard in shards)):
            raise ValueError("Expected 2 to 256 clients in partition order")
        if len({(shard._ip, shard._port, shard._project) for shard in shards}) != len(shards):
            raise ValueError("Project partitions must have distinct worker projects")
        self._shards = tuple(shards)

    def _document(self, collection, id):
        return self._shards[document_partition_index(collection, id, len(self._shards))]

    def document_get(self, collection, id):
        return self._document(collection, id).document_get(collection, id)

    def document_insert(self, collection, id, document):
        return self._document(collection, id).document_insert(collection, id, document)

    def document_replace(self, collection, id, document):
        return self._document(collection, id).document_replace(collection, id, document)

    def document_delete(self, collection, id):
        return self._document(collection, id).document_delete(collection, id)

    def document_get_many(self, collection, ids, *, timeout=10, max_response_bytes=1024 * 1024):
        if not isinstance(ids, (list, tuple)) or len(ids) > 128:
            raise ValueError("Expected at most 128 document IDs")
        clients = [self._document(collection, id) for id in ids]
        budget = _PartitionReadBudget(timeout, max_response_bytes)
        return [budget.request(shard, {"op": "document_get", "collection": collection, "id": id})
                for shard, id in zip(clients, ids)]

    def sql_on(self, partition_key, statement, params=()):
        if not isinstance(partition_key, str):
            raise TypeError("SQL partition key must be a string")
        encoded = partition_key.encode("utf-8")
        if not 1 <= len(encoded) <= 1023:
            raise ValueError("Invalid SQL partition key length")
        index = int.from_bytes(hashlib.sha256(encoded).digest()[:8], "big") % len(self._shards)
        return self._shards[index].sql(statement, params)

    def sql_read_all(self, statement, params=(), *, timeout=10, max_response_bytes=1024 * 1024):
        operation = _sql_operation("sql_read", statement, params)
        budget = _PartitionReadBudget(timeout, max_response_bytes)
        results = []
        # Keep the number of in-flight responses bounded even for large layouts.
        width = min(4, len(self._shards))
        shards = iter(self._shards)
        with ThreadPoolExecutor(max_workers=width) as executor:
            pending = deque(executor.submit(shard._request_until, operation, None, budget.deadline)
                            for shard in islice(shards, width))
            try:
                while pending:
                    result = budget.admit(pending.popleft().result())
                    columns = result.get("columns") if isinstance(result, dict) else None
                    if not isinstance(columns, list) or (results and columns != results[0]["columns"]):
                        raise ResponseUnknownError("Invalid or inconsistent partition query columns")
                    results.append(result)
                    shard = next(shards, None)
                    if shard is not None:
                        pending.append(executor.submit(shard._request_until, operation, None, budget.deadline))
            finally:
                for future in pending:
                    future.cancel()
        return results

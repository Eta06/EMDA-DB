"""Verify power-off of a dedicated physical Harbor gateway through its BMC."""

import argparse
from base64 import b64encode
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import re
import ssl
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID

from ebs_lifecycle import LifecycleError
from fleet_lifecycle import valid_id
from route import read_private


LIMIT = 8192
MAX_SYSTEM_BYTES = 128 * 1024
OFF = "Off"
POWER_STATES = (OFF, "On", "PoweringOff", "PoweringOn", "Paused")


class RedfishUnavailable(LifecycleError):
    """The BMC response was unavailable, so the action outcome is unknown."""


def load_json(value):
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise LifecycleError("Redfish JSON contains repeated fields")
        return fields

    return json.loads(value, object_pairs_hook=unique_fields)


def system_uuid(value):
    if not isinstance(value, str):
        raise LifecycleError("Invalid Redfish system UUID")
    identifier = UUID(value)
    if not identifier.int or str(identifier) != value.lower():
        raise LifecycleError("Invalid Redfish system UUID")
    return identifier


def load_config(path):
    config = load_json(read_private(path, LIMIT))
    if (not isinstance(config, dict) or config.keys() != {"project", "workers"}
            or not valid_id(config["project"]) or not isinstance(config["workers"], dict)
            or not 1 <= len(config["workers"]) <= 16):
        raise LifecycleError("Invalid Redfish fence configuration")
    identities = set()
    for worker, endpoint in config["workers"].items():
        if (not valid_id(worker) or not isinstance(endpoint, dict)
                or endpoint.keys() != {"origin", "system", "uuid", "ca_file", "credentials_file"}
                or not all(isinstance(value, str) for value in endpoint.values())):
            raise LifecycleError("Invalid Redfish worker mapping")
        origin = urlsplit(endpoint["origin"])
        if (origin.scheme != "https" or not origin.hostname
                or not re.fullmatch(r"[a-zA-Z0-9.:-]+", origin.hostname)
                or origin.username is not None or origin.password is not None
                or origin.query or origin.fragment or origin.path not in ("", "/")
                or origin.port == 0):
            raise LifecycleError("Redfish origin must be an HTTPS BMC address")
        if not re.fullmatch(r"/redfish/v1/Systems/[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,95}",
                            endpoint["system"]):
            raise LifecycleError("Invalid Redfish system path")
        identifier = system_uuid(endpoint["uuid"])
        if identifier in identities:
            raise LifecycleError("A physical system may fence only one worker in this configuration")
        identities.add(identifier)
        for field in ("ca_file", "credentials_file"):
            if not Path(endpoint[field]).is_absolute() or "\0" in endpoint[field]:
                raise LifecycleError("Redfish credential paths must be absolute")
    return config


def authorization(path):
    config = load_json(read_private(Path(path), LIMIT))
    if (not isinstance(config, dict) or config.keys() != {"username", "password"}
            or any(not isinstance(value, str) or not re.fullmatch(r"[ -~]{1,512}", value)
                   for value in config.values()) or ":" in config["username"]):
        raise LifecycleError("Invalid Redfish credential file")
    credentials = f'{config["username"]}:{config["password"]}'.encode("ascii")
    return "Basic " + b64encode(credentials).decode("ascii")


class Redfish:
    def __init__(self, endpoint, remaining):
        self.origin = urlsplit(endpoint["origin"])
        self.path = endpoint["system"]
        self.uuid = system_uuid(endpoint["uuid"])
        self.remaining = remaining
        self.context = ssl.create_default_context(cafile=endpoint["ca_file"])
        self.context.hostname_checks_common_name = False
        self.headers = {"Accept": "application/json", "Cache-Control": "no-cache",
                        "Authorization": authorization(endpoint["credentials_file"])}

    def request(self, method, path, expected, body=None):
        headers = self.headers if body is None else {**self.headers, "Content-Type": "application/json"}
        try:
            with closing(HTTPSConnection(self.origin.hostname, self.origin.port or 443,
                                        timeout=min(3, self.remaining()), context=self.context)) as conn:
                conn.request(method, path, body=body, headers=headers)
                with conn.getresponse() as response:
                    if 500 <= response.status < 600:
                        raise RedfishUnavailable("Redfish BMC reported a server error")
                    if response.status not in expected:
                        raise LifecycleError("Redfish BMC rejected the request")
                    if method == "GET":
                        payload = response.read(MAX_SYSTEM_BYTES + 1)
                        if len(payload) > MAX_SYSTEM_BYTES:
                            raise LifecycleError("Redfish system response exceeded its limit")
                        return load_json(payload)
        except ssl.SSLError as error:
            raise LifecycleError("Redfish BMC TLS authentication failed") from error
        except (OSError, HTTPException) as error:
            raise RedfishUnavailable("Redfish BMC could not be reached") from error

    def inspect(self):
        system = self.request("GET", self.path, (200,))
        if (not isinstance(system, dict) or system.get("@odata.id") != self.path
                or system.get("SystemType") != "Physical"
                or system_uuid(system.get("UUID")) != self.uuid):
            raise LifecycleError("Redfish BMC system identity did not match")
        if system.get("PowerRestorePolicy") != "AlwaysOff":
            raise LifecycleError("Redfish system may restart automatically after loss of power")
        if system.get("PowerState") not in POWER_STATES:
            raise LifecycleError("Redfish BMC reported an unrecognized power state")
        return system

    def force_off(self, system):
        actions = system.get("Actions")
        reset = actions.get("#ComputerSystem.Reset") if isinstance(actions, dict) else None
        target = self.path + "/Actions/ComputerSystem.Reset"
        if not isinstance(reset, dict) or reset.get("target") != target:
            raise LifecycleError("Redfish system did not advertise its own reset action")
        allowed = reset.get("ResetType@Redfish.AllowableValues")
        if allowed is not None and (not isinstance(allowed, list) or "ForceOff" not in allowed):
            raise LifecycleError("Redfish system did not advertise ForceOff")
        self.request("POST", target, (200, 202, 204), b'{"ResetType":"ForceOff"}')


def fence(config, request, remaining):
    if (not isinstance(request, dict)
            or request.keys() != {"action", "project", "worker", "epoch", "previous"}
            or request["action"] != "power_off" or request["project"] != config["project"]
            or request["previous"] is not None or not valid_id(request["worker"])
            or request["worker"] not in config["workers"]
            or type(request["epoch"]) is not int or not 0 < request["epoch"] < 1 << 63):
        raise LifecycleError("Invalid Redfish power fence request")
    bmc = Redfish(config["workers"][request["worker"]], remaining)
    state = bmc.inspect()
    consecutive_off = 0
    sent = False
    while True:
        if state is not None:
            power = state["PowerState"]
            consecutive_off = consecutive_off + 1 if power == OFF else 0
            if consecutive_off == 2:
                remaining()
                return {"epoch": request["epoch"], "owner": request["worker"], "active": False}
            if power not in (OFF, "PoweringOff") and not sent:
                sent = True
                try:
                    bmc.force_off(state)
                except RedfishUnavailable:
                    # A BMC can act before its reply is lost. Require readback.
                    pass
        time.sleep(min(0.25, remaining()))
        try:
            state = bmc.inspect()
        except RedfishUnavailable:
            consecutive_off = 0
            state = None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 300:
        parser.error("invalid Redfish fence timeout")
    deadline = time.monotonic() + args.timeout

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise LifecycleError("Redfish fence deadline expired")
        return left

    try:
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise LifecycleError("Redfish fence request exceeded its limit")
        result = fence(load_config(args.config), load_json(raw), remaining)
        print(json.dumps(result), flush=True)
    except (LifecycleError, OSError, ValueError):
        print("Redfish gateway power-off could not be confirmed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

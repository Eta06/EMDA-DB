"""Prometheus samples for Harbor's private status commands."""

import os
from pathlib import Path
import tempfile
import time


def gauges(project, metrics):
    lines = []
    for name, (description, samples) in metrics.items():
        present = [(value, labels) for value, labels in samples if value is not None]
        if present:
            lines.append(f"# HELP {name} {description}")
            lines.append(f"# TYPE {name} gauge")
        for value, labels in present:
            fields = [f'project="{project}"', *(f'{key}="{label}"' for key, label in labels.items())]
            lines.append(f"{name}{{{','.join(fields)}}} {value}")
    return "\n".join(lines)


def collection(project, signal):
    return gauges(project, {
        "emda_harbor_collection_timestamp_seconds": (
            "Unix time when Harbor collected this status snapshot.", [(time.time(), {"signal": signal})]
        ),
    })


def fleet_metrics(project, result):
    if "state" in result:
        return collection(project, "route") + "\n" + gauges(project, {
            "emda_harbor_route_state": ("State of the local Harbor route.", [(1, {"state": result["state"]})]),
            "emda_harbor_route_active_connections": (
                "Connections currently admitted by the Harbor route.", [(result["active"], {})]
            ),
            "emda_harbor_route_controller_term": (
                "Controller term observed by the Harbor route.", [(result["controller_term"], {})]
            ),
        })
    return collection(project, "placement") + "\n" + gauges(project, {
        "emda_harbor_placement_epoch": ("Durable Harbor placement epoch.", [(result["epoch"], {})]),
        "emda_harbor_placement_transfer_pending": (
            "Whether a Harbor placement transfer is pending.", [(int(result["target"] is not None), {})]
        ),
    })


def checkpoint_metrics(project, result):
    age = result["latest_age_ns"]
    return collection(project, "checkpoint") + "\n" + gauges(project, {
        "emda_harbor_recovery_state": (
            "Readiness of the retained recovery point.", [(1, {"state": result["status"]})]
        ),
        "emda_harbor_recovery_point_age_seconds": (
            "Age of the newest retained recovery point.",
            [(age / 1_000_000_000 if age is not None else None, {})],
        ),
        "emda_harbor_recovery_points_retained": (
            "Number of retained recovery points.", [(result["retained"], {})]
        ),
        "emda_harbor_recovery_available_bytes": (
            "Bytes available on the recovery catalog volume.", [(result["available_bytes"], {})]
        ),
        "emda_harbor_replica_confirmed_log_bytes": ("Confirmed follower log boundary in bytes.", [
            (status["confirmed_log_bytes"], {"store": store}) for store, status in result["followers"].items()
        ]),
        "emda_harbor_replica_bytes_behind_target": ("Follower bytes behind the referenced recovery point.", [
            (status["bytes_behind_target"], {"store": store}) for store, status in result["followers"].items()
        ]),
    })


def publish_metrics(path, content):
    temporary = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False)
    try:
        with temporary:
            temporary.write(content + "\n")
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary.name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary.name).unlink(missing_ok=True)

"""Prometheus samples for Harbor's private status commands."""


def gauges(project, metrics):
    lines = []
    for name, samples in metrics.items():
        present = [(value, labels) for value, labels in samples if value is not None]
        if present:
            lines.append(f"# TYPE {name} gauge")
        for value, labels in present:
            fields = [f'project="{project}"', *(f'{key}="{label}"' for key, label in labels.items())]
            lines.append(f"{name}{{{','.join(fields)}}} {value}")
    return "\n".join(lines)


def fleet_metrics(project, result):
    if "state" in result:
        return gauges(project, {
            "emda_harbor_route_state": [(1, {"state": result["state"]})],
            "emda_harbor_route_active_connections": [(result["active"], {})],
            "emda_harbor_route_controller_term": [(result["controller_term"], {})],
        })
    return gauges(project, {
        "emda_harbor_placement_epoch": [(result["epoch"], {})],
        "emda_harbor_placement_transfer_pending": [(int(result["target"] is not None), {})],
    })


def checkpoint_metrics(project, result):
    age = result["latest_age_ns"]
    return gauges(project, {
        "emda_harbor_recovery_state": [(1, {"state": result["status"]})],
        "emda_harbor_recovery_point_age_seconds": [(age / 1_000_000_000 if age is not None else None, {})],
        "emda_harbor_recovery_points_retained": [(result["retained"], {})],
        "emda_harbor_recovery_available_bytes": [(result["available_bytes"], {})],
        "emda_harbor_replica_confirmed_log_bytes": [
            (status["confirmed_log_bytes"], {"store": store}) for store, status in result["followers"].items()
        ],
        "emda_harbor_replica_bytes_behind_target": [
            (status["bytes_behind_target"], {"store": store}) for store, status in result["followers"].items()
        ],
    })

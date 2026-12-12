"""Save one authenticated project_usage result for offline inspection."""
import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk" / "python"))
from emda_db import Client, ConnectError, ResponseUnknownError, ServerError


def export(destination, *, bundle=False, **connection):
    usage = Client(**connection).project_usage()
    if bundle:
        usage = {"projects": [{
            "project": connection["project"],
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "usage": usage,
        }]}
    document = json.dumps(usage, allow_nan=False, indent=2) + "\n"
    fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write(document)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="IPv4 or IPv6 address")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--server-name", required=True, help="TLS certificate name")
    parser.add_argument("--ca-file", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--credential", required=True, help="Project admin credential ID")
    parser.add_argument("--bundle", action="store_true",
                        help="Include project ID and UTC capture time for Harbor comparisons")
    parser.add_argument("destination", help="New JSON file, never overwritten")
    options = vars(parser.parse_args())
    if sys.version_info < (3, 15):
        parser.error("Python 3.15 or later is required")
    try:
        export(**options, token=getpass.getpass("Project admin token: "))
    except FileExistsError:
        parser.error("Destination already exists")
    except ServerError as exc:
        parser.error(f"Server declined project_usage ({exc.code})")
    except (ConnectError, ResponseUnknownError, ValueError, OSError, EOFError):
        parser.error("Check connection settings, credentials and output path")


if __name__ == "__main__":
    main()

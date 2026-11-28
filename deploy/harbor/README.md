# Harbor EC2 worker lifecycle

The operator controller runs `status`, `sleep`, `wake` and `move` for a
project on one encrypted, single-attachment EBS gp3 volume. AWS API state
provides the ownership evidence. Keep a single controller and use a private
local lock directory for every operation. Restrict EBS attachment and EC2
power changes for those resources to the controller's IAM role.

Use dedicated EBS-backed Linux instances and tag each candidate and the
volume with `emda:project=<project>`. Instances and volume share an
Availability Zone. Use `/dev/sdf` as the API attachment name and keep
`DeleteOnTermination` disabled. Resolve the block device by volume identity
inside Linux. Provision the filesystem once, mount it at the configured
project path at boot, and make the database unit require the mount. Configure
the server's dedicated-volume check to fail when the mount is absent. For
LUKS2, give both workers access to the project's unlock mechanism and set
`luks2_volume_uuid` in the service configuration.

Example controller configuration

```json
{
  "project": "library",
  "region": "us-east-1",
  "zone": "us-east-1a",
  "volume": "vol-0123456789abcdef0",
  "workers": ["i-0123456789abcdef0", "i-123456789abcdef01"],
  "max_volume_gib": 5,
  "timeout_seconds": 240
}
```

```sh
mkdir -m 700 ./harbor-locks
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks status
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks sleep
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks wake i-0123456789abcdef0
python3 deploy/harbor/ebs_lifecycle.py ./project.json ./harbor-locks move i-123456789abcdef01
```

Sleep stops the current worker and leaves its disk attached. A move waits
for EC2 to report the old worker stopped, detaches normally, waits until
the EBS volume is available, attaches to the stopped replacement and confirms that
attachment before boot. An inconclusive stop leaves the replacement
powered off. Inspect `status` after an ambiguous provider response and
retry the intended action. Route traffic only after the new worker's
authenticated health probe succeeds. An EC2 `running` result describes
instance power state.

Provider simulation covers authorization of resource identity, exclusive
attachment, rejection of an inconclusive fence and retries after lost
responses. The live EBS drill still needs a disposable project with two
instances. On that fixture, write a unique record, move the project, wait
for TLS readiness, verify the record on the replacement and confirm the
old instance is stopped and detached. Repeat with interrupted controller
calls and a guest that fails to shut down within the deadline. See the private routing entry point below.

[AWS attachment reference](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-attaching-volume.html)
and [AWS detachment reference](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-detaching-volume.html).

## On-demand routing

Run one router per project with Python 3.15 and the repository's Python SDK
available on `PYTHONPATH`. The router holds the same exclusive volume lock
as the lifecycle CLI. It wakes the attached owner on the first connection,
or attaches to the configured preferred worker when the volume is free.
It opens the route after an authenticated hybrid TLS status check confirms
the worker has opened the project on a bounded volume. The client's TLS
connection then passes through unchanged.

Put the Unix socket in a private, controller-owned directory. Connect it
to an ingress that authorizes the project before opening the socket.
The worker still authenticates every database operation. Restrict access
to the controller UID because opening the socket can incur a worker start.
Use a dedicated admin credential for the readiness probe and keep its
token in a private file. Use matching server names on that project's workers.

A route configuration file has mode 0600 and contains these fields.

```json
{
  "preferred_worker": "i-0123456789abcdef0",
  "port": 7443,
  "idle_seconds": 300,
  "ready_timeout_seconds": 30,
  "max_connections": 16,
  "connection_seconds": 30,
  "server_name": "library.internal",
  "ca_file": "/etc/emda/library-ca.pem",
  "probe_token_file": "/etc/emda/library-probe.token",
  "probe_credential": "routing-probe"
}
```

```sh
PYTHONPATH=./sdk/python python3.15 deploy/harbor/route.py \
  ./project.json ./route.json ./private/library.sock ./harbor-locks
```

Set `idle_seconds` to `null` to keep the worker running after its first
wake. The idle timer waits for all admitted connections to finish.
A failed route closes the client connection so normal SDK error and
unknown-outcome handling still applies. A live route uses the current
owner. To move it to another machine, drain the router, run the existing
`move` command, and restart the router with the new owner in service.

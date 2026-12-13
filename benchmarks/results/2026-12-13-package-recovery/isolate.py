"""Run only the remote supervisor in an unprivileged container."""
import os
import sys
os.execvp("docker", ["docker", "run", "--rm", "-i", "--pull=never", "--network=host",
    "--cpus=1", "--memory=256m", "--memory-swap=256m", "--read-only",
    "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
    "-v", os.path.abspath("state")+":/lab", "-w", "/lab",
    "-v", os.path.abspath("../scripts")+":/scripts:ro",
    "-v", os.path.abspath("../package")+":/pkg:ro",
    "python@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d",
    "python", "-B", "/scripts/observer_process_drill.py", *sys.argv[1:]])

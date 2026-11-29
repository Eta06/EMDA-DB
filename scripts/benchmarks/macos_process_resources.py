"""Snapshot CPU and endpoint memory for a disposable macOS process tree."""

import ctypes
import errno
import sys


class ProcessResources:
    def __init__(self):
        if sys.platform != "darwin":
            raise ValueError("process-tree resources currently require macOS")
        self.lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        self.lib.proc_listchildpids.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self.lib.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        timebase = (ctypes.c_uint32 * 2)()
        system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        if system.mach_timebase_info(timebase) != 0:
            raise OSError("cannot get the macOS timebase")
        self.numerator, self.denominator = timebase

    def children(self, pid):
        # The isolated clusters cap their connections at ten.
        pids = (ctypes.c_int * 128)()
        count = self.lib.proc_listchildpids(pid, pids, ctypes.sizeof(pids))
        if not 0 <= count < len(pids):
            raise RuntimeError(f"cannot enumerate benchmark server descendants for PID {pid}")
        return pids[:count]

    def process(self, pid):
        # rusage_info_v1 has a 16-byte UUID followed by 16 uint64_t fields.
        fields = (ctypes.c_uint64 * 18)()
        if self.lib.proc_pid_rusage(pid, 1, fields) != 0:
            error = ctypes.get_errno()
            raise OSError(error, f"cannot sample benchmark process {pid}")
        user, system = fields[2:4]
        resident, footprint, start = fields[8:11]
        child_user, child_system = fields[12:14]
        return (start, child_user, child_system, user, system, resident, footprint)

    def tree(self, root):
        pending = [root]
        result = {}
        while pending:
            pid = pending.pop()
            result[pid] = self.process(pid)
            pending.extend(self.children(pid))
        return result

    def snapshot(self, root):
        for _ in range(8):
            try:
                first = self.tree(root)
                second = self.tree(root)
            except OSError as error:
                if error.errno != errno.ESRCH:
                    raise
                continue
            # Reject transitions that could count a worker both alive and reaped.
            if first.keys() != second.keys():
                continue
            if any(first[pid][:3] != row[:3] for pid, row in second.items()):
                continue
            user = sum(row[1] + row[3] for row in second.values())
            system = sum(row[2] + row[4] for row in second.values())
            return {"user_ns": user * self.numerator // self.denominator,
                    "system_ns": system * self.numerator // self.denominator,
                    "resident_sum_bytes": sum(row[5] for row in second.values()),
                    "physical_footprint_sum_bytes": sum(row[6] for row in second.values()),
                    "live_processes": len(second)}
        raise RuntimeError("benchmark server process tree did not stabilize")

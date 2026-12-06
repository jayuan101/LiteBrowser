"""Run with the root PID of an isolated Lite or Firefox instance (requires psutil)."""
import argparse
import json
import time

import psutil


def sample(root):
    private_bytes = 0
    processes = 0
    for process in [root, *root.children(recursive=True)]:
        try:
            private_bytes += process.memory_info().private
            processes += 1
        except psutil.NoSuchProcess:
            continue
    return {"processes": processes, "private_commit_mib": round(private_bytes / 2**20, 1)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pid", type=int)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    root = psutil.Process(args.pid)
    for index in range(5):
        if index:
            time.sleep(2)
        print(json.dumps({"label": args.label, **sample(root)}), flush=True)

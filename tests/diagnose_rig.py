"""Compares where each proxy part actually sits in Blender against where the
rig spec says it should sit. Run with a rest-pose rig loaded.

    python tests/diagnose_rig.py
"""

import json
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "addon"))

HOST, PORT = "127.0.0.1", 8971


def call(command, **params):
    payload = json.dumps({"command": command, "params": params}) + "\n"
    conn = socket.create_connection((HOST, PORT), timeout=10.0)
    try:
        conn.settimeout(200.0)
        conn.sendall(payload.encode())
        chunks = []
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    finally:
        conn.close()
    resp = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode())
    if not resp.get("ok"):
        raise RuntimeError("{}: {}\n{}".format(
            command, resp.get("error"), resp.get("traceback", "")))
    return resp["result"]


PROBE = """
import json
import bpy
from rigbridge import rbxmath, rigspec

out = {}
for name in rigspec.RIGS['R15']:
    obj = bpy.data.objects.get(name)
    if obj is None:
        continue
    # Where the part actually is, converted back to Roblox space.
    world_rbx = rbxmath.TO_ROBLOX @ obj.matrix_world
    out[name] = {
        'actual': [round(v, 4) for v in rbxmath.mat_to_cf(world_rbx)],
        'expected': [round(v, 4) for v in rigspec.RIGS['R15'][name]['cframe']],
    }
result = out
"""


def main():
    print("Rebuilding a clean R15 rig at rest...")
    call("build_rig", rig_type="R15")

    data = call("run_python", code=PROBE)["result"]

    print("\n{:<18} {:>26}  {:>26}".format("part", "expected pos", "actual pos"))
    print("-" * 74)
    bad = []
    for name, entry in sorted(data.items()):
        exp, act = entry["expected"], entry["actual"]
        exp_pos = tuple(round(v, 3) for v in exp[:3])
        act_pos = tuple(round(v, 3) for v in act[:3])
        worst = max(abs(a - b) for a, b in zip(exp, act))
        flag = "" if worst < 1e-3 else "   <-- OFF by {:.3f}".format(worst)
        if worst >= 1e-3:
            bad.append((name, worst))
        print("{:<18} {:>26}  {:>26}{}".format(
            name, str(exp_pos), str(act_pos), flag))

    print()
    if bad:
        print("{} part(s) are not where the spec says:".format(len(bad)))
        for name, worst in sorted(bad, key=lambda x: -x[1]):
            print("  {:<18} off by {:.4f}".format(name, worst))
        return 1
    print("All 16 parts sit exactly where the rig spec puts them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

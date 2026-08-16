"""End-to-end smoke test against a live Blender with RigBridge running.

    python tests/smoke_test.py            # against 127.0.0.1:8971
    python tests/smoke_test.py --port 8971 --out C:\\path\\for\\preview\\pngs

Talks the socket protocol directly, bypassing MCP, so a failure points at the
addon rather than the bridge. Writes the preview renders to disk so the poses
can be eyeballed.
"""

import argparse
import base64
import json
import os
import socket
import sys

HOST = "127.0.0.1"


class Client:
    def __init__(self, host, port):
        self.host = host
        self.port = port

    def call(self, command, timeout=200.0, **params):
        payload = json.dumps({"command": command, "params": params}) + "\n"
        conn = socket.create_connection((self.host, self.port), timeout=10.0)
        try:
            conn.settimeout(timeout)
            conn.sendall(payload.encode("utf-8"))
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
        raw = b"".join(chunks).split(b"\n", 1)[0]
        response = json.loads(raw.decode("utf-8"))
        if not response.get("ok"):
            raise RuntimeError("{} failed: {}\n{}".format(
                command, response.get("error"), response.get("traceback", "")))
        return response.get("result", {})


PASSED = []
FAILED = []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print("  ok   {}".format(label))
    else:
        FAILED.append(label)
        print("  FAIL {} {}".format(label, detail))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8971)
    ap.add_argument("--out", default=None, help="Directory to write preview PNGs to")
    args = ap.parse_args()

    client = Client(HOST, args.port)

    print("\n1. Connection")
    try:
        ping = client.call("ping")
    except OSError as exc:
        print("  Could not reach Blender on {}:{} ({}).".format(HOST, args.port, exc))
        print("  Open Blender, enable RigBridge, press Start in the sidebar.")
        return 2
    check("ping", ping.get("ok"), ping)
    print("     Blender {}".format(ping.get("blender")))

    print("\n2. Build an R15 rig")
    built = client.call("build_rig", rig_type="R15")
    check("16 parts built", built["parts"] == 16, built)
    check("15 posable joints", len(built["joints"]) == 15, built["joints"])

    print("\n3. Timeline")
    tl = client.call("set_timeline", start=1, end=25, fps=30)
    check("range 1-25 @ 30fps",
          (tl["frame_start"], tl["frame_end"], tl["fps"]) == (1, 25, 30), tl)

    print("\n4. Pose round-trip")
    # Sign convention, worth stating because getting it backwards silently
    # produces a pose with the arm folded across the chest: a POSITIVE Z
    # rotation swings the RIGHT arm out to the character's right (+X), and a
    # negative one swings it across the body. The left arm is the mirror.
    wave = {
        "RightUpperArm": {"rot": [0, 0, 115]},
        "RightLowerArm": {"rot": [0, 0, 35]},
        "Head": {"rot": [0, 12, 0]},
    }
    client.call("set_pose", pose=wave, frame=1)
    read = client.call("get_pose", frame=1)["pose"]
    worst = 0.0
    for joint, entry in wave.items():
        for axis in range(3):
            worst = max(worst, abs(read[joint]["rot"][axis] - entry["rot"][axis]))
    check("pose reads back within 0.01 deg", worst < 0.01,
          "worst error {:.4f} deg".format(worst))

    print("\n5. Untouched joints stay at rest")
    check("LeftUpperArm still at rest",
          read["LeftUpperArm"]["rot"] == [0, 0, 0], read["LeftUpperArm"])

    print("\n5b. Posing left the rig in Pose mode")
    mode = client.call("run_python", code="result = bpy.context.mode")["result"]
    check("mode is POSE", mode == "POSE", mode)

    print("\n6. Mirror")
    client.call("mirror_pose", frame=1, to_frame=13)
    mirrored = client.call("get_pose", frame=13)["pose"]
    check("right arm mirrored onto left",
          abs(mirrored["LeftUpperArm"]["rot"][2] + 115) < 0.01,
          mirrored["LeftUpperArm"])

    print("\n7. Copy + keyframes")
    client.call("copy_pose", from_frame=1, to_frames=[25])
    reported = client.call("list_keyframes")["armatures"]
    rig_entry = next(a for a in reported if a["name"] == "__Rig")
    frames = [k["frame"] for k in rig_entry["keyframes"]]
    check("keys on 1, 13, 25", frames == [1, 13, 25], frames)

    print("\n8. Render previews")
    shots = client.call("render_preview", frames=[1, 13], angle="three_quarter", size=360)
    check("2 images returned", len(shots["shots"]) == 2, len(shots["shots"]))
    png_ok = all(base64.b64decode(s["png_base64"])[:8] == b"\x89PNG\r\n\x1a\n"
                 for s in shots["shots"])
    check("images are real PNGs", png_ok)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        for shot in shots["shots"]:
            path = os.path.join(args.out, "frame{:03d}.png".format(shot["frame"]))
            with open(path, "wb") as fh:
                fh.write(base64.b64decode(shot["png_base64"]))
            print("     wrote {}".format(path))

    print("\n9. Export")
    exported = client.call(
        "export_animation", name="SmokeTest", formats=["luau", "payload", "rbxmx"])
    check("baked 25 keyframes", exported["keyframes"] == 25, exported["keyframes"])
    check("duration 0.8s", abs(exported["duration"] - 0.8) < 0.001, exported["duration"])
    check("luau builds a KeyframeSequence",
          "KeyframeSequence" in exported["luau"] and "RightUpperArm" in exported["luau"])
    check("payload is non-trivial base64", len(exported["payload"]) > 100)
    check("rbxmx is well-formed", _xml_ok(exported["rbxmx"]))

    print("\n10. Escape hatch")
    ran = client.call("run_python", code="result = len(bpy.data.objects)")
    check("run_python returns a value", isinstance(ran.get("result"), int), ran)

    print("\n" + "=" * 58)
    print("{} passed, {} failed".format(len(PASSED), len(FAILED)))
    if FAILED:
        for name in FAILED:
            print("  FAILED: {}".format(name))
        return 1
    print("All smoke tests passed.")
    return 0


def _xml_ok(text):
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(text)
        return root.tag == "roblox" and root.find(".//Item[@class='Keyframe']") is not None
    except Exception as exc:
        print("     xml parse error: {}".format(exc))
        return False


if __name__ == "__main__":
    sys.exit(main())

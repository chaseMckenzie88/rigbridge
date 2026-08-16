"""Exercises the MCP server's stdio protocol without needing Blender.

Spawns rigbridge_mcp.py, drives a real initialize / tools/list / tools/call
handshake over its stdin and stdout, and checks the replies are well-formed
JSON-RPC. The tools/call check runs with Blender absent on purpose: the server
must return a helpful isError result rather than crashing or hanging.

    python tests/test_mcp_protocol.py
"""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "server", "rigbridge_mcp.py")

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
    env = dict(os.environ)
    # Point at a port nothing is listening on so the "Blender is not running"
    # path is what gets tested, even if the real addon happens to be up.
    env["RIGBRIDGE_PORT"] = "8999"

    proc = subprocess.Popen(
        [sys.executable, SERVER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env, bufsize=1,
    )

    def send(obj):
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    def recv():
        line = proc.stdout.readline()
        return json.loads(line) if line.strip() else None

    try:
        print("\n1. initialize")
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05",
                         "capabilities": {},
                         "clientInfo": {"name": "test", "version": "1"}}})
        reply = recv()
        check("returns a result", "result" in reply, reply)
        check("echoes protocol version",
              reply["result"]["protocolVersion"] == "2024-11-05", reply)
        check("advertises tools capability", "tools" in reply["result"]["capabilities"])
        check("id matches", reply["id"] == 1)

        print("\n2. initialized notification is not answered")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        print("\n3. tools/list")
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        reply = recv()
        tools = reply["result"]["tools"]
        check("id matches (notification was ignored)", reply["id"] == 2, reply.get("id"))
        names = {t["name"] for t in tools}
        expected = {
            "blender_status", "build_rig", "rig_info", "set_pose", "get_pose",
            "clear_pose", "copy_pose", "mirror_pose", "set_timeline", "set_frame",
            "list_keyframes", "delete_keyframes", "set_interpolation",
            "render_preview", "export_animation", "build_rig_from_parts",
            "run_python", "save_file", "dump_rig_script",
            "list_rigs", "get_controls", "set_controls",
        }
        check("all {} tools listed".format(len(expected)),
              expected <= names, sorted(expected - names))
        check("every tool has a description and schema",
              all(t.get("description") and t.get("inputSchema") for t in tools))
        check("schemas are objects",
              all(t["inputSchema"].get("type") == "object" for t in tools))

        print("\n4. tools/call with Blender absent")
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "blender_status", "arguments": {}}})
        reply = recv()
        check("returns isError, not a crash", reply["result"].get("isError") is True, reply)
        text = reply["result"]["content"][0]["text"]
        check("error explains how to fix it",
              "RigBridge" in text and "Start" in text, text[:120])

        print("\n5. local tool works without Blender")
        send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
              "params": {"name": "dump_rig_script", "arguments": {}}})
        reply = recv()
        script = reply["result"]["content"][0]["text"]
        check("returns the dump script",
              "Motor6D" in script and "JSONEncode" in script, script[:120])
        check("not flagged as an error", not reply["result"].get("isError"))

        print("\n6. unknown method")
        send({"jsonrpc": "2.0", "id": 5, "method": "no/such/method"})
        reply = recv()
        check("returns JSON-RPC error -32601",
              reply.get("error", {}).get("code") == -32601, reply)

        print("\n7. unknown tool")
        send({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
              "params": {"name": "bogus_tool", "arguments": {}}})
        reply = recv()
        check("reports unknown tool as isError",
              reply["result"].get("isError") is True, reply)

    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    print("\n" + "=" * 58)
    print("{} passed, {} failed".format(len(PASSED), len(FAILED)))
    if FAILED:
        for name in FAILED:
            print("  FAILED: {}".format(name))
        return 1
    print("MCP protocol checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

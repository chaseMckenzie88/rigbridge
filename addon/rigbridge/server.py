"""The socket server that lives inside Blender.

Threading rule: the bpy API is not thread safe and touching it from a socket
thread corrupts Blender's state, usually crashing some frames later. So the
socket thread only ever parks a job on a queue. A bpy.app.timers callback runs
on the main thread, drains that queue, executes the handler and hands the
result back through a per-job reply queue.

Wire format is newline-delimited UTF-8 JSON, one request and one response per
line. JSON escapes newlines inside strings, so a bare '\\n' is an unambiguous
frame boundary even when a request carries a script or a response carries a
base64 PNG.
"""

import json
import queue
import socket
import threading
import traceback

import bpy

from .handlers import HANDLERS

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8971
TICK_INTERVAL = 0.05
MAX_REQUEST_BYTES = 8 * 1024 * 1024

_state = {
    "thread": None,
    "socket": None,
    "running": False,
    "jobs": queue.Queue(),
    "log": [],
    "port": DEFAULT_PORT,
    "requests": 0,
    "clients": 0,
}


def log(message):
    _state["log"].append(message)
    del _state["log"][:-40]
    print("[RigBridge] " + message)
    _redraw_panels()


def _redraw_panels():
    try:
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()
    except Exception:
        pass


def get_state():
    return {
        "running": _state["running"],
        "port": _state["port"],
        "requests": _state["requests"],
        "clients": _state["clients"],
        "log": list(_state["log"]),
    }


# ---------------------------------------------------------------------------
# Main-thread execution
# ---------------------------------------------------------------------------

def _tick():
    """Runs on Blender's main thread; safe to call bpy from here."""
    while True:
        try:
            job = _state["jobs"].get_nowait()
        except queue.Empty:
            break
        command, params, reply = job
        try:
            handler = HANDLERS.get(command)
            if handler is None:
                raise KeyError("Unknown command {!r}. Known: {}".format(
                    command, ", ".join(sorted(HANDLERS))))
            result = handler(**params)
            reply.put({"ok": True, "result": result})
            _state["requests"] += 1
            log("{} ok".format(command))
        except Exception as exc:
            reply.put({
                "ok": False,
                "error": "{}: {}".format(type(exc).__name__, exc),
                "traceback": traceback.format_exc(),
            })
            log("{} FAILED: {}".format(command, exc))
    return TICK_INTERVAL if _state["running"] else None


def _dispatch(command, params, timeout=180.0):
    """Called from a socket thread. Blocks until the main thread answers."""
    if not _state["running"]:
        return {"ok": False, "error": "RigBridge server is stopping."}
    reply = queue.Queue(maxsize=1)
    _state["jobs"].put((command, params, reply))
    try:
        return reply.get(timeout=timeout)
    except queue.Empty:
        return {
            "ok": False,
            "error": (
                "Timed out after {:.0f}s waiting for Blender. It is probably "
                "showing a modal dialog or mid-drag -- click into the viewport "
                "and retry.".format(timeout)
            ),
        }


# ---------------------------------------------------------------------------
# Socket plumbing
# ---------------------------------------------------------------------------

def _serve_client(conn, addr):
    _state["clients"] += 1
    buffer = b""
    try:
        conn.settimeout(1.0)
        while _state["running"]:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buffer += chunk
            if len(buffer) > MAX_REQUEST_BYTES:
                _send(conn, {"ok": False, "error": "Request too large."})
                break
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                _send(conn, _handle_line(line))
    finally:
        _state["clients"] -= 1
        try:
            conn.close()
        except OSError:
            pass


def _handle_line(line):
    try:
        request = json.loads(line.decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "error": "Bad JSON: {}".format(exc)}
    command = request.get("command")
    params = request.get("params") or {}
    if not isinstance(params, dict):
        return {"ok": False, "error": "'params' must be an object."}
    response = _dispatch(command, params, timeout=float(request.get("timeout", 180.0)))
    if "id" in request:
        response["id"] = request["id"]
    return response


def _send(conn, payload):
    try:
        conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
    except OSError:
        pass


def _accept_loop(sock):
    sock.settimeout(1.0)
    while _state["running"]:
        try:
            conn, addr = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(
            target=_serve_client, args=(conn, addr), daemon=True).start()
    try:
        sock.close()
    except OSError:
        pass


def start(host=DEFAULT_HOST, port=DEFAULT_PORT):
    if _state["running"]:
        return False, "Already running on port {}.".format(_state["port"])
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        return False, "Could not bind {}:{} -- {}".format(host, port, exc)
    sock.listen(4)

    _state["socket"] = sock
    _state["running"] = True
    _state["port"] = port
    _state["requests"] = 0
    thread = threading.Thread(target=_accept_loop, args=(sock,), daemon=True)
    _state["thread"] = thread
    thread.start()

    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, persistent=True)

    log("listening on {}:{}".format(host, port))
    return True, "RigBridge listening on {}:{}".format(host, port)


def stop():
    if not _state["running"]:
        return False, "Not running."
    _state["running"] = False
    sock = _state["socket"]
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass
    _state["socket"] = None
    thread = _state["thread"]
    if thread is not None:
        thread.join(timeout=3.0)
    _state["thread"] = None
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    log("stopped")
    return True, "RigBridge stopped."

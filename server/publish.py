"""Publishing a baked animation straight to Roblox via Open Cloud.

This runs in the MCP server process, not inside Blender. Two reasons: addon
handlers execute on Blender's main thread, so an upload plus its polling loop
would freeze the viewport for as long as Roblox takes to answer; and the API key
never enters Blender's process at all.

Dependency-free like the rest of RigBridge -- multipart is assembled by hand
because urllib has no encoder for it.

The one asymmetry worth knowing up front: Roblox lets you CREATE an animation
asset but never UPDATE one. Every publish of the same animation mints a fresh
assetId and the old one keeps existing. That is why this module keeps a manifest
rather than just returning an id and forgetting it -- otherwise there is no way
to answer "which id is the current Dash_Left?" three revisions later.
"""

import json
import os
import time
import urllib.error
import urllib.request
import uuid

ASSETS_URL = "https://apis.roblox.com/assets/v1/assets"
OPERATIONS_URL = "https://apis.roblox.com/assets/v1/operations/{}"

# Roblox accepts both .rbxm and .rbxmx under the one model content type.
RBXMX_CONTENT_TYPE = "model/x-rbxm"

CONFIG_PATH = os.path.join(
    os.path.expanduser("~"), ".rigbridge", "publish.json")
KEY_ENV = "ROBLOX_OPEN_CLOUD_KEY"

# Deliberately generous: uploads are queued server-side and a cold one can take
# a while, but hanging forever is worse than reporting that it is still pending
# (the operation id is returned either way, so it can be re-checked).
POLL_TIMEOUT = 90.0
POLL_FIRST_DELAY = 0.6
POLL_MAX_DELAY = 4.0


class PublishError(Exception):
    """Anything that stops a publish, phrased for the person reading it."""


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CONFIG_HELP = (
    "Create {path} containing:\n"
    '  {{\n'
    '    "apiKey": "<your Open Cloud key>",\n'
    '    "userId": 123456789\n'
    '  }}\n'
    "Use \"groupId\" instead of \"userId\" if the game is group-owned.\n"
    "\n"
    "The key comes from create.roblox.com -> Settings -> Open Cloud API Keys.\n"
    "It needs the 'asset:write' permission, and the key's owner must match the\n"
    "userId/groupId above. Keep the file outside any repo -- it is an account\n"
    "credential. The {env} environment variable overrides the key if set."
).format(path=CONFIG_PATH, env=KEY_ENV)


def load_config(path=None):
    """API key + asset owner, from disk with an env override for the key.

    The key is read here and passed straight to urllib; it is never logged,
    echoed into results, or written to the manifest.
    """
    path = path or CONFIG_PATH
    config = {}
    if os.path.exists(path):
        try:
            # utf-8-sig, not utf-8: Windows PowerShell's Out-File writes a BOM,
            # which json.load rejects outright. Reading it this way accepts the
            # file whether or not one is there.
            with open(path, "r", encoding="utf-8-sig") as fh:
                config = json.load(fh)
        except ValueError as exc:
            raise PublishError(
                "{} is not valid JSON: {}".format(path, exc))
        if not isinstance(config, dict):
            raise PublishError("{} should contain a JSON object.".format(path))

    api_key = os.environ.get(KEY_ENV) or config.get("apiKey")
    user_id = config.get("userId")
    group_id = config.get("groupId")

    if not api_key:
        raise PublishError("No Open Cloud API key.\n\n" + CONFIG_HELP)
    if not user_id and not group_id:
        raise PublishError(
            "No asset owner configured -- Roblox needs to know whose account "
            "the animation is created under.\n\n" + CONFIG_HELP)
    if user_id and group_id:
        raise PublishError(
            "{} sets both userId and groupId; an asset has exactly one owner. "
            "Remove whichever does not apply.".format(path))

    return {
        "api_key": str(api_key),
        "creator": ({"userId": str(user_id)} if user_id
                    else {"groupId": str(group_id)}),
        "owner_label": ("user {}".format(user_id) if user_id
                        else "group {}".format(group_id)),
        "config_path": path,
    }


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def _multipart(fields, file_field, filename, file_bytes, content_type):
    """Encode multipart/form-data. Returns (body_bytes, content_type_header)."""
    boundary = "----RigBridge{}".format(uuid.uuid4().hex)
    sep = ("--" + boundary).encode("utf-8")
    chunks = []

    for name, value in fields.items():
        chunks.append(sep)
        chunks.append(
            'Content-Disposition: form-data; name="{}"'.format(name).encode("utf-8"))
        chunks.append(b"Content-Type: application/json")
        chunks.append(b"")
        chunks.append(value.encode("utf-8"))

    chunks.append(sep)
    chunks.append(
        'Content-Disposition: form-data; name="{}"; filename="{}"'.format(
            file_field, filename).encode("utf-8"))
    chunks.append("Content-Type: {}".format(content_type).encode("utf-8"))
    chunks.append(b"")
    chunks.append(file_bytes)
    chunks.append(("--" + boundary + "--").encode("utf-8"))
    chunks.append(b"")

    return b"\r\n".join(chunks), "multipart/form-data; boundary=" + boundary


def _request(url, api_key, method="GET", body=None, content_type=None):
    """One HTTP call, with Roblox's error bodies surfaced rather than swallowed.

    urllib raises on 4xx/5xx and the useful part is in the response body, so it
    has to be read out of the exception or every failure looks like 'HTTP 400'.
    """
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("x-api-key", api_key)
    if content_type:
        req.add_header("Content-Type", content_type)

    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace").strip()
        except Exception:
            pass
        raise PublishError(_explain_http(exc.code, detail))
    except urllib.error.URLError as exc:
        raise PublishError("Could not reach Roblox: {}".format(exc.reason))

    try:
        return json.loads(raw)
    except ValueError:
        raise PublishError("Roblox returned a non-JSON response: " + raw[:400])


def _explain_http(code, detail):
    """Turn a status code into something that says what to actually do."""
    hints = {
        401: ("The API key was rejected. Check it is copied whole and has not "
              "been revoked."),
        403: ("The key is valid but not allowed to do this. It needs the "
              "'asset:write' permission, and the userId/groupId in the config "
              "must be the account the key belongs to."),
        400: ("Roblox rejected the request or the file. If the file is the "
              "problem this is the documented risk with .rbxmx written outside "
              "Studio -- see the note in publish_animation's output."),
        429: "Rate limited. Wait a moment and publish again.",
    }
    message = "Roblox returned HTTP {}.".format(code)
    if code in hints:
        message += " " + hints[code]
    if detail:
        message += "\n\nResponse body:\n" + detail[:800]
    return message


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

def upload(xml_text, name, description, config, priority=None, looped=None):
    """Create the asset and wait for Roblox to finish processing it.

    Returns {"asset_id", "operation_id", "done"}. If the operation is still
    pending when the timeout runs out, asset_id is None and done is False --
    the id can still be fetched later with check_operation().
    """
    request_json = json.dumps({
        "assetType": "Animation",
        "displayName": name,
        "description": description or "",
        "creationContext": {"creator": config["creator"]},
    })

    body, content_type = _multipart(
        fields={"request": request_json},
        file_field="fileContent",
        filename=name + ".rbxmx",
        file_bytes=xml_text.encode("utf-8"),
        content_type=RBXMX_CONTENT_TYPE,
    )

    started = _request(ASSETS_URL, config["api_key"], method="POST",
                       body=body, content_type=content_type)

    # The create call answers with an operation to poll, not the asset itself.
    path = started.get("path") or ""
    operation_id = started.get("operationId") or path.rsplit("/", 1)[-1]
    if not operation_id:
        raise PublishError(
            "Upload accepted but Roblox did not return an operation to poll:\n"
            + json.dumps(started, indent=2))

    result = _poll(operation_id, config["api_key"])
    result["operation_id"] = operation_id
    return result


def _poll(operation_id, api_key):
    """Wait for the operation to finish, backing off as it goes."""
    deadline = time.time() + POLL_TIMEOUT
    delay = POLL_FIRST_DELAY

    while True:
        payload = _request(OPERATIONS_URL.format(operation_id), api_key)

        if payload.get("done"):
            error = payload.get("error")
            if error:
                raise PublishError(
                    "Roblox could not process the animation: {} (code {})".format(
                        error.get("message", "no message"), error.get("code")))
            response = payload.get("response") or {}
            asset_id = response.get("assetId")
            if not asset_id:
                raise PublishError(
                    "Operation finished without an assetId:\n"
                    + json.dumps(payload, indent=2))
            return {"asset_id": str(asset_id), "done": True}

        if time.time() >= deadline:
            return {"asset_id": None, "done": False}

        time.sleep(min(delay, max(0.0, deadline - time.time())))
        delay = min(delay * 1.6, POLL_MAX_DELAY)


def check_operation(operation_id, config=None):
    """Re-check an operation that was still pending when we stopped waiting."""
    config = config or load_config()
    return _poll(operation_id, config["api_key"])


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def manifest_path(exports_dir):
    return os.path.join(exports_dir, "published.json")


def read_manifest(exports_dir):
    path = manifest_path(exports_dir)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except ValueError:
        # A corrupt manifest should not block a publish; it is a record, not
        # the source of truth. It gets rewritten below.
        return {}


def record(exports_dir, name, asset_id, meta):
    """Append this publish to the manifest and return the entry.

    Because animations cannot be updated, each publish is a new id. Previous
    ids are kept in "superseded" so an older build of the game that still
    references one can be traced.
    """
    os.makedirs(exports_dir, exist_ok=True)
    data = read_manifest(exports_dir)
    previous = data.get(name)

    entry = {
        "asset_id": asset_id,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "superseded": [],
    }
    entry.update(meta)

    if previous:
        history = list(previous.get("superseded") or [])
        if previous.get("asset_id"):
            history.insert(0, {
                "asset_id": previous["asset_id"],
                "published_at": previous.get("published_at"),
            })
        entry["superseded"] = history[:20]

    data[name] = entry
    with open(manifest_path(exports_dir), "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    return entry


# ---------------------------------------------------------------------------
# CLI -- publishing .rbxmx files that already exist, without Blender
# ---------------------------------------------------------------------------

USAGE = """Publish already-exported KeyframeSequence .rbxmx files to Roblox.

    python server/publish.py [--dry-run] <file.rbxmx> [more.rbxmx ...]

The asset name is taken from each filename. Needs the same config as the
publish_animation MCP tool:

""" + CONFIG_HELP


def main(argv):
    args = list(argv)
    dry_run = False
    for flag in ("--dry-run", "-n"):
        if flag in args:
            args.remove(flag)
            dry_run = True

    paths = [a for a in args if not a.startswith("-")]
    if not paths or any(a.startswith("-") for a in args):
        print(USAGE)
        return 0 if not paths else 2

    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        print("Not found: {}".format(", ".join(missing)))
        return 1

    try:
        config = load_config()
    except PublishError as exc:
        print(str(exc))
        return 1

    # One manifest, always in the repo's exports/, regardless of where the
    # .rbxmx files happen to live. Defaulting it to the input folder would put
    # a second manifest next to the game's animations that list_published never
    # reads, and "which id is live?" would then have two answers.
    exports_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "exports")
    print("Owner: {}\n".format(config["owner_label"]))

    failures = 0
    for path in paths:
        name = os.path.splitext(os.path.basename(path))[0]
        with open(path, "r", encoding="utf-8") as fh:
            xml = fh.read()

        if dry_run:
            print("  {:<28} {:>8} bytes  (dry run, not uploaded)".format(
                name, len(xml)))
            continue

        try:
            result = upload(xml, name, "", config)
        except PublishError as exc:
            print("  {:<28} FAILED\n{}\n".format(name, exc))
            failures += 1
            continue

        if not result.get("done"):
            print("  {:<28} pending, operation {}".format(
                name, result["operation_id"]))
            continue

        record(exports_dir, name, result["asset_id"], {"source": path})
        print("  {:<28} rbxassetid://{}".format(name, result["asset_id"]))

    if not dry_run:
        print("\nManifest: {}".format(manifest_path(exports_dir)))
    return 1 if failures else 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))

"""Checks the Open Cloud publish path without touching Roblox.

The upload itself is stubbed, so what is really under test is the part that is
easy to get wrong and expensive to debug against a live API: the exact shape of
the multipart request, the operation-polling loop, and the manifest that tracks
assetIds across republishes.

The request-shape check is the important one. Roblox's create-asset call nests
the owner as creationContext.creator.userId, and getting that wrong fails with
a generic 400 that says nothing useful -- so it is pinned here instead.

    python tests/test_publish.py
"""

import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))

import publish  # noqa: E402

PASSED = []
FAILED = []


def check(label, condition, detail=""):
    if condition:
        PASSED.append(label)
        print("  ok   {}".format(label))
    else:
        FAILED.append(label)
        print("  FAIL {} {}".format(label, detail))


CONFIG = {
    "api_key": "test-key",
    "creator": {"userId": "12345"},
    "owner_label": "user 12345",
    "config_path": "(test)",
}


def test_multipart():
    print("\n1. multipart encoding")
    body, content_type = publish._multipart(
        fields={"request": '{"assetType":"Animation"}'},
        file_field="fileContent",
        filename="Dash_Left.rbxmx",
        file_bytes=b"<roblox></roblox>",
        content_type=publish.RBXMX_CONTENT_TYPE,
    )
    text = body.decode("utf-8")
    boundary = content_type.split("boundary=", 1)[1]

    check("content type carries the boundary", boundary in content_type)
    check("boundary appears in the body", ("--" + boundary) in text)
    check("body terminates with the closing boundary",
          text.rstrip().endswith("--" + boundary + "--"))
    check("request part is named", 'name="request"' in text)
    check("file part carries a filename",
          'filename="Dash_Left.rbxmx"' in text)
    check("file part declares the model content type",
          publish.RBXMX_CONTENT_TYPE in text)
    check("file bytes survive", "<roblox></roblox>" in text)
    check("uses CRLF line endings as multipart requires", "\r\n" in text)


def test_request_shape():
    print("\n2. create-asset request shape")
    captured = {}

    def fake_request(url, api_key, method="GET", body=None, content_type=None):
        if method == "POST":
            captured["url"] = url
            captured["api_key"] = api_key
            captured["body"] = body.decode("utf-8", "replace")
            return {"path": "operations/op-abc"}
        return {"done": True, "response": {"assetId": 987654321}}

    original = publish._request
    publish._request = fake_request
    try:
        result = publish.upload(
            "<roblox/>", "Dash_Left", "a dash", CONFIG)
    finally:
        publish._request = original

    check("posts to the assets endpoint",
          captured.get("url") == publish.ASSETS_URL, captured.get("url"))
    check("sends the api key", captured.get("api_key") == "test-key")

    # Pull the request JSON back out of the multipart body.
    body = captured.get("body", "")
    start = body.find("{")
    end = body.rfind("}", 0, body.find("fileContent"))
    payload = json.loads(body[start:end + 1]) if start >= 0 else {}

    check("assetType is Animation",
          payload.get("assetType") == "Animation", payload.get("assetType"))
    check("displayName is the animation name",
          payload.get("displayName") == "Dash_Left")
    check("owner is nested under creationContext.creator",
          payload.get("creationContext", {}).get("creator", {}).get("userId")
          == "12345", payload.get("creationContext"))
    check("returns the assetId from the operation",
          result.get("asset_id") == "987654321", result)
    check("reports done", result.get("done") is True)
    check("returns the operation id for re-checking",
          result.get("operation_id") == "op-abc", result)


def test_polling():
    print("\n3. operation polling")
    calls = {"n": 0}

    def pending_twice(url, api_key, method="GET", body=None, content_type=None):
        if method == "POST":
            return {"path": "operations/op-slow"}
        calls["n"] += 1
        if calls["n"] < 3:
            return {"done": False}
        return {"done": True, "response": {"assetId": 5}}

    original = publish._request
    original_delay = publish.POLL_FIRST_DELAY
    publish._request = pending_twice
    publish.POLL_FIRST_DELAY = 0.01
    try:
        result = publish.upload("<roblox/>", "Slow", "", CONFIG)
    finally:
        publish._request = original
        publish.POLL_FIRST_DELAY = original_delay

    check("keeps polling until done", calls["n"] == 3, calls)
    check("returns the eventual assetId", result.get("asset_id") == "5")

    # A failed operation must raise rather than quietly return no id.
    def failing(url, api_key, method="GET", body=None, content_type=None):
        if method == "POST":
            return {"path": "operations/op-bad"}
        return {"done": True,
                "error": {"code": 3, "message": "invalid asset contents"}}

    publish._request = failing
    try:
        publish.upload("<roblox/>", "Bad", "", CONFIG)
        check("raises when the operation reports an error", False, "no raise")
    except publish.PublishError as exc:
        check("raises when the operation reports an error",
              "invalid asset contents" in str(exc), str(exc))
    finally:
        publish._request = original


def test_config():
    print("\n4. config loading")
    tmp = tempfile.mkdtemp()
    try:
        missing = os.path.join(tmp, "nope.json")
        saved_env = os.environ.pop(publish.KEY_ENV, None)
        try:
            publish.load_config(missing)
            check("missing config is an error", False, "no raise")
        except publish.PublishError as exc:
            check("missing config is an error", "API key" in str(exc))
            check("the error says how to fix it", publish.CONFIG_PATH in str(exc))

        no_owner = os.path.join(tmp, "no_owner.json")
        with open(no_owner, "w", encoding="utf-8") as fh:
            json.dump({"apiKey": "k"}, fh)
        try:
            publish.load_config(no_owner)
            check("config without an owner is an error", False, "no raise")
        except publish.PublishError as exc:
            check("config without an owner is an error", "owner" in str(exc))

        both = os.path.join(tmp, "both.json")
        with open(both, "w", encoding="utf-8") as fh:
            json.dump({"apiKey": "k", "userId": 1, "groupId": 2}, fh)
        try:
            publish.load_config(both)
            check("userId and groupId together is an error", False, "no raise")
        except publish.PublishError as exc:
            check("userId and groupId together is an error",
                  "exactly one owner" in str(exc), str(exc))

        good = os.path.join(tmp, "good.json")
        with open(good, "w", encoding="utf-8") as fh:
            json.dump({"apiKey": "from-file", "groupId": 777}, fh)
        config = publish.load_config(good)
        check("reads the key from the file", config["api_key"] == "from-file")
        check("group owner nests as groupId",
              config["creator"] == {"groupId": "777"}, config["creator"])

        # Windows PowerShell's Out-File writes a BOM; the config must still load.
        bom = os.path.join(tmp, "bom.json")
        with open(bom, "w", encoding="utf-8-sig") as fh:
            json.dump({"apiKey": "k", "userId": 2489862379}, fh)
        config = publish.load_config(bom)
        check("config with a UTF-8 BOM still loads",
              config["api_key"] == "k", config)
        check("a user id past Int32 survives as an exact string",
              config["creator"] == {"userId": "2489862379"}, config["creator"])

        os.environ[publish.KEY_ENV] = "from-env"
        try:
            config = publish.load_config(good)
            check("environment overrides the file key",
                  config["api_key"] == "from-env", config["api_key"])
        finally:
            os.environ.pop(publish.KEY_ENV, None)
            if saved_env is not None:
                os.environ[publish.KEY_ENV] = saved_env
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_manifest():
    print("\n5. manifest across republishes")
    tmp = tempfile.mkdtemp()
    try:
        check("empty manifest reads as empty", publish.read_manifest(tmp) == {})

        publish.record(tmp, "Dash_Left", "111", {"keyframes": 10})
        data = publish.read_manifest(tmp)
        check("records the assetId", data["Dash_Left"]["asset_id"] == "111")
        check("keeps the extra metadata", data["Dash_Left"]["keyframes"] == 10)
        check("nothing superseded on first publish",
              data["Dash_Left"]["superseded"] == [])

        entry = publish.record(tmp, "Dash_Left", "222", {"keyframes": 12})
        check("republish becomes the current id", entry["asset_id"] == "222")
        check("previous id is kept",
              entry["superseded"][0]["asset_id"] == "111", entry["superseded"])

        publish.record(tmp, "Dash_Left", "333", {})
        data = publish.read_manifest(tmp)
        check("supersede chain is newest-first",
              [s["asset_id"] for s in data["Dash_Left"]["superseded"]]
              == ["222", "111"], data["Dash_Left"]["superseded"])

        publish.record(tmp, "Dash_Right", "444", {})
        data = publish.read_manifest(tmp)
        check("animations are tracked independently",
              data["Dash_Right"]["superseded"] == []
              and data["Dash_Left"]["asset_id"] == "333")

        # A corrupt manifest must not block a publish.
        with open(publish.manifest_path(tmp), "w", encoding="utf-8") as fh:
            fh.write("{ not json")
        check("corrupt manifest reads as empty", publish.read_manifest(tmp) == {})
        publish.record(tmp, "After", "555", {})
        check("corrupt manifest is recoverable",
              publish.read_manifest(tmp)["After"]["asset_id"] == "555")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_http_errors():
    print("\n6. HTTP error messages")
    check("401 mentions the key", "revoked" in publish._explain_http(401, ""))
    check("403 names the required permission",
          "asset:write" in publish._explain_http(403, ""))
    check("400 points at the rbxmx risk",
          "outside" in publish._explain_http(400, ""))
    check("429 says to retry", "Rate limited" in publish._explain_http(429, ""))
    check("response body is included",
          "the detail" in publish._explain_http(400, "the detail"))


def main():
    test_multipart()
    test_request_shape()
    test_polling()
    test_config()
    test_manifest()
    test_http_errors()

    print("\n" + "=" * 58)
    print("{} passed, {} failed".format(len(PASSED), len(FAILED)))
    if FAILED:
        for label in FAILED:
            print("  - {}".format(label))
        return 1
    print("Publish checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

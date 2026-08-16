#!/usr/bin/env python3
"""MCP server bridging Claude Code to the RigBridge addon running in Blender.

Speaks MCP over stdio (JSON-RPC 2.0) on one side and RigBridge's newline-JSON
socket protocol on the other. Deliberately dependency-free -- it runs on any
Python 3.8+ with nothing installed, so there is no venv to keep alive on the
machine and nothing to break when Blender or the MCP SDK moves.

stdout is the protocol channel. Never print to it; diagnostics go to stderr.
"""

import json
import os
import socket
import sys
import traceback

import publish

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPORTS_DIR = os.path.join(REPO_ROOT, "exports")

HOST = os.environ.get("RIGBRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("RIGBRIDGE_PORT", "8971"))
PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "rigbridge", "version": "1.0.0"}

NOT_CONNECTED = (
    "Could not reach Blender on {host}:{port}.\n"
    "Checklist:\n"
    "  1. Blender is open.\n"
    "  2. The RigBridge add-on is enabled (Edit > Preferences > Add-ons).\n"
    "  3. In the 3D viewport press N, open the 'RigBridge' tab, click Start.\n"
)


def log(message):
    sys.stderr.write("[rigbridge-mcp] {}\n".format(message))
    sys.stderr.flush()


# ---------------------------------------------------------------------------
# Blender link
# ---------------------------------------------------------------------------

class BlenderError(Exception):
    pass


def call_blender(command, params=None, timeout=200.0):
    """One request, one response. A fresh connection per call keeps this
    stateless -- Blender can restart between calls without stranding us."""
    payload = json.dumps({
        "command": command,
        "params": params or {},
        "timeout": timeout - 20.0,
    }) + "\n"

    try:
        conn = socket.create_connection((HOST, PORT), timeout=10.0)
    except OSError:
        raise BlenderError(NOT_CONNECTED.format(host=HOST, port=PORT))

    try:
        conn.settimeout(timeout)
        conn.sendall(payload.encode("utf-8"))
        chunks = []
        while True:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                raise BlenderError(
                    "Blender did not respond within {:.0f}s.".format(timeout))
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    finally:
        try:
            conn.close()
        except OSError:
            pass

    raw = b"".join(chunks).split(b"\n", 1)[0]
    if not raw:
        raise BlenderError("Blender closed the connection without replying.")
    try:
        response = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise BlenderError("Malformed reply from Blender: {}".format(exc))

    if not response.get("ok"):
        detail = response.get("error", "unknown error")
        tb = response.get("traceback")
        if tb:
            detail += "\n\n" + tb.strip()
        raise BlenderError(detail)
    return response.get("result", {})


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

JOINT_HELP = (
    "Joint names are the Roblox part names. R15: LowerTorso, UpperTorso, Head, "
    "Left/RightUpperArm, Left/RightLowerArm, Left/RightHand, Left/RightUpperLeg, "
    "Left/RightLowerLeg, Left/RightFoot. R6: Torso, Head, 'Left Arm', "
    "'Right Arm', 'Left Leg', 'Right Leg'."
)

POSE_SCHEMA = {
    "type": "object",
    "description": (
        "Map of joint name -> transform. 'rot' is XYZ Euler degrees, exactly the "
        "angles you would pass to CFrame.Angles in Roblox. 'pos' is an optional "
        "stud offset and is usually left out. " + JOINT_HELP
    ),
    "additionalProperties": {
        "type": "object",
        "properties": {
            "rot": {
                "type": "array", "items": {"type": "number"},
                "minItems": 3, "maxItems": 3,
                "description": "XYZ Euler rotation in degrees.",
            },
            "pos": {
                "type": "array", "items": {"type": "number"},
                "minItems": 3, "maxItems": 3,
                "description": "Optional XYZ offset in studs.",
            },
        },
    },
}

TOOLS = [
    {
        "name": "blender_status",
        "description": (
            "Check the Blender connection and read the scene: frame range, fps, "
            "whether a rig exists, its joints, and which frames are keyframed. "
            "Call this first."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "command": "scene_info",
    },
    {
        "name": "build_rig",
        "description": (
            "Build a fresh Roblox rig in Blender with stock proportions and clear "
            "any previous one. Use R15 unless the game specifically uses R6. For a "
            "character with custom body parts, use dump_rig_script + "
            "build_rig_from_parts instead so the proportions match the real model."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rig_type": {"type": "string", "enum": ["R15", "R6"], "default": "R15"},
                "rigging": {
                    "type": "string", "enum": ["NICE", "RAW"], "default": "NICE",
                    "description": (
                        "NICE aims each bone at its child joint so the skeleton is "
                        "easy to grab in the viewport. RAW keeps raw joint axes."
                    ),
                },
            },
        },
        "command": "build_rig",
    },
    {
        "name": "rig_info",
        "description": "Full bone hierarchy, which bones are posable, and every keyframe.",
        "inputSchema": {"type": "object", "properties": {}},
        "command": "rig_info",
    },
    {
        "name": "list_rigs",
        "description": (
            "Which armatures the file has and what each is for. An IK setup is "
            "usually two: a control rig you pose, and an export rig driven from "
            "it by constraints that the animation is baked out of. Call this "
            "before posing an unfamiliar file so you pose the right one."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "command": "list_rigs",
    },
    {
        "name": "get_controls",
        "description": (
            "Read a control rig's bones: local rotation in degrees, location, "
            "rotation mode and constraints. Use this to see what the user posed "
            "by hand before adjusting it. Set selected_only to read just the "
            "bones they have selected in Blender."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "armature": {
                    "type": "string",
                    "description": "Armature name. Omitted, the control rig is worked out.",
                },
                "frame": {"type": "integer"},
                "selected_only": {"type": "boolean", "default": False},
            },
        },
        "command": "get_controls",
    },
    {
        "name": "set_controls",
        "description": (
            "Pose a control rig's bones and key them. This is how you animate an "
            "IK rig: rotate the FK bones and move the IK targets, rather than "
            "touching the export rig, whose bones are constraint-driven.\n"
            "Values are plain Blender bone-local terms -- 'rot' is degrees in the "
            "bone's own rotation order, 'loc' is a bone-local offset. Read "
            "get_controls first to see current values and the rotation mode."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "bones": {
                    "type": "object",
                    "description": "Map of bone name -> {rot: [x,y,z] degrees, loc: [x,y,z]}.",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {
                            "rot": {"type": "array", "items": {"type": "number"},
                                    "minItems": 3, "maxItems": 3},
                            "loc": {"type": "array", "items": {"type": "number"},
                                    "minItems": 3, "maxItems": 3},
                        },
                    },
                },
                "armature": {"type": "string"},
                "frame": {"type": "integer"},
                "relative": {
                    "type": "boolean", "default": False,
                    "description": "Add to current values instead of replacing them.",
                },
                "insert_keyframe": {
                    "type": "boolean", "default": True,
                    "description": (
                        "Keep true unless you want a throwaway pose. An unkeyed "
                        "pose on a bone that already has keyframes is discarded "
                        "the moment anything evaluates a frame -- including "
                        "render_preview and export_animation -- so it silently "
                        "reverts."
                    ),
                },
            },
            "required": ["bones"],
        },
        "command": "set_controls",
    },
    {
        "name": "set_pose",
        "description": (
            "Pose joints at a frame and key them. Rotations are relative to the "
            "rig's rest pose, matching Motor6D Transform / Pose.CFrame in Roblox, "
            "so a value of 0 means 'unchanged from rest'. Joints you do not list "
            "keep their current value. This is the main tool for animating."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "pose": POSE_SCHEMA,
                "frame": {
                    "type": "integer",
                    "description": "Frame to pose. Defaults to the current frame.",
                },
                "relative": {
                    "type": "boolean", "default": False,
                    "description": "Compose on top of the current pose instead of replacing it.",
                },
                "insert_keyframe": {
                    "type": "boolean", "default": True,
                    "description": (
                        "Keep true unless you want a throwaway pose. An unkeyed "
                        "pose on a bone that already has keyframes is discarded "
                        "the moment anything evaluates a frame -- including "
                        "render_preview and export_animation -- so it silently "
                        "reverts."
                    ),
                },
            },
            "required": ["pose"],
        },
        "command": "set_pose",
    },
    {
        "name": "get_pose",
        "description": (
            "Read every joint's current rotation and offset at a frame. Use this "
            "after the user has hand-edited a pose in Blender to see what they "
            "changed before building on it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"frame": {"type": "integer"}},
        },
        "command": "get_pose",
    },
    {
        "name": "clear_pose",
        "description": (
            "Reset to rest. Omit 'bones' to reset everything. On an IK file this "
            "clears the control rig, since the export rig's joints are "
            "constraint-driven and writing to them would be discarded."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "frame": {"type": "integer"},
                "bones": {"type": "array", "items": {"type": "string"}},
                "armature": {
                    "type": "string",
                    "description": "Which armature to clear. Worked out if omitted.",
                },
                "insert_keyframe": {
                    "type": "boolean", "default": True,
                    "description": (
                        "Keep true unless you want a throwaway pose. An unkeyed "
                        "pose on a bone that already has keyframes is discarded "
                        "the moment anything evaluates a frame -- including "
                        "render_preview and export_animation -- so it silently "
                        "reverts."
                    ),
                },
            },
        },
        "command": "clear_pose",
    },
    {
        "name": "copy_pose",
        "description": (
            "Copy the pose at one frame onto other frames. Handy for looping "
            "cycles, where the last frame must match the first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_frame": {"type": "integer"},
                "to_frames": {"type": "array", "items": {"type": "integer"}},
            },
            "required": ["from_frame", "to_frames"],
        },
        "command": "copy_pose",
    },
    {
        "name": "mirror_pose",
        "description": (
            "Mirror a pose left-to-right and write it to a frame. The other half "
            "of a walk or run cycle is usually just the mirror of the first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "frame": {"type": "integer", "description": "Frame to read."},
                "to_frame": {"type": "integer", "description": "Frame to write."},
            },
        },
        "command": "mirror_pose",
    },
    {
        "name": "set_timeline",
        "description": (
            "Set frame range and fps. Roblox plays animations in seconds, so at "
            "30 fps a 30-frame animation lasts 1 second."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start": {"type": "integer"},
                "end": {"type": "integer"},
                "fps": {"type": "integer"},
            },
        },
        "command": "set_timeline",
    },
    {
        "name": "set_frame",
        "description": "Move the playhead, so the user sees the frame being discussed.",
        "inputSchema": {
            "type": "object",
            "properties": {"frame": {"type": "integer"}},
            "required": ["frame"],
        },
        "command": "set_frame",
    },
    {
        "name": "list_keyframes",
        "description": (
            "Every keyframed frame and which bones are keyed on it, per armature. "
            "With an IK setup the keys live on the control rig, so both are "
            "reported unless you name one."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"armature": {"type": "string"}},
        },
        "command": "list_keyframes",
    },
    {
        "name": "delete_keyframes",
        "description": "Remove keys at the given frames, optionally only for some bones.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "frames": {"type": "array", "items": {"type": "integer"}},
                "bones": {"type": "array", "items": {"type": "string"}},
                "armature": {"type": "string"},
            },
            "required": ["frames"],
        },
        "command": "delete_keyframes",
    },
    {
        "name": "set_interpolation",
        "description": (
            "Set keyframe interpolation and easing. CONSTANT gives snappy stepped "
            "motion, LINEAR is mechanical, BEZIER is smooth. Roblox reads the baked "
            "result, so easing shaped here carries through to the export."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "interpolation": {
                    "type": "string",
                    "enum": ["CONSTANT", "LINEAR", "BEZIER"],
                    "default": "BEZIER",
                },
                "easing": {
                    "type": "string",
                    "enum": ["AUTO", "EASE_IN", "EASE_OUT", "EASE_IN_OUT"],
                    "default": "AUTO",
                },
                "frames": {"type": "array", "items": {"type": "integer"}},
                "bones": {"type": "array", "items": {"type": "string"}},
                "armature": {"type": "string"},
            },
        },
        "command": "set_interpolation",
    },
    {
        "name": "render_preview",
        "description": (
            "Render the posed rig and return the images, so the pose can actually "
            "be looked at instead of guessed at. Always preview after posing: it "
            "catches limbs bending the wrong way, which the numbers alone do not. "
            "Max 8 frames per call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "frames": {
                    "type": "array", "items": {"type": "integer"},
                    "description": "Frames to render. Defaults to the current frame.",
                },
                "angle": {
                    "type": "string",
                    "enum": ["front", "back", "left", "right", "three_quarter",
                             "three_quarter_right", "top"],
                    "default": "three_quarter",
                },
                "size": {"type": "integer", "default": 480},
                "zoom": {"type": "number", "default": 1.0},
                "show_floor": {
                    "type": "boolean", "default": True,
                    "description": "Draw a ground plane to judge foot contact against.",
                },
                "isolate_rig": {
                    "type": "boolean", "default": True,
                    "description": (
                        "Hide everything except the rig, so scenery and Blender's "
                        "default cube stay out of shot. Set false to see the rig "
                        "in context with the rest of the scene."
                    ),
                },
                "textured": {
                    "type": "boolean", "default": False,
                    "description": (
                        "Draw real materials instead of flat per-part colours. The "
                        "flat colours tell limbs apart more easily, but a blocky "
                        "character is symmetrical and gives no clue which way it "
                        "faces -- the face texture is the only thing that does, so "
                        "turn this on to confirm front from back."
                    ),
                },
            },
        },
        "command": "render_preview",
    },
    {
        "name": "export_animation",
        "description": (
            "Bake the animation and return it in Roblox-ready form.\n"
            "  luau    - a script that builds the KeyframeSequence; run it in "
            "Studio with the Roblox Studio MCP to get the animation in with no "
            "copy-paste.\n"
            "  payload - base64 for Den_S's Rbx Animations Studio plugin.\n"
            "  rbxmx   - a KeyframeSequence file; pass save_path to write it to disk.\n"
            "Also returns joint_slide_studs: how far each joint translates off its "
            "rest socket. Roblox limbs are rigid with no elbow or knee, so a bend in "
            "the middle of an IK limb exports as the part sliding off the joint and "
            "looks detached in game. Check it, and heed any warning."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "default": "RigBridgeAnimation"},
                "priority": {
                    "type": "string",
                    "enum": ["Idle", "Movement", "Action", "Core"],
                    "default": "Action",
                },
                "looped": {"type": "boolean", "default": False},
                "frame_start": {"type": "integer"},
                "frame_end": {"type": "integer"},
                "step": {
                    "type": "integer", "default": 1,
                    "description": "Bake every Nth frame. 1 is every frame.",
                },
                "formats": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["luau", "payload", "rbxmx"]},
                    "default": ["luau"],
                },
                "save_path": {"type": "string"},
            },
        },
        "command": "export_animation",
    },
    {
        "name": "build_rig_from_parts",
        "description": (
            "Build a rig from real Studio data, so proportions match the actual "
            "character. Get the 'parts' array by running dump_rig_script's output "
            "in Studio."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "parts": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "Each: {name, size:[3], cframe:[12], parent, joint, "
                        "c0:[12], c1:[12]}."
                    ),
                },
                "rig_type": {"type": "string", "default": "custom"},
                "rigging": {"type": "string", "enum": ["NICE", "RAW"], "default": "NICE"},
            },
            "required": ["parts"],
        },
        "command": "build_rig_from_parts",
    },
    {
        "name": "run_python",
        "description": (
            "Run Python inside Blender for anything the other tools do not cover "
            "(IK constraints, custom curves, importing meshes). bpy, rig, export, "
            "preview, rigspec and rbxmath are pre-bound as names and are also "
            "importable ('import rig' works). Assign to 'result' to return a "
            "value; stdout is captured."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
        "command": "run_python",
    },
    {
        "name": "save_file",
        "description": "Save the .blend. Pass a path the first time.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        },
        "command": "save_file",
    },
]

# Tools handled here rather than forwarded to Blender. Publishing lives here
# because an HTTP round trip inside Blender would block its main thread, and
# because the API key then never enters Blender's process.
LOCAL_TOOLS = [
    {
        "name": "dump_rig_script",
        "description": (
            "Return a Luau script that dumps a character's real rig (part "
            "sizes, CFrames, Motor6D C0/C1) out of Studio, for feeding to "
            "build_rig_from_parts. Does not need Blender."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "publish_animation",
        "description": (
            "Bake the current animation and upload it to Roblox as a real "
            "Animation asset, returning the assetId ready to drop into the "
            "game. Replaces the manual export-and-import round trip.\n"
            "Publishing is one-way: Roblox can create an animation asset but "
            "never update one, so every call mints a NEW assetId and the old "
            "one lingers on the account forever. Two consequences -- use "
            "dry_run while iterating, and expect to repoint the game at the "
            "new id after each publish (the manifest tracks them).\n"
            "Refuses if a joint slides far off its socket, since that ships a "
            "visibly broken animation to a permanent asset; pass force to "
            "override once you have looked at the numbers."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Asset display name, also the manifest key.",
                },
                "description": {"type": "string", "default": ""},
                "priority": {
                    "type": "string",
                    "enum": ["Idle", "Movement", "Action", "Core"],
                    "default": "Action",
                },
                "looped": {"type": "boolean", "default": False},
                "frame_start": {"type": "integer"},
                "frame_end": {"type": "integer"},
                "step": {"type": "integer", "default": 1},
                "dry_run": {
                    "type": "boolean", "default": False,
                    "description": (
                        "Bake, write the .rbxmx and check credentials, but do "
                        "not upload. Use this while iterating so you are not "
                        "littering the account with throwaway assets."
                    ),
                },
                "force": {
                    "type": "boolean", "default": False,
                    "description": "Publish even if the slide check fails.",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "publish_file",
        "description": (
            "Publish .rbxmx KeyframeSequence files that were already exported, "
            "without needing Blender open. Use this for animations baked in an "
            "earlier session; use publish_animation for whatever is posed in "
            "Blender right now. Same one-way caveat: each call mints a new "
            "assetId."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Paths to .rbxmx files. The asset name comes from each "
                        "filename."
                    ),
                },
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["paths"],
        },
    },
    {
        "name": "publish_status",
        "description": (
            "Re-check a publish whose operation was still pending when the "
            "upload stopped waiting, and record the assetId if it is ready."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "operation_id": {"type": "string"},
                "name": {
                    "type": "string",
                    "description": "Animation name, so the manifest can be updated.",
                },
            },
            "required": ["operation_id"],
        },
    },
    {
        "name": "list_published",
        "description": (
            "Every animation published from this project with its current "
            "assetId and the ids it superseded. This is the answer to 'which "
            "id is the live one?', which Roblox itself does not track."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
]

DUMP_RIG_LUAU = r"""-- RigBridge: dump a character's rig so Blender can match its exact proportions.
-- Select the character model in the Explorer, then run this.
local Selection = game:GetService("Selection")
local model = Selection:Get()[1]
assert(model and model:IsA("Model"), "Select a character Model first.")

local root = model:FindFirstChild("HumanoidRootPart")
assert(root, "No HumanoidRootPart in that model.")

local function comps(cf)
	return {cf:GetComponents()}
end

local parts = {}
-- Report every part relative to the root, so the dump does not depend on where
-- the character happens to be standing.
local origin = root.CFrame

for _, desc in ipairs(model:GetDescendants()) do
	if desc:IsA("BasePart") then
		local entry = {
			name = desc.Name,
			size = {desc.Size.X, desc.Size.Y, desc.Size.Z},
			cframe = comps(origin:Inverse() * desc.CFrame),
		}
		for _, joint in ipairs(desc:GetChildren()) do
			if joint:IsA("Motor6D") and joint.Part1 == desc and joint.Part0 then
				entry.parent = joint.Part0.Name
				entry.joint = joint.Name
				entry.c0 = comps(joint.C0)
				entry.c1 = comps(joint.C1)
				break
			end
		end
		table.insert(parts, entry)
	end
end

print(game:GetService("HttpService"):JSONEncode(parts))
return parts
"""


def _text(message):
    return {"content": [{"type": "text", "text": message}]}


def _error(message):
    return {"content": [{"type": "text", "text": message}], "isError": True}


USAGE_LUAU = """local anim = Instance.new("Animation")
anim.AnimationId = "rbxassetid://{asset_id}"
local track = humanoid.Animator:LoadAnimation(anim)
track:Play()"""


def _publish_animation(arguments):
    """Bake in Blender, upload through Open Cloud, record the id."""
    name = (arguments.get("name") or "").strip()
    if not name:
        return _error("publish_animation needs a 'name' for the asset.")

    force = bool(arguments.get("force"))
    dry_run = bool(arguments.get("dry_run"))

    # Ask for the XML inline rather than passing save_path: the file gets
    # written here so the same bytes that are uploaded are the ones kept on
    # disk, instead of trusting two separate writes to agree.
    export_args = {"name": name, "formats": ["rbxmx"]}
    for key in ("priority", "looped", "frame_start", "frame_end", "step"):
        if arguments.get(key) is not None:
            export_args[key] = arguments[key]

    baked = call_blender("export_animation", export_args)
    xml = baked.get("rbxmx")
    if not xml:
        return _error("Blender baked the animation but returned no rbxmx.")

    os.makedirs(EXPORTS_DIR, exist_ok=True)
    rbxmx_path = os.path.join(EXPORTS_DIR, name + ".rbxmx")
    with open(rbxmx_path, "w", encoding="utf-8") as fh:
        fh.write(xml)

    summary = {
        "name": name,
        "keyframes": baked.get("keyframes"),
        "duration": baked.get("duration"),
        "fps": baked.get("fps"),
        "frame_range": baked.get("frame_range"),
        "joint_slide_studs": baked.get("joint_slide_studs"),
        "rbxmx": rbxmx_path,
    }

    # A publish cannot be taken back, so a known-broken animation must not be
    # the thing that becomes permanent.
    if baked.get("warning") and not force:
        return _error(
            "Refusing to publish -- the slide check failed:\n\n{}\n\n"
            "Baked to {} so you can inspect it. Fix the pose, or pass "
            "force=true to publish anyway.\n\n{}".format(
                baked["warning"], rbxmx_path, json.dumps(summary, indent=2)))

    try:
        config = publish.load_config()
    except publish.PublishError as exc:
        return _error(str(exc))

    summary["owner"] = config["owner_label"]

    if dry_run:
        return _text(
            "Dry run -- baked and validated, nothing uploaded.\n"
            "Credentials load fine and the asset would be created under {}.\n\n"
            "{}".format(config["owner_label"], json.dumps(summary, indent=2)))

    try:
        result = publish.upload(
            xml, name, arguments.get("description", ""), config)
    except publish.PublishError as exc:
        return _error("{}\n\nBaked file kept at {}".format(exc, rbxmx_path))

    if not result.get("done"):
        return _text(
            "Upload accepted but Roblox is still processing it.\n"
            "Operation {}. Re-check with publish_status.\n\n{}".format(
                result["operation_id"], json.dumps(summary, indent=2)))

    asset_id = result["asset_id"]
    entry = publish.record(EXPORTS_DIR, name, asset_id, {
        "keyframes": summary["keyframes"],
        "duration": summary["duration"],
        "priority": arguments.get("priority", "Action"),
        "looped": bool(arguments.get("looped")),
        "owner": config["owner_label"],
    })

    lines = [
        "Published {} to Roblox as asset {}.".format(name, asset_id),
        "",
        json.dumps(summary, indent=2),
        "",
        "```lua",
        USAGE_LUAU.format(asset_id=asset_id),
        "```",
    ]
    if entry.get("superseded"):
        lines += [
            "",
            "This replaced asset {} -- anything in the game still pointing at "
            "the old id keeps playing the old animation until it is "
            "repointed.".format(entry["superseded"][0]["asset_id"]),
        ]
    return _text("\n".join(lines))


def _publish_file(arguments):
    """Publish .rbxmx files already on disk, no Blender involved."""
    paths = arguments.get("paths") or []
    if not paths:
        return _error("publish_file needs 'paths'.")

    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        return _error("Not found: {}".format(", ".join(missing)))

    try:
        config = publish.load_config()
    except publish.PublishError as exc:
        return _error(str(exc))

    dry_run = bool(arguments.get("dry_run"))
    lines = ["Owner: {}".format(config["owner_label"]), ""]
    failed = False

    for path in paths:
        name = os.path.splitext(os.path.basename(path))[0]
        with open(path, "r", encoding="utf-8") as fh:
            xml = fh.read()

        if dry_run:
            lines.append("  {}  {} bytes  (dry run)".format(name, len(xml)))
            continue

        try:
            result = publish.upload(xml, name, "", config)
        except publish.PublishError as exc:
            lines.append("  {}  FAILED: {}".format(name, exc))
            failed = True
            continue

        if not result.get("done"):
            lines.append("  {}  pending, operation {}".format(
                name, result["operation_id"]))
            continue

        publish.record(EXPORTS_DIR, name, result["asset_id"], {"source": path})
        lines.append("  {}  rbxassetid://{}".format(name, result["asset_id"]))

    out = "\n".join(lines)
    return _error(out) if failed else _text(out)


def _publish_status(arguments):
    operation_id = (arguments.get("operation_id") or "").strip()
    if not operation_id:
        return _error("publish_status needs an 'operation_id'.")
    try:
        result = publish.check_operation(operation_id)
    except publish.PublishError as exc:
        return _error(str(exc))

    if not result.get("done"):
        return _text("Operation {} is still processing.".format(operation_id))

    asset_id = result["asset_id"]
    name = arguments.get("name")
    if name:
        publish.record(EXPORTS_DIR, name, asset_id, {"recovered_from": operation_id})
    return _text(
        "Operation {} finished: asset {}.{}\n\n```lua\n{}\n```".format(
            operation_id, asset_id,
            "" if name else " Pass 'name' to record it in the manifest.",
            USAGE_LUAU.format(asset_id=asset_id)))


def _list_published(_arguments):
    data = publish.read_manifest(EXPORTS_DIR)
    if not data:
        return _text("Nothing published from this project yet.")
    return _text(json.dumps(data, indent=2, sort_keys=True))


def call_tool(name, arguments):
    if name == "dump_rig_script":
        return _text(
            "Run this in Studio with the character model selected, then "
            "pass the printed JSON array to build_rig_from_parts:\n\n"
            "```lua\n" + DUMP_RIG_LUAU + "```")
    if name == "publish_animation":
        return _publish_animation(arguments)
    if name == "publish_file":
        return _publish_file(arguments)
    if name == "publish_status":
        return _publish_status(arguments)
    if name == "list_published":
        return _list_published(arguments)

    tool = next((t for t in TOOLS if t["name"] == name), None)
    if tool is None:
        raise BlenderError("Unknown tool {!r}.".format(name))

    result = call_blender(tool["command"], arguments)

    # Images come back as base64 and become real image blocks so they can be seen.
    if name == "render_preview":
        shots = result.get("shots", [])
        content = [{
            "type": "text",
            "text": "Rendered {} frame(s) from the {} angle: {}".format(
                len(shots), result.get("angle"),
                ", ".join(str(s["frame"]) for s in shots) or "none"),
        }]
        for shot in shots:
            content.append({
                "type": "image",
                "data": shot["png_base64"],
                "mimeType": "image/png",
            })
        return {"content": content}

    return {"content": [{"type": "text", "text": json.dumps(result, indent=2)}]}


# ---------------------------------------------------------------------------
# JSON-RPC / MCP
# ---------------------------------------------------------------------------

def handle_request(request):
    method = request.get("method")
    params = request.get("params") or {}

    if method == "initialize":
        client_version = params.get("protocolVersion") or PROTOCOL_VERSION
        return {
            "protocolVersion": client_version,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }

    if method == "ping":
        return {}

    if method == "tools/list":
        listing = [
            {"name": t["name"], "description": t["description"],
             "inputSchema": t["inputSchema"]}
            for t in list(TOOLS) + LOCAL_TOOLS
        ]
        return {"tools": listing}

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            return call_tool(name, arguments)
        except BlenderError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        except Exception as exc:
            log(traceback.format_exc())
            return {
                "content": [{"type": "text", "text": "{}: {}".format(
                    type(exc).__name__, exc)}],
                "isError": True,
            }

    raise KeyError("Method not found: {}".format(method))


def main():
    log("started; Blender expected at {}:{}".format(HOST, PORT))
    stdin = sys.stdin
    while True:
        line = stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue

        # Notifications have no id and must not be answered.
        if "id" not in request:
            continue

        try:
            result = handle_request(request)
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except KeyError as exc:
            response = {
                "jsonrpc": "2.0", "id": request["id"],
                "error": {"code": -32601, "message": str(exc)},
            }
        except Exception as exc:
            log(traceback.format_exc())
            response = {
                "jsonrpc": "2.0", "id": request["id"],
                "error": {"code": -32603, "message": "{}: {}".format(
                    type(exc).__name__, exc)},
            }

        sys.stdout.write(json.dumps(response) + "\n")
        sys.stdout.flush()

    log("stdin closed; exiting")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass

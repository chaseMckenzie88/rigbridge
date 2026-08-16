"""Turning a posed rig into something Roblox can play.

Three output flavours, all from the same baked pose data:

  payload  base64(zlib(json)) in the shape Den_S's Rbx Animations Studio plugin
           expects, so the existing copy-paste workflow keeps working.
  luau     a script that constructs a KeyframeSequence in Studio. This is the
           one that pairs with the Roblox Studio MCP -- no clipboard involved.
  rbxmx    a KeyframeSequence .rbxmx file that can be dragged into Studio.

Baking walks the timeline with frame_set() so constraints, IK and drivers are
all evaluated -- whatever the viewport shows is what gets exported.
"""

import base64
import json
import zlib
from xml.sax.saxutils import escape

import bpy

from . import rbxmath, rig

IDENTITY_CF = [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1]


def _tidy(components, round_to=5):
    """Shrink numbers so the payload and generated code stay readable."""
    out = []
    for v in components:
        v = round(v, round_to)
        if v == int(v):
            v = int(v)
        out.append(v)
    return out


def bake(ao, frame_start=None, frame_end=None, step=None):
    """Evaluate every frame and collect each joint's Motor6D Transform."""
    scene = bpy.context.scene
    start = scene.frame_start if frame_start is None else int(frame_start)
    end = scene.frame_end if frame_end is None else int(frame_end)
    step = scene.frame_step if step is None else max(1, int(step))
    if end < start:
        raise rig.RigError("frame_end ({}) is before frame_start ({}).".format(end, start))

    fps = scene.render.fps / scene.render.fps_base
    restore = scene.frame_current
    bones = rig.posable_bones(ao)
    keyframes = []
    try:
        for frame in range(start, end + 1, step):
            scene.frame_set(frame)
            bpy.context.evaluated_depsgraph_get().update()
            state = {}
            for pb in bones:
                cf = _tidy(rbxmath.mat_to_cf(rig.joint_transform(pb)))
                # Identity joints are the overwhelming majority in most poses;
                # dropping them keeps payloads small and Studio treats a missing
                # pose as "unchanged" anyway.
                if cf != IDENTITY_CF:
                    state[pb.name] = cf
            keyframes.append({"t": (frame - start) / fps, "kf": state, "frame": frame})
    finally:
        scene.frame_set(restore)

    return {
        "t": (end - start) / fps,
        "fps": fps,
        "frame_start": start,
        "frame_end": end,
        "kfs": keyframes,
    }


# A joint that slides this far off its socket reads as a detached limb in game.
# Rest is under 0.02 studs, and a deliberate torso bob lands around 0.1-0.2, so
# anything past this is nearly always an unrepresentable bend rather than intent.
SLIDE_LIMIT = 0.3

# The torso carries the whole body's rise and fall, so translation there is the
# normal way to animate a bob and is not a problem.
SLIDE_EXEMPT = {"Torso", "HumanoidRootPart"}


def translation_report(baked):
    """Largest translation each joint reaches, in studs.

    A Roblox limb is one rigid part with no elbow or knee. Bending the middle of
    a limb on an IK rig is therefore not something the export can represent as
    rotation, and it comes out as the part sliding off its joint instead. The
    numbers look fine and the Blender viewport looks fine; it only shows up in
    game. So measure it here, where it can still be caught.
    """
    worst = {}
    for keyframe in baked["kfs"]:
        for joint, cf in keyframe["kf"].items():
            slide = (cf[0] ** 2 + cf[1] ** 2 + cf[2] ** 2) ** 0.5
            if slide > worst.get(joint, 0.0):
                worst[joint] = slide
    return {j: round(v, 3) for j, v in sorted(worst.items(), key=lambda kv: -kv[1])}


def slide_warning(report):
    """Flag joints that are sliding too far off their sockets, and say why."""
    bad = {j: v for j, v in report.items()
           if v > SLIDE_LIMIT and j not in SLIDE_EXEMPT}
    if not bad:
        return None
    return (
        "These joints translate a long way from their rest socket: {}. A Roblox "
        "limb is a single rigid part with no elbow or knee, so a bend in the "
        "middle of an IK limb cannot be exported as rotation and becomes the "
        "part sliding off the joint -- in game the limb will look detached. "
        "Fix by keeping the limb at its full rest length: place the IK target on "
        "the arc (sphere of radius = limb length) about the shoulder or hip "
        "rather than compensating vertically. Dropping the hips with the feet "
        "riding along costs nothing; it is planting the feet while the hips move "
        "that bends the knee.".format(
            ", ".join("{} {:.2f} studs".format(j, v) for j, v in bad.items()))
    )


def to_payload(baked):
    """The base64 string Den_S's Studio plugin accepts."""
    slim = {
        "t": baked["t"],
        "kfs": [{"t": k["t"], "kf": k["kf"]} for k in baked["kfs"]],
    }
    encoded = json.dumps(slim, separators=(",", ":")).encode()
    return base64.b64encode(zlib.compress(encoded, 9)).decode("utf-8")


# ---------------------------------------------------------------------------
# Hierarchy shared by the Luau and rbxmx writers
# ---------------------------------------------------------------------------

def _hierarchy(ao):
    """[(bone name, parent bone name or None)] parents-first."""
    order = []

    def walk(pb, parent_name):
        order.append((pb.name, parent_name))
        for child in pb.children:
            walk(child, pb.name)

    for pb in ao.pose.bones:
        if pb.parent is None:
            walk(pb, None)
    return order


def _cf_args(cf):
    return ", ".join(repr(v) if isinstance(v, float) else str(v) for v in cf)


def to_luau(ao, baked, name="RigBridgeAnimation", priority="Action", looped=False):
    """A script that rebuilds this animation as a KeyframeSequence in Studio."""
    hierarchy = _hierarchy(ao)
    lines = [
        "-- Generated by RigBridge from Blender.",
        "-- {} keyframes, {:.3f}s @ {:.0f} fps".format(
            len(baked["kfs"]), baked["t"], baked["fps"]),
        "",
        "local seq = Instance.new(\"KeyframeSequence\")",
        "seq.Name = {}".format(_lua_string(name)),
        "seq.Loop = {}".format("true" if looped else "false"),
        "seq.Priority = Enum.AnimationPriority.{}".format(priority),
        "",
        "local function pose(parent, boneName, cf)",
        "\tlocal p = Instance.new(\"Pose\")",
        "\tp.Name = boneName",
        "\tp.CFrame = cf",
        "\tp.EasingStyle = Enum.PoseEasingStyle.Linear",
        "\tp.EasingDirection = Enum.PoseEasingDirection.In",
        "\tp.Parent = parent",
        "\treturn p",
        "end",
        "",
    ]

    for index, kf in enumerate(baked["kfs"]):
        lines.append("do -- frame {}".format(kf["frame"]))
        lines.append("\tlocal k = Instance.new(\"Keyframe\")")
        lines.append("\tk.Name = \"Keyframe\"")
        lines.append("\tk.Time = {!r}".format(round(kf["t"], 6)))
        emitted = {}
        for bone_name, parent_name in hierarchy:
            cf = kf["kf"].get(bone_name)
            # A pose must exist if it has a posed descendant, otherwise the
            # chain to that descendant is broken.
            if cf is None and not _has_posed_descendant(bone_name, hierarchy, kf["kf"]):
                continue
            parent_expr = emitted.get(parent_name, "k")
            var = "p{}".format(len(emitted))
            cf_expr = ("CFrame.new({})".format(_cf_args(cf)) if cf is not None
                       else "CFrame.identity")
            lines.append("\tlocal {} = pose({}, {}, {})".format(
                var, parent_expr, _lua_string(bone_name), cf_expr))
            emitted[bone_name] = var
        lines.append("\tk.Parent = seq")
        lines.append("end")
        lines.append("")

    lines += [
        "seq.Parent = workspace",
        "print(\"RigBridge: built\", seq:GetFullName(), \"with\","
        " #seq:GetChildren(), \"keyframes\")",
        "return seq",
    ]
    return "\n".join(lines)


def _has_posed_descendant(bone_name, hierarchy, state):
    children = [c for c, p in hierarchy if p == bone_name]
    for child in children:
        if child in state or _has_posed_descendant(child, hierarchy, state):
            return True
    return False


def _lua_string(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------------------
# .rbxmx
# ---------------------------------------------------------------------------

def to_rbxmx(ao, baked, name="RigBridgeAnimation", priority="Action", looped=False):
    """A KeyframeSequence as a Roblox XML model file."""
    hierarchy = _hierarchy(ao)
    ref = [0]

    def next_ref():
        ref[0] += 1
        return "RBX{}".format(ref[0])

    def prop_block(props):
        return "".join(props)

    out = [
        '<roblox xmlns:xmime="http://www.w3.org/2005/05/xmlmime" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xsi:noNamespaceSchemaLocation="http://www.roblox.com/roblox.xsd" version="4">',
        '<Item class="KeyframeSequence" referent="{}">'.format(next_ref()),
        "<Properties>",
        "<string name=\"Name\">{}</string>".format(escape(name)),
        "<bool name=\"Loop\">{}</bool>".format("true" if looped else "false"),
        "<token name=\"Priority\">{}</token>".format(_PRIORITY.get(priority, 1000)),
        "</Properties>",
    ]

    for kf in baked["kfs"]:
        out.append('<Item class="Keyframe" referent="{}">'.format(next_ref()))
        out.append("<Properties>")
        out.append("<string name=\"Name\">Keyframe</string>")
        out.append("<float name=\"Time\">{}</float>".format(round(kf["t"], 6)))
        out.append("</Properties>")
        out.append(_pose_xml(None, hierarchy, kf["kf"], next_ref))
        out.append("</Item>")

    out.append("</Item>")
    out.append("</roblox>")
    return "".join(out)


_PRIORITY = {"Idle": 0, "Movement": 100, "Action": 1000, "Core": 2000}


def _pose_xml(parent_name, hierarchy, state, next_ref):
    chunks = []
    for bone_name, pname in hierarchy:
        if pname != parent_name:
            continue
        cf = state.get(bone_name)
        if cf is None and not _has_posed_descendant(bone_name, hierarchy, state):
            continue
        cf = cf if cf is not None else IDENTITY_CF
        chunks.append('<Item class="Pose" referent="{}">'.format(next_ref()))
        chunks.append("<Properties>")
        chunks.append("<string name=\"Name\">{}</string>".format(escape(bone_name)))
        chunks.append(_cframe_xml(cf))
        chunks.append("<float name=\"Weight\">1</float>")
        chunks.append("<token name=\"EasingStyle\">0</token>")
        chunks.append("<token name=\"EasingDirection\">0</token>")
        chunks.append("</Properties>")
        chunks.append(_pose_xml(bone_name, hierarchy, state, next_ref))
        chunks.append("</Item>")
    return "".join(chunks)


def _cframe_xml(cf):
    tags = ["X", "Y", "Z", "R00", "R01", "R02", "R10", "R11", "R12", "R20", "R21", "R22"]
    inner = "".join("<{0}>{1}</{0}>".format(t, v) for t, v in zip(tags, cf))
    return "<CoordinateFrame name=\"CFrame\">{}</CoordinateFrame>".format(inner)

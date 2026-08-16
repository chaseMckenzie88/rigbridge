"""Rig construction, pose reading and pose writing.

Data format note
----------------
RigBridge stores the same per-bone metadata that Den_S's "Rbx Animations" addon
uses (`__RigMeta` object, and `transform` / `transform1` / `nicetransform` /
`is_transformable` custom properties on each bone), because that is the format
Chase's existing Studio import/export plugin speaks. A rig built here can be
exported by that addon, and a rig imported by that addon can be posed here.

The pose maths
--------------
For a Motor6D, Roblox defines:

    Part1.CFrame = Part0.CFrame * C0 * Transform * C1:Inverse()

`Transform` is what an animation keyframe stores (it is Pose.CFrame). With
`rest(b) = transform * transform1` being the bone's rest joint frame and
`world(b)` its current joint frame, both in Roblox space, that rearranges to:

    T(b) = (rest(parent)^-1 * rest(b))^-1 * (world(parent)^-1 * world(b))

Reading a pose evaluates that. Writing a pose runs it backwards:

    world(b) = world(parent) * (rest(parent)^-1 * rest(b)) * T

which is why bones must be written parents-first, with a depsgraph update
between each one so the child sees its parent's new position.
"""

import json
import math

import bpy
from mathutils import Euler, Matrix, Vector

from . import rbxmath, rigspec

RIG_NAME = "__Rig"
META_NAME = "__RigMeta"
PARTS_COLLECTION = "RigBridge Parts"


class RigError(Exception):
    """Raised for problems worth reporting back to the caller verbatim."""


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------

def _is_export_rig(obj):
    """An armature carrying Roblox joint metadata, i.e. one we can export from."""
    return (
        obj.type == "ARMATURE"
        and any(b.get("is_transformable") for b in obj.data.bones)
    )


def get_rig(required=True):
    """The Roblox export rig: the one poses are read from and baked out of.

    Prefers the conventional __Rig name, but falls back to any armature carrying
    joint metadata, so a file that named it differently still works.
    """
    ao = bpy.data.objects.get(RIG_NAME)
    if ao is not None and ao.type == "ARMATURE" and _is_export_rig(ao):
        return ao

    candidates = [o for o in bpy.data.objects if _is_export_rig(o)]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        named = [o for o in candidates if o.name == RIG_NAME]
        if named:
            return named[0]
        raise RigError(
            "Several armatures carry Roblox joint metadata ({}). Rename the one "
            "to export from to '__Rig'.".format(", ".join(o.name for o in candidates))
        )

    if ao is not None and ao.type != "ARMATURE":
        raise RigError("Object {!r} exists but is not an armature.".format(RIG_NAME))
    if required:
        raise RigError(
            "No Roblox rig in the scene. Build one with build_rig(rig_type='R15'), "
            "or import one with the Rbx Animations addon first."
        )
    return None


def get_control_rigs():
    """Armatures without Roblox metadata -- the IK/FK controls an animator poses."""
    export = get_rig(required=False)
    return [
        o for o in bpy.data.objects
        if o.type == "ARMATURE" and o is not export and not _is_export_rig(o)
    ]


def resolve_armature(name=None, prefer_control=False):
    """Pick an armature by name, or work it out from what is in the scene."""
    if name:
        obj = bpy.data.objects.get(name)
        if obj is None:
            raise RigError("No object named {!r}.".format(name))
        if obj.type != "ARMATURE":
            raise RigError("{!r} is a {}, not an armature.".format(name, obj.type))
        return obj

    if prefer_control:
        controls = get_control_rigs()
        if len(controls) == 1:
            return controls[0]
        if not controls:
            # No separate control rig: pose the export rig directly.
            return get_rig()
        raise RigError(
            "Several control armatures present ({}). Pass 'armature' to say which "
            "one to pose.".format(", ".join(o.name for o in controls))
        )
    return get_rig()


def driven_bones(ao):
    """Bones whose transform is produced by constraints, not by posing them.

    Setting these has no visible effect: the constraint stack overwrites it on
    the next evaluation. Worth catching early with a clear message.
    """
    return [pb.name for pb in ao.pose.bones if pb.constraints]


def to_matrix(value):
    """Read a 4x4 out of a bone custom property.

    Blender versions disagree about what comes back here: 4.x hands over four
    row sequences, 5.x can hand over a flat run of 16 floats, and a Matrix
    assigned in the same session comes back as a Matrix. Accept all three rather
    than depending on the version.
    """
    if isinstance(value, Matrix):
        return value.copy()

    # Blender's IDPropertyArray supports the old sequence protocol without
    # exposing __iter__, so test by trying to expand rather than by hasattr.
    flat = []
    for item in value:
        try:
            row = list(item)
        except TypeError:
            flat.append(float(item))
        else:
            flat.extend(float(v) for v in row)
    if len(flat) != 16:
        raise RigError(
            "Expected a 4x4 matrix in a bone property but found {} values. The "
            "rig metadata looks damaged; rebuild or re-import the rig.".format(len(flat)))
    return Matrix([flat[0:4], flat[4:8], flat[8:12], flat[12:16]])


def from_matrix(matrix):
    """Store a 4x4 in a form every Blender version reads back the same way."""
    return [list(row) for row in matrix]


def rest_frame(bone):
    """The bone's rest joint frame in Roblox space: transform * transform1."""
    transform = to_matrix(bone["transform"])
    transform1 = to_matrix(bone["transform1"]) if "transform1" in bone else Matrix.Identity(4)
    return transform @ transform1


def nice_transform(bone):
    if "nicetransform" not in bone:
        return Matrix.Identity(4)
    return to_matrix(bone["nicetransform"])


def posable_bones(ao):
    """Pose bones that map to a Motor6D, in parents-first order."""
    out = []

    def walk(pb):
        if pb.bone.get("is_transformable"):
            out.append(pb)
        for child in pb.children:
            walk(child)

    for pb in ao.pose.bones:
        if pb.parent is None:
            walk(pb)
    return out


def ensure_pose_mode(ao):
    """Make `ao` the active object and put it in Pose mode.

    Posing an armature that is not in Pose mode does not reliably take -- pose
    bone changes and keyframe insertion both expect it, and a stray Edit mode on
    some other object blocks them outright. It is also the mode you want to be
    left in afterwards, so you can grab the rig and keep working by hand.
    """
    view_layer = bpy.context.view_layer

    # Any other mode (Edit on a mesh, Sculpt, ...) has to be left first.
    if bpy.context.mode != "OBJECT":
        try:
            bpy.ops.object.mode_set(mode="OBJECT")
        except RuntimeError:
            pass

    if ao.hide_viewport:
        ao.hide_viewport = False
    try:
        if ao.hide_get():
            ao.hide_set(False)
    except RuntimeError:
        # Object is not in the active view layer; mode_set below will say so.
        pass

    try:
        ao.select_set(True)
    except RuntimeError:
        pass
    view_layer.objects.active = ao

    if bpy.context.mode != "POSE":
        try:
            bpy.ops.object.mode_set(mode="POSE")
        except RuntimeError as exc:
            raise RigError(
                "Could not put {!r} into Pose mode ({}). If Blender is mid-"
                "operation or the rig is on a hidden collection, sort that "
                "out and retry.".format(ao.name, exc))
    return bpy.context.mode


def _check_armature_identity(ao):
    if not rbxmath.is_identity(ao.matrix_world):
        raise RigError(
            "The rig object has a non-identity transform. Roblox poses are "
            "relative to the armature, so move/rotate the bones instead, or "
            "apply the object transform first."
        )


# ---------------------------------------------------------------------------
# Reading poses
# ---------------------------------------------------------------------------

def joint_world(pb):
    """Current joint frame of a pose bone, in Roblox space."""
    return rbxmath.TO_ROBLOX @ (pb.matrix @ nice_transform(pb.bone).inverted())


def joint_transform(pb):
    """The Motor6D Transform (== Pose.CFrame) for this bone right now."""
    parent = pb.parent
    if parent is None:
        return Matrix.Identity(4)
    rest_local = rest_frame(parent.bone).inverted() @ rest_frame(pb.bone)
    cur_local = joint_world(parent).inverted() @ joint_world(pb)
    return rest_local.inverted() @ cur_local


def read_pose(ao):
    """{bone name: {"pos": [x,y,z], "rot": [rx,ry,rz] degrees}} at the current frame."""
    pose = {}
    for pb in posable_bones(ao):
        pos, rot = rbxmath.decompose(joint_transform(pb))
        pose[pb.name] = {"pos": pos, "rot": rot}
    return pose


# ---------------------------------------------------------------------------
# Writing poses
# ---------------------------------------------------------------------------

def _apply_transform(pb, target):
    """Place a pose bone so its Motor6D Transform equals `target` (Y-up matrix)."""
    parent = pb.parent
    if parent is None:
        return
    rest_local = rest_frame(parent.bone).inverted() @ rest_frame(pb.bone)
    world = joint_world(parent) @ rest_local @ target
    pb.matrix = rbxmath.TO_BLENDER @ world @ nice_transform(pb.bone)
    # The child bones we are about to touch read pb.matrix, which only reflects
    # this assignment after the depsgraph catches up.
    bpy.context.view_layer.update()


def keyed_bones(ao):
    """Names of bones that already carry keyframes in this rig's action."""
    action = get_action(ao)
    if action is None:
        return set()
    names = set()
    for fcurve in iter_fcurves(action):
        bone = _bone_from_path(fcurve.data_path)
        if bone:
            names.add(bone)
    return names


def unkeyed_pose_warning(ao, touched_names):
    """Warn when an unkeyed pose is going to be thrown away.

    A pose written without a keyframe only survives until the next depsgraph
    frame evaluation -- at which point the action snaps the bone straight back
    to its keyed value. Anything that changes the frame does it, including
    render_preview and export_animation, so `insert_keyframe=False` on a bone
    that is already animated looks like it worked and then silently undoes
    itself. Say so, rather than letting the caller chase a pose that vanished.
    """
    at_risk = sorted(set(touched_names) & keyed_bones(ao))
    if not at_risk:
        return None
    return (
        "Pose applied but NOT keyed, and these bones already have keyframes: "
        "{}. The action will overwrite them on the next frame evaluation "
        "(render_preview and export_animation both trigger one), so this pose "
        "will be lost. Pass insert_keyframe=true to make it stick.".format(
            ", ".join(at_risk))
    )


def _keyframe(pb, frame):
    for path in ("location", "scale"):
        pb.keyframe_insert(data_path=path, frame=frame, group=pb.name)
    if pb.rotation_mode == "QUATERNION":
        pb.keyframe_insert(data_path="rotation_quaternion", frame=frame, group=pb.name)
    elif pb.rotation_mode == "AXIS_ANGLE":
        pb.keyframe_insert(data_path="rotation_axis_angle", frame=frame, group=pb.name)
    else:
        pb.keyframe_insert(data_path="rotation_euler", frame=frame, group=pb.name)


def apply_pose(ao, pose, frame=None, relative=False, insert_keyframe=True):
    """Apply {bone: {pos, rot}} to the rig.

    Unlisted bones keep whatever they already have. `relative` composes the
    given transform on top of the bone's current one instead of replacing it.
    """
    _check_armature_identity(ao)
    ensure_pose_mode(ao)
    scene = bpy.context.scene
    if frame is None:
        frame = scene.frame_current
    else:
        scene.frame_set(int(frame))

    by_name = {pb.name: pb for pb in posable_bones(ao)}
    unknown = [n for n in pose if n not in by_name]
    if unknown:
        raise RigError(
            "Unknown joint(s): {}. This rig has: {}".format(
                ", ".join(sorted(unknown)), ", ".join(sorted(by_name))
            )
        )

    # Writing to a constrained bone looks like it works and then silently does
    # nothing, because the constraint stack recomputes the bone on the next
    # depsgraph update. Say so rather than letting the pose vanish.
    blocked = [n for n in pose if by_name[n].constraints]
    if blocked:
        controls = get_control_rigs()
        hint = (
            " Pose the control rig {!r} with set_controls instead.".format(
                controls[0].name)
            if len(controls) == 1 else
            " Pose the control rig with set_controls instead."
        )
        raise RigError(
            "These joints are driven by constraints, so setting them directly "
            "would be discarded: {}.{}".format(", ".join(sorted(blocked)), hint)
        )

    # Parents first, so each child sees a settled parent.
    touched = []
    for pb in posable_bones(ao):
        entry = pose.get(pb.name)
        if entry is None:
            continue
        target = rbxmath.compose(entry.get("pos", (0, 0, 0)), entry.get("rot", (0, 0, 0)))
        if relative:
            target = joint_transform(pb) @ target
        _apply_transform(pb, target)
        touched.append(pb)

    if insert_keyframe:
        for pb in touched:
            _keyframe(pb, frame)
    return [pb.name for pb in touched]


def clear_pose(ao, frame=None, insert_keyframe=True, bones=None):
    """Reset joints to their rest transform."""
    names = bones if bones is not None else [pb.name for pb in posable_bones(ao)]
    pose = {n: {"pos": [0, 0, 0], "rot": [0, 0, 0]} for n in names}
    return apply_pose(ao, pose, frame=frame, insert_keyframe=insert_keyframe)


def clear_controls(ao, frame=None, insert_keyframe=True, bones=None):
    """Reset control bones to rest: identity rotation, no offset.

    The export-rig version of this is useless on an IK file, where every joint
    is constraint-driven and so refuses to be written. Clearing the controls is
    what the caller actually meant.
    """
    names = bones if bones is not None else [pb.name for pb in ao.pose.bones]
    reset = {n: {"rot": [0, 0, 0], "loc": [0, 0, 0]} for n in names}
    return apply_controls(ao, reset, frame=frame, insert_keyframe=insert_keyframe)


# ---------------------------------------------------------------------------
# Control rigs
#
# An IK rig is two armatures: control bones an animator grabs, and an export rig
# driven from them by constraints. Poses have to be authored on the controls --
# writing to a constrained bone is overwritten the moment the depsgraph runs.
#
# Control bones carry no Roblox metadata, so these work in plain Blender terms:
# bone-local rotation and location, exactly what the transform panel shows.
# ---------------------------------------------------------------------------

def _control_rotation(pb):
    """Bone rotation as XYZ euler degrees, whatever its rotation mode."""
    if pb.rotation_mode == "QUATERNION":
        euler = pb.rotation_quaternion.to_euler("XYZ")
    elif pb.rotation_mode == "AXIS_ANGLE":
        aa = pb.rotation_axis_angle
        euler = Matrix.Rotation(aa[0], 4, Vector(aa[1:4]).normalized()).to_euler("XYZ")
    else:
        euler = pb.rotation_euler
    return [round(math.degrees(a), 4) for a in euler]


def _set_control_rotation(pb, degrees):
    radians = [math.radians(float(a)) for a in degrees]
    if pb.rotation_mode == "QUATERNION":
        pb.rotation_quaternion = Euler(radians, "XYZ").to_quaternion()
    elif pb.rotation_mode == "AXIS_ANGLE":
        quat = Euler(radians, "XYZ").to_quaternion()
        axis, angle = quat.to_axis_angle()
        pb.rotation_axis_angle = [angle, axis.x, axis.y, axis.z]
    else:
        pb.rotation_euler = Euler(radians, pb.rotation_mode)


def read_controls(ao, selected_only=False):
    """Every control bone's local rotation and location."""
    out = {}
    for pb in ao.pose.bones:
        if selected_only and not pb.bone.select:
            continue
        out[pb.name] = {
            "rot": _control_rotation(pb),
            "loc": [round(v, 5) for v in pb.location],
            "rot_mode": pb.rotation_mode,
            "parent": pb.parent.name if pb.parent else None,
            "constraints": [c.type for c in pb.constraints],
        }
    return out


def apply_controls(ao, bones, frame=None, relative=False, insert_keyframe=True):
    """Pose control bones. `bones` maps name -> {rot: [x,y,z] deg, loc: [x,y,z]}."""
    ensure_pose_mode(ao)
    scene = bpy.context.scene
    if frame is None:
        frame = scene.frame_current
    else:
        scene.frame_set(int(frame))

    by_name = {pb.name: pb for pb in ao.pose.bones}
    unknown = [n for n in bones if n not in by_name]
    if unknown:
        raise RigError(
            "{!r} has no bone(s): {}. It has: {}".format(
                ao.name, ", ".join(sorted(unknown)), ", ".join(sorted(by_name)))
        )

    touched = []
    for name, entry in bones.items():
        pb = by_name[name]
        if "rot" in entry:
            rot = list(entry["rot"])
            if relative:
                rot = [a + b for a, b in zip(_control_rotation(pb), rot)]
            _set_control_rotation(pb, rot)
        if "loc" in entry:
            loc = Vector(entry["loc"])
            pb.location = pb.location + loc if relative else loc
        touched.append(pb)

    bpy.context.view_layer.update()

    if insert_keyframe:
        for pb in touched:
            _keyframe(pb, frame)
    return [pb.name for pb in touched]


# ---------------------------------------------------------------------------
# Keyframe bookkeeping
# ---------------------------------------------------------------------------

def fcurve_collections(action):
    """Yield every fcurves collection in an action, across Blender versions.

    Blender 4.4 replaced the flat `action.fcurves` with slotted actions, where
    curves live under layers > strips > channelbags. 4.1 has only the flat list,
    5.x has only the nested one, and the versions in between have both. Yielding
    the collections themselves (rather than the curves) keeps .remove() working
    for callers that need to delete curves.
    """
    legacy = getattr(action, "fcurves", None)
    if legacy is not None:
        yield legacy
        return
    for layer in getattr(action, "layers", []):
        for strip in getattr(layer, "strips", []):
            bags = getattr(strip, "channelbags", None)
            if bags is None:
                # Older slotted builds expose channelbag(slot) instead.
                for slot in getattr(action, "slots", []):
                    bag = strip.channelbag(slot)
                    if bag is not None:
                        yield bag.fcurves
                continue
            for bag in bags:
                yield bag.fcurves


def iter_fcurves(action):
    for collection in fcurve_collections(action):
        for fcurve in collection:
            yield fcurve


def get_action(ao):
    return ao.animation_data.action if ao.animation_data else None


def keyframe_numbers(ao):
    """Sorted list of frames that carry at least one key, with the bones on each."""
    action = get_action(ao)
    if action is None:
        return []
    frames = {}
    for fcurve in iter_fcurves(action):
        bone = _bone_from_path(fcurve.data_path)
        for kp in fcurve.keyframe_points:
            f = int(round(kp.co[0]))
            frames.setdefault(f, set()).add(bone)
    return [
        {"frame": f, "bones": sorted(b for b in frames[f] if b)}
        for f in sorted(frames)
    ]


def _bone_from_path(data_path):
    if not data_path.startswith('pose.bones["'):
        return None
    rest = data_path[len('pose.bones["'):]
    end = rest.find('"]')
    return rest[:end] if end != -1 else None


def delete_keyframes(ao, frames, bones=None):
    action = get_action(ao)
    if action is None:
        return 0
    wanted = {int(f) for f in frames}
    removed = 0
    for collection in fcurve_collections(action):
        for fcurve in list(collection):
            bone = _bone_from_path(fcurve.data_path)
            if bones is not None and bone not in bones:
                continue
            for kp in list(fcurve.keyframe_points):
                if int(round(kp.co[0])) in wanted:
                    fcurve.keyframe_points.remove(kp)
                    removed += 1
            if not fcurve.keyframe_points:
                collection.remove(fcurve)
    return removed


def set_interpolation(ao, interpolation="BEZIER", easing="AUTO", frames=None, bones=None):
    action = get_action(ao)
    if action is None:
        return 0
    wanted = {int(f) for f in frames} if frames else None
    changed = 0
    for fcurve in iter_fcurves(action):
        bone = _bone_from_path(fcurve.data_path)
        if bones is not None and bone not in bones:
            continue
        for kp in fcurve.keyframe_points:
            if wanted is not None and int(round(kp.co[0])) not in wanted:
                continue
            kp.interpolation = interpolation
            kp.easing = easing
            changed += 1
    return changed


# ---------------------------------------------------------------------------
# Rig construction
# ---------------------------------------------------------------------------

def _clear_existing():
    for name in (RIG_NAME, META_NAME):
        obj = bpy.data.objects.get(name)
        if obj:
            bpy.data.objects.remove(obj, do_unlink=True)
    coll = bpy.data.collections.get(PARTS_COLLECTION)
    if coll:
        for obj in list(coll.objects):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.collections.remove(coll)


def _make_part(name, size, cframe, collection):
    """A box standing in for a Roblox part, positioned at its rest CFrame."""
    mesh = bpy.data.meshes.new(name)
    sx, sy, sz = (s / 2.0 for s in size)
    verts = [
        (-sx, -sy, -sz), (sx, -sy, -sz), (sx, sy, -sz), (-sx, sy, -sz),
        (-sx, -sy, sz), (sx, -sy, sz), (sx, sy, sz), (-sx, sy, sz),
    ]
    faces = [
        (0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1),
        (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0),
    ]
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    obj.matrix_world = rbxmath.TO_BLENDER @ rbxmath.cf_to_mat(cframe)
    collection.objects.link(obj)
    return obj


def _link_to_bone(obj, ao, bone_name):
    for c in [c for c in obj.constraints if c.type == "CHILD_OF"]:
        obj.constraints.remove(c)
    con = obj.constraints.new(type="CHILD_OF")
    con.target = ao
    con.subtarget = bone_name
    con.inverse_matrix = (ao.matrix_world @ ao.pose.bones[bone_name].matrix).inverted()


def build_rig(rig_type="R15", rigging="NICE"):
    """Create proxy parts, metadata and an armature for a stock R6/R15 rig.

    `rigging`: NICE points each bone at its child joint so the skeleton reads
    like a skeleton; RAW keeps every bone on the raw joint axes.
    """
    rig_type = rig_type.upper()
    if rig_type not in rigspec.RIGS:
        raise RigError("Unknown rig type {!r}; expected R6 or R15.".format(rig_type))

    problems = rigspec.verify(rigspec.RIGS[rig_type])
    if problems:
        raise RigError("Built-in {} spec is inconsistent: {}".format(rig_type, problems[0]))

    meta = rigspec.build_rigmeta(rig_type)
    spec = rigspec.RIGS[rig_type]
    parts = [
        {"name": name, "size": part["size"], "cframe": part["cframe"]}
        for name, part in spec.items()
    ]
    return build_rig_from_meta(meta, rig_type=rig_type, parts=parts, rigging=rigging)


def build_rig_from_meta(meta, rig_type="custom", parts=None, rigging="NICE"):
    """Create proxy parts, metadata and an armature from a __RigMeta tree."""
    if bpy.context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    _clear_existing()

    parts = parts or []
    coll = bpy.data.collections.new(PARTS_COLLECTION)
    bpy.context.scene.collection.children.link(coll)
    for part in parts:
        _make_part(part["name"], part.get("size", (1, 1, 1)), part["cframe"], coll)

    meta_obj = bpy.data.objects.new(META_NAME, None)
    meta_obj["RigMeta"] = json.dumps(meta)
    meta_obj["RigType"] = rig_type
    bpy.context.scene.collection.objects.link(meta_obj)
    meta_obj.hide_viewport = True

    ao = _build_armature(meta["rig"], rigging)
    ao["RigType"] = rig_type

    for part in parts:
        obj = bpy.data.objects.get(part["name"])
        if obj and part["name"] in ao.pose.bones:
            _link_to_bone(obj, ao, part["name"])

    return {
        "rig_type": rig_type,
        "parts": len(parts),
        "joints": [pb.name for pb in posable_bones(ao)],
    }


def _build_armature(root_node, rigging):
    arm_data = bpy.data.armatures.new("__RigArm")
    arm_data.show_axes = True
    arm_data.show_names = True
    ao = bpy.data.objects.new(RIG_NAME, arm_data)
    ao.show_in_front = True
    bpy.context.scene.collection.objects.link(ao)

    bpy.context.view_layer.objects.active = ao
    ao.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        _add_edit_bone(ao, root_node, None, rigging)
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    return ao


def _add_edit_bone(ao, node, parent, rigging):
    """Create one edit bone, then recurse. Mirrors the __RigMeta bone layout."""
    eb = ao.data.edit_bones.new(node["jname"])
    transform = rbxmath.cf_to_mat(node["transform"])
    eb["transform"] = from_matrix(transform)

    # Direction the part's own +Y points, in Blender space -- used for roll so
    # the bone's local axes line up with the Roblox part's axes.
    part_mat = rbxmath.TO_BLENDER @ transform
    roll_dir = part_mat.to_3x3().to_4x4() @ Vector((0, 0, 1))

    is_root = "jointtransform0" not in node
    if is_root:
        eb["transform0"] = from_matrix(Matrix.Identity(4))
        eb["transform1"] = from_matrix(Matrix.Identity(4))
        joint_mat = part_mat
        eb.head = joint_mat.to_translation()
        eb.tail = joint_mat @ Vector((0, 0.01, 0))
        eb.hide_select = True
    else:
        c0 = rbxmath.cf_to_mat(node["jointtransform0"])
        c1 = rbxmath.cf_to_mat(node["jointtransform1"])
        eb["transform0"] = from_matrix(c0)
        eb["transform1"] = from_matrix(c1)
        eb["is_transformable"] = True
        eb.parent = parent
        joint_mat = rbxmath.TO_BLENDER @ (transform @ c1)
        eb.head = joint_mat.to_translation()
        eb.tail = (joint_mat @ Vector((0, 0.25, 0)))

        if rigging == "NICE":
            _point_at_child(eb, node, joint_mat)

    eb.align_roll(roll_dir)

    # How far the display-friendly bone sits from the true joint frame; undone
    # on every pose read/write.
    eb["nicetransform"] = from_matrix(joint_mat.inverted() @ eb.matrix)

    name = eb.name
    for child in node["children"]:
        _add_edit_bone(ao, child, ao.data.edit_bones[name], rigging)


def _point_at_child(eb, node, joint_mat):
    """Aim a bone at its single child joint; leave forks and tips alone."""
    if len(node["children"]) != 1:
        # A tip (hand, foot, head) or a fork (torso) -- stub it away from the
        # parent so it stays visible without implying a direction.
        return
    child = node["children"][0]
    child_joint = rbxmath.TO_BLENDER @ (
        rbxmath.cf_to_mat(child["transform"]) @ rbxmath.cf_to_mat(child["jointtransform1"])
    )
    target = child_joint.to_translation()
    if (target - eb.head).length > 0.01:
        eb.tail = target


# ---------------------------------------------------------------------------
# Timeline
# ---------------------------------------------------------------------------

def set_timeline(start=None, end=None, fps=None):
    scene = bpy.context.scene
    if start is not None:
        scene.frame_start = int(start)
    if end is not None:
        scene.frame_end = int(end)
    if fps is not None:
        scene.render.fps = int(fps)
        scene.render.fps_base = 1.0
    return {
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "fps": scene.render.fps,
        "frame_current": scene.frame_current,
    }

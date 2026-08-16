"""The commands the bridge exposes. Every one of these runs on Blender's main
thread -- server.py takes care of getting them there.

Handlers return plain JSON-serialisable dicts. Raising is fine; the server turns
exceptions into an error response with the traceback, which is usually more
useful to Claude than a swallowed failure.
"""

import io
import os
import sys
import json
import contextlib

import bpy

from . import export, preview, rbxmath, rig, rigspec

_LEFT_RIGHT = [
    ("Left Arm", "Right Arm"), ("Left Leg", "Right Leg"),
    ("LeftUpperArm", "RightUpperArm"), ("LeftLowerArm", "RightLowerArm"),
    ("LeftHand", "RightHand"),
    ("LeftUpperLeg", "RightUpperLeg"), ("LeftLowerLeg", "RightLowerLeg"),
    ("LeftFoot", "RightFoot"),
]

HANDLERS = {}


def command(name):
    def wrap(fn):
        HANDLERS[name] = fn
        return fn
    return wrap


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

@command("ping")
def _ping(**_):
    return {
        "ok": True,
        "blender": bpy.app.version_string,
        "file": bpy.data.filepath or "(unsaved)",
    }


@command("scene_info")
def _scene_info(**_):
    scene = bpy.context.scene
    ao = rig.get_rig(required=False)
    info = {
        "blender": bpy.app.version_string,
        "file": bpy.data.filepath or "(unsaved)",
        "mode": bpy.context.mode,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_current": scene.frame_current,
        "fps": scene.render.fps / scene.render.fps_base,
        "objects": [o.name for o in scene.objects if not o.name.startswith("__")],
        "has_rig": ao is not None,
    }
    if ao is not None:
        info["rig_type"] = ao.get("RigType", "imported")
        info["joints"] = [pb.name for pb in rig.posable_bones(ao)]
        info["keyframed_frames"] = [k["frame"] for k in rig.keyframe_numbers(ao)]
    return info


@command("list_rigs")
def _list_rigs(**_):
    """Which armatures are present and what each one is for."""
    # Not named `export`: that shadows the imported export module for the whole
    # function, so anything added here later cannot reach it.
    export_rig = rig.get_rig(required=False)
    controls = rig.get_control_rigs()
    out = {
        "export_rig": None,
        "control_rigs": [],
        "note": (
            "Poses are authored on a control rig and read/exported from the "
            "export rig. If they are the same armature, pose it directly."
        ),
    }
    if export_rig is not None:
        out["export_rig"] = {
            "name": export_rig.name,
            "joints": [pb.name for pb in rig.posable_bones(export_rig)],
            "driven_by_constraints": rig.driven_bones(export_rig),
        }
    for ao in controls:
        out["control_rigs"].append({
            "name": ao.name,
            "bones": [pb.name for pb in ao.pose.bones],
            "ik_bones": [pb.name for pb in ao.pose.bones
                         if any(c.type == "IK" for c in pb.constraints)],
        })
    return out


@command("get_controls")
def _get_controls(armature=None, frame=None, selected_only=False, **_):
    ao = rig.resolve_armature(armature, prefer_control=True)
    scene = bpy.context.scene
    restore = scene.frame_current
    if frame is not None:
        scene.frame_set(int(frame))
    try:
        controls = rig.read_controls(ao, selected_only=selected_only)
    finally:
        if frame is not None:
            scene.frame_set(restore)
    return {
        "armature": ao.name,
        "frame": int(frame) if frame is not None else restore,
        "controls": controls,
    }


@command("set_controls")
def _set_controls(bones=None, armature=None, frame=None, relative=False,
                  insert_keyframe=True, **_):
    if not bones:
        raise rig.RigError("set_controls needs a 'bones' mapping of name -> {rot, loc}.")
    ao = rig.resolve_armature(armature, prefer_control=True)
    touched = rig.apply_controls(
        ao, bones, frame=frame, relative=relative, insert_keyframe=insert_keyframe)
    out = {
        "armature": ao.name,
        "frame": bpy.context.scene.frame_current,
        "applied": touched,
        "keyframed": bool(insert_keyframe),
    }
    if not insert_keyframe:
        warning = rig.unkeyed_pose_warning(ao, touched)
        if warning:
            out["warning"] = warning
    return out


@command("rig_info")
def _rig_info(**_):
    ao = rig.get_rig()
    bones = []
    for pb in ao.pose.bones:
        bones.append({
            "name": pb.name,
            "parent": pb.parent.name if pb.parent else None,
            "posable": bool(pb.bone.get("is_transformable")),
        })
    return {
        "rig_type": ao.get("RigType", "imported"),
        "bones": bones,
        "joints": [pb.name for pb in rig.posable_bones(ao)],
        "keyframes": rig.keyframe_numbers(ao),
    }


# ---------------------------------------------------------------------------
# Rig construction
# ---------------------------------------------------------------------------

@command("build_rig")
def _build_rig(rig_type="R15", rigging="NICE", **_):
    result = rig.build_rig(rig_type=rig_type, rigging=rigging)
    result["note"] = (
        "Stock {} proportions. For a character with custom body parts, dump the "
        "real rig from Studio and pass it to build_rig_from_parts.".format(
            result["rig_type"])
    )
    return result


@command("build_rig_from_parts")
def _build_rig_from_parts(parts=None, rig_type="custom", rigging="NICE", **_):
    """Build from live Studio data (see studio/dump_rig.luau)."""
    if not parts:
        raise rig.RigError("build_rig_from_parts needs a 'parts' list.")
    meta = rigspec.rigmeta_from_parts(parts)
    return rig.build_rig_from_meta(meta, rig_type=rig_type, parts=parts, rigging=rigging)


# ---------------------------------------------------------------------------
# Posing
# ---------------------------------------------------------------------------

@command("get_pose")
def _get_pose(frame=None, **_):
    ao = rig.get_rig()
    scene = bpy.context.scene
    restore = scene.frame_current
    if frame is not None:
        scene.frame_set(int(frame))
    try:
        pose = rig.read_pose(ao)
    finally:
        if frame is not None:
            scene.frame_set(restore)
    non_rest = {k: v for k, v in pose.items()
                if v["rot"] != [0, 0, 0] or v["pos"] != [0, 0, 0]}
    return {
        "frame": int(frame) if frame is not None else restore,
        "pose": pose,
        "posed_joints": sorted(non_rest),
    }


@command("set_pose")
def _set_pose(pose=None, frame=None, relative=False, insert_keyframe=True, **_):
    ao = rig.get_rig()
    if not pose:
        raise rig.RigError("set_pose needs a 'pose' mapping of joint -> {rot, pos}.")
    touched = rig.apply_pose(
        ao, pose, frame=frame, relative=relative, insert_keyframe=insert_keyframe)
    out = {
        "frame": bpy.context.scene.frame_current,
        "applied": touched,
        "keyframed": bool(insert_keyframe),
    }
    if not insert_keyframe:
        warning = rig.unkeyed_pose_warning(ao, touched)
        if warning:
            out["warning"] = warning
    return out


@command("clear_pose")
def _clear_pose(frame=None, bones=None, armature=None, insert_keyframe=True, **_):
    """Reset to rest, on whichever rig is actually posable.

    On an IK file every export-rig joint is constraint-driven, so clearing the
    export rig raises and there is nothing the caller can do about it. The pose
    lives on the controls, so clear those instead -- matching where set_controls
    already writes.
    """
    ao = rig.resolve_armature(armature, prefer_control=True)
    export_rig = rig.get_rig(required=False)
    if export_rig is not None and ao.name == export_rig.name and rig.driven_bones(ao):
        controls = rig.get_control_rigs()
        if len(controls) == 1:
            ao = controls[0]
        elif controls:
            raise rig.RigError(
                "{!r} is driven by constraints so clearing it would be discarded, "
                "and there are several control rigs ({}). Pass 'armature' to say "
                "which to clear.".format(ao.name, ", ".join(o.name for o in controls)))

    is_export = export_rig is not None and ao.name == export_rig.name
    clear = rig.clear_pose if is_export else rig.clear_controls
    touched = clear(ao, frame=frame, bones=bones, insert_keyframe=insert_keyframe)
    out = {
        "armature": ao.name,
        "frame": bpy.context.scene.frame_current,
        "cleared": touched,
    }
    if not insert_keyframe:
        warning = rig.unkeyed_pose_warning(ao, touched)
        if warning:
            out["warning"] = warning
    return out


@command("copy_pose")
def _copy_pose(from_frame=None, to_frames=None, **_):
    ao = rig.get_rig()
    if from_frame is None or not to_frames:
        raise rig.RigError("copy_pose needs 'from_frame' and 'to_frames'.")
    scene = bpy.context.scene
    scene.frame_set(int(from_frame))
    source = rig.read_pose(ao)
    for target in to_frames:
        rig.apply_pose(ao, source, frame=int(target), insert_keyframe=True)
    return {"copied_from": int(from_frame), "copied_to": [int(f) for f in to_frames]}


@command("mirror_pose")
def _mirror_pose(frame=None, to_frame=None, **_):
    """Mirror left/right across the character's centre line."""
    ao = rig.get_rig()
    scene = bpy.context.scene
    if frame is not None:
        scene.frame_set(int(frame))
    source = rig.read_pose(ao)

    swap = {}
    for a, b in _LEFT_RIGHT:
        swap[a] = b
        swap[b] = a

    mirrored = {}
    for name, entry in source.items():
        target_name = swap.get(name, name)
        px, py, pz = entry["pos"]
        rx, ry, rz = entry["rot"]
        # Reflecting through the YZ plane flips X translation, and flips the
        # sign of the two rotation components that carry X out of plane.
        mirrored[target_name] = {"pos": [-px, py, pz], "rot": [rx, -ry, -rz]}

    dest = int(to_frame) if to_frame is not None else scene.frame_current
    rig.apply_pose(ao, mirrored, frame=dest, insert_keyframe=True)
    return {"frame": dest, "mirrored": sorted(mirrored)}


# ---------------------------------------------------------------------------
# Timeline / keyframes
# ---------------------------------------------------------------------------

@command("set_timeline")
def _set_timeline(start=None, end=None, fps=None, **_):
    return rig.set_timeline(start=start, end=end, fps=fps)


@command("set_frame")
def _set_frame(frame=0, **_):
    bpy.context.scene.frame_set(int(frame))
    return {"frame": bpy.context.scene.frame_current}


def _keyed_armatures(armature=None):
    """Armatures worth reporting keys for.

    With an IK setup the keys live on the control rig, not the export rig, so
    asking about "the rig" has to mean both unless told otherwise.
    """
    if armature:
        return [rig.resolve_armature(armature)]
    seen, out = set(), []
    for ao in [rig.get_rig(required=False)] + rig.get_control_rigs():
        if ao is not None and ao.name not in seen:
            seen.add(ao.name)
            out.append(ao)
    if not out:
        raise rig.RigError("No armatures in the scene.")
    return out


@command("list_keyframes")
def _list_keyframes(armature=None, **_):
    return {
        "armatures": [
            {"name": ao.name, "keyframes": rig.keyframe_numbers(ao)}
            for ao in _keyed_armatures(armature)
        ]
    }


@command("delete_keyframes")
def _delete_keyframes(frames=None, bones=None, armature=None, **_):
    if not frames:
        raise rig.RigError("delete_keyframes needs 'frames'.")
    out = []
    for ao in _keyed_armatures(armature):
        removed = rig.delete_keyframes(ao, frames, bones=bones)
        out.append({
            "name": ao.name,
            "removed_keys": removed,
            "remaining": rig.keyframe_numbers(ao),
        })
    return {"armatures": out}


@command("set_interpolation")
def _set_interpolation(interpolation="BEZIER", easing="AUTO", frames=None,
                       bones=None, armature=None, **_):
    out = []
    for ao in _keyed_armatures(armature):
        changed = rig.set_interpolation(
            ao, interpolation=interpolation, easing=easing, frames=frames, bones=bones)
        out.append({"name": ao.name, "changed_keys": changed})
    return {"armatures": out}


# ---------------------------------------------------------------------------
# Looking at it
# ---------------------------------------------------------------------------

@command("render_preview")
def _render_preview(frames=None, angle="three_quarter", size=480, zoom=1.0,
                    show_floor=True, isolate_rig=True, textured=False, **_):
    ao = rig.get_rig()
    shots = preview.render_frames(
        ao, frames or [], angle=angle, size=size, zoom=zoom,
        show_floor=show_floor, isolate_rig=isolate_rig, textured=textured)
    return {"angle": angle, "shots": shots, "textured": bool(textured)}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

@command("export_animation")
def _export_animation(name="RigBridgeAnimation", priority="Action", looped=False,
                      frame_start=None, frame_end=None, step=None,
                      formats=None, save_path=None, **_):
    ao = rig.get_rig()
    formats = formats or ["luau", "payload"]
    baked = export.bake(ao, frame_start=frame_start, frame_end=frame_end, step=step)

    slide = export.translation_report(baked)
    result = {
        "name": name,
        "keyframes": len(baked["kfs"]),
        "duration": round(baked["t"], 4),
        "fps": baked["fps"],
        "frame_range": [baked["frame_start"], baked["frame_end"]],
        "joint_slide_studs": slide,
    }
    warning = export.slide_warning(slide)
    if warning:
        result["warning"] = warning
    if "payload" in formats:
        result["payload"] = export.to_payload(baked)
    if "luau" in formats:
        result["luau"] = export.to_luau(
            ao, baked, name=name, priority=priority, looped=looped)
    if "rbxmx" in formats:
        xml = export.to_rbxmx(ao, baked, name=name, priority=priority, looped=looped)
        if save_path:
            # Writing into a folder that does not exist yet is the common case
            # (exports/ is not in the repo), and failing on it just makes the
            # caller run mkdir and ask again.
            parent = os.path.dirname(os.path.abspath(save_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(save_path, "w", encoding="utf-8") as fh:
                fh.write(xml)
            result["saved_to"] = save_path
        else:
            result["rbxmx"] = xml
    return result


# ---------------------------------------------------------------------------
# Escape hatches
# ---------------------------------------------------------------------------

@command("run_python")
def _run_python(code=None, **_):
    if not code:
        raise rig.RigError("run_python needs 'code'.")
    modules = {"rig": rig, "export": export, "preview": preview,
               "rigspec": rigspec, "rbxmath": rbxmath}
    namespace = dict(modules)
    namespace["bpy"] = bpy

    # These are documented as "in scope", which reads as importable -- so make
    # `import rig` work too, rather than failing with ModuleNotFoundError on
    # something the docs say is available. Registered only for the duration of
    # the call so bare names like `rig` do not shadow anything afterwards.
    saved = {name: sys.modules.get(name) for name in modules}
    sys.modules.update(modules)
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            exec(compile(code, "<rigbridge>", "exec"), namespace)
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
    out = {"stdout": buffer.getvalue()}
    if "result" in namespace:
        try:
            json.dumps(namespace["result"])
            out["result"] = namespace["result"]
        except TypeError:
            out["result"] = repr(namespace["result"])
    return out


@command("save_file")
def _save_file(path=None, **_):
    if path:
        bpy.ops.wm.save_as_mainfile(filepath=path)
    elif bpy.data.filepath:
        bpy.ops.wm.save_mainfile()
    else:
        raise rig.RigError("This .blend has never been saved; pass a 'path'.")
    return {"saved": bpy.data.filepath}


@command("list_commands")
def _list_commands(**_):
    return {"commands": sorted(HANDLERS)}

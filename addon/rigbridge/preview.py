"""Viewport renders of the posed rig, returned as PNGs.

This is the feedback half of the bridge. Without it Claude is animating blind
and can only reason about numbers; with it, it can look at the pose it just made
and notice that the elbow bends the wrong way.

Three things make these renders actually readable:

  * The HumanoidRootPart is hidden. It is invisible in Roblox anyway, and being
    a 2x2x1 block sitting inside the torso it otherwise swallows the whole
    silhouette.
  * Limbs are colour-coded, left cool and right warm, so a pose can be read at a
    glance instead of guessed at from a uniform grey blob.
  * A ground plane, because foot placement in a walk cycle is meaningless
    without a floor to place them against.

Renders go through bpy.ops.render.opengl (Workbench), which is fast and needs no
lighting setup.
"""

import base64
import os
import tempfile

import bpy
from mathutils import Vector

CAM_NAME = "__RigBridgeCam"
FLOOR_NAME = "__RigBridgeFloor"
HIDDEN_PARTS = {"HumanoidRootPart"}

# Camera direction (Blender space: X right, Y forward, Z up) per named angle.
#
# A Roblox character at an identity CFrame faces its LookVector, (0, 0, -1).
# The Y-up -> Z-up conversion sends Roblox -Z to Blender +Y, so the character
# faces Blender +Y and a camera that wants to see its face has to stand on the
# +Y side of it.
ANGLES = {
    "front": Vector((0, 1, 0)),
    "back": Vector((0, -1, 0)),
    "left": Vector((-1, 0, 0)),
    "right": Vector((1, 0, 0)),
    "three_quarter": Vector((-0.75, 1, 0.25)),
    "three_quarter_right": Vector((0.75, 1, 0.25)),
    "top": Vector((0, 0.001, 1)),
}

# Left cool, right warm, centre neutral, and arms held apart from legs -- so a
# glance tells you which limb is which. Tips are darker than the limb above them
# so hands and feet read separately from forearms and shins.
_LEFT_ARM = (0.24, 0.46, 0.86, 1.0)
_LEFT_HAND = (0.13, 0.28, 0.62, 1.0)
_LEFT_LEG = (0.16, 0.62, 0.60, 1.0)
_LEFT_FOOT = (0.08, 0.40, 0.39, 1.0)
_RIGHT_ARM = (0.93, 0.50, 0.16, 1.0)
_RIGHT_HAND = (0.68, 0.33, 0.07, 1.0)
_RIGHT_LEG = (0.82, 0.26, 0.31, 1.0)
_RIGHT_FOOT = (0.56, 0.14, 0.19, 1.0)
_BODY = (0.80, 0.80, 0.82, 1.0)
_HEAD = (0.95, 0.88, 0.62, 1.0)

PART_COLORS = {
    "Head": _HEAD,
    "UpperTorso": _BODY, "LowerTorso": _BODY, "Torso": _BODY,
    "LeftUpperArm": _LEFT_ARM, "LeftLowerArm": _LEFT_ARM, "LeftHand": _LEFT_HAND,
    "LeftUpperLeg": _LEFT_LEG, "LeftLowerLeg": _LEFT_LEG, "LeftFoot": _LEFT_FOOT,
    "RightUpperArm": _RIGHT_ARM, "RightLowerArm": _RIGHT_ARM, "RightHand": _RIGHT_HAND,
    "RightUpperLeg": _RIGHT_LEG, "RightLowerLeg": _RIGHT_LEG, "RightFoot": _RIGHT_FOOT,
    "Left Arm": _LEFT_ARM, "Left Leg": _LEFT_LEG,
    "Right Arm": _RIGHT_ARM, "Right Leg": _RIGHT_LEG,
}


def _part_objects(ao):
    """Proxy meshes driven by the rig, excluding the ones we never draw."""
    names = {pb.name for pb in ao.pose.bones}
    return [
        obj for obj in bpy.context.scene.objects
        if obj.type == "MESH" and obj.name in names and obj.name not in HIDDEN_PARTS
    ]


def _apply_colors(objects):
    for obj in objects:
        obj.color = PART_COLORS.get(obj.name, _BODY)


def _rig_bounds(ao, objects):
    """World-space bounds of the visible parts, falling back to the bones."""
    points = []
    for obj in objects:
        for corner in obj.bound_box:
            points.append(obj.matrix_world @ Vector(corner))
    if not points:
        for pb in ao.pose.bones:
            points.append(ao.matrix_world @ pb.head)
            points.append(ao.matrix_world @ pb.tail)
    if not points:
        return Vector((0, 0, 1.5)), 6.0
    lo = Vector([min(p[i] for p in points) for i in range(3)])
    hi = Vector([max(p[i] for p in points) for i in range(3)])
    centre = (lo + hi) / 2.0
    # Frame on the largest dimension so a wide pose (arms out) still fits.
    size = max(max(hi - lo), 1.0)
    return centre, size


def _set_hidden(obj, hidden):
    """Hide an object from the preview.

    bpy.ops.render.opengl draws through the viewport pipeline, so it honours
    viewport visibility and ignores hide_render completely. Setting only
    hide_render silently does nothing -- which is how Blender's default cube
    ends up standing in the middle of every preview. Set both, and restore both.
    """
    obj.hide_viewport = hidden
    obj.hide_render = hidden


def _visibility_of(obj):
    return (obj.hide_viewport, obj.hide_render)


def _restore_visibility(obj, state):
    obj.hide_viewport, obj.hide_render = state


def _ensure_floor(centre, size, enabled):
    floor = bpy.data.objects.get(FLOOR_NAME)
    if not enabled:
        if floor:
            _set_hidden(floor, True)
        return None
    if floor is None:
        mesh = bpy.data.meshes.new(FLOOR_NAME)
        mesh.from_pydata(
            [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
        mesh.update()
        floor = bpy.data.objects.new(FLOOR_NAME, mesh)
        bpy.context.scene.collection.objects.link(floor)

    # A pad scaled to the character, not an infinite plane. Big enough to catch
    # the shadow and show where the feet land, small enough that its edges stay
    # in frame so it reads as ground rather than as a backdrop.
    extent = max(size * 1.1, 3.0)
    floor.scale = (extent, extent, 1.0)
    floor.color = (0.44, 0.45, 0.49, 1.0)
    _set_hidden(floor, False)
    # Roblox characters stand on y=0, which is z=0 in Blender.
    floor.location = (centre.x, centre.y, 0.0)
    return floor


def _ensure_camera(centre, size, angle, zoom):
    cam = bpy.data.objects.get(CAM_NAME)
    if cam is None:
        cam_data = bpy.data.cameras.new(CAM_NAME)
        cam = bpy.data.objects.new(CAM_NAME, cam_data)
        bpy.context.scene.collection.objects.link(cam)

    direction = ANGLES.get(angle)
    if direction is None:
        raise ValueError("Unknown camera angle {!r}. Options: {}".format(
            angle, ", ".join(sorted(ANGLES))))

    # Orthographic keeps limb lengths honest between frames, which matters when
    # comparing two poses side by side.
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = size * 1.35 / max(zoom, 0.01)
    cam.location = centre + direction.normalized() * (size * 4.0)
    cam.rotation_euler = (cam.location - centre).to_track_quat("Z", "Y").to_euler()
    return cam


def _isolate(ao, enabled):
    """Hide everything that is not the rig, and remember what to put back.

    Blender's startup scene ships a cube sitting at the origin, which otherwise
    turns up in every preview looking like part of the character. Rather than
    delete objects out of the user's scene, hide them for the duration of the
    render.
    """
    if not enabled:
        return {}
    keep = {pb.name for pb in ao.pose.bones} | {CAM_NAME, FLOOR_NAME, ao.name}
    hidden = {}
    for obj in bpy.context.scene.objects:
        if obj.name in keep or obj.type in {"CAMERA", "LIGHT"}:
            continue
        hidden[obj.name] = _visibility_of(obj)
        _set_hidden(obj, True)
    return hidden


def render_frames(ao, frames, angle="three_quarter", size=480, zoom=1.0,
                  show_floor=True, isolate_rig=True, textured=False, max_frames=8):
    """Render the rig at each frame. Returns [{frame, png_base64}].

    `textured` draws the real materials instead of flat per-part colours. The
    default is off because solid colours make limbs easier to tell apart, but a
    symmetrical blocky character gives no clue which way it is facing -- the
    face texture is the only thing that does, so turn this on to check facing.
    """
    if not frames:
        frames = [bpy.context.scene.frame_current]
    frames = [int(f) for f in frames][:max_frames]

    scene = bpy.context.scene
    render = scene.render
    shading = scene.display.shading

    objects = _part_objects(ao)
    _apply_colors(objects)

    # Bounds over every frame we are about to draw, so the camera does not jump
    # between shots in the same batch.
    centre_acc, size_acc = None, 0.0
    restore_frame = scene.frame_current
    for frame in frames:
        scene.frame_set(frame)
        centre, extent = _rig_bounds(ao, objects)
        centre_acc = centre if centre_acc is None else (centre_acc + centre) / 2.0
        size_acc = max(size_acc, extent)
    scene.frame_set(restore_frame)

    saved = {
        "filepath": render.filepath,
        "res_x": render.resolution_x,
        "res_y": render.resolution_y,
        "pct": render.resolution_percentage,
        "fmt": render.image_settings.file_format,
        "mode": render.image_settings.color_mode,
        "camera": scene.camera,
        "frame": scene.frame_current,
        "transparent": render.film_transparent,
        "engine": render.engine,
        "light": shading.light,
        "color_type": shading.color_type,
        "shadow": shading.show_shadows,
        "cavity": shading.show_cavity,
        "outline": shading.show_object_outline,
        "hidden": {},
    }

    saved["hidden"].update(_isolate(ao, isolate_rig))
    # The armature is deliberately left visible: a camera OpenGL render does not
    # draw bones, and hiding an armature can knock it out of Pose mode.
    for name in HIDDEN_PARTS:
        obj = bpy.data.objects.get(name)
        if obj is None:
            continue
        if name not in saved["hidden"]:
            saved["hidden"][name] = _visibility_of(obj)
        _set_hidden(obj, True)

    floor = _ensure_floor(centre_acc, size_acc, show_floor)
    cam = _ensure_camera(centre_acc, size_acc, angle, zoom)

    scene.camera = cam
    render.engine = "BLENDER_WORKBENCH"
    render.resolution_x = int(size)
    render.resolution_y = int(size)
    render.resolution_percentage = 100
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGBA"
    render.film_transparent = False
    shading.light = "STUDIO"
    shading.color_type = "TEXTURE" if textured else "OBJECT"
    shading.show_shadows = True
    shading.show_cavity = True
    shading.show_object_outline = True

    tmpdir = tempfile.mkdtemp(prefix="rigbridge_")
    shots = []
    try:
        for frame in frames:
            scene.frame_set(frame)
            path = os.path.join(tmpdir, "f{:05d}.png".format(frame))
            render.filepath = path
            bpy.ops.render.opengl(animation=False, write_still=True, view_context=False)
            if not os.path.exists(path):
                raise RuntimeError("Blender did not write a render to {}".format(path))
            with open(path, "rb") as fh:
                shots.append({
                    "frame": frame,
                    "png_base64": base64.b64encode(fh.read()).decode("ascii"),
                })
    finally:
        render.filepath = saved["filepath"]
        render.resolution_x = saved["res_x"]
        render.resolution_y = saved["res_y"]
        render.resolution_percentage = saved["pct"]
        render.image_settings.file_format = saved["fmt"]
        render.image_settings.color_mode = saved["mode"]
        render.film_transparent = saved["transparent"]
        render.engine = saved["engine"]
        shading.light = saved["light"]
        shading.color_type = saved["color_type"]
        shading.show_shadows = saved["shadow"]
        shading.show_cavity = saved["cavity"]
        shading.show_object_outline = saved["outline"]
        scene.camera = saved["camera"]
        scene.frame_set(saved["frame"])
        for name, state in saved["hidden"].items():
            obj = bpy.data.objects.get(name)
            if obj:
                _restore_visibility(obj, state)
        if floor is not None:
            _set_hidden(floor, True)
        for entry in os.listdir(tmpdir):
            try:
                os.remove(os.path.join(tmpdir, entry))
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass

    return shots

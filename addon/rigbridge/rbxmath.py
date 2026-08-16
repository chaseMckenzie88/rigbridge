"""Conversions between Roblox CFrames and Blender matrices.

Roblox is Y-up / studs. Blender is Z-up / metres-treated-as-studs. The addon
uses 1 Blender unit == 1 stud, so the only conversion is the axis swap.

Euler angles are done by hand rather than via mathutils.Euler because Roblox's
CFrame.Angles(x, y, z) is specifically Rx * Ry * Rz, and Blender's euler order
naming does not map onto that without thought. Doing it explicitly means the
angles Claude sends are the exact angles you would type into CFrame.Angles.
"""

import math

import bpy_extras.io_utils
from mathutils import Matrix, Vector

# Y-up (Roblox) -> Z-up (Blender). Same matrix Den_S's addon uses, so rigs and
# exports stay byte-compatible with the Rbx Animations workflow.
TO_BLENDER = bpy_extras.io_utils.axis_conversion(
    from_forward="Z", from_up="Y", to_forward="-Y", to_up="Z"
).to_4x4()
TO_ROBLOX = TO_BLENDER.inverted()


def cf_to_mat(cf):
    """12-component Roblox CFrame -> 4x4 Y-up matrix."""
    mat = Matrix.Translation((cf[0], cf[1], cf[2]))
    mat[0][0:3] = (cf[3], cf[4], cf[5])
    mat[1][0:3] = (cf[6], cf[7], cf[8])
    mat[2][0:3] = (cf[9], cf[10], cf[11])
    return mat


def mat_to_cf(mat):
    """4x4 Y-up matrix -> 12-component Roblox CFrame."""
    return [
        mat[0][3], mat[1][3], mat[2][3],
        mat[0][0], mat[0][1], mat[0][2],
        mat[1][0], mat[1][1], mat[1][2],
        mat[2][0], mat[2][1], mat[2][2],
    ]


def angles_to_mat(rx, ry, rz):
    """CFrame.Angles(rx, ry, rz) as a 4x4 rotation matrix. Radians. Rx * Ry * Rz."""
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    m = Matrix.Identity(4)
    m[0][0:3] = (cy * cz, -cy * sz, sy)
    m[1][0:3] = (sx * sy * cz + cx * sz, -sx * sy * sz + cx * cz, -sx * cy)
    m[2][0:3] = (-cx * sy * cz + sx * sz, cx * sy * sz + sx * cz, cx * cy)
    return m


def mat_to_angles(mat):
    """Inverse of angles_to_mat. Returns (rx, ry, rz) radians.

    Matches Roblox's CFrame:ToEulerAnglesXYZ().
    """
    sy = max(-1.0, min(1.0, mat[0][2]))
    ry = math.asin(sy)
    if abs(sy) < 0.9999999:
        rz = math.atan2(-mat[0][1], mat[0][0])
        rx = math.atan2(-mat[1][2], mat[2][2])
    else:
        # Gimbal lock: fold the whole spin into rx.
        rz = 0.0
        rx = math.atan2(mat[1][0], mat[1][1])
    return rx, ry, rz


def compose(pos, rot_deg):
    """Build a Y-up transform from a stud offset and XYZ euler degrees."""
    rx, ry, rz = (math.radians(a) for a in rot_deg)
    m = angles_to_mat(rx, ry, rz)
    m.translation = Vector(pos)
    return m


def decompose(mat):
    """Y-up transform -> (position studs, XYZ euler degrees)."""
    rx, ry, rz = mat_to_angles(mat)
    t = mat.translation
    return (
        [round(t.x, 6), round(t.y, 6), round(t.z, 6)],
        [round(math.degrees(rx), 4), round(math.degrees(ry), 4), round(math.degrees(rz), 4)],
    )


def is_identity(mat, tol=1e-7):
    ident = Matrix.Identity(4)
    return all(abs(mat[r][c] - ident[r][c]) <= tol for r in range(4) for c in range(4))

"""Standard Roblox R6/R15 rig specifications.

Everything here is in Roblox space: Y-up, studs, CFrames as
(x, y, z, r00, r01, r02, r10, r11, r12, r20, r21, r22) -- the same 12-component
layout Roblox's CFrame:GetComponents() returns and the same layout Den_S's
Rbx Animations addon stores in __RigMeta.

Each part entry carries:
    size       part size (studs)
    cframe     world CFrame at rest, character standing at origin
    parent     part this one is jointed to (None for the rig root)
    joint      Motor6D name
    c0, c1     the Motor6D's C0 / C1

The invariant that makes a rig valid is:

    Part1.CFrame == Part0.CFrame * C0 * C1:Inverse()

verify() checks exactly that for every joint. tests/test_rigspec.py runs it, so
a typo in these tables fails loudly instead of producing a subtly bent rig.

These are the stock rigs. For a character with custom proportions, pull the real
numbers off a live rig with the sync_rig_from_studio tool -- that overwrites
these with whatever Studio reports.
"""

import math

# ---------------------------------------------------------------------------
# Minimal CFrame math (no numpy -- this has to run inside Blender's Python too)
# ---------------------------------------------------------------------------

IDENTITY = (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def cf(x=0.0, y=0.0, z=0.0, rot=None):
    """Build a 12-component CFrame from a position and optional 3x3 rotation."""
    if rot is None:
        rot = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    return (float(x), float(y), float(z)) + tuple(float(v) for v in rot)


def angles(rx, ry, rz):
    """Roblox CFrame.Angles(rx, ry, rz) rotation only, radians. Order X*Y*Z."""
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    # Rx * Ry * Rz
    return (
        cy * cz, -cy * sz, sy,
        sx * sy * cz + cx * sz, -sx * sy * sz + cx * cz, -sx * cy,
        -cx * sy * cz + sx * sz, cx * sy * sz + sx * cz, cx * cy,
    )


def mul(a, b):
    """Compose two CFrames: a * b."""
    ax, ay, az = a[0], a[1], a[2]
    ar = a[3:]
    bx, by, bz = b[0], b[1], b[2]
    br = b[3:]
    # rotate b's position by a's rotation, then offset
    px = ar[0] * bx + ar[1] * by + ar[2] * bz + ax
    py = ar[3] * bx + ar[4] * by + ar[5] * bz + ay
    pz = ar[6] * bx + ar[7] * by + ar[8] * bz + az
    r = []
    for row in range(3):
        for col in range(3):
            r.append(sum(ar[row * 3 + k] * br[k * 3 + col] for k in range(3)))
    return (px, py, pz) + tuple(r)


def inverse(a):
    """Inverse of a rigid CFrame (rotation is orthonormal, so transpose it)."""
    ar = a[3:]
    rt = (ar[0], ar[3], ar[6], ar[1], ar[4], ar[7], ar[2], ar[5], ar[8])
    px = -(rt[0] * a[0] + rt[1] * a[1] + rt[2] * a[2])
    py = -(rt[3] * a[0] + rt[4] * a[1] + rt[5] * a[2])
    pz = -(rt[6] * a[0] + rt[7] * a[1] + rt[8] * a[2])
    return (px, py, pz) + rt


HALF_PI = math.pi / 2

# Rotations that show up repeatedly in the stock R6 joints.
_R6_NECKISH = angles(-HALF_PI, 0.0, math.pi)   # RootJoint / Neck orientation
_R6_LEFT = angles(0.0, -HALF_PI, 0.0)          # left-side limbs
_R6_RIGHT = angles(0.0, HALF_PI, 0.0)          # right-side limbs

# ---------------------------------------------------------------------------
# R6
# ---------------------------------------------------------------------------

R6 = {
    "HumanoidRootPart": {
        "size": (2, 2, 1), "cframe": cf(0, 3, 0),
        "parent": None, "joint": None, "c0": None, "c1": None,
    },
    "Torso": {
        "size": (2, 2, 1), "cframe": cf(0, 3, 0),
        "parent": "HumanoidRootPart", "joint": "RootJoint",
        "c0": cf(0, 0, 0, _R6_NECKISH), "c1": cf(0, 0, 0, _R6_NECKISH),
    },
    "Head": {
        "size": (2, 1, 1), "cframe": cf(0, 4.5, 0),
        "parent": "Torso", "joint": "Neck",
        "c0": cf(0, 1, 0, _R6_NECKISH), "c1": cf(0, -0.5, 0, _R6_NECKISH),
    },
    "Left Arm": {
        "size": (1, 2, 1), "cframe": cf(-1.5, 3, 0),
        "parent": "Torso", "joint": "Left Shoulder",
        "c0": cf(-1, 0.5, 0, _R6_LEFT), "c1": cf(0.5, 0.5, 0, _R6_LEFT),
    },
    "Right Arm": {
        "size": (1, 2, 1), "cframe": cf(1.5, 3, 0),
        "parent": "Torso", "joint": "Right Shoulder",
        "c0": cf(1, 0.5, 0, _R6_RIGHT), "c1": cf(-0.5, 0.5, 0, _R6_RIGHT),
    },
    "Left Leg": {
        "size": (1, 2, 1), "cframe": cf(-0.5, 1, 0),
        "parent": "Torso", "joint": "Left Hip",
        "c0": cf(-1, -1, 0, _R6_LEFT), "c1": cf(-0.5, 1, 0, _R6_LEFT),
    },
    "Right Leg": {
        "size": (1, 2, 1), "cframe": cf(0.5, 1, 0),
        "parent": "Torso", "joint": "Right Hip",
        "c0": cf(1, -1, 0, _R6_RIGHT), "c1": cf(0.5, 1, 0, _R6_RIGHT),
    },
}

# ---------------------------------------------------------------------------
# R15
#
# Stock blocky R15. All joints have identity rotation on C0/C1 -- R15 keeps the
# limbs axis-aligned at rest, which is why R15 poses are much easier to reason
# about than R6 ones.
# ---------------------------------------------------------------------------

R15 = {
    "HumanoidRootPart": {
        "size": (2, 2, 1), "cframe": cf(0, 3, 0),
        "parent": None, "joint": None, "c0": None, "c1": None,
    },
    "LowerTorso": {
        "size": (2, 0.4, 1), "cframe": cf(0, 2.8, 0),
        "parent": "HumanoidRootPart", "joint": "Root",
        "c0": cf(0, -0.2, 0), "c1": cf(0, 0, 0),
    },
    "UpperTorso": {
        "size": (2, 1.6, 1), "cframe": cf(0, 3.8, 0),
        "parent": "LowerTorso", "joint": "Waist",
        "c0": cf(0, 0.2, 0), "c1": cf(0, -0.8, 0),
    },
    "Head": {
        "size": (2, 1, 1), "cframe": cf(0, 5.1, 0),
        "parent": "UpperTorso", "joint": "Neck",
        "c0": cf(0, 0.8, 0), "c1": cf(0, -0.5, 0),
    },

    "LeftUpperArm": {
        "size": (1, 1.6, 1), "cframe": cf(-1.5, 3.8, 0),
        "parent": "UpperTorso", "joint": "LeftShoulder",
        "c0": cf(-1, 0.6, 0), "c1": cf(0.5, 0.6, 0),
    },
    "LeftLowerArm": {
        "size": (1, 1.4, 1), "cframe": cf(-1.5, 2.55, 0),
        "parent": "LeftUpperArm", "joint": "LeftElbow",
        "c0": cf(0, -0.55, 0), "c1": cf(0, 0.7, 0),
    },
    "LeftHand": {
        "size": (1, 0.3, 1), "cframe": cf(-1.5, 1.7, 0),
        "parent": "LeftLowerArm", "joint": "LeftWrist",
        "c0": cf(0, -0.7, 0), "c1": cf(0, 0.15, 0),
    },

    "RightUpperArm": {
        "size": (1, 1.6, 1), "cframe": cf(1.5, 3.8, 0),
        "parent": "UpperTorso", "joint": "RightShoulder",
        "c0": cf(1, 0.6, 0), "c1": cf(-0.5, 0.6, 0),
    },
    "RightLowerArm": {
        "size": (1, 1.4, 1), "cframe": cf(1.5, 2.55, 0),
        "parent": "RightUpperArm", "joint": "RightElbow",
        "c0": cf(0, -0.55, 0), "c1": cf(0, 0.7, 0),
    },
    "RightHand": {
        "size": (1, 0.3, 1), "cframe": cf(1.5, 1.7, 0),
        "parent": "RightLowerArm", "joint": "RightWrist",
        "c0": cf(0, -0.7, 0), "c1": cf(0, 0.15, 0),
    },

    "LeftUpperLeg": {
        "size": (1, 1.5, 1), "cframe": cf(-0.5, 2.05, 0),
        "parent": "LowerTorso", "joint": "LeftHip",
        "c0": cf(-0.5, -0.2, 0), "c1": cf(0, 0.55, 0),
    },
    "LeftLowerLeg": {
        "size": (1, 1.5, 1), "cframe": cf(-0.5, 0.85, 0),
        "parent": "LeftUpperLeg", "joint": "LeftKnee",
        "c0": cf(0, -0.75, 0), "c1": cf(0, 0.45, 0),
    },
    "LeftFoot": {
        "size": (1, 0.2, 1), "cframe": cf(-0.5, 0.1, 0),
        "parent": "LeftLowerLeg", "joint": "LeftAnkle",
        "c0": cf(0, -0.65, 0), "c1": cf(0, 0.1, 0),
    },

    "RightUpperLeg": {
        "size": (1, 1.5, 1), "cframe": cf(0.5, 2.05, 0),
        "parent": "LowerTorso", "joint": "RightHip",
        "c0": cf(0.5, -0.2, 0), "c1": cf(0, 0.55, 0),
    },
    "RightLowerLeg": {
        "size": (1, 1.5, 1), "cframe": cf(0.5, 0.85, 0),
        "parent": "RightUpperLeg", "joint": "RightKnee",
        "c0": cf(0, -0.75, 0), "c1": cf(0, 0.45, 0),
    },
    "RightFoot": {
        "size": (1, 0.2, 1), "cframe": cf(0.5, 0.1, 0),
        "parent": "RightLowerLeg", "joint": "RightAnkle",
        "c0": cf(0, -0.65, 0), "c1": cf(0, 0.1, 0),
    },
}

RIGS = {"R6": R6, "R15": R15}

# Joints an animator actually keys, in a sensible order for display.
POSE_ORDER = {
    "R6": ["Torso", "Head", "Left Arm", "Right Arm", "Left Leg", "Right Leg"],
    "R15": [
        "LowerTorso", "UpperTorso", "Head",
        "LeftUpperArm", "LeftLowerArm", "LeftHand",
        "RightUpperArm", "RightLowerArm", "RightHand",
        "LeftUpperLeg", "LeftLowerLeg", "LeftFoot",
        "RightUpperLeg", "RightLowerLeg", "RightFoot",
    ],
}


def verify(rig, tolerance=1e-6):
    """Check Part1 == Part0 * C0 * C1:Inverse() for every joint.

    Returns a list of human-readable problems; empty means the rig is coherent.
    """
    problems = []
    for name, part in rig.items():
        parent = part["parent"]
        if parent is None:
            continue
        if parent not in rig:
            problems.append("{}: parent {!r} is not in the rig".format(name, parent))
            continue
        expected = mul(mul(rig[parent]["cframe"], part["c0"]), inverse(part["c1"]))
        actual = part["cframe"]
        worst = max(abs(a - b) for a, b in zip(expected, actual))
        if worst > tolerance:
            problems.append(
                "{} ({}): rest CFrame disagrees with C0/C1 by {:.6f}\n"
                "    expected {}\n    actual   {}".format(
                    name, part["joint"], worst,
                    _fmt(expected), _fmt(actual))
            )
    return problems


def _fmt(c):
    return "(" + ", ".join("{:.3f}".format(v) for v in c) + ")"


def build_rigmeta(rig_name):
    """Produce the nested __RigMeta['rig'] tree Den_S's addon builds bones from.

    Node shape: {jname, transform, jointtransform0, jointtransform1, aux, children}
    The root node omits jointtransform0/1, which is how that addon detects it.
    """
    rig = RIGS[rig_name]
    root = next(n for n, p in rig.items() if p["parent"] is None)
    children_of = {}
    for name, part in rig.items():
        if part["parent"] is not None:
            children_of.setdefault(part["parent"], []).append(name)

    def node(name):
        part = rig[name]
        entry = {
            "jname": name,
            "transform": list(part["cframe"]),
            "aux": [_part_object_name(name)],
            "children": [node(c) for c in children_of.get(name, [])],
        }
        if part["parent"] is not None:
            entry["jointtransform0"] = list(part["c0"])
            entry["jointtransform1"] = list(part["c1"])
        return entry

    return {"rig": node(root)}


def _part_object_name(part_name):
    """Blender object name for a part's proxy mesh."""
    return part_name


def rigmeta_from_parts(parts):
    """Build a __RigMeta tree from a flat part list dumped out of Studio.

    Each entry: {name, size, cframe, parent, joint, c0, c1}, CFrames as
    12-component lists. See studio/dump_rig.luau for the producer.
    """
    by_name = {}
    for part in parts:
        name = part.get("name")
        if not name:
            raise ValueError("Every part needs a 'name': {!r}".format(part))
        if name in by_name:
            raise ValueError("Duplicate part name {!r}".format(name))
        by_name[name] = part

    roots = [p for p in parts if not p.get("parent")]
    if len(roots) != 1:
        raise ValueError(
            "Expected exactly one root part (one with no parent), found {}: {}".format(
                len(roots), [r.get("name") for r in roots]))

    children_of = {}
    for part in parts:
        parent = part.get("parent")
        if parent:
            if parent not in by_name:
                raise ValueError("Part {!r} has parent {!r}, which was not sent".format(
                    part["name"], parent))
            children_of.setdefault(parent, []).append(part["name"])

    # Guard against a cycle before recursing, so a malformed dump gives a clear
    # message instead of blowing the Python stack inside Blender.
    seen = set()
    stack = [roots[0]["name"]]
    while stack:
        cur = stack.pop()
        if cur in seen:
            raise ValueError("Cycle in the rig hierarchy at {!r}".format(cur))
        seen.add(cur)
        stack.extend(children_of.get(cur, []))
    missing = set(by_name) - seen
    if missing:
        raise ValueError(
            "These parts are not connected to the root: {}".format(sorted(missing)))

    def node(name):
        part = by_name[name]
        entry = {
            "jname": name,
            "transform": list(part["cframe"]),
            "aux": [name],
            "children": [node(c) for c in children_of.get(name, [])],
        }
        if part.get("parent"):
            entry["jointtransform0"] = list(part["c0"])
            entry["jointtransform1"] = list(part["c1"])
        return entry

    return {"rig": node(roots[0]["name"])}


def verify_parts(parts, tolerance=1e-4):
    """Same coherence check as verify(), for a flat Studio-dumped part list."""
    by_name = {p["name"]: p for p in parts}
    problems = []
    for part in parts:
        parent = part.get("parent")
        if not parent or parent not in by_name:
            continue
        expected = mul(mul(tuple(by_name[parent]["cframe"]), tuple(part["c0"])),
                       inverse(tuple(part["c1"])))
        worst = max(abs(a - b) for a, b in zip(expected, tuple(part["cframe"])))
        if worst > tolerance:
            problems.append("{}: rest CFrame off by {:.5f}".format(part["name"], worst))
    return problems

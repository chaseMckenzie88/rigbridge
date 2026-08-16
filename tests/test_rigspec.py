"""Checks the baked R6/R15 tables are internally coherent.

Run: python tests/test_rigspec.py
"""

import importlib.util
import os
import sys

# Load rigspec straight from its file. Going through the package would run
# addon/rigbridge/__init__.py, which imports bpy and only exists inside Blender.
_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "..", "addon", "rigbridge", "rigspec.py")
_spec = importlib.util.spec_from_file_location("rigspec", _PATH)
rigspec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rigspec)


def check_rig(name):
    rig = rigspec.RIGS[name]
    problems = rigspec.verify(rig)
    if problems:
        print("FAIL {}: {} joint(s) inconsistent".format(name, len(problems)))
        for p in problems:
            print("  - " + p)
        return False
    print("ok   {}: {} parts, all joints satisfy Part1 = Part0*C0*C1^-1".format(
        name, len(rig)))
    return True


def check_reachability(name):
    """Every part must chain back to the root, and there must be exactly one root."""
    rig = rigspec.RIGS[name]
    roots = [n for n, p in rig.items() if p["parent"] is None]
    if len(roots) != 1:
        print("FAIL {}: expected exactly 1 root, found {}".format(name, roots))
        return False
    ok = True
    for part in rig:
        seen = set()
        cur = part
        while rig[cur]["parent"] is not None:
            if cur in seen:
                print("FAIL {}: cycle through {}".format(name, part))
                ok = False
                break
            seen.add(cur)
            cur = rig[cur]["parent"]
    if ok:
        print("ok   {}: single root {!r}, no cycles".format(name, roots[0]))
    return ok


def check_pose_order(name):
    rig = rigspec.RIGS[name]
    listed = set(rigspec.POSE_ORDER[name])
    posable = {n for n, p in rig.items() if p["parent"] is not None}
    if listed != posable:
        print("FAIL {}: POSE_ORDER mismatch, missing={} extra={}".format(
            name, sorted(posable - listed), sorted(listed - posable)))
        return False
    print("ok   {}: POSE_ORDER covers all {} posable joints".format(name, len(listed)))
    return True


def check_math():
    """Sanity-check the CFrame helpers themselves against known results."""
    ok = True
    i = rigspec.IDENTITY
    a = rigspec.cf(1, 2, 3, rigspec.angles(0.3, -0.7, 1.1))

    def close(x, y, tol=1e-9):
        return max(abs(p - q) for p, q in zip(x, y)) < tol

    if not close(rigspec.mul(a, i), a):
        print("FAIL math: a * identity != a")
        ok = False
    if not close(rigspec.mul(a, rigspec.inverse(a)), i):
        print("FAIL math: a * a^-1 != identity")
        ok = False
    if not close(rigspec.mul(rigspec.inverse(a), a), i):
        print("FAIL math: a^-1 * a != identity")
        ok = False
    # rotation must stay orthonormal
    r = a[3:]
    for row in range(3):
        norm = sum(r[row * 3 + k] ** 2 for k in range(3))
        if abs(norm - 1.0) > 1e-9:
            print("FAIL math: rotation row {} not unit length".format(row))
            ok = False
    if ok:
        print("ok   math: mul/inverse/angles behave")
    return ok


def check_rigmeta(name):
    """The generated __RigMeta tree must contain every part exactly once."""
    meta = rigspec.build_rigmeta(name)
    found = []

    def walk(node):
        found.append(node["jname"])
        if node["jname"] != meta["rig"]["jname"]:
            assert "jointtransform0" in node, node["jname"]
            assert "jointtransform1" in node, node["jname"]
        for c in node["children"]:
            walk(c)

    walk(meta["rig"])
    rig = rigspec.RIGS[name]
    if sorted(found) != sorted(rig):
        print("FAIL {}: rigmeta covers {} parts, rig has {}".format(
            name, len(found), len(rig)))
        return False
    if "jointtransform0" in meta["rig"]:
        print("FAIL {}: root node must omit jointtransform0".format(name))
        return False
    print("ok   {}: __RigMeta tree covers all {} parts".format(name, len(found)))
    return True


def main():
    results = [check_math()]
    for name in ("R6", "R15"):
        results.append(check_rig(name))
        results.append(check_reachability(name))
        results.append(check_pose_order(name))
        results.append(check_rigmeta(name))
    if all(results):
        print("\nAll rig spec checks passed.")
        return 0
    print("\n{} check(s) failed.".format(sum(1 for r in results if not r)))
    return 1


if __name__ == "__main__":
    sys.exit(main())

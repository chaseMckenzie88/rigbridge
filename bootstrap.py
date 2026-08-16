"""Blender startup script: enable RigBridge and start listening.

Used by start.cmd via `blender --python bootstrap.py`. Also fine to run from
Blender's Scripting tab if you would rather not restart.
"""

import addon_utils
import bpy


def main():
    name = "rigbridge"
    enabled = [m.__name__ for m in addon_utils.modules() if addon_utils.check(m.__name__)[1]]
    if name not in enabled:
        addon_utils.enable(name, default_set=True, persistent=True)
        # Persist the tick so the add-on is already on next launch.
        try:
            bpy.ops.wm.save_userpref()
        except Exception as exc:
            print("[RigBridge] could not save user prefs: {}".format(exc))

    module = __import__(name)
    ok, message = module.server.start()
    print("[RigBridge] {}".format(message))
    if not ok:
        print("[RigBridge] (already running is fine -- carrying on)")


main()

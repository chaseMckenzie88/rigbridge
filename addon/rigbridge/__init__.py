"""RigBridge -- drive Blender from Claude to make Roblox animations.

Install this folder into Blender's addons directory, enable it, and press Start
in the RigBridge sidebar tab. Claude talks to it through the MCP server in
server/rigbridge_mcp.py.

Rig metadata is stored in the same format Den_S's "Rbx Animations" addon uses,
so rigs and exports move between the two freely.
"""

bl_info = {
    "name": "RigBridge (Claude MCP)",
    "author": "Chase",
    "version": (1, 0, 0),
    "blender": (4, 1, 0),
    "location": "View3D > Sidebar > RigBridge",
    "description": "Lets Claude build, pose and export Roblox animations in Blender over MCP.",
    "category": "Animation",
}

import importlib
import sys

# Blender keeps submodules loaded between add-on reloads, so an edit to any of
# these would otherwise appear to do nothing until Blender restarts.
_SUBMODULES = ["rigspec", "rbxmath", "rig", "export", "preview", "handlers", "server"]
for _name in _SUBMODULES:
    _full = __name__ + "." + _name
    if _full in sys.modules:
        importlib.reload(sys.modules[_full])

import bpy  # noqa: E402

from . import server  # noqa: E402


class RIGBRIDGE_OT_start(bpy.types.Operator):
    bl_idname = "rigbridge.start"
    bl_label = "Start RigBridge"
    bl_description = "Start listening for Claude"

    def execute(self, context):
        ok, message = server.start(port=context.scene.rigbridge_port)
        self.report({"INFO"} if ok else {"ERROR"}, message)
        return {"FINISHED"} if ok else {"CANCELLED"}


class RIGBRIDGE_OT_stop(bpy.types.Operator):
    bl_idname = "rigbridge.stop"
    bl_label = "Stop RigBridge"
    bl_description = "Stop listening"

    def execute(self, context):
        ok, message = server.stop()
        self.report({"INFO"} if ok else {"WARNING"}, message)
        return {"FINISHED"}


class RIGBRIDGE_OT_build_rig(bpy.types.Operator):
    bl_idname = "rigbridge.build_rig"
    bl_label = "Build Rig"
    bl_description = "Build a stock Roblox rig to animate"

    rig_type: bpy.props.EnumProperty(
        name="Type",
        items=[("R15", "R15", "15-part rig"), ("R6", "R6", "6-part classic rig")],
        default="R15",
    )

    def execute(self, context):
        from . import rig as rig_module
        try:
            result = rig_module.build_rig(rig_type=self.rig_type)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, "Built {} rig ({} joints)".format(
            result["rig_type"], len(result["joints"])))
        return {"FINISHED"}


class RIGBRIDGE_PT_panel(bpy.types.Panel):
    bl_label = "RigBridge"
    bl_idname = "RIGBRIDGE_PT_panel"
    bl_category = "RigBridge"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"

    def draw(self, context):
        layout = self.layout
        state = server.get_state()

        box = layout.box()
        row = box.row()
        if state["running"]:
            row.label(text="Listening on {}".format(state["port"]), icon="LINKED")
            box.label(text="{} clients, {} commands".format(
                state["clients"], state["requests"]), icon="CONSOLE")
            box.operator("rigbridge.stop", icon="PAUSE")
        else:
            row.label(text="Not running", icon="UNLINKED")
            box.prop(context.scene, "rigbridge_port")
            box.operator("rigbridge.start", icon="PLAY")

        layout.separator()
        layout.label(text="Rig:")
        col = layout.column(align=True)
        col.operator("rigbridge.build_rig", text="Build R15").rig_type = "R15"
        col.operator("rigbridge.build_rig", text="Build R6").rig_type = "R6"

        if state["log"]:
            layout.separator()
            layout.label(text="Recent activity:")
            box = layout.box()
            for line in state["log"][-8:]:
                box.label(text=line[:44])


_CLASSES = [
    RIGBRIDGE_OT_start,
    RIGBRIDGE_OT_stop,
    RIGBRIDGE_OT_build_rig,
    RIGBRIDGE_PT_panel,
]


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.rigbridge_port = bpy.props.IntProperty(
        name="Port", default=server.DEFAULT_PORT, min=1024, max=65535,
        description="Port RigBridge listens on",
    )


def unregister():
    try:
        server.stop()
    except Exception:
        pass
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.rigbridge_port


if __name__ == "__main__":
    register()

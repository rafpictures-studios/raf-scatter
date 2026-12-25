"""Click target of the viewport path list: an invisible 2D gizmo laid over the drawn panel."""
from bpy.types import Gizmo, GizmoGroup

from ..utils import path_panel
from ..utils import pen as pen_utils


class SCATTER_GT_path_panel(Gizmo):
    bl_idname = "SCATTER_GT_path_panel"

    def draw(self, context):
        """The panel is drawn by path_panel; the gizmo only takes the clicks."""

    def test_select(self, context, location):
        slot = path_panel.hit_list(context.scene, context.area, context.region, *location)
        if path_panel.set_hovered(None if slot == 'PANEL' else slot):
            context.region.tag_redraw()
        return -1 if slot is None or slot == ('MIRROR_OFFSET', None) else 0


class SCATTER_GGT_path_panel(GizmoGroup):
    bl_idname = "SCATTER_GGT_path_panel"
    bl_label = "RAF Scatter Path List"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'WINDOW'
    bl_options = {'PERSISTENT', 'SHOW_MODAL_ALL'}

    @classmethod
    def poll(cls, context):
        return (
            pen_utils.get_running_tool() is not None
            and pen_utils.active_path_system(context.scene) is not None
        )

    def setup(self, context):
        gizmo = self.gizmos.new(SCATTER_GT_path_panel.bl_idname)
        gizmo.target_set_operator("scatter.path_panel_click")


classes = (
    SCATTER_GT_path_panel,
    SCATTER_GGT_path_panel,
)

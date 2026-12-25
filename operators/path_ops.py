"""Path systems: Pen, Draw and Tweak tools in Object Mode, and the path list operators."""
import math
import traceback

import bmesh
import bpy
from bpy.app.handlers import persistent
from bpy.props import EnumProperty, IntProperty, StringProperty
from bpy.types import Operator
from bpy_extras import view3d_utils
from mathutils import Quaternion, Vector
from mathutils.geometry import intersect_line_plane

from . import brush_ops
from . import system_ops
from ..utils import geonodes as geonodes_utils
from ..utils import mirror as mirror_utils
from ..utils import path_panel
from ..utils import paths as path_utils
from ..utils import pen as pen_utils


_TOOL_OPERATORS = {'PEN': 'path_pen',
                   'DRAW': 'path_draw', 'TWEAK': 'path_tweak'}
_DRAG_THRESHOLD_PX = 3.0
_CLOSE_DISTANCE_PX = 10.0
_PICK_DISTANCE_PX = 9.0
_PATH_PICK_DISTANCE_PX = 6.0
_INSERT_SAMPLES = 32
_DRAW_SPACING_PX = 4.0
_DRAW_TOLERANCE_PX = 4.0
_ANGLE_STEP = math.pi / 4.0
_GRAZING_DOT = 0.05
_ALIGNED_DOT = -0.99
_FINISH_KEYS = {'RET', 'NUMPAD_ENTER', 'RIGHTMOUSE'}
_REMOVE_KEYS = {'BACK_SPACE', 'DEL', 'X'}
_MOVE_EVENTS = {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE'}
_MODIFIER_KEYS = {
    'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_ALT', 'RIGHT_ALT', 'LEFT_CTRL', 'RIGHT_CTRL',
}
_TRANSFORM_KEYS = {'G': 'MOVE', 'R': 'ROTATE', 'S': 'SCALE'}
_CONFIRM_KEYS = {'LEFTMOUSE', 'RET', 'NUMPAD_ENTER'}
_CANCEL_KEYS = {'RIGHTMOUSE', 'ESC'}
_VIEW_EVENT_PREFIXES = ("WHEEL", "TRACKPAD", "NDOF_")
_UNDO_KEYS = {'Z', 'Y'}
_DELETE_KEYS = {'X', 'DEL'}
_OTHER_PATH_PENALTY_PX = 2.0
_TILT_PER_PX = math.radians(0.5)
_FINE_FACTOR = 0.1
_TILT_SNAP = math.radians(5.0)
_WATCH_INTERVAL = 0.25
_active_tool = None
_tool_pointer = 0
_tool_window = None
_pending_restart = None
_shared_selection = None
_OVERLAP_REGIONS = {
    'UI', 'TOOLS', 'HEADER', 'TOOL_HEADER', 'ASSET_SHELF', 'ASSET_SHELF_HEADER',
    'NAVIGATION_BAR',
}


#----SYSTEM LOOKUP----
def _get_active_system(context):
    scene = context.scene
    ground_idx = scene.active_ground_index
    if not (0 <= ground_idx < len(scene.scatter_grounds)):
        return None
    ground = scene.scatter_grounds[ground_idx]
    system_idx = ground.active_scatter_system_index
    if not (0 <= system_idx < len(ground.scatter_systems)):
        return None
    return ground.scatter_systems[system_idx]


def _get_active_path_system(context):
    system = _get_active_system(context)
    if system is None or system.system_type != 'PATH' or system.curve_obj is None:
        return None
    return system if system.target_ground is not None else None


def _is_list_editable(context):
    system = _get_active_path_system(context)
    return (
        system is not None and pen_utils.get_running_tool() is None
        and system.curve_obj.mode == 'OBJECT'
    )


def _tag_view3d_redraw(context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


#----TOOL STATE----
def _tool_alive():
    """True while the running tool's modal handler is still in a window."""
    return any(
        operator.as_pointer() == _tool_pointer
        for window in bpy.context.window_manager.windows
        for operator in window.modal_operators
    )


def _release_tool_state(context):
    """Drop all a path tool shows or locks: running state, overlay, HUD and the modal cursor."""
    global _active_tool, _tool_window
    window = _tool_window
    area = getattr(_active_tool, "_area", None)
    _active_tool = _tool_window = None
    if window is not None:
        try:
            window.cursor_modal_restore()
        except ReferenceError:
            pass
    pen_utils.set_running_tool(None)
    pen_utils.disable_overlay()
    pen_utils.restore_selection_outline()
    pen_utils.mark_paths_dirty()
    path_panel.set_hovered(None)
    path_panel.set_bar_hovered(None)
    path_panel.set_tilt_field(None)
    _tag_view3d_redraw(context)


def _live_tool(context):
    """The running tool; one whose modal ended without cleanup is released first (None)."""
    if _active_tool is not None and not _tool_alive():
        _release_tool_state(context)
    return _active_tool


def _watch_tool():
    """Release the tool state when its modal ended without cleaning up, so it never sticks."""
    if _active_tool is None:
        return None
    if _tool_alive():
        tool = _active_tool
        if _tool_window is not None:
            try:
                with bpy.context.temp_override(window=_tool_window, area=tool._area, region=tool._region):
                    pen_utils.prepare_mirror_overlay(tool._system(bpy.context))
            except (ReferenceError, RuntimeError):
                _release_tool_state(bpy.context)
        return _WATCH_INTERVAL if _active_tool is not None else None
    _release_tool_state(bpy.context)
    return None


#----VIEW GEOMETRY----
def _find_window_region(area):
    for region in area.regions:
        if region.type == 'WINDOW':
            return region
    return None


def _inside(region, x, y):
    return region.x <= x < region.x + region.width and region.y <= y < region.y + region.height


def _mouse_in_viewport(area, region, event):
    """True when the mouse is over the 3D view itself, not over a panel or header on top of it."""
    x, y = event.mouse_x, event.mouse_y
    if not _inside(region, x, y):
        return False
    return not any(
        other.type in _OVERLAP_REGIONS and other.width > 1 and other.height > 1
        and _inside(other, x, y)
        for other in area.regions
    )


def _over_navigation(context, area, region, event):
    """Hit the navigation controls relative to the visible viewport corner."""
    space = area.spaces.active
    if not space.show_gizmo or not space.show_gizmo_navigate:
        return False
    prefs = context.preferences.view
    scale = context.preferences.system.ui_scale or 1.0
    right = region.x + region.width
    for other in area.regions:
        if other.type == 'UI' and other.width > 1 and region.x < other.x < right:
            right = other.x
    x = (right - event.mouse_x) / scale
    y = (region.y + path_panel._top_edge(area, region) - event.mouse_y) / scale
    first = 22.5
    if prefs.mini_axis_type == 'GIZMO':
        radius = prefs.gizmo_size_navigate_v3d / 2
        center = 10 + radius
        if math.hypot(x - center, y - center) <= radius + 2:
            return True
        first = (2.1 if bpy.app.version < (5, 0, 0) else 2.2) * center
    elif prefs.mini_axis_type == 'MINIMAL':
        if bpy.app.version < (5, 0, 0):
            first = 50 + 2 * prefs.mini_axis_size * context.preferences.system.pixel_size / scale
        else:
            first = 40 + 1.6 * prefs.mini_axis_size
    return prefs.show_navigate_ui and abs(x - 22.5) <= 15 and first - 15 <= y <= first + 105


def _is_guarded(event):
    """Object delete never reaches Blender while a path tool runs."""
    return event.type in _DELETE_KEYS


def _over_view3d(context, event):
    """True when the mouse is over any 3D viewport of the window."""
    return any(
        area.type == 'VIEW_3D' and area.x <= event.mouse_x < area.x + area.width
        and area.y <= event.mouse_y < area.y + area.height
        for area in (context.screen.areas if context.screen is not None else ())
    )


def _keep_object_mode(context):
    """Return to Object Mode when something switched the active object to another mode."""
    active = context.view_layer.objects.active
    if active is None or active.mode == 'OBJECT':
        return False
    try:
        bpy.ops.object.mode_set(mode='OBJECT')
    except RuntimeError:
        return False
    return True


def _restart_tool(window, area, tool_id):
    """Start a path tool again once Blender has handled the current event (undo / redo);
    a newer restart replaces a pending one."""
    global _pending_restart
    if _pending_restart is not None and bpy.app.timers.is_registered(_pending_restart):
        bpy.app.timers.unregister(_pending_restart)

    def restart():
        global _pending_restart
        _pending_restart = None
        try:
            region = _find_window_region(area)
            if region is None:
                return None
            with bpy.context.temp_override(window=window, area=area, region=region):
                operator = getattr(bpy.ops.scatter, _TOOL_OPERATORS[tool_id])
                if operator.poll():
                    operator('INVOKE_DEFAULT')
        except (ReferenceError, RuntimeError, TypeError):
            pass
        return None
    _pending_restart = restart
    bpy.app.timers.register(restart, first_interval=0.0)


def _cursor_name(name):
    """The cursor if this Blender has it, else the default arrow."""
    items = bpy.types.Window.bl_rna.functions["cursor_modal_set"].parameters["cursor"].enum_items
    return name if name in items else 'DEFAULT'


def _is_navigation(context, event):
    """Match navigation shortcuts from the current user keymap."""
    if event.type in _MOVE_EVENTS or event.type in _MODIFIER_KEYS:
        return False
    config = context.window_manager.keyconfigs.user
    if config is None:
        return False
    for name in ("3D View", "3D View Generic", "Object Mode", "Object Non-modal"):
        keymap = config.keymaps.get(name)
        if keymap is None:
            continue
        for item in keymap.keymap_items:
            values = {'ANY', event.value}
            if event.value == 'PRESS' and event.type.endswith('MOUSE'):
                values.update({'CLICK', 'CLICK_DRAG', 'DOUBLE_CLICK'})
            if not item.active or item.type != event.type or item.value not in values:
                continue
            if not item.idname.startswith(("view3d.", "view2d.")):
                continue
            action = item.idname.split(".", 1)[1]
            if not action.startswith(("rotate", "move", "pan", "zoom", "dolly", "view_", "navigate", "ndof")):
                continue
            if item.key_modifier == 'NONE' and (item.any or all(
                getattr(item, key) == -1 or getattr(item, key) == getattr(event, key)
                for key in ("alt", "ctrl", "shift", "oskey")
            )):
                return True
    return False


def _ground_depsgraph(context):
    """The depsgraph as last evaluated. `evaluated_depsgraph_get` would first re-evaluate the
    scatter after every point write, once per mouse move; the ground itself does not change."""
    return context.view_layer.depsgraph or context.evaluated_depsgraph_get()


def _view_ray(region, rv3d, coord):
    origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, coord)
    return origin, view3d_utils.region_2d_to_vector_3d(region, rv3d, coord)


def _world_normal(matrix, local_normal):
    return (matrix.inverted().transposed().to_3x3() @ local_normal).normalized()


def _raycast_ground(context, ground, region, rv3d, coord):
    """Return (location, normal) in world space where the view ray meets the ground, or None."""
    origin, direction = _view_ray(region, rv3d, coord)
    matrix = ground.matrix_world
    inverse = matrix.inverted()
    hit, location, normal, _index = ground.ray_cast(
        inverse @ origin, (inverse.to_3x3() @ direction).normalized(),
        depsgraph=_ground_depsgraph(context),
    )
    if not hit:
        return None
    return matrix @ location, _world_normal(matrix, normal)


def _closest_on_ground(context, ground, location):
    """Return (location, normal) of the ground point closest to a world location."""
    matrix = ground.matrix_world
    found, closest, normal, _index = ground.closest_point_on_mesh(
        matrix.inverted() @ location, depsgraph=_ground_depsgraph(context),
    )
    if not found:
        return location, Vector((0.0, 0.0, 1.0))
    return matrix @ closest, _world_normal(matrix, normal)


def _ground_normal_at(context, ground, location):
    """Return the ground normal closest to a world location."""
    return _closest_on_ground(context, ground, location)[1]


def _handle_on_surface_plane(region, rv3d, coord, anchor, normal):
    """Place a handle where the view ray meets the ground's tangent plane at the anchor."""
    origin, direction = _view_ray(region, rv3d, coord)
    if abs(direction.dot(normal)) > _GRAZING_DOT:
        point = intersect_line_plane(origin, origin + direction, anchor, normal)
        if point is not None:
            return point
    return view3d_utils.region_2d_to_location_3d(region, rv3d, coord, anchor)


def _constrain_angle(origin_2d, coord):
    """Snap the direction from origin_2d to coord to steps of 45 degrees."""
    delta = Vector(coord) - origin_2d
    if delta.length < 1e-6:
        return Vector(coord)
    angle = round(math.atan2(delta.y, delta.x) / _ANGLE_STEP) * _ANGLE_STEP
    return origin_2d + Vector((math.cos(angle), math.sin(angle))) * delta.length


def _bezier(p0, p1, p2, p3, t):
    u = 1.0 - t
    return p0 * u ** 3 + p1 * (3 * u * u * t) + p2 * (3 * u * t * t) + p3 * t ** 3


def _distance_to_polyline(coord, line):
    best = None
    for start, end in zip(line, line[1:]):
        segment = end - start
        length_sq = segment.length_squared
        t = 0.0 if length_sq < 1e-9 else (coord - start).dot(segment) / length_sq
        t = max(0.0, min(1.0, t))
        distance = (coord - (start + segment * t)).length
        best = distance if best is None or distance < best else best
    return best


#----STROKE FITTING----
def _simplify(coords, tolerance):
    """Return the indices Ramer-Douglas-Peucker keeps of a screen-space stroke."""
    keep = {0, len(coords) - 1}
    stack = [(0, len(coords) - 1)]
    while stack:
        start, end = stack.pop()
        a, b = coords[start], coords[end]
        chord = b - a
        length = chord.length
        best, best_distance = None, tolerance
        for index in range(start + 1, end):
            point = coords[index]
            if length < 1e-6:
                distance = (point - a).length
            else:
                distance = abs(chord.x * (point.y - a.y) - chord.y * (point.x - a.x)) / length
            if distance > best_distance:
                best, best_distance = index, distance
        if best is not None:
            keep.add(best)
            stack += [(start, best), (best, end)]
    return sorted(keep)


def _smooth_points(locations):
    """Return Bezier points through the locations with Catmull-Rom handles."""
    last = len(locations) - 1
    points = []
    for index, location in enumerate(locations):
        tangent = (locations[min(index + 1, last)] - locations[max(index - 1, 0)]) / 6.0
        points.append([location.copy(), location - tangent, location + tangent])
    return points


#----PATH LIST WATCH----
@persistent
def _watch_path_curves(scene, depsgraph):
    """Mark the path list overlay for a rebuild when curves or objects changed."""
    mirror_utils.invalidate_guides(depsgraph)
    if depsgraph.id_type_updated('CURVE') or depsgraph.id_type_updated('OBJECT'):
        pen_utils.mark_paths_dirty()


#----TOOL BASE----
class _PathTool:
    """Shared modal loop of the path tools; starting a tool ends the running one (itself: exit)."""
    tool_id = ''

    @classmethod
    def poll(cls, context):
        return (
            _get_active_path_system(context) is not None
            and context.area is not None and context.area.type == 'VIEW_3D'
        )

    def invoke(self, context, event):
        global _active_tool, _tool_pointer, _tool_window
        self._superseded = False
        running = _live_tool(context)
        if running is not None:
            running._stop(context)
            if running.tool_id == self.tool_id:
                return {'CANCELLED'}
        system = _get_active_path_system(context)
        scene = context.scene
        if system.curve_obj.hide_viewport or system.target_ground.hide_viewport:
            self.report({'WARNING'}, "Unhide the path system and its Target Ground first")
            return {'CANCELLED'}
        region = _find_window_region(context.area)
        if region is None:
            self.report({'WARNING'}, "No 3D viewport available")
            return {'CANCELLED'}
        if brush_ops.is_paint_session_active(scene):
            brush_ops.end_paint_session(context)
        active = context.view_layer.objects.active
        if active is not None and active.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        path_utils.sync_path_items(system)
        context.evaluated_depsgraph_get()
        self._curve = system.curve_obj
        self._ground = system.target_ground
        self._area = context.area
        self._region = region
        self._rv3d = context.area.spaces.active.region_3d
        self._screen_pointer = context.window.screen.as_pointer()
        self._region_pointer = region.as_pointer()
        self._mouse = None
        self._start()
        _active_tool = self
        _tool_pointer = self.as_pointer()
        _tool_window = context.window
        pen_utils.set_running_tool(self.tool_id)
        path_panel.prepare_control_icons()
        pen_utils.enable_overlay()
        pen_utils.prepare_mirror_overlay(system)
        pen_utils.hide_selection_outline()
        context.window_manager.modal_handler_add(self)
        if not bpy.app.timers.is_registered(_watch_tool):
            bpy.app.timers.register(_watch_tool, first_interval=_WATCH_INTERVAL)
        self._refresh(context, None)
        context.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        """Any error ends the tool cleanly: a stuck HUD or cursor is worse than a lost click."""
        if self._superseded:
            return {'CANCELLED'}
        try:
            if not self._follow_view(context):
                self._stop(context)
                return {'CANCELLED'}
            navigation = (
                _mouse_in_viewport(self._area, self._region, event)
                and _is_navigation(context, event)
            )
            if navigation and event.type != 'LEFTMOUSE':
                return {'PASS_THROUGH'}
            if event.type == 'W' and event.value == 'PRESS' and event.alt and event.shift:
                if not self.list_busy():
                    context.window.cursor_modal_restore()
                    bpy.ops.wm.call_menu_pie('INVOKE_DEFAULT', name="SCATTER_MT_path_pie")
                return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE' and event.value == 'PRESS' and not navigation and not self.list_busy():
                slot = path_panel.hit_list(context.scene, self._area, self._region,
                                           event.mouse_x - self._region.x, event.mouse_y - self._region.y)
                if slot == ('MIRROR_OFFSET', None):
                    bpy.ops.scatter.path_mirror_offset('INVOKE_DEFAULT', start_x=event.mouse_x)
                    return {'RUNNING_MODAL'}
            if event.type == 'LEFTMOUSE':
                if event.value == 'PRESS':
                    self._nav_press = navigation or _over_navigation(context, self._area, self._region, event)
                if getattr(self, "_nav_press", False):
                    if event.value == 'RELEASE':
                        self._nav_press = False
                    return {'PASS_THROUGH'}
            return self._dispatch(context, event)
        except ReferenceError:
            self._cleanup(context)
        except Exception:
            traceback.print_exc()
            self.report({'ERROR'}, "The path tool stopped after an error (see the console)")
            self._cleanup(context)
        return {'CANCELLED'}

    def cancel(self, context):
        if not self._superseded:
            self._cleanup(context)

    def _stop(self, context):
        """End this tool for another one: keep its work, release the shared state."""
        self._superseded = True
        try:
            system = self._system(context)
            if system is not None:
                self._finish(context, system)
        except ReferenceError:
            pass
        except Exception:
            traceback.print_exc()
        self._cleanup(context)

    def _follow_view(self, context):
        """Ctrl+Space moves the viewport's regions into another screen: follow the region there
        (compared by pointer, the old area is left empty). False when the window no longer shows
        it, e.g. another workspace."""
        screen = context.window.screen if context.window is not None else None
        if screen is None:
            return False
        if screen.as_pointer() == self._screen_pointer:
            return True
        for area in screen.areas:
            for region in area.regions:
                if region.as_pointer() == self._region_pointer:
                    self._area, self._region = area, region
                    self._rv3d = area.spaces.active.region_3d
                    self._screen_pointer = screen.as_pointer()
                    self._refresh(context, None)
                    return True
        return False

    def list_busy(self):
        """True while the tool holds unfinished work the path list must not change under."""
        return False

    def settle(self, context):
        """Keep the unfinished work (a Pen path in progress) before the path list changes;
        return how many paths that added at the top of the list."""
        system = self._system(context)
        if system is None or not self.list_busy():
            return 0
        count = len(system.paths)
        self._finish(context, system)
        return len(system.paths) - count

    def after_list_edit(self, context):
        """Forget hovered points and redraw after the path list changed."""
        self._start()
        self._refresh(context, None)

    def _commit(self, system, message):
        """Keep an edit as one step of Blender's undo."""
        bpy.ops.ed.undo_push(message=message)

    def _undo_in_blender(self, context, system):
        """Ctrl+Z / Ctrl+Shift+Z: the tool steps aside so Blender's own undo runs on the key,
        then the same tool starts again on what the undo left."""
        self._finish(context, system)
        self._cleanup(context)
        _restart_tool(context.window, self._area, self.tool_id)
        return {'FINISHED', 'PASS_THROUGH'}

    def _dispatch(self, context, event):
        system = self._system(context)
        if system is None:
            self._cleanup(context)
            return {'CANCELLED'}
        if _keep_object_mode(context):
            self.report({'INFO'}, "Path tools work in Object Mode")
        if event.value == 'PRESS' and event.ctrl and event.type in _UNDO_KEYS:
            if self.list_busy():
                return {'RUNNING_MODAL'}
            return self._undo_in_blender(context, system)
        if event.type == 'TAB' and event.value == 'PRESS' and _over_view3d(context, event):
            self.report({'INFO'}, "Exit the path tool to change mode")
            return {'RUNNING_MODAL'}
        if event.type == 'ESC' and event.value == 'PRESS':
            self._finish(context, system)
            self._cleanup(context)
            return {'FINISHED'}
        coord = Vector((event.mouse_x - self._region.x, event.mouse_y - self._region.y))
        in_view = _mouse_in_viewport(self._area, self._region, event)
        if in_view and _over_navigation(context, self._area, self._region, event):
            in_view = False
        inside = in_view and path_panel.hit(
            context.scene, self._area, self._region, coord.x, coord.y,
        ) is None
        if event.type in _MOVE_EVENTS or event.type in _MODIFIER_KEYS:
            slot = path_panel.hit_list(context.scene, self._area, self._region, coord.x, coord.y) if in_view else None
            if path_panel.set_hovered(None if slot == 'PANEL' else slot):
                self._region.tag_redraw()
            self._mouse = coord if inside else None
            path = mirror_utils.settings(system)
            hit = self._raycast(context, coord) if inside and self.tool_id in {'PEN', 'DRAW'} and path is not None and path.mirror_enabled else None
            pen_utils.set_mirror_pointer(hit[0] if hit is not None else None)
            self._on_move(context, system, coord, event, inside)
            self._set_cursor(context, inside)
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            handled = self._on_release(context, system, coord)
            self._set_cursor(context, inside)
            return {'RUNNING_MODAL'} if handled else {'PASS_THROUGH'}
        if not inside or event.value != 'PRESS':
            return {'PASS_THROUGH'}
        if (event.type == 'LEFTMOUSE' and event.alt
                and context.preferences.inputs.use_mouse_emulate_3_button
                and not self._takes_alt_click(system, coord)):
            return {'PASS_THROUGH'}
        result = self._on_press(context, system, coord, event)
        self._set_cursor(context, inside)
        if result == 'EXIT':
            self._cleanup(context)
            return {'FINISHED'}
        if result == 'HANDLED' or _is_guarded(event):
            return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}

    def _switch_tool(self, context, tool_id):
        """A tool button of the bar: start that tool here; this one ends with its work kept."""
        if tool_id == self.tool_id:
            return {'RUNNING_MODAL'}
        with context.temp_override(area=self._area, region=self._region):
            getattr(bpy.ops.scatter, _TOOL_OPERATORS[tool_id])('INVOKE_DEFAULT')
        return {'CANCELLED'} if self._superseded else {'RUNNING_MODAL'}

    def _takes_alt_click(self, system, coord):
        """True when Alt + left click is the tool's own (it then beats Emulate 3 Button orbit)."""
        return False

    def _system(self, context):
        """The active path system while it is still the one this tool works on."""
        system = _get_active_path_system(context)
        return system if system is not None and system.curve_obj == self._curve else None

    def _raycast(self, context, coord):
        return _raycast_ground(context, self._ground, self._region, self._rv3d, coord)

    def _to_2d(self, location):
        return view3d_utils.location_3d_to_region_2d(self._region, self._rv3d, location)

    def _cursor(self, inside):
        """The mouse cursor of this tool over the viewport."""
        return 'DEFAULT'

    def _set_cursor(self, context, inside):
        """Set on every event, never cached: another operator restoring its own cursor drops
        ours, and the system arrow would then show beside the Pen icon."""
        if context.window is not None:
            context.window.cursor_modal_set(_cursor_name(self._cursor(inside)))

    def _cleanup(self, context):
        if _active_tool is self:
            _release_tool_state(context)

    def _start(self):
        pass

    def _finish(self, context, system):
        pass

    def _on_move(self, context, system, coord, event, inside):
        pass

    def _on_press(self, context, system, coord, event):
        return None

    def _on_release(self, context, system, coord):
        return False

    def _refresh(self, context, coord):
        pass


#----PEN----
class SCATTER_OT_path_pen(_PathTool, Operator):
    bl_idname = "scatter.path_pen"
    bl_label = "Pen"
    bl_description = (
        "Draw paths on the Target Ground point by point: click for corners, drag for curves"
    )
    bl_options = {'REGISTER'}
    tool_id = 'PEN'

    def _start(self):
        self._points = []
        self._normals = []
        self._extras = []
        self._spline_index = None
        self._continued = None
        self._resolution = None
        self._endpoint = None
        self._pressed = False
        self._dragging = False
        self._press_coord = None
        self._hover = None
        self._adjust = None
        self._adjust_hover = False
        self._overlay_key = None

    def _dispatch(self, context, event):
        """Ctrl+Z, and Backspace over the view, take back the last point; over a panel the
        keys and the right click stay Blender's (reset a field, open a menu)."""
        if event.value != 'PRESS':
            return super()._dispatch(context, event)
        in_view = _mouse_in_viewport(self._area, self._region, event)
        undo_point = event.type == 'Z' and event.ctrl and not event.shift and self._points
        if undo_point or (in_view and event.type in {'BACK_SPACE', 'DEL'}):
            system = self._system(context)
            if not self._pressed and self._adjust is None and system is not None:
                self._remove_last(system)
            return {'RUNNING_MODAL'}
        if in_view and event.type in _FINISH_KEYS:
            system = self._system(context)
            if system is not None:
                self._finish(context, system)
            return {'RUNNING_MODAL'}
        return super()._dispatch(context, event)

    def list_busy(self):
        return bool(self._points)

    def _near_first_point(self, coord):
        if len(self._points) < 2 or self._pressed:
            return False
        first = self._to_2d(self._points[0][0])
        return first is not None and (first - coord).length <= _CLOSE_DISTANCE_PX

    def _constrained_to_last(self, coord, event):
        if not event.shift or not self._points:
            return coord
        last = self._to_2d(self._points[-1][0])
        return coord if last is None else _constrain_angle(last, coord)

    def _endpoint_at(self, system, coord):
        """Return (path index, at start) of an open path end under the mouse, the active first."""
        if self._points:
            return None
        pairs = sorted(path_utils.path_spline_pairs(system),
                       key=lambda pair: pair[0] != system.active_path_index)
        for path_index, spline in pairs:
            points = spline.bezier_points
            if spline.use_cyclic_u or len(points) < 2:
                continue
            matrix = self._curve.matrix_world
            for at_start, point in ((False, points[-1]), (True, points[0])):
                screen = self._to_2d(matrix @ point.co)
                if screen is not None and (screen - coord).length <= _CLOSE_DISTANCE_PX:
                    return path_index, at_start
        return None

    def _continue_path(self, context, system, path_index, at_start):
        """Pick up an open path at a clicked end; the next clicks extend it from there."""
        spline = path_utils.get_path_spline(system, path_index)
        matrix = self._curve.matrix_world
        points = [
            [matrix @ point.co, matrix @ point.handle_left, matrix @ point.handle_right]
            for point in spline.bezier_points
        ]
        extras = [(point.tilt, point.radius) for point in spline.bezier_points]
        if at_start:
            points = [[co, right, left] for co, left, right in reversed(points)]
            extras.reverse()
        self._points = points
        self._extras = extras
        self._normals = [_ground_normal_at(context, self._ground, co) for co, _l, _r in points]
        self._continued = path_index
        self._resolution = spline.resolution_u
        self._endpoint = None
        system.active_path_index = path_index
        self._spline_index = path_utils.get_spline_index(system, path_index)
        self._write_spline()
        self._refresh(context, None)

    def _anchor_at(self, coord):
        """Index of the path-in-progress point under the mouse, or None."""
        best, best_distance = None, _PICK_DISTANCE_PX
        for index, (location, _left, _right) in enumerate(self._points):
            screen = self._to_2d(location)
            if screen is not None and (screen - coord).length <= best_distance:
                best, best_distance = index, (screen - coord).length
        return best

    def _takes_alt_click(self, system, coord):
        return self._anchor_at(coord) is not None

    def _start_adjust(self, context, index):
        """Alt + drag a placed point (Photoshop style): it slides on the ground with its handles."""
        location, left, right = self._points[index]
        self._adjust = {
            "index": index, "anchor": location, "left": left - location,
            "right": right - location, "normal": self._normals[index],
        }
        self._refresh(context, None)

    def _move_adjusted(self, context, coord):
        hit = self._raycast(context, coord)
        if hit is None:
            return
        location, normal = hit
        adjust = self._adjust
        turn = adjust["normal"].rotation_difference(normal)
        self._points[adjust["index"]] = [
            location, location + turn @ adjust["left"], location + turn @ adjust["right"],
        ]
        self._normals[adjust["index"]] = normal
        self._write_spline()
        self._refresh(context, None)

    def _on_press(self, context, system, coord, event):
        if event.type != 'LEFTMOUSE':
            return None
        if event.alt and not self._pressed:
            index = self._anchor_at(coord)
            if index is not None:
                self._start_adjust(context, index)
                return 'HANDLED'
        if self._near_first_point(coord):
            self._finish(context, system, closed=True)
            return 'HANDLED'
        endpoint = self._endpoint_at(system, coord)
        if endpoint is not None:
            self._continue_path(context, system, *endpoint)
            return 'HANDLED'
        coord = self._constrained_to_last(coord, event)
        hit = self._raycast(context, coord)
        if hit is None:
            self.report({'WARNING'}, "Click on the Target Ground")
            return 'HANDLED'
        location, normal = hit
        self._points.append([location, location.copy(), location.copy()])
        self._normals.append(normal)
        self._extras.append((0.0, 1.0))
        self._pressed = True
        self._dragging = False
        self._press_coord = coord
        self._write_spline()
        self._refresh(context, None)
        return 'HANDLED'

    def _on_release(self, context, system, coord):
        if self._adjust is not None:
            self._adjust = None
            self._refresh(context, coord)
            return True
        if not self._pressed:
            return False
        self._pressed = False
        self._dragging = False
        self._refresh(context, coord)
        return True

    def _on_move(self, context, system, coord, event, inside):
        if self._adjust is not None:
            self._move_adjusted(context, coord)
            return
        if self._pressed:
            self._drag_handles(context, coord, event)
            self._refresh(context, None)
            return
        self._hover = None
        self._endpoint = None
        self._adjust_hover = inside and event.alt and self._anchor_at(coord) is not None
        if inside:
            hit = self._raycast(context, self._constrained_to_last(coord, event))
            self._hover = hit[0] if hit is not None else None
            endpoint = self._endpoint_at(system, coord)
            if endpoint is not None:
                spline = path_utils.get_path_spline(system, endpoint[0])
                point = spline.bezier_points[0 if endpoint[1] else -1]
                self._endpoint = self._curve.matrix_world @ point.co
        coord = coord if inside else None
        if event.type in _MOVE_EVENTS and self._overlay_state(coord) == self._overlay_key:
            self._update_cursor()
        else:
            self._refresh(context, coord)

    def _overlay_state(self, coord):
        """What the viewport overlay shows apart from the cursor layer; a change redraws it."""
        endpoint = tuple(self._endpoint) if self._endpoint is not None else None
        near_first = coord is not None and self._near_first_point(coord)
        return endpoint, near_first, self._adjust_hover

    def _cursor(self, inside):
        """Use Blender Curve Pen crosshair over the viewport."""
        if self._adjust is not None:
            return 'SCROLL_XY'
        if not inside:
            return 'DEFAULT'
        return 'HAND' if self._adjust_hover else 'CROSSHAIR'

    def _drag_handles(self, context, coord, event):
        if not self._dragging and (coord - self._press_coord).length < _DRAG_THRESHOLD_PX:
            return
        self._dragging = True
        point = self._points[-1]
        anchor = point[0]
        target = _constrain_angle(self._press_coord, coord) if event.shift else coord
        handle = _handle_on_surface_plane(
            self._region, self._rv3d, target, anchor, self._normals[-1],
        )
        point[2] = handle
        if not event.alt:
            point[1] = anchor * 2.0 - handle
        self._write_spline()

    def _remove_last(self, system):
        """Drop the last point; a picked-up path keeps at least two (delete it from the list)."""
        if not self._points or (self._continued is not None and len(self._points) <= 2):
            return
        self._points.pop()
        self._normals.pop()
        self._extras.pop()
        if self._continued is None:
            self._write_spline()
        else:
            inverse = self._curve.matrix_world.inverted()
            path_utils.replace_path_points(system, self._continued, {
                "cyclic": False, "resolution": self._resolution,
                "points": [[list(inverse @ co), list(inverse @ left), list(inverse @ right),
                            'FREE', 'FREE', tilt, radius]
                           for (co, left, right), (tilt, radius)
                           in zip(self._points, self._extras)],
            })
            self._spline_index = path_utils.get_spline_index(system, self._continued)
        self._refresh(None, None)

    def _refresh(self, context, coord):
        """Show the points of the path in progress; redraws the viewport."""
        close_anchor = self._endpoint
        if coord is not None and self._near_first_point(coord) and self._adjust is None:
            close_anchor = self._points[0][0]
        handles = []
        active_anchor = None
        if self._points:
            focus = self._adjust["index"] if self._adjust is not None else -1
            active_anchor, handle_left, handle_right = self._points[focus]
            handles = [(active_anchor, handle_left), (active_anchor, handle_right)]
        pen_utils.update_overlay(
            self._region, self._points, [point[0] for point in self._points], handles,
            (active_anchor,), close_anchor,
        )
        self._overlay_key = self._overlay_state(coord)
        self._update_cursor()

    def _update_cursor(self):
        """The pen icon (marked when a click closes or picks up a path) and the segment that
        follows the mouse, drawn by the cursor layer."""
        shown = self._mouse is not None and self._adjust is None and not self._adjust_hover
        near_first = shown and self._near_first_point(self._mouse)
        mark = 'CLOSE' if near_first else ('CONTINUE' if self._endpoint is not None else None)
        rubber = None
        if shown and self._points and not self._pressed:
            last = self._points[-1]
            if near_first:
                first = self._points[0]
                rubber = (last[0], last[2], first[1], first[0])
            elif self._hover is not None:
                rubber = (last[0], last[2], self._hover, self._hover)
        pen_utils.set_pen_cursor(shown, mark, rubber)

    def _write_spline(self):
        """Write the pen points into the path curve as one Bezier spline."""
        splines = self._curve.data.splines
        if self._spline_index is not None:
            spline = splines[self._spline_index]
            if not self._points or len(spline.bezier_points) > len(self._points):
                splines.remove(spline)
                self._spline_index = None
        if not self._points:
            return
        if self._spline_index is None:
            splines.new('BEZIER')
            self._spline_index = len(splines) - 1
        bezier_points = splines[self._spline_index].bezier_points
        missing = len(self._points) - len(bezier_points)
        if missing > 0:
            bezier_points.add(missing)
        inverse = self._curve.matrix_world.inverted()
        for target, (location, handle_left, handle_right), (tilt, radius) in zip(
                bezier_points, self._points, self._extras):
            target.handle_left_type = 'FREE'
            target.handle_right_type = 'FREE'
            target.co = inverse @ location
            target.handle_left = inverse @ handle_left
            target.handle_right = inverse @ handle_right
            target.tilt = tilt
            target.radius = radius
        self._curve.data.update_tag()

    def _finish(self, context, system, closed=False):
        """Keep the path in progress (closed when asked): a new path, or the picked-up one."""
        kept = len(self._points) >= 2
        continued = self._continued is not None
        if kept:
            if closed:
                self._curve.data.splines[self._spline_index].use_cyclic_u = True
            if continued:
                path_utils.capture_paths(system)
            else:
                path_utils.add_path_item(system)
        else:
            self._points.clear()
            self._normals.clear()
            self._extras.clear()
            self._write_spline()
        self._start()
        self._refresh(context, None)
        if kept:
            self._commit(system, "Continue Path" if continued else "Pen Path")


#----DRAW----
class SCATTER_OT_path_draw(_PathTool, Operator):
    bl_idname = "scatter.path_draw"
    bl_label = "Draw"
    bl_description = "Draw paths freehand on the Target Ground; each stroke becomes a path"
    bl_options = {'REGISTER'}
    tool_id = 'DRAW'

    def _start(self):
        self._stroke = []
        self._coords = []

    def list_busy(self):
        return bool(self._stroke)

    def _cursor(self, inside):
        return 'PAINT_BRUSH' if inside else 'DEFAULT'

    def _on_press(self, context, system, coord, event):
        if event.type in _FINISH_KEYS:
            return 'EXIT'
        if event.type != 'LEFTMOUSE':
            return None
        hit = self._raycast(context, coord)
        if hit is None:
            self.report({'WARNING'}, "Start the stroke on the Target Ground")
            return 'HANDLED'
        self._stroke = [hit[0]]
        self._coords = [coord]
        self._refresh(context, None)
        return 'HANDLED'

    def _on_move(self, context, system, coord, event, inside):
        if not self._stroke or (coord - self._coords[-1]).length < _DRAW_SPACING_PX:
            return
        hit = self._raycast(context, coord)
        if hit is None:
            return
        self._stroke.append(hit[0])
        self._coords.append(coord)
        self._refresh(context, None)

    def _on_release(self, context, system, coord):
        if not self._stroke:
            return False
        stroke, coords = self._stroke, self._coords
        self._start()
        if len(stroke) >= 2:
            kept = [stroke[index] for index in _simplify(coords, _DRAW_TOLERANCE_PX)]
            inverse = self._curve.matrix_world.inverted()
            points = [
                [list(inverse @ co), list(inverse @ left), list(inverse @ right), 'FREE', 'FREE']
                for co, left, right in _smooth_points(kept)
            ]
            if path_utils.write_spline(self._curve.data.splines, {"points": points}) is not None:
                self._curve.data.update_tag()
                path_utils.add_path_item(system)
                self._commit(system, "Draw Path")
        self._refresh(context, None)
        return True

    def _refresh(self, context, coord):
        points = [(location, location, location) for location in self._stroke]
        pen_utils.update_overlay(self._region, points)


#----TWEAK----
class SCATTER_OT_path_tweak(_PathTool, Operator):
    bl_idname = "scatter.path_tweak"
    bl_label = "Tweak"
    bl_description = "Move the points and handles of the paths on the Target Ground"
    bl_options = {'REGISTER'}
    tool_id = 'TWEAK'

    def _start(self):
        self._drag = None
        self._hover = None
        self._dragged = False
        self._selected = set()
        self._selected_path = None
        system = _get_active_path_system(bpy.context)
        if (_shared_selection is not None and system is not None
                and _shared_selection[0] == system.curve_obj
                and _shared_selection[1] == system.active_path_index):
            self._selected = set(_shared_selection[2])
            self._selected_path = system.active_path_index
        self._transform = None
        self._inserting = False
        self._shift_select = False
        self._box_start = None
        self._guide = None
        self._tilt_hover = False
        self._tilt_drag = None

    def list_busy(self):
        return (self._drag is not None or self._transform is not None
                or self._tilt_drag is not None or self._box_start is not None)

    def _selection(self, system):
        """Selected point indices of the active path (a selection belongs to one path)."""
        if self._selected_path != system.active_path_index:
            return set()
        spline = path_utils.get_path_spline(system, system.active_path_index)
        count = len(spline.bezier_points) if spline is not None else 0
        return {index for index in self._selected if index < count}

    def _select_all(self, system, select):
        """A: every point of the selected path (to tilt them together); Alt+A: none."""
        spline = path_utils.get_path_spline(system, system.active_path_index)
        self._selected_path = system.active_path_index
        count = len(spline.bezier_points) if spline is not None and select else 0
        self._selected = set(range(count))

    def _select(self, path_index, point_index, extend):
        if path_index != self._selected_path:
            self._selected = set()
            self._selected_path = path_index
        if extend:
            self._selected ^= {point_index}
        elif point_index not in self._selected:
            self._selected = {point_index}

    def _finish(self, context, system):
        """Leaving the tool during G / R / S or a tilt drag cancels it."""
        if self._transform is not None:
            self._end_transform(context, system, keep=False)
        if self._tilt_drag is not None:
            self._end_tilt_drag(context, system, keep=False)
        global _shared_selection
        _shared_selection = (system.curve_obj, system.active_path_index, self._selection(system))
        self._box_start = None
        path_panel.set_selection_shape(None, (), None)

    def _start_transform(self, context, system, coord, mode):
        """Start moving, rotating or scaling the selected points (or the point under the mouse)."""
        targets = self._selection(system)
        if not targets and self._hover is not None and self._hover[0] == system.active_path_index:
            targets = {self._hover[1]}
        spline = path_utils.get_path_spline(system, system.active_path_index)
        if not targets or spline is None:
            self.report({'INFO'}, "Click a point of the path first")
            return
        matrix = self._curve.matrix_world
        points = []
        for index in sorted(targets):
            point = spline.bezier_points[index]
            co = matrix @ point.co
            points.append((index, co, matrix @ point.handle_left, matrix @ point.handle_right,
                           _ground_normal_at(context, self._ground, co)))
        pivot = sum((co for _i, co, _l, _r, _n in points), Vector()) / len(points)
        normal = sum((n for _i, _c, _l, _r, n in points), Vector())
        normal = normal.normalized() if normal.length > 1e-6 else Vector((0.0, 0.0, 1.0))
        self._transform = {
            "mode": mode, "points": points, "pivot": pivot, "normal": normal,
            "start": coord, "pivot_2d": self._to_2d(pivot),
        }
        self._set_cursor(context, True)

    def _transform_location(self, coord):
        """Return a function mapping an original world point to its rotated or scaled place."""
        transform = self._transform
        pivot, center = transform["pivot"], transform["pivot_2d"]
        if center is None:
            return lambda point: point
        start, now = transform["start"] - center, coord - center
        if transform["mode"] == 'SCALE':
            factor = now.length / max(start.length, 1.0)
            return lambda point: pivot + (point - pivot) * factor
        angle = math.atan2(start.x * now.y - start.y * now.x, start.dot(now))
        view_direction = self._rv3d.view_rotation @ Vector((0.0, 0.0, -1.0))
        if transform["normal"].dot(view_direction) > 0.0:
            angle = -angle
        rotation = Quaternion(transform["normal"], angle)
        return lambda point: pivot + rotation @ (point - pivot)

    def _apply_transform(self, context, system, coord):
        """Move along the ground, or rotate / scale around the points' middle (one: handles)."""
        transform = self._transform
        spline = path_utils.get_path_spline(system, system.active_path_index)
        inverse = self._curve.matrix_world.inverted()
        pivot, normal = transform["pivot"], transform["normal"]
        if transform["mode"] == 'MOVE':
            start = _handle_on_surface_plane(self._region, self._rv3d, transform["start"],
                                             pivot, normal)
            delta = _handle_on_surface_plane(self._region, self._rv3d, coord, pivot, normal) - start
        else:
            mapped = self._transform_location(coord)
        for index, co, left, right, co_normal in transform["points"]:
            if transform["mode"] == 'MOVE':
                location, ground_normal = _closest_on_ground(context, self._ground, co + delta)
                turn = co_normal.rotation_difference(ground_normal)
                left, right = location + turn @ (left - co), location + turn @ (right - co)
            else:
                location, left, right = mapped(co), mapped(left), mapped(right)
                if len(transform["points"]) > 1:
                    offset = _closest_on_ground(context, self._ground, location)[0] - location
                    location, left, right = location + offset, left + offset, right + offset
            point = spline.bezier_points[index]
            point.handle_left_type = 'FREE'
            point.handle_right_type = 'FREE'
            point.co = inverse @ location
            point.handle_left = inverse @ left
            point.handle_right = inverse @ right
        self._curve.data.update_tag()

    def _end_transform(self, context, system, keep):
        if not keep:
            spline = path_utils.get_path_spline(system, system.active_path_index)
            inverse = self._curve.matrix_world.inverted()
            for index, co, left, right, _normal in self._transform["points"]:
                point = spline.bezier_points[index]
                point.co = inverse @ co
                point.handle_left = inverse @ left
                point.handle_right = inverse @ right
            self._curve.data.update_tag()
        self._transform = None
        if keep:
            self._commit(system, "Transform Path Points")
        self._refresh(context, None)
        self._set_cursor(context, True)

    def _over_tilt(self, context, event):
        """True when the mouse is over the Tilt field."""
        if not _mouse_in_viewport(self._area, self._region, event):
            return False
        return path_panel.hit_tilt(context.scene, self._area, self._region,
                                   event.mouse_x - self._region.x,
                                   event.mouse_y - self._region.y) is not None

    def _tilt_event(self, context, event):
        """Hover and press on the Tilt field; True when the press is taken."""
        if event.type in _MOVE_EVENTS:
            over = self._over_tilt(context, event)
            if over != self._tilt_hover:
                self._tilt_hover = over
                self._refresh(context, None)
            return False
        if event.type != 'LEFTMOUSE' or event.value != 'PRESS':
            return False
        system = self._system(context)
        if system is None or not self._over_tilt(context, event):
            return False
        spline = path_utils.get_path_spline(system, system.active_path_index)
        indices = sorted(self._selection(system))
        if spline is None or not indices:
            return True
        values = [(index, spline.bezier_points[index].tilt) for index in indices]
        self._tilt_drag = {
            "x": event.mouse_x, "values": values, "changed": False, "moved": False, "text": None,
            "mean": sum(tilt for _index, tilt in values) / len(values),
        }
        self._refresh(context, None)
        self._set_cursor(context, False)
        return True

    def _apply_tilt(self, system, event):
        """Set the selected points to the angle shown in the Tilt field."""
        drag = self._tilt_drag
        pixels = event.mouse_x - drag["x"]
        if not drag["moved"] and abs(pixels) < _DRAG_THRESHOLD_PX:
            return
        drag["moved"] = True
        delta = pixels * _TILT_PER_PX
        if event.shift:
            delta *= _FINE_FACTOR
        if event.ctrl:
            delta = round((drag["mean"] + delta) / _TILT_SNAP) * _TILT_SNAP - drag["mean"]
        self._set_tilt(system, drag["mean"] + delta)

    def _set_tilt(self, system, angle):
        drag = self._tilt_drag
        points = path_utils.get_path_spline(system, system.active_path_index).bezier_points
        for index, _tilt in drag["values"]:
            points[index].tilt = angle
        drag["changed"] = any(abs(tilt - angle) > 1e-9 for _index, tilt in drag["values"])
        self._curve.data.update_tag()

    def _end_tilt_drag(self, context, system, keep):
        drag = self._tilt_drag
        self._tilt_drag = None
        if not keep:
            points = path_utils.get_path_spline(system, system.active_path_index).bezier_points
            for index, tilt in drag["values"]:
                points[index].tilt = tilt
            self._curve.data.update_tag()
        elif drag["changed"]:
            self._commit(system, "Path Tilt")
        self._refresh(context, None)

    def _tilt_modal(self, context, system, event):
        """A tilt drag: release / Enter keeps, Esc / right-click cancels."""
        drag = self._tilt_drag
        if drag["text"] is not None:
            if event.type == 'MIDDLEMOUSE' or event.type.startswith(_VIEW_EVENT_PREFIXES):
                return {'PASS_THROUGH'}
            if event.value != 'PRESS':
                return {'RUNNING_MODAL'}
            text = drag["text"]
            if event.type in _CANCEL_KEYS:
                self._end_tilt_drag(context, system, keep=False)
            elif event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}:
                try:
                    angle = float(text)
                except ValueError:
                    if text:
                        return {'RUNNING_MODAL'}
                else:
                    self._set_tilt(system, math.radians(angle))
                self._end_tilt_drag(context, system, keep=True)
            elif event.type == 'BACK_SPACE':
                drag["text"] = text[:-1]
            else:
                char = event.unicode.replace(",", ".")
                if char and len(text) < 10 and (char in "0123456789" or
                        (char == "." and "." not in text) or (char == "-" and not text)):
                    drag["text"] += char
            self._refresh(context, None)
            return {'RUNNING_MODAL'}
        if event.type == 'MOUSEMOVE' or event.type in _MODIFIER_KEYS:
            self._apply_tilt(system, event)
            self._refresh(context, None)
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if drag["moved"]:
                self._end_tilt_drag(context, system, keep=True)
            else:
                drag["text"] = ""
                self._refresh(context, None)
        elif event.value == 'PRESS' and event.type in {'RET', 'NUMPAD_ENTER'}:
            self._end_tilt_drag(context, system, keep=True)
        elif event.value == 'PRESS' and event.type in _CANCEL_KEYS:
            self._end_tilt_drag(context, system, keep=False)
        elif event.type == 'MIDDLEMOUSE' or event.type.startswith(_VIEW_EVENT_PREFIXES):
            return {'PASS_THROUGH'}
        self._set_cursor(context, False)
        return {'RUNNING_MODAL'}

    def _dispatch(self, context, event):
        """During G / R / S: click / Enter keeps, Esc / right-click cancels, navigation passes.
        The Tilt field takes a press and the drag after it."""
        self._shift_select = event.shift and not event.ctrl
        if self._box_start is not None and event.type == 'ESC' and event.value == 'PRESS':
            self._box_start = None
            path_panel.set_selection_shape(None, (), None)
            self._region.tag_redraw()
            return {'RUNNING_MODAL'}
        if self._transform is None and self._tilt_drag is None:
            if self._tilt_event(context, event):
                return {'RUNNING_MODAL'}
            return super()._dispatch(context, event)
        system = self._system(context)
        if system is None:
            self._transform = self._tilt_drag = None
            return super()._dispatch(context, event)
        if event.type == 'INBETWEEN_MOUSEMOVE':
            return {'RUNNING_MODAL'}
        if self._tilt_drag is not None:
            return self._tilt_modal(context, system, event)
        coord = Vector((event.mouse_x - self._region.x, event.mouse_y - self._region.y))
        if event.type in _MOVE_EVENTS:
            self._apply_transform(context, system, coord)
            self._refresh(context, coord)
            return {'RUNNING_MODAL'}
        if event.value == 'PRESS' and event.type in _CONFIRM_KEYS:
            self._end_transform(context, system, keep=True)
            return {'RUNNING_MODAL'}
        if event.value == 'PRESS' and event.type in _CANCEL_KEYS:
            self._end_transform(context, system, keep=False)
            return {'RUNNING_MODAL'}
        if event.type == 'MIDDLEMOUSE' or event.type.startswith(_VIEW_EVENT_PREFIXES):
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}

    def _elements(self, system):
        """Return the pickable (kind, path, point, side, 2D): every visible path's points, the
        selected path's handles (a press on another path's point selects it and drags at once,
        like a vertex in Edit Mode)."""
        matrix = self._curve.matrix_world
        elements = []
        for path_index, spline in path_utils.path_spline_pairs(system):
            for point_index, point in enumerate(spline.bezier_points):
                anchor = matrix @ point.co
                screen = self._to_2d(anchor)
                if screen is not None:
                    elements.append(('ANCHOR', path_index, point_index, None, screen))
                if path_index != system.active_path_index:
                    continue
                for side, handle in (('LEFT', point.handle_left), ('RIGHT', point.handle_right)):
                    if (handle - point.co).length < 1e-6:
                        continue
                    screen = self._to_2d(matrix @ handle)
                    if screen is not None:
                        elements.append(('HANDLE', path_index, point_index, side, screen))
        return elements

    def _pick(self, system, coord):
        """Pick nearby points with a scaled radius and prefer the active path on ties."""
        radius = 14.0 * (bpy.context.preferences.system.ui_scale or 1.0)
        best, best_score = None, float('inf')
        for element in self._elements(system):
            distance = (element[4] - coord).length
            if distance > radius:
                continue
            score = distance + (2.0 if element[0] == 'HANDLE' else 0.0)
            if element[1] != system.active_path_index:
                score += _OTHER_PATH_PENALTY_PX
            if score < best_score:
                best, best_score = element, score
        return best

    def _pick_path(self, system, coord):
        matrix = self._curve.matrix_world
        best, best_distance = None, _PATH_PICK_DISTANCE_PX
        for path_index, spline in path_utils.path_spline_pairs(system):
            line = pen_utils.sample_path(pen_utils.spline_world_points(spline, matrix),
                                         spline.use_cyclic_u)
            screen = [point for point in (self._to_2d(location) for location in line) if point]
            distance = _distance_to_polyline(coord, screen)
            if distance is not None and distance <= best_distance:
                best, best_distance = path_index, distance
        return best

    def _on_press(self, context, system, coord, event):
        if event.type == 'RIGHTMOUSE':
            return 'HANDLED'
        if event.type in {'RET', 'NUMPAD_ENTER'}:
            return 'EXIT'
        if event.type in _REMOVE_KEYS:
            self._remove_point(context, system)
            return 'HANDLED'
        if event.type == 'A' and not (event.ctrl or event.shift or event.oskey):
            self._select_all(system, not event.alt)
            self._refresh(context, coord)
            return 'HANDLED'
        if event.type in _TRANSFORM_KEYS and not (event.ctrl or event.alt or event.oskey):
            self._start_transform(context, system, coord, _TRANSFORM_KEYS[event.type])
            return 'HANDLED'
        if event.type != 'LEFTMOUSE':
            return None
        if event.ctrl and event.shift:
            self._insert_point(context, system, coord)
            return 'HANDLED'
        if event.shift:
            self._box_start = coord.copy()
            self._shift_select = True
            return 'HANDLED'
        element = self._pick(system, coord)
        if event.alt and element is not None and element[0] == 'ANCHOR':
            system.active_path_index = element[1]
            self._toggle_corner(context, system, element[1], element[2])
            return 'HANDLED'
        if element is None:
            self._selected = set()
            path_index = self._pick_path(system, coord)
            if path_index is not None:
                system.active_path_index = path_index
            self._refresh(context, coord)
            return 'HANDLED'
        kind, path_index, point_index, side, _screen = element
        system.active_path_index = path_index
        if path_index != self._selected_path or point_index not in self._selected:
            self._select(path_index, point_index, False)
        if kind == 'ANCHOR' and event.shift:
            self._refresh(context, coord)
            return 'HANDLED'
        spline = path_utils.get_path_spline(system, path_index)
        point = spline.bezier_points[point_index]
        matrix = self._curve.matrix_world
        anchor = matrix @ point.co
        self._drag = {
            "kind": kind, "path": path_index, "point": point_index, "side": side,
            "press": coord, "anchor": anchor, "screen_offset": _screen - coord,
            "left": matrix @ point.handle_left, "right": matrix @ point.handle_right,
            "normal": _ground_normal_at(context, self._ground, anchor),
        }
        self._drag["points"] = [
            (index, matrix @ spline.bezier_points[index].co,
             matrix @ spline.bezier_points[index].handle_left,
             matrix @ spline.bezier_points[index].handle_right)
            for index in sorted(self._selection(system))
        ]
        self._hover = (path_index, point_index)
        self._dragged = False
        self._refresh(context, coord)
        return 'HANDLED'

    def _takes_alt_click(self, system, coord):
        return self._pick(system, coord) is not None

    def _cursor(self, inside):
        """The hand over the whole viewport; the crosshair while Ctrl+Shift insert is held; the
        horizontal arrows over the Tilt field."""
        if inside and (self._shift_select or self._box_start is not None):
            return 'CROSSHAIR'
        if self._tilt_drag is not None or (self._tilt_hover and self._drag is None):
            return 'MOVE_X'
        if self._drag is None and self._transform is None and inside and self._inserting:
            return 'CROSSHAIR'
        return 'HAND' if inside or self._drag is not None or self._transform else 'DEFAULT'

    def _on_move(self, context, system, coord, event, inside):
        if self._box_start is not None:
            path_panel.set_selection_shape('BOX', (coord,), self._box_start)
            self._region.tag_redraw()
            return
        if self._drag is not None and event.type == 'INBETWEEN_MOUSEMOVE':
            return
        if self._drag is None:
            self._inserting = inside and event.ctrl and event.shift
            guide = self._insert_guide(context, system, coord) if self._inserting else None
            element = self._pick(system, coord) if inside and not self._inserting else None
            hover = (element[1], element[2]) if element is not None else None
            if hover != self._hover or guide is not None or self._guide is not None:
                self._hover = hover
                self._guide = guide
                self._refresh(context, coord)
            return
        if not self._dragged and (coord - self._drag["press"]).length < _DRAG_THRESHOLD_PX:
            return
        self._dragged = True
        if self._drag["kind"] == 'ANCHOR':
            self._move_anchor(context, system, coord)
        else:
            self._move_handle(system, coord, event)
        self._refresh(context, coord)

    def _drag_point(self, system):
        spline = path_utils.get_path_spline(system, self._drag["path"])
        return spline.bezier_points[self._drag["point"]]

    def _move_anchor(self, context, system, coord):
        """Move a point onto the ground under the mouse; its handles turn with the surface."""
        drag = self._drag
        hit = self._raycast(context, coord + drag["screen_offset"])
        if hit is None:
            return
        location, normal = hit
        inverse = self._curve.matrix_world.inverted()
        spline = path_utils.get_path_spline(system, drag["path"])
        delta = location - drag["anchor"]
        for index, co, left, right in drag["points"]:
            target, ground_normal = _closest_on_ground(context, self._ground, co + delta)
            original_normal = _ground_normal_at(context, self._ground, co)
            turn = original_normal.rotation_difference(ground_normal)
            point = spline.bezier_points[index]
            point.handle_left_type = point.handle_right_type = 'FREE'
            point.co = inverse @ target
            point.handle_left = inverse @ (target + turn @ (left - co))
            point.handle_right = inverse @ (target + turn @ (right - co))
        self._curve.data.update_tag()

    def _move_handle(self, system, coord, event):
        """Drag a handle on the ground's tangent plane; the opposite one follows unless broken."""
        drag = self._drag
        anchor = drag["anchor"]
        handle = _handle_on_surface_plane(self._region, self._rv3d, coord, anchor, drag["normal"])
        moved, other = ("left", "right") if drag["side"] == 'LEFT' else ("right", "left")
        moved_vector = drag[moved] - anchor
        other_vector = drag[other] - anchor
        point = self._drag_point(system)
        point.handle_left_type = 'FREE'
        point.handle_right_type = 'FREE'
        inverse = self._curve.matrix_world.inverted()
        values = {moved: handle, other: drag[other]}
        smooth = (
            moved_vector.length > 1e-6 and other_vector.length > 1e-6
            and moved_vector.normalized().dot(other_vector.normalized()) < _ALIGNED_DOT
        )
        if smooth and not event.alt and (handle - anchor).length > 1e-6:
            values[other] = anchor - (handle - anchor).normalized() * other_vector.length
        point.handle_left = inverse @ values["left"]
        point.handle_right = inverse @ values["right"]
        self._curve.data.update_tag()

    def _on_release(self, context, system, coord):
        if self._box_start is not None:
            start = self._box_start
            self._box_start = None
            selected = set(self._selection(system))
            click = (coord - start).length < _DRAG_THRESHOLD_PX
            for kind, path_index, index, _side, screen in self._elements(system):
                if kind != 'ANCHOR' or path_index != system.active_path_index:
                    continue
                hit = (screen - coord).length <= _PICK_DISTANCE_PX if click else (
                    min(start.x, coord.x) <= screen.x <= max(start.x, coord.x)
                    and min(start.y, coord.y) <= screen.y <= max(start.y, coord.y))
                if hit:
                    if click and index in selected:
                        selected.remove(index)
                    else:
                        selected.add(index)
            self._selected = selected
            self._selected_path = system.active_path_index
            path_panel.set_selection_shape(None, (), None)
            self._refresh(context, coord)
            return True
        if self._drag is None:
            return False
        dragged = self._dragged
        self._drag = None
        self._dragged = False
        if dragged:
            self._commit(system, "Tweak Path")
        self._refresh(context, coord)
        return True

    def _remove_point(self, context, system):
        """Remove the point under the mouse; a path left with one point is deleted."""
        if self._drag is not None:
            return
        selected = self._selection(system)
        path_index = system.active_path_index
        if not selected:
            if self._hover is None:
                return
            path_index, point_index = self._hover
            selected = {point_index}
        spline = path_utils.get_path_spline(system, path_index)
        if spline is None:
            return
        data = path_utils.read_spline(spline)
        data["points"] = [point for index, point in enumerate(data["points"]) if index not in selected]
        self._selected.clear()
        if len(data["points"]) < 2:
            path_utils.remove_path(system, path_index)
        else:
            path_utils.replace_path_points(system, path_index, data)
        self._hover = None
        self._commit(system, "Remove Path Point")
        self._refresh(context, None)

    def _toggle_corner(self, context, system, path_index, point_index):
        """Alt + click a point: a curve point becomes a corner (no handles), a corner gets
        smooth handles along its neighbours, lying on the ground."""
        spline = path_utils.get_path_spline(system, path_index)
        data = path_utils.read_spline(spline)
        points = data["points"]
        matrix = self._curve.matrix_world
        co, left, right = (matrix @ Vector(value) for value in points[point_index][:3])
        if (left - co).length > 1e-6 or (right - co).length > 1e-6:
            left = right = co
        else:
            count, last = len(points), len(points) - 1
            if data.get("cyclic"):
                before, after = (point_index - 1) % count, (point_index + 1) % count
            else:
                before, after = max(point_index - 1, 0), min(point_index + 1, last)
            tangent = (matrix @ Vector(points[after][0]) - matrix @ Vector(points[before][0])) / 6.0
            normal = _ground_normal_at(context, self._ground, co)
            tangent -= normal * tangent.dot(normal)
            left, right = co - tangent, co + tangent
        inverse = matrix.inverted()
        points[point_index][1:5] = [list(inverse @ left), list(inverse @ right), 'FREE', 'FREE']
        path_utils.replace_path_points(system, path_index, data)
        self._select(path_index, point_index, False)
        self._commit(system, "Convert Path Point")
        self._refresh(context, None)

    def _insert_guide(self, context, system, coord):
        """Return the ground location and mouse of the active path insert preview."""
        spline = path_utils.get_path_spline(system, system.active_path_index)
        if spline is None or len(spline.bezier_points) < 2:
            return None
        found = self._segment_at(spline, coord)
        if found is None:
            return None
        index, t = found
        points = spline.bezier_points
        point, following = points[index], points[(index + 1) % len(points)]
        matrix = self._curve.matrix_world
        location = _bezier(matrix @ point.co, matrix @ point.handle_right,
                           matrix @ following.handle_left, matrix @ following.co, t)
        return _closest_on_ground(context, self._ground, location)[0], coord

    def _segment_at(self, spline, coord):
        """Return (point index, t) of the curve spot nearest the mouse, or None off screen."""
        matrix = self._curve.matrix_world
        points = spline.bezier_points
        best, best_distance = None, math.inf
        count = len(points) if spline.use_cyclic_u else len(points) - 1
        for index in range(count):
            point = points[index]
            following = points[(index + 1) % len(points)]
            controls = (matrix @ point.co, matrix @ point.handle_right,
                        matrix @ following.handle_left, matrix @ following.co)
            for step in range(1, _INSERT_SAMPLES):
                t = step / _INSERT_SAMPLES
                screen = self._to_2d(_bezier(*controls, t))
                if screen is not None and (screen - coord).length < best_distance:
                    best, best_distance = (index, t), (screen - coord).length
        return best

    def _insert_point(self, context, system, coord):
        """Split the active path under the mouse with a new point on the ground."""
        path_index = system.active_path_index
        spline = path_utils.get_path_spline(system, path_index)
        if spline is None or len(spline.bezier_points) < 2:
            return
        found = self._segment_at(spline, coord)
        if found is None:
            return
        index, t = found
        data = path_utils.read_spline(spline)
        points = data["points"]
        following = (index + 1) % len(points)
        p0, p1 = Vector(points[index][0]), Vector(points[index][2])
        p2, p3 = Vector(points[following][1]), Vector(points[following][0])
        a, b, c = p0.lerp(p1, t), p1.lerp(p2, t), p2.lerp(p3, t)
        left, right = a.lerp(b, t), b.lerp(c, t)
        co = left.lerp(right, t)
        matrix = self._curve.matrix_world
        offset = matrix.inverted() @ _closest_on_ground(context, self._ground, matrix @ co)[0] - co
        (tilt_a, radius_a), (tilt_b, radius_b) = (
            path_utils.point_extras(points[index]), path_utils.point_extras(points[following]))
        points[index][2:5] = [list(a), 'FREE', 'FREE']
        points[following][1] = list(c)
        points[following][3:5] = ['FREE', 'FREE']
        points.insert(index + 1, [list(co + offset), list(left + offset), list(right + offset),
                                  'FREE', 'FREE', tilt_a + (tilt_b - tilt_a) * t,
                                  radius_a + (radius_b - radius_a) * t])
        path_utils.replace_path_points(system, path_index, data)
        self._select(path_index, index + 1, False)
        self._commit(system, "Insert Path Point")
        self._refresh(context, coord)

    def _refresh(self, context, coord):
        system = self._system(context) if context is not None else None
        if system is None:
            return
        matrix = self._curve.matrix_world
        anchors, handles, filled, chosen, chosen_handles = [], [], [], [], []
        selected = self._selection(system)
        active_points = []
        for path_index, spline in path_utils.path_spline_pairs(system):
            active = path_index == system.active_path_index
            for point_index, point in enumerate(spline.bezier_points):
                anchor = matrix @ point.co
                hovered = (path_index, point_index) == self._hover
                if not (active or hovered):
                    continue
                anchors.append(anchor)
                if hovered:
                    filled.append(anchor)
                if not active:
                    continue
                pairs = [(anchor, matrix @ point.handle_left),
                         (anchor, matrix @ point.handle_right)]
                if point_index in selected:
                    chosen.append(anchor)
                    chosen_handles += pairs
                    active_points.append(point)
                else:
                    handles += pairs
        pen_utils.update_overlay(self._region, (), anchors, handles, filled, guide=self._guide,
                                 selected=chosen, selected_handles=chosen_handles)
        path_panel.set_tilt_field(
            sum(p.tilt for p in active_points) / len(active_points) if active_points else None,
            self._tilt_hover, self._tilt_drag is not None,
            self._tilt_drag["text"] if self._tilt_drag else None,
        )


#----SELECTION----
def _selected_edge_chains(obj):
    """Copy selected, unbranched mesh edges into ordered world-space point chains."""
    mesh = bmesh.from_edit_mesh(obj.data)
    indices = {vertex: index for index, vertex in enumerate(mesh.verts)}
    adjacency = {}
    coordinates = {}
    for edge in mesh.edges:
        if not edge.select or edge.hide:
            continue
        a, b = (indices[vertex] for vertex in edge.verts)
        adjacency.setdefault(a, []).append(b)
        adjacency.setdefault(b, []).append(a)
        for vertex in edge.verts:
            coordinates[indices[vertex]] = obj.matrix_world @ vertex.co
    if not adjacency:
        raise ValueError("Select at least one edge on the Target Ground")
    if any(len(neighbors) > 2 for neighbors in adjacency.values()):
        raise ValueError("Selected edges branch; select separate loops or open chains")
    remaining = set(adjacency)
    chains = []
    for seed in sorted(adjacency):
        if seed not in remaining:
            continue
        component = set()
        pending = [seed]
        while pending:
            vertex = pending.pop()
            if vertex in component:
                continue
            component.add(vertex)
            pending.extend(n for n in adjacency[vertex] if n not in component)
        endpoints = sorted(v for v in component if len(adjacency[v]) == 1)
        start = endpoints[0] if endpoints else min(component)
        ordered = []
        previous, current = None, start
        while True:
            ordered.append(coordinates[current].copy())
            neighbors = sorted(n for n in adjacency[current] if n != previous)
            if not neighbors or neighbors[0] == start:
                break
            previous, current = current, neighbors[0]
        chains.append((ordered, not endpoints))
        remaining.difference_update(component)
    return chains


class SCATTER_OT_path_from_selected_edges(Operator):
    bl_idname = "scatter.path_from_selected_edges"
    bl_label = "Create Path from Selected Edges"
    bl_description = "Copy selected edge loops or chains into editable RAF paths; keep the mesh intact"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.edit_object
        if obj is None or obj.type != 'MESH':
            cls.poll_message_set("Select edges on a Target Ground in Mesh Edit Mode")
            return False
        if len(context.objects_in_mode) != 1:
            cls.poll_message_set("Edit one Target Ground at a time")
            return False
        if not any(ground.target_object == obj for ground in context.scene.scatter_grounds):
            cls.poll_message_set("Add this mesh as a Target Ground first")
            return False
        return _active_tool is None

    def invoke(self, context, event):
        result = self.execute(context)
        if result == {'FINISHED'} and context.area and context.area.type == 'VIEW_3D':
            region = _find_window_region(context.area)
            if region is not None:
                with context.temp_override(region=region):
                    bpy.ops.scatter.path_tweak('INVOKE_DEFAULT')
        return result

    def execute(self, context):
        source = context.edit_object
        try:
            chains = _selected_edge_chains(source)
        except ValueError as error:
            self.report({'WARNING'}, str(error))
            return {'CANCELLED'}
        scene = context.scene
        ground_index = next(i for i, ground in enumerate(scene.scatter_grounds)
                            if ground.target_object == source)
        ground = scene.scatter_grounds[ground_index]
        index = ground.active_scatter_system_index
        system = ground.scatter_systems[index] if 0 <= index < len(ground.scatter_systems) else None
        if system is not None and (system.system_type != 'PATH' or system.curve_obj is None):
            system = None
        if system is not None and (system.curve_obj.hide_get() or system.curve_obj.hide_viewport):
            self.report({'WARNING'}, "Unhide the active path system first")
            return {'CANCELLED'}
        bpy.ops.object.mode_set(mode='OBJECT')
        scene.active_ground_index = ground_index
        if system is None:
            system, warning = system_ops.create_system(context, ground, 'PATH')
            if warning:
                self.report({'WARNING'}, warning)
        path_utils.sync_path_items(system)
        context.view_layer.update()
        inverse = system.curve_obj.matrix_world.inverted_safe()
        for coordinates, cyclic in chains:
            points = []
            for co in coordinates:
                local = list(inverse @ co)
                points.append([local, local[:], local[:], 'VECTOR', 'VECTOR', 0.0, 1.0])
            path_utils.write_spline(system.curve_obj.data.splines, {
                "points": points, "cyclic": cyclic,
            })
            path_utils.add_path_item(system)
        system.curve_obj.data.update_tag()
        mirror_utils.sync_system(system)
        for obj in context.selected_objects:
            obj.select_set(False)
        system.curve_obj.select_set(True)
        context.view_layer.objects.active = system.curve_obj
        _tag_view3d_redraw(context)
        self.report({'INFO'}, f"Created {len(chains)} path(s) from selected edges")
        return {'FINISHED'}


class SCATTER_OT_edit_paths(Operator):
    bl_idname = "scatter.edit_paths"
    bl_label = "Edit Path"
    bl_description = "Create a path with Pen or edit existing paths with Tweak"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return _PathTool.poll(context) and _active_tool is None

    def invoke(self, context, event):
        system = _get_active_path_system(context)
        name = "path_tweak" if system.paths else "path_pen"
        result = getattr(bpy.ops.scatter, name)('INVOKE_DEFAULT')
        return {'FINISHED'} if 'RUNNING_MODAL' in result else {'CANCELLED'}


class SCATTER_OT_exit_path_tool(Operator):
    bl_idname = "scatter.exit_path_tool"
    bl_label = "Exit Path Tool"
    bl_description = "Leave the running path tool; the path in progress is kept"
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, context):
        return _active_tool is not None

    def execute(self, context):
        tool = _live_tool(context)
        if tool is not None:
            tool._stop(context)
        return {'FINISHED'}


#----PATH LIST----
class SCATTER_OT_path_mirror_offset(Operator):
    bl_idname = "scatter.path_mirror_offset"
    bl_label = "Mirror Offset"
    bl_description = "Drag to adjust or click and type; Shift adjusts finely, Esc cancels"
    bl_options = {'INTERNAL', 'UNDO', 'BLOCKING'}
    start_x: IntProperty(default=-1, options={'HIDDEN'})

    def invoke(self, context, event):
        self._system = _get_active_path_system(context)
        if self._system is None:
            return {'CANCELLED'}
        self._settings = mirror_utils.settings(self._system)
        self._initial = self._settings.mirror_offset
        self._x = self.start_x if self.start_x >= 0 else event.mouse_x
        self._moved = False
        self._text = None
        self._step = max(context.region_data.view_distance, 0.001) / max(context.region.width, 1)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _finish(self, context, keep):
        if not keep:
            self._settings.mirror_offset = self._initial
        path_panel.set_offset_text(None)
        context.window.cursor_modal_restore()
        _tag_view3d_redraw(context)
        return {'FINISHED'} if keep else {'CANCELLED'}

    def cancel(self, context):
        self._finish(context, False)

    def modal(self, context, event):
        if event.value == 'PRESS' and event.type in _CANCEL_KEYS:
            return self._finish(context, False)
        if self._text is not None:
            if event.value == 'PRESS':
                if event.type in {'RET', 'NUMPAD_ENTER', 'LEFTMOUSE'}:
                    try:
                        value = float(self._text) if self._text else self._initial
                    except ValueError:
                        return {'RUNNING_MODAL'}
                    if not math.isfinite(value):
                        return {'RUNNING_MODAL'}
                    self._settings.mirror_offset = value
                    return self._finish(context, True)
                if event.type == 'BACK_SPACE':
                    self._text = self._text[:-1]
                elif event.unicode and event.unicode in '0123456789.-+eE':
                    self._text += event.unicode
                path_panel.set_offset_text(self._text + '|')
        elif event.type in _MOVE_EVENTS:
            delta = event.mouse_x - self._x
            if self._moved or abs(delta) >= _DRAG_THRESHOLD_PX:
                self._moved = True
                self._settings.mirror_offset = self._initial + delta * self._step * (0.1 if event.shift else 1.0)
                context.window.cursor_modal_set('SCROLL_X')
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            if self._moved:
                return self._finish(context, True)
            self._text = ''
            path_panel.set_offset_text('|')
        elif event.value == 'PRESS' and event.unicode and event.unicode in '0123456789.-+':
            self._text = event.unicode
            path_panel.set_offset_text(self._text + '|')
        _tag_view3d_redraw(context)
        return {'RUNNING_MODAL'}


class SCATTER_OT_path_panel_click(Operator):
    bl_idname = "scatter.path_panel_click"
    bl_label = "Path List"
    bl_description = "Click a path to select it; the eye hides a path, × deletes it"
    bl_options = {'INTERNAL', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _get_active_path_system(context) is not None

    def invoke(self, context, event):
        slot = path_panel.hit_list(
            context.scene, context.area, context.region,
            event.mouse_region_x, event.mouse_region_y,
        )
        if slot is None or slot == 'PANEL':
            return {'CANCELLED'}
        kind, path_index = slot
        scene = context.scene
        system = _get_active_path_system(context)
        tool = _live_tool(context)
        if tool is None:
            return {'CANCELLED'}
        if kind == 'TOOL':
            if tool.list_busy():
                return {'CANCELLED'}
            tool._switch_tool(context, path_index)
            _tag_view3d_redraw(context)
            return {'FINISHED'}
        if kind in {'MIRROR_AXIS', 'MIRROR_OFFSET'}:
            if tool.list_busy():
                return {'CANCELLED'}
            if kind == 'MIRROR_OFFSET':
                bpy.ops.scatter.path_mirror_offset('INVOKE_DEFAULT')
            else:
                path = mirror_utils.settings(system)
                if event.shift:
                    mirror_utils.toggle_axis(path, path_index)
                else:
                    path.mirror_axes = 1 << 'XYZ'.index(path_index)
                mirror_utils.sync_system(system)
                pen_utils.prepare_mirror_overlay(system)
                _tag_view3d_redraw(context)
            return {'FINISHED'}
        if kind == 'MIRROR':
            if tool.list_busy():
                return {'CANCELLED'}
            path = mirror_utils.settings(system)
            path.mirror_enabled = not path.mirror_enabled
            mirror_utils.sync_system(system)
            pen_utils.prepare_mirror_overlay(system)
            tool.after_list_edit(context)
            _tag_view3d_redraw(context)
            return {'FINISHED'}
        if kind not in {'OVERLAY', 'BEHIND'}:
            path_index += tool.settle(context)
        if kind == 'OVERLAY':
            scene.scatter_path_overlay = not scene.scatter_path_overlay
        elif kind == 'BEHIND':
            scene.scatter_path_backface = not scene.scatter_path_backface
        elif kind == 'ROW':
            if path_index == system.active_path_index:
                return {'CANCELLED'}
            system.active_path_index = path_index
            self._select_curve(context, system.curve_obj)
        elif kind == 'EYE':
            path_utils.set_path_hidden(system, path_index, not system.paths[path_index].hidden)
        elif kind == 'DELETE':
            path_utils.remove_path(system, path_index)
        pen_utils.mark_paths_dirty()
        tool.after_list_edit(context)
        _tag_view3d_redraw(context)
        return {'FINISHED'}

    @staticmethod
    def _select_curve(context, curve_obj):
        if curve_obj.select_get() and context.view_layer.objects.active == curve_obj:
            return
        for obj in context.selected_objects:
            obj.select_set(False)
        curve_obj.select_set(True)
        context.view_layer.objects.active = curve_obj


#----PATH MODE----
class SCATTER_OT_set_path_mode(Operator):
    bl_idname = "scatter.set_path_mode"
    bl_label = "Set Path Mode"
    bl_description = (
        "Even places stitches at a fixed spacing; Random scatters jittered instances. "
        "Each mode keeps its own settings"
    )
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(
        items=(
            ('EVEN', "Even", "Stitches at a fixed spacing along the paths"),
            ('RANDOM', "Random", "Jittered instances along the paths"),
        ),
        default='EVEN',
    )

    @classmethod
    def poll(cls, context):
        return _is_list_editable(context)

    def execute(self, context):
        system = _get_active_path_system(context)
        try:
            geonodes_utils.set_path_mode(system, self.mode)
        except RuntimeError as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class SCATTER_OT_reset_path_settings(Operator):
    bl_idname = "scatter.reset_path_settings"
    bl_label = "Reset Path Settings"
    bl_description = "Put every setting of the current path mode back to its default"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        system = _get_active_path_system(context)
        return _is_list_editable(context) and geonodes_utils.get_path_modifier(system) is not None

    def execute(self, context):
        try:
            geonodes_utils.reset_path_settings(_get_active_path_system(context))
        except RuntimeError as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        return {'FINISHED'}


class SCATTER_OT_set_stitch_type(Operator):
    bl_idname = "scatter.set_stitch_type"
    bl_label = "Set Stitching Type"
    bl_description = "Stitch shape placed along the paths; the other settings stay the same"
    bl_options = {'REGISTER', 'UNDO'}

    stitch: StringProperty(default="Straight", options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return _get_active_path_system(context) is not None

    def execute(self, context):
        system = _get_active_path_system(context)
        if not geonodes_utils.set_stitch_type(system, self.stitch):
            return {'CANCELLED'}
        return {'FINISHED'}


class SCATTER_OT_set_path_element_option(Operator):
    bl_idname = "scatter.set_path_element_option"
    bl_label = "Set Path Element Option"
    bl_description = "Choose the element or shape placed along the paths"
    bl_options = {'REGISTER', 'UNDO'}

    socket: StringProperty(options={'HIDDEN'})
    value: StringProperty(options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        return "Use " + properties.value + " along the paths"

    @classmethod
    def poll(cls, context):
        modifier = geonodes_utils.get_path_modifier(_get_active_path_system(context))
        return geonodes_utils.get_path_mode(modifier) == 'EVEN'

    def execute(self, context):
        if self.socket not in {"Element", "Stitching Type", "Bolt Type"}:
            return {'CANCELLED'}
        modifier = geonodes_utils.get_path_modifier(_get_active_path_system(context))
        items = geonodes_utils.get_menu_socket_items(modifier, self.socket)
        if self.value not in items:
            return {'CANCELLED'}
        if not geonodes_utils.set_modifier_input_value(modifier, self.socket, items[self.value]):
            return {'CANCELLED'}
        return {'FINISHED'}


class SCATTER_OT_toggle_path_rings(Operator):
    bl_idname = "scatter.toggle_path_rings"
    bl_label = "Use Rings"
    bl_description = "Add a ring beneath each bolt"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        modifier = geonodes_utils.get_path_modifier(_get_active_path_system(context))
        return geonodes_utils.get_path_mode(modifier) == 'EVEN' and geonodes_utils.get_menu_socket_label(modifier, "Element") == 'Bolt'

    def execute(self, context):
        modifier = geonodes_utils.get_path_modifier(_get_active_path_system(context))
        value = bool(geonodes_utils.get_modifier_input_value(modifier, "Use Ring", False))
        geonodes_utils.set_modifier_input_value(modifier, "Use Ring", not value)
        return {'FINISHED'}


def _stitch_material(context):
    """Return the material assigned to the active Stitching modifier."""
    modifier = geonodes_utils.get_path_modifier(_get_active_path_system(context))
    if geonodes_utils.get_path_mode(modifier) != 'EVEN' or geonodes_utils.get_menu_socket_label(modifier, "Element") != 'Stitch':
        return None
    return geonodes_utils.get_modifier_input_value(modifier, "Material")


class SCATTER_OT_add_stitch_uv(Operator):
    bl_idname = "scatter.add_stitch_uv"
    bl_label = "Add UV Attribute"
    bl_description = "Add a stitchUV Attribute node inside a UV frame in the assigned material"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        material = _stitch_material(context)
        return material is not None and material.is_editable and (
            material.node_tree is None or material.node_tree.is_editable)

    def execute(self, context):
        material = _stitch_material(context)
        if material is None:
            return {'CANCELLED'}
        material.use_nodes = True
        nodes = material.node_tree.nodes
        attribute = next((node for node in nodes if node.bl_idname == 'ShaderNodeAttribute'
                          and node.attribute_name == "stitchUV" and node.attribute_type == 'GEOMETRY'), None)
        if attribute is not None and attribute.parent is not None and attribute.parent.label == "UV":
            return {'FINISHED'}
        frame = nodes.new('NodeFrame')
        frame.name = "UV"
        frame.label = "UV"
        frame.label_size = 24
        others = [node for node in nodes if node != frame and node.parent is None]
        frame.location = (min((node.location.x for node in others), default=0) - 280,
                          max((node.location.y for node in others), default=0))
        if attribute is None:
            attribute = nodes.new('ShaderNodeAttribute')
            attribute.attribute_type = 'GEOMETRY'
            attribute.attribute_name = "stitchUV"
        attribute.parent = frame
        attribute.location = (20, -40)
        attribute.width = 180
        return {'FINISHED'}


class SCATTER_OT_toggle_path_instances(Operator):
    bl_idname = "scatter.toggle_path_instances"
    bl_label = "Use Instances"
    bl_description = "Enable object or collection instances on the path"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        system = _get_active_path_system(context)
        modifier = geonodes_utils.get_path_modifier(system)
        return (
            geonodes_utils.get_path_mode(modifier) == 'RANDOM'
            and not geonodes_utils.get_modifier_input_value(
                modifier, geonodes_utils.USE_INSTANCES_SOCKET, False,
            )
        )

    def execute(self, context):
        if not geonodes_utils.toggle_path_instances(_get_active_path_system(context)):
            return {'CANCELLED'}
        return {'FINISHED'}


classes = (
    SCATTER_OT_path_pen,
    SCATTER_OT_path_draw,
    SCATTER_OT_path_tweak,
    SCATTER_OT_edit_paths,
    SCATTER_OT_path_from_selected_edges,
    SCATTER_OT_exit_path_tool,
    SCATTER_OT_path_panel_click,
    SCATTER_OT_path_mirror_offset,
    SCATTER_OT_set_path_mode,
    SCATTER_OT_reset_path_settings,
    SCATTER_OT_set_stitch_type,
    SCATTER_OT_set_path_element_option,
    SCATTER_OT_toggle_path_rings,
    SCATTER_OT_toggle_path_instances,
    SCATTER_OT_add_stitch_uv,
)


def register():
    bpy.app.handlers.depsgraph_update_post.append(_watch_path_curves)
    pen_utils.enable_path_list_overlay()
    path_panel.enable()


def unregister():
    if _watch_path_curves in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_watch_path_curves)
    path_panel.disable()
    pen_utils.unload_pen_resources()
    mirror_utils.clear_cache()

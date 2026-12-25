"""Viewport overlays of the path tools and of the path list, and the running-tool state."""
import math

import bpy
from bpy_extras import view3d_utils
import gpu
from gpu_extras.batch import batch_for_shader

from . import icons as icon_utils
from mathutils import Vector
from mathutils.geometry import interpolate_bezier

from . import paths as path_utils
from . import mirror as mirror_utils


_mirror_pointer = None
_mirror_lines = None
_mirror_batch = None
_MIRROR_COLOR = (1.0, 0.12, 0.10, 0.95)


def set_mirror_pointer(location):
    global _mirror_pointer
    _mirror_pointer = location.copy() if location is not None else None


def prepare_mirror_overlay(system):
    """Cache the mirror guide outside the viewport draw callback."""
    global _mirror_lines, _mirror_batch
    if bpy.app.background:
        return
    path = mirror_utils.settings(system)
    if path is None or not path.mirror_enabled or getattr(path, "hidden", False):
        _mirror_lines = _mirror_batch = None
        return
    lines = mirror_utils.guide_lines(system, path, bpy.context.evaluated_depsgraph_get())
    rv3d = bpy.context.region_data
    view = tuple(value for row in rv3d.view_matrix for value in row) if rv3d is not None else ()
    key = (id(lines), view)
    if key != _mirror_lines:
        _mirror_lines = key
        lift = _toward_view(rv3d) if rv3d is not None else lambda point: point
        _mirror_batch = _line_batch([lift(point) for point in lines], "LINES")
        if _region is not None:
            _region.tag_redraw()


def _draw_mirror_pointer(region, xy):
    if get_running_tool() not in {'PEN', 'DRAW'}:
        return
    system = active_path_system(bpy.context.scene)
    path = mirror_utils.settings(system)
    if _mirror_pointer is None or path is None or not path.mirror_enabled or getattr(path, "hidden", False):
        return
    for matrix in mirror_utils.world_matrices(system, path):
        location = matrix @ _mirror_pointer
        point = view3d_utils.location_3d_to_region_2d(region, region.data, location)
        if point is not None:
            scale = bpy.context.preferences.system.ui_scale or 1.0
            center = (point.x + region.x, point.y + region.y)
            _draw_window_lines(_ring(center, 7.0 * scale), _MIRROR_COLOR, 1.2 * scale)


#----OVERLAY CONSTANTS----
SEGMENT_SAMPLES = 24
_PATH_COLOR = (1.0, 1.0, 1.0, 0.95)
_RUBBER_COLOR = (1.0, 1.0, 1.0, 0.45)
_HANDLE_COLOR = (0.30, 0.60, 1.0, 0.95)
_ANCHOR_COLOR = (1.0, 1.0, 1.0, 1.0)
_ANCHOR_FILL_COLOR = (0.30, 0.60, 1.0, 1.0)
_SELECTED_COLOR = (1.0, 0.52, 0.10, 1.0)
_SELECTED_HANDLE_WIDTH = 1.6
_SELECTED_HALF = 5.0
_SELECTED_HANDLE_HALF = 3.5
_ANCHOR_OUTLINE_COLOR = (0.0, 0.0, 0.0, 0.85)
_CLOSE_COLOR = (1.0, 0.75, 0.20, 1.0)
_LIST_PATH_COLOR = (1.0, 1.0, 1.0, 0.35)
_LIST_ACTIVE_COLOR = (0.30, 0.60, 1.0, 0.95)
_PATH_WIDTH = 2.0
_RUBBER_WIDTH = 1.5
_HANDLE_WIDTH = 1.0
_LIST_PATH_WIDTH = 1.5
_LIST_ACTIVE_WIDTH = 2.0
_ANCHOR_HALF = 4.0
_HANDLE_HALF = 3.0
_CLOSE_RADIUS = 11.0
_CLOSE_SEGMENTS = 24
_DEPTH_LIFT = 0.003
_GUIDE_COLOR = (1.0, 0.75, 0.20, 0.8)
_GUIDE_HALF = 4.5
_PEN_FILL = (1.0, 1.0, 1.0, 1.0)
_PEN_INK = (0.06, 0.06, 0.06, 1.0)
_PEN_ANGLE = math.radians(-45.0)
_PEN_SCALE = 1.15
_PEN_NIB = (
    (0.0, 0.0), (4.6, 7.4), (3.8, 11.8), (-3.8, 11.8), (-4.6, 7.4),
)
_PEN_COLLAR = ((-3.9, 13.3), (3.9, 13.3), (3.2, 16.5), (-3.2, 16.5))
_PEN_SLIT = ((0.0, 1.8), (0.0, 7.0))
_PEN_HOLE = ((0.0, 7.4), 1.15)
_PEN_ICON_EXTENT = 14.1
_PEN_INK_WIDTH = 1.4
_PEN_MARK_OFFSET = (9.0, -5.0)
_PEN_MARK_RADIUS = 3.2
_PEN_MARK_HALO = 3.4


#----RUNTIME STATE----
_running_tool = None
_view_handle = None
_pixel_handle = None
_list_handle = None
_draw_failed = False
_line_shader = None
_flat_shader = None
_cursor_handle = None
_region = None
_path_batch = None
_handle_batch = None
_selected_handle_batch = None
_anchors = []
_handle_ends = []
_filled = []
_selected = []
_selected_ends = []
_close_anchor = None
_guide = None
_pen_shown = False
_pen_mark = None
_pen_rubber = []
_list_cache_key = None
_list_lines = ([], [])
_list_view_key = ()
_list_batches = (None, None)
_list_dirty = True
_saved_outline = {}


#----TOOL STATE----
def get_running_tool():
    """Return 'PEN', 'DRAW', 'TWEAK' or None."""
    return _running_tool


def set_running_tool(tool_id):
    global _running_tool
    _running_tool = tool_id


def tool_region():
    """The viewport region the running tool works in; its HUD shows there only."""
    return _region


#----GEOMETRY----
def sample_segment(start, start_handle, end_handle, end):
    """Return the points of one Bezier segment."""
    return list(interpolate_bezier(start, start_handle, end_handle, end, SEGMENT_SAMPLES))


def sample_path(points, cyclic=False):
    """Return a polyline through (co, handle_left, handle_right) points."""
    if len(points) < 2:
        return [point[0] for point in points]
    pairs = list(zip(points, points[1:]))
    if cyclic:
        pairs.append((points[-1], points[0]))
    line = []
    for (start, _start_left, start_right), (end, end_left, _end_right) in pairs:
        segment = sample_segment(start, start_right, end_left, end)
        line.extend(segment if not line else segment[1:])
    return line


def spline_world_points(spline, matrix):
    """Return the (co, handle_left, handle_right) points of a Bezier spline in world space."""
    return [
        (matrix @ point.co, matrix @ point.handle_left, matrix @ point.handle_right)
        for point in spline.bezier_points
    ]


#----SHADERS----
def _get_line_shader():
    global _line_shader
    if _line_shader is None:
        _line_shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    return _line_shader


def _get_flat_shader():
    global _flat_shader
    if _flat_shader is None:
        _flat_shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _flat_shader


def _line_batch(points, kind="LINE_STRIP"):
    if len(points) < 2:
        return None
    return batch_for_shader(_get_line_shader(), kind, {"pos": points})


def _draw_lines(region, batch, color, width):
    if batch is None:
        return
    shader = _get_line_shader()
    shader.bind()
    shader.uniform_float("viewportSize", (region.width, region.height))
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("color", color)
    batch.draw(shader)


def _draw_flat(kind, points, color):
    if not points:
        return
    shader = _get_flat_shader()
    shader.bind()
    shader.uniform_float("color", color)
    batch_for_shader(shader, kind, {"pos": points}).draw(shader)


#----TOOL OVERLAY----
def _handle_lines(handles):
    """(line points, handle ends) of (anchor, handle) pairs, skipping handles on their anchor."""
    lines, ends = [], []
    for anchor, handle in handles:
        if (handle - anchor).length > 1e-6:
            lines += [anchor, handle]
            ends.append(handle.copy())
    return lines, ends


def update_overlay(region, path_points=(), anchors=(), handles=(), filled=(),
                   close_anchor=None, guide=None, selected=(), selected_handles=()):
    """Store what the running tool shows: a path, anchors (some filled = hovered, some
    selected), handles (those of selected points apart), the close ring, and guide (point on a
    path, mouse) for Ctrl+Shift insert; redraws the viewport."""
    global _region, _path_batch, _handle_batch, _selected_handle_batch
    global _anchors, _handle_ends, _filled, _close_anchor, _guide, _selected, _selected_ends
    _region = region
    _guide = (guide[0].copy(), Vector(guide[1])) if guide is not None else None
    _path_batch = _line_batch(sample_path(list(path_points)))
    _anchors = [location.copy() for location in anchors]
    lines, _handle_ends = _handle_lines(handles)
    _handle_batch = _line_batch(lines, "LINES")
    lines, _selected_ends = _handle_lines(selected_handles)
    _selected_handle_batch = _line_batch(lines, "LINES")
    _filled = [location.copy() for location in filled if location is not None]
    _selected = [location.copy() for location in selected]
    _close_anchor = close_anchor.copy() if close_anchor is not None else None
    region.tag_redraw()


def clear_overlay():
    """Hide the tool overlay."""
    global _region, _path_batch, _handle_batch, _selected_handle_batch
    global _close_anchor, _guide, _pen_shown, _pen_mark
    region = _region
    _region = _path_batch = _handle_batch = _selected_handle_batch = None
    _close_anchor = _guide = _pen_mark = None
    _pen_shown = False
    for items in (_pen_rubber, _filled, _anchors, _handle_ends, _selected, _selected_ends):
        items.clear()
    if region is not None:
        try:
            region.tag_redraw()
        except ReferenceError:
            pass


def _draw_view():
    """Draw the tool's path and handle lines in 3D."""
    global _draw_failed
    region = bpy.context.region
    if _draw_failed or _region is None or region != _region:
        return
    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("NONE")
    try:
        system = active_path_system(bpy.context.scene)
        path = mirror_utils.settings(system)
        if path is not None and path.mirror_enabled and not getattr(path, "hidden", False):
            gpu.state.depth_test_set("LESS_EQUAL")
            _draw_lines(region, _mirror_batch, _MIRROR_COLOR, 1.5)
            gpu.state.depth_test_set("NONE")
        _draw_lines(region, _path_batch, _PATH_COLOR, _PATH_WIDTH)
        _draw_lines(region, _handle_batch, _HANDLE_COLOR, _HANDLE_WIDTH)
        _draw_lines(region, _selected_handle_batch, _SELECTED_COLOR, _SELECTED_HANDLE_WIDTH)
    except Exception as error:
        _draw_failed = True
        print(f"[RAF Scatter] Path tool drawing failed: {error}")
    finally:
        gpu.state.blend_set("NONE")


def _square(center, half):
    x, y = center
    return [
        (x - half, y - half), (x + half, y - half), (x + half, y + half),
        (x - half, y - half), (x + half, y + half), (x - half, y + half),
    ]


def _ring(center, radius):
    x, y = center
    points = [
        (x + math.cos(2.0 * math.pi * i / _CLOSE_SEGMENTS) * radius,
         y + math.sin(2.0 * math.pi * i / _CLOSE_SEGMENTS) * radius)
        for i in range(_CLOSE_SEGMENTS)
    ]
    points.append(points[0])
    return points


def _fan(points):
    """Triangles of a convex polygon."""
    tris = []
    for index in range(1, len(points) - 1):
        tris += [points[0], points[index], points[index + 1]]
    return tris


def _pen_shape(tip, polygon, scale):
    """Place pen points (tip at the origin, pointing down) at the mouse, leaning right."""
    cos, sin = math.cos(_PEN_ANGLE), math.sin(_PEN_ANGLE)
    return [
        (tip[0] + (x * cos - y * sin) * scale, tip[1] + (x * sin + y * cos) * scale)
        for x, y in polygon
    ]


def pen_icon_parts(x, y, size):
    """The pen nib of the cursor fitted in a size × size box at (x, y), for HUD icons:
    (outline polygons, slit line, (hole center, hole radius))."""
    scale = size / _PEN_ICON_EXTENT
    tip = (x, y)
    (hole_x, hole_y), hole_radius = _PEN_HOLE
    return (
        [_pen_shape(tip, polygon, scale) for polygon in (_PEN_NIB, _PEN_COLLAR)],
        _pen_shape(tip, _PEN_SLIT, scale),
        (_pen_shape(tip, [(hole_x, hole_y)], scale)[0], hole_radius * scale),
    )


def _draw_window_lines(points, color, width, kind='LINE_STRIP'):
    """Anti-aliased 2D lines in window pixels (the cursor layer draws in window space)."""
    if len(points) < 2:
        return
    shader = _get_line_shader()
    shader.bind()
    shader.uniform_float("viewportSize", tuple(gpu.state.viewport_get()[2:]))
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("color", color)
    batch_for_shader(shader, kind, {"pos": [(x, y, 0.0) for x, y in points]}).draw(shader)


_pen_texture = None
_pen_shader = None
_pen_batch = None


def _prepare_pen_icon():
    """Cache the small cursor texture and its drawing resources."""
    global _pen_texture, _pen_shader, _pen_batch
    if _pen_texture is not None:
        return
    preview = icon_utils.get_menu_icon_preview("pen_cursor")
    if preview is None:
        return
    width, height = preview.image_size
    source_alpha = list(preview.image_pixels_float)[3::4]
    alpha = [0.0] * ((width + 4) * (height + 4))
    for y in range(height):
        start = (y + 2) * (width + 4) + 2
        alpha[start:start + width] = source_alpha[y * width:(y + 1) * width]
    width, height = width + 4, height + 4
    colors = []
    for y in range(height):
        for x in range(width):
            fill = alpha[y * width + x]
            edge = max(
                alpha[ny * width + nx]
                for ny in range(max(0, y - 2), min(height, y + 3))
                for nx in range(max(0, x - 2), min(width, x + 3))
                if (nx - x) ** 2 + (ny - y) ** 2 <= 4
            )
            opacity = fill + edge * (1.0 - fill)
            color = (fill + 0.08 * edge * (1.0 - fill)) / opacity if opacity else 0.0
            colors.extend((color, color, color, opacity))
    pixels = gpu.types.Buffer('FLOAT', width * height * 4, colors)
    shader = gpu.shader.from_builtin('IMAGE')
    batch = batch_for_shader(shader, 'TRI_FAN', {
        "pos": ((0, 0), (1, 0), (1, 1), (0, 1)),
        "texCoord": ((0, 0), (1, 0), (1, 1), (0, 1)),
    })
    texture = gpu.types.GPUTexture((width, height), format='RGBA8', data=pixels)
    _pen_shader, _pen_batch, _pen_texture = shader, batch, texture


def _draw_pen_icon(tip, mark):
    """Draw the cached Pen image with its tip at the mouse."""
    if _pen_texture is None:
        return
    scale = (bpy.context.preferences.view.ui_scale or 1.0) * _PEN_SCALE
    ink_width = _PEN_INK_WIDTH * scale / _PEN_SCALE
    size = 26.0 * scale * _pen_texture.width / (_pen_texture.width - 4)
    padding = 2.0 * size / _pen_texture.width
    gpu.state.blend_set('ALPHA')
    with gpu.matrix.push_pop():
        gpu.matrix.translate((tip[0] - padding, tip[1] - size + padding, 0))
        gpu.matrix.scale((size, size, 1))
        _pen_shader.bind()
        _pen_shader.uniform_sampler("image", _pen_texture)
        _pen_batch.draw(_pen_shader)
    if mark is None:
        return
    corner = (tip[0] + _PEN_MARK_OFFSET[0] * scale, tip[1] + _PEN_MARK_OFFSET[1] * scale)
    radius = _PEN_MARK_RADIUS * scale
    if mark == 'CLOSE':
        shape, kind = _ring(corner, radius), 'LINE_STRIP'
    else:
        shape = [(corner[0] - radius, corner[1] - radius), (corner[0] + radius, corner[1] + radius)]
        kind = 'LINES'
    _draw_window_lines(shape, _PEN_FILL, ink_width + _PEN_MARK_HALO, kind)
    _draw_window_lines(shape, _PEN_INK, ink_width, kind)


#----PEN CURSOR LAYER----
def set_pen_cursor(shown, mark=None, rubber=None):
    """What the Pen cursor layer draws: the icon (mark CLOSE / CONTINUE) and the rubber segment
    (start, start handle, end handle, end in world space). Moving the mouse redraws only this
    layer, never the viewport."""
    global _pen_shown, _pen_mark
    _pen_shown = shown
    _pen_mark = mark
    _pen_rubber[:] = sample_segment(*rubber) if rubber is not None else []


def _draw_cursor(xy, *_rest):
    """Draw the Pen rubber segment in window coordinates without replacing the cursor."""
    global _draw_failed
    region = bpy.context.region
    if _draw_failed or _region is None or region != _region:
        return
    if not _pen_shown and _mirror_pointer is None:
        return
    gpu.state.blend_set("ALPHA")
    try:
        if _pen_shown and _pen_rubber:
            line = []
            for location in _pen_rubber:
                point = view3d_utils.location_3d_to_region_2d(region, region.data, location)
                if point is not None:
                    line.append((point.x + region.x, point.y + region.y))
            _draw_window_lines(line, _RUBBER_COLOR, _RUBBER_WIDTH)
        _draw_mirror_pointer(region, xy)
    except Exception as error:
        _draw_failed = True
        print(f"[RAF Scatter] Pen cursor drawing failed: {error}")
    finally:
        gpu.state.blend_set("NONE")


def _draw_guide(region, rv3d):
    """Ctrl+Shift in Tweak: the point the click would add and a line from the mouse to it."""
    center = view3d_utils.location_3d_to_region_2d(region, rv3d, _guide[0])
    if center is None:
        return
    mouse = _guide[1]
    _draw_flat('LINES', [tuple(mouse), tuple(center)], _GUIDE_COLOR)
    _draw_flat('TRIS', _square(center, _GUIDE_HALF + 1.0), _ANCHOR_OUTLINE_COLOR)
    _draw_flat('TRIS', _square(center, _GUIDE_HALF), _GUIDE_COLOR)


def _draw_pixel():
    """Draw anchors as squares, handle ends and the close ring in screen space."""
    global _draw_failed
    region = bpy.context.region
    rv3d = bpy.context.region_data
    if _draw_failed or _region is None or region != _region or rv3d is None:
        return
    gpu.state.blend_set("ALPHA")
    try:
        outline, anchors, fills, chosen, handles, chosen_ends = [], [], [], [], [], []
        for location in _anchors:
            center = view3d_utils.location_3d_to_region_2d(region, rv3d, location)
            if center is None:
                continue
            if any((location - point).length < 1e-6 for point in _selected):
                outline += _square(center, _SELECTED_HALF + 1.0)
                chosen += _square(center, _SELECTED_HALF)
                continue
            outline += _square(center, _ANCHOR_HALF + 1.0)
            if any((location - fill).length < 1e-6 for fill in _filled):
                fills += _square(center, _ANCHOR_HALF)
            else:
                anchors += _square(center, _ANCHOR_HALF)
        for ends, half, target in ((_handle_ends, _HANDLE_HALF, handles),
                                   (_selected_ends, _SELECTED_HANDLE_HALF, chosen_ends)):
            for location in ends:
                center = view3d_utils.location_3d_to_region_2d(region, rv3d, location)
                if center is not None:
                    target += _square(center, half)
        _draw_flat('TRIS', outline, _ANCHOR_OUTLINE_COLOR)
        _draw_flat('TRIS', anchors, _ANCHOR_COLOR)
        _draw_flat('TRIS', fills, _ANCHOR_FILL_COLOR)
        _draw_flat('TRIS', chosen, _SELECTED_COLOR)
        _draw_flat('TRIS', handles, _HANDLE_COLOR)
        _draw_flat('TRIS', chosen_ends, _SELECTED_COLOR)
        if _close_anchor is not None:
            center = view3d_utils.location_3d_to_region_2d(region, rv3d, _close_anchor)
            if center is not None:
                scale = bpy.context.preferences.system.ui_scale or 1.0
                _draw_window_lines(_ring(center, _CLOSE_RADIUS * scale), _CLOSE_COLOR, 4.0 * scale)
        if _guide is not None:
            _draw_guide(region, rv3d)
    except Exception as error:
        _draw_failed = True
        print(f"[RAF Scatter] Path tool drawing failed: {error}")
    finally:
        gpu.state.blend_set("NONE")


def enable_overlay():
    """Install the tool overlay draw handlers and the Pen cursor layer."""
    global _view_handle, _pixel_handle, _cursor_handle, _draw_failed
    _draw_failed = False
    if _view_handle is None:
        _view_handle = bpy.types.SpaceView3D.draw_handler_add(_draw_view, (), "WINDOW", "POST_VIEW")
    if _pixel_handle is None:
        _pixel_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_pixel, (), "WINDOW", "POST_PIXEL",
        )
    if _cursor_handle is None:
        _cursor_handle = bpy.types.WindowManager.draw_cursor_add(
            _draw_cursor, (), 'VIEW_3D', 'WINDOW',
        )


def disable_overlay():
    """Remove the tool overlay draw handlers and the Pen cursor layer."""
    global _view_handle, _pixel_handle, _cursor_handle, _mirror_lines, _mirror_batch
    set_mirror_pointer(None)
    _mirror_lines = _mirror_batch = None
    clear_overlay()
    if _view_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_view_handle, "WINDOW")
        _view_handle = None
    if _pixel_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_pixel_handle, "WINDOW")
        _pixel_handle = None
    if _cursor_handle is not None:
        bpy.types.WindowManager.draw_cursor_remove(_cursor_handle)
        _cursor_handle = None


#----PATH LIST OVERLAY----
def mark_paths_dirty():
    global _list_dirty
    _list_dirty = True


def active_path_system(scene):
    """The active scatter system when it is a visible path system in Object Mode, else None."""
    grounds = getattr(scene, "scatter_grounds", None)
    if grounds is None or not (0 <= scene.active_ground_index < len(grounds)):
        return None
    ground = grounds[scene.active_ground_index]
    if not (0 <= ground.active_scatter_system_index < len(ground.scatter_systems)):
        return None
    system = ground.scatter_systems[ground.active_scatter_system_index]
    curve_obj = system.curve_obj
    if system.system_type != 'PATH' or curve_obj is None or curve_obj.mode != 'OBJECT':
        return None
    if curve_obj.hide_viewport or not curve_obj.visible_get():
        return None
    return system


def overlay_path_system(context):
    """The path system whose paths are drawn: overlay on and its curve selected or tool running."""
    scene = context.scene
    if not getattr(scene, "scatter_path_overlay", True):
        return None
    system = active_path_system(scene)
    if system is None:
        return None
    if _running_tool is None and not system.curve_obj.select_get():
        return None
    return system


def _sample_lines(system, active_spline):
    """Return (other path lines, active path line) of a path system in world space."""
    curve_obj = system.curve_obj
    matrix = curve_obj.matrix_world
    others = []
    active = []
    for index, spline in enumerate(curve_obj.data.splines):
        if spline.type != 'BEZIER':
            continue
        line = sample_path(spline_world_points(spline, matrix), spline.use_cyclic_u)
        if index == active_spline:
            active = line
        elif len(line) >= 2:
            others.append(line)
    for path_index, spline in path_utils.path_spline_pairs(system):
        path = system.paths[path_index]
        if path.mirror_enabled:
            for reflection in mirror_utils.world_matrices(system, path):
                line = sample_path(spline_world_points(spline, reflection @ matrix), spline.use_cyclic_u)
                if len(line) >= 2:
                    others.append(line)
    return others, active


def _toward_view(rv3d):
    """Return a function that lifts a world point toward the viewer, against depth fighting."""
    if rv3d.is_perspective:
        eye = rv3d.view_matrix.inverted().translation
        return lambda point: point + (eye - point) * _DEPTH_LIFT
    lift = (rv3d.view_rotation @ Vector((0.0, 0.0, 1.0))) * rv3d.view_distance * _DEPTH_LIFT
    return lambda point: point + lift


def _build_list_batches(lines, lift):
    others, active = lines
    if lift is not None:
        others = [[lift(point) for point in line] for line in others]
        active = [lift(point) for point in active]
    segments = [point for line in others for pair in zip(line, line[1:]) for point in pair]
    return _line_batch(segments, "LINES"), _line_batch(active)


def _draw_path_list():
    """Draw the selected path system's paths, the active one blue; the ground hides them."""
    global _list_cache_key, _list_lines, _list_batches, _list_view_key, _list_dirty
    global _draw_failed
    context = bpy.context
    space = context.space_data
    rv3d = context.region_data
    if _draw_failed or space is None or rv3d is None or not space.overlay.show_overlays:
        return
    system = overlay_path_system(context)
    if system is None:
        return
    behind = context.scene.scatter_path_backface
    active_spline = path_utils.get_spline_index(system, system.active_path_index)
    key = (system.curve_obj.as_pointer(), active_spline, len(system.paths))
    view_key = None if behind else (
        tuple(round(value, 4) for row in rv3d.view_matrix for value in row), rv3d.is_perspective,
    )
    if _list_dirty or key != _list_cache_key:
        _list_lines = _sample_lines(system, active_spline)
        _list_cache_key = key
        _list_view_key = ()
        _list_dirty = False
    if view_key != _list_view_key:
        _list_batches = _build_list_batches(_list_lines, None if behind else _toward_view(rv3d))
        _list_view_key = view_key
    others, active = _list_batches
    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("NONE" if behind else "LESS_EQUAL")
    try:
        _draw_lines(context.region, others, _LIST_PATH_COLOR, _LIST_PATH_WIDTH)
        gpu.state.depth_test_set("NONE")
        _draw_lines(context.region, active, _LIST_ACTIVE_COLOR, _LIST_ACTIVE_WIDTH)
    except Exception as error:
        _draw_failed = True
        print(f"[RAF Scatter] Path list drawing failed: {error}")
    finally:
        gpu.state.blend_set("NONE")
        gpu.state.depth_test_set("NONE")


def enable_path_list_overlay():
    global _list_handle
    if _list_handle is None:
        _list_handle = bpy.types.SpaceView3D.draw_handler_add(
            _draw_path_list, (), "WINDOW", "POST_VIEW",
        )


def disable_path_list_overlay():
    global _list_handle, _list_batches, _list_lines, _list_view_key
    if _list_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_list_handle, "WINDOW")
        _list_handle = None
    _list_batches = (None, None)
    _list_lines = ([], [])
    _list_view_key = ()


#----SELECTION OUTLINE----
def _iter_view3d_spaces():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    yield space


def hide_selection_outline():
    """Turn the selection outline off in every 3D view while a path tool runs."""
    for space in _iter_view3d_spaces():
        key = space.as_pointer()
        if key not in _saved_outline:
            _saved_outline[key] = space.overlay.show_outline_selected
        space.overlay.show_outline_selected = False


def restore_selection_outline():
    """Give every 3D view its selection outline setting back."""
    for space in _iter_view3d_spaces():
        saved = _saved_outline.get(space.as_pointer())
        if saved is not None:
            space.overlay.show_outline_selected = saved
    _saved_outline.clear()


#----LIFECYCLE----
def unload_pen_resources():
    """Release the path overlays, shaders and saved viewport settings on addon unload."""
    global _line_shader, _flat_shader, _running_tool, _pen_texture, _pen_shader, _pen_batch
    disable_overlay()
    disable_path_list_overlay()
    restore_selection_outline()
    _line_shader = None
    _flat_shader = None
    _running_tool = None
    _pen_texture = _pen_shader = _pen_batch = None

"""Path list right of the toolbar, tool bar at the top and hint card, drawn while a path tool
runs. One surface for the three (the Painting HUD card's); cyan marks what a click acts on."""
import math

import blf
import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from . import icons as icon_utils
from . import mirror as mirror_utils
from . import geonodes
from . import hud as hud_utils
from . import pen as pen_utils


#----SHARED LOOK----
_FONT_ID = 0
_SURFACE = (0.0, 0.0, 0.0, 0.70)
_CARD_RADIUS = 8.0
_INNER_RADIUS = 4.0
_ACCENT = (0.36, 0.78, 0.86, 1.0)
_TEXT = (1.0, 1.0, 1.0, 0.92)
_TEXT_DIM = (1.0, 1.0, 1.0, 0.62)
_TEXT_OFF = (0.48, 0.48, 0.48, 1.0)
_ICON = (1.0, 1.0, 1.0, 0.80)
_ICON_OFF = (1.0, 1.0, 1.0, 0.45)
_ICON_HOVER = (1.0, 1.0, 1.0, 1.0)
_DIVIDER = (1.0, 1.0, 1.0, 0.14)
_HOVER_FILL = (1.0, 1.0, 1.0, 0.06)
_ACTIVE_FILL = (1.0, 1.0, 1.0, 0.10)
_CUT = (0.06, 0.06, 0.06, 1.0)
_STROKE = 1.5
_ARC_SEGMENTS = 16
_MARGIN = 10.0
_ICON_GAP = 6.0
_ELLIPSIS = "…"


#----PANEL CONSTANTS----
_FONT_SIZE = 12.0
_TITLE_SIZE = 13.0
_TOGGLE_SIZE = 11.0
_WIDTH = 232.0
_ROW_HEIGHT = 26.0
_HEADER_HEIGHT = 30.0
_PAD = 8.0
_DIVIDER_GAP = 4.0
_ICON_SIZE = 16.0
_BOX_SIZE = 11.0
_BOX_GAP = 5.0
_TOGGLE_GAP = 10.0
_TEXT_INFO_HEIGHT = 46.0
_STATS_HEIGHT = 120.0
_BOTTOM_RESERVE = 150.0
_MAX_ROWS = 12
_TITLE = "Paths"
_EMPTY_HINT = "No paths yet. Use Pen or Draw."
_TOGGLES = (('OVERLAY', "Overlay", "scatter_path_overlay"),
            ('BEHIND', "Behind", "scatter_path_backface"),
            ('MIRROR', "Mirror", None))
_BUTTON_KINDS = {'EYE', 'DELETE', 'OVERLAY', 'BEHIND'}


#----TOOL BAR CONSTANTS----
_TOOLS = (
    ('PEN', "Pen", "Place points"),
    ('DRAW', "Draw", "Draw freehand"),
    ('TWEAK', "Tweak", "Edit points"),
)
_HINTS = {
    'PEN': (("Click", "Create point"), ("Shift", "Snap 45°"), ("Alt+Drag point", "Adjust point"),
            ("Enter", "Finish path"), ("Esc", "Exit")),
    'DRAW': (("Drag", "Draw path"), ("Esc", "Exit")),
    'TWEAK': (("Click", "Select"), ("Shift+Drag", "Box select"), ("A / Alt+A", "Select all / none"), ("Drag", "Move"),
              ("X", "Delete"), ("G / R / S", "Transform"), ("Ctrl+Shift+Click", "Insert point"),
              ("Alt+Click point", "Corner / curve"), ("Esc", "Exit")),
}
_SEGMENT_HEIGHT = 48.0
_SEGMENT_PAD = 14.0
_BAR_PAD = 4.0
_BAR_GAP = 2.0
_BAR_ICON_SIZE = 15.0
_BAR_LABEL_SIZE = 13.0
_BAR_DESC_SIZE = 11.0
_LABEL_RISE = 0.64
_DESC_RISE = 0.20
_UNDERLINE = 2.0
_UNDERLINE_LIFT = 3.0
_DIVIDER_INSET = 12.0


#----TILT FIELD CONSTANTS----
_TILT_WIDTH = 96.0
_TILT_HEIGHT = 28.0
_TILT_INSET = 3.0
_TILT_GAP = 6.0
_FIELD_FILL = (1.0, 1.0, 1.0, 0.07)
_FIELD_HOVER = (1.0, 1.0, 1.0, 0.12)
_FIELD_DRAG = (1.0, 1.0, 1.0, 0.16)


#----RUNTIME STATE----
_draw_handle = None
_draw_failed = False
_flat_shader = None
_line_shader = None
_pen_texture = None
_pen_shader = None
_hovered = None
_bar_hovered = None
_tilt_value = None
_tilt_text = None
_tilt_hovered = False
_tilt_dragged = False
_selection_shape = None


#----CONTROL ICONS----
_control_textures = {}
_control_shader = None
_offset_text = None


def set_offset_text(text):
    global _offset_text
    _offset_text = text


def prepare_control_icons():
    """Prepare small visibility textures outside viewport drawing."""
    global _control_shader
    if _control_shader is None:
        _control_shader = gpu.shader.from_builtin('IMAGE')
    for name in ("overlay", "overlay_active", "behind", "behind_active",
                 "pen_toolbar", "draw_toolbar", "hand_toolbar", "mirror", "mirror_active", "pen_path"):
        if name in _control_textures:
            continue
        preview = icon_utils.get_menu_icon_preview(name)
        if preview is None or not all(preview.image_size):
            continue
        width, height = preview.image_size
        pixels = gpu.types.Buffer('FLOAT', width * height * 4, preview.image_pixels_float[:])
        _control_textures[name] = gpu.types.GPUTexture((width, height), format='RGBA8', data=pixels)
        if name in {'overlay', 'pen_path'}:
            dim = [value if index % 4 == 3 else value * 0.48
                   for index, value in enumerate(preview.image_pixels_float[:])]
            buffer = gpu.types.Buffer('FLOAT', width * height * 4, dim)
            _control_textures[name + '_dim'] = gpu.types.GPUTexture((width, height), format='RGBA8', data=buffer)


def _draw_control_icon(name, x, y, size):
    texture = _control_textures.get(name)
    if texture is None:
        return
    gpu.state.blend_set("ALPHA")
    _control_shader.bind()
    _control_shader.uniform_sampler("image", texture)
    batch_for_shader(_control_shader, 'TRI_FAN', {
        "pos": ((x, y), (x + size, y), (x + size, y + size), (x, y + size)),
        "texCoord": ((0, 0), (1, 0), (1, 1), (0, 1)),
    }).draw(_control_shader)


#----LAYOUT----
def _scale():
    """The interface scale; 0 without a window (background mode), so 1 then."""
    return bpy.context.preferences.system.ui_scale or 1.0


def _top_edge(area, region):
    """Region y under the headers laid over the top of the viewport."""
    top = float(region.height)
    for other in area.regions:
        if other.width <= 1 or other.height <= 1 or other == region:
            continue
        if other.type in {'HEADER', 'TOOL_HEADER'} and other.y >= region.y + region.height / 2:
            top = min(top, other.y - region.y)
    return top


def _origin(area, region, space, scale):
    """Top-left corner of the panel: right of the toolbar, under the headers and the text info."""
    left, top = 0.0, _top_edge(area, region)
    for other in area.regions:
        if other.type == 'TOOLS' and other.width > 1 and other.height > 1:
            left = max(left, other.x + other.width - region.x)
    overlay = space.overlay
    if overlay.show_text:
        top -= _TEXT_INFO_HEIGHT * scale
    if overlay.show_stats:
        top -= _STATS_HEIGHT * scale
    return left + _MARGIN * scale, top - _MARGIN * scale


def build_bar(scene, area, region):
    """Return separate Compact tool and visibility containers at the top centre."""
    if area is None or region is None or region != pen_utils.tool_region():
        return None
    if not area.spaces.active.overlay.show_overlays or pen_utils.get_running_tool() is None:
        return None
    if pen_utils.active_path_system(scene) is None:
        return None
    scale = _scale()
    tool_width, visibility_width, gap = 110.0 * scale, 110.0 * scale, 8.0 * scale
    settings = mirror_utils.settings(pen_utils.active_path_system(scene))
    adjustment = 174.0 * scale if settings.mirror_enabled else 0.0
    width, height = tool_width + gap + visibility_width + adjustment, 32.0 * scale
    x = (region.width - tool_width - gap - visibility_width) / 2
    y = _top_edge(area, region) - _MARGIN * scale - height
    visibility_x = x + tool_width + gap
    tools = [(("TOOL", tool), x + (4.0 + index * 34.0) * scale, y + 4.0 * scale,
              34.0 * scale, 24.0 * scale) for index, (tool, _label, _hint) in enumerate(_TOOLS)]
    items = tools + _toggle_items(visibility_x, visibility_width, y + height, height, scale)
    if adjustment:
        left = visibility_x + visibility_width + 14.0 * scale
        items += [(("MIRROR_AXIS", axis), left + index * 24 * scale, y + 4 * scale,
                   24 * scale, 24 * scale) for index, axis in enumerate('XYZ')]
        items.append((("MIRROR_OFFSET", None), left + 76 * scale, y + 4 * scale, 80 * scale, 24 * scale))
    return {"rect": (x, y, width, height), "items": items,
            "tools_rect": (x, y, tool_width, height),
            "visibility_rect": (visibility_x, y, visibility_width + adjustment, height),
            "divider": visibility_x + visibility_width + 6.0 * scale if adjustment else None,
            "tool": pen_utils.get_running_tool(), "scale": scale}



def _visible_rows(count, active, room):
    """Return the range of path rows shown: at most `room` rows, keeping the active one in view."""
    if count <= room:
        return range(count)
    start = min(max(active - room // 2, 0), count - room)
    return range(start, start + room)


def _toggle_items(left, width, header_top, header_h, scale):
    """Return equally sized visibility and mirror buttons in the card."""
    height = header_h - 8.0 * scale
    cell = (width - 8.0 * scale) / len(_TOGGLES)
    y = header_top - (header_h + height) / 2
    return [((kind, None), left + (4.0 * scale) + index * cell, y, cell, height)
            for index, (kind, _label, _prop) in enumerate(_TOGGLES)]


def build_layout(scene, area, region):
    """Return the panel rect and its (slot, x, y, width, height) items, or None without a panel."""
    if area is None or region is None or region != pen_utils.tool_region():
        return None
    space = area.spaces.active
    if not space.overlay.show_overlays:
        return None
    system = pen_utils.active_path_system(scene)
    if system is None or pen_utils.get_running_tool() is None:
        return None
    scale = _scale()
    left, top = _origin(area, region, space, scale)
    width = _WIDTH * scale
    row_height = _ROW_HEIGHT * scale
    header_height = _HEADER_HEIGHT * scale
    pad = _PAD * scale
    divider = 2 * _DIVIDER_GAP * scale + 1.0
    room = int((top - _BOTTOM_RESERVE * scale - header_height - divider - 2 * pad) // row_height)
    room = max(1, min(_MAX_ROWS, room))
    rows = _visible_rows(len(system.paths), system.active_path_index, room)
    height = 2 * pad + header_height + divider + max(1, len(rows)) * row_height
    header_top = top - pad
    items = []
    rows_top = header_top - header_height - divider
    icon = _ICON_SIZE * scale
    for offset, path_index in enumerate(rows):
        y = rows_top - (offset + 1) * row_height
        icon_y = y + (row_height - icon) / 2
        items.append((('ROW', path_index), left + pad, y, width - 2 * pad, row_height))
        items.append((('EYE', path_index), left + pad + 5.0 * scale, icon_y, icon, icon))
        if path_index == system.active_path_index:
            items.append((('DELETE', path_index), left + width - pad - icon - 5.0 * scale,
                          icon_y, icon, icon))
    return {
        "system": system, "scale": scale, "rect": (left, top - height, width, height),
        "items": items, "rows": rows, "header_top": header_top, "header_height": header_height,
        "rows_top": rows_top,
    }


def _inside(rect, x, y):
    left, bottom, width, height = rect
    return left <= x < left + width and bottom <= y < bottom + height


def hit_list(scene, area, region, x, y):
    """Return the path list slot under region coordinates, 'PANEL' between slots, or None."""
    bar = build_bar(scene, area, region)
    if bar is not None and any(_inside(bar[key], x, y) for key in ("tools_rect", "visibility_rect")):
        for slot, left, bottom, width, height in bar["items"]:
            if _inside((left, bottom, width, height), x, y):
                return slot
        return 'PANEL'
    layout = build_layout(scene, area, region)
    if layout is None or not _inside(layout["rect"], x, y):
        return None
    for slot, left, bottom, width, height in layout["items"]:
        if slot[0] in _BUTTON_KINDS and _inside((left, bottom, width, height), x, y):
            return slot
    for slot, left, bottom, width, height in layout["items"]:
        if slot[0] == 'ROW' and _inside((left, bottom, width, height), x, y):
            return slot
    return 'PANEL'


def hit_bar(scene, area, region, x, y):
    """Native toolbar handles the path tools."""
    return None


def build_tilt_field(scene, area, region):
    """Return the small Tilt field under the Tweak button while Tweak has points selected, or
    None."""
    bar = build_bar(scene, area, region)
    if bar is None or bar["tool"] != 'TWEAK' or _tilt_value is None:
        return None
    modifier = geonodes.get_path_modifier(pen_utils.active_path_system(scene))
    if geonodes.get_path_mode(modifier) != 'EVEN':
        return None
    scale = bar["scale"]
    width, height = bar["tools_rect"][2], _TILT_HEIGHT * scale
    left = bar["tools_rect"][0]
    bottom = bar["rect"][1] - _TILT_GAP * scale - height
    return {"rect": (left, bottom, width, height), "scale": scale}


def hit_tilt(scene, area, region, x, y):
    """Return 'TILT' when region coordinates are over the Tilt field, else None."""
    field = build_tilt_field(scene, area, region)
    return 'TILT' if field is not None and _inside(field["rect"], x, y) else None


def hit(scene, area, region, x, y):
    """Return what is under region coordinates: a bar, the Tilt field or a list slot, or None."""
    for test in (hit_bar, hit_tilt, hit_list):
        found = test(scene, area, region, x, y)
        if found is not None:
            return found
    return None


#----HOVER----
def get_hovered():
    return _hovered


def set_bar_hovered(tool_id):
    """Remember the tool button under the mouse (no tooltip: the tool draws the hover)."""
    global _bar_hovered
    if tool_id == _bar_hovered:
        return False
    _bar_hovered = tool_id
    return True


def set_hovered(slot):
    """Remember the slot under the mouse; return True when it changed."""
    global _hovered
    if slot == _hovered:
        return False
    _hovered = slot
    return True


def set_selection_shape(shape, points, start):
    """Show the active selection gesture in the viewport."""
    global _selection_shape
    _selection_shape = (shape, list(points), start.copy()) if shape is not None else None


def set_tilt_field(tilt, hovered=False, dragged=False, text=None):
    """What the Tilt field shows: the selected points' mean tilt in radians, or None to hide
    it; whether the mouse is over it and whether it is being dragged."""
    global _tilt_value, _tilt_hovered, _tilt_dragged, _tilt_text
    _tilt_text = text
    _tilt_value, _tilt_hovered, _tilt_dragged = tilt, hovered, dragged


#----SHAPES----
def _get_flat_shader():
    global _flat_shader
    if _flat_shader is None:
        _flat_shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    return _flat_shader


def _get_line_shader():
    global _line_shader
    if _line_shader is None:
        _line_shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
    return _line_shader


def _fill(points, color):
    """Draw flat triangles with alpha; blf text turns blending off, so it is set each time."""
    if not points:
        return
    shader = _get_flat_shader()
    gpu.state.blend_set("ALPHA")
    shader.bind()
    shader.uniform_float("color", color)
    batch_for_shader(shader, 'TRIS', {"pos": points}).draw(shader)


def _stroke(points, color, width, kind='LINE_STRIP'):
    """Draw an anti-aliased line of a given pixel width through 2D points."""
    if len(points) < 2:
        return
    region = bpy.context.region
    shader = _get_line_shader()
    gpu.state.blend_set("ALPHA")
    shader.bind()
    shader.uniform_float("viewportSize", (region.width, region.height))
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, kind, {"pos": [(x, y, 0.0) for x, y in points]})
    batch.draw(shader)


def _rounded_outline(left, bottom, width, height, radius):
    radius = min(radius, width / 2, height / 2)
    corners = (
        (left + width - radius, bottom + radius, -90.0),
        (left + width - radius, bottom + height - radius, 0.0),
        (left + radius, bottom + height - radius, 90.0),
        (left + radius, bottom + radius, 180.0),
    )
    steps = _ARC_SEGMENTS // 4
    return [
        (cx + radius * math.cos(math.radians(start + 90.0 * step / steps)),
         cy + radius * math.sin(math.radians(start + 90.0 * step / steps)))
        for cx, cy, start in corners for step in range(steps + 1)
    ]


def _rounded_rect(left, bottom, width, height, radius):
    outline = _rounded_outline(left, bottom, width, height, radius)
    center = (left + width / 2, bottom + height / 2)
    return [point for a, b in zip(outline, outline[1:] + outline[:1]) for point in (center, a, b)]


def _arc(cx, cy, rx, ry, start, end, segments=_ARC_SEGMENTS):
    return [
        (cx + rx * math.cos(start + (end - start) * i / segments),
         cy + ry * math.sin(start + (end - start) * i / segments))
        for i in range(segments + 1)
    ]


def _polygon(points):
    """Fan triangles of a convex polygon."""
    return [p for a, b in zip(points[1:], points[2:]) for p in (points[0], a, b)]


def _dot(cx, cy, radius, color, segments=10):
    _fill(_polygon(_arc(cx, cy, radius, radius, 0.0, 2 * math.pi, segments)), color)


#----ICONS----
def _draw_eye(x, y, size, hidden, color, scale):
    """Use the supplied white visibility icon, crossed when the path is hidden."""
    _draw_control_icon("overlay_dim" if hidden else "overlay", x, y, size)
    if hidden:
        _stroke([(x + size * 0.15, y + size * 0.85), (x + size * 0.85, y + size * 0.15)], color, scale)


def _draw_pen(x, y, size, color, scale):
    """The Pen tool icon: the cursor's nib, filled, its slit and hole cut out."""
    polygons, slit, (hole, hole_radius) = pen_utils.pen_icon_parts(x, y, size)
    for polygon in polygons:
        _fill(_polygon(polygon), color)
    _stroke(slit, _CUT, 1.0 * scale)
    _dot(hole[0], hole[1], hole_radius, _CUT, 8)


def _draw_path_pen(x, y, size, color, scale):
    """Draw the supplied white pen icon in its original orientation."""
    global _pen_texture, _pen_shader
    if _pen_texture is None:
        preview = icon_utils.get_menu_icon_preview("pen_path")
        if preview is None or not all(preview.image_size):
            return
        width, height = preview.image_size
        pixels = gpu.types.Buffer('FLOAT', width * height * 4, preview.image_pixels_float[:])
        _pen_texture = gpu.types.GPUTexture((width, height), format='RGBA8', data=pixels)
        _pen_shader = gpu.shader.from_builtin('IMAGE')
    _pen_shader.bind()
    _pen_shader.uniform_sampler("image", _pen_texture)
    batch_for_shader(_pen_shader, 'TRI_FAN', {
        "pos": ((x, y), (x + size, y), (x + size, y + size), (x, y + size)),
        "texCoord": ((0, 0), (1, 0), (1, 1), (0, 1)),
    }).draw(_pen_shader)


def _draw_squiggle(x, y, size, color, scale):
    """A freehand stroke, the Draw tool icon."""
    points = [
        (x + size * (0.08 + 0.84 * t), y + size * (0.5 + 0.3 * math.sin(t * 2.2 * math.pi)))
        for t in (i / 16 for i in range(17))
    ]
    _stroke(points, color, 2.0 * scale)


def _draw_anchor(x, y, size, color, scale):
    """A curve point with its two handles, the Tweak tool icon."""
    left, right = (x + size * 0.12, y + size * 0.28), (x + size * 0.88, y + size * 0.72)
    _stroke([left, right], color, 1.5 * scale)
    for cx, cy in (left, right):
        _dot(cx, cy, size * 0.11, color)
    half = size * 0.17
    _fill(_rounded_rect(x + size / 2 - half, y + size / 2 - half, 2 * half, 2 * half, 1.0), color)


def _draw_cross(x, y, size, color, scale):
    inset = size * 0.3
    _stroke([(x + inset, y + inset), (x + size - inset, y + size - inset)], color, _STROKE * scale)
    _stroke([(x + inset, y + size - inset), (x + size - inset, y + inset)], color, _STROKE * scale)


def _draw_checkbox(x, y, size, on, color, scale):
    """A small square: filled with a check when on, an outline when off."""
    if on:
        _fill(_rounded_rect(x, y, size, size, 2.0 * scale), color)
        check = [(x + size * 0.22, y + size * 0.52), (x + size * 0.42, y + size * 0.30),
                 (x + size * 0.78, y + size * 0.72)]
        _stroke(check, _CUT, _STROKE * scale)
        return
    outline = _rounded_outline(x, y, size, size, 2.0 * scale)
    _stroke(outline + outline[:1], color, 1.0 * scale)


#----TEXT----
def _draw_text(text, x, y, color, size):
    blf.size(_FONT_ID, size)
    blf.color(_FONT_ID, *color)
    blf.position(_FONT_ID, x, y, 0)
    blf.draw(_FONT_ID, text)


def _fit_text(text, width):
    if blf.dimensions(_FONT_ID, text)[0] <= width:
        return text
    while text and blf.dimensions(_FONT_ID, text + _ELLIPSIS)[0] > width:
        text = text[:-1]
    return text + _ELLIPSIS


#----PANEL DRAWING----
def _draw_header(layout):
    """Title and path count, then the hairline that the hint card also uses."""
    scale = layout["scale"]
    left, _bottom, width, _height = layout["rect"]
    pad = _PAD * scale
    center_y = layout["header_top"] - layout["header_height"] / 2
    title_size = _TITLE_SIZE * scale
    _draw_text(_TITLE, left + pad + 4.0 * scale, center_y - title_size * 0.35, _TEXT, title_size)
    count = len(layout["system"].paths)
    if count:
        title_w = blf.dimensions(_FONT_ID, _TITLE)[0]
        count_size = _FONT_SIZE * scale
        _draw_text(str(count), left + pad + 4.0 * scale + title_w + 6.0 * scale,
                   center_y - count_size * 0.35, _TEXT_DIM, count_size)
    divider_y = layout["rows_top"] + _DIVIDER_GAP * scale
    _stroke([(left + pad, divider_y), (left + width - pad, divider_y)], _DIVIDER, 1.0)


def _draw_toggle(label, on, slot, x, y, w, h, scale):
    hovered = slot == _hovered
    box = _BOX_SIZE * scale
    ink = _TEXT if on or hovered else _TEXT_DIM
    _draw_checkbox(x, y + (h - box) / 2, box, on, ink, scale)
    size = _TOGGLE_SIZE * scale
    _draw_text(label, x + box + _BOX_GAP * scale, y + h / 2 - size * 0.35, ink, size)


def _draw_row(system, slot, x, y, w, h, scale):
    path_index = slot[1]
    path = system.paths[path_index]
    active = path_index == system.active_path_index
    if active:
        _stroke([(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)], _ICON, scale)
        _fill(_rounded_rect(x + scale, y + scale, w - 2 * scale, h - 2 * scale, 0), _ACTIVE_FILL)
    elif slot == _hovered:
        _fill(_rounded_rect(x, y, w, h, _INNER_RADIUS * scale), _HOVER_FILL)
    icon = _ICON_SIZE * scale
    font_size = _FONT_SIZE * scale
    blf.size(_FONT_ID, font_size)
    pen_x = x + 5.0 * scale + icon + _ICON_GAP * scale
    _draw_control_icon("pen_path_dim" if path.hidden else "pen_path", pen_x, y + (h - icon) / 2, icon)
    text_x = pen_x + icon + _ICON_GAP * scale
    room = x + w - text_x - (icon + 10.0 * scale if active else 4.0 * scale)
    ink = _TEXT_OFF if path.hidden else _TEXT
    _draw_text(_fit_text(path.name, room), text_x, y + h / 2 - font_size * 0.35, ink, font_size)


def _draw_panel(context, layout):
    scene = context.scene
    system = layout["system"]
    scale = layout["scale"]
    left, bottom, width, height = layout["rect"]
    _fill(_rounded_rect(left, bottom, width, height, _CARD_RADIUS * scale), _SURFACE)
    _draw_header(layout)
    for slot, x, y, w, h in layout["items"]:
        kind = slot[0]
        hovered = slot == _hovered
        if kind in {'OVERLAY', 'BEHIND'}:
            label, prop = next((label, prop) for toggle, label, prop in _TOGGLES if toggle == kind)
            _draw_toggle(label, getattr(scene, prop), slot, x, y, w, h, scale)
        elif kind == 'ROW':
            _draw_row(system, slot, x, y, w, h, scale)
        elif kind == 'EYE':
            hidden = system.paths[slot[1]].hidden
            color = _ICON_HOVER if hovered else (_ICON_OFF if hidden else _ICON)
            _draw_eye(x, y, w, hidden, color, scale)
        elif kind == 'DELETE':
            _draw_cross(x, y, w, _ICON_HOVER if hovered else _ICON_OFF, scale)
    if not system.paths:
        row_h = _ROW_HEIGHT * scale
        font_size = _FONT_SIZE * scale
        blf.size(_FONT_ID, font_size)
        hint = _fit_text(_EMPTY_HINT, width - 4 * _PAD * scale)
        _draw_text(hint, left + _PAD * scale + 4.0 * scale,
                   layout["rows_top"] - row_h / 2 - font_size * 0.35, _TEXT_DIM, font_size)


#----TILT FIELD DRAWING----
def _draw_tilt_field(field):
    """The selected points' mean tilt as a drag field: label left, value right."""
    scale = field["scale"]
    left, bottom, width, height = field["rect"]
    _fill(_rounded_rect(left, bottom, width, height, _CARD_RADIUS * scale), _SURFACE)
    inset = _TILT_INSET * scale
    x, y, w, h = left + inset, bottom + inset, width - 2 * inset, height - 2 * inset
    fill = _FIELD_DRAG if _tilt_dragged else (_FIELD_HOVER if _tilt_hovered else _FIELD_FILL)
    _fill(_rounded_rect(x, y, w, h, _INNER_RADIUS * scale), fill)
    size = _TOGGLE_SIZE * scale
    text_y = y + h / 2 - size * 0.35
    _draw_text("Tilt", x + 6.0 * scale, text_y, _TEXT_DIM, size)
    value = f"{_tilt_text}|" if _tilt_text is not None else f"{math.degrees(_tilt_value):.1f}°"
    blf.size(_FONT_ID, size)
    value_x = x + w - 6.0 * scale - blf.dimensions(_FONT_ID, value)[0]
    _draw_text(value, value_x, text_y, _TEXT, size)


#----TOOL BAR DRAWING----
def _draw_tool_icon(tool_id, x, y, size, color, scale):
    if tool_id == 'PEN':
        _draw_pen(x, y, size, color, scale)
    elif tool_id == 'DRAW':
        _draw_squiggle(x, y, size, color, scale)
    else:
        _draw_anchor(x, y, size, color, scale)


def _draw_segment(tool_id, label, desc, on, hovered, rect, scale):
    """One tool: icon and label, the short line under them; the running one filled, its icon
    cyan and a cyan line at the segment's foot."""
    left, bottom, w, h = rect
    if on or hovered:
        fill = _ACTIVE_FILL if on else _HOVER_FILL
        _fill(_rounded_rect(left, bottom, w, h, _INNER_RADIUS * scale), fill)
    label_size, desc_size = _BAR_LABEL_SIZE * scale, _BAR_DESC_SIZE * scale
    icon, icon_gap = _BAR_ICON_SIZE * scale, _ICON_GAP * scale
    blf.size(_FONT_ID, label_size)
    content_w = icon + icon_gap + blf.dimensions(_FONT_ID, label)[0]
    icon_x = left + (w - content_w) / 2
    label_y = bottom + h * _LABEL_RISE
    icon_color = _ACCENT if on else (_ICON_HOVER if hovered else _ICON)
    _draw_tool_icon(tool_id, icon_x, label_y - icon * 0.25, icon, icon_color, scale)
    _draw_text(label, icon_x + icon + icon_gap, label_y, _TEXT if on or hovered else _TEXT_DIM,
               label_size)
    blf.size(_FONT_ID, desc_size)
    desc_w = blf.dimensions(_FONT_ID, desc)[0]
    _draw_text(desc, left + (w - desc_w) / 2, bottom + h * _DESC_RISE, _TEXT_DIM, desc_size)
    if on:
        line_y = bottom + _UNDERLINE_LIFT * scale
        _stroke([(icon_x, line_y), (icon_x + content_w, line_y)], _ACCENT, _UNDERLINE * scale)


def _draw_bar(bar):
    """Draw centered visibility controls."""
    scale = bar["scale"]
    for key in ("tools_rect", "visibility_rect"):
        x, y, width, height = bar[key]
        _fill(_rounded_rect(x, y, width, height, _CARD_RADIUS * scale), _SURFACE)
    if bar["divider"] is not None:
        x, y, width, height = bar["visibility_rect"]
        divider = bar["divider"]
        _stroke([(divider, y + 7 * scale), (divider, y + height - 7 * scale)], _TEXT_OFF, scale)
    scene = bpy.context.scene
    tooltip = None
    for slot, left, bottom, w, h in bar["items"]:
        if slot[0] in {'MIRROR_AXIS', 'MIRROR_OFFSET'}:
            settings = mirror_utils.settings(pen_utils.active_path_system(scene))
            selected = slot[0] == 'MIRROR_AXIS' and slot[1] in mirror_utils.axes(settings)
            if selected or _hovered == slot:
                _fill(_rounded_rect(left, bottom, w, h, 3.0 * scale), _HOVER_FILL)
            label = slot[1] if slot[0] == 'MIRROR_AXIS' else (_offset_text if _offset_text is not None else f"{settings.mirror_offset:.3f}")
            blf.size(_FONT_ID, 11 * scale)
            tw, th = blf.dimensions(_FONT_ID, label)
            _draw_text(label, left + (w - tw) / 2, bottom + (h - th) / 2,
                       _ACCENT if selected else _TEXT, 11 * scale)
            if _hovered == slot:
                tooltip = ("Mirror Offset" if slot[0] == 'MIRROR_OFFSET' else f"Local {slot[1]}", left + w / 2, bottom)
            continue
        if slot[0] == 'TOOL':
            label = next(label for tool, label, _hint in _TOOLS if tool == slot[1])
            name = {'PEN': 'pen_toolbar', 'DRAW': 'draw_toolbar', 'TWEAK': 'hand_toolbar'}[slot[1]]
            if bar["tool"] == slot[1]:
                _fill(_rounded_rect(left, bottom, w, h, 3.0 * scale), (0.34, 0.34, 0.34, 1.0))
                _stroke([(left + 7 * scale, bottom), (left + w - 7 * scale, bottom)], _TEXT, 1.5 * scale)
        else:
            label, prop = next((label, prop) for kind, label, prop in _TOGGLES if kind == slot[0])
            path = mirror_utils.settings(pen_utils.active_path_system(scene))
            on = bool(path and path.mirror_enabled) if slot[0] == 'MIRROR' else getattr(scene, prop)
            name = slot[0].lower() + ("_active" if on else "")
        if _hovered == slot:
            _fill(_rounded_rect(left, bottom, w, h, 3.0 * scale), _HOVER_FILL)
            tooltip = (label, left + w / 2, bottom)
        size = (22.0 if slot[0] == 'TOOL' else 19.0) * scale
        _draw_control_icon(name, left + (w - size) / 2, bottom + (h - size) / 2, size)
    if tooltip is not None:
        label, center, bottom = tooltip
        blf.size(_FONT_ID, 11 * scale)
        tw, th = blf.dimensions(_FONT_ID, label)
        tx, ty = center - tw / 2, bottom - 24 * scale
        _fill(_rounded_rect(tx - 7 * scale, ty - 5 * scale,
                            tw + 14 * scale, th + 10 * scale, 3 * scale), (0.04, 0.04, 0.04, 1))
        _draw_text(label, tx, ty, _TEXT, 11 * scale)


def _draw():
    """Draw the path panel, the tool bar and the hint card while a path tool runs."""
    global _draw_failed
    if _draw_failed:
        return
    context = bpy.context
    try:
        layout = build_layout(context.scene, context.area, context.region)
        bar = build_bar(context.scene, context.area, context.region)
        tilt = build_tilt_field(context.scene, context.area, context.region)
    except (AttributeError, ReferenceError):
        return
    if layout is None and bar is None:
        return
    try:
        if layout is not None:
            _draw_panel(context, layout)
        if tilt is not None:
            _draw_tilt_field(tilt)
        if _selection_shape is not None:
            shape, points, start = _selection_shape
            if shape == 'BOX' and points:
                end = points[-1]
                line = [(start.x, start.y), (end.x, start.y), (end.x, end.y),
                        (start.x, end.y), (start.x, start.y)]
            elif shape == 'CIRCLE' and points:
                line = _arc(points[-1].x, points[-1].y, 25.0, 25.0, 0.0, 2 * math.pi, 32)
            else:
                line = [(point.x, point.y) for point in points]
            if len(line) > 1:
                _stroke(line, _ICON, 1.0)
        if bar is not None:
            _draw_bar(bar)
            label = next((label for tool_id, label, _d in _TOOLS if tool_id == bar["tool"]),
                         bar["tool"].replace('_', ' ').title())
            hints = _HINTS.get(bar["tool"], (("Drag", "Select points"), ("Esc", "Exit")))
            hud_utils.draw_card(label, hints + (("Alt+Shift+W", "Path tools"),))
    except Exception as error:
        _draw_failed = True
        print(f"[RAF Scatter] Path panel drawing failed: {error}")
    finally:
        gpu.state.blend_set("NONE")


#----LIFECYCLE----
def enable():
    global _draw_handle, _draw_failed
    _draw_failed = False
    if _draw_handle is None:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_PIXEL")


def disable():
    global _draw_handle, _flat_shader, _line_shader, _hovered, _bar_hovered, _pen_texture, _pen_shader, _control_shader
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, "WINDOW")
        _draw_handle = None
    _flat_shader = None
    _line_shader = None
    _hovered = None
    _bar_hovered = None
    _pen_texture = None
    _pen_shader = None
    _control_shader = None
    _control_textures.clear()
    set_offset_text(None)
    set_tilt_field(None)
    set_selection_shape(None, (), None)

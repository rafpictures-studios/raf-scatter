"""Path layers of a path system: one Bezier spline per visible path, hidden paths kept as data."""
import json
import re


PATH_NAME_PREFIX = "Path"
_PATH_NAME_RE = re.compile(r"^" + PATH_NAME_PREFIX + r" (\d+)$")


#----SPLINE DATA----
def read_spline(spline):
    """Return a Bezier spline as plain data in curve space: per point co, handles, handle
    types, tilt and radius."""
    return {
        "cyclic": spline.use_cyclic_u,
        "resolution": spline.resolution_u,
        "points": [
            [list(point.co), list(point.handle_left), list(point.handle_right),
             point.handle_left_type, point.handle_right_type, point.tilt, point.radius]
            for point in spline.bezier_points
        ],
    }


def point_extras(entry):
    """(tilt, radius) of a point entry; entries written before CP-113 have neither."""
    return (entry[5], entry[6]) if len(entry) >= 7 else (0.0, 1.0)


def write_spline(splines, data):
    """Append a Bezier spline built from plain data; return it, or None without two points."""
    points = data.get("points", [])
    if len(points) < 2:
        return None
    spline = splines.new('BEZIER')
    spline.bezier_points.add(len(points) - 1)
    for target, entry in zip(spline.bezier_points, points):
        co, left, right = entry[:3]
        target.handle_left_type = 'FREE'
        target.handle_right_type = 'FREE'
        target.co = co
        target.handle_left = left
        target.handle_right = right
        target.tilt, target.radius = point_extras(entry)
    for target, entry in zip(spline.bezier_points, points):
        target.handle_left_type, target.handle_right_type = entry[3:5]
    spline.use_cyclic_u = bool(data.get("cyclic", False))
    spline.resolution_u = int(data.get("resolution", spline.resolution_u))
    return spline


def _path_data(path):
    try:
        data = json.loads(path.data) if path.data else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


#----PATH ↔ SPLINE----
def _visible_indices(system):
    return [index for index, path in enumerate(system.paths) if not path.hidden]


def path_spline_pairs(system):
    """Return (path index, spline) for every visible path; the newest path is the last spline."""
    splines = list(system.curve_obj.data.splines)
    return list(zip(reversed(_visible_indices(system)), splines))


def get_spline_index(system, path_index):
    """Return the spline index of a visible path, or None."""
    for spline_index, (index, _spline) in enumerate(path_spline_pairs(system)):
        if index == path_index:
            return spline_index
    return None


def get_path_spline(system, path_index):
    for index, spline in path_spline_pairs(system):
        if index == path_index:
            return spline
    return None


def capture_paths(system):
    """Copy every visible spline into its path item."""
    for index, spline in path_spline_pairs(system):
        system.paths[index].data = json.dumps(read_spline(spline))


def rebuild_curve(system):
    """Rebuild the curve from the path items: one spline per visible path, oldest first."""
    splines = system.curve_obj.data.splines
    splines.clear()
    for index in reversed(_visible_indices(system)):
        write_spline(splines, _path_data(system.paths[index]))
    system.curve_obj.data.update_tag()


#----PATH ITEMS----
def _next_path_name(system):
    numbers = [int(match.group(1)) for match in (_PATH_NAME_RE.match(p.name) for p in system.paths)
               if match]
    return f"{PATH_NAME_PREFIX} {max(numbers, default=0) + 1}"


def add_path_item(system):
    """Register the newest spline as a path on top of the list and select it."""
    path = system.paths.add()
    path.name = _next_path_name(system)
    system.paths.move(len(system.paths) - 1, 0)
    system.active_path_index = 0
    spline = get_path_spline(system, 0)
    if spline is not None:
        system.paths[0].data = json.dumps(read_spline(spline))
    path = system.paths[0]
    values = {name: getattr(system, name) for name in ('mirror_axis', 'mirror_axes', 'mirror_offset', 'mirror_enabled')}
    for name, value in values.items():
        setattr(path, name, value)
    return path


def remove_path(system, path_index):
    """Delete a path and its spline."""
    spline = get_path_spline(system, path_index)
    if spline is not None:
        system.curve_obj.data.splines.remove(spline)
    system.paths.remove(path_index)
    system.active_path_index = max(0, min(system.active_path_index, len(system.paths) - 1))
    system.curve_obj.data.update_tag()


def set_path_hidden(system, path_index, hidden):
    """Hide a path (its spline leaves the curve, its data stays) or show it again."""
    path = system.paths[path_index]
    if path.hidden == hidden:
        return
    capture_paths(system)
    if hidden:
        spline = get_path_spline(system, path_index)
        path.hidden = True
        if spline is not None:
            system.curve_obj.data.splines.remove(spline)
        system.curve_obj.data.update_tag()
        return
    path.hidden = False
    rebuild_curve(system)


def replace_path_points(system, path_index, data):
    """Give a visible path new spline data and rebuild the curve."""
    capture_paths(system)
    system.paths[path_index].data = json.dumps(data)
    rebuild_curve(system)


#----SYNC----
def sync_path_items(system):
    """Match the path list to the curve after an outside edit: new splines become paths."""
    curve_obj = system.curve_obj
    if curve_obj is None or curve_obj.mode != 'OBJECT':
        return
    splines = len(curve_obj.data.splines)
    visible = _visible_indices(system)
    if splines == len(visible):
        return
    if splines < len(visible):
        for index in visible[:len(visible) - splines]:
            system.paths[index].hidden = True
        return
    for _extra in range(splines - len(visible)):
        path = system.paths.add()
        path.name = _next_path_name(system)
        system.paths.move(len(system.paths) - 1, 0)
    capture_paths(system)

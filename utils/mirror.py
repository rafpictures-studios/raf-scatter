"""Per-path reflection in Target Ground local space and cached mirror guides."""
import bpy
from mathutils import Matrix, Vector

from . import paths
from itertools import combinations
from types import SimpleNamespace


_TAG = "raf_path_mirror"
_GRAPH_VERSION = 2
_states = {}
_syncing = set()
_guides = {}
_versions = {}


def active_path(system):
    if system is None or not (0 <= system.active_path_index < len(system.paths)):
        return None
    return system.paths[system.active_path_index]


def settings(system):
    """Edit the active path in Tweak and drawing defaults in Pen or Draw."""
    from . import pen
    if system is not None and pen.get_running_tool() == 'TWEAK':
        return active_path(system) or system
    return system


def axes(path):
    """Read multi-axis settings with support for saved single-axis paths."""
    mask = path.mirror_axes or (1 << 'XYZ'.index(path.mirror_axis))
    return [axis for index, axis in enumerate('XYZ') if mask & (1 << index)]


def masks(path):
    bits = [1 << 'XYZ'.index(axis) for axis in axes(path)]
    return [sum(items) for count in range(1, len(bits) + 1) for items in combinations(bits, count)]


def toggle_axis(path, axis):
    mask = sum(1 << 'XYZ'.index(item) for item in axes(path))
    changed = mask ^ (1 << 'XYZ'.index(axis))
    if changed:
        path.mirror_axes = changed


def world_matrix(system, path, mask=None):
    """Reflect selected local ground axes at their shared signed offset."""
    ground = system.target_ground.matrix_world
    if mask is None:
        mask = sum(1 << 'XYZ'.index(axis) for axis in axes(path))
    reflection = Matrix.Identity(4)
    for axis in range(3):
        if mask & (1 << axis):
            reflection[axis][axis] = -1.0
            reflection[axis][3] = 2.0 * path.mirror_offset
    return ground @ reflection @ ground.inverted_safe()


def world_matrices(system, path):
    return [world_matrix(system, path, mask) for mask in masks(path)]


def get_modifier(system):
    if system is None or system.curve_obj is None:
        return None
    return next((modifier for modifier in system.curve_obj.modifiers
                 if modifier.type == 'NODES' and modifier.node_group is not None and modifier.node_group.get(_TAG)), None)


def _build_group(group, indices):
    """Join the source curve with independently transformed selected splines."""
    group.nodes.clear()
    nodes, links = group.nodes, group.links
    source = nodes.new('NodeGroupInput')
    output = nodes.new('NodeGroupOutput')
    join = nodes.new('GeometryNodeJoinGeometry')
    index = nodes.new('GeometryNodeInputIndex')
    source.location, output.location, join.location = (-1300, 200), (800, 200), (550, 200)
    index.location = (-1300, -40)
    links.new(source.outputs['Geometry'], join.inputs['Geometry'])
    for row, key in enumerate(indices):
        spline_index = int(key.split(":")[0])
        compare = nodes.new('FunctionNodeCompare')
        compare.data_type, compare.operation = 'INT', 'EQUAL'
        compare.inputs[3].default_value = spline_index
        separate = nodes.new('GeometryNodeSeparateGeometry')
        separate.domain = 'CURVE'
        transform = nodes.new('GeometryNodeTransform')
        if hasattr(transform, 'mode'):
            transform.mode = 'MATRIX'
        else:
            transform.inputs['Mode'].default_value = 'Matrix'
        matrix = nodes.new('FunctionNodeCombineMatrix')
        matrix.name = f"Mirror Matrix {key}"
        normal = nodes.new('GeometryNodeInputNormal')
        resample = nodes.new('GeometryNodeResampleCurve')
        if hasattr(resample, 'mode'):
            resample.mode = 'EVALUATED'
        else:
            resample.inputs['Mode'].default_value = 'Evaluated'
        capture = nodes.new('GeometryNodeCaptureAttribute')
        capture.domain = 'POINT'
        capture.capture_items.new('VECTOR', "Normal")
        direction = nodes.new('FunctionNodeTransformDirection')
        set_tilt = nodes.new('GeometryNodeSetCurveTilt')
        set_normal = nodes.new('GeometryNodeSetCurveNormal')
        if hasattr(set_normal, 'mode'):
            set_normal.mode = 'FREE'
        else:
            set_normal.inputs['Mode'].default_value = 'Free'
        y = -row * 700
        compare.location, separate.location = (-1100, y), (-900, y)
        resample.location, capture.location = (-700, y), (-500, y)
        normal.location, matrix.location = (-700, y - 250), (-500, y - 250)
        transform.location, direction.location = (-100, y), (-100, y - 250)
        set_tilt.location, set_normal.location = (100, y), (300, y)
        links.new(index.outputs['Index'], compare.inputs[2])
        links.new(compare.outputs['Result'], separate.inputs['Selection'])
        links.new(source.outputs['Geometry'], separate.inputs['Geometry'])
        links.new(separate.outputs['Selection'], resample.inputs['Curve'])
        links.new(resample.outputs['Curve'], capture.inputs['Geometry'])
        links.new(normal.outputs['Normal'], capture.inputs['Normal'])
        links.new(capture.outputs['Geometry'], transform.inputs['Geometry'])
        links.new(matrix.outputs[0], transform.inputs['Transform'])
        links.new(transform.outputs['Geometry'], set_tilt.inputs['Curve'])
        links.new(capture.outputs['Normal'], direction.inputs['Direction'])
        links.new(matrix.outputs[0], direction.inputs['Transform'])
        links.new(set_tilt.outputs['Curve'], set_normal.inputs['Curve'])
        links.new(direction.outputs[0], set_normal.inputs['Normal'])
        links.new(set_normal.outputs['Curve'], join.inputs['Geometry'])
    links.new(join.outputs['Geometry'], output.inputs['Geometry'])


def sync_system(system):
    """Keep an independent mirror modifier before scatter without altering source splines."""
    if system.system_type != 'PATH' or system.curve_obj is None or system.target_ground is None:
        return
    curve = system.curve_obj
    key = curve.as_pointer()
    if key in _syncing or not curve.is_editable:
        return
    _syncing.add(key)
    try:
        selected = [(spline_index, system.paths[path_index])
                    for spline_index, (path_index, _spline) in enumerate(paths.path_spline_pairs(system))
                    if system.paths[path_index].mirror_enabled]
        visible = sum(not path.hidden for path in system.paths)
        if system.mirror_enabled:
            selected.extend((index, system) for index in range(visible, len(curve.data.splines)))
        modifier = get_modifier(system)
        if not selected:
            if modifier is not None:
                group = modifier.node_group
                curve.modifiers.remove(modifier)
                if group is not None and group.users == 0:
                    bpy.data.node_groups.remove(group)
            _states.pop(key, None)
            return
        inverse = curve.matrix_world.inverted_safe()
        matrices = [(f"{index}:{mask}", inverse @ world_matrix(system, path, mask) @ curve.matrix_world)
                    for index, path in selected for mask in masks(path)]
        signature = tuple((index, tuple(value for row in matrix for value in row))
                          for index, matrix in matrices)
        if modifier is None:
            modifier = curve.modifiers.new("gn_pathMirror", 'NODES')
            modifier[_TAG] = True
        modifier.name = "gn_pathMirror"
        group = modifier.node_group
        if group is None:
            group = bpy.data.node_groups.new("gn_pathMirror", 'GeometryNodeTree')
            group[_TAG] = True
            group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
            group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
            modifier.node_group = group
        elif group.users > 1:
            modifier.node_group = group = group.copy()
        if group.name.split('.')[0] != "gn_pathMirror":
            group.name = "gn_pathMirror"
        state = (group.as_pointer(), signature, group.get("mirror_version"))
        if _states.get(key) != state:
            indices = [index for index, _matrix in matrices]
            if (group.get("mirror_layout", "") != ";".join(indices)
                    or group.get("mirror_version") != _GRAPH_VERSION):
                _build_group(group, indices)
                group["mirror_layout"] = ";".join(indices)
                group["mirror_version"] = _GRAPH_VERSION
            for index, matrix in matrices:
                node = group.nodes[f"Mirror Matrix {index}"]
                for column in range(4):
                    for row in range(4):
                        socket = node.inputs[column * 4 + row]
                        value = matrix[row][column]
                        if abs(socket.default_value - value) > 1e-7:
                            socket.default_value = value
            _states[key] = state
        position = curve.modifiers.find(modifier.name)
        if position != 0:
            curve.modifiers.move(position, 0)
    finally:
        _syncing.discard(key)


def invalidate_guides(depsgraph):
    """Invalidate mesh intersections only when their geometry changes."""
    for update in depsgraph.updates:
        if update.is_updated_geometry:
            data = update.id.original
            _versions[data.as_pointer()] = _versions.get(data.as_pointer(), 0) + 1


def _axis_guide_lines(system, path, depsgraph):
    """Return world-space segments where the mirror plane crosses the ground mesh."""
    ground = system.target_ground
    matrix = ground.matrix_world
    key = (ground.as_pointer(), _versions.get(ground.as_pointer(), 0),
           _versions.get(ground.data.as_pointer(), 0), path.mirror_axis, path.mirror_offset,
           tuple(value for row in matrix for value in row))
    cached = _guides.get((ground.as_pointer(), path.mirror_axis))
    if cached is not None and cached[0] == key:
        return cached[1]
    axis, offset = 'XYZ'.index(path.mirror_axis), path.mirror_offset
    evaluated = ground.evaluated_get(depsgraph)
    mesh = evaluated.to_mesh()
    lines = []
    if mesh is not None:
        try:
            mesh.calc_loop_triangles()
            for triangle in mesh.loop_triangles:
                points = [mesh.vertices[index].co for index in triangle.vertices]
                cuts = []
                distances = [point[axis] - offset for point in points]
                if all(abs(value) < 1e-6 for value in distances):
                    continue
                for index in range(3):
                    a, b = points[index], points[(index + 1) % 3]
                    da, db = distances[index], distances[(index + 1) % 3]
                    cut = a.copy() if abs(da) < 1e-6 else (a.lerp(b, da / (da - db)) if da * db < 0 else None)
                    if cut is not None and all((cut - old).length > 1e-6 for old in cuts):
                        cuts.append(cut)
                if len(cuts) >= 2:
                    lines.extend(matrix @ point for point in cuts[:2])
        finally:
            evaluated.to_mesh_clear()
    if not lines:
        bounds = [Vector(point) for point in ground.bound_box]
        other = [index for index in range(3) if index != axis]
        low = [min(point[index] for point in bounds) for index in other]
        high = [max(point[index] for point in bounds) for index in other]
        corners = []
        for first, second in ((0, 0), (1, 0), (1, 1), (0, 1)):
            point = Vector((0, 0, 0))
            point[axis] = offset
            point[other[0]] = (low[0], high[0])[first]
            point[other[1]] = (low[1], high[1])[second]
            corners.append(matrix @ point)
        lines = [point for index in range(4) for point in (corners[index], corners[(index + 1) % 4])]
    _guides[(ground.as_pointer(), path.mirror_axis)] = key, lines
    return lines


def guide_lines(system, path, depsgraph):
    parts = [_axis_guide_lines(system, SimpleNamespace(mirror_axis=axis, mirror_offset=path.mirror_offset), depsgraph)
             for axis in axes(path)]
    key = tuple(id(part) for part in parts)
    cache_key = (system.target_ground.as_pointer(), 'COMBINED')
    cached = _guides.get(cache_key)
    if cached is not None and cached[0] == key:
        return cached[1]
    lines = [point for part in parts for point in part]
    _guides[cache_key] = key, lines
    return lines


def clear_cache():
    _states.clear()
    _guides.clear()
    _versions.clear()

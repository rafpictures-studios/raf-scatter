"""Geometry Nodes helpers for the linked add-on node groups and socket access."""
import json
import os
import random
import re

import bpy

from .bake import AO_ATTRIBUTE_NAME


#----CONSTANTS----
_NODE_GROUPS_BLEND = os.path.join(
    os.path.dirname(__file__), "..", "resources", "node_groups.blend",
)
PROCEDURAL_POINTS_NODE_GROUP_NAME = "gn_proceduralScatter_points"
PROCEDURAL_INSTANCES_NODE_GROUP_NAME = "gn_proceduralScatter_instances"
MANUAL_POINTS_NODE_GROUP_NAME = "gn_manualScatter_points"
MANUAL_INSTANCES_NODE_GROUP_NAME = "gn_manualScatter_instances"
PATH_EVEN_NODE_GROUP_NAME = "gn_pathScatter_even"
PATH_LEGACY_NODE_GROUP_NAME = "gn_pathScatter_stitching"
PATH_RANDOM_NODE_GROUP_NAME = "gn_pathScatter_random"
PATH_NODE_GROUPS = {'EVEN': PATH_EVEN_NODE_GROUP_NAME, 'RANDOM': PATH_RANDOM_NODE_GROUP_NAME}
PATH_STITCH_TYPE_SOCKET = "Stitching Type"
PATH_STITCH_TYPES = ("Straight", "Cross", "Double", "Feather")
USE_INSTANCES_SOCKET = "Use Instances"
PATH_SEED_SOCKET = "Randomize"
TARGET_GROUND_SOCKET = "Target Ground"
_PATH_STORED_SOCKETS = {
    'NodeSocketFloat': None, 'NodeSocketInt': None, 'NodeSocketBool': None,
    'NodeSocketVector': None, 'NodeSocketRotation': None, 'NodeSocketMenu': None,
    'NodeSocketObject': "objects", 'NodeSocketCollection': "collections",
    'NodeSocketMaterial': "materials",
}
WIND_NODE_GROUP_NAME = "gn_windAnimation"
WIND_SOCKETS = ("Speed", "Power", "Scale", "Distortion", "Switch Direction")
WIND_LOCKED_SOCKETS = {"Random Rotation"}
SURFACE_DEFORM_NAME_PREFIX = "Surface Deform"
EFFECTOR_NODE_GROUPS = {
    'MASK_BY_TEXTURE': "gn_effectorTexture",
    'MASK_BY_POSITION': "gn_effectorPosition",
    'MASK_BY_NORMAL': "gn_effectorSlope",
    'GEOMETRY_PROXIMITY': "gn_effectorProximity",
    'MASK_BY_ATTRIBUTE': "gn_effectorVertex",
    'MASK_BY_AO': "gn_effectorAO",
}
TEXTURE_MENU_OPTIONS = (
    ("Noise", {"Invert Color", "Level", "Seed", "Scale", "Detail", "Roughness"}),
    ("Voronoi", {"Invert Color", "Level", "Seed", "Scale", "Roughness"}),
    ("Wave", {
        "Invert Color", "Level", "Scale", "Detail", "Roughness",
        "Across", "Distortion", "Distortion Scale", "Offset",
    }),
    ("Image", {"Image", "Invert Color", "Level", "Scale UV"}),
)
TEXTURE_SOCKETS_BY_OPTION = dict(TEXTURE_MENU_OPTIONS)
TEXTURE_INTERNAL_SOCKETS = {"Texture", "UV"}
_EDGE_BLEND_SOCKETS = {"Value", "Seed", "Scale", "Detail", "Roughness"}
POSITION_BASE_SOCKETS = {"Axis", "Position", "Level", "Invert"}
POSITION_EDGE_BLEND_SOCKETS = set(_EDGE_BLEND_SOCKETS)
SLOPE_BASE_SOCKETS = {"Position", "Rotate X", "Rotate Y", "Invert"}
SLOPE_EDGE_BLEND_SOCKETS = set(_EDGE_BLEND_SOCKETS)
PROXIMITY_BASE_SOCKETS = {"Distance", "Invert"}
PROXIMITY_EDGE_BLEND_SOCKETS = set(_EDGE_BLEND_SOCKETS)
VERTEX_BASE_SOCKETS = {"Invert"}
VERTEX_EDGE_BLEND_SOCKETS = set(_EDGE_BLEND_SOCKETS)
AO_BASE_SOCKETS = {"Radius", "Invert"}
_UNBOUNDED_SEED_SPAN = 1_000_000
_UNBOUNDED_INT_SEED_RANGE = (0, 10000)
_FLOAT_SEED_LIMIT = 1000.0
USES_INPUT_STRUCTS = "properties" in bpy.types.NodesModifier.bl_rna.properties
_INPUT_STRUCT_FIELDS = ("type", "attribute_name", "layer_name", "value")
_NAME_SUFFIX_RE = re.compile(r"\.\d{3}$")


#----LIBRARY LINK----
def _norm_path(path):
    return os.path.normcase(os.path.abspath(bpy.path.abspath(path)))


def node_group_base_name(node_group):
    """Name of a node group without the .001 suffix Blender adds on a name clash."""
    return _NAME_SUFFIX_RE.sub("", node_group.name)


def get_node_groups_library():
    """The add-on's linked node_groups.blend in this file, or None."""
    target = _norm_path(_NODE_GROUPS_BLEND)
    for library in bpy.data.libraries:
        if _norm_path(library.filepath) == target:
            return library
    return None


def _link_node_groups(names):
    """Link node groups from the add-on library; linked groups cannot be edited in the file."""
    library = get_node_groups_library()
    result = {}
    if library is not None:
        for node_group in bpy.data.node_groups:
            if node_group.library == library and node_group.name in names:
                result[node_group.name] = node_group
    to_load = [name for name in names if name not in result]
    if not to_load:
        return result
    with bpy.data.libraries.load(_NODE_GROUPS_BLEND, link=True) as (data_from, data_to):
        missing = [name for name in to_load if name not in data_from.node_groups]
        if missing:
            raise RuntimeError(f"Node group(s) {missing} not found in {_NODE_GROUPS_BLEND}")
        data_to.node_groups = to_load
    for node_group in data_to.node_groups:
        result[node_group.name] = node_group
    return result


def _link_node_group(name):
    """Link a single node group."""
    return _link_node_groups([name])[name]


def relink_node_groups_library():
    """Point a library linked by another RAF Scatter install (other folder or Blender version)
    at this install's node_groups.blend; return True when a library was moved."""
    if get_node_groups_library() is not None:
        return False
    target = os.path.abspath(_NODE_GROUPS_BLEND)
    for library in bpy.data.libraries:
        if _is_addon_library_path(library.filepath):
            library.filepath = target
            library.reload()
            break
    else:
        return False
    for library in list(bpy.data.libraries):
        if _is_addon_library_path(library.filepath) and not _library_ids(library):
            bpy.data.libraries.remove(library)
    return True


def _is_addon_library_path(path):
    """True for the node_groups.blend of any RAF Scatter install."""
    parts = os.path.normcase(os.path.normpath(bpy.path.abspath(path))).split(os.sep)
    return len(parts) >= 3 and parts[-2:] == ["resources", "node_groups.blend"] and (
        parts[-3].startswith("raf_scatter")
    )


def _library_ids(library):
    """Every datablock of the file that comes from the given library."""
    ids = []
    for attribute in dir(bpy.data):
        if attribute.startswith("_") or attribute == "libraries":
            continue
        collection = getattr(bpy.data, attribute, None)
        if not isinstance(collection, bpy.types.bpy_prop_collection):
            continue
        ids += [
            idb for idb in collection
            if isinstance(idb, bpy.types.ID) and idb.library == library
        ]
    return ids


def count_linked_node_groups():
    library = get_node_groups_library()
    if library is None:
        return 0
    return sum(1 for node_group in bpy.data.node_groups if node_group.library == library)


def make_node_groups_local(show_inputs=False):
    """Make the linked RAF Scatter node groups (and what they use) local; return how many groups.
    show_inputs also shows every input in the modifier panel (the add-on hides most of them)."""
    library = get_node_groups_library()
    if library is None:
        return 0
    names = {
        node_group.name for node_group in bpy.data.node_groups if node_group.library == library
    }
    count = len(names)
    local_before = [
        node_group for node_group in bpy.data.node_groups
        if node_group.library is None and node_group_base_name(node_group) in names
    ]
    known = {node_group.as_pointer() for node_group in local_before}
    remaining = _library_ids(library)
    while remaining:
        for idb in remaining:
            idb.make_local()
        left = _library_ids(library)
        if len(left) == len(remaining):
            break
        remaining = left
    if not remaining:
        bpy.data.libraries.remove(library)
    _replace_older_local_copies(local_before, known, names)
    if show_inputs:
        for node_group in bpy.data.node_groups:
            if node_group.library is None and node_group_base_name(node_group) in names:
                _set_inputs_hidden(node_group, False)
    return count


def _replace_older_local_copies(local_before, known, names):
    """Hand the users and plain name of older local copies to the freshly made-local groups."""
    fresh = {
        node_group_base_name(node_group): node_group for node_group in bpy.data.node_groups
        if node_group.library is None and node_group.as_pointer() not in known
        and node_group_base_name(node_group) in names
    }
    for old in local_before:
        new = fresh.get(node_group_base_name(old))
        if new is None:
            continue
        old.user_remap(new)
        bpy.data.node_groups.remove(old)
    for base_name, node_group in fresh.items():
        node_group.name = base_name


def _set_inputs_hidden(node_group, hidden):
    """Set input visibility one socket at a time as Blender rebuilds the interface."""
    interface = node_group.interface
    protected = ({TARGET_GROUND_SOCKET}
                 if node_group_base_name(node_group) == PROCEDURAL_POINTS_NODE_GROUP_NAME else set())
    for _ in range(len(interface.items_tree)):
        socket = next((item for item in interface.items_tree
                       if item.item_type == 'SOCKET' and item.in_out == 'INPUT'
                       and item.hide_in_modifier != (hidden or item.name in protected)), None)
        if socket is None:
            return
        socket.hide_in_modifier = hidden or socket.name in protected


#----MODIFIER STACK----
def _move_modifier(curve_obj, modifier, target_index):
    """Move a modifier to target_index if it is not already there."""
    current = curve_obj.modifiers.find(modifier.name)
    if current != target_index:
        curve_obj.modifiers.move(current, target_index)


def _is_surface_deform_modifier(modifier):
    """True for the native Surface Deform and its GeoNodes variant."""
    return (
        modifier.type == 'SURFACE_DEFORM'
        or (
            modifier.type == 'NODES'
            and modifier.node_group is not None
            and modifier.node_group.name.startswith(SURFACE_DEFORM_NAME_PREFIX)
        )
    )


def _deduplicate_surface_deform(curve_obj):
    """Collapse duplicate Surface Deform modifiers and stale node groups."""
    base_group = bpy.data.node_groups.get(SURFACE_DEFORM_NAME_PREFIX)
    surface_deform_mods = [
        mod for mod in curve_obj.modifiers if _is_surface_deform_modifier(mod)
    ]
    if not surface_deform_mods:
        return
    keeper = surface_deform_mods[0]
    if keeper.type == 'NODES' and base_group is not None:
        keeper.node_group = base_group
    for extra in surface_deform_mods[1:]:
        curve_obj.modifiers.remove(extra)
    for group in list(bpy.data.node_groups):
        if group.name.startswith(f"{SURFACE_DEFORM_NAME_PREFIX}.") and group.users == 0:
            bpy.data.node_groups.remove(group)


def _is_effector_modifier(modifier):
    """True if the modifier uses one of the addon effector node groups."""
    return (
        modifier.type == 'NODES'
        and modifier.node_group is not None
        and node_group_base_name(modifier.node_group) in EFFECTOR_NODE_GROUPS.values()
    )


def _effector_block_base(curve_obj):
    """Return the first stack slot effectors may occupy."""
    for group_name in (
        PROCEDURAL_POINTS_NODE_GROUP_NAME, MANUAL_POINTS_NODE_GROUP_NAME, *PATH_NODE_GROUPS.values(),
    ):
        points = find_modifier_by_node_group(curve_obj, group_name)
        if points is not None:
            return curve_obj.modifiers.find(points.name) + 1
    for i, mod in enumerate(curve_obj.modifiers):
        if _is_surface_deform_modifier(mod):
            return i + 1
    return 0


def _effector_block_end(curve_obj):
    """Return the first stack slot below every effector."""
    end = _effector_block_base(curve_obj)
    for i, mod in enumerate(curve_obj.modifiers):
        if _is_effector_modifier(mod) and i + 1 > end:
            end = i + 1
    return end


def _cap_before_instances(curve_obj, index):
    """Keep masks above the first instances modifier."""
    for name in (MANUAL_INSTANCES_NODE_GROUP_NAME, PROCEDURAL_INSTANCES_NODE_GROUP_NAME):
        instances = find_modifier_by_node_group(curve_obj, name)
        if instances is not None:
            return min(index, curve_obj.modifiers.find(instances.name))
    return index


#----SOCKET ACCESS----
def _find_socket(node_tree, socket_name):
    """Find a socket by name in any direction."""
    for item in node_tree.interface.items_tree:
        if item.item_type == 'SOCKET' and item.name == socket_name:
            return item
    return None


def find_input_socket(node_tree, socket_name, after=None):
    """Find an INPUT socket by name; after only looks past the input of that name (two Seeds)."""
    found_after = after is None
    for item in node_tree.interface.items_tree:
        if item.item_type != 'SOCKET' or item.in_out != 'INPUT':
            continue
        if not found_after:
            found_after = item.name == after
        elif item.name == socket_name:
            return item
    return None


def read_node_group_inputs(node_group):
    """Return name, identifier, type, default and range for every input socket."""
    inputs = []
    for item in node_group.interface.items_tree:
        if item.item_type != 'SOCKET' or item.in_out != 'INPUT':
            continue
        inputs.append({
            "name": item.name,
            "identifier": item.identifier,
            "socket_type": item.socket_type,
            "default_value": getattr(item, "default_value", None),
            "min_value": getattr(item, "min_value", None),
            "max_value": getattr(item, "max_value", None),
        })
    return inputs


def find_modifier_by_node_group(curve_obj, node_group_name):
    """Return the first NODES modifier using the named node group."""
    if curve_obj is None:
        return None
    for modifier in curve_obj.modifiers:
        if (
            modifier.type == 'NODES'
            and modifier.node_group is not None
            and node_group_base_name(modifier.node_group) == node_group_name
        ):
            return modifier
    return None


def get_procedural_modifier(system):
    """Procedural points modifier of a PROCEDURAL system."""
    if system is None or system.system_type != 'PROCEDURAL':
        return None
    return find_modifier_by_node_group(system.curve_obj, PROCEDURAL_POINTS_NODE_GROUP_NAME)


def get_instances_modifier(system):
    """Return the instances stage of a procedural system."""
    if system is None or system.system_type != 'PROCEDURAL':
        return None
    return find_modifier_by_node_group(system.curve_obj, PROCEDURAL_INSTANCES_NODE_GROUP_NAME)


def get_manual_points_modifier(system):
    """Points modifier of a MANUAL system."""
    if system is None or system.system_type != 'MANUAL':
        return None
    return find_modifier_by_node_group(system.curve_obj, MANUAL_POINTS_NODE_GROUP_NAME)


def get_manual_instances_modifier(system):
    """Instances modifier of a MANUAL system."""
    if system is None or system.system_type != 'MANUAL':
        return None
    return find_modifier_by_node_group(system.curve_obj, MANUAL_INSTANCES_NODE_GROUP_NAME)


def get_path_modifier(system):
    """Even (stitching) or Random modifier of a PATH system."""
    if system is None or system.system_type != 'PATH':
        return None
    for group_name in (*PATH_NODE_GROUPS.values(), PATH_LEGACY_NODE_GROUP_NAME):
        modifier = find_modifier_by_node_group(system.curve_obj, group_name)
        if modifier is not None:
            return modifier
    return None


def get_path_mode(modifier):
    """'EVEN' or 'RANDOM' from the node group of a path modifier, or None."""
    if modifier is None or modifier.node_group is None:
        return None
    base_name = node_group_base_name(modifier.node_group)
    if base_name == PATH_LEGACY_NODE_GROUP_NAME:
        return 'EVEN'
    for mode, group_name in PATH_NODE_GROUPS.items():
        if group_name == base_name:
            return mode
    return None


def get_effector_modifier(system, effector):
    """Modifier mirrored by an effector list item."""
    if system is None or system.curve_obj is None:
        return None
    if not effector.modifier_name:
        return None
    return system.curve_obj.modifiers.get(effector.modifier_name)


#----SOCKET VALUE STORAGE----
def _input_struct(modifier, socket):
    """Return the per-socket input struct of a modifier (Blender 5.2+), or None."""
    return getattr(modifier.properties.inputs, socket.identifier, None)


def _menu_enum_items(struct):
    return struct.bl_rna.properties["value"].enum_items


def _has_input(modifier, socket):
    if USES_INPUT_STRUCTS:
        return _input_struct(modifier, socket) is not None
    return socket.identifier in modifier


def read_socket_value(modifier, socket, fallback=None):
    """Read the modifier value of an interface socket; Menu sockets give their item id."""
    if not USES_INPUT_STRUCTS:
        return modifier.get(socket.identifier, fallback)
    struct = _input_struct(modifier, socket)
    if struct is None or not hasattr(struct, "value"):
        return fallback
    value = struct.value
    if socket.socket_type == 'NodeSocketMenu':
        items = _menu_enum_items(struct)
        return items[value].value if value in items else fallback
    if hasattr(value, "__len__") and not isinstance(value, str):
        return list(value)
    return value


def _write_socket_value(modifier, socket, value):
    """Write a modifier socket value; Menu sockets take their item id. Return success."""
    if not USES_INPUT_STRUCTS:
        try:
            modifier[socket.identifier] = value
        except TypeError:
            del modifier[socket.identifier]
            modifier[socket.identifier] = value
        return True
    struct = _input_struct(modifier, socket)
    if struct is None or not hasattr(struct, "value"):
        return False
    if socket.socket_type == 'NodeSocketMenu' and isinstance(value, int):
        names = [item.identifier for item in _menu_enum_items(struct) if item.value == value]
        if not names:
            return False
        value = names[0]
    try:
        struct.value = value
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def _copy_input_structs(source, target):
    """Copy every input value, mode and attribute name between two modifiers (5.2+)."""
    for socket in source.node_group.interface.items_tree:
        if socket.item_type != 'SOCKET' or socket.in_out != 'INPUT':
            continue
        src, dst = _input_struct(source, socket), _input_struct(target, socket)
        if src is None or dst is None:
            continue
        for field in _INPUT_STRUCT_FIELDS:
            if hasattr(src, field):
                try:
                    setattr(dst, field, getattr(src, field))
                except (TypeError, ValueError, AttributeError):
                    continue


#----SOCKET ACCESS----
def get_modifier_input_prop(modifier, socket_name, after=None):
    """Return (owner, property path) to draw a socket with layout.prop, or None."""
    if modifier is None or modifier.node_group is None:
        return None
    socket = find_input_socket(modifier.node_group, socket_name, after)
    if socket is None or not _has_input(modifier, socket):
        return None
    if USES_INPUT_STRUCTS:
        struct = _input_struct(modifier, socket)
        return (struct, "value") if hasattr(struct, "value") else None
    return modifier, f'["{socket.identifier}"]'


def get_modifier_input_value(modifier, socket_name, fallback=None, after=None):
    """Read a socket value from the modifier, or fallback."""
    if modifier is None or modifier.node_group is None:
        return fallback
    socket = find_input_socket(modifier.node_group, socket_name, after)
    if socket is None:
        return fallback
    return read_socket_value(modifier, socket, fallback)


def get_menu_socket_items(modifier, socket_name):
    """Return {item name: stored value} of a Menu socket; values are item ids, not positions."""
    if modifier is None or modifier.node_group is None:
        return {}
    socket = find_input_socket(modifier.node_group, socket_name)
    if socket is None or not _has_input(modifier, socket):
        return {}
    if USES_INPUT_STRUCTS:
        return {item.name: item.value for item in _menu_enum_items(_input_struct(modifier, socket))}
    try:
        items = modifier.id_properties_ui(socket.identifier).as_dict().get("items", ())
    except (TypeError, KeyError):
        return {}
    return {item[1]: item[4] for item in items}


def get_menu_socket_label(modifier, socket_name):
    """Return the name of the item currently stored in a Menu socket, or None."""
    value = get_modifier_input_value(modifier, socket_name)
    for name, item_value in get_menu_socket_items(modifier, socket_name).items():
        if item_value == value:
            return name
    return None


def set_modifier_input_value(modifier, socket_name, value, after=None):
    """Write a socket value by name and heal stale modifier keys."""
    if modifier is None or modifier.node_group is None:
        return False
    socket = find_input_socket(modifier.node_group, socket_name, after)
    if socket is None or not _write_socket_value(modifier, socket, value):
        return False
    modifier.id_data.update_tag()
    enabled = modifier.show_viewport
    modifier.show_viewport = not enabled
    modifier.show_viewport = enabled
    return True


def ensure_modifier_socket_defaults(modifier):
    """Materialize missing socket keys from node group defaults."""
    if modifier is None or modifier.node_group is None or USES_INPUT_STRUCTS:
        return
    for item in modifier.node_group.interface.items_tree:
        if item.item_type != 'SOCKET' or item.in_out != 'INPUT':
            continue
        if item.identifier in modifier:
            continue
        default = getattr(item, "default_value", None)
        if default is None:
            continue
        try:
            modifier[item.identifier] = default
        except (TypeError, OverflowError):
            continue


def ensure_system_modifier_defaults(system):
    """Run ensure_modifier_socket_defaults() on every modifier a system owns."""
    if system is None or system.curve_obj is None:
        return
    ensure_modifier_socket_defaults(get_procedural_modifier(system))
    ensure_modifier_socket_defaults(get_manual_points_modifier(system))
    path_modifier = get_path_modifier(system)
    ensure_modifier_socket_defaults(path_modifier)
    heal_path_modifier(system, path_modifier)
    ensure_modifier_socket_defaults(get_instances_modifier(system))
    ensure_modifier_socket_defaults(get_manual_instances_modifier(system))
    for effector in system.effectors:
        ensure_modifier_socket_defaults(get_effector_modifier(system, effector))


def is_seed_socket(socket_name):
    """True for the inputs drawn with a random seed button (Randomize is the path master seed)."""
    return socket_name.endswith("Seed") or socket_name == PATH_SEED_SOCKET


def randomize_seed(modifier, socket_name="Seed", after=None):
    """Write a random value inside the socket range; return False if the socket is missing."""
    if modifier is None or modifier.node_group is None:
        return False
    socket = find_input_socket(modifier.node_group, socket_name, after)
    if socket is None:
        return False
    if socket.socket_type == 'NodeSocketInt':
        low, high = socket.min_value, socket.max_value
        if high - low > _UNBOUNDED_SEED_SPAN:
            low, high = _UNBOUNDED_INT_SEED_RANGE
        value = random.randint(low, high)
    else:
        low = max(socket.min_value, -_FLOAT_SEED_LIMIT)
        high = min(socket.max_value, _FLOAT_SEED_LIMIT)
        value = round(random.uniform(low, high), 2)
    return set_modifier_input_value(modifier, socket_name, value, after)


#----EFFECTOR MODIFIERS----
def _wire_texture_uv(modifier, target_ground):
    """Wire the UV socket from the target ground."""
    socket = find_input_socket(modifier.node_group, "UV")
    if socket is None or target_ground is None:
        return
    if socket.socket_type == 'NodeSocketObject':
        _write_socket_value(modifier, socket, target_ground)
    elif socket.socket_type == 'NodeSocketString':
        uv_layers = target_ground.data.uv_layers
        if uv_layers.active is not None:
            _write_socket_value(modifier, socket, uv_layers.active.name)


def _wire_vertex_ground(modifier, target_ground):
    """Wire the vertex mask target ground socket."""
    if target_ground is None:
        return
    socket = find_input_socket(modifier.node_group, "Target Ground")
    if socket is not None:
        _write_socket_value(modifier, socket, target_ground)


def wire_ao_ground(modifier, target_ground):
    """Point the AO mask at the target ground and its baked color attribute."""
    if target_ground is None or modifier is None or modifier.node_group is None:
        return
    for socket_name, value in (("Object", target_ground), ("Attribute", AO_ATTRIBUTE_NAME)):
        socket = find_input_socket(modifier.node_group, socket_name)
        if socket is not None:
            _write_socket_value(modifier, socket, value)


def get_effector_node_group(effector_type):
    """Append and return the node group registered for an effector type."""
    group_name = EFFECTOR_NODE_GROUPS.get(effector_type)
    if group_name is None:
        return None
    return _link_node_group(group_name)


def append_effector_to_stack(curve_obj, effector_type, modifier_name, target_ground=None):
    """Create an effector modifier at the top of the effector block."""
    node_group = get_effector_node_group(effector_type)
    if node_group is None:
        return None
    modifier = curve_obj.modifiers.new(name=modifier_name, type='NODES')
    modifier.node_group = node_group
    ensure_modifier_socket_defaults(modifier)
    if effector_type == 'MASK_BY_TEXTURE':
        _wire_texture_uv(modifier, target_ground)
    elif effector_type == 'MASK_BY_ATTRIBUTE':
        _wire_vertex_ground(modifier, target_ground)
    elif effector_type == 'MASK_BY_AO':
        wire_ao_ground(modifier, target_ground)
    _move_modifier(
        curve_obj, modifier,
        _cap_before_instances(curve_obj, _effector_block_base(curve_obj)),
    )
    return modifier


def remove_effector_modifier(system, effector):
    """Remove the effector's modifier; returns False if none exists."""
    modifier = get_effector_modifier(system, effector)
    if modifier is None:
        return False
    system.curve_obj.modifiers.remove(modifier)
    return True


def duplicate_effector_modifier(curve_obj, modifier):
    """Copy an effector modifier with all socket values to the top of the effector block."""
    new_modifier = curve_obj.modifiers.new(name=modifier.name, type='NODES')
    new_modifier.node_group = modifier.node_group
    if USES_INPUT_STRUCTS:
        _copy_input_structs(modifier, new_modifier)
    else:
        for key in modifier.keys():
            new_modifier[key] = modifier[key]
    ensure_modifier_socket_defaults(new_modifier)
    _move_modifier(
        curve_obj, new_modifier,
        _cap_before_instances(curve_obj, _effector_block_base(curve_obj)),
    )
    return new_modifier


def resync_effector_modifier_links(system):
    """Re-link effector items whose modifier was renamed outside the addon."""
    if system is None or system.curve_obj is None:
        return
    curve_obj = system.curve_obj
    modifiers = curve_obj.modifiers
    stale = []
    for effector in system.effectors:
        if effector.curve_obj is None:
            effector.curve_obj = curve_obj
        if not effector.modifier_name or modifiers.get(effector.modifier_name) is None:
            stale.append(effector)
    if not stale:
        return
    claimed = {
        effector.modifier_name for effector in system.effectors
        if effector.modifier_name and modifiers.get(effector.modifier_name) is not None
    }
    unclaimed = [
        modifier for modifier in modifiers
        if _is_effector_modifier(modifier) and modifier.name not in claimed
    ]
    if len(unclaimed) != len(stale):
        return
    for effector, modifier in zip(stale, unclaimed):
        effector.modifier_name = modifier.name
        if effector.name != modifier.name:
            effector.name = modifier.name


#----INSTANCES MODIFIERS----
def _add_instances_modifier(curve_obj, group_name):
    """Create an instances modifier directly below the effector block."""
    node_group = _link_node_group(group_name)
    modifier = curve_obj.modifiers.new(name=group_name, type='NODES')
    modifier.node_group = node_group
    ensure_modifier_socket_defaults(modifier)
    _move_modifier(curve_obj, modifier, _effector_block_end(curve_obj))
    _keep_animation_last(curve_obj)
    return modifier


def _remove_instances_modifier(curve_obj, group_name):
    """Remove an instances modifier."""
    modifier = find_modifier_by_node_group(curve_obj, group_name)
    if modifier is None:
        return False
    curve_obj.modifiers.remove(modifier)
    return True


def _apply_instances_assignment(modifier, mode, obj, collection):
    """Write a cached instance assignment onto an instances modifier."""
    if modifier is None:
        return
    set_modifier_input_value(modifier, "Instances", mode)
    if obj is not None:
        set_modifier_input_value(modifier, "Object", obj)
    if collection is not None:
        set_modifier_input_value(modifier, "Collection", collection)


def enable_procedural_instances(system):
    """Add the procedural instances stage and apply its cached source."""
    modifier = get_instances_modifier(system)
    if modifier is None:
        modifier = _add_instances_modifier(system.curve_obj, PROCEDURAL_INSTANCES_NODE_GROUP_NAME)
    apply_instances_assignment(system)
    return modifier


def apply_instances_assignment(system):
    """Write the cached procedural assignment onto the procedural modifier."""
    if system is None:
        return
    _apply_instances_assignment(
        get_instances_modifier(system),
        system.instances_mode, system.instances_object, system.instances_collection,
    )


def add_manual_instances_modifier(curve_obj):
    """Create the manual instances modifier below the effector block."""
    return _add_instances_modifier(curve_obj, MANUAL_INSTANCES_NODE_GROUP_NAME)


def remove_manual_instances_modifier(curve_obj):
    """Remove the manual instances modifier."""
    return _remove_instances_modifier(curve_obj, MANUAL_INSTANCES_NODE_GROUP_NAME)


def apply_manual_instances_assignment(system):
    """Write the cached manual assignment onto its instances modifier."""
    if system is None:
        return
    _apply_instances_assignment(
        get_manual_instances_modifier(system),
        system.manual_instances_mode,
        system.manual_instances_object,
        system.manual_instances_collection,
    )


#----ANIMATION MODIFIERS----
def get_system_instances_modifier(system):
    """The instances modifier of a system of either type."""
    if system is None:
        return None
    if system.system_type == 'PATH':
        modifier = get_path_modifier(system)
        if get_path_mode(modifier) == 'RANDOM' and get_modifier_input_value(modifier, USE_INSTANCES_SOCKET, False):
            return modifier
        return None
    if system.system_type == 'MANUAL':
        return get_manual_instances_modifier(system)
    return get_instances_modifier(system)


def get_wind_modifier(system):
    if system is None or system.curve_obj is None:
        return None
    return find_modifier_by_node_group(system.curve_obj, WIND_NODE_GROUP_NAME)


def _keep_animation_last(curve_obj):
    """Keep wind after the scatter instances."""
    modifier = find_modifier_by_node_group(curve_obj, WIND_NODE_GROUP_NAME)
    if modifier is not None:
        _move_modifier(curve_obj, modifier, len(curve_obj.modifiers) - 1)


def enable_wind(system):
    """Add wind to the finished instances and keep their original random rotation."""
    instances = get_system_instances_modifier(system)
    if instances is None or get_wind_modifier(system) is not None:
        return None
    node_group = _link_node_group(WIND_NODE_GROUP_NAME)
    if system.system_type == 'PATH':
        saved = {name: list(get_modifier_input_value(instances, name, (0.0, 0.0, 0.0)))
                 for name in ("Rotate Min", "Rotate Max")}
        system.wind_saved_path_rotation = json.dumps(saved)
        for name in saved:
            set_modifier_input_value(instances, name, (0.0, 0.0, 0.0))
    else:
        system.wind_saved_rotation = tuple(
            get_modifier_input_value(instances, "Random Rotation", (0.0, 0.0, 0.0)))
        set_modifier_input_value(instances, "Random Rotation", (0.0, 0.0, 0.0))
    curve_obj = system.curve_obj
    modifier = curve_obj.modifiers.new(name=WIND_NODE_GROUP_NAME, type='NODES')
    modifier.node_group = node_group
    ensure_modifier_socket_defaults(modifier)
    reset_wind(modifier)
    _keep_animation_last(curve_obj)
    return modifier


def reset_wind(modifier):
    """Write the node group's own default into every wind setting."""
    for socket_name in WIND_SOCKETS:
        socket = find_input_socket(modifier.node_group, socket_name)
        if socket is not None:
            set_modifier_input_value(modifier, socket_name, socket.default_value)


def read_wind_settings(modifier):
    """The wind settings as plain values, for the wind clipboard."""
    settings = {}
    for socket_name in WIND_SOCKETS:
        value = get_modifier_input_value(modifier, socket_name)
        if isinstance(value, (bool, int, float)):
            settings[socket_name] = value
    return settings


def write_wind_settings(modifier, settings):
    for socket_name in WIND_SOCKETS:
        if socket_name in settings:
            set_modifier_input_value(modifier, socket_name, settings[socket_name])


def disable_wind(system):
    """Remove the wind modifier and give the instances their own rotation values back."""
    modifier = get_wind_modifier(system)
    if modifier is None:
        return False
    system.curve_obj.modifiers.remove(modifier)
    instances = get_system_instances_modifier(system)
    if system.system_type == 'PATH':
        saved = json.loads(system.wind_saved_path_rotation or "{}")
        for name, value in saved.items():
            set_modifier_input_value(instances, name, value)
        system.wind_saved_path_rotation = "{}"
    else:
        set_modifier_input_value(instances, "Random Rotation", tuple(system.wind_saved_rotation))
    return True


#----PATH SYSTEMS----
def hide_path_inputs(node_group):
    """Hide the inputs of a linked path group in the modifier panel (reset on every file load)."""
    if node_group is None or node_group.library is None:
        return
    _set_inputs_hidden(node_group, True)


def heal_path_modifier(system, modifier):
    """Hide path inputs and keep the target ground connected."""
    if modifier is None or modifier.node_group is None:
        return
    if node_group_base_name(modifier.node_group) == PATH_LEGACY_NODE_GROUP_NAME:
        values = _read_path_values(modifier)
        modifier.node_group = _link_node_group(PATH_EVEN_NODE_GROUP_NAME)
        ensure_modifier_socket_defaults(modifier)
        _write_path_values(modifier, values)
    hide_path_inputs(modifier.node_group)
    curve = system.curve_obj
    display_key = "raf_path_previous_display"
    if get_path_mode(modifier) == 'RANDOM' and not get_modifier_input_value(
        modifier, USE_INSTANCES_SOCKET, False,
    ):
        if display_key not in curve:
            curve[display_key] = curve.display_type
        if curve.display_type != 'WIRE':
            curve.display_type = 'WIRE'
    elif display_key in curve:
        curve.display_type = curve[display_key]
        del curve[display_key]
    target = system.target_ground
    socket = find_input_socket(modifier.node_group, TARGET_GROUND_SOCKET)
    if target is not None and socket is not None and read_socket_value(modifier, socket) != target:
        _write_socket_value(modifier, socket, target)
        modifier.id_data.update_tag()


def _path_input_sockets(node_group):
    return [
        item for item in node_group.interface.items_tree
        if item.item_type == 'SOCKET' and item.in_out == 'INPUT'
        and item.name != TARGET_GROUND_SOCKET and item.socket_type in _PATH_STORED_SOCKETS
    ]


def _read_path_values(modifier):
    """Return {socket name: JSON value} of a path modifier; ID values are stored by name."""
    values = {}
    for socket in _path_input_sockets(modifier.node_group):
        value = read_socket_value(modifier, socket)
        if _PATH_STORED_SOCKETS[socket.socket_type] is not None:
            value = None if value is None else value.name
        elif hasattr(value, "__len__") and not isinstance(value, str):
            value = [float(component) for component in value]
        values[socket.name] = value
    return values


def _write_path_values(modifier, values):
    for socket in _path_input_sockets(modifier.node_group):
        if socket.name not in values:
            continue
        value = values[socket.name]
        collection = _PATH_STORED_SOCKETS[socket.socket_type]
        if collection is not None:
            value = getattr(bpy.data, collection).get(value) if value else None
            if value is None:
                continue
        _write_socket_value(modifier, socket, value)


def _load_path_values(system):
    try:
        values = json.loads(system.path_saved_values or "{}")
    except ValueError:
        return {}
    return values if isinstance(values, dict) else {}


def _new_path_modifier(system, mode, index):
    """Add a path modifier of a mode at the node group defaults, at a stack index."""
    curve_obj = system.curve_obj
    node_group = _link_node_group(PATH_NODE_GROUPS[mode])
    hide_path_inputs(node_group)
    modifier = curve_obj.modifiers.new(name=node_group.name, type='NODES')
    modifier.node_group = node_group
    _move_modifier(curve_obj, modifier, index)
    ensure_modifier_socket_defaults(modifier)
    return modifier


def set_path_mode(system, mode):
    """Swap Even and Random; each mode keeps its own values (a new modifier, never a group swap)."""
    curve_obj = system.curve_obj
    old = get_path_modifier(system)
    old_mode = get_path_mode(old)
    if old_mode == mode:
        return old
    disable_wind(system)
    saved = _load_path_values(system)
    index = 0
    if old is not None:
        if old_mode is not None:
            saved[old_mode] = _read_path_values(old)
        index = curve_obj.modifiers.find(old.name)
        curve_obj.modifiers.remove(old)
    system.path_saved_values = json.dumps(saved)
    modifier = _new_path_modifier(system, mode, index)
    _write_path_values(modifier, saved.get(mode, {}))
    heal_path_modifier(system, modifier)
    return modifier


def reset_path_settings(system):
    """Put the current path mode back to the node group defaults."""
    old = get_path_modifier(system)
    mode = get_path_mode(old)
    if mode is None:
        return None
    disable_wind(system)
    curve_obj = system.curve_obj
    index = curve_obj.modifiers.find(old.name)
    instance_inputs = {}
    if mode == 'RANDOM' and get_modifier_input_value(old, USE_INSTANCES_SOCKET, False):
        instance_inputs = {
            name: get_modifier_input_value(old, name)
            for name in (USE_INSTANCES_SOCKET, "Menu", "Object", "Collection")
        }
    curve_obj.modifiers.remove(old)
    saved = _load_path_values(system)
    saved.pop(mode, None)
    system.path_saved_values = json.dumps(saved)
    modifier = _new_path_modifier(system, mode, index)
    for name, value in instance_inputs.items():
        set_modifier_input_value(modifier, name, value)
    heal_path_modifier(system, modifier)
    return modifier


def toggle_path_instances(system):
    """Enable instances on a Random path."""
    modifier = get_path_modifier(system)
    if get_path_mode(modifier) != 'RANDOM' or get_modifier_input_value(modifier, USE_INSTANCES_SOCKET, False):
        return False
    if not set_modifier_input_value(modifier, USE_INSTANCES_SOCKET, True):
        return False
    heal_path_modifier(system, modifier)
    return True


def set_stitch_type(system, stitch_name):
    """Set the Stitching Type of an Even path; the other values are shared by every type."""
    modifier = get_path_modifier(system)
    items = get_menu_socket_items(modifier, PATH_STITCH_TYPE_SOCKET)
    if stitch_name not in items:
        return False
    return set_modifier_input_value(modifier, PATH_STITCH_TYPE_SOCKET, items[stitch_name])


#----SYSTEM SETUP----
def _legacy_input(modifier, number):
    """Read a stored input even when the combined group is missing."""
    key = f"Socket_{number}"
    if USES_INPUT_STRUCTS:
        struct = getattr(modifier.properties.inputs, key, None)
        if struct is not None and hasattr(struct, "value"):
            if number == 11:
                return _menu_enum_items(struct)[struct.value].value
            return struct.value
    return modifier.get(key)


def split_legacy_procedural(system):
    """Move the combined procedural modifier's saved inputs onto separate stages."""
    if system.system_type != 'PROCEDURAL' or system.curve_obj is None:
        return
    curve = system.curve_obj
    old = find_modifier_by_node_group(curve, "gn_proceduralScatter")
    if old is None or curve.library is not None:
        return
    point_inputs = ((2, "Target Ground"), (6, "Distance Min"), (4, "Density"), (5, "Seed"))
    instance_inputs = (
        (11, "Instances"), (12, "Object"), (13, "Collection"), (14, "Align Surface"),
        (15, "Scale Min"), (16, "Scale Max"), (17, "Random Rotation"), (18, "Translation"),
        (19, "Seed"), (20, "Edge Falloff"), (21, "Falloff"), (22, "Local Space"),
    )
    enabled = _legacy_input(old, 10)
    if enabled is None and old.node_group.is_missing:
        return
    groups = [PROCEDURAL_POINTS_NODE_GROUP_NAME]
    if enabled:
        groups.append(PROCEDURAL_INSTANCES_NODE_GROUP_NAME)
    linked = _link_node_groups(groups)
    created = []
    try:
        for name, inputs in zip(groups, (point_inputs, instance_inputs)):
            mod = curve.modifiers.new(name, 'NODES')
            created.append(mod)
            mod.node_group = linked[name]
            ensure_modifier_socket_defaults(mod)
            mod.show_viewport, mod.show_render = old.show_viewport, old.show_render
            for number, socket_name in inputs:
                value = _legacy_input(old, number)
                if number == 2 and value is None:
                    value = system.target_ground
                if number == 14 and get_wind_modifier(system) and "wind_saved_align" in system:
                    value = bool(system["wind_saved_align"])
                if value is not None:
                    socket = find_input_socket(mod.node_group, socket_name)
                    if socket.socket_type == 'NodeSocketBool':
                        value = bool(value)
                    if not _write_socket_value(mod, socket, value):
                        raise ValueError(f"Could not restore {socket_name} on {name}")
            index = curve.modifiers.find(old.name) if name == groups[0] else _effector_block_end(curve)
            _move_modifier(curve, mod, index)
    except Exception:
        for mod in reversed(created):
            curve.modifiers.remove(mod)
        raise
    curve.modifiers.remove(old)
    _keep_animation_last(curve)


def setup_system_modifier_stack(curve_obj, system_type, target_ground):
    """Create the points-stage modifier for a system and wire its target."""
    _deduplicate_surface_deform(curve_obj)
    if system_type == 'PATH':
        node_group = _link_node_group(PATH_RANDOM_NODE_GROUP_NAME)
        hide_path_inputs(node_group)
        modifier = curve_obj.modifiers.new(name=node_group.name, type='NODES')
        modifier.node_group = node_group
        ensure_modifier_socket_defaults(modifier)
        socket = find_input_socket(node_group, TARGET_GROUND_SOCKET)
        if socket is not None:
            _write_socket_value(modifier, socket, target_ground)
        return modifier
    if system_type == 'MANUAL':
        node_group = _link_node_group(MANUAL_POINTS_NODE_GROUP_NAME)
        modifier = curve_obj.modifiers.new(name=MANUAL_POINTS_NODE_GROUP_NAME, type='NODES')
        modifier.node_group = node_group
        ensure_modifier_socket_defaults(modifier)
        return modifier
    node_group = _link_node_group(PROCEDURAL_POINTS_NODE_GROUP_NAME)
    modifier = curve_obj.modifiers.new(name=PROCEDURAL_POINTS_NODE_GROUP_NAME, type='NODES')
    modifier.node_group = node_group
    ensure_modifier_socket_defaults(modifier)
    target_socket = _find_socket(node_group, "Target Ground")
    if target_socket is not None:
        _write_socket_value(modifier, target_socket, target_ground)
    return modifier


def duplicate_system_curve(curve_obj):
    """Copy a system's curve object (data + modifiers) into the same collections."""
    new_obj = curve_obj.copy()
    new_obj.data = curve_obj.data.copy()
    for collection in curve_obj.users_collection:
        collection.objects.link(new_obj)
    return new_obj

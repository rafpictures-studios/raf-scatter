"""PropertyGroups, Scene properties, update callbacks and rename sync."""
import re

import bpy
from bpy.props import (
    BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
    IntProperty, PointerProperty, StringProperty,
)
from bpy.app.handlers import persistent
from bpy.types import PropertyGroup

from .utils import brushes as brush_utils, geonodes as geonodes_utils, icons as icon_utils
from .utils import mirror as mirror_utils
from .utils import paths as path_utils
from .utils import pen as pen_utils


#----TYPE CONSTANTS----
EFFECTOR_TYPE_ITEMS = (
    ('MASK_BY_TEXTURE', "Texture Mask", "Noise, voronoi, wave and more", 'TEXTURE', 0),
    ('MASK_BY_POSITION', "Position Mask", "Based on point position", 'EMPTY_AXIS', 1),
    ('MASK_BY_NORMAL', "Slope Mask", "Based on surface normal", 'NORMALS_FACE', 2),
    ('GEOMETRY_PROXIMITY', "Proximity Mask", "By object or by collection", 'CON_DISTLIMIT', 3),
    ('MASK_BY_ATTRIBUTE', "Vertex Mask", "Weight paint or color attribute", 'GROUP_VCOL', 4),
    ('MASK_BY_AO', "AO Mask", "Ambient occlusion baked on the ground", 'SHADING_RENDERED', 5),
)
EFFECTOR_TYPE_ICONS = {identifier: icon for identifier, _, _, icon, _ in EFFECTOR_TYPE_ITEMS}
EFFECTOR_TYPE_LABELS = {identifier: name for identifier, name, _, _, _ in EFFECTOR_TYPE_ITEMS}
EFFECTOR_ICON_NAMES = {
    'MASK_BY_TEXTURE': "texture_mask",
    'MASK_BY_POSITION': "position_mask",
    'MASK_BY_NORMAL': "slope_mask",
    'GEOMETRY_PROXIMITY': "proximity_mask",
    'MASK_BY_ATTRIBUTE': "vertex_mask",
    'MASK_BY_AO': "ambientOcclusion_mask",
}
PROCEDURAL_ONLY_EFFECTORS = {'MASK_BY_NORMAL', 'MASK_BY_ATTRIBUTE'}
SYSTEM_AUTO_NAME_SUFFIX = "_scatter"
_AUTO_SYSTEM_NAME_RE = re.compile(
    r"^(?:(?:paintScatter|manualScatter|proceduralScatter|pathScatter)_\d{2,}|.+"
    + SYSTEM_AUTO_NAME_SUFFIX + r")(?:\.\d{3})?$"
)
_NAME_NUMBER_SUFFIX_RE = re.compile(r"\.\d{3}$")
VERTEX_MASK_GROUP_PREFIX = "wp_scatter"
BRUSH_TYPE_ITEMS = (
    ('LINE', "Add", "Add — place new points on the target surface", 'ADD', 0),
    (
        'DENSITY', "Density", "Density — increase or decrease point density locally",
        'STICKY_UVS_LOC', 1,
    ),
    ('GROW', "Grow", "Grow — grow points within the brush area", 'ZOOM_IN', 2),
    ('DELETE', "Delete", "Delete — remove points within the brush area", 'TRASH', 3),
    ('SLIDE', "Slide", "Slide — slide points along the target surface", 'ARROW_LEFTRIGHT', 4),
)
BRUSH_ICON_NAMES = {
    'LINE': "brush_line",
    'DENSITY': "brush_density",
    'GROW': "brush_grow",
    'DELETE': "brush_delete",
    'SLIDE': "brush_slide",
}


#----MODULE STATE----
_brush_enum_cache = []
_RENAME_OWNER = object()


#----NAMES----
def ground_label(ground):
    """Name of a ground as shown in the panel: its object's current name."""
    target = ground.target_object
    return target.name if target is not None else ground.name


#----PICKER POLLS----
def _object_in_scene(scene, obj):
    """Return True when the object exists in the scene by name."""
    return obj.name in scene.objects


def _is_registered_ground(scene, obj):
    """Return True when the object is already a target ground."""
    for ground in scene.scatter_grounds:
        if ground.target_object == obj:
            return True
    return False


def _mesh_only_poll(self, obj):
    """Ground picker poll: mesh, in scene, and not already a ground."""
    if obj.type != 'MESH':
        return False
    if not _object_in_scene(self, obj):
        return False
    return not _is_registered_ground(self, obj)


def _mesh_in_scene_poll(self, obj):
    """Shared picker poll: mesh, in scene, and never a target ground."""
    if obj is None:
        return True
    if obj.type != 'MESH':
        return False
    scene = bpy.context.scene
    if not _object_in_scene(scene, obj):
        return False
    return not _is_registered_ground(scene, obj)


_proximity_object_poll = _mesh_in_scene_poll
_instances_object_poll = _mesh_in_scene_poll


def is_pickable_mesh(obj):
    """Return True when an object passes the shared mesh picker poll."""
    return obj is not None and _mesh_in_scene_poll(None, obj)


#----BRUSH CALLBACKS----
def _brush_type_enum_items(self, context):
    """Return brush enum items with thumbnail icons."""
    global _brush_enum_cache
    items = []
    for identifier, name, description, icon, index in BRUSH_TYPE_ITEMS:
        thumbnail_id = icon_utils.get_menu_icon_id(BRUSH_ICON_NAMES.get(identifier))
        items.append((
            identifier, name, description,
            thumbnail_id if thumbnail_id else icon, index,
        ))
    _brush_enum_cache = items
    return _brush_enum_cache


def _paint_session_active(scene):
    """Return True while a paint session runs on a curve that is in sculpt mode."""
    if not scene.scatter_paint_ui_saved:
        return False
    curve_obj = scene.scatter_paint_curve_obj
    return curve_obj is not None and curve_obj.mode == 'SCULPT_CURVES'


def _on_active_brush_update(self, context):
    """Activate the matching native brush and select all curve points during a session."""
    if not _paint_session_active(self):
        return
    brush_utils.apply_active_brush(self)
    brush_utils.activate_scatter_tool(self.scatter_active_brush)
    brush_utils.select_all_curve_points(context)
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


#----EFFECTOR CALLBACKS----
def _effector_modifier(item):
    """Return the modifier mirrored by an effector item."""
    if item.curve_obj is None or not item.modifier_name:
        return None
    return item.curve_obj.modifiers.get(item.modifier_name)


def _on_effector_name_update(self, context):
    """Push the effector rename onto its modifier and reflect suffixes."""
    modifier = _effector_modifier(self)
    if modifier is None or modifier.name == self.name:
        return
    modifier.name = self.name
    self.modifier_name = modifier.name
    if modifier.name != self.name:
        self.name = modifier.name


def _on_vertex_group_name_update(self, context):
    """Mirror the vertex group name onto the effector Attribute socket."""
    modifier = _effector_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(modifier, "Attribute", self.vertex_group_name)


def _on_proximity_object_update(self, context):
    """Mirror the proximity object picker onto the modifier."""
    modifier = _effector_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(modifier, "Object", self.proximity_object)


def _on_proximity_collection_update(self, context):
    """Mirror the proximity collection picker onto the modifier."""
    modifier = _effector_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(modifier, "Collection", self.proximity_collection)


#----SYSTEM AUTO NAME----
def _is_auto_system_name(name):
    """Return True for names the addon generated, which may be replaced automatically."""
    return bool(_AUTO_SYSTEM_NAME_RE.match(name))


def _active_instance_source(system):
    if system.system_type == 'MANUAL':
        mode = system.manual_instances_mode
        return system.manual_instances_collection if mode == 1 else system.manual_instances_object
    mode = system.instances_mode
    return system.instances_collection if mode == 1 else system.instances_object


def _source_materials(source):
    """Materials of an instance object or of every object in an instance collection, once each."""
    objects = source.all_objects if isinstance(source, bpy.types.Collection) else (source,)
    materials = []
    for obj in objects:
        for slot in obj.material_slots:
            if slot.material is not None and slot.material not in materials:
                materials.append(slot.material)
    return materials


def sync_system_materials(system):
    """Give the scatter curve the materials of its instances, so they can be edited from it."""
    curve_obj = system.curve_obj
    source = _active_instance_source(system)
    if curve_obj is None or curve_obj.data is None or source is None:
        return
    materials = _source_materials(source)
    slots = curve_obj.data.materials
    if list(slots) == materials:
        return
    slots.clear()
    for material in materials:
        slots.append(material)


def sync_system_from_instances(system):
    """Follow a new instance source: curve materials and the automatic system name."""
    sync_system_materials(system)
    sync_system_auto_name(system)


def sync_system_auto_name(system):
    """Rename an auto-named system after its active instance source, plus the suffix."""
    source = _active_instance_source(system)
    if source is None or not _is_auto_system_name(system.name):
        return
    new_name = source.name + SYSTEM_AUTO_NAME_SUFFIX
    if _NAME_NUMBER_SUFFIX_RE.sub("", system.name) != new_name:
        system.name = new_name


def _on_active_effector_index_update(self, context):
    """A plain pick of the active effector selects only that effector, like the Outliner."""
    for index, effector in enumerate(self.effectors):
        effector.selected = index == self.active_effector_index


def _on_active_path_index_update(self, context):
    """Redraw the viewports so the path picked in the list is highlighted."""
    for area in context.screen.areas if context.screen is not None else ():
        if area.type == 'VIEW_3D':
            area.tag_redraw()


#----SYSTEM CALLBACKS----
def _on_instances_object_update(self, context):
    """Mirror the procedural object picker onto the instances modifier."""
    modifier = geonodes_utils.get_instances_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(modifier, "Object", self.instances_object)
    sync_system_from_instances(self)


def _on_instances_collection_update(self, context):
    """Mirror the procedural collection picker onto the instances modifier."""
    modifier = geonodes_utils.get_instances_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(modifier, "Collection", self.instances_collection)
    sync_system_from_instances(self)


def _on_manual_instances_object_update(self, context):
    """Mirror the manual object picker onto the manual instances modifier."""
    modifier = geonodes_utils.get_manual_instances_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(modifier, "Object", self.manual_instances_object)
    sync_system_from_instances(self)


def _on_manual_instances_collection_update(self, context):
    """Mirror the manual collection picker onto the manual instances modifier."""
    modifier = geonodes_utils.get_manual_instances_modifier(self)
    if modifier is not None:
        geonodes_utils.set_modifier_input_value(
            modifier, "Collection", self.manual_instances_collection,
        )
    sync_system_from_instances(self)


def _on_system_name_update(self, context):
    """Push the system rename onto the curve object and reflect suffixes."""
    if self.curve_obj is None:
        return
    if self.curve_obj.name == self.name:
        return
    self.curve_obj.name = self.name
    if self.curve_obj.name != self.name:
        self.name = self.curve_obj.name


def _on_object_renamed():
    """An object was renamed in the Outliner or a name field: follow it in every scene."""
    for scene in bpy.data.scenes:
        _sync_object_names(scene)
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _subscribe_object_renames():
    """Watch object renames; Blender drops the subscription when a file is opened."""
    bpy.msgbus.clear_by_owner(_RENAME_OWNER)
    bpy.msgbus.subscribe_rna(
        key=(bpy.types.Object, "name"), owner=_RENAME_OWNER, args=(), notify=_on_object_renamed,
    )


@persistent
def _resubscribe_after_load(_dummy):
    """Watch object renames again in the opened file."""
    _subscribe_object_renames()


@persistent
def _relink_node_groups_after_load(_dummy=None):
    """A file saved by another RAF Scatter install links its node_groups.blend; use this one.
    Path groups hide their inputs again."""
    geonodes_utils.relink_node_groups_library()
    for scene in bpy.data.scenes:
        for ground in scene.scatter_grounds:
            for system in ground.scatter_systems:
                geonodes_utils.split_legacy_procedural(system)
                geonodes_utils.heal_path_modifier(system, geonodes_utils.get_path_modifier(system))


def _sync_object_names(scene):
    """Give grounds and systems the names of their objects after an outside rename."""
    for ground in scene.scatter_grounds:
        target = ground.target_object
        if target is not None and target.name != ground.name:
            ground.name = target.name
        for system in ground.scatter_systems:
            if system.curve_obj is not None and system.curve_obj.name != system.name:
                system.name = system.curve_obj.name


@persistent
def _sync_curve_renames(scene, depsgraph):
    """Sync outside ground and curve renames and heal modifier socket keys."""
    _sync_object_names(scene)
    tool_running = pen_utils.get_running_tool() is not None
    for ground in scene.scatter_grounds:
        for system in ground.scatter_systems:
            geonodes_utils.resync_effector_modifier_links(system)
            geonodes_utils.ensure_system_modifier_defaults(system)
            if system.system_type == 'PATH' and not tool_running:
                path_utils.sync_path_items(system)
            if system.system_type == 'PATH':
                mirror_utils.sync_system(system)


def _on_path_overlay_update(self, context):
    pen_utils.mark_paths_dirty()
    for area in context.screen.areas if context.screen is not None else ():
        if area.type == 'VIEW_3D':
            area.tag_redraw()


#----GROUND CALLBACKS----
def _on_active_system_index_update(self, context):
    """Select the active system curve and leave sculpt mode when needed."""
    idx = self.active_scatter_system_index
    if not (0 <= idx < len(self.scatter_systems)):
        return
    system = self.scatter_systems[idx]
    if system.curve_obj is None:
        return
    scene = context.scene
    painting = scene.scatter_paint_curve_obj
    if (
        getattr(scene, "scatter_paint_ui_saved", False)
        and painting is not None
        and painting.name != system.curve_obj.name
        and painting.mode == 'SCULPT_CURVES'
    ):
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except RuntimeError:
            pass
        scene.scatter_paint_ui_saved = False
        scene.scatter_paint_curve_obj = None
    for obj in context.selected_objects:
        obj.select_set(False)
    system.curve_obj.select_set(True)
    context.view_layer.objects.active = system.curve_obj


#----PROPERTY GROUPS----
class SCATTER_EffectorItem(PropertyGroup):
    name: StringProperty(name="Mask name", default="Mask", update=_on_effector_name_update)
    effector_type: EnumProperty(name="Type", items=EFFECTOR_TYPE_ITEMS, default='MASK_BY_TEXTURE')
    modifier_name: StringProperty(name="Modifier name", default="")
    curve_obj: PointerProperty(name="Curve object", type=bpy.types.Object)
    selected: BoolProperty(name="Selected", default=False)
    vertex_mode: IntProperty(name="Vertex mask mode", default=0, min=0, max=1)
    vertex_group_name: StringProperty(
        name="Vertex Group", default="", update=_on_vertex_group_name_update,
    )
    proximity_object: PointerProperty(
        name="Object", type=bpy.types.Object,
        poll=_proximity_object_poll, update=_on_proximity_object_update,
    )
    proximity_collection: PointerProperty(
        name="Collection", type=bpy.types.Collection,
        update=_on_proximity_collection_update,
    )


def _on_path_mirror_update(self, context):
    """Update the owning path system after a mirror setting changes."""
    scene = self.id_data
    for ground in getattr(scene, "scatter_grounds", ()):
        for system in ground.scatter_systems:
            if system.as_pointer() == self.as_pointer() or any(path.as_pointer() == self.as_pointer() for path in system.paths):
                mirror_utils.sync_system(system)
                pen_utils.mark_paths_dirty()
    _on_path_overlay_update(self, context)


class SCATTER_PathItem(PropertyGroup):
    name: StringProperty(name="Path name", default="Path")
    hidden: BoolProperty(name="Hidden", default=False)
    data: StringProperty(name="Path data", default="", options={'HIDDEN'})
    mirror_axes: IntProperty(name="Mirror Axes", default=0, min=0, max=7, update=_on_path_mirror_update)
    mirror_enabled: BoolProperty(name="Mirror", default=False, update=_on_path_mirror_update)
    mirror_axis: EnumProperty(name="Mirror Axis", items=(
        ('X', "X", "Reflect across the local ground X plane"),
        ('Y', "Y", "Reflect across the local ground Y plane"),
        ('Z', "Z", "Reflect across the local ground Z plane"),
    ), default='X', update=_on_path_mirror_update)
    mirror_offset: FloatProperty(name="Mirror Offset", default=0.0, subtype='DISTANCE',
                                 update=_on_path_mirror_update)


class SCATTER_SystemItem(PropertyGroup):
    mirror_axes: IntProperty(name="Mirror Axes", default=0, min=0, max=7, update=_on_path_mirror_update)
    mirror_enabled: BoolProperty(name="Mirror", default=False, update=_on_path_mirror_update)
    mirror_axis: EnumProperty(name="Mirror Axis", items=(
        ('X', "X", "Local ground X plane"), ('Y', "Y", "Local ground Y plane"),
        ('Z', "Z", "Local ground Z plane"),
    ), default='X', update=_on_path_mirror_update)
    mirror_offset: FloatProperty(name="Offset", default=0.0, subtype='DISTANCE', update=_on_path_mirror_update)

    name: StringProperty(name="System name", default="ScatterSystem", update=_on_system_name_update)
    system_type: EnumProperty(
        name="Type",
        items=[
            ('MANUAL', "Paint", "Points painted by hand via curve sculpting"),
            ('PROCEDURAL', "Procedural", "Points generated automatically (distribute on faces)"),
            ('PATH', "Path", "Points scattered along curves drawn on the ground"),
        ],
        default='MANUAL',
    )
    target_ground: PointerProperty(name="Target ground", type=bpy.types.Object)
    curve_obj: PointerProperty(name="Curve object", type=bpy.types.Object)
    instances_object: PointerProperty(
        name="Object", type=bpy.types.Object,
        poll=_instances_object_poll, update=_on_instances_object_update,
    )
    instances_collection: PointerProperty(
        name="Collection", type=bpy.types.Collection,
        update=_on_instances_collection_update,
    )
    instances_mode: IntProperty(name="Instances mode", default=0, min=0, max=1)
    manual_instances_object: PointerProperty(
        name="Object", type=bpy.types.Object,
        poll=_instances_object_poll, update=_on_manual_instances_object_update,
    )
    manual_instances_collection: PointerProperty(
        name="Collection", type=bpy.types.Collection,
        update=_on_manual_instances_collection_update,
    )
    manual_instances_mode: IntProperty(name="Instances mode", default=0, min=0, max=1)
    path_saved_values: StringProperty(options={'HIDDEN'})
    wind_saved_rotation: FloatVectorProperty(name="Random Rotation before wind", size=3)
    wind_saved_path_rotation: StringProperty(default="{}")
    effectors: CollectionProperty(type=SCATTER_EffectorItem)
    active_effector_index: IntProperty(default=0, update=_on_active_effector_index_update)
    paths: CollectionProperty(type=SCATTER_PathItem)
    active_path_index: IntProperty(default=0, update=_on_active_path_index_update)


class SCATTER_GroundItem(PropertyGroup):
    """One target ground with its own independent scatter system stack."""
    name: StringProperty(name="Ground name", default="Ground")
    target_object: PointerProperty(name="Target object", type=bpy.types.Object)
    scatter_systems: CollectionProperty(type=SCATTER_SystemItem)
    active_scatter_system_index: IntProperty(default=0, update=_on_active_system_index_update)


#----REGISTRATION----
classes = (
    SCATTER_EffectorItem,
    SCATTER_PathItem,
    SCATTER_SystemItem,
    SCATTER_GroundItem,
)


def register():
    """Register property classes and scene properties."""
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.scatter_grounds = CollectionProperty(type=SCATTER_GroundItem)
    bpy.types.Scene.active_ground_index = IntProperty(default=0)
    bpy.types.Scene.scatter_ground_picker_temp = PointerProperty(
        name="Target Ground", type=bpy.types.Object, poll=_mesh_only_poll,
    )
    bpy.types.Scene.scatter_effector_search = StringProperty(name="Search", default="")
    bpy.types.Scene.scatter_active_brush = EnumProperty(
        name="Brush", items=_brush_type_enum_items, update=_on_active_brush_update,
    )
    bpy.types.Scene.scatter_effector_clipboard = StringProperty(
        name="Mask clipboard", default="", options={'HIDDEN'},
    )
    bpy.types.Scene.scatter_wind_clipboard = StringProperty(
        name="Wind clipboard", default="", options={'HIDDEN'},
    )
    bpy.types.Scene.scatter_paint_ui_saved = BoolProperty(default=False)
    bpy.types.Scene.scatter_paint_curve_obj = PointerProperty(
        name="Painting curve object", type=bpy.types.Object,
    )
    bpy.types.Scene.scatter_path_overlay = BoolProperty(
        name="Path Overlay", default=True, update=_on_path_overlay_update,
        description="Draw the paths of the selected path system in the viewport",
    )
    bpy.types.Scene.scatter_path_backface = BoolProperty(
        name="Show Behind Surface", default=False, update=_on_path_overlay_update,
        description="Also draw the parts of the paths hidden behind the ground",
    )
    bpy.app.handlers.depsgraph_update_post.append(_sync_curve_renames)
    bpy.app.timers.register(_relink_node_groups_after_load, first_interval=0.0)
    bpy.app.handlers.load_post.append(_relink_node_groups_after_load)
    bpy.app.handlers.load_post.append(_resubscribe_after_load)
    _subscribe_object_renames()


def unregister():
    """Unregister property classes and remove scene properties."""
    bpy.msgbus.clear_by_owner(_RENAME_OWNER)
    if _resubscribe_after_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_resubscribe_after_load)
    if bpy.app.timers.is_registered(_relink_node_groups_after_load):
        bpy.app.timers.unregister(_relink_node_groups_after_load)
    if _relink_node_groups_after_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_relink_node_groups_after_load)
    if _sync_curve_renames in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_sync_curve_renames)
    del bpy.types.Scene.scatter_path_backface
    del bpy.types.Scene.scatter_path_overlay
    del bpy.types.Scene.scatter_paint_curve_obj
    del bpy.types.Scene.scatter_paint_ui_saved
    del bpy.types.Scene.scatter_wind_clipboard
    del bpy.types.Scene.scatter_effector_clipboard
    del bpy.types.Scene.scatter_active_brush
    del bpy.types.Scene.scatter_effector_search
    del bpy.types.Scene.scatter_ground_picker_temp
    del bpy.types.Scene.active_ground_index
    del bpy.types.Scene.scatter_grounds
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
"""Main N-panel for RAF Scatter."""
from bpy.types import Panel

from .. import bl_info
from ..properties import ground_label
from ..utils import bake as bake_utils
from ..utils import geonodes as geonodes_utils
from ..utils import icons as icon_utils
from ..utils import pen as pen_utils

_ROTATED_STITCHES = {"Cross", "Double", "Feather"}
_OFFSET_STITCHES = {"Double", "Feather"}
_PATH_TOOL_LABELS = {'PEN': "Pen", 'DRAW': "Draw", 'TWEAK': "Tweak"}


#----SOCKET ROWS----
def _draw_even_choices(layout, modifier, socket, choices):
    """Draw a horizontal strip of icon buttons for an Even menu input."""
    selected = geonodes_utils.get_menu_socket_label(modifier, socket)
    row = layout.row(align=True)
    row.scale_y = 1.3
    for value, label, icon in choices:
        op = row.operator(
            "scatter.set_path_element_option", text=label,
            icon_value=icon_utils.get_menu_icon_id(icon) or 0, depress=selected == value,
        )
        op.socket = socket
        op.value = value


def _draw_socket_row(col, modifier, socket_name, prop_ref, text=None):
    """Draw a socket field; seed sockets get an icon-only random seed button."""
    label = socket_name if text is None else text
    if not geonodes_utils.is_seed_socket(socket_name):
        col.prop(*prop_ref, text=label)
        return
    row = col.row(align=True)
    row.prop(*prop_ref, text=label)
    seed_icon = icon_utils.get_menu_icon_id("seed")
    if seed_icon:
        op = row.operator("scatter.randomize_seed", text="", icon_value=seed_icon)
    else:
        op = row.operator("scatter.randomize_seed", text="", icon='FILE_REFRESH')
    op.modifier_name = modifier.name
    op.socket_name = socket_name


#----MAIN PANEL----
class SCATTER_PT_main(Panel):
    bl_idname = "SCATTER_PT_main"
    bl_label = "RAF Scatter"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RAF Scatter"

    def draw_header(self, context):
        logo_icon = icon_utils.get_menu_icon_id("raf_scatter_logo")
        if logo_icon is not None:
            self.layout.label(icon_value=logo_icon)

    def draw_header_preset(self, context):
        self.layout.label(text="v." + ".".join(str(part) for part in bl_info["version"]))
        self.layout.operator(
            "scatter.make_node_groups_local", text="", icon='LIBRARY_DATA_DIRECT', emboss=False,
        )

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        header, panel = layout.panel("SCATTER_ground_panel", default_closed=False)
        header.label(text="Target Ground", icon='OUTLINER_OB_MESH')
        if panel:
            self.draw_ground_section(panel, scene)
        if len(scene.scatter_grounds) == 0:
            return
        idx = scene.active_ground_index
        if not (0 <= idx < len(scene.scatter_grounds)):
            return
        ground = scene.scatter_grounds[idx]
        layout.separator(factor=0.4)
        header, panel = layout.panel("SCATTER_systems_panel", default_closed=False)
        header.label(text="Scatter System", icon='OUTLINER_OB_CURVES')
        if panel:
            self.draw_systems_section(panel, context, ground)
        sys_idx = ground.active_scatter_system_index
        if not (0 <= sys_idx < len(ground.scatter_systems)):
            return
        system = ground.scatter_systems[sys_idx]
        layout.separator(factor=0.4)
        if system.system_type == 'PATH':
            header, panel = layout.panel("SCATTER_path_panel", default_closed=False)
            header.label(text="Path Mode", icon='CURVE_BEZCURVE')
            if panel:
                self.draw_path_controls(panel, context, system)
            if geonodes_utils.get_path_mode(geonodes_utils.get_path_modifier(system)) == 'RANDOM':
                layout.separator(factor=0.4)
                header, panel = layout.panel("SCATTER_animation_panel", default_closed=True)
                header.label(text="Animation", icon='FORCE_TURBULENCE')
                if panel:
                    self.draw_animation(panel, system)
            return
        if system.system_type == 'MANUAL':
            header, panel = layout.panel("SCATTER_manual_panel", default_closed=False)
            header.label(text="Paint Mode", icon='BRUSHES_ALL')
            if panel:
                self.draw_manual_controls(panel, scene, system)
        else:
            header, panel = layout.panel("SCATTER_procedural_panel", default_closed=False)
            header.label(text="Procedural Mode", icon='GEOMETRY_NODES')
            if panel:
                self.draw_procedural_controls(panel, system)
        layout.separator(factor=0.4)
        header, panel = layout.panel("SCATTER_effectors_panel", default_closed=True)
        header.label(text=f"Masks ({len(system.effectors)})", icon='MODIFIER_DATA')
        if panel:
            self.draw_effectors(panel, context, system)
        layout.separator(factor=0.4)
        wind_on = geonodes_utils.get_wind_modifier(system) is not None
        header, panel = layout.panel("SCATTER_animation_panel", default_closed=True)
        header.label(text="Animation (Wind)" if wind_on else "Animation", icon='FORCE_TURBULENCE')
        if panel:
            self.draw_animation(panel, system)

    def draw_ground_section(self, layout, scene):
        if len(scene.scatter_grounds) == 0:
            row = layout.row()
            row.scale_y = 1.4
            row.operator("scatter.add_ground_popup", text="Add Ground", icon='ADD')
            row2 = layout.row()
            row2.scale_y = 1.2
            row2.operator(
                "scatter.add_ground_from_selected", text="Add Selected as Ground", icon='IMPORT',
            )
            return
        grounds = scene.scatter_grounds
        idx = scene.active_ground_index
        active_name = ground_label(grounds[idx]) if 0 <= idx < len(grounds) else ""
        row = layout.row(align=True)
        row.menu("SCATTER_MT_grounds", text=active_name, icon='OUTLINER_OB_MESH')
        row.operator("scatter.select_ground", text="", icon='RESTRICT_SELECT_OFF')
        row.operator("scatter.add_ground_popup", text="", icon='ADD')
        row.operator("scatter.delete_ground", text="", icon='TRASH')
        row2 = layout.row()
        row2.scale_y = 1.2
        row2.operator(
            "scatter.add_ground_from_selected", text="Add Selected as Ground", icon='IMPORT',
        )

    def draw_systems_section(self, layout, context, ground):
        box = layout.box()
        wm = context.window_manager
        if wm.scatter_biome_load_name:
            percent = round(wm.scatter_biome_load_progress * 100)
            bar = box.row()
            bar.scale_y = 1.4
            bar.progress(
                factor=wm.scatter_biome_load_progress, type='BAR',
                text=f"Loading {wm.scatter_biome_load_name}… {percent}%",
            )
        row = box.row()
        row.template_list(
            "SCATTER_UL_systems", "", ground, "scatter_systems",
            ground, "active_scatter_system_index", rows=5,
        )
        side = row.column(align=True)
        add_op = side.operator("wm.call_menu", icon='ADD', text="")
        add_op.name = "SCATTER_MT_add_system_type"
        side.operator("scatter.remove_system", icon='REMOVE', text="")
        side.operator("scatter.duplicate_system", icon='DUPLICATE', text="")
        side.separator(factor=1.0)
        side.operator(
            "scatter.open_biome_browser", icon_value=icon_utils.get_biome_logo_value(), text="",
        )
        side.operator("scatter.open_biome_preferences", icon='PREFERENCES', text="")

    def draw_manual_controls(self, layout, scene, system):
        curve_obj = system.curve_obj
        is_active = (
            scene.scatter_paint_ui_saved
            and curve_obj is not None
            and scene.scatter_paint_curve_obj == curve_obj
            and curve_obj.mode == 'SCULPT_CURVES'
        )
        label = "Stop Painting" if is_active else "Start Painting"
        icon = 'X' if is_active else 'BRUSHES_ALL'
        row = layout.row()
        row.scale_y = 1.8
        row.alert = is_active
        row.operator("scatter.start_manual_paint", text=label, icon=icon, depress=is_active)
        layout.separator(factor=0.5)
        instances_modifier = geonodes_utils.get_manual_instances_modifier(system)
        if instances_modifier is None:
            row = layout.row()
            row.scale_y = 1.4
            row.operator(
                "scatter.toggle_manual_instances", text="Use Instances",
                icon='OUTLINER_OB_GROUP_INSTANCE',
            )
            return
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.operator("scatter.open_library", text="Open Library", icon='COLLECTION_NEW')
        row.operator("scatter.open_preferences", text="", icon='PREFERENCES')
        col2 = layout.column()
        col2.use_property_split = True
        col2.use_property_decorate = False
        instances_value = geonodes_utils.get_modifier_input_value(
            instances_modifier, "Instances", 0,
        )
        source_label = "Object" if instances_value == 0 else "Collection"
        col2.operator_menu_enum(
            "scatter.set_manual_instances_source", "source", text=source_label,
        )
        if instances_value == 0:
            col2.prop(system, "manual_instances_object")
        else:
            col2.prop(system, "manual_instances_collection")
        wind_on = geonodes_utils.get_wind_modifier(system) is not None
        for socket_name in (
            "Seed", "Scale Min", "Scale Max", "Random Rotation", "Translation", "Local Space",
        ):
            prop_ref = geonodes_utils.get_modifier_input_prop(instances_modifier, socket_name)
            if prop_ref is None:
                col2.label(text=f"{socket_name} socket not found")
                continue
            cell = col2.column()
            cell.enabled = not (wind_on and socket_name in geonodes_utils.WIND_LOCKED_SOCKETS)
            _draw_socket_row(cell, instances_modifier, socket_name, prop_ref)
        if len(system.effectors) > 0:
            for socket_name in ("Edge Falloff", "Falloff"):
                prop_ref = geonodes_utils.get_modifier_input_prop(instances_modifier, socket_name)
                if prop_ref is None:
                    col2.label(text=f"{socket_name} socket not found")
                    continue
                col2.prop(*prop_ref, text=socket_name)

    def draw_path_controls(self, layout, context, system):
        running = pen_utils.get_running_tool()
        self._draw_segment_label(layout, "Path Tools")
        row = layout.row()
        row.scale_y = 1.8
        if running is None:
            text = "Edit Path" if system.paths else "Create Path"
            path_icon = icon_utils.get_menu_icon_id("path")
            if path_icon:
                row.operator("scatter.edit_paths", text=text, icon_value=path_icon)
            else:
                row.operator("scatter.edit_paths", text=text, icon='CURVE_BEZCURVE')
        else:
            row.alert = True
            row.operator("scatter.exit_path_tool", text=f"Exit {_PATH_TOOL_LABELS[running]}",
                         icon='X', depress=True)
        layout.separator(factor=0.5)
        modifier = geonodes_utils.get_path_modifier(system)
        mode = geonodes_utils.get_path_mode(modifier)
        label = layout.row()
        label.active = False
        label.label(text="Path Mode")
        row = layout.row(align=True)
        row.scale_y = 1.3
        for mode_id, text in (('EVEN', "Even"), ('RANDOM', "Random (Scatter)")):
            op = row.operator("scatter.set_path_mode", text=text, depress=mode == mode_id)
            op.mode = mode_id
        row.operator("scatter.reset_path_settings", text="", icon_value=icon_utils.get_menu_icon_id("reset") or 0)
        if modifier is None:
            layout.label(text="Path modifier not found", icon='ERROR')
            return
        if mode == 'EVEN':
            self._draw_path_even(layout, modifier)
        else:
            self._draw_path_random(layout, modifier)

    @staticmethod
    def _draw_segment_label(layout, text):
        row = layout.row()
        row.active = False
        row.label(text=text)

    @staticmethod
    def _draw_path_sockets(layout, modifier, sockets, split=False):
        col = layout.column(align=True)
        col.use_property_split = split
        col.use_property_decorate = False
        for socket_name, text in sockets:
            prop_ref = geonodes_utils.get_modifier_input_prop(modifier, socket_name)
            if prop_ref is None:
                col.label(text=f"{socket_name} socket not found")
            else:
                _draw_socket_row(col, modifier, socket_name, prop_ref, text)

    def _draw_path_even(self, layout, modifier):
        element = geonodes_utils.get_menu_socket_label(modifier, "Element") or "Stitch"
        self._draw_path_sockets(layout, modifier, (("Element", None),), split=True)
        if element == 'Stitch':
            self._draw_segment_label(layout, "Type")
            _draw_even_choices(layout, modifier, "Stitching Type", tuple(
                (name, name, "stitch_" + name.lower())
                for name in ("Straight", "Cross", "Double", "Feather")
            ))
        elif element == 'Bolt':
            self._draw_segment_label(layout, "Type")
            _draw_even_choices(layout, modifier, "Bolt Type", (
                ("Hex", "Hex", "bolt_hex"),
                ("Round", "Round", "bolt_round"),
            ))
        else:
            self._draw_path_sockets(layout, modifier, (("Object", "Geometry"),), split=True)
        self._draw_segment_label(layout, "Spacing")
        self._draw_path_sockets(layout, modifier, (("Spacing", None),))
        if element == 'Stitch':
            stitch = geonodes_utils.get_menu_socket_label(modifier, "Stitching Type")
            shape = [("Length", None), ("Radius", None)]
            if stitch in _ROTATED_STITCHES:
                shape.append(("Rotate", None))
            if stitch in _OFFSET_STITCHES:
                shape.append(("Distance", None))
            shape.append(("Resolution", None))
        elif element == 'Bolt':
            bolt = geonodes_utils.get_menu_socket_label(modifier, "Bolt Type")
            shape = [("Scale", None)]
            if bolt == 'Round':
                shape += [("Subdive", "Subdivision"), ("Height", None)]
            else:
                shape.append(("Vertices", None))
        else:
            shape = [("Scale Geometry", "Scale")]
            if geonodes_utils.find_input_socket(modifier.node_group, "Rotate Geometry"):
                shape.append(("Rotate Geometry", "Rotate"))
        self._draw_segment_label(layout, "Shape")
        self._draw_path_sockets(layout, modifier, shape)
        if element == 'Bolt':
            rings = bool(geonodes_utils.get_modifier_input_value(modifier, "Use Ring", False))
            row = layout.row()
            row.scale_y = 1.3
            row.operator("scatter.toggle_path_rings", text="Use Rings", depress=rings)
            if rings:
                self._draw_path_sockets(layout, modifier, (("Scale Ring", None),))
        self._draw_segment_label(layout, "Material")
        self._draw_path_sockets(layout, modifier, (("Material", ""),))
        if element == 'Stitch':
            layout.operator("scatter.add_stitch_uv", text="Add UV Attribute", icon='ADD')

    def _draw_path_random(self, layout, modifier):
        self._draw_segment_label(layout, "Distribution")
        self._draw_path_sockets(layout, modifier, (("Spacing", None), ("Radius", None)))
        use_instances = bool(geonodes_utils.get_modifier_input_value(
            modifier, geonodes_utils.USE_INSTANCES_SOCKET, False,
        ))
        layout.separator(factor=0.5)
        row = layout.row(align=True)
        row.scale_y = 1.4
        if use_instances:
            row.operator("scatter.open_library", text="Open Library", icon='COLLECTION_NEW')
            row.operator("scatter.open_preferences", text="", icon='PREFERENCES')
            source = geonodes_utils.get_menu_socket_label(modifier, "Menu") or "Object"
            self._draw_path_sockets(
                layout, modifier, (("Menu", "Source"), (source, None)), split=True,
            )
        else:
            row.operator(
                "scatter.toggle_path_instances", text="Use Instances",
                icon='OUTLINER_OB_GROUP_INSTANCE',
            )
        self._draw_segment_label(layout, "Scale")
        self._draw_path_sockets(layout, modifier, (("Scale Min", "Min"), ("Scale Max", "Max")))
        self._draw_segment_label(layout, "Rotate")
        rotation = layout.column()
        rotation.enabled = geonodes_utils.find_modifier_by_node_group(
            modifier.id_data, geonodes_utils.WIND_NODE_GROUP_NAME) is None
        self._draw_path_sockets(rotation, modifier, (("Rotate Max", "Max"),))
        self._draw_segment_label(layout, "Randomize")
        self._draw_path_sockets(layout, modifier, ((geonodes_utils.PATH_SEED_SOCKET, "Seed"),))

    def draw_procedural_controls(self, layout, system):
        modifier = geonodes_utils.get_procedural_modifier(system)
        if modifier is None:
            layout.label(text="Procedural modifier not found")
            return
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        for socket_name in ("Density", "Distance Min", "Seed"):
            prop_ref = geonodes_utils.get_modifier_input_prop(modifier, socket_name)
            if prop_ref is None:
                col.label(text=f"{socket_name} socket not found")
            else:
                _draw_socket_row(col, modifier, socket_name, prop_ref)
        layout.separator(factor=0.5)
        instances_modifier = geonodes_utils.get_instances_modifier(system)
        if instances_modifier is None:
            row = layout.row()
            row.scale_y = 1.4
            row.operator(
                "scatter.toggle_procedural_instances", text="Use Instances",
                icon='OUTLINER_OB_GROUP_INSTANCE',
            )
            return
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.operator("scatter.open_library", text="Open Library", icon='COLLECTION_NEW')
        row.operator("scatter.open_preferences", text="", icon='PREFERENCES')
        col2 = layout.column()
        col2.use_property_split = True
        col2.use_property_decorate = False
        instances_value = geonodes_utils.get_modifier_input_value(
            instances_modifier, "Instances", 0,
        )
        source_label = "Object" if instances_value == 0 else "Collection"
        col2.operator_menu_enum(
            "scatter.set_instances_source", "source", text=source_label,
        )
        if instances_value == 0:
            col2.prop(system, "instances_object")
        else:
            col2.prop(system, "instances_collection")
        wind_on = geonodes_utils.get_wind_modifier(system) is not None
        for socket_name in (
            "Align Surface", "Scale Min", "Scale Max", "Random Rotation", "Translation",
            "Local Space",
        ):
            prop_ref = geonodes_utils.get_modifier_input_prop(instances_modifier, socket_name)
            if prop_ref is None:
                col2.label(text=f"{socket_name} socket not found")
                continue
            cell = col2.column()
            cell.enabled = not (wind_on and socket_name in geonodes_utils.WIND_LOCKED_SOCKETS)
            cell.prop(*prop_ref, text=socket_name)
        if len(system.effectors) > 0:
            for socket_name in ("Edge Falloff", "Falloff"):
                prop_ref = geonodes_utils.get_modifier_input_prop(instances_modifier, socket_name)
                if prop_ref is None:
                    col2.label(text=f"{socket_name} socket not found")
                    continue
                col2.prop(*prop_ref, text=socket_name)

    def draw_animation(self, layout, system):
        """Animated instances: one toggle per animation type, its values below when on."""
        wind = geonodes_utils.get_wind_modifier(system)
        has_instances = geonodes_utils.get_system_instances_modifier(system) is not None
        row = layout.row(align=True)
        row.scale_y = 1.4
        row.enabled = has_instances
        row.operator(
            "scatter.toggle_wind", text="Wind", icon='FORCE_WIND', depress=wind is not None,
        )
        row.operator("scatter.reset_wind", text="", icon_value=icon_utils.get_menu_icon_id("reset") or 0)
        row.operator("scatter.copy_wind", text="", icon='COPYDOWN')
        row.operator("scatter.paste_wind", text="", icon='PASTEDOWN')
        if not has_instances:
            hint = layout.row()
            hint.active = False
            hint.label(text="Turn on Use Instances first", icon='INFO')
            return
        if wind is None:
            return
        col = layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        self._draw_socket_set(col, wind, geonodes_utils.WIND_SOCKETS)
        hint = layout.column(align=True)
        hint.active = False
        hint.label(text="Random Rotation is off while wind is on.", icon='INFO')

    def draw_effectors(self, layout, context, system):
        box = layout.box()
        row = box.row()
        row.template_list(
            "SCATTER_UL_effectors", "", system, "effectors",
            system, "active_effector_index", rows=5,
        )
        side = row.column(align=True)
        add_op = side.operator("wm.call_menu", icon='ADD', text="")
        add_op.name = "SCATTER_MT_add_effector"
        side.operator("scatter.remove_effector", icon='REMOVE', text="")
        side.operator("scatter.duplicate_effector", icon='DUPLICATE', text="")
        side.separator()
        side.operator("scatter.copy_effectors", icon='COPYDOWN', text="")
        side.operator("scatter.paste_effectors", icon='PASTEDOWN', text="")
        idx = system.active_effector_index
        if not (0 <= idx < len(system.effectors)):
            return
        effector = system.effectors[idx]
        modifier = geonodes_utils.get_effector_modifier(system, effector)
        if modifier is None or modifier.node_group is None:
            box.label(text="No controls", icon='INFO')
            return
        detail = box.column()
        detail.separator(factor=0.3)
        col = detail.column()
        col.use_property_split = True
        col.use_property_decorate = False
        if effector.effector_type == 'MASK_BY_TEXTURE':
            self._draw_texture_controls(col, modifier)
        elif effector.effector_type == 'MASK_BY_POSITION':
            self._draw_grouped_mask_controls(
                col, modifier, "Position",
                geonodes_utils.POSITION_BASE_SOCKETS,
                geonodes_utils.POSITION_EDGE_BLEND_SOCKETS,
            )
        elif effector.effector_type == 'MASK_BY_NORMAL':
            self._draw_grouped_mask_controls(
                col, modifier, "Slope",
                geonodes_utils.SLOPE_BASE_SOCKETS,
                geonodes_utils.SLOPE_EDGE_BLEND_SOCKETS,
            )
        elif effector.effector_type == 'GEOMETRY_PROXIMITY':
            self._draw_proximity_controls(col, system, effector, modifier)
        elif effector.effector_type == 'MASK_BY_ATTRIBUTE':
            self._draw_vertex_controls(col, system, effector, modifier)
        elif effector.effector_type == 'MASK_BY_AO':
            self._draw_ao_controls(col, context, system, modifier)

    def _draw_texture_controls(self, col, modifier):
        label = geonodes_utils.get_menu_socket_label(modifier, "Texture")
        visible_sockets = geonodes_utils.TEXTURE_SOCKETS_BY_OPTION.get(label)
        if visible_sockets is not None:
            col.operator_menu_enum("scatter.set_texture_option", "option", text=label)
            for socket in modifier.node_group.interface.items_tree:
                if socket.item_type != 'SOCKET' or socket.in_out != 'INPUT':
                    continue
                if socket.name in geonodes_utils.TEXTURE_INTERNAL_SOCKETS:
                    continue
                if socket.name not in visible_sockets:
                    continue
                prop_ref = geonodes_utils.get_modifier_input_prop(modifier, socket.name)
                if prop_ref is None:
                    continue
                if socket.name == "Image":
                    img_row = col.row(align=True)
                    img_row.prop(*prop_ref, text="Image")
                    img_row.operator("scatter.open_mask_image", text="", icon='FILE_FOLDER')
                else:
                    _draw_socket_row(col, modifier, socket.name, prop_ref)

    def _draw_proximity_controls(self, col, system, effector, modifier):
        """Draw proximity source pickers and the shared mask controls."""
        label_row = col.row()
        label_row.active = False
        label_row.label(text="Proximity")
        target_value = geonodes_utils.get_modifier_input_value(modifier, "Target", 0)
        source_label = "Object" if target_value == 0 else "Collection"
        col.operator_menu_enum("scatter.set_proximity_target", "source", text=source_label)
        if target_value == 0:
            col.prop(effector, "proximity_object")
        else:
            col.prop(effector, "proximity_collection")
        self._draw_socket_set(col, modifier, geonodes_utils.PROXIMITY_BASE_SOCKETS)
        col.separator(factor=0.3)
        edge_blend_value = geonodes_utils.get_modifier_input_value(modifier, "Edge Blend", False)
        edge_blend_on = bool(edge_blend_value)
        col.operator(
            "scatter.toggle_edge_blend", text="Edge Blend",
            icon='MOD_NOISE', depress=edge_blend_on,
        )
        if edge_blend_on:
            mode_prop_ref = geonodes_utils.get_modifier_input_prop(modifier, "Mode")
            if mode_prop_ref is None:
                col.label(text="Mode socket not found")
            else:
                col.prop(*mode_prop_ref, text="Mode")
            self._draw_socket_set(col, modifier, geonodes_utils.PROXIMITY_EDGE_BLEND_SOCKETS)

    def _draw_vertex_controls(self, col, system, effector, modifier):
        """Draw vertex mask controls with a mode-based source block."""
        label_row = col.row()
        label_row.active = False
        label_row.label(text="Vertex Group")
        ground = system.target_ground
        mode_value = effector.vertex_mode
        mode_label = "Paint New" if mode_value == 0 else "Existing Group"
        col.operator_menu_enum("scatter.set_vertex_mode", "source", text=mode_label)
        if mode_value == 0:
            paint_row = col.row()
            paint_row.scale_y = 1.4
            painting = ground is not None and ground.mode == 'WEIGHT_PAINT'
            paint_row.alert = painting
            paint_row.operator(
                "scatter.start_vertex_paint",
                text="Stop Paint" if painting else "Start Paint",
                icon='X' if painting else 'BRUSH_DATA',
                depress=painting,
            )
        else:
            if ground is not None:
                col.prop_search(effector, "vertex_group_name", ground, "vertex_groups", text="")
            else:
                col.prop(effector, "vertex_group_name", text="")
        self._draw_socket_set(col, modifier, geonodes_utils.VERTEX_BASE_SOCKETS)
        col.separator(factor=0.3)
        edge_blend_value = geonodes_utils.get_modifier_input_value(modifier, "Edge Blend", False)
        edge_blend_on = bool(edge_blend_value)
        col.operator(
            "scatter.toggle_edge_blend", text="Edge Blend",
            icon='MOD_NOISE', depress=edge_blend_on,
        )
        if edge_blend_on:
            mode_prop_ref = geonodes_utils.get_modifier_input_prop(modifier, "Mode")
            if mode_prop_ref is None:
                col.label(text="Mode socket not found")
            else:
                col.prop(*mode_prop_ref, text="Mode")
            self._draw_socket_set(col, modifier, geonodes_utils.VERTEX_EDGE_BLEND_SOCKETS)

    def _draw_ao_controls(self, col, context, system, modifier):
        """Draw the Bake AO step, then the AO sliders once the ground carries the bake."""
        label_row = col.row()
        label_row.active = False
        label_row.label(text="Ambient Occlusion")
        ground = system.target_ground
        wm = context.window_manager
        baking = ground is not None and wm.scatter_ao_bake_ground == ground.name
        if not bake_utils.has_baked_ao(ground):
            hint = col.column(align=True)
            hint.active = False
            hint.label(text="This mask needs ambient occlusion", icon='INFO')
            hint.label(text="baked on the Target Ground.", icon='BLANK1')
            bake_row = col.row()
            bake_row.scale_y = 1.4
            if baking:
                self._draw_bake_progress(bake_row, wm)
            else:
                bake_row.operator("scatter.bake_ao", text="Bake AO", icon='RENDER_STILL')
            return
        self._draw_socket_set(col, modifier, geonodes_utils.AO_BASE_SOCKETS)
        col.separator(factor=0.3)
        if baking:
            self._draw_bake_progress(col.row(), wm)
        else:
            col.operator("scatter.bake_ao", text="Re-bake AO", icon='FILE_REFRESH')

    @staticmethod
    def _draw_bake_progress(layout, wm):
        percent = round(wm.scatter_ao_bake_progress * 100)
        layout.progress(
            factor=wm.scatter_ao_bake_progress, type='BAR',
            text=f"Baking AO… {percent}%  (Esc to cancel)",
        )

    def _draw_grouped_mask_controls(self, col, modifier, group_label, base_sockets, edge_sockets):
        """Draw base sockets, an edge blend toggle, and edge sockets."""
        edge_blend_value = geonodes_utils.get_modifier_input_value(modifier, "Edge Blend", False)
        edge_blend_on = bool(edge_blend_value)
        label_row = col.row()
        label_row.active = False
        label_row.label(text=group_label)
        self._draw_socket_set(col, modifier, base_sockets)
        col.separator(factor=0.3)
        col.operator(
            "scatter.toggle_edge_blend", text="Edge Blend",
            icon='MOD_NOISE', depress=edge_blend_on,
        )
        if edge_blend_on:
            mode_prop_ref = geonodes_utils.get_modifier_input_prop(modifier, "Mode")
            if mode_prop_ref is None:
                col.label(text="Mode socket not found")
            else:
                col.prop(*mode_prop_ref, text="Mode")
            self._draw_socket_set(col, modifier, edge_sockets)

    @staticmethod
    def _draw_socket_set(col, modifier, names):
        for socket in modifier.node_group.interface.items_tree:
            if socket.item_type != 'SOCKET' or socket.in_out != 'INPUT':
                continue
            if socket.name not in names:
                continue
            prop_ref = geonodes_utils.get_modifier_input_prop(modifier, socket.name)
            if prop_ref is None:
                continue
            _draw_socket_row(col, modifier, socket.name, prop_ref)


classes = (
    SCATTER_PT_main,
)

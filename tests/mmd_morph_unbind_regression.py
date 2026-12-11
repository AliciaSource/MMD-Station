"""Morph binding follows explicit changes only, and unbinding takes it off again.

Covers: morph states alone (panel open, file load) do not bind on frame changes;
animated states bind on frame changes; an explicit unbind removes output
bridges (links and upstream alpha restored), camera-visibility drivers, the
official bone runtime and Vertex Morph values, and keeps frame changes from
binding again until a slider is touched.
"""

import pathlib
import sys

import bpy
from mathutils import Vector


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

bpy.ops.preferences.addon_enable(module="bl_ext.blender_org.mmd_tools")

import mmd_station
from mmd_station import mmd_morph_editor as editor
from bl_ext.blender_org.mmd_tools.core.model import Model


def make_material(name, shader_type="ShaderNodeBsdfPrincipled"):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    shader = nodes.new(shader_type)
    material.node_tree.links.new(shader.outputs[0], output.inputs["Surface"])
    return material


def make_group_material(name):
    """A custom render material: a shader group that ignores the PMX alpha."""
    shader_group = bpy.data.node_groups.new(name + "Shader", "ShaderNodeTree")
    shader_group.interface.new_socket(
        name="Surface", in_out="OUTPUT", socket_type="NodeSocketShader"
    )
    group_output = shader_group.nodes.new("NodeGroupOutput")
    emission = shader_group.nodes.new("ShaderNodeEmission")
    shader_group.links.new(emission.outputs[0], group_output.inputs["Surface"])
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    shader = nodes.new("ShaderNodeGroup")
    shader.node_tree = shader_group
    material.node_tree.links.new(shader.outputs[0], output.inputs["Surface"])
    return material


def make_mesh(name, armature, materials, x_offset):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(
        ((x_offset, 0.0, 0.0), (x_offset + 1.0, 0.0, 0.0), (x_offset, 1.0, 0.0)),
        (),
        ((0, 1, 2),),
    )
    for material in materials:
        mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.parent = armature
    modifier = obj.modifiers.new(name="mmd_armature", type="ARMATURE")
    modifier.object = armature
    obj.shape_key_add(name="Basis")
    obj.shape_key_add(name="Smile")
    return obj


def bridges(material):
    return editor._existing_output_bridges(material)


def surface_source(material):
    output = next(
        node for node in material.node_tree.nodes
        if node.bl_idname == "ShaderNodeOutputMaterial"
    )
    return output.inputs["Surface"].links[0].from_node


def camera_visible(obj):
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    return obj.evaluated_get(depsgraph).visible_camera


def set_quietly(state, value):
    editor._MUTATING = True
    try:
        state.value = value
    finally:
        editor._MUTATING = False


mmd_station.register()
model = Model.create("MorphUnbindRegression", add_root_bone=True)
root = model.rootObject()
armature = model.armature()
bpy.context.view_layer.objects.active = armature
armature.select_set(True)
bpy.ops.object.mode_set(mode="EDIT")
child = armature.data.edit_bones.new("Child")
child.head = armature.data.edit_bones[0].tail
child.tail = child.head + Vector((0.0, 0.0, 1.0))
child.parent = armature.data.edit_bones[0]
bpy.ops.object.mode_set(mode="OBJECT")

body = make_material("Body")
hidden = make_material("Hidden")
hidden.mmd_material.alpha = 0.0
hidden_shader = surface_source(hidden)
hidden_shader.inputs["Alpha"].default_value = 0.0
stocking = make_group_material("Stocking")
stocking.mmd_material.alpha = 0.0
stocking.surface_render_method = "BLENDED"
stocking.use_transparency_overlap = False
stocking_outline = make_material("StockingOutline", "ShaderNodeEmission")
stocking_outline[editor.EDGE_PARENT_UID_PROPERTY] = editor._ensure_material_uid(stocking)
stocking.mmd_material.edge_color = (0.0, 0.0, 0.0, 0.0)

face = make_mesh("Face", armature, (body,), 0.0)
hidden_mesh = make_mesh("HiddenMesh", armature, (hidden,), 2.0)
stocking_mesh = make_mesh("StockingMesh", armature, (stocking, stocking_outline), 4.0)

vertex_morph = root.mmd_root.vertex_morphs.add()
vertex_morph.name = "Smile"
for name, material in (("ShowHidden", hidden), ("ShowStocking", stocking)):
    morph = root.mmd_root.material_morphs.add()
    morph.name = name
    data = morph.data.add()
    data.material = material.name
    data.offset_type = "ADD"
    data.diffuse_color = (0.0, 0.0, 0.0, 1.0)
    data.edge_color = (0.0, 0.0, 0.0, 1.0)
bone_morph = root.mmd_root.bone_morphs.add()
bone_morph.name = "BoneMove"
bone_data = bone_morph.data.add()
bone_data.bone = armature.pose.bones[0].name
bone_data.location = (0.25, 0.0, 0.0)

scene = bpy.context.scene
scene.frame_start, scene.frame_end = 1, 10

# Morph states alone (what opening the panel or loading a file creates) do not
# bind the model on frame changes.
editor.ensure_morph_states(root)
states = {state.morph_name: state for state in root.spx_morph_states}
assert editor.BOUND_PROPERTY not in root
scene.frame_set(2)
scene.frame_set(3)
for material in (body, hidden, stocking, stocking_outline):
    assert bridges(material) == [], material.name
assert editor.BOUND_PROPERTY not in root
assert surface_source(stocking).bl_idname == "ShaderNodeGroup"

# States that carry animation are bound by the first frame change.
set_quietly(states["ShowStocking"], 0.0)
states["ShowStocking"].keyframe_insert(data_path="value", frame=1)
set_quietly(states["ShowStocking"], 1.0)
states["ShowStocking"].keyframe_insert(data_path="value", frame=5)
scene.frame_set(1)
editor._prepare_pending_morphs()
assert root.get(editor.BOUND_PROPERTY) is True or root.get(editor.BOUND_PROPERTY) == 1
assert len(bridges(hidden)) == 1 and len(bridges(stocking)) == 1
assert len(bridges(stocking_outline)) == 1
assert abs(hidden_shader.inputs["Alpha"].default_value - 1.0) < 1.0e-6
scene.frame_set(1)
assert abs(bridges(stocking)[0].inputs["Opacity"].default_value) < 1.0e-6

# A blended part without transparency overlap leaves the camera's view while
# every one of its bridges is at opacity 0; dithered parts are left alone.
assert stocking_mesh.get(editor.CAMERA_VISIBILITY_PROPERTY)
assert not hidden_mesh.get(editor.CAMERA_VISIBILITY_PROPERTY)
assert not face.get(editor.CAMERA_VISIBILITY_PROPERTY)
assert not camera_visible(stocking_mesh)
scene.frame_set(5)
assert abs(bridges(stocking)[0].inputs["Opacity"].default_value - 1.0) < 1.0e-6
assert camera_visible(stocking_mesh)
scene.frame_set(1)
assert not camera_visible(stocking_mesh)

# Vertex and bone morphs put their runtime onto the model.
states["Smile"].value = 1.0
assert abs(face.data.shape_keys.key_blocks["Smile"].value - 1.0) < 1.0e-6
states["BoneMove"].value = 0.5
assert editor._bound_placeholder(root) is not None
assert any(
    constraint.name.startswith("mmd_bind")
    for bone in armature.pose.bones
    for constraint in bone.constraints
)
states["ShowHidden"].value = 1.0

# The panel offers the unbind button.
settings = scene.surface_proxy_creator
settings.morph_editor_root = root


class LayoutProbe:
    def __init__(self, operators):
        self.operators = operators

    def row(self, **_kwargs):
        return self

    column = box = split = row

    def prop(self, *_args, **_kwargs):
        pass

    def label(self, *_args, **_kwargs):
        pass

    def separator(self, *_args, **_kwargs):
        pass

    def template_list(self, *_args, **_kwargs):
        pass

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: self

    def operator(self, operator_id, **_kwargs):
        self.operators.append(operator_id)

        class Properties:
            pass

        return Properties()


operators = []
editor.draw_morph_editor(LayoutProbe(operators), bpy.context)
assert "surface_proxy.unbind_morph_runtime" in operators

# Unbinding takes everything off the model and restores the materials.
assert bpy.ops.surface_proxy.unbind_morph_runtime() == {"FINISHED"}
for material in (body, hidden, stocking, stocking_outline):
    assert bridges(material) == [], material.name
assert surface_source(stocking).bl_idname == "ShaderNodeGroup"
assert surface_source(stocking_outline).bl_idname == "ShaderNodeEmission"
assert surface_source(hidden) == hidden_shader
assert abs(hidden_shader.inputs["Alpha"].default_value) < 1.0e-6
assert editor.UPSTREAM_ALPHA_PROPERTY not in hidden_shader
assert editor.CAMERA_VISIBILITY_PROPERTY not in stocking_mesh
assert stocking_mesh.animation_data is None or (
    stocking_mesh.animation_data.drivers.find("visible_camera") is None
)
assert camera_visible(stocking_mesh)
assert abs(face.data.shape_keys.key_blocks["Smile"].value) < 1.0e-6
assert editor._bound_placeholder(root) is None
assert not any(
    constraint.name.startswith("mmd_bind") or constraint.name.startswith("morph_scale.")
    for bone in armature.pose.bones
    for constraint in bone.constraints
)
assert not root.get(editor.BOUND_PROPERTY) and editor.BOUND_PROPERTY in root
assert not root.get(editor.RUNTIME_BOUND_PROPERTY)

# Values and animation stay, and frame changes no longer bind the model.
assert abs(states["Smile"].value - 1.0) < 1.0e-6
assert abs(states["ShowHidden"].value - 1.0) < 1.0e-6
assert root.animation_data is not None and root.animation_data.action is not None
scene.frame_set(5)
scene.frame_set(1)
editor._prepare_pending_morphs()
for material in (body, hidden, stocking, stocking_outline):
    assert bridges(material) == [], material.name
assert camera_visible(stocking_mesh)

# Touching a slider binds the model again with the kept values.
states["Smile"].value = 0.75
assert root.get(editor.BOUND_PROPERTY)
assert abs(face.data.shape_keys.key_blocks["Smile"].value - 0.75) < 1.0e-6
states["ShowHidden"].value = 1.0
assert len(bridges(hidden)) == 1
assert abs(bridges(hidden)[0].inputs["Opacity"].default_value - 1.0) < 1.0e-6
assert stocking_mesh.get(editor.CAMERA_VISIBILITY_PROPERTY)
assert not camera_visible(stocking_mesh)
# The kept Bone Morph value needs the official runtime again: the frame change
# hands that structural step to the idle timer.
scene.frame_set(5)
editor._prepare_pending_morphs()
assert editor._bound_placeholder(root) is not None
assert camera_visible(stocking_mesh)

# A second unbind and rebind cycle leaves exactly one bridge per material.
assert bpy.ops.surface_proxy.unbind_morph_runtime() == {"FINISHED"}
states["ShowHidden"].value = 0.0
for material in (hidden, stocking, stocking_outline):
    assert len(bridges(material)) == 1, material.name

print("MMD_MORPH_UNBIND_REGRESSION_OK")

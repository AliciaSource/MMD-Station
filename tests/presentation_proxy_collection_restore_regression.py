"""Split meshes return to every original collection after the presentation proxy closes.

Covers meshes linked directly to the Scene Collection (not in bpy.data.collections),
to a named collection, to both, and to another scene's root collection.
"""

import pathlib
import sys

import bpy


PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

bpy.ops.preferences.addon_enable(module="bl_ext.blender_org.mmd_tools")

from bl_ext.blender_org.mmd_tools.core.model import FnModel, Model
from mmd_station.physics_preview.presentation_proxy import (
    SOURCE_KEY,
    PhysicsPresentationProxy,
    put_back_sources,
)


scene = bpy.context.scene
view_layer = bpy.context.view_layer
model = Model.create("RootCollectionProxy", add_root_bone=True)
root = model.rootObject()
armature = model.armature()
root_bone_name = armature.data.bones[0].name

mesh = bpy.data.meshes.new("RootCollectionBody")
vertices = []
faces = []
for index in range(4):
    x = float(index)
    base = len(vertices)
    vertices += [(x, 0.0, 0.0), (x + 0.9, 0.0, 0.0), (x + 0.9, 0.0, 0.9), (x, 0.0, 0.9)]
    faces.append((base, base + 1, base + 2, base + 3))
mesh.from_pydata(vertices, [], faces)
for index in range(4):
    mesh.materials.append(bpy.data.materials.new(f"RootCollectionMaterial{index}"))
    mesh.polygons[index].material_index = index
body = bpy.data.objects.new("RootCollectionBody", mesh)
scene.collection.objects.link(body)
body.parent = armature
body.vertex_groups.new(name=root_bone_name).add(range(len(vertices)), 1.0, "REPLACE")
body.modifiers.new("Armature", "ARMATURE").object = armature
body.shape_key_add(name="Basis")
smile = body.shape_key_add(name="RootCollectionKey")
for point in smile.data:
    point.co.y += 0.1

bpy.ops.object.select_all(action="DESELECT")
body.select_set(True)
view_layer.objects.active = body
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
assert bpy.ops.mesh.separate(type="MATERIAL") == {"FINISHED"}
bpy.ops.object.mode_set(mode="OBJECT")
view_layer.update()

parts = sorted(FnModel.iterate_mesh_objects(root), key=lambda obj: obj.name)
assert len(parts) == 4, [obj.name for obj in parts]
assert all(tuple(obj.users_collection) == (scene.collection,) for obj in parts)

named = bpy.data.collections.new("RootCollectionNamed")
scene.collection.children.link(named)
named.objects.link(parts[2])
scene.collection.objects.unlink(parts[2])
named.objects.link(parts[3])
other_scene = bpy.data.scenes.new("RootCollectionOtherScene")
other_scene.collection.objects.link(parts[1])
view_layer.update()


def memberships(obj):
    return frozenset(
        {("SCENE", item.name) for item in bpy.data.scenes if obj.name in item.collection.objects}
        | {("COLLECTION", item.name) for item in bpy.data.collections if obj.name in item.objects}
    )


def object_state(obj):
    return (
        memberships(obj),
        obj.hide_get(),
        obj.hide_viewport,
        obj.hide_render,
        tuple((item.name, item.show_viewport, item.show_render) for item in obj.modifiers),
    )


expected = {obj.name: object_state(obj) for obj in parts}
assert expected[parts[0].name][0] == {("SCENE", scene.name)}
assert expected[parts[1].name][0] == {("SCENE", scene.name), ("SCENE", other_scene.name)}
assert expected[parts[2].name][0] == {("COLLECTION", named.name)}
assert expected[parts[3].name][0] == {("SCENE", scene.name), ("COLLECTION", named.name)}
assert all(obj.visible_get() for obj in parts)

proxy = PhysicsPresentationProxy(scene, root, armature, parts, ())
assert proxy.merged and len(proxy.meshes) == 1
storage = bpy.data.collections[proxy.storage_collection_name]
for obj in parts:
    assert tuple(obj.users_collection) == (storage,), obj.name
    assert obj.name not in view_layer.objects, obj.name
proxy_names = {obj.name for obj in proxy.meshes}

proxy.close()


def assert_restored(stage):
    for obj in parts:
        assert object_state(obj) == expected[obj.name], (stage, obj.name, object_state(obj))
        assert obj.name in view_layer.objects, (stage, obj.name)
        assert obj.visible_get(), (stage, obj.name)
    assert bpy.data.collections.get(proxy.storage_collection_name) is None, stage
    assert bpy.data.collections.get(proxy.collection_name) is None, stage
    assert not any(bpy.data.objects.get(name) for name in proxy_names), stage


assert_restored("after close")
view_layer.update()
assert_restored("after view layer update")

# A step of undo or an autosave made while the view was there: nothing knows it but the
# marks on its sources.
proxy = PhysicsPresentationProxy(scene, root, armature, parts, ())
proxy_names = {obj.name for obj in proxy.meshes}
put_back_sources({proxy.collection_name})
assert all(obj.name not in view_layer.objects for obj in parts), "still in use"
put_back_sources(set())
assert_restored("left behind")
assert not any(SOURCE_KEY in obj for obj in bpy.data.objects)
print("PRESENTATION_PROXY_COLLECTION_RESTORE_OK", len(parts))

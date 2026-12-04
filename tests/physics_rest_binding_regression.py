"""Rest-pose binding and "update rigid body/Joint to current pose", both DLLs.

A hanging chain on a generated PMX and VMD. Rigid bodies are bound to their bones in
the rest pose, so a preview may start on any frame, and the operator that moves the
rigid body and joint objects onto a pose must not change what a preview simulates:

* started on a posed frame with the objects left at rest, every body is where the
  pose has its bone, the objects themselves are not moved, and the first frame does
  not fling the chain;
* with the objects moved onto the pose first, the world is the same one, on the
  frame they were moved to and on another frame;
* an object changed after it was moved keeps the change, taken back to the rest
  pose; the operator in rest position puts the objects back where they rest;
* objects moved by a version that recorded no posed matrix are recognised while
  they stand where the current pose puts them.
"""

import math
import os
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

import mmd_station
from mmd_station.physics_preview import runtime
from tools.mmd_fixture import write_chain_pmx, write_vmd


if not hasattr(bpy.types.Scene, "surface_proxy_creator"):
    mmd_station.register()

folder = Path(os.environ["TEMP"]) / "rest-binding-model"
folder.mkdir(parents=True, exist_ok=True)
pmx_path = folder / "chain.pmx"
vmd_path = folder / "swing.vmd"
write_chain_pmx(
    pmx_path,
    bones=[
        {"name": "センター", "position": (0.0, 10.0, 0.0)},
        {"name": "腕", "position": (0.0, 12.0, 0.0), "parent": 0},
        {"name": "鎖1", "position": (0.0, 11.0, 0.0), "parent": 1},
        {"name": "鎖2", "position": (0.0, 10.0, 0.0), "parent": 2},
        {"name": "先", "position": (0.0, 9.0, 0.0), "parent": 3},
    ],
    rigids=[
        {"name": "腕", "bone": 1, "position": (0.0, 12.0, 0.0), "mode": 0, "mask": 0},
        {"name": "鎖1", "bone": 2, "position": (0.3, 10.5, 0.1), "rotation": (0.2, -0.4, 0.3), "mode": 1, "mask": 0,
         "shape": 1, "size": (0.2, 0.5, 0.3)},
        {"name": "鎖2", "bone": 3, "position": (0.0, 9.5, 0.0), "mode": 1, "mask": 0, "shape": 2, "size": (0.15, 0.6, 0.0)},
        {"name": "先", "bone": 4, "position": (0.0, 9.0, 0.0), "mode": 0, "mask": 0},
    ],
    joints=[
        {"name": "腕-鎖1", "rigid_a": 0, "rigid_b": 1, "position": (0.0, 11.0, 0.0), "rotation": (0.1, 0.2, -0.3)},
        {"name": "鎖1-鎖2", "rigid_a": 1, "rigid_b": 2, "position": (0.0, 10.0, 0.0)},
    ],
)


def about_z(angle):
    return (0.0, 0.0, math.sin(angle / 2.0), math.cos(angle / 2.0))


write_vmd(
    vmd_path,
    [
        {"name": "腕", "frame": 0, "position": (0.0, 0.0, 0.0), "rotation": about_z(0.0)},
        {"name": "腕", "frame": 6, "position": (0.0, 0.0, 0.0), "rotation": about_z(0.9)},
        {"name": "腕", "frame": 12, "position": (0.0, 0.0, 0.0), "rotation": about_z(-0.4)},
        {"name": "センター", "frame": 0, "position": (0.0, 0.0, 0.0), "rotation": about_z(0.0)},
        {"name": "センター", "frame": 12, "position": (1.5, 0.0, 0.0), "rotation": about_z(0.0)},
    ],
)

IMPORT_SCALE = 0.08
bpy.ops.mmd_tools.import_model(
    filepath=str(pmx_path),
    types={"MESH", "ARMATURE", "PHYSICS"},
    scale=IMPORT_SCALE,
    clean_model=False,
    remove_doubles=False,
    fix_bone_order=False,
    rename_bones=False,
)
scene = bpy.context.scene
root = next(obj for obj in scene.objects if getattr(obj, "mmd_type", "") == "ROOT")
armature = next(obj for obj in root.children_recursive if obj.type == "ARMATURE")
bpy.ops.object.select_all(action="DESELECT")
root.select_set(True)
bpy.context.view_layer.objects.active = root
bpy.ops.mmd_tools.import_vmd(
    files=[{"name": vmd_path.name}],
    directory=str(vmd_path.parent),
    scale=IMPORT_SCALE,
    margin=0,
    update_scene_settings=True,
)
REST_FRAME = 1
POSED_FRAME = 7
OTHER_FRAME = 10
settings = scene.surface_proxy_creator
settings.mmd_root = root
settings.preview_scope = "MODEL"
settings.preview_gravity = (0.0, 0.0, -9.8)
settings.preview_substeps = 10
settings.preview_frequency = 60
settings.preview_update_rigids = False
for obj in scene.objects:
    if getattr(obj, "mmd_type", "") == "ROOT":
        obj.spx_physics_preview_selected = obj == root

scene.frame_set(REST_FRAME)
rigid_objects = {obj.mmd_rigid.name_j: obj for obj in runtime._rigid_objects(root)}
joint_objects = {obj.mmd_joint.name_j: obj for obj in runtime._joint_objects(root)}
physics_objects = (*rigid_objects.values(), *joint_objects.values())
POSED_KEY = runtime._POSED_MATRIX_KEY


def matrix_difference(first, second):
    return max(abs(first[row][column] - second[row][column]) for row in range(4) for column in range(4))


def solver_position(world_position):
    return np.array((world_position.x, world_position.z, world_position.y)) / IMPORT_SCALE


def start(frame):
    scene.frame_set(frame)
    session = runtime.start_preview(bpy.context)[0]
    if bpy.app.timers.is_registered(runtime._timer_tick):
        bpy.app.timers.unregister(runtime._timer_tick)
    return session


def rows(session):
    return np.frombuffer(
        session.world.solver.basis_transforms(), dtype=np.float32
    ).reshape(len(session.rigids), 12).copy()


def world_at(frame, ticks=0):
    """Every body right after the start on a frame, by name, and after some frames."""
    session = start(frame)
    names = [rigid.mmd_rigid.name_j for rigid in session.rigids]
    first = dict(zip(names, rows(session)))
    for tick in range(1, ticks + 1):
        scene.frame_set(frame + tick)
        session.prepare_step()
        session.world.pending_step_seconds = 1.0 / 30.0
        assert session.world.step()
        session.apply_step(*session.world.outputs(), present_output=True, update_debug=False)
    later = dict(zip(names, rows(session)))
    runtime.stop_preview(root)
    return first, later


def largest(first, second):
    return max(float(np.abs(first[name] - second[name]).max()) for name in first)


def align(frame):
    scene.frame_set(frame)
    assert runtime.align_model_physics_to_pose(root) == (4, 2)


def expected_on_pose(name, rest_world):
    """Where the pose has an object that rests at ``rest_world`` and goes with its bone."""
    bone = armature.pose.bones[rigid_objects[name].mmd_rigid.bone]
    rest_bone = armature.matrix_world @ bone.bone.matrix_local
    return (armature.matrix_world @ bone.matrix) @ rest_bone.inverted() @ rest_world


for target in ("MMD", "PMX"):
    settings.preview_solver_target = target
    # The PMX Editor DLL has taken its set-up step and the five steps of its reset by
    # the time the start returns; the MMD DLL has only placed the bodies.
    placed_tolerance = 1.0e-4 if target == "MMD" else 1.0
    assert all(POSED_KEY not in obj for obj in physics_objects)
    scene.frame_set(REST_FRAME)
    rest_matrices = {obj.name: obj.matrix_world.copy() for obj in physics_objects}

    # --- started on a posed frame, the objects left at rest ---
    session = start(POSED_FRAME)
    names = [rigid.mmd_rigid.name_j for rigid in session.rigids]
    placed = dict(zip(names, rows(session)))
    modes = dict(zip(names, session.rigid_modes))
    for name, obj in rigid_objects.items():
        expected = solver_position(expected_on_pose(name, rest_matrices[obj.name]).translation)
        tolerance = 1.0e-4 if modes[name] == 0 else placed_tolerance
        assert np.abs(placed[name][:3] - expected).max() < tolerance, (target, name, placed[name][:3], expected)
        # The object in the scene was not moved for this.
        assert matrix_difference(obj.matrix_world, rest_matrices[obj.name]) == 0.0, (target, name)
    assert np.abs(placed["先"][:3] - solver_position(rest_matrices[rigid_objects["先"].name].translation)).max() > 1.0
    scene.frame_set(POSED_FRAME + 1)
    session.prepare_step()
    session.world.pending_step_seconds = 1.0 / 30.0
    assert session.world.step()
    after = dict(zip(names, rows(session)))
    for name in ("鎖1", "鎖2"):
        # One frame of falling and swinging, not a jump from the rest pose.
        assert np.abs(after[name][:3] - placed[name][:3]).max() < 0.6, (target, name, after[name][:3], placed[name][:3])
    runtime.stop_preview(root)

    plain_posed = world_at(POSED_FRAME, ticks=2)
    plain_other = world_at(OTHER_FRAME, ticks=2)
    plain_rest = world_at(REST_FRAME)

    # --- the objects moved onto the pose first: the same world ---
    align(POSED_FRAME)
    moved = rigid_objects["先"]
    assert matrix_difference(moved.matrix_world, rest_matrices[moved.name]) > 0.05
    assert all(POSED_KEY in obj for obj in physics_objects)
    posed_matrices = {obj.name: obj.matrix_world.copy() for obj in physics_objects}
    aligned_posed = world_at(POSED_FRAME, ticks=2)
    assert largest(plain_posed[0], aligned_posed[0]) < 1.0e-4, (target, largest(plain_posed[0], aligned_posed[0]))
    assert largest(plain_posed[1], aligned_posed[1]) < 1.0e-2, (target, largest(plain_posed[1], aligned_posed[1]))
    # Moved onto one frame, previewed on another.
    aligned_other = world_at(OTHER_FRAME, ticks=2)
    assert largest(plain_other[0], aligned_other[0]) < 1.0e-4, (target, largest(plain_other[0], aligned_other[0]))
    assert largest(plain_other[1], aligned_other[1]) < 1.0e-2, (target, largest(plain_other[1], aligned_other[1]))
    # A preview leaves the objects where the operator put them.
    for obj in physics_objects:
        assert matrix_difference(obj.matrix_world, posed_matrices[obj.name]) == 0.0, (target, obj.name)

    # --- changed after it was moved: the change goes back to the rest pose with it ---
    edited = rigid_objects["鎖2"]
    edited.matrix_world = Matrix.Translation(Vector((0.05, -0.02, 0.03))) @ edited.matrix_world
    bpy.context.view_layer.update()
    expected_rest = (
        rest_matrices[edited.name] @ posed_matrices[edited.name].inverted() @ edited.matrix_world
    )
    assert matrix_difference(expected_rest, rest_matrices[edited.name]) > 0.01
    edited_rest = world_at(REST_FRAME)[0]
    assert np.abs(edited_rest["鎖2"][:3] - solver_position(expected_rest.translation)).max() < placed_tolerance
    assert np.abs(edited_rest["先"][:3] - plain_rest[0]["先"][:3]).max() < 1.0e-4
    shift = edited_rest["鎖2"][:3] - plain_rest[0]["鎖2"][:3]
    expected_shift = solver_position(expected_rest.translation) - solver_position(
        rest_matrices[edited.name].translation
    )
    assert np.abs(expected_shift).max() > 0.1
    assert np.abs(shift - expected_shift).max() < (1.0e-4 if target == "MMD" else 0.3), (target, shift, expected_shift)

    # --- the operator in rest position puts the objects back where they rest ---
    armature.data.pose_position = "REST"
    bpy.context.view_layer.update()
    assert runtime.align_model_physics_to_pose(root) == (4, 2)
    armature.data.pose_position = "POSE"
    scene.frame_set(POSED_FRAME)
    for obj in physics_objects:
        wanted = expected_rest if obj is edited else rest_matrices[obj.name]
        assert matrix_difference(obj.matrix_world, wanted) < 1.0e-5, (target, obj.name)
    # And onto a pose again, from the rest that holds the change.
    align(POSED_FRAME)
    assert matrix_difference(edited.matrix_world, expected_on_pose("鎖2", expected_rest)) < 1.0e-5
    # Undo the change in the rest pose.
    armature.data.pose_position = "REST"
    bpy.context.view_layer.update()
    assert runtime.align_model_physics_to_pose(root) == (4, 2)
    edited.matrix_world = rest_matrices[edited.name]
    bpy.context.view_layer.update()
    armature.data.pose_position = "POSE"
    scene.frame_set(REST_FRAME)
    assert largest(plain_rest[0], world_at(REST_FRAME)[0]) < 1.0e-4

    # --- moved by a version that recorded no posed matrix ---
    align(POSED_FRAME)
    for obj in physics_objects:
        del obj[POSED_KEY]
    legacy_posed = world_at(POSED_FRAME, ticks=2)
    assert largest(plain_posed[0], legacy_posed[0]) < 1.0e-4, (target, largest(plain_posed[0], legacy_posed[0]))
    assert largest(plain_posed[1], legacy_posed[1]) < 1.0e-2
    # The operator still works from the stored rest matrices of such objects.
    align(OTHER_FRAME)
    assert largest(plain_other[0], world_at(OTHER_FRAME)[0]) < 1.0e-4

    # Back to rest, with nothing left on the objects, for the other DLL.
    for obj in physics_objects:
        obj.matrix_world = rest_matrices[obj.name]
        del obj[POSED_KEY]
        del obj[runtime._REST_MATRIX_KEY]
    scene.frame_set(REST_FRAME)
    bpy.context.view_layer.update()
    assert largest(plain_rest[0], world_at(REST_FRAME)[0]) < 1.0e-4

print("PHYSICS_REST_BINDING_OK")

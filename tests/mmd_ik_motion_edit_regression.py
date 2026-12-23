"""The IK takeover follows the motion Blender has: same frame twice, edited keys,
another motion, bones posed by hand, changed limits, and the bakes."""

import math
from pathlib import Path
import sys
import tempfile
import traceback

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import mmd_station
from mmd_station.blender_compat import action_fcurves, select_bones
from mmd_station.mmd_ik_runtime import evaluator, runtime as ik_runtime
from mmd_station.mmd_ik_runtime.coordinates import mmd_position_to_blender
from mmd_station.physics_preview.bake import BakeJob, _repair_layers
from tools.mmd_fixture import write_chain_pmx, write_vmd

CENTER, HIP, KNEE, ANKLE, IK = "センター", "左足", "左ひざ", "左足首", "左足ＩＫ"
START = 1
FAILURES = []


def turn_x(degrees):
    half = math.radians(degrees) * 0.5
    return (math.sin(half), 0.0, 0.0, math.cos(half))


def write_model(path):
    knee_limits = ((-math.pi, 0.0, 0.0), (-math.radians(0.5), 0.0, 0.0))
    write_chain_pmx(
        path,
        [
            {"name": "全ての親", "position": (0.0, 0.0, 0.0)},
            {"name": CENTER, "position": (0.0, 8.0, 0.0), "parent": 0},
            {"name": HIP, "position": (1.0, 10.0, 0.0), "parent": 1},
            {"name": KNEE, "position": (1.0, 5.5, -0.15), "parent": 2},
            {"name": ANKLE, "position": (1.0, 1.0, 0.2), "parent": 3},
            {"name": IK, "position": (1.0, 1.0, 0.2), "parent": 0, "level": 1, "ik": {
                "target": 4, "loops": 40, "limit": 2.0,
                "links": [{"bone": 3, "limits": knee_limits}, {"bone": 2}],
            }},
            {"name": "飾り", "position": (1.0, 4.5, -0.6), "parent": 3},
        ],
        rigids=(
            {"name": "ひざ", "bone": 3, "position": (1.0, 5.0, -0.1), "size": (0.4, 0.4, 0.4)},
            {"name": "飾り", "bone": 6, "position": (1.0, 4.0, -1.6), "size": (0.3, 0.3, 0.3),
             "mode": 1, "group": 1, "mask": 0},
        ),
        joints=({"name": "飾り", "rigid_a": 0, "rigid_b": 1, "position": (1.0, 4.5, -0.6)},),
    )


def write_motion(path, lift=3.0, frames=61, center=True, lowered=(), ik_keys=()):
    """lowered: frames whose foot stands at 0.4 of its height."""
    keys = []
    for frame in range(0, frames, 6):
        phase = frame / 6.0
        height = lift * (0.5 - 0.5 * math.cos(phase * 1.3))
        if frame in lowered:
            height *= 0.4
        keys.append({"name": IK, "frame": frame,
                     "position": (0.0, height, -0.4 * height), "rotation": turn_x(-6.0 * height)})
        if center:
            keys.append({"name": CENTER, "frame": frame,
                         "position": (0.0, -0.8 - 0.6 * math.sin(phase), 0.0),
                         "rotation": (0.0, 0.0, 0.0, 1.0)})
        keys.append({"name": HIP, "frame": frame, "position": (0.0, 0.0, 0.0),
                     "rotation": turn_x(4.0 * math.sin(phase))})
    write_vmd(path, keys, ik_keys=ik_keys)


def check(name, condition, detail=""):
    print("CHECK", "ok  " if condition else "FAIL", name, detail, flush=True)
    if not condition:
        FAILURES.append(name)


class Fixture:
    def __init__(self, folder, name, **motion):
        self.pmx = folder / f"{name}.pmx"
        self.vmd = folder / f"{name}.vmd"
        write_model(self.pmx)
        write_motion(self.vmd, **motion)
        before = set(bpy.data.objects)
        bpy.ops.mmd_tools.import_model(filepath=str(self.pmx), scale=0.08,
                                       types={"MESH", "ARMATURE", "PHYSICS", "DISPLAY", "MORPHS"})
        created = [obj for obj in bpy.data.objects if obj not in before]
        self.root = next(obj for obj in created if obj.mmd_type == "ROOT")
        self.armature = next(obj for obj in created if obj.type == "ARMATURE")
        self.load(self.vmd)
        settings = bpy.context.scene.surface_proxy_creator
        settings.mmd_root = self.root
        settings.preview_scope = "MODEL"
        settings.preview_solver_target = "MMD"
        settings.preview_pose_source = "BLENDER"
        settings.physics_bake_start = START
        settings.physics_bake_end = START + 40
        settings.physics_bake_preroll = 4
        settings.physics_bake_continuity = "INDEPENDENT"
        self.settings = settings

    def load(self, path, **options):
        if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
        self.armature.hide_set(False)
        self.armature.select_set(True)
        bpy.context.view_layer.objects.active = self.armature
        bpy.context.scene.frame_set(START)
        bpy.ops.mmd_tools.import_vmd(filepath=str(path), scale=0.08, margin=0, **options)

    @property
    def bones(self):
        """Pose bones by their MMD name."""
        return {bone.mmd_bone.name_j: bone for bone in self.armature.pose.bones}

    def enable(self):
        ik_runtime.create_runtime(bpy.context, self.root)
        ik_runtime.reenable_bindings(self.root)
        evaluator.start_live(self.root)

    def disable(self):
        ik_runtime.restore_bindings(self.root)

    def curve(self, bone, index, channel="location"):
        path = f'pose.bones["{self.bones[bone].name}"].{channel}'
        return action_fcurves(self.armature.animation_data.action, self.armature).find(path, index=index)

    def scale_keys(self, bone, factor, frames=None):
        for index in range(3):
            curve = self.curve(bone, index)
            for point in curve.keyframe_points:
                # The handles stay where they were.
                point.interpolation = "LINEAR"
                if frames is None or round(point.co.x) in frames:
                    point.co.y *= factor
            curve.update()
        self.armature.animation_data.action.update_tag()
        bpy.context.view_layer.update()

    def show(self, frame):
        bpy.context.scene.frame_set(frame)
        return self.pose()

    def pose(self):
        bones = self.bones
        return {name: bones[name].matrix.copy() for name in (HIP, KNEE, ANKLE, IK)}

    def gap(self):
        """How far the ankle is from its IK bone, in Blender units."""
        return (self.bones[ANKLE].matrix.translation - self.bones[IK].matrix.translation).length


    def off(self, motion, frames, offset=(0.0, 0.0, 0.0)):
        """Farthest the knee or ankle is from where MikuMikuDance's rules put them for a
        motion file; offset is how far the centre was moved by hand."""
        names = (KNEE, ANKLE)
        with evaluator.NativeBoneSolver(self.pmx, motion) as solver:
            wanted = {}
            for frame in range(max(frames) - START + 1):
                solver.evaluate(float(frame))
                wanted[frame + START] = [
                    Vector(mmd_position_to_blender(solver.transform(solver.names.index(name))[:3], 0.08))
                    for name in names
                ]
        worst = 0.0
        for frame in frames:
            self.show(frame)
            for name, position in zip(names, wanted[frame]):
                worst = max(worst, (self.bones[name].matrix.translation - position).length)
        return worst


def distance(first, second):
    return max((first[name].translation - second[name].translation).length for name in (KNEE, ANKLE))


def first_frame(folder):
    model = Fixture(folder, "same_frame")
    model.enable()
    for frame in (13, 14, 15, 16):
        model.show(frame)
    shown = model.show(17)
    again = model.show(17)
    check("same frame set twice", distance(shown, again) < 1e-5, f"{distance(shown, again):.6f}")
    third = model.show(17)
    check("same frame set three times", distance(shown, third) < 1e-5, f"{distance(shown, third):.6f}")


def keeps_action(folder):
    model = Fixture(folder, "keeps_action")
    action = model.armature.animation_data.action
    model.enable()
    model.show(20)
    model.disable()
    check("action stays after switching off", model.armature.animation_data.action is action)
    model.enable()
    model.enable()
    check("action stays after refreshing", model.armature.animation_data.action is action)


def session(model):
    return evaluator._SESSIONS[model.root.name]


def edits_before(folder):
    model = Fixture(folder, "edits_before")
    model.enable()
    off = model.off(model.vmd, range(START, 50))
    check("an untouched motion is read from its file", not session(model).from_blender)
    check("an untouched motion", off < 1e-4, f"{off:.6f}")
    model.disable()
    model.scale_keys(IK, 0.4)
    model.enable()
    edited = folder / "edited.vmd"
    write_motion(edited, lift=3.0, lowered=range(0, 61))
    off = model.off(edited, range(START, 50))
    check("keys edited before switching on", off < 2e-3, f"{off:.5f}")


def edits_while_on(folder):
    model = Fixture(folder, "edits_on")
    model.enable()
    model.show(31)
    curve = model.curve(IK, 1) if abs(model.curve(IK, 1).evaluate(25) - model.curve(IK, 1).evaluate(1)) > 1e-4 else model.curve(IK, 2)
    model.scale_keys(IK, 0.4, frames={13, 19, 25})
    edited = folder / "edited_on.vmd"
    write_motion(edited, lowered=(12, 18, 24))
    off = model.off(edited, range(10, 30))
    check("keys of other frames edited while on", off < 2e-3, f"{off:.5f}")
    model.scale_keys(IK, 2.5, frames={13, 19, 25})
    off = model.off(model.vmd, range(10, 30))
    check("an edit taken back reads the file again", not session(model).from_blender and off < 1e-4,
          f"{off:.6f}")
    model.show(19)
    def key():
        return next(point for point in curve.keyframe_points if round(point.co.x) == 19)

    wanted = key().co.y + 0.05
    key().co.y = wanted
    curve.update()
    model.armature.animation_data.action.update_tag()
    bpy.context.view_layer.update()
    check("key of the shown frame keeps its edit", abs(key().co.y - wanted) < 1e-6,
          f"{key().co.y:.5f} wanted {wanted:.5f}")
    now = model.pose()
    model.show(20)
    again = model.show(19)
    check("shown frame follows its edited key", distance(now, again) < 1e-4 and model.gap() < 5e-3,
          f"{distance(now, again):.6f} {model.gap():.5f}")


def key_inserted(folder):
    model = Fixture(folder, "key_inserted")
    model.enable()
    model.show(20)
    raw = model.curve(KNEE, 0, "rotation_quaternion")
    before = model.pose()
    for name in (HIP, KNEE):
        model.bones[name].keyframe_insert("rotation_quaternion", frame=20)
    bpy.context.view_layer.update()
    model.show(21)
    after = model.show(20)
    check("keying the shown pose leaves it unchanged", distance(before, after) < 1e-3,
          f"{distance(before, after):.5f} {raw}")


def other_motion(folder):
    model = Fixture(folder, "other_motion")
    model.enable()
    model.show(20)
    second = folder / "second.vmd"
    write_motion(second, lift=1.0)
    model.load(second)
    off = model.off(second, range(START, 50))
    check("another motion imported while on", not session(model).from_blender and off < 1e-4, f"{off:.6f}")


def posed_by_hand(folder):
    model = Fixture(folder, "by_hand", center=False)
    model.enable()
    model.show(10)
    model.bones[CENTER].location.y -= 0.1
    bpy.context.view_layer.update()
    now = model.gap()
    model.show(20)
    check("bone without keys posed by hand", max(now, model.gap()) < 2e-3, f"{now:.5f} {model.gap():.5f}")


def keeps_hand_pose(folder):
    """What nothing animates is the same after many frames as when it was posed."""
    model = Fixture(folder, "hand_pose")
    model.enable()
    model.show(10)
    knee, hip = model.bones[KNEE], model.bones[HIP]
    hip.scale = (1.2, 1.2, 1.2)
    knee.location.x += 0.02
    bpy.context.view_layer.update()
    known = session(model).input_basis
    posed = known[knee.name].copy()
    before = model.show(20)
    for frame in (*range(21, 45), START, 33):
        model.show(frame)
    again = model.show(20)
    # A scaled bone is rounded when its pose is put back, which the IK enlarges.
    check("a hand pose gives the same frame again", distance(before, again) < 2e-4,
          f"{distance(before, again):.6f}")
    model.disable()
    off = max(abs(a - b) for x, y in zip(knee.matrix_basis, posed) for a, b in zip(x, y))
    check("a hand pose without keys comes back", off < 1e-5 and posed.translation.length > 0.01,
          f"{off:.7f}")
    check("a scale without keys comes back", max(abs(value - 1.2) for value in hip.scale) < 1e-5,
          f"{tuple(hip.scale)}")


def reshaped_model(folder):
    """The motion is the file's, whatever the bones were moved to in Blender."""
    model = Fixture(folder, "reshaped")
    bpy.ops.object.mode_set(mode="EDIT")
    for name, factor in ((HIP, 1.06), (KNEE, 1.15), (ANKLE, 1.3), (IK, 1.3)):
        bone = model.armature.data.edit_bones[model.bones[name].name]
        bone.head.z *= factor
        bone.tail.z *= factor
    bpy.ops.object.mode_set(mode="OBJECT")
    model.enable()
    gaps = []
    for frame in range(START, 50, 7):
        model.show(frame)
        gaps.append(model.gap())
    check("motion on a reshaped model is read from its file", not session(model).from_blender,
          session(model).edited_bone)
    check("motion on a reshaped model", max(gaps) < 1e-2, f"{max(gaps):.5f}")


def changed_limits(folder):
    model = Fixture(folder, "limits")
    knee = model.bones[KNEE]
    print("KNEE", [(c.name, c.type) for c in knee.constraints],
          knee.use_ik_limit_x, knee.ik_min_x, knee.ik_max_x, flush=True)
    for constraint in knee.constraints:
        if constraint.type == "LIMIT_ROTATION":
            constraint.min_x, constraint.max_x = math.radians(30.0), math.radians(40.0)
    knee.ik_min_x, knee.ik_max_x = math.radians(30.0), math.radians(40.0)
    model.enable()
    angles = []
    for frame in (START, 11, 21, 31):
        model.show(frame)
        angles.append(math.degrees(model.bones[KNEE].matrix_basis.to_quaternion().angle))
    check("knee limits changed in Blender", 29.0 < min(angles) and max(angles) < 41.0,
          " ".join(f"{angle:.1f}" for angle in angles))


def ik_switched_off(folder):
    model = Fixture(folder, "switch", ik_keys=((0, {IK: 1}), (12, {IK: 0}), (30, {IK: 1})))
    model.enable()
    off = model.off(model.vmd, range(START, 50))
    check("IK switched off by the motion", not session(model).from_blender and off < 1e-4, f"{off:.6f}")
    model.scale_keys(HIP, 1.0)
    curve = model.curve(HIP, 0)
    curve.keyframe_points[0].co.y += 0.002
    curve.update()
    model.armature.animation_data.action.update_tag()
    off = model.off(model.vmd, range(START, 50))
    check("IK switched off by the motion after an edit", session(model).from_blender and off < 3e-3,
          f"{off:.5f}")
    hand = Fixture(folder, "switch_by_hand")
    hand.enable()
    hand.show(22)
    bent = hand.gap()
    hand.bones[IK].mmd_ik_toggle = False
    bpy.context.view_layer.update()
    hand.show(23)
    loose = hand.gap()
    hand.bones[IK].mmd_ik_toggle = True
    hand.show(22)
    check("IK switched off by hand", bent < 5e-3 and loose > 0.05 and hand.gap() < 5e-3,
          f"{bent:.5f} {loose:.5f} {hand.gap():.5f}")


def mirrored(folder):
    model = Fixture(folder, "mirrored")
    keys = folder / "moved.vmd"
    write_vmd(keys, [
        {"name": CENTER, "frame": frame, "position": (0.1 * frame, -1.0, 0.0), "rotation": (0, 0, 0, 1)}
        for frame in range(0, 31, 10)
    ])
    model.load(keys, use_mirror=True)
    model.enable()
    gaps = []
    for frame in range(START, 30, 4):
        model.show(frame)
        gaps.append(model.gap())
    check("mirrored motion", session(model).from_blender and max(gaps) < 5e-3, f"{max(gaps):.5f}")


def bake(model, mode):
    job = BakeJob(bpy.context, mode)
    knees = []
    more = True
    while more:
        more = job.step()
        knee = job.work_armature.pose.bones[model.bones[KNEE].name]
        knees.append(knee.matrix.copy())
    samples = {name: [sample[2] for sample in poses] for name, poses in job.samples_by_bone.items()}
    job.close()
    return samples, knees


def bakes(folder):
    model = Fixture(folder, "bakes")
    for state in ("off", "on", "edited"):
        if state == "on":
            model.enable()
        if state == "edited":
            model.scale_keys(IK, 0.4)
        model.show(START)
        (playback, shown), (fast, copied) = bake(model, "PLAYBACK"), bake(model, "FAST")
        knee = max((a.translation - b.translation).length for a, b in zip(shown, copied))
        check(f"fast bake has the legs of the playback bake (IK {state})", knee < 1e-3, f"{knee:.6f}")
        worst = max(
            max(abs(a - b) for a, b in zip(first, second))
            for name in playback for first, second in zip(playback[name], fast[name])
        )
        check(f"fast bake equals playback bake (IK {state})", worst < 1e-2, f"{worst:.5f}")
    check("the takeover is still on after the bakes", evaluator.is_live(model.root))


def repaired(folder):
    model = Fixture(folder, "repaired")
    model.enable()
    job = BakeJob(bpy.context, "PLAYBACK")
    while job.step():
        pass
    job.finish()
    legs = {}
    for frame in range(START, START + 41):
        model.show(frame)
        legs[frame] = model.bones[KNEE].matrix.translation.copy()
    settings = bpy.context.scene.surface_proxy_creator
    settings.physics_repair_start, settings.physics_repair_end = START + 10, START + 20
    model.show(START + 15)
    bpy.context.view_layer.objects.active = model.armature
    bpy.ops.object.mode_set(mode="POSE")
    select_bones(model.armature, (model.bones["飾り"].name,))
    assert bpy.ops.surface_proxy.prepare_mmd_physics_repair_pose() == {"FINISHED"}
    assert bpy.ops.surface_proxy.record_mmd_physics_repair_pose() == {"FINISHED"}
    layer = _repair_layers(model.armature.animation_data.action)[0]
    bpy.ops.object.mode_set(mode="OBJECT")
    job = BakeJob(bpy.context, "REPAIR", repair_layer=layer)
    off, more = 0.0, True
    while more:
        frame = job.steps[job.frame_index][0]
        more = job.step()
        knee = job.work_armature.pose.bones[model.bones[KNEE].name].matrix.translation
        off = max(off, (knee - legs[frame]).length)
    job.finish()
    check("physics repair has the legs of the takeover", off < 1e-3, f"{off:.6f}")


def main():
    mmd_station.register()
    with tempfile.TemporaryDirectory() as directory:
        for run in (first_frame, keeps_action, edits_before, edits_while_on, key_inserted,
                    other_motion, posed_by_hand, keeps_hand_pose, reshaped_model, changed_limits,
                    ik_switched_off, mirrored, bakes, repaired):
            try:
                run(Path(directory))
            except Exception:
                traceback.print_exc()
                FAILURES.append(run.__name__)
            for root in [obj for obj in bpy.data.objects if obj.mmd_type == "ROOT"]:
                evaluator.stop(root)
                for obj in (*root.children_recursive, root):
                    bpy.data.objects.remove(obj, do_unlink=True)
            for action in tuple(bpy.data.actions):
                bpy.data.actions.remove(action)
    assert not FAILURES, FAILURES


main()

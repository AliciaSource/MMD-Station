"""MikuMikuDance's own poses as the input of the physics.

The model's source PMX and the VMD its action was imported from are evaluated by
the native bone evaluator, once per physics step of 1/60 s, the way MikuMikuDance
does it. The bone-following bodies get the resulting matrices unchanged, the
simulated bodies start where MikuMikuDance's reset puts them, and each step's
result is fed back before the next evaluation, because bones below simulated bones
depend on it.

Blender's evaluation of the action, of constraints and of drivers does not enter
the physics in this mode. The evaluator instance belongs to the preview session;
the MMD IK runtime keeps its own.
"""

import ctypes
import hashlib
from pathlib import Path

import numpy as np

from ..mmd_ik_runtime.ffi import NativeBoneSolver
from ..mmd_ik_runtime.vmd_hook import (
    SOURCE_FRAME_KEY,
    SOURCE_SHA256_KEY,
    SOURCE_VMD_KEY,
)
from . import mmd_host
from .ffi import BasisTransform


STEP_SECONDS = 1.0 / 60.0
# MikuMikuDance calls stepSimulation(1 / 60, 10, 1 / 60).
MAX_SUBSTEPS = 10
# While it is not playing, MikuMikuDance resets its physics and steps once per shown
# frame, so the solver's warm-start state is settled on the pose when playback begins.
# A new solver has none. This many reset-and-step rounds before the real reset bring a
# new solver to that state; the recorded captures had eight before their playback.
IDLE_CYCLES = 8
ROW = 12


class MmdPoseSourceError(RuntimeError):
    pass


def _source_motion(armature):
    animation = armature.animation_data
    action = animation.action if animation is not None else None
    if action is None:
        raise MmdPoseSourceError("MMD 姿态来源需要骨架上有 mmd_tools 导入的 VMD 动作")
    source = str(action.get(SOURCE_VMD_KEY, ""))
    if not source:
        raise MmdPoseSourceError(
            "当前动作没有记录源 VMD；请在启用 MMD Station 的情况下重新导入该 VMD"
        )
    path = Path(source)
    if not path.is_file():
        raise MmdPoseSourceError(f"动作记录的源 VMD 不存在：{path}")
    expected = str(action.get(SOURCE_SHA256_KEY, ""))
    if expected and hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise MmdPoseSourceError("动作记录的源 VMD 已被修改；请重新导入该 VMD")
    return path, int(action.get(SOURCE_FRAME_KEY, 1))


def _is_identity(matrix, tolerance=1.0e-7):
    return all(
        abs(matrix[row][column] - (1.0 if row == column else 0.0)) <= tolerance
        for row in range(4)
        for column in range(4)
    )


class MmdPoseSource:
    def __init__(self, session):
        pmx_path = session.source_pmx_path
        indices = session.source_rigid_indices
        if pmx_path is None or any(index is None for index in indices):
            raise MmdPoseSourceError(
                "MMD 姿态来源需要模型的源 PMX，且全部刚体都能在其中找到"
            )
        if not _is_identity(session.armature.matrix_world):
            raise MmdPoseSourceError(
                "MMD 姿态来源要求模型位于世界原点，且骨架对象没有旋转或缩放"
            )
        vmd_path, self.blender_start = _source_motion(session.armature)
        self.pmx_path = Path(pmx_path)
        self.vmd_path = vmd_path
        self.scene = session.scene
        self.evaluator = NativeBoneSolver(self.pmx_path, self.vmd_path)
        self.source_indices = np.asarray(indices, dtype=np.int64)
        self.body_count = len(indices)
        self.kinematic_slots = tuple(
            index for index, mode in enumerate(session.rigid_modes) if mode == 0
        )
        count = self.evaluator.rigid_count
        # Evaluator order: every rigid body of the source PMX.
        self._matrices = (ctypes.c_float * (count * ROW))()
        self._matrix_rows = np.frombuffer(self._matrices, dtype=np.float32).reshape(count, ROW)
        self._feedback = (ctypes.c_float * (count * ROW))()
        self._feedback_rows = np.frombuffer(self._feedback, dtype=np.float32).reshape(count, ROW)
        # Session order: what the solver takes.
        self._targets = (BasisTransform * self.body_count)()
        self._target_rows = np.frombuffer(self._targets, dtype=np.float32).reshape(
            self.body_count, ROW
        )
        self.session = session
        # Where this model's bodies start in the solver; set at every restart.
        self.body_offset = 0
        self.time = None
        self.target_time = None
        self.steps = 0

    def close(self):
        if self.evaluator is not None:
            self.evaluator.close()
            self.evaluator = None

    def aim(self, frame=None):
        """Main thread: remember where the motion is; the next steps end there.
        `frame` is a Blender frame; the scene's own position when omitted."""
        if frame is None:
            scene = self.scene
            frame = float(scene.frame_current) + float(scene.frame_subframe)
        self.target_time = float(frame) - self.blender_start

    def _evaluate(self, time, first):
        evaluator = self.evaluator
        if first:
            evaluator.evaluate(time)
        else:
            evaluator.evaluate_step(time)
        evaluator.rigid_matrices(self._matrices)
        self._target_rows[:] = self._matrix_rows[self.source_indices]
        self.time = time

    def restart(self, solver):
        """MikuMikuDance's physics reset at the current time: a fresh pose, every body
        at rest relative to its bone, no velocity. Main thread."""
        session = self.session
        self.body_offset = session.body_offset
        self.evaluator.reset()
        self.aim(session.pose_frame)
        self._evaluate(self.target_time, first=True)
        self.place(solver)
        self.steps = 0

    def place(self, solver):
        """Every body back on the pose of the last evaluation, at rest."""
        targets = self._targets
        offset = self.body_offset
        for slot in range(self.body_count):
            solver.reset_body_matrix(offset + slot, targets[slot])

    def submit(self, solver, time):
        """Evaluate the pose of one physics step and hand the bone-following bodies
        their matrices."""
        self._evaluate(time, first=False)
        self.resubmit(solver)

    def resubmit(self, solver):
        """The bone-following bodies' matrices of the last evaluation, again."""
        targets = self._targets
        offset = self.body_offset
        for slot in self.kinematic_slots:
            solver.set_body_target_matrix(offset + slot, targets[slot])

    def feed_back(self, rows):
        """`rows`: this model's bodies after the step, session order, 12 floats each."""
        self._feedback_rows[self.source_indices] = rows
        self.evaluator.set_external_rigid_matrices_mmd(self._feedback)
        self.evaluator.commit_external()
        self.steps += 1


def advance(world, step_seconds):
    """Advance a world whose models all use the MMD pose source.

    Runs on the main thread or on the step worker; touches the solver and the
    evaluators only. Returns True when at least one physics step ran.
    """
    world.mmd_time_bank += step_seconds
    count = int(world.mmd_time_bank / STEP_SECONDS + 1.0e-4)
    if count <= 0:
        return False
    world.mmd_time_bank = max(world.mmd_time_bank - count * STEP_SECONDS, 0.0)
    if count > MAX_SUBSTEPS:
        count = MAX_SUBSTEPS
        world.mmd_time_bank = 0.0
    solver = world.solver
    # Each model walks from the time of its last step to where its motion is now.
    plan = [(source, source.time, source.target_time) for source in world.mmd_sources]
    for step in range(1, count + 1):
        for source, begin, target in plan:
            source.submit(
                solver,
                target if step == count else begin + (target - begin) * (step / count),
            )
        _step(world, pull=step == count)
    return True


def _step(world, pull):
    """``pull``: this is the last step of a shown frame. MikuMikuDance puts bodies that
    a joint has lost back then, before the bones follow the bodies."""
    solver = world.solver
    solver.step_raw(STEP_SECONDS, MAX_SUBSTEPS)
    buffer = (
        mmd_host.pull_far_bodies(solver, world.joint_pulls)
        if pull
        else solver.basis_transforms()
    )
    rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, ROW)
    for source in world.mmd_sources:
        source.feed_back(rows[source.body_offset : source.body_offset + source.body_count])


def restart(world):
    """After the world built a new solver: settle it as an idle MikuMikuDance would be,
    reset every model the MikuMikuDance way and take the one step it takes on the
    reset pose. Main thread."""
    world.mmd_time_bank = 0.0
    solver = world.solver
    sources = world.mmd_sources
    for source in sources:
        source.restart(solver)
    for _cycle in range(IDLE_CYCLES):
        for source in sources:
            source.resubmit(solver)
        solver.step_raw(STEP_SECONDS, MAX_SUBSTEPS)
        for source in sources:
            source.place(solver)
    for source in sources:
        source.resubmit(solver)
    _step(world, pull=True)

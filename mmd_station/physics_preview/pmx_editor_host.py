"""PMX Editor 0.2.5.4's way of driving its physics, for the PMX-target solver.

What the editor's motion view (VMDViewForm) does with its physics library
(PmxNLib.dll), read from the editor's own code:

  model set up   TransformPhysics.SetObject: the bodies and joints of the file, the
                 bodies' matrices kept as the initial ones, one step.
  reset          UpdatePhysics_CurrentPose, at the start of a playback: every body
                 goes to  skin * initial  (skin: its bone's transform since the rest
                 pose) and stops; velocities, interpolation state and forces are
                 cleared; five steps in one call.
  every frame    TransformCurrentPhysics: the bone-following bodies go to
                 skin * initial  once, then one step (60 fps) or two (30 fps), each
                 its own call; then PullFarBodys.
  PullFarBodys   for every joint whose translation is locked: when its two bodies
                 are more than their rest distance plus 2 apart, the second body is
                 moved towards the first by the excess and stops.

Simulated bodies are never fitted to their bones; the editor's "fit" only puts the
bone of a body of mode 2 back at its place under its parent, which is what the bone
resolve of this add-on does as well.

This module holds that sequence and nothing of Blender: matrices come in as numpy
arrays, so the same code is replayed against PmxNLib.dll without Blender
(tests/pmx_editor_host_parity.py).

Spaces: "solver space" is the PMX file's (Y up, file units); rows are a body's
position followed by its rotation matrix row by row, as the solver hands them out.
"""

import numpy as np


# PmxNLib steps by this much; its GetFps() reports the reciprocal, 59.999996.
STEP_SECONDS = float(np.float32(1.0 / 60.0))
# PmxNLib calls stepSimulation(steps * step, 10, step).
MAX_SUBSTEPS = 10
# VMDViewForm.PhysicsPassFrameCount.
RESET_STEPS = 5
# TransformPhysics.FarDistance.
FAR_DISTANCE = np.float32(2.0)
ROW = 12


def step_seconds(steps):
    """The time PmxNLib's Step(steps) hands to Bullet: a single-precision product."""
    return float(np.float32(steps) * np.float32(STEP_SECONDS))


def _length(vector):
    # SlimDX Vector3.Length / Distance: single-precision components, their squares
    # summed in double precision in this order, one square root, rounded to single.
    x, y, z = (float(value) for value in vector)
    return np.float32(np.sqrt((x * x + y * y) + z * z))


def locked_joints(body_positions, joints):
    """TransformPhysics.CreateBodyDiffer for the joints PullFarBodys acts on.

    ``body_positions``: (bodies, 3) file positions. ``joints``: one
    ``(kind, body_a, body_b, position, linear_lower, linear_upper)`` per joint, file
    values, bodies as stored (may be out of range). Returns the first bodies, the
    second bodies and the rest distances of the joints whose translation is locked,
    in file order.
    """
    positions = np.asarray(body_positions, dtype=np.float32).reshape(-1, 3)
    count = len(positions)
    first, second, rest = [], [], []
    for kind, body_a, body_b, position, lower, upper in joints:
        if not (0 <= body_a < count and 0 <= body_b < count):
            continue
        if kind in (0, 1):
            locked = all(value == 0.0 for value in (*lower, *upper))
        elif kind == 4:
            locked = lower[0] == 0.0 and upper[0] == 0.0
        else:
            locked = kind in (2, 3, 5)
        if not locked:
            continue
        point = np.asarray(position, dtype=np.float32)
        first.append(body_a)
        second.append(body_b)
        rest.append(_length(positions[body_a] - point) + _length(positions[body_b] - point))
    return (
        np.asarray(first, dtype=np.int64),
        np.asarray(second, dtype=np.int64),
        np.asarray(rest, dtype=np.float32),
    )


def solver_basis(import_scale):
    """Blender world space to solver space and back, as 4x4 matrices."""
    scale = 1.0 / float(import_scale)
    to_solver = np.array(
        [
            [scale, 0.0, 0.0, 0.0],
            [0.0, 0.0, scale, 0.0],
            [0.0, scale, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    return to_solver, np.linalg.inv(to_solver)


def skins(pose, bone_indices, armature_world, rest_world_inverse, to_solver, from_solver):
    """Each listed bone's transform since the rest pose, in solver space.

    ``pose``: armature-space pose matrices; ``rest_world_inverse``: per listed bone,
    the inverse of its rest matrix in world space as it was when the world was built.
    """
    world = armature_world @ pose[bone_indices]
    return to_solver @ (world @ rest_world_inverse) @ from_solver


def placed_rows(initial_rows, skin, output):
    """``skin * initial`` for every body, written to ``output`` in single precision."""
    initial = initial_rows.astype(np.float64)
    rotation = skin[:, :3, :3]
    output[:, :3] = np.einsum("nij,nj->ni", rotation, initial[:, :3]) + skin[:, :3, 3]
    output[:, 3:] = (rotation @ initial[:, 3:].reshape(-1, 3, 3)).reshape(-1, 9)


def _quaternions(basis):
    """(n, 3, 3) rotation matrices as (n, 4) wxyz quaternions."""
    m = basis
    trace = m[:, 0, 0] + m[:, 1, 1] + m[:, 2, 2]
    candidates = np.empty((len(m), 4, 4), dtype=np.float64)
    candidates[:, 0] = np.stack(
        (trace + 1.0, m[:, 2, 1] - m[:, 1, 2], m[:, 0, 2] - m[:, 2, 0], m[:, 1, 0] - m[:, 0, 1]), axis=1)
    candidates[:, 1] = np.stack(
        (m[:, 2, 1] - m[:, 1, 2], 1.0 + m[:, 0, 0] - m[:, 1, 1] - m[:, 2, 2],
         m[:, 0, 1] + m[:, 1, 0], m[:, 0, 2] + m[:, 2, 0]), axis=1)
    candidates[:, 2] = np.stack(
        (m[:, 0, 2] - m[:, 2, 0], m[:, 0, 1] + m[:, 1, 0],
         1.0 - m[:, 0, 0] + m[:, 1, 1] - m[:, 2, 2], m[:, 1, 2] + m[:, 2, 1]), axis=1)
    candidates[:, 3] = np.stack(
        (m[:, 1, 0] - m[:, 0, 1], m[:, 0, 2] + m[:, 2, 0],
         m[:, 1, 2] + m[:, 2, 1], 1.0 - m[:, 0, 0] - m[:, 1, 1] + m[:, 2, 2]), axis=1)
    best = np.argmax(np.stack((trace, m[:, 0, 0], m[:, 1, 1], m[:, 2, 2]), axis=1), axis=1)
    result = candidates[np.arange(len(m)), best]
    return result / np.linalg.norm(result, axis=1, keepdims=True)


def _rotations(quaternions):
    """(n, 4) wxyz quaternions as (n, 3, 3) rotation matrices."""
    w, x, y, z = (quaternions[:, index] for index in range(4))
    result = np.empty((len(quaternions), 3, 3), dtype=np.float64)
    result[:, 0, 0] = 1.0 - 2.0 * (y * y + z * z)
    result[:, 0, 1] = 2.0 * (x * y - z * w)
    result[:, 0, 2] = 2.0 * (x * z + y * w)
    result[:, 1, 0] = 2.0 * (x * y + z * w)
    result[:, 1, 1] = 1.0 - 2.0 * (x * x + z * z)
    result[:, 1, 2] = 2.0 * (y * z - x * w)
    result[:, 2, 0] = 2.0 * (x * z - y * w)
    result[:, 2, 1] = 2.0 * (y * z + x * w)
    result[:, 2, 2] = 1.0 - 2.0 * (x * x + y * y)
    return result


def blended_rows(previous, goal, factor):
    """Rows ``factor`` of the way from ``previous`` to ``goal``: positions on the
    straight line, rotations along the shorter turn. A row that did not change keeps
    exactly its values; at ``factor`` 1 the rows are ``goal``."""
    if factor >= 1.0:
        return goal
    first = previous.astype(np.float64)
    second = goal.astype(np.float64)
    rows = first + (second - first) * factor
    start = _quaternions(first[:, 3:].reshape(-1, 3, 3))
    end = _quaternions(second[:, 3:].reshape(-1, 3, 3))
    end = np.where((start * end).sum(axis=1)[:, np.newaxis] < 0.0, -end, end)
    turn = start + (end - start) * factor
    turn /= np.linalg.norm(turn, axis=1, keepdims=True)
    rows[:, 3:] = _rotations(turn).reshape(-1, 9)
    rows = rows.astype(np.float32)
    still = (previous == goal).all(axis=1)
    rows[still] = goal[still]
    return rows


class EditorModel:
    """One model's bodies inside a solver that is driven the editor's way."""

    def __init__(self, modes, locked):
        self.modes = np.asarray(modes, dtype=np.int64)
        self.body_count = len(self.modes)
        self.static_slots = np.flatnonzero(self.modes == 0)
        self.locked = locked
        self.body_offset = 0
        self.initial_rows = None
        self.targets = None
        self.target_rows = None
        # Where the bone-following bodies were put for the last step that ran.
        self.applied_rows = None
        self._blend = None
        self._blend_rows = None
        self.pulled = 0

    def bind(self, solver, body_offset):
        """Right after the solver was created: keep the bodies' initial matrices."""
        buffer = solver.basis_transforms()
        rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, ROW)
        self.body_offset = body_offset
        self.initial_rows = rows[body_offset:body_offset + self.body_count].copy()
        self.targets = (buffer._type_ * self.body_count)()
        self.target_rows = np.frombuffer(self.targets, dtype=np.float32).reshape(-1, ROW)
        self.target_rows[:] = self.initial_rows
        self.applied_rows = self.initial_rows[self.static_slots].copy()
        self._blend = (buffer._type_ * len(self.static_slots))()
        self._blend_rows = np.frombuffer(self._blend, dtype=np.float32).reshape(-1, ROW)
        self.pulled = 0

    def place_all(self, solver):
        """SetData1 for every body, as the reset does."""
        offset = self.body_offset
        targets = self.targets
        for slot in range(self.body_count):
            solver.place_body_matrix(offset + slot, targets[slot], True)

    def clear_motion(self, solver):
        """SetData1C(body, true) for every body."""
        offset = self.body_offset
        for slot in range(self.body_count):
            solver.clear_body_motion(offset + slot)

    def place_static(self, solver):
        """SetData1 for the bone-following bodies, as every frame does."""
        offset = self.body_offset
        targets = self.targets
        for slot in self.static_slots:
            solver.place_body_matrix(offset + int(slot), targets[slot], True)

    def place_static_between(self, solver, factor):
        """The bone-following bodies ``factor`` of the way from where the last step
        had them to their targets."""
        self._blend_rows[:] = blended_rows(
            self.applied_rows, self.target_rows[self.static_slots], factor
        )
        offset = self.body_offset
        blend = self._blend
        for position, slot in enumerate(self.static_slots):
            solver.place_body_matrix(offset + int(slot), blend[position], True)

    def remember_applied(self):
        self.applied_rows = self.target_rows[self.static_slots].copy()

    def pull_far_bodies(self, solver):
        """TransformPhysics.PullFarBodys. Returns how many bodies were moved."""
        first, second, rest = self.locked
        if not len(first):
            return 0
        buffer = solver.basis_transforms()
        offset = self.body_offset
        rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, ROW)[
            offset:offset + self.body_count
        ]
        difference = (rows[first, :3] - rows[second, :3]).astype(np.float64)
        squares = difference * difference
        distance = np.sqrt((squares[:, 0] + squares[:, 1]) + squares[:, 2])
        excess = distance.astype(np.float32) - rest
        if not (excess > FAR_DISTANCE).any():
            return 0
        # A moved body changes the distances of the joints after it: one at a time.
        pulled = 0
        for index in range(len(first)):
            body = int(second[index])
            difference = rows[first[index], :3] - rows[body, :3]
            length = _length(difference)
            excess = np.float32(length - rest[index])
            if not excess > FAR_DISTANCE:
                continue
            if length != 0.0:
                difference = difference * (np.float32(1.0) / length)
            rows[body, :3] = rows[body, :3] + difference * excess
            solver.place_body_matrix(offset + body, buffer[offset + body], True)
            pulled += 1
        self.pulled += pulled
        return pulled


def set_up(solver):
    """The step TransformPhysics.SetObject takes after it has created the model."""
    solver.step_raw(step_seconds(1), MAX_SUBSTEPS)


def reset(solver, models):
    """The motion view's reset. Every model's ``target_rows`` must hold its bodies'
    ``skin * initial`` for the pose the playback starts from."""
    for model in models:
        model.place_all(solver)
    # NormalizeJoint, which the editor calls here, only recomputes the joints'
    # cached frames from identity body transforms; the next step computes them from
    # the bodies again before anything reads them.
    for model in models:
        model.clear_motion(solver)
    solver.step_raw(step_seconds(RESET_STEPS), MAX_SUBSTEPS)
    for model in models:
        model.remember_applied()


def tick(solver, models, steps, spread=False):
    """The steps of one frame and the pull. The bone-following bodies' targets were
    written before (``place_static``), which is the editor's way: all of the frame's
    movement in its first step.

    ``spread``: walk the bone-following bodies evenly over the steps instead. For a
    pose edited by hand while nothing plays: the editor redraws, and moves them, once
    per step then, and a slower host has to make up several steps at a time.
    """
    for step in range(1, steps + 1):
        if spread and steps > 1:
            for model in models:
                model.place_static_between(solver, step / steps)
        solver.step_raw(step_seconds(1), MAX_SUBSTEPS)
    for model in models:
        model.remember_applied()
        model.pull_far_bodies(solver)


def advance(world, seconds, spread=False):
    """Advance a world that is driven the editor's way by ``seconds`` of scene time.

    The editor knows two rates, one step a frame at 60 fps and two at 30; other
    rates take as many whole steps as their time holds. Runs on the main thread or
    on the step worker; touches the solver and the models' arrays only. Returns True
    when at least one step ran. ``spread`` as for ``tick``.
    """
    world.editor_time_bank += seconds
    steps = int(world.editor_time_bank / STEP_SECONDS + 1.0e-4)
    if steps <= 0:
        return False
    world.editor_time_bank = max(world.editor_time_bank - steps * STEP_SECONDS, 0.0)
    if steps > world.editor_max_steps:
        steps = world.editor_max_steps
        world.editor_time_bank = 0.0
    tick(world.solver, world.editor_models, steps, spread)
    return True

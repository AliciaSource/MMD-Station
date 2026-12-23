"""What MikuMikuDance does to its bodies after the physics steps of a shown frame.

Read from MikuMikuDance 9.32 x64 (addresses relative to the image base):

  0x2c849   the main loop, behind the frame's stepSimulation calls (0x2c79a and
            0x2c7c1), calls 0xc3470 once for every model.
  0xc3470   for every joint in file order, whatever its limits: when the origins of
            its two bodies are 2 or more farther apart than the joint allows, the
            second body goes back on the line between them to the allowed distance,
            keeps its rotation and loses its velocities. The joints after it see the
            moved body. The bones follow the bodies only after that.
  0xb1b81   the PMX loader: the allowed distance is what the two bodies are away from
  0xb1c4a   the joint, plus the length of the larger translation limit of each axis.

PMX Editor's PullFarBodys (pmx_editor_host) is a different rule: it leaves out the
joints that can translate.

This module holds that rule and nothing of Blender. Lengths are PMX file units, in
single precision and in MikuMikuDance's order of operations; rows are a body's
position followed by its rotation matrix row by row, as the solver hands them out.
"""

import numpy as np


FAR_DISTANCE = np.float32(2.0)
ROW = 12


def _lengths(vectors):
    squares = vectors * vectors
    return np.sqrt((squares[:, 0] + squares[:, 1]) + squares[:, 2])


def _vectors(items):
    return np.array([(v.x, v.y, v.z) for v in items], dtype=np.float32).reshape(-1, 3)


class JointPull:
    """The rule for one model. ``offset``: its first body in the solver."""

    def __init__(self, body_descs, joint_descs, offset=0):
        self.offset = offset
        self.body_count = len(body_descs)
        self.simulated = np.array([desc.mode != 0 for desc in body_descs], dtype=bool)
        self.first = np.array([desc.body_a for desc in joint_descs], dtype=np.intp)
        self.second = np.array([desc.body_b for desc in joint_descs], dtype=np.intp)
        bodies = _vectors(desc.transform.position for desc in body_descs)
        joints = _vectors(desc.transform.position for desc in joint_descs)
        travel = np.maximum(
            np.abs(_vectors(desc.linear_lower for desc in joint_descs)),
            np.abs(_vectors(desc.linear_upper for desc in joint_descs)),
        )
        self.allowed = (
            _lengths(joints - bodies[self.first]) + _lengths(joints - bodies[self.second])
        ) + _lengths(travel)
        self.pulled = 0

    def _distances(self, rows, joints=slice(None)):
        return _lengths(rows[self.first[joints], :3] - rows[self.second[joints], :3])

    def apply(self, solver, buffer):
        """``buffer``: the solver's basis_transforms() after the steps; the bodies moved
        here are moved in it too. Returns how many times a body was moved."""
        rows = np.frombuffer(buffer, dtype=np.float32).reshape(-1, ROW)[
            self.offset:self.offset + self.body_count
        ]
        distance = self._distances(rows)
        far = distance - self.allowed >= FAR_DISTANCE
        moved = []
        joint = 0
        while True:
            following = np.flatnonzero(far[joint:])
            if not len(following):
                break
            joint += int(following[0])
            anchor, body = self.first[joint], self.second[joint]
            rows[body, :3] = rows[anchor, :3] + (rows[body, :3] - rows[anchor, :3]) * (
                self.allowed[joint] / distance[joint]
            )
            moved.append(int(body))
            touched = np.flatnonzero((self.first == body) | (self.second == body))
            distance[touched] = self._distances(rows, touched)
            far[touched] = distance[touched] - self.allowed[touched] >= FAR_DISTANCE
            joint += 1
        # The next step takes a bone-following body from its bone again.
        for body in dict.fromkeys(moved):
            if self.simulated[body]:
                solver.reset_body_matrix(self.offset + body, buffer[self.offset + body])
        self.pulled += len(moved)
        return len(moved)


def pull_far_bodies(solver, pulls):
    """Once per shown frame, behind its last physics step. Returns the solver's bodies
    as they are then."""
    buffer = solver.basis_transforms()
    for pull in pulls:
        pull.apply(solver, buffer)
    return buffer

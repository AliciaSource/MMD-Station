"""Whole-armature pose math on numpy buffers.

Shared by the Blender write-back path and the fast presenter: one bulk read of
the pose, one batched hierarchy resolve, one bulk write.  Matrices are row-major
(math convention) float64 arrays in armature space.
"""

import numpy as np
from mathutils import Euler, Matrix


def _from_rna(buffer, count):
    # RNA flattens matrices column by column.
    return buffer.reshape(count, 4, 4).transpose(0, 2, 1).astype(np.float64)


def read_pose_matrices(pose_bones):
    count = len(pose_bones)
    buffer = np.empty(count * 16, dtype=np.float32)
    pose_bones.foreach_get("matrix", buffer)
    return _from_rna(buffer, count)


def read_basis_matrices(pose_bones):
    count = len(pose_bones)
    buffer = np.empty(count * 16, dtype=np.float32)
    pose_bones.foreach_get("matrix_basis", buffer)
    return _from_rna(buffer, count)


def read_basis_raw(pose_bones):
    """Exact float32 basis rows, for change detection only."""
    buffer = np.empty(len(pose_bones) * 16, dtype=np.float32)
    pose_bones.foreach_get("matrix_basis", buffer)
    return buffer.reshape(-1, 16)


def to_blender_matrix(matrix):
    return Matrix(matrix.tolist())


def from_blender_matrix(matrix):
    return np.array(matrix, dtype=np.float64)


def quaternions_to_matrices(quaternions):
    """(K, 4) xyzw quaternions to (K, 3, 3) rotation matrices."""
    x, y, z, w = (quaternions[:, index] for index in range(4))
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


def matrices_to_quaternions(rotations):
    """(K, 3, 3) rotation matrices to (K, 4) wxyz quaternions with w >= 0."""
    m = rotations
    trace = m[:, 0, 0] + m[:, 1, 1] + m[:, 2, 2]
    candidates = np.empty((len(m), 4, 4), dtype=np.float64)
    candidates[:, 0] = np.stack(
        (trace + 1.0, m[:, 2, 1] - m[:, 1, 2], m[:, 0, 2] - m[:, 2, 0], m[:, 1, 0] - m[:, 0, 1]),
        axis=1,
    )
    candidates[:, 1] = np.stack(
        (m[:, 2, 1] - m[:, 1, 2], 1.0 + m[:, 0, 0] - m[:, 1, 1] - m[:, 2, 2],
         m[:, 0, 1] + m[:, 1, 0], m[:, 0, 2] + m[:, 2, 0]),
        axis=1,
    )
    candidates[:, 2] = np.stack(
        (m[:, 0, 2] - m[:, 2, 0], m[:, 0, 1] + m[:, 1, 0],
         1.0 - m[:, 0, 0] + m[:, 1, 1] - m[:, 2, 2], m[:, 1, 2] + m[:, 2, 1]),
        axis=1,
    )
    candidates[:, 3] = np.stack(
        (m[:, 1, 0] - m[:, 0, 1], m[:, 0, 2] + m[:, 2, 0],
         m[:, 1, 2] + m[:, 2, 1], 1.0 - m[:, 0, 0] - m[:, 1, 1] + m[:, 2, 2]),
        axis=1,
    )
    # The branch with the largest diagonal term is the numerically stable one.
    scores = np.stack((trace, m[:, 0, 0], m[:, 1, 1], m[:, 2, 2]), axis=1)
    best = np.argmax(scores, axis=1)
    quaternions = candidates[np.arange(len(m)), best]
    quaternions /= np.linalg.norm(quaternions, axis=1, keepdims=True)
    quaternions[quaternions[:, 0] < 0.0] *= -1.0
    return quaternions


def decompose(matrices):
    """(K, 4, 4) to location (K, 3), wxyz quaternion (K, 4), scale (K, 3).

    Returns ``valid`` False where the matrix mirrors or collapses an axis; those
    rows need the generic per-bone path.
    """
    location = matrices[:, :3, 3].copy()
    basis = matrices[:, :3, :3]
    scale = np.linalg.norm(basis, axis=1)
    valid = (scale > 1.0e-12).all(axis=1)
    safe_scale = np.where(scale > 1.0e-12, scale, 1.0)
    rotation = basis / safe_scale[:, np.newaxis, :]
    valid &= np.linalg.det(rotation) > 0.0
    return location, matrices_to_quaternions(rotation), scale, valid


def compose(location, quaternions, scale):
    """Inverse of ``decompose``: wxyz quaternions back to (K, 4, 4) matrices."""
    matrices = np.zeros((len(location), 4, 4), dtype=np.float64)
    rotation = quaternions_to_matrices(quaternions[:, [1, 2, 3, 0]])
    matrices[:, :3, :3] = rotation * scale[:, np.newaxis, :]
    matrices[:, :3, 3] = location
    matrices[:, 3, 3] = 1.0
    return matrices


def interpolate_poses(first, second, factor):
    """Blend two pose buffers bone by bone: linear location and scale, nlerp rotation."""
    if factor <= 0.0:
        return first.copy()
    if factor >= 1.0:
        return second.copy()
    location_a, rotation_a, scale_a, valid_a = decompose(first)
    location_b, rotation_b, scale_b, valid_b = decompose(second)
    rotation_b = np.where(
        (np.einsum("ij,ij->i", rotation_a, rotation_b) < 0.0)[:, np.newaxis],
        -rotation_b,
        rotation_b,
    )
    rotation = rotation_a + (rotation_b - rotation_a) * factor
    rotation /= np.linalg.norm(rotation, axis=1, keepdims=True)
    result = compose(
        location_a + (location_b - location_a) * factor,
        rotation,
        scale_a + (scale_b - scale_a) * factor,
    )
    # Mirrored or collapsed bones cannot be decomposed; they switch at the midpoint.
    broken = ~(valid_a & valid_b)
    if broken.any():
        result[broken] = (first if factor < 0.5 else second)[broken]
    return result


class PoseLayout:
    """Static hierarchy tables of one armature, indexed like ``pose.bones``."""

    def __init__(self, armature):
        pose_bones = armature.pose.bones
        self.count = len(pose_bones)
        self.names = tuple(pose_bone.name for pose_bone in pose_bones)
        self.index = {name: index for index, name in enumerate(self.names)}
        self.parent = np.full(self.count, -1, dtype=np.int64)
        self.rest = np.empty((self.count, 4, 4), dtype=np.float64)
        self.plain = np.zeros(self.count, dtype=bool)
        self.quaternion = np.zeros(self.count, dtype=bool)
        for index, pose_bone in enumerate(pose_bones):
            bone = pose_bone.bone
            if pose_bone.parent is not None:
                self.parent[index] = self.index[pose_bone.parent.name]
            self.rest[index] = np.array(bone.matrix_local, dtype=np.float64)
            # Only this combination follows pose = parent_pose @ rest_local @ basis.
            self.plain[index] = (
                bone.use_inherit_rotation
                and bone.inherit_scale == "FULL"
                and bone.use_local_location
            )
            self.quaternion[index] = pose_bone.rotation_mode == "QUATERNION"
        has_parent = self.parent >= 0
        self.rest_local = self.rest.copy()
        self.rest_local[has_parent] = (
            np.linalg.inv(self.rest[self.parent[has_parent]]) @ self.rest[has_parent]
        )
        self.depth = np.zeros(self.count, dtype=np.int64)
        for index in range(self.count):
            depth = 0
            parent = self.parent[index]
            while parent >= 0:
                depth += 1
                parent = self.parent[parent]
            self.depth[index] = depth

    def indices(self, names):
        return np.array([self.index[name] for name in names], dtype=np.int64)

    def closure(self, indices):
        """The given bones plus all their ancestors."""
        members = np.zeros(self.count, dtype=bool)
        for index in indices:
            while index >= 0 and not members[index]:
                members[index] = True
                index = self.parent[index]
        return members

    def descendants(self, indices):
        """The given bones plus everything parented below them."""
        members = np.zeros(self.count, dtype=bool)
        members[indices] = True
        for level in self.levels(np.ones(self.count, dtype=bool)):
            parents = self.parent[level]
            inherited = level[(parents >= 0) & members[np.maximum(parents, 0)]]
            members[inherited] = True
        return members

    def levels(self, members):
        """Index arrays of ``members`` grouped by hierarchy depth, shallowest first."""
        indices = np.flatnonzero(members)
        if not len(indices):
            return ()
        depths = self.depth[indices]
        return tuple(
            indices[depths == depth] for depth in range(int(depths.max()) + 1)
            if (depths == depth).any()
        )


def _generic_local_to_pose(layout, pose_bones, index, matrix, parent_pose, invert):
    bone = pose_bones[int(index)].bone
    parent = int(layout.parent[index])
    if parent < 0:
        result = bone.convert_local_to_pose(
            to_blender_matrix(matrix), bone.matrix_local, invert=invert
        )
    else:
        result = bone.convert_local_to_pose(
            to_blender_matrix(matrix),
            bone.matrix_local,
            parent_matrix=to_blender_matrix(parent_pose),
            parent_matrix_local=pose_bones[parent].bone.matrix_local,
            invert=invert,
        )
    return from_blender_matrix(result)


def reconstruct_authored(layout, pose, basis, levels, pose_bones):
    """Replace the bones in ``levels`` by plain FK from their authored basis.

    Constraints on those bones are ignored, like MMD ignores anything that is not
    part of its own bone evaluation.
    """
    for level in levels:
        parents = layout.parent[level]
        rooted = parents < 0
        local = layout.rest_local[level] @ basis[level]
        resolved = local.copy()
        if (~rooted).any():
            resolved[~rooted] = pose[parents[~rooted]] @ local[~rooted]
        for slot in np.flatnonzero(~layout.plain[level]):
            index = level[slot]
            parent = parents[slot]
            resolved[slot] = _generic_local_to_pose(
                layout, pose_bones, index, basis[index],
                pose[parent] if parent >= 0 else None, False,
            )
        pose[level] = resolved
    return pose


class AppendFollowers:
    """The bones that take the rotation or movement of a physics bone by an append
    transform. Blender evaluates mmd_tools' constraints for them; a pose that is
    resolved without Blender needs the same."""

    def __init__(self, layout, pose_bones, driver_indices):
        moved = {int(index) for index in driver_indices}
        sources = {}
        for index, pose_bone in enumerate(pose_bones):
            if index in moved:
                continue
            rotation, location = (
                pose_bone.constraints.get(name)
                for name in ("mmd_additional_rotation", "mmd_additional_location")
            )
            rotation = None if rotation is None or rotation.mute else rotation
            location = None if location is None or location.mute else location
            if rotation is None and location is None:
                continue
            source = layout.index.get(pose_bone.mmd_bone.additional_transform_bone)
            # mmd_tools reads the source through a pair of helper bones when the axes
            # of the two bones differ: one below the source, one next to it.
            target = layout.index.get((rotation or location).subtarget)
            if source is None or target is None:
                continue
            dummy = layout.index.get("_dummy_" + pose_bone.name)
            sources[index] = (
                source, target, target if target == source else dummy,
                float(pose_bone.mmd_bone.additional_transform_influence),
                rotation is not None, location is not None,
            )
        self.plan = []
        while True:
            # A bone comes after the one it follows.
            ready = [index for index, item in sources.items() if item[0] in moved]
            if not ready:
                break
            for index in ready:
                _source, target, shown, influence, rotates, moves = sources.pop(index)
                parent = int(layout.parent[target])
                self.plan.append((
                    index,
                    np.flatnonzero(layout.descendants([index])),
                    int(layout.parent[index]), layout.rest_local[index][:3, :3],
                    parent, np.linalg.inv(layout.rest_local[target]), shown,
                    influence, rotates, moves,
                ))
                moved.add(index)

    def apply(self, resolved, animation):
        """Put into ``resolved`` what the bones follow there instead of what they
        follow in ``animation``. Everything below them goes along."""
        for (
            index, carried, owner_parent, owner_rest,
            parent, rest_inverse, shown, influence, rotates, moves,
        ) in self.plan:
            before, after = (
                rest_inverse
                @ (np.linalg.inv(pose[parent]) @ pose[shown] if parent >= 0 else pose[shown])
                for pose in (animation, resolved)
            )
            placed = resolved[index].copy()
            if rotates:
                placed[:3, :3] = (
                    placed[:3, :3]
                    @ _appended_rotation(before, influence).T
                    @ _appended_rotation(after, influence)
                )
            if moves:
                offset = owner_rest @ (influence * (after[:3, 3] - before[:3, 3]))
                if owner_parent >= 0:
                    offset = resolved[owner_parent][:3, :3] @ offset
                placed[:3, 3] += offset
            resolved[carried] = (placed @ np.linalg.inv(resolved[index])) @ resolved[carried]


def _appended_rotation(local, influence):
    """What mmd_tools' constraint makes of the source's rotation: its Euler angles
    times the influence."""
    euler = to_blender_matrix(local).to_euler("ZYX" if influence < 0 else "XYZ")
    return from_blender_matrix(
        Euler([angle * influence for angle in euler], "XYZ").to_matrix()
    )


class PhysicsResolve:
    """Hierarchy resolve of physics results for a fixed set of driver bones."""

    def __init__(self, layout, driver_indices, driver_modes, members=None, followers=None):
        self.layout = layout
        self.driver_indices = np.asarray(driver_indices, dtype=np.int64)
        self.driver_modes = np.asarray(driver_modes, dtype=np.int64)
        self.followers = followers
        self.members = layout.closure(self.driver_indices) if members is None else members
        self.levels = layout.levels(self.members)
        slot = np.full(layout.count, -1, dtype=np.int64)
        slot[self.driver_indices] = np.arange(len(self.driver_indices))
        self._level_plan = []
        for level in self.levels:
            parents = layout.parent[level]
            slots = slot[level]
            driven = slots >= 0
            rotation_only = np.zeros(len(level), dtype=bool)
            rotation_only[driven] = self.driver_modes[slots[driven]] == 2
            self._level_plan.append(
                (level, parents, parents >= 0, slots, driven & ~rotation_only, rotation_only)
            )
        member_parents = layout.parent[np.flatnonzero(self.members)]
        self._inverse_rows = np.unique(member_parents[member_parents >= 0])
        parents = layout.parent[self.driver_indices]
        self._driver_parent = parents
        self._driver_rooted = parents < 0

    def resolve(self, animation, physics):
        """Final pose of ``members``; other rows are returned as in ``animation``.

        ``physics`` holds one armature-space matrix per driver bone.
        """
        layout = self.layout
        resolved = animation.copy()
        animation_inverse = None
        for level, parents, parented, slots, full, rotation_only in self._level_plan:
            if parented.any():
                if animation_inverse is None:
                    animation_inverse = np.empty_like(animation)
                    animation_inverse[self._inverse_rows] = np.linalg.inv(
                        animation[self._inverse_rows]
                    )
                targets = level[parented]
                sources = parents[parented]
                resolved[targets] = (
                    resolved[sources] @ (animation_inverse[sources] @ animation[targets])
                )
            if full.any():
                resolved[level[full]] = physics[slots[full]]
            if rotation_only.any():
                targets = level[rotation_only]
                inherited = resolved[targets]
                rotation = physics[slots[rotation_only]][:, :3, :3]
                rotation = rotation / np.linalg.norm(rotation, axis=1)[:, np.newaxis, :]
                scale = np.linalg.norm(inherited[:, :3, :3], axis=1)
                inherited[:, :3, :3] = rotation * scale[:, np.newaxis, :]
                resolved[targets] = inherited
        if self.followers is not None:
            self.followers.apply(resolved, animation)
        return resolved

    def driver_locals(self, resolved):
        """Every driver bone's resolved matrix relative to its resolved parent; a
        driver without a parent keeps its armature-space matrix."""
        indices = self.driver_indices
        local = resolved[indices].copy()
        parented = ~self._driver_rooted
        if parented.any():
            local[parented] = (
                np.linalg.inv(resolved[self._driver_parent[parented]])
                @ resolved[indices[parented]]
            )
        return local

    def resolve_relative(self, animation, driver_locals):
        """Final pose of ``members`` for physics results given relative to each
        driver's parent (``driver_locals``): results solved on an older pose, carried
        onto ``animation`` without tearing the driven bones off their parents."""
        resolved = animation.copy()
        animation_inverse = None
        for level, parents, parented, slots, full, rotation_only in self._level_plan:
            if parented.any():
                if animation_inverse is None:
                    animation_inverse = np.empty_like(animation)
                    animation_inverse[self._inverse_rows] = np.linalg.inv(
                        animation[self._inverse_rows]
                    )
                targets = level[parented]
                sources = parents[parented]
                resolved[targets] = (
                    resolved[sources] @ (animation_inverse[sources] @ animation[targets])
                )
            driven = full | rotation_only
            if driven.any():
                local = driver_locals[slots[driven]]
                rooted = parents[driven] < 0
                placed = local.copy()
                if (~rooted).any():
                    placed[~rooted] = resolved[parents[driven][~rooted]] @ local[~rooted]
                resolved[level[driven]] = placed
        if self.followers is not None:
            self.followers.apply(resolved, animation)
        return resolved

    def driver_basis(self, resolved, pose_bones):
        """``matrix_basis`` of every driver bone for the resolved pose."""
        layout = self.layout
        indices = self.driver_indices
        parent_pose = np.empty((len(indices), 4, 4), dtype=np.float64)
        parent_pose[:] = np.identity(4)
        parented = ~self._driver_rooted
        parent_pose[parented] = resolved[self._driver_parent[parented]]
        frame = parent_pose @ layout.rest_local[indices]
        basis = np.linalg.inv(frame) @ resolved[indices]
        for slot in np.flatnonzero(~layout.plain[indices]):
            index = indices[slot]
            parent = self._driver_parent[slot]
            basis[slot] = _generic_local_to_pose(
                layout, pose_bones, index, resolved[index],
                resolved[parent] if parent >= 0 else None, True,
            )
        return basis


class BulkPoseWriter:
    """Writes location / rotation / scale of chosen bones in three RNA calls."""

    def __init__(self, layout, indices):
        self.layout = layout
        self.indices = np.asarray(indices, dtype=np.int64)
        self.bulk = layout.quaternion[self.indices].copy()
        count = layout.count
        self._location = np.empty(count * 3, dtype=np.float32)
        self._rotation = np.empty(count * 4, dtype=np.float32)
        self._scale = np.empty(count * 3, dtype=np.float32)

    def _read(self, pose_bones):
        pose_bones.foreach_get("location", self._location)
        pose_bones.foreach_get("rotation_quaternion", self._rotation)
        pose_bones.foreach_get("scale", self._scale)

    def _commit(self, armature):
        pose_bones = armature.pose.bones
        pose_bones.foreach_set("location", self._location)
        pose_bones.foreach_set("rotation_quaternion", self._rotation)
        pose_bones.foreach_set("scale", self._scale)
        armature.update_tag(refresh={"DATA"})

    def capture_channels(self, pose_bones):
        """Exact channel values of every bone, for a later ``restore_channels``."""
        self._read(pose_bones)
        return self._location.copy(), self._rotation.copy(), self._scale.copy()

    def write_basis(self, armature, basis):
        """One ``matrix_basis`` row per bone of ``indices``."""
        pose_bones = armature.pose.bones
        location, rotation, scale, valid = decompose(basis)
        take = self.bulk & valid
        if take.any():
            # Rows of bones that are not ours are written back unchanged.
            self._read(pose_bones)
            targets = self.indices[take]
            self._location.reshape(-1, 3)[targets] = location[take]
            self._rotation.reshape(-1, 4)[targets] = rotation[take]
            self._scale.reshape(-1, 3)[targets] = scale[take]
            self._commit(armature)
        for slot in np.flatnonzero(~take):
            pose_bones[int(self.indices[slot])].matrix_basis = to_blender_matrix(basis[slot])

    def restore_channels(self, armature, channels, fallback):
        """Put back captured channels of ``indices``; ``fallback(index)`` gives the
        ``matrix_basis`` of bones that are not in quaternion mode."""
        pose_bones = armature.pose.bones
        location, rotation, scale = channels
        if self.bulk.any():
            self._read(pose_bones)
            targets = self.indices[self.bulk]
            self._location.reshape(-1, 3)[targets] = location.reshape(-1, 3)[targets]
            self._rotation.reshape(-1, 4)[targets] = rotation.reshape(-1, 4)[targets]
            self._scale.reshape(-1, 3)[targets] = scale.reshape(-1, 3)[targets]
            self._commit(armature)
        for slot in np.flatnonzero(~self.bulk):
            index = int(self.indices[slot])
            pose_bones[index].matrix_basis = fallback(index)

from collections.abc import Mapping

import numpy as np

from . import pose_math


class PoseView(Mapping):
    """Read-only name -> Matrix view of selected rows of a pose buffer."""

    def __init__(self, layout, matrices, members):
        self._layout = layout
        self._matrices = matrices
        self._names = tuple(layout.names[index] for index in np.flatnonzero(members))

    def __getitem__(self, name):
        if name not in self._layout.index or name not in self._names:
            raise KeyError(name)
        return pose_math.to_blender_matrix(self._matrices[self._layout.index[name]])

    def __iter__(self):
        return iter(self._names)

    def __len__(self):
        return len(self._names)


class PoseInputAdapter:
    def __init__(self, session):
        self.session = session
        self.native_input_active = False
        self.cached_animation_pose = None
        self.cached_bone_targets = ()
        self.cached_input_basis = None
        self.cached_root_matrix = None
        self.cached_armature_matrix = None
        self.cached_object_basis = {}
        self.cached_frame = None
        self.external_input_evaluated = False
        # The bones' own values at the moment Blender last evaluated the armature:
        # what the evaluated pose belongs to. The values may have moved on since.
        self.evaluated_basis = None
        self.deferred_output_pending = False
        self.force_presentation = True
        self.presentation_phase = 0
        self.cache_hits = 0
        self.fast_captures = 0
        self.input_evaluation_count = 0
        self.output_evaluation_count = 0
        self.output_commit_count = 0
        self.debug_update_count = 0
        self.refresh_bindings()

    def refresh_bindings(self):
        session = self.session
        layout = session.pose_layout
        self.pose_bone_count = len(session.armature.pose.bones)
        watched_objects = {}
        for obj in (session.root, session.armature):
            while obj is not None:
                watched_objects[obj.name] = obj
                obj = obj.parent
        self.watched_transform_objects = tuple(watched_objects.values())
        input_pose_bones = {}
        for pose_bone in session.rigid_pose_bones:
            while pose_bone is not None:
                input_pose_bones[pose_bone.name] = pose_bone
                pose_bone = pose_bone.parent
        self.ordered_input_pose_bones = tuple(
            sorted(input_pose_bones.values(), key=lambda bone: len(bone.parent_recursive))
        )
        watched_pose_bones = dict(input_pose_bones)
        pending = list(self.ordered_input_pose_bones)
        while pending:
            pose_bone = pending.pop()
            for constraint in pose_bone.constraints:
                targets = (
                    (
                        getattr(constraint, "target", None),
                        getattr(constraint, "subtarget", ""),
                    ),
                    (
                        getattr(constraint, "pole_target", None),
                        getattr(constraint, "pole_subtarget", ""),
                    ),
                )
                for target, subtarget in targets:
                    if target is not session.armature or not subtarget:
                        continue
                    dependency = session.armature.pose.bones.get(subtarget)
                    while dependency is not None:
                        if dependency.name not in watched_pose_bones:
                            watched_pose_bones[dependency.name] = dependency
                            pending.append(dependency)
                        dependency = dependency.parent
        self.watched_pose_bones = tuple(watched_pose_bones.values())
        reconstructed_names = set()
        driver_names = (
            set(session.driver_pose_bones) if session.canonical_output else set()
        )
        for pose_bone in self.ordered_input_pose_bones:
            if (
                pose_bone.name in driver_names
                or pose_bone.parent is not None
                and pose_bone.parent.name in reconstructed_names
            ):
                reconstructed_names.add(pose_bone.name)
        self.reconstructed_input_names = frozenset(reconstructed_names)
        self.type_zero_input_safe = not any(
            session.rigid_modes[index] == 0
            and pose_bone is not None
            and pose_bone.name in self.reconstructed_input_names
            for index, pose_bone in enumerate(session.rigid_pose_bones)
        )
        self._reconstruct_levels = layout.levels(
            self._mask(layout, self.reconstructed_input_names)
        )
        watched = self._mask(layout, watched_pose_bones)
        drivers = np.zeros(layout.count, dtype=bool)
        if session.canonical_output:
            drivers[session.driver_indices] = True
        self._watched_input_indices = np.flatnonzero(watched & ~drivers)
        self._watched_driver_slots = np.flatnonzero(watched[session.driver_indices])

    @staticmethod
    def _mask(layout, names):
        mask = np.zeros(layout.count, dtype=bool)
        indices = [layout.index[name] for name in names if name in layout.index]
        mask[indices] = True
        return mask

    @property
    def fast_external_input_safe(self):
        return self.type_zero_input_safe and not any(
            pose_bone.constraints
            for pose_bone in self.ordered_input_pose_bones
            if pose_bone.name in self.reconstructed_input_names
        )

    def set_native_input_active(self, active):
        active = bool(active)
        if active == self.native_input_active:
            return
        self.native_input_active = active
        self.invalidate()

    def invalidate(self):
        self.cached_animation_pose = None
        self.cached_bone_targets = ()
        self.cached_input_basis = None
        self.cached_root_matrix = None
        self.cached_armature_matrix = None
        self.cached_object_basis = {}
        self.cached_frame = None
        self.external_input_evaluated = False
        self.evaluated_basis = None
        self.force_presentation = True

    def frame_evaluated(self):
        """Blender has gone to a frame and evaluated the whole of it: the pose there is
        now is the one of the values the bones have."""
        self.external_input_evaluated = True
        self.evaluated_basis = None
        self.deferred_output_pending = False

    def raw_input_changes(self):
        session = self.session
        if self.cached_animation_pose is None:
            return True, False
        current_frame = (session.scene.frame_current, session.scene.frame_subframe)
        for obj in self.watched_transform_objects:
            expected = self.cached_object_basis.get(obj.name)
            if expected is None or obj.matrix_basis != expected:
                return True, False
        if (
            self.cached_frame != current_frame
            or self.cached_root_matrix is None
            or session.root.matrix_world != self.cached_root_matrix
            or self.cached_armature_matrix is None
            or session.armature.matrix_world != self.cached_armature_matrix
            or self.pose_bone_count != len(session.armature.pose.bones)
        ):
            return True, False
        basis = pose_math.read_basis_raw(session.armature.pose.bones)
        driver_changed = False
        if len(self._watched_driver_slots):
            expected = session.last_output_basis
            slots = self._watched_driver_slots
            driver_changed = bool(
                expected is None
                or (basis[session.driver_indices[slots]] != expected[slots]).any()
            )
        changed = driver_changed or bool(
            (
                basis[self._watched_input_indices]
                != self.cached_input_basis[self._watched_input_indices]
            ).any()
        )
        return changed, driver_changed

    def _remember_input_state(self, input_basis=None):
        session = self.session
        self.cached_input_basis = (
            pose_math.read_basis_raw(session.armature.pose.bones)
            if input_basis is None
            else input_basis
        )
        self.cached_root_matrix = session.root.matrix_world.copy()
        self.cached_armature_matrix = session.armature.matrix_world.copy()
        self.cached_object_basis = {
            obj.name: obj.matrix_basis.copy()
            for obj in self.watched_transform_objects
        }
        self.cached_frame = (
            session.scene.frame_current,
            session.scene.frame_subframe,
        )
        self.external_input_evaluated = False

    def cache_prepared_input(
        self,
        animation_pose,
        targets,
        force_presentation=True,
        input_basis=None,
    ):
        """``input_basis``: the bone values the pose was evaluated from, when they
        are not the ones the bones hold now."""
        self.cached_animation_pose = animation_pose.copy()
        self.cached_bone_targets = tuple(targets)
        self._remember_input_state(input_basis)
        if force_presentation:
            self.force_presentation = True

    def reuse_prepared_input(self):
        session = self.session
        session.pending_animation = self.cached_animation_pose
        for index, target in self.cached_bone_targets:
            session.solver.set_bone_target(session.body_offset + index, target)
        self.cache_hits += 1

    def capture_evaluated_input(self):
        """Take the pose Blender already evaluated; physics bones and what hangs
        below them are rebuilt from their authored basis, without evaluating."""
        session = self.session
        pose_bones = session.armature.pose.bones
        pose = pose_math.read_pose_matrices(pose_bones)
        if self._reconstruct_levels:
            basis = pose_math.read_basis_matrices(pose_bones)
            if session.canonical_output:
                basis[session.driver_indices] = session.saved_driver_basis
            pose_math.reconstruct_authored(
                session.pose_layout,
                pose,
                basis,
                self._reconstruct_levels,
                pose_bones,
            )
        # Interactive ticks only: offline stepping keeps submitting every target.
        targets = session._submit_pose_targets(pose, kinematic_only=True)
        # The pose is the one Blender evaluated at its last redraw. While a bone is
        # being dragged its values have moved on since; remembering today's values
        # as this pose's would make the next evaluation look like nothing new.
        evaluated_basis = self.evaluated_basis
        if evaluated_basis is not None and len(evaluated_basis) != self.pose_bone_count:
            evaluated_basis = None
        self.cache_prepared_input(
            pose,
            targets,
            force_presentation=False,
            input_basis=evaluated_basis,
        )
        session.pending_animation = self.cached_animation_pose
        self.fast_captures += 1

    def synchronous_output_due(self, interactive, optimized):
        if not interactive or not optimized:
            return True
        return False

    def debug_output_due(self, interactive, optimized):
        if not self.session.settings.preview_update_rigids:
            self.presentation_phase = 0
            return False
        self.presentation_phase = 0
        return True

    def mark_output(self, presented, debugged=False):
        self.output_commit_count += 1
        if debugged:
            self.debug_update_count += 1
        if presented:
            self.output_evaluation_count += 1
            self.deferred_output_pending = False
            self.force_presentation = False
        else:
            self.deferred_output_pending = True

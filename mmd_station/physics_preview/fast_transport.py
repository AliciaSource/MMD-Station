"""Fast-mode playback: the add-on plays the motion itself from cached poses.

Blender's own playback evaluates the armature and redraws every editor on each
frame change.  Here every frame's evaluated pose is read once, kept, and later
frames are fed to the solver and the presenter without touching the timeline.
"""

import math

import numpy as np

from . import pose_math


class FastTransport:
    def __init__(self, session):
        self.session = session
        self.cache = {}
        self.playing = False
        self.evaluating = False
        self.frame = 0.0
        self.start = 0
        self.end = 0
        self.fps = 30.0
        self.finished = False
        # False until a play has put the model on the first frame.
        self.positioned = False

    def configure(self, scene):
        if scene.use_preview_range:
            start, end = scene.frame_preview_start, scene.frame_preview_end
        else:
            start, end = scene.frame_start, scene.frame_end
        fps = scene.render.fps / max(scene.render.fps_base, 1.0e-6)
        if (start, end, fps) != (self.start, self.end, self.fps):
            self.cache.clear()
        self.start, self.end, self.fps = int(start), int(max(end, start)), float(fps)

    @property
    def frame_count(self):
        return self.end - self.start + 1

    @property
    def cached_count(self):
        return len(self.cache)

    def invalidate(self):
        self.cache.clear()

    def sample(self, scene, frame):
        """Evaluated pose of one whole frame, read through Blender at most once."""
        pose = self.cache.get(frame)
        if pose is None:
            self.evaluating = True
            try:
                scene.frame_set(frame)
            finally:
                self.evaluating = False
            pose = pose_math.read_pose_matrices(self.session.armature.pose.bones).astype(
                np.float32
            )
            self.cache[frame] = pose
        return pose

    def missing_frames(self):
        return [frame for frame in range(self.start, self.end + 1) if frame not in self.cache]

    def advance(self, seconds):
        self.frame += max(float(seconds), 0.0) * self.fps
        if self.frame >= self.end:
            self.frame = float(self.end)
            self.finished = True

    def pose(self, scene):
        lower = int(math.floor(self.frame))
        factor = self.frame - lower
        first = self.sample(scene, lower).astype(np.float64)
        if factor <= 1.0e-6 or lower >= self.end:
            return first
        return pose_math.interpolate_poses(
            first,
            self.sample(scene, lower + 1).astype(np.float64),
            factor,
        )

    def settle_scene(self, scene):
        """Put Blender's timeline on the frame that is being shown."""
        self.evaluating = True
        try:
            scene.frame_set(int(round(self.frame)))
        finally:
            self.evaluating = False

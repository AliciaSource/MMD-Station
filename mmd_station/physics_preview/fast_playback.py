"""The fast display while Blender plays.

Blender goes from frame to frame at the frame rate of the scene. The display and the
physics walk the way in between at the speed of the clock, at most one frame behind the
timeline, and only by whole steps of the solver, so that the result does not depend on
the refresh rate.
"""

import math

from . import pose_math

STEP_SECONDS = 1.0 / 60.0


class PlaybackClock:
    """How far the display is behind the timeline, in seconds."""

    def __init__(self):
        self.active = False
        self.behind = 0.0
        # Time that passed without a step of its own, up to half a step either way.
        self.unspent = 0.0

    def stop(self):
        """Returns the time still to be walked."""
        rest, self.behind = self.behind, 0.0
        self.active = False
        self.unspent = 0.0
        return rest

    def advance(self, scene_step, wall_step, frame_seconds):
        """The timeline went on by scene_step while wall_step passed; the time the
        display goes on by."""
        self.active = True
        self.behind += scene_step
        self.unspent += max(wall_step, 0.0)
        steps = min(
            round(self.unspent / STEP_SECONDS),
            math.floor(self.behind / STEP_SECONDS + 1.0e-4),
        )
        steps = max(
            steps, math.ceil((self.behind - frame_seconds) / STEP_SECONDS - 1.0e-4), 0
        )
        step = steps * STEP_SECONDS
        self.unspent = min(max(self.unspent - step, -0.5 * STEP_SECONDS), 0.5 * STEP_SECONDS)
        self.behind = max(self.behind - step, 0.0)
        return step


class PlaybackPoses:
    """The pose of one model where the display is."""

    def __init__(self):
        self.goal_time = None
        self.goal = None
        self.start_time = 0.0
        self.start = None
        self.shown_time = 0.0
        self.shown = None

    def pose(self, scene_time, behind, read):
        """``read`` returns the pose of the frame the timeline is on."""
        if self.goal_time != scene_time:
            goal = read()
            self.start_time = self.shown_time if self.shown is not None else scene_time
            self.start = self.shown if self.shown is not None else goal
            self.goal_time, self.goal = scene_time, goal
        self.shown_time = scene_time - behind
        way = self.goal_time - self.start_time
        if behind <= 1.0e-6 * way or way <= 0.0:
            self.shown = self.goal
        else:
            self.shown = pose_math.interpolate_poses(
                self.start, self.goal, (self.shown_time - self.start_time) / way
            )
        return self.shown

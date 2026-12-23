"""The fast display while Blender plays.

Blender goes from frame to frame at the frame rate of the scene. The display and the
physics walk the way in between at the speed of the clock, so both move evenly at the
rate of the preview, at most one frame behind the timeline.
"""

from . import pose_math


class PlaybackClock:
    """How far the display is behind the timeline, in seconds."""

    def __init__(self):
        self.active = False
        self.behind = 0.0

    def stop(self):
        """Returns the time still to be walked."""
        rest, self.behind = self.behind, 0.0
        self.active = False
        return rest

    def advance(self, scene_step, wall_step, frame_seconds):
        """The timeline went on by scene_step while wall_step passed; the time the
        display goes on by."""
        self.active = True
        self.behind += scene_step
        step = min(self.behind, max(wall_step, 0.0))
        step = max(step, self.behind - frame_seconds)
        self.behind -= step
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

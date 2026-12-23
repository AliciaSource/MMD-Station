"""Whether Blender's action still is the VMD it was imported from.

The bone solver can read the VMD file itself, and only then are the poses between two
keys interpolated exactly the way MikuMikuDance does it. That holds as long as the
action is what mmd_tools made of the file: a motion that was edited, mirrored or
imported at another scale is taken from Blender's curves instead.
"""

from pathlib import Path

import numpy as np

from .runtime import _import_mmd_module


_BONE_KEY = np.dtype([
    ("name", "u1", 15),
    ("frame", "<u4"),
    ("location", "<f4", 3),
    ("rotation", "<f4", 4),
    ("interpolation", "u1", 64),
])
_SECTION_RECORD_SIZES = (23, 61, 28, 9)  # morphs, cameras, lights, shadows
_IK_STATE = np.dtype([("name", "u1", 20), ("enabled", "u1")])
_LINEAR, _BEZIER = 1, 2


def _names(raw):
    """Fixed-size names with whatever follows their terminating zero cleared."""
    cleared = raw * np.cumprod(raw != 0, axis=1, dtype=np.uint8)
    return np.ascontiguousarray(cleared).view(f"S{raw.shape[1]}").ravel()


def _encoded(name, size):
    return name.encode("cp932", errors="replace")[:size]


class VmdMotion:
    def __init__(self, path):
        data = Path(path).read_bytes()
        offset = 30 + (20 if data[:25].endswith(b"0002") else 10)

        def count():
            nonlocal offset
            if offset + 4 > len(data):
                return 0
            value = int.from_bytes(data[offset:offset + 4], "little")
            offset += 4
            return value

        size = count()
        self._keys = np.frombuffer(data, dtype=_BONE_KEY, count=size, offset=offset)
        self._key_names = _names(self._keys["name"]) if size else np.empty(0, "S15")
        offset += size * _BONE_KEY.itemsize
        for record_size in _SECTION_RECORD_SIZES:
            offset += count() * record_size
        self._ik_keys = []
        for _index in range(count()):
            frame = int.from_bytes(data[offset:offset + 4], "little")
            offset += 5
            states = np.frombuffer(data, dtype=_IK_STATE, count=count(), offset=offset)
            offset += states.nbytes
            self._ik_keys.append((frame, dict(zip(_names(states["name"]), states["enabled"] != 0))))
        self._ik_keys.sort(key=lambda item: item[0])
        self._by_name = {}

    def keys(self, name):
        """The keys of a bone, in frame order."""
        rows = self._by_name.get(name)
        if rows is None:
            rows = self._keys[self._key_names == _encoded(name, 15)]
            rows = rows[np.argsort(rows["frame"], kind="stable")]
            self._by_name[name] = rows
        return rows

    def ik_enabled(self, name, frame):
        encoded = _encoded(name, 20)
        enabled = True
        for key_frame, states in self._ik_keys:
            if key_frame > frame:
                break
            enabled = bool(states.get(encoded, enabled))
        return enabled

    def import_scale(self, curves, bones, start):
        """The scale the motion was brought into Blender with, read off the farthest key
        of each bone; None when no bone goes anywhere. bones: (pose bone, name)."""
        ratios = []
        for pose_bone, name in bones:
            path = f"{pose_bone.path_from_id()}.location"
            location = [curves.get((path, index)) for index in range(3)]
            rows = self.keys(name)
            if None in location or not len(rows):
                continue
            distances = np.linalg.norm(rows["location"], axis=1)
            key = int(np.argmax(distances))
            if distances[key] > 0.1:
                frame = float(rows["frame"][key]) + start
                shown = [curve.evaluate(frame) for curve in location]
                ratios.append(float(np.linalg.norm(shown) / distances[key]))
        return float(np.median(ratios)) if ratios else None

    def matches(self, curves, pose_bone, name, start, scale):
        """Whether the curves of a bone hold this motion, frame 0 of it being at start.

        curves maps (data_path, array_index) to the F-curves of the action. Keys before
        start are not compared: there the motion has not begun.
        """
        rows = self.keys(name)
        path = pose_bone.path_from_id()
        channel = rotation_channel(pose_bone)
        location = [curves.get((f"{path}.location", index)) for index in range(3)]
        rotation = [curves.get((f"{path}.{channel}", index)) for index in range(4)]
        if not len(rows):
            return all(
                curve is None or _is_constant(curve, value)
                for curve, value in zip(
                    (*location, *rotation),
                    (0.0, 0.0, 0.0, *_rest_rotation(channel)),
                )
            )
        if channel != "rotation_quaternion" or None in location or None in rotation:
            return False
        converter = _import_mmd_module("core.vmd.importer").BoneConverter(pose_bone, scale)
        frames, first, counts = np.unique(rows["frame"], return_index=True, return_counts=True)
        rows = rows[first]
        frames = frames.astype(np.float64) + start
        single = counts == 1
        wanted_location = rows["location"] @ np.array(
            [converter.convert_location(axis) for axis in np.eye(3).tolist()]
        )
        # The conversion turns the axis of the rotation and keeps its angle.
        turn = np.array(
            [converter.convert_rotation((*axis, 0.0))[1:] for axis in np.eye(3).tolist()]
        )
        wanted_rotation = np.column_stack(
            (rows["rotation"][:, 3], rows["rotation"][:, :3] @ turn)
        )
        length = np.linalg.norm(wanted_rotation, axis=1, keepdims=True)
        # mmd_tools reads a rotation of four zeros as none at all.
        wanted_rotation = np.where(
            length > 0.0, wanted_rotation / np.maximum(length, 1.0e-12), (1.0, 0.0, 0.0, 0.0)
        )
        values = []
        for curve in (*location, *rotation):
            points = _CurvePoints(curve, start)
            if points.modified or len(points.frames) != len(frames):
                return False
            if np.abs(points.frames - frames).max() > 1.0e-2:
                return False
            values.append(points)
        for index in range(3):
            if np.abs(values[index].values - wanted_location[:, index])[single].max(initial=0.0) > 1.0e-4:
                return False
        shown = np.column_stack([points.values for points in values[3:]])
        sign = np.where((shown * wanted_rotation).sum(axis=1, keepdims=True) < 0.0, -1.0, 1.0)
        if np.abs(shown - wanted_rotation * sign)[single].max(initial=0.0) > 1.0e-4:
            return False
        offsets = (*converter.convert_interpolation((0, 16, 32)), 48, 48, 48, 48)
        return all(
            points.interpolated_as(rows["interpolation"][1:, offset:offset + 16:4])
            for points, offset in zip(values, offsets)
        )


def rotation_channel(pose_bone):
    if pose_bone.rotation_mode == "QUATERNION":
        return "rotation_quaternion"
    if pose_bone.rotation_mode == "AXIS_ANGLE":
        return "rotation_axis_angle"
    return "rotation_euler"


def _rest_rotation(channel):
    if channel == "rotation_quaternion":
        return 1.0, 0.0, 0.0, 0.0
    # An angle of zero whatever the axis; Euler angles have no fourth value.
    return (0.0, None, None, None) if channel == "rotation_axis_angle" else (0.0,) * 4


def _is_constant(curve, value):
    if value is None:
        return True
    points = _CurvePoints(curve)
    return not points.modified and bool(np.abs(points.values - value).max(initial=0.0) < 1.0e-5)


class _CurvePoints:
    """Keys of an F-curve from a frame on."""

    def __init__(self, curve, start=None):
        self.modified = curve.mute or len(curve.modifiers) > 0
        self.points = curve.keyframe_points
        coordinates = self._read("co")
        self.kept = slice(0, None)
        if start is not None:
            self.kept = slice(int(np.searchsorted(coordinates[:, 0], start - 0.5)), None)
        self.coordinates = coordinates[self.kept]
        self.frames = self.coordinates[:, 0]
        self.values = self.coordinates[:, 1]

    def _read(self, attribute):
        values = np.empty(len(self.points) * 2, dtype=np.float32)
        self.points.foreach_get(attribute, values)
        return values.reshape(-1, 2).astype(np.float64)

    def interpolated_as(self, bezier):
        """Whether the segments follow the VMD's control points (x1, y1, x2, y2).

        Segments of one frame are skipped: no whole frame lies inside them.
        """
        steps = np.diff(self.coordinates, axis=0)
        long = steps[:, 0] > 1.5
        if not long.any():
            return True
        kinds = np.empty(len(self.points), dtype=np.int32)
        self.points.foreach_get("interpolation", kinds)
        kinds = kinds[self.kept][:-1]
        right = (self._read("handle_right")[self.kept] - self.coordinates)[:-1]
        left = (self._read("handle_left")[self.kept][1:] - self.coordinates[:-1])
        span, rise = steps[:, 0], steps[:, 1]
        controls = bezier.astype(np.float64) / 127.0
        tolerance = 2.0e-3 * np.abs(rise) + 1.0e-5
        flat = np.abs(rise) < 1.0e-4
        straight = (bezier[:, 0] == bezier[:, 1]) & (bezier[:, 2] == bezier[:, 3])
        follows = (
            (np.abs(right[:, 0] - controls[:, 0] * span) < 2.0e-2)
            & (np.abs(right[:, 1] - controls[:, 1] * rise) < tolerance)
            & (np.abs(left[:, 0] - controls[:, 2] * span) < 2.0e-2)
            & (np.abs(left[:, 1] - controls[:, 3] * rise) < tolerance)
        )
        on_chord = (
            (np.abs(right[:, 1] - right[:, 0] / np.maximum(span, 1.0e-6) * rise) < tolerance)
            & (np.abs(left[:, 1] - left[:, 0] / np.maximum(span, 1.0e-6) * rise) < tolerance)
        )
        equal = np.where(
            straight | flat,
            (kinds == _LINEAR) | (kinds == _BEZIER) & on_chord,
            (kinds == _BEZIER) & follows,
        )
        return bool((equal | ~long).all())


def ik_toggle_keys(curves, pose_bone):
    """Frames and states of the IK switch of a bone, None without keys."""
    curve = curves.get((f"{pose_bone.path_from_id()}.mmd_ik_toggle", 0))
    if curve is None or not len(curve.keyframe_points):
        return None
    points = _CurvePoints(curve)
    return points.frames, points.values > 0.5


def ik_toggle(pose_bone, keys, frame):
    """The IK switch at a frame. MikuMikuDance holds a state until the next key, which
    the curve between two keys does not."""
    if keys is None:
        return bool(getattr(pose_bone, "mmd_ik_toggle", True))
    frames, states = keys
    return bool(states[max(int(np.searchsorted(frames, frame + 1.0e-3)) - 1, 0)])

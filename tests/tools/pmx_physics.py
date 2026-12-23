"""The rigid bodies and joints of a PMX file, as stored. No Blender, no decoding of text."""

import struct
from pathlib import Path


class _Reader:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def get(self, fmt):
        values = struct.unpack_from("<" + fmt, self.data, self.offset)
        self.offset += struct.calcsize("<" + fmt)
        return values if len(values) > 1 else values[0]

    def skip(self, count):
        self.offset += count

    def text(self, utf8):
        size = self.get("i")
        raw = self.data[self.offset : self.offset + size]
        self.offset += size
        # Names are only labels here; a file may hold strings that do not decode.
        return raw.decode("utf-8" if utf8 else "utf-16-le", "replace")

    def index(self, size):
        return self.get({1: "b", 2: "h", 4: "i"}[size])


def read(path):
    """(bodies, joints): lists of dicts with the file's own values, PMX axes and units."""
    return read_with_bones(path)[:2]


def read_with_bones(path):
    """(bodies, joints, bone positions)."""
    reader = _Reader(Path(path).read_bytes())
    if reader.data[:4] != b"PMX ":
        raise ValueError("not a PMX file")
    reader.skip(4)
    reader.get("f")
    globals_size = reader.get("B")
    encoding, extra_uv, vertex, texture, material, bone, morph, rigid = reader.data[reader.offset : reader.offset + 8]
    reader.skip(globals_size)
    utf8 = encoding != 0
    for _ in range(4):
        reader.text(utf8)
    for _ in range(reader.get("i")):
        reader.skip(32 + 16 * extra_uv)
        deform = reader.get("B")
        reader.skip({0: bone, 1: 2 * bone + 4, 2: 4 * bone + 16, 3: 2 * bone + 40, 4: 4 * bone + 16}[deform] + 4)
    reader.skip(reader.get("i") * vertex)
    for _ in range(reader.get("i")):
        reader.text(utf8)
    for _ in range(reader.get("i")):
        reader.text(utf8)
        reader.text(utf8)
        reader.skip(65 + 2 * texture + 1)
        shared = reader.get("B")
        reader.skip(1 if shared else texture)
        reader.text(utf8)
        reader.skip(4)
    bone_positions = []
    for _ in range(reader.get("i")):
        reader.text(utf8)
        reader.text(utf8)
        bone_positions.append(reader.get("3f"))
        reader.skip(bone + 4)
        flags = reader.get("H")
        reader.skip(bone if flags & 0x0001 else 12)
        if flags & 0x0300:
            reader.skip(bone + 4)
        if flags & 0x0400:
            reader.skip(12)
        if flags & 0x0800:
            reader.skip(24)
        if flags & 0x2000:
            reader.skip(4)
        if flags & 0x0020:
            reader.skip(bone + 8)
            for _ in range(reader.get("i")):
                reader.skip(bone)
                if reader.get("B"):
                    reader.skip(24)
    for _ in range(reader.get("i")):
        reader.text(utf8)
        reader.text(utf8)
        reader.skip(1)
        kind = reader.get("B")
        count = reader.get("i")
        size = {0: morph + 4, 1: vertex + 12, 2: bone + 28, 8: material + 113, 9: morph + 4, 10: rigid + 25}.get(kind, vertex + 16)
        reader.skip(count * size)
    for _ in range(reader.get("i")):
        reader.text(utf8)
        reader.text(utf8)
        reader.skip(1)
        for _ in range(reader.get("i")):
            is_morph = reader.get("B")
            reader.skip(morph if is_morph else bone)
    bodies = []
    for _ in range(reader.get("i")):
        name = reader.text(utf8)
        reader.text(utf8)
        bone_index = reader.index(bone)
        group, mask, shape = reader.get("BHB")
        bodies.append({
            "name": name, "bone": bone_index, "group": group, "mask": mask, "shape": shape,
            "size": reader.get("3f"), "position": reader.get("3f"), "rotation": reader.get("3f"),
            "mass": reader.get("f"), "linear_damping": reader.get("f"), "angular_damping": reader.get("f"),
            "restitution": reader.get("f"), "friction": reader.get("f"), "mode": reader.get("B"),
        })
    joints = []
    for _ in range(reader.get("i")):
        name = reader.text(utf8)
        reader.text(utf8)
        kind = reader.get("B")
        joints.append({
            "name": name, "kind": kind, "body_a": reader.index(rigid), "body_b": reader.index(rigid),
            "position": reader.get("3f"), "rotation": reader.get("3f"),
            "linear_lower": reader.get("3f"), "linear_upper": reader.get("3f"),
            "angular_lower": reader.get("3f"), "angular_upper": reader.get("3f"),
            "linear_spring": reader.get("3f"), "angular_spring": reader.get("3f"),
        })
    return bodies, joints, bone_positions

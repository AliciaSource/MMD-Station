"""The distance MikuMikuDance lets a joint's two bodies be apart, to the last bit.

Its PMX loader measures from the joint to each body with the joint's position moved
into the body's space by the inverse of the body's matrix (0xb118a to 0xb12d7), which
it builds with the D3DX functions called here. The add-on measures between the file's
positions; the two differ in the last digits (up to 4e-6 units on two models of 471 and
561 joints). A replay that is to stay equal bit for bit needs MikuMikuDance's own.
"""

import ctypes

import numpy as np


_single = np.float32
_dx = ctypes.WinDLL("d3dx9_43.dll")
for _name, _numbers in (("Translation", 3), ("RotationX", 1), ("RotationY", 1), ("RotationZ", 1)):
    getattr(_dx, f"D3DXMatrix{_name}").argtypes = (ctypes.c_void_p, *(ctypes.c_float,) * _numbers)
_dx.D3DXMatrixMultiply.argtypes = (ctypes.c_void_p,) * 3


class _Matrix:
    """16 floats on a 16-byte boundary, like the ones on MikuMikuDance's stack."""

    def __init__(self):
        self._room = np.zeros(20, dtype=np.float32)
        start = -(self._room.ctypes.data // 4) % 4
        self.values = self._room[start:start + 16]
        self.address = self.values.ctypes.data


def _inverse(bone, offset, rotation):
    matrix, factor = _Matrix(), _Matrix()
    _dx.D3DXMatrixTranslation(matrix.address, *(-bone).tolist())
    _dx.D3DXMatrixTranslation(factor.address, *(-offset).tolist())
    _dx.D3DXMatrixMultiply(matrix.address, matrix.address, factor.address)
    for axis, index in (("Y", 1), ("X", 0), ("Z", 2)):
        getattr(_dx, f"D3DXMatrixRotation{axis}")(factor.address, float(-rotation[index]))
        _dx.D3DXMatrixMultiply(matrix.address, matrix.address, factor.address)
    return matrix.values.reshape(4, 4)


def _length(x, y, z):
    return np.sqrt((x * x + y * y) + z * z)


def allowed_distances(bodies, joints, bone_positions):
    """``bodies`` and ``joints`` as pmx_physics reads them; one float32 per joint."""
    bones = np.array(bone_positions, dtype=np.float32)
    inverses = []
    for body in bodies:
        bone = bones[max(body["bone"], 0)]
        offset = np.array(body["position"], dtype=np.float32) - bone
        inverses.append(_inverse(bone, offset, np.array(body["rotation"], dtype=np.float32)))
    result = []
    for joint in joints:
        x, y, z = (_single(value) for value in joint["position"])
        reach = []
        for matrix in (inverses[joint["body_a"]], inverses[joint["body_b"]]):
            reach.append(_length(*(
                ((x * matrix[0, axis] + y * matrix[1, axis]) + z * matrix[2, axis]) + matrix[3, axis]
                for axis in range(3)
            )))
        travel = np.maximum(
            np.abs(np.array(joint["linear_lower"], dtype=np.float32)),
            np.abs(np.array(joint["linear_upper"], dtype=np.float32)),
        )
        result.append((reach[0] + reach[1]) + _length(travel[1], travel[0], travel[2]))
    return np.array(result, dtype=np.float32)

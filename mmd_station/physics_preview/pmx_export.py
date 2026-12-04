"""A model's rigid bodies and joints as mmd_tools' PMX exporter writes them.

PMX Editor sees a model through the PMX file exported from Blender. The values here
are the ones that file would hold if it were exported now: the same objects in the
same order, the same mathutils arithmetic as mmd_tools' exporter
(core/pmx/exporter.py, __exportRigidBodies and __exportJoints), so that a world built
from them equals the one PMX Editor builds from the file, bit for bit
(tests/pmx_editor_export_parity.py compares against a real export).

One exception: an object that "update rigid body/Joint to current pose" has moved
onto a pose is taken at its rest matrix, not where an export would find it now.

Values are in the file's space and units: Y up, lengths multiplied by the export
scale.
"""

from mathutils import Vector

from .ffi import BodyDesc, JointDesc, Transform, Vec3, pmx_euler_to_blender_quaternion


SHAPES = {"SPHERE": 0, "BOX": 1, "CAPSULE": 2}


def export_order(objects):
    """The exporter sorts rigid bodies and joints by object name."""
    return sorted(objects, key=lambda obj: obj.name)


def first_bone_name(armature):
    """The bone the file lists first: by MMD bone id, then by name, shadow bones left out."""
    bones = sorted(
        armature.pose.bones,
        key=lambda bone: (
            bone.mmd_bone.bone_id if bone.mmd_bone.bone_id >= 0 else float("inf"),
            bone.name,
        ),
    )
    for bone in bones:
        if not bone.is_mmd_shadow_bone:
            return bone.name
    return None


def rigid_values(obj, scale, rest_world=None):
    """One rigid body's file values. ``rest_world``: its matrix in the rest pose, for
    an object that has been moved onto a pose and would be exported from there."""
    matrix_world = obj.matrix_world if rest_world is None else rest_world
    location, rotation, object_scale = matrix_world.decompose()
    rotation = rotation.to_euler("YXZ")
    rigid = obj.mmd_rigid
    body = obj.rigid_body
    shape_size = Vector(rigid.size) * (sum(object_scale) / 3)
    if rigid.shape == "BOX":
        size = shape_size.xzy * scale
    else:
        size = shape_size * scale
    return {
        "position": tuple(Vector(location).xzy * scale),
        "rotation": tuple(Vector(rotation).xzy * -1),
        "size": tuple(size),
        "mode": int(rigid.type),
        "shape": SHAPES[rigid.shape],
        "group": int(rigid.collision_group_number),
        "mask": sum(
            1 << index for index, blocked in enumerate(rigid.collision_group_mask) if not blocked
        ),
        "mass": body.mass,
        "linear_damping": body.linear_damping,
        "angular_damping": body.angular_damping,
        "restitution": body.restitution,
        "friction": body.friction,
    }


def joint_values(obj, scale, body_indices, rest_world=None):
    """One joint's file values; a body that is not exported is -1. ``rest_world`` as
    for ``rigid_values``."""
    matrix_world = obj.matrix_world if rest_world is None else rest_world
    location, rotation, object_scale = matrix_world.decompose()
    rotation = rotation.to_euler("YXZ")
    constraint = obj.rigid_body_constraint
    joint = obj.mmd_joint
    limit_scale = scale * sum(object_scale) / 3
    return {
        # mmd_tools writes every joint as a spring 6DOF joint.
        "kind": 0,
        "body_a": body_indices.get(constraint.object1, -1),
        "body_b": body_indices.get(constraint.object2, -1),
        "position": tuple(Vector(location).xzy * scale),
        "rotation": tuple(Vector(rotation).xzy * -1),
        "linear_lower": tuple(
            Vector((constraint.limit_lin_x_lower, constraint.limit_lin_z_lower, constraint.limit_lin_y_lower))
            * limit_scale
        ),
        "linear_upper": tuple(
            Vector((constraint.limit_lin_x_upper, constraint.limit_lin_z_upper, constraint.limit_lin_y_upper))
            * limit_scale
        ),
        "angular_lower": tuple(
            Vector((constraint.limit_ang_x_upper, constraint.limit_ang_z_upper, constraint.limit_ang_y_upper)) * -1
        ),
        "angular_upper": tuple(
            Vector((constraint.limit_ang_x_lower, constraint.limit_ang_z_lower, constraint.limit_ang_y_lower)) * -1
        ),
        "linear_spring": tuple(Vector(joint.spring_linear).xzy),
        "angular_spring": tuple(Vector(joint.spring_angular).xzy),
    }


# The solver's interface takes vectors with y and z exchanged and angular vectors
# negated with their ends exchanged; the DLL undoes exactly this, nothing is lost.

def _swapped(value):
    return Vec3(value[0], value[2], value[1])


def _angular(value):
    return Vec3(-value[0], -value[2], -value[1])


def _transform(position, rotation, library):
    return Transform(_swapped(position), pmx_euler_to_blender_quaternion(rotation, library=library))


def body_desc(values, bone_transform, library):
    """The solver descriptor of ``rigid_values``; ``bone_transform`` is the bone's
    rest transform in the interface's space, or None for a body without a bone."""
    placed = _transform(values["position"], values["rotation"], library)
    size = values["size"]
    return BodyDesc(
        values["mode"],
        values["shape"],
        placed,
        placed if bone_transform is None else bone_transform,
        int(bone_transform is not None),
        # A box keeps its three half extents; sphere and capsule read x (and y) as stored.
        _swapped(size) if values["shape"] == 1 else Vec3(*size),
        values["mass"],
        values["linear_damping"],
        values["angular_damping"],
        values["restitution"],
        values["friction"],
        values["group"],
        values["mask"],
    )


def joint_desc(values, body_count, library):
    """The solver descriptor of ``joint_values``. PMX Editor gives a joint with a body
    out of range the first body on both sides."""
    body_a, body_b = values["body_a"], values["body_b"]
    if not (0 <= body_a < body_count and 0 <= body_b < body_count):
        body_a = body_b = 0
    return JointDesc(
        body_a,
        body_b,
        _transform(values["position"], values["rotation"], library),
        _swapped(values["linear_lower"]),
        _swapped(values["linear_upper"]),
        _angular(values["angular_upper"]),
        _angular(values["angular_lower"]),
        _swapped(values["linear_spring"]),
        _swapped(values["angular_spring"]),
    )

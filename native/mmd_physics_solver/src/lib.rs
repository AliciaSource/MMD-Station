use mmd_anim_physics_bullet::{
    BulletWorld, RigidBodyDesc as BulletBodyDesc, RigidBodyHandle, RigidBodyShape, RigidBodyState,
    SixDofSpringJointDesc, Transform as BulletTransform, quaternion_rotation_yaw_pitch_roll,
};
use std::ffi::c_void;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr;
use std::slice;

const ABI_VERSION: u32 = 6;
const SNAPSHOT_MAGIC: &[u8; 4] = b"MSPS";
const SNAPSHOT_VERSION: u32 = 1;
const SNAPSHOT_HEADER_SIZE: usize = 20;
const SNAPSHOT_BODY_SIZE: usize = 136;
const SNAPSHOT_BINDING_SIZE: usize = 32;
#[cfg(test)]
const DEFAULT_WORLD_SCALE: f32 = 12.5;
const MMD_GRAVITY_SCALE: f32 = 10.0;

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Vec3 {
    pub x: f32,
    pub y: f32,
    pub z: f32,
}

impl Vec3 {
    fn array(self) -> [f32; 3] {
        [self.x, self.y, self.z]
    }

    fn scaled_array(self, scale: f32) -> [f32; 3] {
        [self.x * scale, self.y * scale, self.z * scale]
    }

    fn lerp(self, other: Self, factor: f32) -> Self {
        let inverse = 1.0 - factor;
        Self {
            x: self.x * inverse + other.x * factor,
            y: self.y * inverse + other.y * factor,
            z: self.z * inverse + other.z * factor,
        }
    }

    fn add(self, other: Self) -> Self {
        Self {
            x: self.x + other.x,
            y: self.y + other.y,
            z: self.z + other.z,
        }
    }

    fn neg(self) -> Self {
        Self {
            x: -self.x,
            y: -self.y,
            z: -self.z,
        }
    }

    fn mmd_basis(self) -> Self {
        Self {
            x: self.x,
            y: self.z,
            z: self.y,
        }
    }

    fn mmd_angular_basis(self) -> Self {
        Self {
            x: -self.x,
            y: -self.z,
            z: -self.y,
        }
    }
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Quat {
    pub x: f32,
    pub y: f32,
    pub z: f32,
    pub w: f32,
}

impl Default for Quat {
    fn default() -> Self {
        Self {
            x: 0.0,
            y: 0.0,
            z: 0.0,
            w: 1.0,
        }
    }
}

impl Quat {
    fn from_array(value: [f32; 4]) -> Self {
        Self {
            x: value[0],
            y: value[1],
            z: value[2],
            w: value[3],
        }
    }

    fn array(self) -> [f32; 4] {
        [self.x, self.y, self.z, self.w]
    }

    fn mmd_basis(self) -> Self {
        Self {
            x: -self.x,
            y: -self.z,
            z: -self.y,
            w: self.w,
        }
    }

    fn normalized(self) -> Self {
        let length = (self.x * self.x + self.y * self.y + self.z * self.z + self.w * self.w).sqrt();
        if length <= 1.0e-8 {
            return Self::default();
        }
        Self {
            x: self.x / length,
            y: self.y / length,
            z: self.z / length,
            w: self.w / length,
        }
    }

    fn inverse(self) -> Self {
        let q = self.normalized();
        Self {
            x: -q.x,
            y: -q.y,
            z: -q.z,
            w: q.w,
        }
    }

    fn mul(self, other: Self) -> Self {
        Self {
            x: self.w * other.x + self.x * other.w + self.y * other.z - self.z * other.y,
            y: self.w * other.y - self.x * other.z + self.y * other.w + self.z * other.x,
            z: self.w * other.z + self.x * other.y - self.y * other.x + self.z * other.w,
            w: self.w * other.w - self.x * other.x - self.y * other.y - self.z * other.z,
        }
        .normalized()
    }

    fn rotate(self, value: Vec3) -> Vec3 {
        let q = self.normalized();
        let u = Vec3 {
            x: q.x,
            y: q.y,
            z: q.z,
        };
        let dot_uv = u.x * value.x + u.y * value.y + u.z * value.z;
        let dot_uu = u.x * u.x + u.y * u.y + u.z * u.z;
        let cross = Vec3 {
            x: u.y * value.z - u.z * value.y,
            y: u.z * value.x - u.x * value.z,
            z: u.x * value.y - u.y * value.x,
        };
        Vec3 {
            x: 2.0 * dot_uv * u.x + (q.w * q.w - dot_uu) * value.x + 2.0 * q.w * cross.x,
            y: 2.0 * dot_uv * u.y + (q.w * q.w - dot_uu) * value.y + 2.0 * q.w * cross.y,
            z: 2.0 * dot_uv * u.z + (q.w * q.w - dot_uu) * value.z + 2.0 * q.w * cross.z,
        }
    }

    fn nlerp(self, mut other: Self, factor: f32) -> Self {
        if self.x * other.x + self.y * other.y + self.z * other.z + self.w * other.w < 0.0 {
            other = Self {
                x: -other.x,
                y: -other.y,
                z: -other.z,
                w: -other.w,
            };
        }
        let inverse = 1.0 - factor;
        Self {
            x: self.x * inverse + other.x * factor,
            y: self.y * inverse + other.y * factor,
            z: self.z * inverse + other.z * factor,
            w: self.w * inverse + other.w * factor,
        }
        .normalized()
    }
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Transform {
    pub position: Vec3,
    pub rotation: Quat,
}

/// A body's transform in the solver's own space (Y up, PMX units when the world
/// scale is 1): position, then the basis rows as Bullet stores them.
#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct BasisTransform {
    pub position: Vec3,
    pub basis_row_major: [f32; 9],
}

impl Transform {
    fn compose(self, other: Self) -> Self {
        Self {
            position: self.position.add(self.rotation.rotate(other.position)),
            rotation: self.rotation.mul(other.rotation),
        }
    }

    fn inverse(self) -> Self {
        let rotation = self.rotation.inverse();
        Self {
            position: rotation.rotate(self.position.neg()),
            rotation,
        }
    }

    fn mmd_basis(self) -> Self {
        Self {
            position: self.position.mmd_basis(),
            rotation: self.rotation.mmd_basis(),
        }
    }

    fn lerp(self, other: Self, factor: f32) -> Self {
        Self {
            position: self.position.lerp(other.position, factor),
            rotation: self.rotation.nlerp(other.rotation, factor),
        }
    }
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct BodyDesc {
    pub mode: u32,
    pub shape: u32,
    pub transform: Transform,
    pub bone_transform: Transform,
    pub has_bone: u32,
    pub size: Vec3,
    pub mass: f32,
    pub linear_damping: f32,
    pub angular_damping: f32,
    pub restitution: f32,
    pub friction: f32,
    pub collision_group: u32,
    pub collision_mask: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct JointDesc {
    pub body_a: u32,
    pub body_b: u32,
    pub transform: Transform,
    pub linear_lower: Vec3,
    pub linear_upper: Vec3,
    pub angular_lower: Vec3,
    pub angular_upper: Vec3,
    pub linear_spring: Vec3,
    pub angular_spring: Vec3,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct JointState {
    pub frame_a: Transform,
    pub frame_b: Transform,
}

#[derive(Clone, Copy)]
struct BodyBinding {
    mode: u32,
    has_bone: bool,
    body_from_bone: Transform,
    initial_body: Transform,
    initial_animation_bone: Transform,
    animation_bone: Transform,
    bone_rotation_overridden: bool,
    last_body_target: Transform,
    applied_body_target: Transform,
}

#[derive(Clone, Copy)]
struct JointBinding {
    body_a: usize,
    body_b: usize,
    frame_a: Transform,
    frame_b: Transform,
}

struct Solver {
    world: BulletWorld,
    world_scale: f32,
    bodies: Vec<RigidBodyHandle>,
    bindings: Vec<BodyBinding>,
    joints: Vec<JointBinding>,
}

fn rigid_body_shape(desc: &BodyDesc, world_scale: f32) -> Result<RigidBodyShape, String> {
    match desc.shape {
        0 => Ok(RigidBodyShape::Sphere {
            radius: desc.size.x * world_scale,
        }),
        1 => Ok(RigidBodyShape::Box {
            half_extents: desc.size.mmd_basis().scaled_array(world_scale),
        }),
        2 => Ok(RigidBodyShape::Capsule {
            radius: desc.size.x * world_scale,
            height: desc.size.y * world_scale,
        }),
        _ => Err(format!("unsupported rigid body shape {}", desc.shape)),
    }
}

impl Solver {
    #[cfg(test)]
    fn new(body_descs: &[BodyDesc], joint_descs: &[JointDesc]) -> Result<Self, String> {
        Self::new_with_world_scale(body_descs, joint_descs, DEFAULT_WORLD_SCALE)
    }

    fn new_with_world_scale(
        body_descs: &[BodyDesc],
        joint_descs: &[JointDesc],
        world_scale: f32,
    ) -> Result<Self, String> {
        if !world_scale.is_finite() || world_scale <= 0.0 {
            return Err("world scale must be positive and finite".to_owned());
        }
        let mut world = BulletWorld::new().map_err(|error| error.to_string())?;
        let mut bodies = Vec::with_capacity(body_descs.len());
        let mut bindings = Vec::with_capacity(body_descs.len());
        for desc in body_descs {
            let transform = desc.transform.mmd_basis();
            let bone_transform = desc.bone_transform.mmd_basis();
            let shape = rigid_body_shape(desc, world_scale)?;
            let handle = world
                .add_rigidbody(BulletBodyDesc {
                    shape,
                    position: transform.position.scaled_array(world_scale),
                    rotation_xyzw: transform.rotation.array(),
                    mass: if desc.mode == 0 { 0.0 } else { desc.mass },
                    linear_damping: desc.linear_damping,
                    angular_damping: desc.angular_damping,
                    friction: desc.friction,
                    restitution: desc.restitution,
                    collision_group: desc.collision_group.min(15) as u16,
                    collision_mask: desc.collision_mask as u16,
                })
                .map_err(|error| error.to_string())?;
            bodies.push(handle);
            bindings.push(BodyBinding {
                mode: desc.mode,
                has_bone: desc.has_bone != 0,
                body_from_bone: bone_transform.inverse().compose(transform),
                initial_body: transform,
                initial_animation_bone: bone_transform,
                animation_bone: bone_transform,
                bone_rotation_overridden: false,
                last_body_target: transform,
                applied_body_target: transform,
            });
        }
        let mut joints = Vec::with_capacity(joint_descs.len());
        for desc in joint_descs {
            let transform = desc.transform.mmd_basis();
            let body_a = *bodies
                .get(desc.body_a as usize)
                .ok_or_else(|| format!("joint body A {} is out of range", desc.body_a))?;
            let body_b = *bodies
                .get(desc.body_b as usize)
                .ok_or_else(|| format!("joint body B {} is out of range", desc.body_b))?;
            world
                .add_6dof_spring_joint(SixDofSpringJointDesc {
                    rigidbody_a: body_a,
                    rigidbody_b: body_b,
                    position: transform.position.scaled_array(world_scale),
                    rotation_xyzw: transform.rotation.array(),
                    translation_lower_limit: desc
                        .linear_lower
                        .mmd_basis()
                        .scaled_array(world_scale),
                    translation_upper_limit: desc
                        .linear_upper
                        .mmd_basis()
                        .scaled_array(world_scale),
                    rotation_lower_limit: desc.angular_upper.mmd_angular_basis().array(),
                    rotation_upper_limit: desc.angular_lower.mmd_angular_basis().array(),
                    spring_translation_factor: desc.linear_spring.mmd_basis().array(),
                    spring_rotation_factor: desc.angular_spring.mmd_basis().array(),
                })
                .map_err(|error| error.to_string())?;
            let body_a_transform = body_descs[desc.body_a as usize].transform.mmd_basis();
            let body_b_transform = body_descs[desc.body_b as usize].transform.mmd_basis();
            joints.push(JointBinding {
                body_a: desc.body_a as usize,
                body_b: desc.body_b as usize,
                frame_a: body_a_transform.inverse().compose(transform),
                frame_b: body_b_transform.inverse().compose(transform),
            });
        }
        world
            .set_solver_iterations(10)
            .map_err(|error| error.to_string())?;
        Ok(Self {
            world,
            world_scale,
            bodies,
            bindings,
            joints,
        })
    }

    fn set_gravity(&mut self, gravity: Vec3) -> Result<(), String> {
        self.world
            .set_gravity(gravity.mmd_basis().scaled_array(MMD_GRAVITY_SCALE))
            .map_err(|error| error.to_string())
    }

    fn set_iterations(&mut self, iterations: u32) -> Result<(), String> {
        self.world
            .set_solver_iterations(iterations.clamp(1, 128) as i32)
            .map_err(|error| error.to_string())
    }

    fn set_bone_target(&mut self, index: usize, target: Transform) -> Result<(), String> {
        let binding = self
            .bindings
            .get_mut(index)
            .ok_or_else(|| format!("rigid body {} is out of range", index))?;
        if !binding.has_bone {
            return Ok(());
        }
        let target = target.mmd_basis();
        binding.animation_bone = target;
        if binding.mode != 0 {
            return Ok(());
        }
        let translation_only =
            target.rotation.array() == binding.initial_animation_bone.rotation.array();
        let body_target = if translation_only {
            Transform {
                position: target.position.add(
                    binding
                        .initial_animation_bone
                        .position
                        .neg()
                        .add(binding.initial_body.position),
                ),
                rotation: binding.initial_body.rotation,
            }
        } else {
            target.compose(binding.body_from_bone)
        };
        binding.last_body_target = body_target;
        binding.bone_rotation_overridden = !translation_only;
        Ok(())
    }

    fn apply_world_delta(
        &mut self,
        first_index: usize,
        count: usize,
        delta: Transform,
    ) -> Result<(), String> {
        let delta = delta.mmd_basis();
        self.world
            .apply_world_delta(
                first_index,
                count,
                BulletTransform {
                    position: delta.position.scaled_array(self.world_scale),
                    rotation_xyzw: delta.rotation.array(),
                },
            )
            .map_err(|error| error.to_string())?;
        let end = first_index.saturating_add(count).min(self.bindings.len());
        for binding in &mut self.bindings[first_index.min(end)..end] {
            binding.last_body_target = delta.compose(binding.last_body_target);
            binding.applied_body_target = delta.compose(binding.applied_body_target);
        }
        Ok(())
    }

    fn guide_body(&mut self, index: usize, target: Transform, strength: f32) -> Result<(), String> {
        let handle = *self
            .bodies
            .get(index)
            .ok_or_else(|| format!("rigid body {} is out of range", index))?;
        let current = self
            .world
            .rigidbody_transform(handle)
            .map_err(|error| error.to_string())?;
        let target = target.mmd_basis();
        let factor = strength.clamp(0.0, 1.0);
        let inverse = 1.0 - factor;
        self.world
            .set_rigidbody_transform(
                handle,
                BulletTransform {
                    position: [
                        current.position[0] * inverse
                            + target.position.x * self.world_scale * factor,
                        current.position[1] * inverse
                            + target.position.y * self.world_scale * factor,
                        current.position[2] * inverse
                            + target.position.z * self.world_scale * factor,
                    ],
                    rotation_xyzw: Quat::from_array(current.rotation_xyzw)
                        .nlerp(target.rotation, factor)
                        .array(),
                },
            )
            .map_err(|error| error.to_string())
    }

    fn step(&mut self, dt: f32, substeps: u32) -> Result<(), String> {
        if !dt.is_finite() || dt <= 0.0 {
            return Err("delta time must be positive and finite".to_owned());
        }
        let max_substeps = substeps.clamp(1, 32);
        let fixed_step = 1.0 / 60.0;
        let simulated_dt = dt.min(fixed_step * max_substeps as f32);
        let step_count = ((simulated_dt / fixed_step).ceil().max(1.0) as u32).min(max_substeps);
        let step_seconds = simulated_dt / step_count as f32;
        for step_index in 1..=step_count {
            let factor = step_index as f32 / step_count as f32;
            for body_index in 0..self.bindings.len() {
                let binding = self.bindings[body_index];
                if binding.mode != 0 || !binding.has_bone {
                    continue;
                }
                let target = binding
                    .applied_body_target
                    .lerp(binding.last_body_target, factor);
                // Motion state only, as PMX Editor does: the step moves the body there
                // and derives its linear and angular velocity from the change.
                self.world
                    .set_rigidbody_motion_state_transform(
                        self.bodies[body_index],
                        BulletTransform {
                            position: target.position.scaled_array(self.world_scale),
                            rotation_xyzw: target.rotation.array(),
                        },
                    )
                    .map_err(|error| error.to_string())?;
            }
            self.world
                .step_with_fixed_substep(step_seconds, 1, fixed_step)
                .map_err(|error| error.to_string())?;
        }
        for binding in &mut self.bindings {
            if binding.mode == 0 && binding.has_bone {
                binding.applied_body_target = binding.last_body_target;
            }
        }
        Ok(())
    }

    /// What PMX Editor's SetData1 does to a bone-following body: its motion state
    /// becomes the matrix as it is given, and the next step derives the velocity.
    /// Simulated bodies are left alone. The targets `step` interpolates are not
    /// touched; a caller of this entry advances with `step_raw`.
    fn set_body_target_basis(&mut self, index: usize, target: BasisTransform) -> Result<(), String> {
        let binding = self
            .bindings
            .get(index)
            .ok_or_else(|| format!("rigid body {} is out of range", index))?;
        if binding.mode != 0 {
            return Ok(());
        }
        let handle = self.bodies[index];
        self.world
            .set_rigidbody_motion_state_matrix(
                handle,
                mmd_anim_physics_bullet::MatrixTransform {
                    position: target.position.scaled_array(self.world_scale),
                    basis_row_major: target.basis_row_major,
                },
            )
            .map_err(|error| error.to_string())
    }

    /// PMX Editor's SetData1 (`stop`) / SetData1b for a body of any mode: the motion
    /// state and the world transform take the matrix as it is given; with `stop` the
    /// linear and angular velocity become zero. Nothing else is touched.
    fn place_body_basis(
        &mut self,
        index: usize,
        target: BasisTransform,
        stop: bool,
    ) -> Result<(), String> {
        let handle = *self
            .bodies
            .get(index)
            .ok_or_else(|| format!("rigid body {} is out of range", index))?;
        self.world
            .place_rigidbody_matrix(
                handle,
                mmd_anim_physics_bullet::MatrixTransform {
                    position: target.position.scaled_array(self.world_scale),
                    basis_row_major: target.basis_row_major,
                },
                stop,
            )
            .map_err(|error| error.to_string())
    }

    /// PMX Editor's SetData1C(index, true): velocities and interpolation velocities
    /// zero, the interpolation transform takes the world transform, forces cleared.
    fn clear_body_motion(&mut self, index: usize) -> Result<(), String> {
        let handle = *self
            .bodies
            .get(index)
            .ok_or_else(|| format!("rigid body {} is out of range", index))?;
        self.world
            .clear_rigidbody_motion(handle)
            .map_err(|error| error.to_string())
    }

    /// One `stepSimulation(dt, max_substeps, 1/60)` call, nothing written before it.
    fn step_raw(&mut self, dt: f32, max_substeps: u32) -> Result<(), String> {
        if !dt.is_finite() || dt < 0.0 {
            return Err("delta time must be non-negative and finite".to_owned());
        }
        self.world
            .step_with_fixed_substep(dt, max_substeps.clamp(1, 32) as i32, 1.0 / 60.0)
            .map_err(|error| error.to_string())
    }

    fn basis_transforms(&self, output: &mut [BasisTransform]) -> Result<(), String> {
        if output.len() < self.bodies.len() {
            return Err("output basis transform buffer is too small".to_owned());
        }
        for (target, handle) in output.iter_mut().zip(&self.bodies) {
            let value = self
                .world
                .rigidbody_matrix(*handle)
                .map_err(|error| error.to_string())?;
            *target = BasisTransform {
                position: Vec3 {
                    x: value.position[0] / self.world_scale,
                    y: value.position[1] / self.world_scale,
                    z: value.position[2] / self.world_scale,
                },
                basis_row_major: value.basis_row_major,
            };
        }
        Ok(())
    }

    fn transforms(&self, output: &mut [Transform]) -> Result<(), String> {
        if output.len() < self.bodies.len() {
            return Err("output transform buffer is too small".to_owned());
        }
        for (target, handle) in output.iter_mut().zip(&self.bodies) {
            let value = self
                .world
                .rigidbody_transform(*handle)
                .map_err(|error| error.to_string())?;
            *target = Transform {
                position: Vec3 {
                    x: value.position[0] / self.world_scale,
                    y: value.position[1] / self.world_scale,
                    z: value.position[2] / self.world_scale,
                },
                rotation: Quat {
                    x: value.rotation_xyzw[0],
                    y: value.rotation_xyzw[1],
                    z: value.rotation_xyzw[2],
                    w: value.rotation_xyzw[3],
                },
            }
            .mmd_basis();
        }
        Ok(())
    }

    fn bone_transforms(&self, output: &mut [Transform]) -> Result<(), String> {
        if output.len() < self.bodies.len() {
            return Err("output bone transform buffer is too small".to_owned());
        }
        let mut body_transforms = vec![Transform::default(); self.bodies.len()];
        self.transforms(&mut body_transforms)?;
        for (index, target) in output.iter_mut().take(self.bodies.len()).enumerate() {
            let binding = self.bindings[index];
            if !binding.has_bone || binding.mode == 0 {
                *target = binding.animation_bone.mmd_basis();
                continue;
            }
            let body_transform = body_transforms[index].mmd_basis();
            let physics_bone = body_transform.compose(binding.body_from_bone.inverse());
            let result = if binding.mode == 2 {
                Transform {
                    position: binding.animation_bone.position,
                    rotation: physics_bone.rotation,
                }
            } else {
                physics_bone
            };
            *target = result.mmd_basis();
        }
        Ok(())
    }

    fn joint_states(&self, output: &mut [JointState]) -> Result<(), String> {
        if output.len() < self.joints.len() {
            return Err("output joint state buffer is too small".to_owned());
        }
        let mut body_transforms = vec![Transform::default(); self.bodies.len()];
        self.transforms(&mut body_transforms)?;
        for transform in &mut body_transforms {
            *transform = transform.mmd_basis();
        }
        for (target, binding) in output.iter_mut().zip(&self.joints) {
            *target = JointState {
                frame_a: body_transforms[binding.body_a]
                    .compose(binding.frame_a)
                    .mmd_basis(),
                frame_b: body_transforms[binding.body_b]
                    .compose(binding.frame_b)
                    .mmd_basis(),
            };
        }
        Ok(())
    }

    fn snapshot_size(&self) -> usize {
        SNAPSHOT_HEADER_SIZE
            + self.bodies.len() * SNAPSHOT_BODY_SIZE
            + self.bindings.len() * SNAPSHOT_BINDING_SIZE
    }

    fn write_snapshot(&self) -> Result<Vec<u8>, String> {
        let states = self
            .world
            .rigidbody_states()
            .map_err(|error| error.to_string())?;
        if states.len() != self.bodies.len() || self.bindings.len() != self.bodies.len() {
            return Err("solver snapshot topology is inconsistent".to_owned());
        }
        let mut output = Vec::with_capacity(self.snapshot_size());
        output.extend_from_slice(SNAPSHOT_MAGIC);
        push_u32(&mut output, SNAPSHOT_VERSION);
        push_u32(&mut output, states.len() as u32);
        push_u32(&mut output, self.bindings.len() as u32);
        push_f32(&mut output, self.world_scale);
        for state in states {
            push_f32_slice(&mut output, &state.position);
            push_f32_slice(&mut output, &state.rotation_xyzw);
            push_f32_slice(&mut output, &state.interpolation_position);
            push_f32_slice(&mut output, &state.interpolation_rotation_xyzw);
            push_f32_slice(&mut output, &state.linear_velocity);
            push_f32_slice(&mut output, &state.angular_velocity);
            push_f32_slice(&mut output, &state.interpolation_linear_velocity);
            push_f32_slice(&mut output, &state.interpolation_angular_velocity);
            push_f32_slice(&mut output, &state.total_force);
            push_f32_slice(&mut output, &state.total_torque);
            push_i32(&mut output, state.activation_state);
            push_f32(&mut output, state.deactivation_time);
        }
        for binding in &self.bindings {
            push_transform(&mut output, binding.animation_bone);
            push_u32(&mut output, binding.bone_rotation_overridden as u32);
        }
        Ok(output)
    }

    fn restore_snapshot(&mut self, input: &[u8]) -> Result<(), String> {
        if input.len() != self.snapshot_size() || input.get(..4) != Some(SNAPSHOT_MAGIC) {
            return Err("solver snapshot size or magic does not match".to_owned());
        }
        let mut cursor = 4;
        let version = read_u32(input, &mut cursor)?;
        let body_count = read_u32(input, &mut cursor)? as usize;
        let binding_count = read_u32(input, &mut cursor)? as usize;
        let world_scale = read_f32(input, &mut cursor)?;
        if version != SNAPSHOT_VERSION
            || body_count != self.bodies.len()
            || binding_count != self.bindings.len()
            || world_scale.to_bits() != self.world_scale.to_bits()
        {
            return Err("solver snapshot metadata does not match".to_owned());
        }
        let mut states = Vec::with_capacity(body_count);
        for _ in 0..body_count {
            states.push(RigidBodyState {
                position: read_f32_array(input, &mut cursor)?,
                rotation_xyzw: read_f32_array(input, &mut cursor)?,
                interpolation_position: read_f32_array(input, &mut cursor)?,
                interpolation_rotation_xyzw: read_f32_array(input, &mut cursor)?,
                linear_velocity: read_f32_array(input, &mut cursor)?,
                angular_velocity: read_f32_array(input, &mut cursor)?,
                interpolation_linear_velocity: read_f32_array(input, &mut cursor)?,
                interpolation_angular_velocity: read_f32_array(input, &mut cursor)?,
                total_force: read_f32_array(input, &mut cursor)?,
                total_torque: read_f32_array(input, &mut cursor)?,
                activation_state: read_i32(input, &mut cursor)?,
                deactivation_time: read_f32(input, &mut cursor)?,
            });
        }
        let mut binding_states = Vec::with_capacity(binding_count);
        for _ in 0..binding_count {
            binding_states.push((
                read_transform(input, &mut cursor)?,
                read_u32(input, &mut cursor)? != 0,
            ));
        }
        if cursor != input.len() {
            return Err("solver snapshot has trailing data".to_owned());
        }
        self.world
            .set_rigidbody_states(&states)
            .map_err(|error| error.to_string())?;
        for (binding, (animation_bone, rotation_overridden)) in
            self.bindings.iter_mut().zip(binding_states)
        {
            binding.animation_bone = animation_bone;
            binding.bone_rotation_overridden = rotation_overridden;
            let body_target = if rotation_overridden {
                animation_bone.compose(binding.body_from_bone)
            } else {
                Transform {
                    position: animation_bone.position.add(
                        binding
                            .initial_animation_bone
                            .position
                            .neg()
                            .add(binding.initial_body.position),
                    ),
                    rotation: binding.initial_body.rotation,
                }
            };
            binding.last_body_target = body_target;
            binding.applied_body_target = body_target;
        }
        Ok(())
    }
}

fn push_u32(output: &mut Vec<u8>, value: u32) {
    output.extend_from_slice(&value.to_le_bytes());
}

fn push_i32(output: &mut Vec<u8>, value: i32) {
    output.extend_from_slice(&value.to_le_bytes());
}

fn push_f32(output: &mut Vec<u8>, value: f32) {
    output.extend_from_slice(&value.to_bits().to_le_bytes());
}

fn push_f32_slice(output: &mut Vec<u8>, values: &[f32]) {
    for value in values {
        push_f32(output, *value);
    }
}

fn push_transform(output: &mut Vec<u8>, value: Transform) {
    push_f32_slice(output, &value.position.array());
    push_f32_slice(output, &value.rotation.array());
}

fn read_bytes<const N: usize>(input: &[u8], cursor: &mut usize) -> Result<[u8; N], String> {
    let end = cursor.saturating_add(N);
    let Some(value) = input.get(*cursor..end) else {
        return Err("solver snapshot ended unexpectedly".to_owned());
    };
    *cursor = end;
    value
        .try_into()
        .map_err(|_| "solver snapshot field size is invalid".to_owned())
}

fn read_u32(input: &[u8], cursor: &mut usize) -> Result<u32, String> {
    Ok(u32::from_le_bytes(read_bytes(input, cursor)?))
}

fn read_i32(input: &[u8], cursor: &mut usize) -> Result<i32, String> {
    Ok(i32::from_le_bytes(read_bytes(input, cursor)?))
}

fn read_f32(input: &[u8], cursor: &mut usize) -> Result<f32, String> {
    Ok(f32::from_bits(read_u32(input, cursor)?))
}

fn read_f32_array<const N: usize>(input: &[u8], cursor: &mut usize) -> Result<[f32; N], String> {
    let mut output = [0.0; N];
    for value in &mut output {
        *value = read_f32(input, cursor)?;
    }
    Ok(output)
}

fn read_transform(input: &[u8], cursor: &mut usize) -> Result<Transform, String> {
    let position = read_f32_array::<3>(input, cursor)?;
    let rotation = read_f32_array::<4>(input, cursor)?;
    Ok(Transform {
        position: Vec3 {
            x: position[0],
            y: position[1],
            z: position[2],
        },
        rotation: Quat {
            x: rotation[0],
            y: rotation[1],
            z: rotation[2],
            w: rotation[3],
        },
    })
}

fn ffi_guard<T: Copy>(fallback: T, callback: impl FnOnce() -> T) -> T {
    catch_unwind(AssertUnwindSafe(callback)).unwrap_or(fallback)
}

#[unsafe(no_mangle)]
pub extern "C" fn mmd_solver_abi_version() -> u32 {
    ABI_VERSION
}

#[unsafe(no_mangle)]
pub extern "C" fn mmd_solver_pmx_euler_to_blender_quaternion(
    euler: Vec3,
    output: *mut Quat,
) -> i32 {
    if output.is_null() {
        return -1;
    }
    let value = quaternion_rotation_yaw_pitch_roll(euler.y, euler.x, euler.z);
    unsafe {
        *output = Quat {
            x: value[0],
            y: value[1],
            z: value[2],
            w: value[3],
        }
        .mmd_basis();
    }
    0
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `bodies` must reference `body_count` readable descriptors. When `joint_count` is nonzero,
/// `joints` must reference `joint_count` readable descriptors.
pub unsafe extern "C" fn mmd_solver_create(
    bodies: *const BodyDesc,
    body_count: u32,
    joints: *const JointDesc,
    joint_count: u32,
    world_scale: f32,
) -> *mut c_void {
    ffi_guard(ptr::null_mut(), || {
        if bodies.is_null() || (joint_count > 0 && joints.is_null()) {
            return ptr::null_mut();
        }
        let body_slice = unsafe { slice::from_raw_parts(bodies, body_count as usize) };
        let joint_slice = if joint_count == 0 {
            &[]
        } else {
            unsafe { slice::from_raw_parts(joints, joint_count as usize) }
        };
        Solver::new_with_world_scale(body_slice, joint_slice, world_scale)
            .map(|solver| Box::into_raw(Box::new(solver)) as *mut c_void)
            .unwrap_or(ptr::null_mut())
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be null or a live handle returned by `mmd_solver_create` that has not been
/// destroyed previously.
pub unsafe extern "C" fn mmd_solver_destroy(handle: *mut c_void) {
    if !handle.is_null() {
        unsafe {
            drop(Box::from_raw(handle as *mut Solver));
        }
    }
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_set_gravity(handle: *mut c_void, gravity: Vec3) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.set_gravity(gravity).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be null or a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_set_iterations(handle: *mut c_void, iterations: u32) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.set_iterations(iterations).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_set_bone_target(
    handle: *mut c_void,
    index: u32,
    target: Transform,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.set_bone_target(index as usize, target).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn mmd_solver_apply_world_delta(
    handle: *mut c_void,
    first_index: u32,
    count: u32,
    delta: Transform,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver
            .apply_world_delta(first_index as usize, count as usize, delta)
            .is_ok() as i32
    })
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn mmd_solver_snapshot_size(handle: *mut c_void) -> u32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_ref() }) else {
            return 0;
        };
        solver.snapshot_size().try_into().unwrap_or(0)
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `output` must reference writable storage for at least `capacity` bytes.
pub unsafe extern "C" fn mmd_solver_write_snapshot(
    handle: *mut c_void,
    output: *mut u8,
    capacity: u32,
) -> u32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_ref() }) else {
            return 0;
        };
        let Ok(snapshot) = solver.write_snapshot() else {
            return 0;
        };
        if output.is_null() || capacity < snapshot.len() as u32 {
            return 0;
        }
        unsafe {
            ptr::copy_nonoverlapping(snapshot.as_ptr(), output, snapshot.len());
        }
        snapshot.len() as u32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `input` must reference `size` readable bytes.
pub unsafe extern "C" fn mmd_solver_restore_snapshot(
    handle: *mut c_void,
    input: *const u8,
    size: u32,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        if input.is_null() {
            return 0;
        }
        let snapshot = unsafe { slice::from_raw_parts(input, size as usize) };
        solver.restore_snapshot(snapshot).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn mmd_solver_guide_body(
    handle: *mut c_void,
    index: u32,
    target: Transform,
    strength: f32,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.guide_body(index as usize, target, strength).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_step(handle: *mut c_void, dt: f32, substeps: u32) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.step(dt, substeps).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_step_raw(
    handle: *mut c_void,
    dt: f32,
    max_substeps: u32,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.step_raw(dt, max_substeps).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_set_body_target_basis(
    handle: *mut c_void,
    index: u32,
    target: BasisTransform,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.set_body_target_basis(index as usize, target).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_place_body_basis(
    handle: *mut c_void,
    index: u32,
    target: BasisTransform,
    stop: u32,
) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver
            .place_body_basis(index as usize, target, stop != 0)
            .is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`.
pub unsafe extern "C" fn mmd_solver_clear_body_motion(handle: *mut c_void, index: u32) -> i32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_mut() }) else {
            return 0;
        };
        solver.clear_body_motion(index as usize).is_ok() as i32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`, and `output` must reference
/// writable storage for at least `capacity` transforms.
pub unsafe extern "C" fn mmd_solver_get_basis_transforms(
    handle: *mut c_void,
    output: *mut BasisTransform,
    capacity: u32,
) -> u32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_ref() }) else {
            return 0;
        };
        if output.is_null() || capacity < solver.bodies.len() as u32 {
            return 0;
        }
        let result = unsafe { slice::from_raw_parts_mut(output, solver.bodies.len()) };
        if solver.basis_transforms(result).is_err() {
            return 0;
        }
        solver.bodies.len() as u32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be a live handle returned by `mmd_solver_create`, and `output` must reference
/// writable storage for at least `capacity` transforms.
pub unsafe extern "C" fn mmd_solver_get_transforms(
    handle: *mut c_void,
    output: *mut Transform,
    capacity: u32,
) -> u32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_ref() }) else {
            return 0;
        };
        if output.is_null() || capacity < solver.bodies.len() as u32 {
            return 0;
        }
        let result = unsafe { slice::from_raw_parts_mut(output, solver.bodies.len()) };
        if solver.transforms(result).is_err() {
            return 0;
        }
        solver.bodies.len() as u32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be live and `output` must reference writable storage for `capacity` transforms.
pub unsafe extern "C" fn mmd_solver_get_bone_transforms(
    handle: *mut c_void,
    output: *mut Transform,
    capacity: u32,
) -> u32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_ref() }) else {
            return 0;
        };
        if output.is_null() || capacity < solver.bodies.len() as u32 {
            return 0;
        }
        let result = unsafe { slice::from_raw_parts_mut(output, solver.bodies.len()) };
        if solver.bone_transforms(result).is_err() {
            return 0;
        }
        solver.bodies.len() as u32
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `handle` must be live and `output` must reference writable storage for `capacity` states.
pub unsafe extern "C" fn mmd_solver_get_joint_states(
    handle: *mut c_void,
    output: *mut JointState,
    capacity: u32,
) -> u32 {
    ffi_guard(0, || {
        let Some(solver) = (unsafe { (handle as *mut Solver).as_ref() }) else {
            return 0;
        };
        if output.is_null() || capacity < solver.joints.len() as u32 {
            return 0;
        }
        let result = unsafe { slice::from_raw_parts_mut(output, solver.joints.len()) };
        if solver.joint_states(result).is_err() {
            return 0;
        }
        solver.joints.len() as u32
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bullet_dynamic_body_falls() {
        let body = BodyDesc {
            mode: 1,
            shape: 0,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            ..BodyDesc::default()
        };
        let mut solver = Solver::new(&[body], &[]).unwrap();
        solver
            .set_gravity(Vec3 {
                x: 0.0,
                y: 0.0,
                z: -9.80665,
            })
            .unwrap();
        solver.step(1.0 / 60.0, 2).unwrap();
        let mut output = [Transform::default()];
        solver.transforms(&mut output).unwrap();
        assert!(output[0].position.z < 0.0);
    }

    #[test]
    fn solver_snapshot_restores_deterministic_motion() {
        let body = BodyDesc {
            mode: 1,
            shape: 0,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: 5.0,
                },
                rotation: Quat::default(),
            },
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            collision_mask: u16::MAX as u32,
            ..BodyDesc::default()
        };
        let mut solver = Solver::new_with_world_scale(&[body], &[], 1.0).unwrap();
        solver
            .set_gravity(Vec3 {
                x: 0.0,
                y: 0.0,
                z: -9.8,
            })
            .unwrap();
        for _ in 0..17 {
            solver.step(1.0 / 60.0, 10).unwrap();
        }
        let checkpoint = solver.write_snapshot().unwrap();
        for _ in 0..11 {
            solver.step(1.0 / 60.0, 10).unwrap();
        }
        let expected = solver.write_snapshot().unwrap();
        solver.restore_snapshot(&checkpoint).unwrap();
        for _ in 0..11 {
            solver.step(1.0 / 60.0, 10).unwrap();
        }
        assert_eq!(solver.write_snapshot().unwrap(), expected);
    }

    #[test]
    fn mmd_ground_plane_supports_dynamic_bodies() {
        let body = BodyDesc {
            mode: 1,
            shape: 0,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: 2.0,
                },
                rotation: Quat::default(),
            },
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            collision_mask: u16::MAX as u32,
            ..BodyDesc::default()
        };
        let mut solver = Solver::new_with_world_scale(&[body], &[], 1.0).unwrap();
        solver
            .set_gravity(Vec3 {
                x: 0.0,
                y: 0.0,
                z: -9.8,
            })
            .unwrap();
        for _ in 0..300 {
            solver.step(1.0 / 60.0, 10).unwrap();
        }
        let mut output = [Transform::default()];
        solver.transforms(&mut output).unwrap();
        assert!(
            (output[0].position.z - 0.2).abs() < 1.0e-3,
            "unexpected resting height {}",
            output[0].position.z
        );
    }

    #[test]
    fn max_substeps_does_not_change_a_60_hz_step_when_capacity_is_sufficient() {
        let body = BodyDesc {
            mode: 1,
            shape: 0,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            ..BodyDesc::default()
        };
        let mut solver_two = Solver::new(&[body], &[]).unwrap();
        let mut solver_ten = Solver::new(&[body], &[]).unwrap();
        for solver in [&mut solver_two, &mut solver_ten] {
            solver
                .set_gravity(Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: -9.80665,
                })
                .unwrap();
        }
        solver_two.step(1.0 / 60.0, 2).unwrap();
        solver_ten.step(1.0 / 60.0, 10).unwrap();
        let mut output_two = [Transform::default()];
        let mut output_ten = [Transform::default()];
        solver_two.transforms(&mut output_two).unwrap();
        solver_ten.transforms(&mut output_ten).unwrap();
        assert!((output_two[0].position.z - output_ten[0].position.z).abs() < 1.0e-6);
    }

    #[test]
    fn bone_following_body_carries_the_velocity_of_its_target() {
        let anchor = BodyDesc {
            mode: 0,
            shape: 0,
            has_bone: 1,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            collision_mask: u16::MAX as u32,
            ..BodyDesc::default()
        };
        let mut solver = Solver::new_with_world_scale(&[anchor], &[], 1.0).unwrap();
        for step in 1..=3 {
            solver
                .set_bone_target(
                    0,
                    Transform {
                        position: Vec3 {
                            x: 0.25 * step as f32,
                            y: 0.0,
                            z: 0.0,
                        },
                        rotation: Quat::default(),
                    },
                )
                .unwrap();
            solver.step(1.0 / 60.0, 10).unwrap();
        }
        let state = solver.world.rigidbody_states().unwrap()[0];
        // 0.25 units in one 60 Hz step.
        assert!((state.linear_velocity[0] - 15.0).abs() < 1.0e-3);
        assert!(state.linear_velocity[1].abs() < 1.0e-6);
        assert!(state.linear_velocity[2].abs() < 1.0e-6);
        let mut output = [Transform::default(); 1];
        solver.transforms(&mut output).unwrap();
        assert!((output[0].position.x - 0.75).abs() < 1.0e-6);
    }

    #[test]
    fn placed_body_takes_the_matrix_and_stops() {
        let falling = BodyDesc {
            mode: 1,
            shape: 0,
            // High above the ground plane.
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: 20.0,
                },
                rotation: Quat::default(),
            },
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            collision_mask: u16::MAX as u32,
            ..BodyDesc::default()
        };
        let mut solver = Solver::new_with_world_scale(&[falling], &[], 1.0).unwrap();
        solver
            .set_gravity(Vec3 {
                x: 0.0,
                y: 0.0,
                z: -9.8,
            })
            .unwrap();
        for _ in 0..5 {
            solver.step_raw(1.0 / 60.0, 10).unwrap();
        }
        assert!(solver.world.rigidbody_states().unwrap()[0].linear_velocity[1] < -1.0);
        let target = BasisTransform {
            position: Vec3 {
                x: 1.5,
                y: 2.5,
                z: -3.5,
            },
            basis_row_major: [0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0],
        };
        // SetData1b: moved, still falling.
        solver.place_body_basis(0, target, false).unwrap();
        let mut output = [BasisTransform::default(); 1];
        solver.basis_transforms(&mut output).unwrap();
        assert_eq!(output[0].position.array(), [1.5, 2.5, -3.5]);
        assert_eq!(output[0].basis_row_major, target.basis_row_major);
        assert!(solver.world.rigidbody_states().unwrap()[0].linear_velocity[1] < -1.0);
        // SetData1: moved and stopped.
        solver.place_body_basis(0, target, true).unwrap();
        let state = solver.world.rigidbody_states().unwrap()[0];
        assert_eq!(state.linear_velocity, [0.0, 0.0, 0.0]);
        assert_eq!(state.angular_velocity, [0.0, 0.0, 0.0]);
        solver.clear_body_motion(0).unwrap();
        solver.basis_transforms(&mut output).unwrap();
        assert_eq!(output[0].position.array(), [1.5, 2.5, -3.5]);
    }

    #[test]
    fn skipped_animation_frame_matches_intermediate_kinematic_targets() {
        let anchor = BodyDesc {
            mode: 0,
            shape: 0,
            has_bone: 1,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            collision_mask: u16::MAX as u32,
            ..BodyDesc::default()
        };
        let dynamic = BodyDesc {
            mode: 1,
            shape: 0,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: -1.0,
                },
                rotation: Quat::default(),
            },
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            collision_mask: u16::MAX as u32,
            ..BodyDesc::default()
        };
        let joint = JointDesc {
            body_a: 0,
            body_b: 1,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: -0.5,
                },
                rotation: Quat::default(),
            },
            ..JointDesc::default()
        };
        let mut sequential = Solver::new(&[anchor, dynamic], &[joint]).unwrap();
        let mut skipped = Solver::new(&[anchor, dynamic], &[joint]).unwrap();
        let target = |x| Transform {
            position: Vec3 { x, y: 0.0, z: 0.0 },
            rotation: Quat::default(),
        };

        sequential.set_bone_target(0, target(1.0)).unwrap();
        sequential.step(1.0 / 60.0, 10).unwrap();
        sequential.set_bone_target(0, target(2.0)).unwrap();
        sequential.step(1.0 / 60.0, 10).unwrap();
        skipped.set_bone_target(0, target(2.0)).unwrap();
        skipped.step(1.0 / 30.0, 10).unwrap();

        let mut sequential_output = [Transform::default(); 2];
        let mut skipped_output = [Transform::default(); 2];
        sequential.transforms(&mut sequential_output).unwrap();
        skipped.transforms(&mut skipped_output).unwrap();
        for (sequential_value, skipped_value) in sequential_output[1]
            .position
            .array()
            .into_iter()
            .zip(skipped_output[1].position.array())
        {
            assert!((sequential_value - skipped_value).abs() < 1.0e-4);
        }
    }

    #[test]
    fn pmx_quaternion_matches_slimdx_float_bits() {
        let value = quaternion_rotation_yaw_pitch_roll(-0.2, 0.1, 0.3);
        assert_eq!(value[0].to_bits(), 0x3d0c5f89);
        assert_eq!(value[1].to_bits(), 0xbdd92149);
        assert_eq!(value[2].to_bits(), 0x3e1d1f32);
        assert_eq!(value[3].to_bits(), 0x3f7b5aed);
    }

    #[test]
    fn translated_static_body_survives_the_next_step() {
        let body = BodyDesc {
            mode: 0,
            shape: 0,
            has_bone: 1,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            ..BodyDesc::default()
        };
        let mut solver = Solver::new_with_world_scale(&[body], &[], 1.0).unwrap();
        let target = Transform {
            position: Vec3 {
                x: 0.5,
                y: 0.25,
                z: -0.125,
            },
            rotation: Quat::default(),
        };
        solver.set_bone_target(0, target).unwrap();
        solver.step(1.0 / 60.0, 10).unwrap();
        let mut output = [Transform::default()];
        solver.transforms(&mut output).unwrap();
        assert_eq!(output[0].position.array(), target.position.array());
    }

    #[test]
    fn canceled_static_bone_rotation_restores_initial_body_rotation() {
        let body = BodyDesc {
            mode: 0,
            shape: 0,
            has_bone: 1,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            ..BodyDesc::default()
        };
        let mut solver = Solver::new_with_world_scale(&[body], &[], 1.0).unwrap();
        solver
            .set_bone_target(
                0,
                Transform {
                    position: Vec3::default(),
                    rotation: Quat {
                        x: 0.0,
                        y: 0.0,
                        z: 0.24740396,
                        w: 0.9689124,
                    },
                },
            )
            .unwrap();
        solver.set_bone_target(0, Transform::default()).unwrap();

        let mut output = [Transform::default()];
        solver.transforms(&mut output).unwrap();
        assert_eq!(output[0].rotation.array(), Quat::default().array());
    }

    #[test]
    fn independent_import_scale_instances_match_in_mmd_space() {
        fn body_for_import_scale(import_scale: f32) -> BodyDesc {
            BodyDesc {
                mode: 1,
                shape: 0,
                transform: Transform {
                    position: Vec3 {
                        x: 0.0,
                        y: 0.0,
                        z: import_scale,
                    },
                    rotation: Quat::default(),
                },
                size: Vec3 {
                    x: 0.2 * import_scale,
                    y: 0.2 * import_scale,
                    z: 0.2 * import_scale,
                },
                mass: 1.0,
                ..BodyDesc::default()
            }
        }

        let mut solver_008 =
            Solver::new_with_world_scale(&[body_for_import_scale(0.08)], &[], 12.5).unwrap();
        let mut solver_010 =
            Solver::new_with_world_scale(&[body_for_import_scale(0.1)], &[], 10.0).unwrap();
        for solver in [&mut solver_008, &mut solver_010] {
            solver
                .set_gravity(Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: -9.8,
                })
                .unwrap();
        }
        for _ in 0..60 {
            solver_008.step(1.0 / 60.0, 2).unwrap();
            solver_010.step(1.0 / 60.0, 10).unwrap();
        }
        let mut output_008 = [Transform::default()];
        let mut output_010 = [Transform::default()];
        solver_008.transforms(&mut output_008).unwrap();
        solver_010.transforms(&mut output_010).unwrap();
        let mmd_z_008 = output_008[0].position.z / 0.08;
        let mmd_z_010 = output_010[0].position.z / 0.1;
        assert!((mmd_z_008 - mmd_z_010).abs() < 1.0e-5);
    }

    #[test]
    fn bullet_joint_is_created_in_input_order() {
        let anchor = BodyDesc {
            mode: 0,
            shape: 0,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            ..BodyDesc::default()
        };
        let dynamic = BodyDesc {
            mode: 1,
            shape: 0,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: -1.0,
                },
                rotation: Quat::default(),
            },
            ..BodyDesc::default()
        };
        let joint = JointDesc {
            body_a: 0,
            body_b: 1,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: -0.5,
                },
                rotation: Quat::default(),
            },
            ..JointDesc::default()
        };
        let solver = Solver::new(&[anchor, dynamic], &[joint]).unwrap();
        assert_eq!(solver.world.constraint_count().unwrap(), 1);
    }

    #[test]
    fn dynamic_bone_target_preserves_animation_position_without_teleporting_body() {
        let body = BodyDesc {
            mode: 2,
            shape: 0,
            transform: Transform {
                position: Vec3 {
                    x: 0.0,
                    y: 0.0,
                    z: 1.0,
                },
                rotation: Quat::default(),
            },
            bone_transform: Transform::default(),
            has_bone: 1,
            size: Vec3 {
                x: 0.2,
                y: 0.2,
                z: 0.2,
            },
            mass: 1.0,
            ..BodyDesc::default()
        };
        let mut solver = Solver::new(&[body], &[]).unwrap();
        solver
            .set_bone_target(
                0,
                Transform {
                    position: Vec3 {
                        x: 5.0,
                        y: 0.0,
                        z: 0.0,
                    },
                    rotation: Quat::default(),
                },
            )
            .unwrap();

        let mut bodies = [Transform::default()];
        solver.transforms(&mut bodies).unwrap();
        assert!(bodies[0].position.x.abs() < 1.0e-6);

        let mut bones = [Transform::default()];
        solver.bone_transforms(&mut bones).unwrap();
        assert!((bones[0].position.x - 5.0).abs() < 1.0e-6);
    }

    #[test]
    fn joint_frames_share_the_authored_world_position_at_bind() {
        let bodies = [
            BodyDesc {
                mode: 0,
                shape: 0,
                transform: Transform {
                    position: Vec3 {
                        x: -1.0,
                        y: 0.0,
                        z: 0.0,
                    },
                    rotation: Quat::default(),
                },
                size: Vec3 {
                    x: 0.2,
                    y: 0.2,
                    z: 0.2,
                },
                ..BodyDesc::default()
            },
            BodyDesc {
                mode: 1,
                shape: 0,
                transform: Transform {
                    position: Vec3 {
                        x: 1.0,
                        y: 0.0,
                        z: 0.0,
                    },
                    rotation: Quat::default(),
                },
                size: Vec3 {
                    x: 0.2,
                    y: 0.2,
                    z: 0.2,
                },
                mass: 1.0,
                ..BodyDesc::default()
            },
        ];
        let joint = JointDesc {
            body_a: 0,
            body_b: 1,
            transform: Transform::default(),
            ..JointDesc::default()
        };
        let solver = Solver::new(&bodies, &[joint]).unwrap();
        let mut states = [JointState::default()];
        solver.joint_states(&mut states).unwrap();
        let difference = states[0].frame_a.position.x - states[0].frame_b.position.x;
        assert!(difference.abs() < 1.0e-6);
    }

    #[test]
    fn blender_basis_round_trips_through_mmd_space() {
        let transform = Transform {
            position: Vec3 {
                x: 1.0,
                y: 2.0,
                z: 3.0,
            },
            rotation: Quat {
                x: 0.1,
                y: 0.2,
                z: 0.3,
                w: 0.9,
            },
        };
        let round_trip = transform.mmd_basis().mmd_basis();
        assert_eq!(round_trip.position.array(), transform.position.array());
        assert_eq!(round_trip.rotation.array(), transform.rotation.array());

        let blender_lower = Vec3 {
            x: -0.5,
            y: -0.25,
            z: -1.0,
        };
        let blender_upper = Vec3 {
            x: 0.75,
            y: 0.5,
            z: 1.25,
        };
        assert_eq!(
            blender_upper.mmd_angular_basis().array(),
            [-0.75, -1.25, -0.5]
        );
        assert_eq!(blender_lower.mmd_angular_basis().array(), [0.5, 1.0, 0.25]);
    }

    #[test]
    fn blender_box_half_extents_are_reordered_for_mmd_y_up_space() {
        let body = BodyDesc {
            shape: 1,
            size: Vec3 {
                x: 2.0,
                y: 3.0,
                z: 5.0,
            },
            ..BodyDesc::default()
        };
        let shape = rigid_body_shape(&body, 10.0).unwrap();
        assert_eq!(
            shape,
            RigidBodyShape::Box {
                half_extents: [20.0, 50.0, 30.0],
            }
        );
    }
}

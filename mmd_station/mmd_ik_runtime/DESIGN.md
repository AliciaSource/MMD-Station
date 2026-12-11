# MMD IK Runtime

## Accepted boundary

The production add-on must evaluate PMX/VMD bones independently. It must not
launch, inject, automate, call, or require MikuMikuDance or MMDBridge.

The retained Python layer currently owns only:

- canonical/runtime armature separation;
- model and armature selectors;
- synchronized Armature Modifier switching for all model meshes;
- switching locks while physics preview is running;
- transactional canonical binding during `mmd_tools` PMX export;
- source IK and Bone Morph values kept bit for bit during export wherever the
  exported value equals the source within rounding; values edited in Blender
  are exported as edited.

The native C++ evaluator directly consumes original PMX/VMD bytes and implements
VMD interpolation, Bone Morph, Append Transform, PMX transform-level ordering,
IK enable tracks, CCD IK, fixed axes, IK link limits, and after-physics feedback.
MMD is used only by development tests as an external oracle; it is never part
of the installed runtime path.

An Action imported by `mmd_tools` is used only to recover the original VMD path,
start frame, and SHA-256. Exact evaluation never consumes Blender-converted
quaternion curves. A changed source file is rejected until the VMD is imported
again or a different raw VMD is explicitly selected.

## Physics order

The IK runtime and the physics preview do not share a session. With the default
pose source the preview reads the pose Blender evaluated, IK output included, and
the IK runtime never sees the solver.

The preview's "MMD 原生求值" pose source (`physics_preview/mmd_pose_source.py`)
owns a second evaluator instance on the same PMX and VMD bytes. Once per physics
step of 1/60 s it calls `spx_mmd_bone_evaluate_step`, which continues from the
previous evaluation whatever the distance in time (second-level IK keeps its
result from step to step in MikuMikuDance), hands the bone-following bodies
`spx_mmd_bone_rigid_matrices` unchanged, and after the step feeds every simulated
body back with `spx_mmd_bone_set_external_rigid_matrices_mmd` and
`spx_mmd_bone_commit_external`, because bones below simulated bones depend on it.
Nothing of that instance is written to the armature; what the user sees on
non-physics bones is still Blender's pose, or the IK runtime's output where it is on.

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

## What the takeover evaluates

Blender's bones and action are what counts; the source files are read where they
still say the same, because they are exact and Blender's copies are rounded.

- **Bones.** `model_definition.py` compares the bones the taken-over IK depends on
  with the source PMX. Unchanged ones are evaluated from the source PMX, otherwise
  from a PMX of the current bones exported to memory. `Session.bone_settings` holds
  the settings that can change without a new model (IK limits, iterations, append,
  fixed axis); the depsgraph handler rebuilds the session when they do.
- **Motion.** `mmd_tools` leaves the VMD path and start frame on the action.
  `vmd_motion.py` compares the curves of the bones the IK depends on with that file,
  converted the way `mmd_tools` converts them. While they agree, a frame is evaluated
  from the VMD, frame by frame from the last one, which also gives IK its history.
  Otherwise, and for poses made by hand, for bones nothing animates that stand
  somewhere, before the start frame, and where an IK switch (`mmd_ik_toggle`) differs
  from the file, the solver is given the pose Blender evaluated.
- **Edits.** Every frame change reports all actions as updated, edited or not. An edit
  makes Blender copy the action for evaluation again; `_action_edited` leaves a mark on
  that copy and compares the motion again only when the mark is gone.
- **Offline.** The fast bake poses a copy of the armature without the scene.
  `open_copy` gives it its own solver instance; `solve_copy` puts the IK result on the
  copy, `restore_copy` takes it off before the next frame.

Whoever writes a remembered pose back onto the armature leaves out
`owned_bone_names(root)`. Those bones show a result; written back, it would count as
posed by hand.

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

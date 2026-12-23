# Release Notes

## Unreleased

- Fix physics not moving during playback in "Blender Display" when one model is previewed. This was broken in v1.0.4: the preview waited for an update Blender does not report when the frame changes. Every frame now shows the physics of that frame, the same as a bake writes, also when the motion has keys on physics bones; before v1.0.4 such bones (often the breast bones) flickered between physics and motion.

- Jumping to another frame during playback starts the physics again from the pose of that frame. A jump forward used to drag every body there and throw hair and clothes about; a jump back, or one while stopped, showed the pose of the frame the preview was started on.

- Fast Mode: bones that take part of the movement of a physics bone through an append transform now move with it. On models whose breast skin is weighted to such bones, the skin was up to 18 degrees off. Physics also advances in whole 1/60 s steps, so the result no longer depends on the refresh rate.

- "Playback Bake" and continued bakes no longer start from the pose an earlier bake left on the physics bones; they now give the same result as "Fast Bake".

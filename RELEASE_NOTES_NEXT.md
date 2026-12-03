# Release Notes

## Unreleased

- Fix split meshes disappearing after stopping a whole-model physics preview when they sit directly in the Scene Collection. Source meshes now return to every original collection, including a scene's root collection, with their visibility restored.

- Speed up the physics preview write-back: solver results are resolved and written to the physics bones in bulk, and interactive ticks no longer force a scene evaluation when the pose input changes.

- Add a display selector above the start button. "Blender Display" stays the default; "Fast Mode" lets the add-on skin and draw the model on the GPU with MMD material values to check physics at a high frame rate, without Blender materials.

- Rearrange the physics preview panel: status in the title row, scope, models, display and transport first; solver settings, rigid body tools and notes in collapsible sections.

- Fast Mode gets its own playback: each frame's pose is read from Blender once and cached, then the add-on plays the motion with physics at display rate without advancing Blender's timeline. The solver steps on a worker thread while Blender redraws.

- Rebuild the MMD-target physics solver with the pinned Visual C++ 2010 SP1 compiler. A build made with a current compiler matched MikuMikuDance on only 46 of 339 bodies after one step; the rebuilt solver matches all 339, and replays two recorded MikuMikuDance playbacks call by call (more than 360 consecutive steps each) with every rigid body bit for bit identical. Rigid bodies that follow bones are now driven the way MikuMikuDance drives them, so the chains attached to them follow as closely as they do there; previews and bakes with the MMD target change accordingly.

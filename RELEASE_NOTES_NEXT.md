# Release Notes

## Unreleased

- Fix split meshes disappearing after stopping a whole-model physics preview when they sit directly in the Scene Collection. Source meshes now return to every original collection, including a scene's root collection, with their visibility restored.

- Speed up the physics preview write-back: solver results are resolved and written to the physics bones in bulk, and interactive ticks no longer force a scene evaluation when the pose input changes.

- Add a display selector above the start button. "Blender Display" stays the default; "Fast Mode" lets the add-on skin and draw the model on the GPU with MMD material values to check physics at a high frame rate, without Blender materials.

- Rearrange the physics preview panel: status in the title row, scope, models, display and transport first; solver settings, rigid body tools and notes in collapsible sections.

- Fast Mode gets its own playback: each frame's pose is read from Blender once and cached, then the add-on plays the motion with physics at display rate without advancing Blender's timeline. The solver steps on a worker thread while Blender redraws.

- Rebuild the MMD-target physics solver with the pinned Visual C++ 2010 SP1 compiler. A build made with a current compiler matched MikuMikuDance on only 46 of 339 bodies after one step; the rebuilt solver matches all 339, and replays two recorded MikuMikuDance playbacks call by call (more than 360 consecutive steps each) with every rigid body bit for bit identical. Rigid bodies that follow bones are now driven the way MikuMikuDance drives them, so the chains attached to them follow as closely as they do there; previews and bakes with the MMD target change accordingly.

- Add a pose source selector under Solver Settings for the MMD target. "Blender Evaluation" stays the default. "Native MMD Evaluation" reads the model's source PMX and the VMD its action was imported from, evaluates the pose every 1/60 s the way MikuMikuDance does and hands it to physics, for previews and bakes meant to be checked against MikuMikuDance. On a recorded playback the rigid bodies that follow bones match MikuMikuDance bit for bit on most steps, and the simulated bodies end up as close to it as two runs of MikuMikuDance are to each other. In this mode physics does not read bone edits made in Blender, and the model has to sit at the world origin.

- The native bone evaluator behind MMD IK correction now interpolates between nearly identical keyframes exactly as MikuMikuDance does.

- Rebuild the PMX Editor-target physics solver with the pinned Visual C++ 2013 compiler and move the rigid bodies that follow bones the way PMX Editor does. Given a model's PMX values it now reproduces PMX Editor 0.2.5.4's own physics library bit for bit on three recorded runs (339 rigid bodies, 903 steps). Previews and bakes with the PMX Editor target change accordingly. Values Blender alters on import, such as angular damping above 1, are not covered yet.

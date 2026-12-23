# Release Notes

## v1.0.4

- Fix original meshes being lost when a project was saved while a physics preview was running. The file held the merged preview mesh in place of the split meshes, which no longer belonged to the scene and were gone after the next save. Files now hold none of the preview's temporary state. Undoing to a step made during a preview that has since been stopped puts the meshes back as well, and opening another file stops the preview first. **If you saved a project this way with v1.0.3 or earlier** (it contains a collection whose name starts with `_MMD_STATION_PHYSICS_VIEW_`), do not save it again: the original meshes are still in the file and can be brought into a new one with File > Append > Object.

- Add a display selector above the start button. "Blender Display" stays the default. "Fast Mode" draws the model on the GPU as plain clay, without textures or materials, to check physics at a high frame rate: what physics moves is tinted light blue, and the rigid bodies can be shown as wires over the mesh or on their own. Materials hidden at the moment are not drawn. Posing works as usual, with the mesh on the pose Blender has just evaluated.

- Fast Mode follows Blender's own playback, with its timeline, sound and looping. Mesh and physics move smoothly between two frames, at most one frame behind. While it runs, the drivers that bind Bone Morphs are paused as long as their morph values do not change; on a model with 1,100 of them a frame change takes 5 ms instead of 87 ms. The solver steps on a worker thread while Blender redraws.

- MMD IK compatibility now follows what you do in Blender. Keys edited in the graph editor (also on other frames), bones posed by hand without keys, another motion, changed IK limits and IK switches all reach the legs; before, the legs kept following the VMD file. Motions you have not edited are still evaluated from the VMD file.

- Fix the fast physics bake and the physics repair bake ignoring MMD IK compatibility: they baked the physics on the legs of Blender's own IK, up to 26 cm away from what the timeline showed on a tested motion. All bake modes now use the same legs.

- Fix the motion disappearing from the model after turning MMD IK compatibility off or refreshing it, a wrong pose on the frame it was turned on, and an unkeyed pose or the solved legs being taken for a pose made by hand after a physics preview or bake.

- MMD IK compatibility no longer gets slower the further a long motion plays. On a 6392-frame test motion a frame near 4000 took 1.08 s; it now takes 0.023 s, the same as at the start.

- MMD IK compatibility no longer takes an unedited motion for an edited one on models whose proportions differ from their source PMX.

- PMX export keeps Bone Morph and IK edits made in Blender. Models that remember their source PMX used to get every Bone Morph and the IK settings back from that file on export, so changed values were lost; now a value is taken from the source file only where it is unchanged apart from rounding, which keeps untouched data bit for bit identical to the source. A repeat export in the same session after a change to an IK constraint (iterations, angle limits, targets) is now a full export instead of reusing the bones of the previous one.

- Morphs now bind a model only when a morph is changed. Opening the Morph editor or a file no longer puts output bridges onto the whole model at the next frame change; models whose morphs carry animation still follow frame changes. A new Unbind button next to the refresh button takes off everything binding put onto the model: the output bridges (each material's own nodes and alpha come back), the Bone/UV runtime, bone scale constraints and Vertex Morph values. Morph values and animation are kept, and changing a morph binds the model again. A part whose materials draw blended without transparency overlap now leaves the camera's view while its morphs fade it out completely, so in EEVEE it no longer hides what lies behind it.

- Material Morph output bridges now go onto every material a Material Morph targets, and onto its outlines, at the first evaluation, showing the PMX alpha and edge alpha even at weight 0. Parts hidden by a PMX alpha of 0 stay hidden under custom render materials until a morph shows them, and their outlines (mmd_tools edge previews, or custom outlines that name their material through `spx_morph_edge_parent_uid`) appear and disappear with them.

- Fix split meshes disappearing after stopping a whole-model physics preview when they sit directly in the Scene Collection. Source meshes now return to every original collection, including a scene's root collection, with their visibility restored.

- Starting and resetting a physics preview is faster: on a model with 367 rigid bodies a reset takes 0.35 s instead of 1.1 s.

- Speed up the physics preview write-back: solver results are resolved and written to the physics bones in bulk, and interactive ticks no longer force a scene evaluation when the pose input changes. While a bone is dragged, the rigid bodies that follow bones take the pose of each redraw in turn and, when a tick has to make up several physics steps, walk there in equal parts, so the chains attached to them are not jerked.

- Rearrange the physics preview panel: status in the title row, scope, models, display and the start buttons first; solver settings, rigid body tools and notes in collapsible sections.

- Rebuild the MMD-target physics solver with the pinned Visual C++ 2010 SP1 compiler. A build made with a current compiler matched MikuMikuDance on only 46 of 339 bodies after one step; the rebuilt solver matches all 339, and replays two recorded MikuMikuDance playbacks call by call (more than 360 consecutive steps each) with every rigid body bit for bit identical. Rigid bodies that follow bones are now driven the way MikuMikuDance drives them, so the chains attached to them follow as closely as they do there; previews and bakes with the MMD target change accordingly.

- Add a pose source selector under Solver Settings for the MMD target. "Blender Evaluation" stays the default. "Native MMD Evaluation" reads the model's source PMX and the VMD its action was imported from, evaluates the pose every 1/60 s the way MikuMikuDance does and hands it to physics, for previews and bakes meant to be checked against MikuMikuDance. On a recorded playback the rigid bodies that follow bones match MikuMikuDance bit for bit on most steps, and the simulated bodies end up as close to it as two runs of MikuMikuDance are to each other. In this mode physics does not read bone edits made in Blender, and the model has to sit at the world origin.

- The native bone evaluator behind MMD IK correction now interpolates between nearly identical keyframes exactly as MikuMikuDance does.

- Rebuild the PMX Editor-target physics solver with the pinned Visual C++ 2013 compiler and drive it the way the motion view of PMX Editor 0.2.5.4 drives its own physics library. With the PMX Editor target, rigid bodies and joints are built from the values and order of the PMX the scene would export now, each body is bound to its bone's rest pose, and the reset, the steps per frame and the pulling back of far bodies follow the editor. With the same bone poses, the add-on and PMX Editor's own physics library reading the exported file agree bit for bit on every rigid body, every frame (339 bodies; 180 frames at 30 fps and 240 at 60 fps; Blender 4.4.3 and 5.2.1). Previews and bakes with the PMX Editor target change accordingly. The bone poses are Blender's: PMX Editor's own motion evaluation is not reproduced. PMX Editor's default gravity is 9.81, this panel's is 9.8.

- Rigid bodies are now bound to their bones in the rest pose with both physics DLLs, so a preview or bake can start on any frame without first using "Update rigid body/Joint to current pose"; on start and on every reset the bodies inside the solver are placed where the current pose has their bones. The operator itself is now only for viewing and editing rigid bodies on a posed model: it records where it put each object, previews work from the objects' rest placement whether or not it was used, a change made to an object after it was moved is kept instead of being discarded by the next update, and running it with the armature in rest position puts the objects back where they rest.

- Stopping or resetting a physics preview now gives rigid body and joint objects back their own location, rotation and scale values instead of writing a world matrix, so running a preview no longer shifts them, or a PMX exported afterwards, by a rounding step.

# MMD Physics Solver DLL

这是独立的 Rust `cdylib` 求解器边界。Blender 模块只通过版本化 C ABI 传入刚体、Joint、运动学目标与固定步长，不创建 Blender `RigidBodyWorld`，也不调用 `mmd_tools` 的物理预览流程。

求解内核使用项目内 vendored 的 `mmd-anim-physics-bullet 0.4.1` 和 Bullet Physics `2.75`（SVN r1754）。项目只维护 MMD 预览所需的轻量桥接，不引入另一套 Blender 物理框架：

- Sphere / Box / Z-axis Capsule 刚体；
- 碰撞组与 mask；
- `btGeneric6DofSpringConstraint`；
- 固定 timestep 与子步；
- `mmd_tools` 默认 `0.08` 导入尺度到 MMD/Bullet 尺度的内部换算；
- additional damping、20 次 warm-start iteration 与运动学 interpolation/AABB 同步；
- C ABI v6 在 Rust 内持有 bind offset、0/1/2 类型语义、Joint 两侧局部 frame、刚体动态状态快照与修复引导；
- 0 型在 step 前跟随骨骼，1 型输出完整物理骨骼变换，2 型输出物理旋转与层级传播前的动画骨骼位置，不把动态刚体反向瞬移到动画姿态。最终 2 型父子链位置由 host adapter 按父到子顺序传播动画局部偏移，以复刻 MMD 更新父骨后立即更新子变换的行为。

对 PMX Editor 的逐位对照：`tests/tools/capture_pmxeditor_trace.py` 让 PMX Editor 0.2.5.4 的 `PmxNLib.dll` 按编辑器自己的调用方式跑一段物理并逐步记录，`tests/pmx_editor_core_parity.py` 把 PMX 文件的原始数值交给本 DLL 重放。Rossi（339 刚体、471 Joint）的三段轨迹共 903 步，每一步全部刚体的基与原点逐位相同。条件是用下面的固定编译器构建。

跟骨刚体的驱动：PMX Editor 的 `SetData1` 对 0 型刚体只写运动状态，线速度与角速度由 Bullet 在下一步从位移算出。`step` 与 `mmd_solver_set_body_target_basis` 都按这个方式写；`mmd_solver_step_raw` 是不写任何目标的一次 `stepSimulation`，`mmd_solver_get_basis_transforms` 返回求解空间里的原始矩阵。

PMX Editor 对任意刚体的另外两个操作按 `PmxNLib.dll` 的机器码实现：`mmd_solver_place_body_basis`（`SetData1` / `SetData1b`：运动状态和世界变换取给定矩阵，前者再把线速度、角速度清零；插值变换、受力、broadphase 都不动）与 `mmd_solver_clear_body_motion`（`SetData1C(index, true)`：速度与插值速度清零、插值变换取世界变换、受力清零）。编辑器的 `Step(n)` 是一次 `stepSimulation(n × dt, 10, dt)`，`dt` 是单精度的 1/60，用 `mmd_solver_step_raw` 表达；`NormalizeJoint` 只拿单位变换重算 Joint 缓存的坐标系，下一步求解前 Bullet 会按刚体重算，所以没有对应入口。

宿主一侧的顺序（建模型后的一步、复位、每帧的步数、拉回跑远的刚体）在 `mmd_station/physics_preview/pmx_editor_host.py`，插件对本 DLL 只用这一种驱动：`place_body_basis`、`clear_body_motion`、`step_raw`，骨骼结果仍读 `get_bone_transforms`。`mmd_solver_step` 与 `mmd_solver_set_bone_target`（目标在子步之间插值的旧驱动）还留在接口里，现在只有原生测试在用。`tests/pmx_editor_host_parity.py` 把同一批矩阵分别交给 `PmxNLib.dll` 和本 DLL，按编辑器动作视图的顺序各跑一遍，逐位比较。

构建（固定 VS2013 RTM，`cl 18.00.21005.1`；默认从 `%MMD_TOOLCHAIN_ROOT%\vs2013rtm` 取，没有该变量时是 `%LOCALAPPDATA%\mmd-station-toolchains`）：

```powershell
.\build.ps1
```

输出会复制到：

`mmd_station\physics_preview\bin\win_amd64\mmd_physics_solver_abi6.dll`

未来拆成独立插件时，只需移动 `physics_preview/`、本 crate 与 DLL，不依赖裙面代理生成逻辑。

# 独立 MMD 物理预览模块

模块边界：

- `ffi.py`：稳定 C ABI 和 DLL 生命周期；
- `runtime.py`：从 Blender 当前 MMD 模型提取刚体/Joint，按 MMD 时间语义驱动固定子步求解并非破坏性地回写 Pose Bone；
- `pose_pipeline.py`：隔离 authored Pose 输入、physics output、dirty state 与 Blender depsgraph 投影；
- `presentation_proxy.py`：把可证明兼容的拆分 Mesh 临时合并为绑定原生 Armature 的显示代理；
- `time_driver.py`：把 Blender timeline 或暂停交互的单调时钟转换为 Bullet `frameSeconds`，并以 cooperative deadline 调度 GUI timer；
- `ui.py`：启动、停止、重置和少量运行参数；
- `bin/win_amd64/mmd_physics_solver_abi6.dll` 与 `mmd_physics_solver_mmd_abi6.dll`：Rust `cdylib`，内部静态链接 Bullet，并提供持久化物理快照与修复引导 ABI；
- `cache.py`：把 Action 关联的压缩物理恢复点保存到 `.blend.mmd_station_cache/physics/`，并处理 Save As 与重新打开工程；
- `native/mmd_physics_solver/`：DLL 源码和可重复构建入口。

`mmd_tools` 在这里仅提供导入模型后已经存在的 RNA 数据字段；求解循环不使用其 Blender Rigid Body World、烘焙或预览实现。

PMX/MMD DLL 的单 Session、未启用 MMD IK 路径统一使用双缓冲热路径，`CURRENT_PROXY` 与 `MODEL` 只影响物理对象范围，不再决定是否优化。静止 authored input 复用不可变的 Pose/target payload；Blender 已完成外部求值且物理 driver 分支不存在不安全约束时，由 `PoseInputAdapter` 从本次输入重建 canonical Pose，不重复执行 prepare depsgraph evaluation。直接脚本写入但尚未求值、多 Session 或不安全约束结构自动回退到完整输入求值。监控集合只包含物理输入骨、其父级与同骨架 constraint target closure，不扫描无关 Pose Bone。

基础物理路径每个 solver tick 都提交 Bone output，但交互 timer 不同步阻塞 `view_layer.update()`；它标记 VIEW_3D redraw，让 Blender 把物理输出与下一次自然 depsgraph evaluation 合并。不存在 30 FPS presentation cap，也不跳过 physics tick。启用“显示刚体运动”时，Rigid/Joint 调试对象也随每个 solver tick 写入，避免可见刚体落后物理解算；该写入同样不强制 evaluation，关闭显示则完全省去对象回写成本。MMD IK 兼容与物理预览没有 Session adapter、刚体 feedback 或 after-physics bone evaluation：IK 只更新 canonical authored Pose，0 型刚体读取当前骨骼目标，1/2 型刚体只按自身模式输出物理结果。开关 IK 不重建或切换 physics Session、world、solver 与速度状态。

`MODEL` 预览不会复制 Armature。MMD IK、原有 constraint/driver 链和 physics output 始终作用于同一原生 Armature，但通过各自的 bone ownership 隔离。两个及以上只有同一 Armature modifier、没有对象动画/约束的拆分 Mesh，会临时合并为一个绑定原生 Armature 的 presentation proxy；不同 ShapeKey 子集在 Join 时重新组成并集，并从对应源对象同步值。被合并的源 Mesh 预览期间从原 Collection 临时移入一个不链接到任何 Scene 的 `_MMD_STATION_PHYSICS_VIEW_<id>_Sources` 暂存 Collection，同时关闭视图、渲染以及全部 modifier 的视图/渲染求值，使其不参与当前 depsgraph。原 Collection 按身份记录：普通 Collection 记名称，Scene 根集合（Scene Collection，不在 `bpy.data.collections` 中）记所属 Scene。含 `UV_WARP`、额外 modifier、对象动画或约束的对象保持原样，不为了性能破坏其变形语义。停止预览后删除临时 Mesh，把源 Mesh 链回全部原 Collection（包括 Scene 根集合）并删除暂存 Collection，同步 View Layer 后再逐对象恢复原来的小眼睛、小相机和 modifier 状态。

启动预览会在修改连接状态和创建 solver 之前建立唯一的启动快照：整个 MMD Armature 的全部 Pose Bone、模型全部刚体对象矩阵和全部 Joint 对象矩阵。对象身份以 Blender 数据名称保存，矩阵是与 RNA 生命周期无关的普通副本；停止时还会恢复动态骨骼连接状态。

运行时会对比上一求解输出与当前动态骨姿态。Blender `pose.user_transforms_clear(only_selected=False)` 造成大范围姿态跳变时，固定恢复完整启动快照，丢弃旧 Bullet world、从该快照创建新 solver，然后继续同一预览会话。手工“重置物理预览”和 tick 异常复用完全相同的恢复路径，不再接受当前局部状态或分别推导刚体/Joint 位置。0 型刚体在重建后继续每步读取骨骼目标。当前输出属于运行期预览，不写关键帧、不保存烘焙结果。

GUI timer 遇到步进异常会立即恢复启动快照并重建 solver。即使本次重建失败，也保留 session、timer 和运行标志并在下一 tick 重试，不会自动调用停止；面板状态行会显示快照恢复或继续重试的原因。

GUI timer 只负责唤醒预览，不再假定每次回调严格等于一个 `1/60 s` 物理步。动画播放时以 Blender timeline 的实际时间差作为 `frameSeconds`；暂停播放并手动拖动时以 `time.perf_counter()` 的实际间隔作为 `frameSeconds`。DLL 仍固定使用 `1/60 s` Bullet 子步和面板指定的 `maxSubSteps`，默认 `10` 与 MMD/PmxNLib 一致。播放状态切换只重建时钟基准；倒放、暂停时跳帧或时钟回退会走启动快照重置路径。

Blender 的姿态清理或撤销系统可能替换 RNA 数据块，使先前持有的 `bpy.types.Object` 引用变成 `StructRNA ... has been removed`。运行时因此在每个 tick、恢复和停止入口按名称重新解析当前 root、Armature、刚体与 Joint；检测到实例替换时，先恢复启动快照，再创建只引用当前数据的新 solver。

Rust ABI v6 提供刚体、物理骨骼朝向、Joint frame、刚体动态状态快照与修复引导入口；host adapter 再按 MMD 骨骼层级完成回写。1 型采用完整物理骨骼变换；2 型采用物理旋转，但其位置不是逐骨固定在动画原点，而是按父到子顺序沿动画局部偏移传播，等价于父骨更新后立即更新子链，因此骨骼连续且不可拉伸。代理动态骨骼在预览期间临时解除 Blender `use_connect`，只为避免 Blender 自身约束覆盖求解结果；链长保持来自显式层级计算，不依赖 `use_connect` 制造假象。

## 姿态来源

「解算设置」里的姿态来源决定物理从哪里读骨骼姿态。默认「Blender 求值」就是上面描述的路径。

「MMD 原生求值」（`mmd_pose_source.py`，只在 MMD 本体目标下）不读 Blender 的姿态：会话自己的原生骨骼求值器直接读模型的源 PMX 和动作记录的源 VMD，每个 1/60 秒物理步求一次姿态。每一步：求值 → 把跟骨刚体的矩阵原样写成运动状态 → `step_raw(1/60, 10)` → 把全部动态刚体的矩阵回灌给求值器。启动和每次重置按 MMD 的方式进行：先做 8 轮「复位 + 一步」让新解算器的暖启动状态落在当前姿态上，再把全部刚体放到「刚体初始矩阵 × 骨骼矩阵」、速度清零，并走 MMD 在复位那次调用里走的一步。之后每推进 `dt` 就走 `dt × 60` 步，步与步之间的求值时刻在上一步与场景当前位置之间均分（30 帧动作每帧两步，分别在半帧和整帧上）。烘焙走同一路径，第一帧沿用复位时已走的那一步。

这个来源用于与 MikuMikuDance 核对。前提是模型的源 PMX 可用且全部刚体都在其中、动作是 mmd_tools 导入的 VMD 且源文件未变、模型在世界原点；不满足时启动报错。写回 Blender 的仍只有物理骨。

## RGBA 式胸部物理

RGBA 式结构依赖多个辅助刚体、按列表顺序建立的 Joint、偏心 Joint frame、六轴限制/弹簧以及 Bullet 的约束行为。模块不会按骨名特判胸部：它保持模型中的刚体与 Joint 顺序并把完整图交给 Bullet，因此同一机制也适用于裙、发、饰品与 RGBA 式胸部链。

“与 MMD 一致”必须用同一 PMX、同一 VMD、同一重力与固定 timestep 做逐帧 oracle 比较。本模块目前已完成 DLL/Blender 闭环和结构回归，但尚未生成 RGBA fixture 的 MMD 逐帧 oracle，因此不能把视觉近似写成已证明的逐帧一致。

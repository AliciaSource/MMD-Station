# 独立 MMD 物理预览模块

模块边界：

- `ffi.py`：稳定 C ABI 和 DLL 生命周期；
- `runtime.py`：从 Blender 当前 MMD 模型提取刚体/Joint，按 MMD 时间语义驱动固定子步求解并非破坏性地回写 Pose Bone；
- `pose_pipeline.py`：隔离 authored Pose 输入、physics output、dirty state 与 Blender depsgraph 投影；
- `presentation_proxy.py`：把可证明兼容的拆分 Mesh 临时合并为绑定原生 Armature 的显示代理；
- `fast_presenter.py`：极速模式的绘制。GPU 蒙皮的素模、刚体线框、姿态模式下的骨骼线；网格的形态键由它自己求值（Blender 不对隐藏网格的形态键求值）；
- `fast_scene.py`：极速模式运行时对场景的临时改动（隐藏网格、刚体、Joint，静音骨骼 Morph 的绑定驱动）及其还原；
- `fast_playback.py`：极速模式下，Blender 播放时两帧之间的走位；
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

## 静置绑定与「更新刚体 / Joint 到当前姿态」

两个物理 DLL 都把刚体绑定在骨骼的静置姿态上：刚体与骨骼的相对关系取「刚体在静置时的位置」对「骨骼的静置姿态」，与预览从哪一帧启动无关。建世界时刚体放在静置位置；启动和每次复位时，解算器里带骨骼的刚体被放到「骨骼自静置以来的变换 × 刚体静置矩阵」处并停下（MMD 本体走 `mmd_solver_reset_body_basis`，跟骨刚体同时把这里记为插值的起点；PMX Editor 见下文的复位）。场景里的刚体对象不动。所以在摆好姿态的帧上可以直接启动预览或烘焙。

「更新刚体 / Joint 到当前姿态」把刚体与 Joint 对象挪到当前姿态处，供查看和编辑，预览不需要它，用过也不影响预览。它在每个对象上留两个自定义属性：静置矩阵 `mmd_station_physics_rest_matrix` 和它把对象摆到的矩阵 `mmd_station_physics_posed_matrix`。预览和它自己下一次执行都按同一条规则求对象的静置位置（`_physics_rest_world`、`_alignment_rest_matrix`）：

- 没有记录的对象：就在它现在的位置。
- 还停在被摆到的位置：取记录的静置矩阵。
- 被摆过之后又改动了：把改动按同一个变换带回静置姿态（静置矩阵 × 摆到的矩阵的逆 × 现在的矩阵），改动不会丢。
- 旧版本摆过、没有留下「摆到的矩阵」的对象：只有当它正好停在当前姿态会把它摆到的位置时才按记录的静置矩阵算（这正是旧流程「先更新、再在同一帧启动」留下的状态），否则按它现在的位置算。这类对象再执行一次本操作后就有完整记录了。

骨架在静置位置（Rest Position）时执行：有完整记录的对象回到各自的静置位置；旧版本留下、没有「摆到的矩阵」的对象仍按原来的约定，把现在的位置记为新的静置位置。

## 手动改姿态时（没有播放）

交互 tick 不强制求值：改过的姿态要等 Blender 自己重绘时求值，下一个 tick 才拿到。所以物理的输入比骨骼自身的数值晚一轮（Blender 显示）或两轮（极速模式：解算在后台线程，结果下一轮才取回）。在这个前提下，跟骨刚体要走得均匀：

- 求值结果与骨骼数值配对。depsgraph 更新时记下骨骼当时的 `matrix_basis`（`PoseInputAdapter.evaluated_basis`）；取用求值结果时，把它记成这份输入对应的数值，而不是骨骼此刻的数值。否则拖动中每隔一次求值就被当成「没有变化」丢掉，跟骨刚体一个 tick 不动、下一个 tick 走两三倍，挂在上面的链条被一下一下地拽。
- 姿态已改但 Blender 还没求值的 tick 不走物理，时间留给下一步（`PreviewWorld.hold_pending_step`、`take_step_seconds`）。
- 一个 tick 要补多个 1/60 秒步时，跟骨刚体的目标在各步之间均匀过渡：MMD 本体走 `_advance_wall_clock`（每步写一次骨骼目标，再走整一步）；PMX Editor 目标在 `pmx_editor_host.tick(spread=True)` 里按同样的方式放置。极速模式的播放也走这条路。Blender 显示的播放和烘焙不走，PMX Editor 目标在那里仍是每帧写一次。
- 一个 tick 的时间不够一个整步时不走物理。若这个 tick 为了读姿态把物理骨骼放回了动作数值（强制求值的路径，例如操作器调进来的 tick），上一步的结果仍然写回（会话标记 `output_displaced`）；不写回的话，下一个 tick 会把裸露的物理骨骼当成用户清空了姿态而自动重置物理。烘焙在帧率高于 60 时同理。
- 极速模式的网格在绘制时取 Blender 刚求值的姿态，再把物理结果按「相对父骨」的形式叠上去（`FastPresenter.follow`、`PhysicsResolve.resolve_relative`），所以网格与骨架叠加层始终重合；播放时画的是两帧之间的姿态，不取骨架当前的姿态。

## 换帧

- Blender 换帧只触发 `frame_change_post`，不触发 `depsgraph_update_post`。`_follow_frame_change` 在那里登记「这一帧的姿态已经求值」（`PoseInputAdapter.frame_evaluated`），否则交互 tick 会一直等一次不会来的更新，物理一步都不走。
- Blender 显示下，换帧后紧接着跑一次 tick，再由 Blender 绘制。动作里有物理骨骼的关键帧时，换帧会把它们写回动作的数值，不这样做就会有一部分画面没有物理。逐帧播放的画面与烘焙写出的结果相同。
- 时间线倒退、停着时换到别的帧、播放中前进得比经过的时间多出一个最长步（`fixed_step × max_substeps`）以上时，重置物理：先把预览写在物理骨骼上的结果取下，从所在帧的姿态重新开始。卡顿后的追赶不算跳帧。
- 手动「重置」和停止预览恢复启动时的姿态；时间轴已不在启动时的那一帧时，只取下物理骨骼上的结果，其余保持这一帧的姿态。

## 极速模式的播放

播放就是 Blender 自己的播放。时间线每帧跳一次，预览的 tick 更密，所以显示和物理按墙钟走两帧之间的路（`PlaybackClock`、`PlaybackPoses`）：到了新的一帧，从正在显示的姿态出发，按骨插值走向这一帧求值后的姿态，最多落后时间线一帧。显示和物理只按整个 1/60 秒步前进，结果与刷新率无关；跟骨目标取插值后的姿态。停止播放时把剩下的路走完，结果正好是当前帧。

靠付与跟随物理骨骼的骨骼（例如本体骨架上带胸部权重的 `胸01+`）由 mmd_tools 的约束驱动，而极速模式不把物理结果写进骨架，所以 `pose_math.AppendFollowers` 按同一套约束自己算一遍，连同它们的子骨一起放到位。

每帧耗时原本主要花在 mmd_tools 的骨骼 Morph 绑定上：绑定 Morph 滑块后，骨架上每根骨、每个骨骼 Morph 都有几条驱动（庄方宜 1128 条，心月狐 1848 条），换一帧或动一根骨就全部重算，约 0.1 秒。它们读的 Morph 数值没变时结果也不变，所以极速模式运行时把它们静音；数值变了的那几条交还给 Blender。

## 预览运行时存盘、撤销、打开文件

- 存盘前收起预览的临时改动，存完放回（`PreviewSession.leave_scene` / `enter_scene`，`FastScene` 的存盘回调）：合并的显示代理、隐藏状态、静音的驱动、写回的物理骨姿态、刚体与 Joint 的位置、骨骼连接。用户在预览中摆的姿势照样存进文件。Blender 显示下要拆掉并重建显示代理，每次存盘多花约 1–4 秒。
- 预览中产生的撤销步骤和自动保存的文件里仍带着这些改动，因此改过的对象上有标记（`mmd_station_fast_hidden`、`mmd_station_fast_muted`、`mmd_station_view_source`）。停止之后再撤销回这样的步骤，或打开这样的文件时，按标记还原。
- 打开其它文件前先停止全部预览。

## 拉回跑远的刚体（MMD 本体目标）

MikuMikuDance 每显示一帧，在这一帧的物理步全部走完后，对每个模型的全部 Joint 按文件顺序检查一遍：两端刚体的中心距离比允许距离多出 2（PMX 单位）或更多时，把第二个刚体放回两者连线上、离第一个刚体正好为允许距离的位置，旋转不变，线速度和角速度清零；排在后面的 Joint 用的是移动后的位置。允许距离 = 两端刚体到 Joint 的静置距离之和 + 平移限制（每轴取上下限绝对值较大者）的长度。骨骼随后才跟随刚体。

`mmd_host.py` 照此实现，机器码的地址写在文件开头。`PreviewWorld._advance`、`_advance_wall_clock` 和 `mmd_pose_source.advance` 在一次推进的最后一步之后各调用一次，所以 Blender 显示、极速模式、手动改姿态、两种姿态来源和两种烘焙都有。「MMD 原生求值」下，回灌给求值器的是拉回之后的矩阵。跟骨刚体不写回解算器，它们下一步仍从骨骼取位置。

PMX Editor 目标用的是编辑器自己的规则（见下文），两者不能混用：编辑器只看平移锁死的 Joint，MMD 看全部。

允许距离由文件数值直接算出；MMD 先把 Joint 位置换算到刚体空间再求长度，末位不同，两个模型（471 和 561 个 Joint）上最多差 4e-6 单位。

## 姿态来源

「解算设置」里的姿态来源决定物理从哪里读骨骼姿态。默认「Blender 求值」就是上面描述的路径。

「MMD 原生求值」（`mmd_pose_source.py`，只在 MMD 本体目标下）不读 Blender 的姿态：会话自己的原生骨骼求值器直接读模型的源 PMX 和动作记录的源 VMD，每个 1/60 秒物理步求一次姿态。每一步：求值 → 把跟骨刚体的矩阵原样写成运动状态 → `step_raw(1/60, 10)` → 把全部动态刚体的矩阵回灌给求值器。启动和每次重置按 MMD 的方式进行：先做 8 轮「复位 + 一步」让新解算器的暖启动状态落在当前姿态上，再把全部刚体放到「刚体初始矩阵 × 骨骼矩阵」、速度清零，并走 MMD 在复位那次调用里走的一步。之后每推进 `dt` 就走 `dt × 60` 步，步与步之间的求值时刻在上一步与场景当前位置之间均分（30 帧动作每帧两步，分别在半帧和整帧上）。烘焙走同一路径，第一帧沿用复位时已走的那一步。

这个来源用于与 MikuMikuDance 核对。前提是模型的源 PMX 可用且全部刚体都在其中、动作是 mmd_tools 导入的 VMD 且源文件未变、模型在世界原点；不满足时启动报错。写回 Blender 的仍只有物理骨。

## PMX Editor 目标

选 PMX Editor 物理 DLL 时，「跟骨刚体的目标在子步之间插值」不适用。这个目标只有一种做法（`pmx_editor_host.py`、`pmx_export.py`）：照 PMX Editor 0.2.5.4 的动作视图（`VMDViewForm`）驱动它自己的物理库的方式来做，参照物是此刻从场景导出的 PMX。

- 世界：刚体与 Joint 取 mmd_tools 导出器会写进文件的数值，用同一套 mathutils 运算，按对象名排序。Joint 全部保留；某一端刚体不在导出范围内的 Joint 两端都接第一个刚体，和编辑器一样。
- 绑定：每个刚体绑定它那根骨骼的静置姿态，刚体的位置 = 骨骼自静置以来的变换 × 刚体初始矩阵。没有骨骼的刚体跟文件里的第一根骨骼。被「更新刚体 / Joint 到当前姿态」挪到姿态处的对象按上文的规则取静置位置，而不是取此刻导出会写进文件的位置。
- 建好世界后走一步，随后复位：解算器里的全部刚体放到当前姿态对应的位置并停下，清掉速度、插值状态和受力，在一次调用里走 5 步。场景里的刚体对象不动。
- 每帧：跟骨刚体写一次，然后 30 帧走两步、60 帧走一步，每步各是一次调用；其它帧率按时间攒够整步再走。
- 每帧的步走完后拉回跑远的刚体：对移动被锁死的 Joint，两端刚体的距离超过静置距离加 2 时，把第二个刚体朝第一个拉回超出的量并停下。
- 骨骼回写沿用原有路径：1 型取刚体的完整变换，2 型只取旋转、位置留在父骨之下。编辑器不会把动态刚体贴回骨骼，这里也不会。

编辑器的默认重力是 9.81，本面板默认 9.8，核对时要设成一样。骨骼姿态仍由 Blender 求值；PMX Editor 用自己的代码求动作，这一层不在对照范围内。每次复位都重建世界，相当于编辑器刚载入模型后的第一遍播放；编辑器循环播放的第二遍不重建世界、只做复位，那种情况没有对照过。

停止或复位预览时，刚体与 Joint 对象放回它们原本的位置、旋转、缩放数值（所有目标都一样；模型根对象在预览期间被移动过时仍按世界矩阵还原），所以跑过预览不会改变之后导出的 PMX。

## RGBA 式胸部物理

RGBA 式结构依赖多个辅助刚体、按列表顺序建立的 Joint、偏心 Joint frame、六轴限制/弹簧以及 Bullet 的约束行为。模块不会按骨名特判胸部：它保持模型中的刚体与 Joint 顺序并把完整图交给 Bullet，因此同一机制也适用于裙、发、饰品与 RGBA 式胸部链。

“与 MMD 一致”必须用同一 PMX、同一 VMD、同一重力与固定 timestep 做逐帧 oracle 比较。本模块目前已完成 DLL/Blender 闭环和结构回归，但尚未生成 RGBA fixture 的 MMD 逐帧 oracle，因此不能把视觉近似写成已证明的逐帧一致。

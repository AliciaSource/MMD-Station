# Development Log

## 2026-12-10 - v1.0.4-dev Morph 只在明确改动时绑定；新增「解除 Morph 绑定」

- 目的：用户的终末地仿渲工程改为默认用集合开关显隐，需要时再到 MMD Station 里改一下 Morph 绑定整个模型。用户要求像 mmd_tools 那样能解除绑定，并问到“打开面板再换帧就会绑定”是怎么回事。原因：Morph 编辑器面板绘制时（以及打开文件时的加载回调）会给模型建立 Morph 状态；`frame_change_post` 回调对所有有状态的 Root 求值，第一次完整求值就给所有材质 Morph 目标及其描边装输出桥（PMX Alpha）。所以只要打开过面板或打开过文件，随便换一帧整个模型就被绑定，集合里刚勾上的部件仍被桥的 Alpha 0 藏着。
- 关键文件：`mmd_station/mmd_morph_editor.py`（`BOUND_PROPERTY`、`_follows_frame_changes`、`_sync_camera_visibility`、`_remove_output_bridges`、`unbind_morph_root`、`SPX_OT_UnbindMorphRuntime`），`mmd_station/mmd_bone_morph_scale.py`（`remove_scale_constraints`），`mmd_station/i18n/catalog.py`，`tests/mmd_morph_unbind_regression.py`（新），`tests/run_blender_matrix.py`。
- 行为：
  - Root 自定义属性 `spx_morph_bound`：任何一次求值（拖滑块、0/1 按钮、VMD 导入、编辑 Morph 内容等明确操作）写 True，解除绑定写 False。换帧回调只求值 True 的 Root；从没写过该属性的 Root（旧文件）只在 Morph 状态带动画时求值，和以前带动画时一样；没有动画的旧 Root 换帧本来就不改变数值。打开文件时的 VMD 迁移对解除过绑定的 Root 不再求值。
  - 面板头部刷新按钮旁新增「解除 Morph 绑定」（`surface_proxy.unbind_morph_runtime`）：移除模型材质及其描边材质上的输出桥，把桥前的节点接回材质输出并恢复它原来的 Alpha；调用 mmd_tools 的 `morph_slider.unbind()` 移除 Bone/UV Runtime；删除骨骼缩放约束；移除相机可见性驱动并恢复相机可见；顶点 Morph 形态键归零（带驱动的除外）。Morph 状态、数值和动画都保留；之后换帧不求值，再改任一 Morph 时重新绑定，保留的数值随之生效（Bone/UV Runtime 由换帧后的空闲定时器补装）。
  - 相机可见性：材质渲染方式为「混合」且关掉「透明重叠」时，EEVEE 先画该物体的深度预通道，预通道不看输出桥的不透明度，被 Morph 隐藏的部件仍挡住后画的混合物体（仿渲里隐藏的裤袜在显示的膝袜上抠出皮肤色斑块）。现在给“所有材质都带输出桥、且至少一个是混合无重叠”的物体加驱动：所有桥的不透明度之和为 0 时 `visible_camera` 关闭。物体原本已关闭相机可见、或 `visible_camera` 上已有别的驱动时不加。驱动用简单表达式，不需要允许自动运行脚本。
- 波及：只打开面板或文件、没碰 Morph 的模型，换帧时不再被整体装桥；带 Morph 动画的模型照旧。允许结构改动的材质求值多一次遍历模型网格的相机可见性检查。
- 验证：
  - 新增 `mmd_morph_unbind_regression`，已并入默认矩阵：只有状态时换帧不装桥；带动画时换帧装桥；混合无重叠的物体在不透明度 0 时相机不可见、1 时可见，抖动材质的物体不加驱动；解除绑定后桥全部移除、连线与上游 Alpha 恢复、驱动移除且相机可见、形态键归零、mmd_tools Runtime 与约束移除、数值和动画保留、换帧不再装桥；再改滑块重新绑定并恢复保留的数值；第二轮解绑再绑定后每个材质仍只有一个桥。
  - 默认自包含矩阵 4.4.3 / 5.2.1 LTS / 5.3.0 共 108 / 108（36 项 × 3）；离线 pytest 29 项通过（绑定标记写在延迟判断之后：换帧时延迟到定时器的求值不提前写标记，`test_frame_morph_setup_is_deferred` 依赖这一顺序），改动后 Morph 相关四项在三个版本上重跑通过。本机 4.5 只有数据目录、没有可执行文件，4.5 LTS 未测。
  - 终末地仿渲工程（集合模式重建）在 5.3.0 实测：两个丝袜集合都勾着、只开 `膝襪+` 绑定后，隐藏的裤袜及其描边外壳退出相机视图，画面与只勾膝袜集合逐像素相同（之前的斑块没有了）；裤袜 morph 0.5 与不装插件时物体属性「不透明度」0.5 逐像素相同；解除绑定后输出桥 0 个、驱动 0 个、相机可见，画面与不装插件两个集合都勾逐像素相同。
- 版本：v1.0.4-dev，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-12-08 - v1.0.4-dev 材质 Morph 输出桥：自定义渲染节点下的默认显隐与描边

- 目的：用户在自定义材质（终末地仿渲）的工程里用材质 Morph 控制部件显隐，要求不管前置节点是什么，接上插件的输出桥就由插件控制，这样 VMD 里的 Morph 关键帧可以直接驱动显隐。实测发现两处偏差。一，输出桥只在某个材质 Morph 第一次取非零值时才装：没装桥之前，自定义材质不读 PMX Alpha，PMX Alpha 为 0、本应隐藏的部件照样显示。二，描边材质只在 Morph 把描边 Alpha 推离 1 时才装桥：PMX 描边 Alpha 为 0、Morph +1 显示的部件（如素体的丝袜）拖回 0 时，描边一直没装桥，本体隐藏了，描边外壳还留着。mmd_tools 的描边预览在 Morph 1 时同样一直透明。
- 关键文件：`mmd_station/mmd_morph_editor.py`（`_apply_material_values`、`_ensure_output_bridges`），`tests/mmd_morph_editor_regression.py`。
- 行为：每个被材质 Morph 针对的材质及其描边材质（`mmd_edge.<名>` 或带 `spx_morph_edge_parent_uid` 的自定义描边）在第一次完整求值时就装桥；权重为 0 时显示 PMX 基础 Alpha / 描边 Alpha，不再依赖前置节点自己读 Alpha。换帧求值仍只用已装好的桥，缺桥时照旧排到安全 timer 里补装。如果 mmd_tools 把自己的着色器直接接回材质输出，留下的悬空桥会被复用，不再新建第二个。不被任何材质 Morph 针对的材质不动。
- 波及：mmd_tools 原生材质在装桥后由桥接管 Alpha（上游 Alpha 归一为 1），画面等价。材质 Morph 第一次求值时会一次性给所有目标材质装桥。
- 验证：回归测试改为断言首次完整求值后所有目标材质都带桥且在基础 Alpha；新增“PMX 描边 Alpha 0、Morph +1”在 mmd_tools 描边预览和自定义描边两种情况下 0/1 往返的断言；`move()` 之后重新取得 `hide_morph`，修复测试里偶发的旧 RNA 引用（5.2 上出现过一次）。Blender 4.4.3 / 5.2.1 LTS / 5.3.0 各跑 `mmd_morph_editor_regression`、`material_identity_blender`，每个版本连跑三轮全部通过；本机没有 4.5 LTS 可执行文件，4.5 未测。离线 pytest 29 项通过。终末地仿渲工程实测：丝袜材质 Morph 0 的画面与排除丝袜集合逐像素相同，Morph 1 与原先勾选集合基本一致。
- 版本：v1.0.4-dev，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-12-04 - v1.0.4-dev 拖动骨骼时物理抽搐、极速模式网格落后骨架：修复

- 目的：用户亲自验收时报告两个问题，12 月 3 日那批改动之前的版本都没有。一，两个物理 DLL 下只要在姿态模式里实时拖动骨骼，物理就抽搐；二，极速模式里快速移动骨架，网格要过好一会才跟上。
- 复现方法：在不显示的桌面上开一个真实的 Blender 窗口（真实主循环，不是后台模式），打开用户的庄方宜工程（不保存），用定时器把 `全ての親` 沿世界 X 轴来回移动（幅度 0.25 m、周期 2 秒），预览照常由自己的定时器驱动。每个 tick 记录：骨骼自身的数值、解算器里一个跟骨刚体的位置、取输入时走了哪条路径；极速模式另记每次绘制时骨架叠加层与网格的位置。临时脚本，没有留在仓库里。
- 测量（庄方宜，381 刚体，主循环约 62 ms 一轮）：

  | | 12-03 改动前（ceda4a7，Blender 显示） | 修复前（22574ba） | 修复后 |
  |---|---|---|---|
  | 取输入的方式 | 每个 tick 强制求值 | 约 58 次沿用旧姿态、40 次取到新姿态 | 每个 tick 都取到新姿态（95 次里 94 次） |
  | 跟骨刚体原地不动的 tick | 0 | 57% | 0 |
  | 一次走过 1.8 倍以上的 tick | 0 | 27% | 0 |
  | 跟骨刚体相对骨骼数值 | 同一轮 | 忽前忽后 | 正好晚一轮（差值中位 0.0 mm） |
  | 主循环一轮 | 78 ms | 62 ms | 62 ms |
  | 极速模式：网格落后骨架 | （没有极速模式） | 中位 72 至 84 mm（约 145 ms），最大 177 mm | 0 |

  两个 DLL 的数字基本相同。极速模式下修复后跟骨刚体晚两轮（解算在后台线程，结果下一轮才取回），同样每轮都跟上。
- 原因一（抽搐）：V3 第一批把交互 tick 的强制求值去掉，改为等 Blender 重绘时自己求值、下一个 tick 再取。取用时把「骨骼此刻的数值」记成了这份输入对应的数值，可求值结果其实属于上一次重绘时的数值。拖动中骨骼数值每轮都在变，于是下一次重绘求出来的新姿态被判成「和已缓存的输入一样」而丢掉，再下一个 tick 发现数值变了又没有新的求值结果，只好沿用旧目标。结果是取一次、丢一次：跟骨刚体一个 tick 不动、下一个 tick 走两轮的距离。12 月 3 日又把跟骨刚体改成「只写运动状态、速度由 Bullet 算」，这种走走停停直接变成速度脉冲，传给挂在上面的链条。
- 原因二（网格落后）：极速模式的网格用的是「取输入时的姿态 + 那一步的物理结果」，要等后台那一步算完、下一轮取回才画，比 Blender 当场画出的骨架叠加层晚两到三轮。
- 修法：
  - `runtime.py` 的 depsgraph 回调在骨架被求值时记下骨骼当时的 `matrix_basis`（`PoseInputAdapter.evaluated_basis`）；`pose_pipeline.py` 取用求值结果时把它记为这份输入对应的数值。这样拖动中每一次求值都会被取到。
  - 姿态已改但 Blender 还没求值的 tick 不走物理，时间留给下一步（`PreviewWorld.hold_pending_step`、`take_step_seconds`）；播放开始时丢掉留存的时间。
  - 没有播放、按墙上时钟走的 tick，一次要补多个 1/60 秒步时，跟骨刚体的目标在各步之间均匀过渡。MMD 本体：`PreviewWorld._advance_wall_clock` 按整步推进，每步前把骨骼目标写成上一步与当前之间的插值（`_blend_kinematic_targets`），不改原生库；PMX Editor 目标：`pmx_editor_host.tick(spread=True)`、`EditorModel.place_static_between`。Blender 播放、极速播放、烘焙不走这条路，PMX Editor 目标在那里仍是每帧写一次，和编辑器逐位对照的那条路径没有变。
  - 极速模式：`FastPresenter.follow` 让每次绘制先读 Blender 刚求值的姿态，再用 `PhysicsResolve.resolve_relative` 把物理结果按「相对父骨」的形式叠上去（`driver_locals`）。插件自带播放时仍显示缓存的姿态。
  - 没有整步可走的 tick：按墙上时钟走时，一个 tick 的时间可能不够一个 1/60 秒步。强制求值那条路径在读姿态前会把物理骨骼放回动作数值（`_restore_driver_basis`），这时若不走物理，结果就不会写回，下一个 tick 的「姿态被大面积清除」检测会把裸露的骨骼当成用户清空了姿态而自动重置物理（素材回归 `mmd_ik_transform_modal_regression` 抓到）。新增会话标记 `output_displaced`：强制求值放回骨骼后置位，`apply_step` 写回后清除；`PreviewSession.tick`、多模型并行 tick（`_timer_tick_parallel`）、烘焙的 `step()` 在没有走物理但标记置位时照样把上一步的结果写回。极速模式不往骨架写结果，不涉及。
  - 后台线程里的步进不读会话列表：新增 `PreviewWorld.kinematic_walkers`，和 `mmd_sources` 一样在主线程收集；`tests/test_bake_isolation.py` 的世界替身随之更新。
- 行为边界：物理的输入比骨骼自身的数值晚一轮（极速模式两轮），12 月 3 日的改动前是同一轮；这是不强制求值的代价，换来的是主循环一轮从 78 ms 降到 62 ms。显示上，网格的非物理部分没有延迟，物理链条只是晚一两轮才对拖动作出反应，不会与父骨脱开。IK 等约束驱动的骨骼同样要等 Blender 求值。
- 波及：交互取输入的记账对两个目标、两种显示方式都生效；Blender 播放与烘焙的步进没有变。
- 验证：
  - `python -m pytest -q tests/test_*.py` 29 项通过。
  - 默认矩阵 Blender 4.4.3 与 5.2.1 LTS 共 70/70（35 项 × 2）。新增 `tests/physics_interactive_drag_regression.py`（自生成链条，两个 DLL）：按「改骨骼、tick、Blender 求值」的顺序逐轮断言跟骨刚体站在骨骼上一轮的位置；一个 tick 要走四步时四等分；不够一步的 tick 之后物理骨骼仍带着上次的结果、下一个 tick 不自动重置；播放时节奏不变；`resolve_relative` 在原姿态上恒等、在父骨移动后整体跟随。对照：修复前的 22574ba 失败于 `('MMD', 4, 0.03, 0.04)`；把 `output_displaced` 的写回去掉则失败于新加的断言。
  - 真实素材回归 19 项 × 两个版本 38/38。
  - PMX Editor 逐位对照没有受影响：宿主对照 `PMX_EDITOR_HOST_OK 240 290`；导出对照两个版本都是 182/182，拉回 287 次，最大误差 0。
  - MMD 对照没有受影响：`mmd_pose_source_parity` 两个版本通过；端到端探针的数字不变（逐帧中位 0.0036、逐帧均值的中位 0.0112）。
  - 真实窗口探针（庄方宜，不保存），最终代码：4.4.3 上两个 DLL × 两种显示四种组合，每个 tick 都取到新姿态（94/95、94/95、93/95、92/94，强制求值 0 次）；Blender 显示下跟骨刚体与上一轮骨骼数值之差的中位与 95 分位都是 0.0 mm，极速模式下与上两轮之差同样是 0.0 mm，网格落后骨架 0。5.2.1 LTS 上同一探针：主循环一轮 38 ms（Blender 显示）与 22 ms（极速模式），结论相同，这也是极速模式第一次在 5.2 的真实窗口里实际画出来。
  - 没有验证的：探针用定时器改骨骼数值，没有真的按住鼠标走 G/R 的 modal 操作（两者走同一条取输入的路径）；Blender 4.5 LTS 本机没有安装，未测。
- 未打包、未 push。

## 2026-12-03 - v1.0.4-dev 两个目标都按静置姿态绑定；「更新刚体 / Joint 到当前姿态」不再影响预览

- 目的：用户要求两件事。一是 MMD 本体目标也像 PMX Editor 目标那样，在摆好姿态的帧上不用先点「更新刚体 / Joint 到当前姿态」就能启动；二是让那个操作在现在的绑定方式下不出错（上一条里，PMX Editor 目标下先点它会让姿态叠加两次）。
- 绑定（`runtime.py`）：
  - `_body_desc` 给解算器的骨骼变换从「启动时的姿态」改为「骨骼的静置姿态」，刚体取它在静置时的矩阵。MMD 目标 DLL 内部的绑定关系本来就由这两者算出，所以不用改原生代码。
  - 建世界后，MMD 目标配「Blender 求值」时多一步 `_place_bodies_on_pose`：带骨骼的刚体放到「骨骼自静置以来的变换 × 刚体静置矩阵」并停下（`mmd_solver_reset_body_basis`，这也是 MikuMikuDance 复位时放刚体的位置）；跟骨刚体先用 `mmd_solver_set_body_target_transform` 把这里记成 `step` 插值的起点，否则第一帧会从静置位置插值过来。「MMD 原生求值」和 PMX Editor 目标各自原有的复位不变。
  - 世界重建后把会话的目标缓存清掉，新解算器的第一次提交发送全部骨骼目标（原先靠描述符里带着当前姿态才不出错）。
  - 显示用的 0 型刚体偏移、极速播放重设启动快照时的偏移，也都改成按静置姿态算。
- 「更新刚体 / Joint 到当前姿态」（`align_model_physics_to_pose`）：
  - 除了原有的静置矩阵 `mmd_station_physics_rest_matrix`，现在还在每个刚体与 Joint 对象上记下它把对象摆到的矩阵 `mmd_station_physics_posed_matrix`。
  - 求对象静置位置的规则，预览（`_physics_rest_world`）和操作自己（`_alignment_rest_matrix`）用同一条：没有记录的对象就在它现在的位置；还停在被摆到的位置的取记录的静置矩阵；摆过之后又改动的，把改动按同一个变换带回静置姿态（原先下一次执行会把这种改动丢掉）；旧版本摆过、没留「摆到的矩阵」的对象，只在它正好停在当前姿态会把它摆到的位置时按记录的静置矩阵算，否则按现在的位置算。
  - 骨架在静置位置时执行：有完整记录的对象回到各自的静置位置（原先会把摆出去的位置记成新的静置位置）；旧版本留下的对象仍按原约定刷新。
  - 姿态增量的计算提成 `_pose_deltas`，操作与预览共用。操作的说明文字改写，翻译表同步。
- `pmx_export.py`：`rigid_values` / `joint_values` 可传入静置矩阵；被摆到姿态处的对象按静置位置取值，其余对象仍直接取对象自己的矩阵，所以与导出文件逐位一致的结论不变。
- 行为变化：
  - MMD 本体目标：在非静置的帧上启动，刚体不再带着一个恒定的错位；从静置帧启动的行为与原来相同（刚体就建在那里，再放一次是同一个位置）。
  - 用源 PMX 数值的条件比原来容易满足：对象被摆到姿态处时，原先因为旋转对不上源文件而退回 Blender 的数值，现在按静置矩阵比对。
  - 旧版本摆过刚体、且之后换了帧又没再点的工程：对象停在别的姿态处，按现在的位置算，会错位，和旧版本在这种状态下一样；在任意一帧再点一次该操作即可。
- 波及：两个目标的预览与烘焙都经过这次改动的描述符路径；PMX Editor 目标只在对象被摆过时结果不同。
- 验证：新增自包含回归 `physics_rest_binding_regression`（两个 DLL 各一遍：在姿态帧直接启动时刚体在姿态处、场景对象不动、第一帧不甩；先摆到姿态再启动得到同一个世界，换一帧启动也一样；摆过之后的改动被带回静置姿态；骨架在静置位置时执行回到静置；旧版本留下的对象在同一帧被认出），已并入默认矩阵。默认自包含矩阵 4.4.3 / 5.2.1 共 67 / 68：没过的是 5.2.1 上的 `mmd_morph_editor_regression`（形态键编辑器，与物理无关），随后单独重跑 4 次全过，是偶发。真实资产 19 项 38 / 38。`pmx_editor_export_parity` 两个版本 182 / 182、拉回 287 / 287、字段差异 0。`mmd_pose_source_parity` 两个版本通过。`mmd_end_to_end_probe`（MMD 目标、Blender 求值、Rossi 配 Teo，4.4.3）：先点操作再启动，动态刚体到 MMD 的距离「每帧中位数的中位」0.0036、「每帧均值的中位」0.0112，与改动前的存档（0.0036 / 0.0111）一致；去掉点操作那一步、直接在姿态帧启动，各项数字与点了的完全相同（临时脚本，没有留成回归）。离线 pytest 29 / 29。Blender 4.5 本机没有，未测。
- 未打包、未 push。

## 2026-12-03 - v1.0.4-dev PMX 编辑器目标只留编辑器的做法；导出再导入的一致性实测

- 目的：用户看到面板上有两种驱动方式后决定 PMX Editor 目标只留一种。去掉上一条加的「驱动方式」选项和原先的驱动（按预览开始时的位置绑定骨骼、跟骨刚体的目标在子步之间插值），这个目标现在只按 PMX Editor 动作视图的方式建世界和推进。
- 改动：
  - `runtime.py`：`editor_drive` 只看目标是不是 PMX Editor。
  - `ui.py`：去掉 `preview_pmx_drive`（只在今天的开发提交里存在过，没有进过发布版）；选 PMX Editor 目标时显示两边默认重力不同的提示；目标的说明改写。翻译表同步，去掉不再使用的条目。
  - `cache.py`：指纹里的那一项现在对 PMX Editor 目标恒有，旧驱动留下的烘焙断点不会被接着用。
  - 测试：`pmx_editor_drive_regression`、`pmx_editor_export_parity` 去掉对该选项的引用。
  - 原生一侧没有动：`mmd_solver_step`、`mmd_solver_set_bone_target` 仍在 PMX 目标 DLL 的接口里，插件不再调用，只有原生测试在用。
- 行为变化：用 PMX Editor 目标的预览与烘焙结果都会变（区别见上一条）。在非静置的帧上启动不再需要先点「更新刚体 / Joint 到当前姿态」：刚体绑定的是骨骼的静置姿态，启动时解算器里的刚体被放到「当前姿态相对静置的变换 × 刚体初始矩阵」处，场景里的刚体对象不动。先点了那个工具反而会让姿态叠加两次；它现在只对 MMD 本体目标有意义，按钮没有加限制。
- 没有动的：MMD 本体目标。它的「姿态来源」两个选项不是同一类重复（「Blender 求值」读 Blender 里的姿态，能手动摆姿、能和别的插件共存；「MMD 原生求值」只读源 PMX 与 VMD，用来和 MikuMikuDance 核对），去掉哪一个都会丢功能，等用户定。
- 导出再导入实测（用户问：自己正在做的模型，和别人导入发布后的 PMX，物理是否完全一样）：Rossi 导入后导出一份 A（作者一侧）；另一个进程用导入操作的默认选项导入 A，再导出 B（使用者一侧）；两边用 PMX Editor 目标跑同一段 Teo 动作 180 帧，4.4.3。
  - 文件 A 与 B：刚体与 Joint 的数量、顺序相同；刚体的位置、质量、阻尼、弹性、摩擦、组与掩码逐位相同。不同的是刚体旋转 125 个（最大 1.2e-7 弧度）、刚体尺寸 28 个（最大 4.8e-7）、Joint 旋转 101 个（最大 2.4e-7）、Joint 移动限制 11 个（最大 3e-8）。
  - 建出来的世界：339 个刚体里 221 个逐位相同，其余最大差 3e-7。
  - 跑起来：跟骨刚体两边最多差 1e-6；动态刚体两边的距离，复位后中位 0.0001、最大 0.006，第 30 帧中位 0.0065、最大 0.16，之后中位约 0.001、最大 0.03 到 0.07（MMD 单位，模型高约 21）。量级与 MMD 自己两次播放之间的差（最大 0.11）相同。
  - 结论：不是逐位相同，差在 mmd_tools 导入再导出时旋转与尺寸的最后一两位，物理把它放大，但仍在看不出来的范围。逐位一致的那一对是「作者的 Blender」与「PMX Editor 打开发布的文件」。只测了一次往返、一个模型；再往返一次是否稳定没有测。表格在审计文档的「导出再导入」一节。
- 验证：默认自包含矩阵 4.4.3 / 5.2.1 共 66 / 66（含 `pmx_editor_drive_regression` 与 `i18n_blender_smoke`）；`pmx_editor_export_parity` 在两个版本上 182 / 182、拉回 287 / 287、字段差异 0；离线 pytest 29 / 29。真实资产 19 项在两个版本上 37 / 38：没过的是 5.2.1 上 `mmd_00_split_material_physics_regression` 的计时断言（用的是 MMD 本体目标，这次改动不经过它）。同一台机器上单独重跑：当前代码 5 次过 4 次，上一次提交的代码 3 次过 2 次，失败时都是代理 tick 耗时超过基线的 1.2 倍（例如 23.8 ms 对 29.5 ms），是阈值附近的抖动，不是这次引入的。Blender 4.5 本机没有，未测。
- 未打包、未 push。

## 2026-12-03 - v1.0.4-dev PMX 编辑器目标：宿主一侧对齐，以导出的 PMX 为准整链逐位通过

- 目的：用户定下「PMX 编辑器的对照以 Blender 导出的 PMX 为准」。把上一条留下的宿主一侧补齐：按导出文件的数值与顺序建世界，按编辑器动作视图的顺序复位、步进、拉回跑远的刚体。做成 PMX Editor 物理 DLL 下的一种驱动方式，原有驱动方式不变。
- 编辑器的做法是读出来的，不是猜的：
  - IL（`PmxEditorLib.dll`、`VmdViewLib.dll`、`SlimDX.dll`）：播放动作的是动作视图 `VMDViewForm`。帧号以半帧计，30 帧显示时每拍前进两格。开播时 `UpdatePhysics_CurrentPose`：`SetBodyTransform(全部刚体)` → `NormalizeJoint` → `ClearBodyForces` → `Step(PhysicsPassFrameCount)`，该值在构造时设为 5。每拍 `TransformCurrentPhysics`：`SetBodyTransform(只 0 型)` → `Step(1)`，帧率为 30 时再 `Step(1)` → `PullFarBodys`（`InnerLock` 默认开）→ `UpdateBoneTransform(只动态)` → `FitBodyToBone`（`EnableBoneFit` 默认开）。骨骼求值分两段：物理前把每根骨骼的矩阵清回单位阵、再按动作重算（所以上一拍的物理结果不带入下一拍的跟骨刚体），物理后只重算带标志的那一组骨骼。
  - `SetBodyTransform`：刚体矩阵 = 初始矩阵 × 骨骼的蒙皮矩阵（骨骼自静置以来的变换）；刚体的骨骼索引为负时取 0 号骨。
  - `FitBodyToBone` 不动刚体，只把 2 型刚体那根骨骼的位置放回父骨之下的初始偏移处。也就是编辑器从不把动态刚体贴回骨骼。
  - `PullFarBodys`：先一次读回全部刚体的矩阵；对每个移动被锁死的 Joint（类型 0、1 要求六个移动限制全为 0，类型 4 要求 X 的两个为 0，类型 2、3、5 恒真），两端刚体原点的距离减去静置距离（两端刚体到 Joint 的距离之和）大于 2 时，把第二个刚体沿指向第一个的方向移动超出的量，用 `SetData1` 写回；后面的 Joint 看到的是已移动的位置。
  - SlimDX 的 `Vector3.Length` / `Distance` 把分量提升到 double 求平方和，开方后再舍回 float。起初按单精度求和，拉回那一拍差最后一位（252 / 339）；照 IL 改后逐位一致。
  - 机器码（`PmxNLib.dll`，objdump 反汇编，托管入口的地址从元数据表取）：`Step(n)` 是 `stepSimulation(n × dt, 10, dt)`，`dt` 为单精度 1/60；`SetData1` / `SetData1b` 对任何刚体都是「运动状态取矩阵 → `setMotionState`（世界变换从运动状态读回）」，`SetData1` 再把线速度、角速度清零；`SetData1C(i, true)` 清线速度、角速度和两个插值速度，插值变换取世界变换，清受力；`NormalizeJoint` 对 6DOF 类与滑动类 Joint 用单位变换调 `calculateTransforms`，只改缓存的坐标系，下一步求解前 Bullet 会按刚体重算，对步进没有影响。上一条靠穷举得到的「跟骨刚体只写运动状态」与此一致（运动学刚体的世界变换每步都从运动状态重取）。
- 实现：
  - `native/mmd_physics_solver`：胶水层新增 `place_rigidbody_matrix`、`clear_rigidbody_motion`；Rust 新增 `place_body_basis`、`clear_body_motion` 及导出 `mmd_solver_place_body_basis`、`mmd_solver_clear_body_motion`。原生测试 16 / 16（新增一条）。只增不改，ABI 号不变。重建后 `mmd_physics_solver_abi6.dll` SHA256 `84E1AA8E2B029D689D61E7965B4B8D4EB4C231E00D1954CF57B2802E6A33E35C`。
  - `mmd_station/physics_preview/pmx_editor_host.py`（新，不依赖 Blender）：建模型后的一步、复位、每帧的步与拉回、场景时间到步数的换算；一个模型在解算器里的状态（初始矩阵、目标矩阵、被锁 Joint 表）。
  - `mmd_station/physics_preview/pmx_export.py`（新）：用 mmd_tools 导出器的同一套 mathutils 运算取刚体与 Joint 的文件数值、导出顺序（按对象名）和文件的第一根骨骼，并换成解算器的描述符。
  - `runtime.py`：会话在该驱动方式下按导出顺序排列刚体与 Joint、用导出数值建描述符、骨骼绑定取静置姿态；每帧的目标是「蒙皮 × 初始矩阵」，步进前写一次；世界重建后走编辑器的建模型一步与复位，步进走 `pmx_editor_host.advance`（30 帧每帧两步、60 帧一步，每步各一次调用；其它帧率按时间攒够整步）。骨骼回写沿用原路径。`ffi.py` 加两个入口的绑定。
  - 界面：解算设置新增「驱动方式」（MMD Station / PMX Editor 动作视图），只在 PMX Editor DLL 下可用，默认 MMD Station；选中编辑器方式时提示两边默认重力不同。翻译表同步。
  - `cache.py`：烘焙缓存的指纹在该驱动方式下多一项，两种方式的断点不互用；原有缓存的指纹不变。
- 顺带改动（对所有目标生效）：停止或复位预览时，刚体与 Joint 对象原先是按保存的世界矩阵写回。Blender 把矩阵拆成位置、旋转、缩放再合成，结果可能差最后一位，于是每跑一次预览，之后导出的 PMX 就漂一点，同一场景两次预览也不逐位相同。现在模型根对象没被移动过时，改为放回对象原本的位置、旋转、缩放数值，完全不变；根对象被移动过时仍按世界矩阵还原。
- 实测：
  - 宿主序列对编辑器物理库（`tests/pmx_editor_host_parity.py`，纯 Python，Rossi 原始 PMX，339 刚体 / 471 Joint / 294 个被锁的 Joint，同一批矩阵分别交给 `PmxNLib.dll` 和本 DLL）：每拍两步 240 拍、第 120 拍整体跳 40 单位：建世界、建模型后的一步、复位、240 拍共 243 次比较，全部 339 个刚体逐位相同；编辑器拉回 290 次，这里 290 次。每拍一步 300 拍、第 150 拍跳：303 / 303，拉回 285 / 285。
  - 经 Blender 的整链（`tests/pmx_editor_export_parity.py`）：导入 Rossi 与 Teo 动作 → 用 mmd_tools 导出 → 先开着「显示刚体运动」跑 5 帧预览再停 → 重新开预览逐帧推进，把插件交给解算器的矩阵原样交给编辑器物理库，编辑器物理库读的是导出的那个文件。

    | Blender | 帧率 | 帧数 | 与文件不同的刚体 / Joint 字段 | 全部 339 个刚体逐位相同的比较次数 | 拉回次数（编辑器 / 插件） |
    |---|---:|---:|---:|---:|---:|
    | 4.4.3 | 30 | 180，第 90 帧骨架对象跳 40 单位 | 0 | 182 / 182 | 287 / 287 |
    | 5.2.1 | 30 | 180，同上 | 0 | 182 / 182 | 287 / 287 |
    | 4.4.3 | 60 | 240，不跳 | 0 | 242 / 242 | 0 / 0 |

    比较点是：建好的世界、复位后、每帧结束时。上一条说的「导入会改数值」在这个口径下不再是差异：角阻尼被 Blender 截到 1 之后，导出的文件里也是 1，两边一致。
  - 上一条的核心对照用新 DLL 重跑：241 / 361 / 301 不变。
- 行为边界：
  - 证明的是物理这一层：同样的骨骼姿态进去，出来的刚体逐位相同。骨骼姿态本身是 Blender 求的；PMX Editor 用自己的代码求动作（IK、付与），这一层没有对照。
  - 编辑器里不带「物理后变形」标志的非物理子骨不会跟随物理父骨；Blender 里子骨总是跟随父骨。显示上的这点差别没有模拟。
  - 2 型刚体的骨骼位置：编辑器取父骨物理前的矩阵乘初始偏移（父骨也是 2 型且刚体编号更小时取它修正后的矩阵），插件沿用按父到子传播的做法。整条都是 2 型的链两者一致，其它搭配没有对照。
  - 每次复位都重建世界，等于编辑器刚载入模型后的第一遍播放。编辑器循环播放的第二遍只复位不重建，没有对照。
  - 两边默认重力不同（编辑器 9.81，本面板 9.8），核对时要设成一样。
  - 「更新刚体 / Joint 到当前姿态」是给原有驱动方式用的：它把刚体对象挪到姿态处。编辑器方式下世界会按挪动后的位置建立、再叠加姿态，两者不要同用。
  - 导出时若勾选 mmd_tools 的「修正骨骼顺序」，没有骨骼的刚体跟随的「第一根骨骼」可能与导出前判断的不同（只影响没有骨骼的刚体）。
- 波及：默认驱动方式与 MMD 目标的解算路径没有改；对它们生效的只有「停止 / 复位时刚体对象放回原值」这一处。
- 验证：PMX 目标原生测试 16 / 16；`pmx_editor_core_parity` 三段轨迹 241 / 361 / 301；`pmx_editor_host_parity` 243 / 243 与 303 / 303；`pmx_editor_export_parity` 在 4.4.3 与 5.2.1 上通过（上表）；新增的自包含回归 `pmx_editor_drive_regression`（用生成的模型导出一份 PMX 核对数值与顺序，并查姿态启动、每帧步数、拉回、两次播放逐位相同、烘焙走同样的步、其它驱动方式与目标不走这条路）已并入默认矩阵；4.4.3 / 5.2.1 默认自包含矩阵 66 / 66（含 `i18n_blender_smoke`）；真实资产 19 项 38 / 38；极速模式（后台线程步进、自带播放）下用编辑器驱动方式跑通，两个版本都正常，这一项是临时脚本，没有留成回归；离线 pytest 29 / 29。Blender 4.5 本机没有，未测。
- 未做：PMX Editor 自己的骨骼求值（IK、付与、物理前后两段的顺序）、第二个模型、x86 的 PmxNLib、编辑器变形视图（手动摆姿）按 `RealtimeUpdateFPS` 的节奏、软体。未打包、未 push。

## 2026-12-03 - v1.0.4-dev PMX 编辑器目标：解算核心对 PmxNLib 逐位通过；骨骼求值器换回 VC9

- 目的：用户批准下载两套旧编译器后，把骨骼求值器换回 MMD 自己用的 VC9，并开始对齐 PMX 编辑器。这一条做到解算核心（L1）：给定同样的刚体、Joint 和跟骨刚体的矩阵序列，插件的 PMX 目标 DLL 与 PMX 编辑器 0.2.5.4 的物理库每一步逐位相同。
- 工具链（都解包在 `D:\Tools\mmd-station-toolchains`，安装包留在其 `_downloads` 下）：
  - VC9：`VCForPython27.msi`，87,891,968 字节。微软自己的下载地址已返回 404，取自互联网档案馆对该地址 2021-01-06 的存档；SHA256 `070474DB76A2E625513A5835DF4595DF9324D820F9CC97EAB2A596DCBC2F5CBF`，微软数字签名有效。`msiexec /a` 解包到 `vc9`，`cl 15.00.30729.01`。
  - VS2013 RTM：`VS2013_RTM_DskExp_ENU.iso`（Visual Studio Express 2013 桌面版），828,051,456 字节，取自 `download.microsoft.com`；SHA256 `1403F579199948E7C9D4046E17D1EB173CAD64A23E59208CF078437FB278F376`。只把其中四个带有效微软签名的 MSI（`vc_compilerCore86`、`vc_compilerCore86res`、`vc_LibraryDesktopX64`、`vc_librarycore86`）用 `msiexec /a` 解包到 `vs2013rtm`，没有运行安装程序；`cl 18.00.21005.1`，正是构建脚本锁定的版本。
- 骨骼求值器：`build.ps1` 与 `build_md.ps1` 改回 VC9，默认从工具链目录取。重建后的 `mmd_bone_solver.dll` SHA256 `F8284CF67E025AC3C82B0E34D573DD81E6CE290C682F8D22E4781F50B6625978`。两份 MMD 轨迹上的结果与上一条的 VC10 构建相同（264 / 361、93 / 361）。同一份源码两种编译器逐位比较：整帧 601 次、半帧步 801 次、`evaluate_before_physics` 200 次全部相同，2000 个随机小数时刻里 9 次不同。
- PMX 编辑器的对照怎么取：`tests/tools/capture_pmxeditor_trace.ps1` 把编辑器的 `PmxNLib.dll`（和它用到的 `SlimDX.dll`）加载进自己的进程，照 `PmxEditor.TransformPhysics` 的做法驱动：刚体与 Joint 按 `WriteBody` / `WriteJoint` 的格式写入（旋转经 `Quaternion.RotationYawPitchRoll(Y, X, Z)`），`SetObjects`，读回初始矩阵，走 `SetObject` 自带的一步；之后每拍给每个跟骨刚体「初始矩阵 × 骨骼变换」（`SetData1`），`Step(1)` 一次或两次，读回全部刚体的矩阵（`GetData1`）。调用顺序与数据格式是从 `PmxEditorLib.dll`、`PmxEditorCore.dll` 的 IL 读出来的（变形视图每拍：写跟骨刚体 → 步进，显示帧率低于 60 时再步进一次 → 拉回跑远的刚体 → 回写骨骼 → 把 2 型刚体贴回骨骼）。
- 录制时出过一次事故：起初借编辑器自己的 `PmxS` 读模型，它对这个模型会弹「読み込み中にエラーが発生しました」的确认框（文件里有一个不能解码的字符串），弹在了用户桌面上，而且挂住进程。现在脚本自己解析 PMX，不加载编辑器的界面库；`capture_pmxeditor_trace.py` 把它放到一个独立的、不显示的桌面上运行，超时会打印那个桌面上的窗口文字再结束进程。
- 实测（Rossi Ver1.0，339 刚体、471 Joint、44 个跟骨刚体；`tests/pmx_editor_core_parity.py`，纯 Python，把 PMX 的原始数值直接交给 DLL，世界缩放为 1）：
  - 之前发布的 `mmd_physics_solver_abi6.dll` 是现用 MSVC 构建的。用 VS2013 RTM 重建后：创建 339 / 339 逐位相同，`SetObject` 的那一步 339 / 339。
  - 跟骨刚体一动就全错：第一拍起 295 个动态刚体全部不同，最大差 1.9。原因是写法不同。把写入拆成 8 个开关（世界变换、插值变换、运动状态、速度清零、插值速度清零、受力清零、激活、更新 AABB）穷举：凡是写运动状态、不写插值变换的组合都逐位相同（同时写世界变换又更新 AABB 的在第 15 步分叉）。也就是 PmxNLib 对跟骨刚体只写运动状态，速度由 Bullet 在下一步算出，和 MMD 一样；插件原来是整体传送，速度恒为 0。
  - 改成只写运动状态后，三段轨迹全部通过，每一步 339 个刚体的 12 个 float 逐位相同：摆动 241 步、每拍两步的摆动 361 步、静止 301 步。
  - 单刚体对照：阻尼 0、0.5、0.999、1.0 以及线阻尼 0.1 配角阻尼 2.0，7 步逐位相同，所以角阻尼大于 1 在核心里也一致。
- 没有对上的是输入，不是核心：同一个模型经 mmd_tools 导入 Blender（0.08）后由插件建世界，创建时只有 205 / 339 逐位相同（其余差 4e-7 以内），第一步起就有可见差异。已确认的一个来源：Blender 刚体的角阻尼上限是 1，而这个 PMX 里有 128 个刚体的角阻尼在 1.125 到 2.0 之间，导入时被截断。PMX 目标不像 MMD 目标那样从源 PMX 取数值。这一块没有动。
- 改动：
  - `native/mmd_physics_solver`：胶水层新增 `get_rigidbody_matrix`、`set_rigidbody_motion_state_matrix`、`set_rigidbody_motion_state_transform`；Rust 新增 `set_body_target_basis`（只对跟骨刚体，写运动状态矩阵）、`step_raw`、`basis_transforms` 及对应导出 `mmd_solver_set_body_target_basis`、`mmd_solver_step_raw`、`mmd_solver_get_basis_transforms`（与 MMD 目标同名同签名）；`step` 对跟骨刚体改为只写运动状态。原生测试 15 / 15，新增一条（跟骨刚体的线速度等于位移除以步长）。`build.ps1` 默认从工具链目录取 VS2013 RTM。
  - 重建：`mmd_physics_solver_abi6.dll` SHA256 `8474CE1B91528A5E84274BD03F7AC24F257FA07E6A199581C7221EE8B92FD273`。
  - 测试与工具：`tests/tools/capture_pmxeditor_trace.ps1`、`tests/tools/capture_pmxeditor_trace.py`、`tests/tools/pmx_physics.py`（不依赖 Blender 的 PMX 刚体 / Joint 读取）、`tests/pmx_editor_core_parity.py`。轨迹与报告在 `_archive/parity-oracles/pmxeditor0254-rossi-20261203/`（不入 Git）。
  - 界面：PMX Editor 目标的说明改为「按 PMX Editor 0.2.5.4 的物理库构建的 DLL；解算核心已用其逐步结果逐位验证」，翻译表同步。
- 行为变化：PMX Editor 目标的预览与烘焙结果会变，跟骨刚体带上了速度，挂在上面的链条跟得更紧。默认目标（MMD 本体）不受影响。
- 验证：PMX 目标原生测试 15 / 15；`pmx_editor_core_parity` 三段轨迹 241 / 241、361 / 361、301 / 301；`mmd_bone_evaluator_parity` 两份 MMD 轨迹结果不变；4.4.3 / 5.2.1 默认自包含矩阵 64 / 64；真实资产 19 项 38 / 38（这次机器空闲，上一条里受负载影响的计时项也都通过）；`mmd_pose_source_parity` 与 `mmd_raw_continuous_parity` 在两个版本上通过；离线 pytest 29 / 29，`i18n_blender_smoke` 在默认矩阵内通过。Blender 4.5 本机没有，未测。
- 未做（PMX 编辑器这边剩下的都在宿主一侧）：变形视图每拍的节奏（目标一拍写一次，然后走一步或两步；插件是把目标在子步之间插值）、拉回跑远的刚体（`PullFarBodys`，距离 2）、2 型刚体贴回骨骼（`FitBodyToBone`）、复位的语义（`SetData1` 作用在动态刚体上、`SetData1C`、`NormalizeJoint`）、导入时被 Blender 改掉的数值、第二个模型、x86 的 PmxNLib。未打包、未 push。

## 2026-12-03 - v1.0.4-dev MMD 姿态来源：物理直接用 MMD 自己的姿态，按 1/60 秒求值

- 目的：上一条量出，剩下的偏差来自姿态而不是解算核心（Blender 的 IK 与 MMD 不同，44 个跟骨刚体里 17 个在整帧上就差 0.005 以上），而且把 Blender 的半帧求值接进去并不能改善。这一条把物理的姿态输入换成 MMD 自己的算法：解算设置里新增「姿态来源」，默认仍是「Blender 求值」，另一项「MMD 原生求值」由原生骨骼求值器直接读源 PMX 与 VMD。
- 先核实了求值器本身（`mmd_bone_solver.dll`，MMD IK 矫正用的那个；它与物理预览在 2026-08-31 的隔离重构里断开了）。不经过 Blender，直接拿它给出的跟骨刚体矩阵与 MMD 轨迹里的运动状态逐位比较（Rossi + m7_teo_0918，44 个跟骨刚体，361 个播放步）：
  - 现状：整帧 38–44 / 44 逐位相同；半帧中位数只有 4 / 44。
  - 半帧的原因是插值写错了。反汇编 `MikuMikuDance.exe`（关键帧取样在 RVA `0xcd37b` 与 `0xd1e39` 两处，代码相同）：四元数点积只有超过 1.0 才被钳到 0.999999，求值器写成了超过 0.999999 就钳。相邻两帧姿态几乎相同时两者差最后一位。改正后半帧中位数 42 / 44。
  - 二级 IK（变形阶层大于 0，本模型是高跟鞋）沿用上一次求值的结果。MMD 每 1/60 秒求一次，所以「上一次」是上一个物理步，不是上一帧。新增 `spx_mmd_bone_evaluate_step`，不看时间间隔，一律接着上一次求值。
  - 挂在物理骨下面的两个跟骨刚体（左右胸01）要先把上一步的物理结果回灌给求值器（`set_external_rigid_matrices_mmd` + `commit_external`），回灌后逐位相同。
  - 三项合起来：361 步里有 264 步是 44 个全部逐位相同。剩下的：右高跟鞋的二级 IK 在 65 步上差最后一位（中位 6e-8，最大 0.010），腿的 D 骨与「足+」在十步左右差 1e-7 级；另有 3 个半帧步，MMD 自己的求值时刻比「帧号 + 0.5」多了 float 的最后一位（扫描求值时刻后恰好在 +1 ulp 处 44 个全对）。第二份轨迹里这种步出现在别的位置（第 3、17–27 步等 34 步），所以它是 MMD 每次运行都不同的部分，不是可以对齐的目标。
- MMD 的物理复位（从轨迹读出）：动态刚体放到「刚体初始矩阵 × 骨骼矩阵」，速度清零；与求值器给出的 284 / 295 逐位相同，其余 11 个（挂在高跟鞋下面的链条）差 1e-7。复位的同一次调用里走一步 `stepSimulation(1/60, 10, 1/60)`，之后每个 30 帧动作帧两步。
- MMD 不能逐位重复自己的另一处：解算器内部带着暖启动状态（约束的累积冲量、接触缓存）。MMD 停着的时候每个显示帧都「复位 + 走一步」，开播时这份状态已经落在当前姿态上；新建的解算器没有。实测：全新解算器直接复位，第 0 帧动态刚体与 MMD 的偏差中位数 0.0005、95 分位 0.026；先做 8 轮「复位 + 一步」再正式复位（录到的两份轨迹开播前都是 8 轮），中位数 0.000007、95 分位 0.002。轮数再多不再变好，也不会收敛到逐位相同。MMD 两次运行之间，第 0 帧 288 / 295 逐位相同，第 2 帧起只剩个位数。
- 端到端（`tests/mmd_pose_source_parity.py`：mmd_tools 导入同一模型与动作，姿态来源选「MMD 原生求值」，从动作第 0 帧启动，像烘焙一样逐帧推进；不喂任何轨迹数据）：

  | 动态刚体与 MMD 的偏差（MMD 单位，1 = 8 cm；180 帧） | Blender 求值（上一条） | MMD 原生求值 | MMD 自己的两次运行 |
  |---|---:|---:|---:|
  | 各帧偏差中位数的中位数 | 0.0036 | 0.0014 | 0.0016 |
  | 各帧 95 分位的中位数 | 0.054 | 0.018 | 0.020 |
  | 第 0 帧（复位后第一步）的中位数 | — | 0.000007 | 0（288 / 295 逐位相同） |

  跟骨刚体每帧逐位相同 40–44 / 44（中位 42）。对第二份轨迹的结果是 0.0016 / 0.020。也就是说，插件现在离 MMD 的距离与 MMD 离它自己的距离相同。每帧耗时 23.8 ms（Blender 求值时 19.5 ms），其中已含每 1/60 秒一次的姿态求值（0.35 ms 一次）。
- 改动：
  - `native/mmd_bone_solver/mmd_bone_solver.cpp`：插值钳制；`evaluate` 增加「接着上一次」参数与导出 `spx_mmd_bone_evaluate_step`；整模型的刚体矩阵批量读写 `spx_mmd_bone_rigid_matrices`、`spx_mmd_bone_set_external_rigid_matrices_mmd`；ABI 2 → 3。`mmd_station/mmd_ik_runtime/ffi.py` 同步。
  - `native/mmd_physics_solver_mmd`：胶水层 `mmd_anim_bullet_world_reset_rigidbody_matrix`（世界变换、插值变换、运动状态设为给定矩阵，速度与受力清零；不更新 broadphase，留给下一步，与 MMD 一致），Rust `reset_body_basis`，导出 `mmd_solver_reset_body_basis`。原生测试 17 / 17，新增一条：复位后矩阵逐位等于输入、速度为零。
  - 新模块 `mmd_station/physics_preview/mmd_pose_source.py`：每个预览会话自己的求值器实例（不与 MMD IK 的会话共用）；`restart` 做 8 轮预热、复位、走第一步；`advance` 把一次推进拆成若干个 1/60 秒步，每步求值、写跟骨刚体的运动状态、`step_raw`、回灌。
  - `runtime.py`：会话在选了该来源时创建求值器，不满足条件就报错并恢复启动前改过的骨骼连接；`PreviewWorld.step / step_explicit / reset` 走新路径；`_read_pmx_physics` 的刚体项带上 PMX 序号，`_load_source_physics` 返回所用的 PMX 路径。`bake.py`：把当前帧告诉来源（快速烘焙不推进场景时间），第一帧沿用复位时已走的那一步。
  - `ui.py` 与翻译表：`preview_pose_source` 选择器放在「解算设置」里，只在 MMD 本体目标下可选。
- 行为边界：
  - 只在「MMD 本体」物理 DLL 下可用；需要模型的源 PMX（全部刚体都能在其中找到）和 mmd_tools 导入 VMD 时记在动作上的源文件（内容未变）；模型要在世界原点、骨架对象无旋转缩放。不满足时启动报错，不会悄悄退回 Blender 求值。
  - 该来源下物理不读 Blender 里对骨骼的任何改动（约束、驱动器、手动姿态、其它插件）。写回 Blender 的仍只有物理骨；非物理骨照旧由 Blender 显示，所以不开「MMD IK 矫正」时脚的显示位置可能与挂在上面的物理链条有可见的缝。
  - 默认的「Blender 求值」路径代码未改，结果不变。
- 工具链：骨骼求值器原先用 Visual C++ 9.0（Python 2.7 用的那个包，解压在 `%TEMP%` 下）构建，该目录已被系统清空，本机找不到第二份。`build.ps1` 改为与物理解算器相同的 VC10 SP1。换编译器的影响实测：同一份未改的源码，VC10 构建与原 VC9 的 DLL 逐位比较 2002 次求值 × 680 根骨，整帧 601 次、半帧 801 次、`evaluate_before_physics` 200 次全部相同，400 个随机小数时刻里有 2 次不同。另外确认了数学库不是变量：让求值器改走 MMD 实际加载的 `msvcr90.dll`（经激活上下文加载）与用 VC10 自带的三角函数，2002 次求值逐位相同。`build_md.ps1` 仍指向 VC9，未改。
- 重建：`mmd_bone_solver.dll` SHA256 `A387D36E8C387A6F1A9704F51CFE8A798480DD72428493C774D97831EB28DCCA`；`mmd_physics_solver_mmd_abi6.dll` SHA256 `F2F7FD2D506B92E10E9C346FF4C25DCD2D25925081D684B7C2B261CDAEAA50B8`。
- 影响范围：MMD IK 矫正用的是同一个求值器 DLL。插值的改正只在两个关键帧之间求值、且相邻关键帧姿态几乎相同时改变最后一位；整帧求值与 IK 本身的代码未动。
- 验证：解算器原生测试 17 / 17；4.4.3 / 5.2.1 默认自包含矩阵 64 / 64，其中新增 `mmd_pose_source_regression`（自生成的 PMX 与 VMD：解算器拿到的就是求值器的矩阵、每帧两步且落在半帧与整帧上、物理回灌生效、重复运行逐位相同、烘焙走同样的步数且结果一致、四种不满足条件的启动被拒绝且不留改动）；`mmd_pose_source_parity` 与 `mmd_raw_continuous_parity`（重建后的解算器仍是 401 / 401）在两个版本上通过，端到端数字两个版本完全相同；真实资产 19 项 37 / 38，未过的是 `physics_runtime_v2_performance_regression` 在 4.4.3 上的每拍耗时上限（12.2 ms 对 8 ms），当时机器被别的进程占满（CPU 99%）：同样负载下把未改动的提交检出来交替各跑三次，改动前 11.1–12.4 ms、改动后 11.6–11.9 ms，没有差别，这一项在本轮较早的一遍整批里是 6.3 ms 通过的；`mmd_00_split_material_physics_regression` 的耗时比值断言在负载下也时过时不过，最后一遍两个版本都过。离线 pytest 29 / 29（`test_bake_isolation` 的工作线程桩补了 `mmd_sources`，「步进线程不读会话」的约束不变）；`i18n_blender_smoke` 与 `headless_smoke` 通过。Blender 4.5 本机没有，未测。
- 求值器的逐步对照留成了测试 `tests/mmd_bone_evaluator_parity.py`（纯 Python，不需要 Blender）。第二份轨迹上它只有 93 / 361 步全部逐位相同：除了偏一位的半帧步，物理骨下面的两个跟骨刚体在全部整帧步上都与 MMD 不同（第一份只有 3 步），回灌早一步或晚一步都解释不了，原因未查。
- 未做：第二份轨迹里物理骨下方刚体的整帧差异；高跟鞋二级 IK 与腿 D 骨剩下的末位差异；模型不在原点时的支持；该来源下把求值器的非物理骨也显示到 Blender（现在要靠 MMD IK 矫正）；第二个模型；PMX 编辑器目标；恢复 VC9 工具链（需要重新下载）。未打包、未 push。

## 2026-12-03 - v1.0.4-dev 跟骨刚体改用 MMD 的驱动方式，并量出端到端差距

- 目的：上一条从 MMD 轨迹读出，MMD 对跟骨刚体只写运动状态，线速度与角速度由 Bullet 算出；插件的 `step` 每个子步把位置直接传送过去，线速度恒为 0。这一条把它改成 MMD 的方式。
- 改动（只在 MMD 本体目标）：`native/mmd_physics_solver_mmd/src/lib.rs` 的 `step` 不再调用 `set_rigidbody_position`，改为新增的 `set_rigidbody_motion_state_position`（胶水层 `mmd_bullet_api.cpp/.h`、`native.rs`）。子步之间的目标插值、旋转写入、`apply_world_delta`、复位用的传送接口都不变。PMX 编辑器目标的 DLL 未动。
- 原生测试 16/16，新增两条：跟骨刚体的线速度等于目标位移除以步长；`step` 在 1/60 步长下与「`set_body_target_basis` 写同一个运动状态 + `step_raw`」逐位相同（60 步，带链条）。后者加上上一条的重放，说明给定同样的跟骨矩阵时，插件的正式步进与 MMD 逐位一致。
- 重建：VC10 SP1，`mmd_physics_solver_mmd_abi6.dll` SHA256 `0C7E3CDB917DE8D8497B3B5D62A19BC5FB98184F72A710C6E292007806632B5A`。两份 MMD 轨迹用新 DLL 重放仍是 401 / 401、396 / 396（4.4.3 与 5.2.1）；重放改为走插件自己的 `set_body_target_basis`，不再靠钩子写运动状态。
- 端到端量尺 `tests/mmd_end_to_end_probe.py`：mmd_tools 导入同一模型与动作，先执行「更新刚体与 Joint 到当前姿态」，再按烘焙的方式逐帧推进（30 帧，每帧一次 `1/30`），与 MMD 轨迹比较每个刚体的位置。单位是 MMD 单位（1 = 8 cm），180 帧：

  | | 改动前（`2239056B…`） | 改动后 |
  |---|---:|---:|
  | 动态刚体平均偏差，第 5 / 10 / 20 / 30 帧（动作最快的一段） | 0.135 / 0.200 / 0.202 / 0.183 | 0.025 / 0.019 / 0.018 / 0.013 |
  | 动态刚体偏差中位数，同上 | 0.129 / 0.178 / 0.147 / 0.124 | 0.015 / 0.010 / 0.004 / 0.004 |
  | 动态刚体最大偏差（全程） | 1.93 | 0.61 |
  | 各帧平均偏差的中位数 | 0.027 | 0.011 |

  作为尺子：MMD 自己两次运行的动态刚体位置最多相差 0.11。
- 量尺同时给出的姿态来源差距：跟骨刚体位置偏差的中位数 0.0002（Blender 对动作的求值与 MMD 基本一致）；最大的是 IK 驱动的脚（高跟鞋、FootTie 0.27–0.60，膝 0.14–0.19），来自 Blender 的 IK 与 MMD 的 IK 不同。改动后剩下的最大偏差就在这些挂在脚上的刚体。量尺没有启用「MMD IK 矫正」。
- 量尺还暴露的使用前提：在非初始姿态下直接启动物理而不先「更新刚体与 Joint 到当前姿态」，刚体与骨骼之间会带一个恒定偏移（`_body_desc` 用启动时的当前骨骼矩阵与刚体物体的当前矩阵求相对关系）。这是既有行为，本轮未改。
- 界面文案：解算目标的说明改为如实表述，MMD 本体写「解算核心已用其播放轨迹逐位验证」，PMX Editor 写「尚未与原程序逐位对照」；翻译表同步。
- 影响范围：MMD 本体目标的预览与烘焙结果会变（跟骨刚体带上线速度后，Joint 链跟得更紧）。IK、展示代理、极速模式、时间驱动的代码未改。
- 验证：4.4.3 / 5.2.1 默认自包含矩阵 62/62；真实资产 19 项 38/38（其中 `mmd_00_split_material_physics_regression` 在 4.4.3 的整批运行里有一次计时断言未过，单独重跑两次通过，与本改动无关的负载抖动）；离线 pytest 29/29；`headless_smoke` 与 `i18n_blender_smoke` 通过。Blender 4.5 本机没有，未测。
- 未做：半帧姿态（MMD 每 1/60 秒求一次姿态，插件在帧间对刚体目标做线性插值）、跟骨矩阵的逐位来源、量尺启用 IK 矫正后的对照、第二个模型、PMX 编辑器目标。未打包、未 push。

## 2026-12-03 - v1.0.4-dev MMD 连续播放轨迹逐位重放通过

- 目的：上一条留下的缺口是「真实 MMD 连续播放的不复位轨迹」和「自然状态下的 broadphase 顺序」。这一轮把两件事都验证了。
- 抓取：`tests/tools/capture_mmd_raw_trace.py` 在隐藏、隔离的 MikuMikuDance 9.32 x64 里载入模型和动作并导出 0–180 帧，注入 `tests/tools/bin/mmd_raw_trace_hook_mmd932.dll`（源码 `mmd_raw_trace_hook_mmd932.cpp`，原先只在 `_archive` 里），不设 `MMD_RAW_TRACE_CONTROLLED`，broadphase 保持程序自己建出来的样子。每次 `stepSimulation` 前后记录全部刚体的完整状态。
- 重放：`tests/mmd_raw_continuous_parity.py` + `tests/tools/mmd_raw_replay_hook.cpp`（`build_mmd_raw_replay_hook.ps1`，VC10 SP1）。跟骨刚体每步只写入 MMD 的运动状态；动态刚体只有在 MMD 自己两步之间改写过的地方（未播放时的复位）才写入，其余完全靠解算器自己演化，漂移会留下并被报告。
- 结果（Rossi Ver1.0 + m7_teo_0918，339 个刚体，重建后的 `2239056B…` DLL，Blender 4.4.3 与 5.2.1）：第一份轨迹 401 / 401 次调用逐位相同，其中连续 386 次调用（362 个正步长）没有任何动态刚体被写入；第二份 396 / 396，连续 384 次（360 个正步长）。除世界变换外，插值变换、运动状态、线速度与角速度、插值速度、激活状态、碰撞标志也全部逐位相同。
- 自然顺序：重放侧不重排 broadphase 才对得上；按旧测试那样在第一步前移除并重新加入全部刚体，第 2 次调用就只剩 162 / 339。即解算器自己的建世界顺序与 MMD 一致，旧的「受控」口径只适用于同样受控抓取的轨迹。重放钩子的重排默认关闭，`SPX_MMD_ORACLE_REINSERT=1` 才打开。
- 反例对照：把第 100 次调用里一个跟骨刚体运动状态的一个浮点改动最低一位，测试在第 100 次调用报出第一个差异，之后 301 次调用不同。
- 从轨迹读出的 MMD 驱动方式（下一阶段运行时对齐的依据）：导出时每个 30 帧动作帧走两步，每步都是 `stepSimulation(1/60, 10, 1/60)`，44 个跟骨刚体的运动状态每步都变（不等于前后两步的线性中点，推断是按半帧求值的姿态）；跟骨刚体只写运动状态，线速度与角速度由 Bullet 算出（线速度最大 0.76）；未播放时每帧先把 295 个动态刚体复位（速度清零）再走一步。插件现在的 `step` 每个子步把跟骨刚体的位置直接传送过去，线速度恒为 0，这是与 MMD 的结构性差别，尚未改。
- MMD 自身的可重复性：同一程序、模型、动作的两次运行彼此不逐位相同。播放前的空闲步用的是墙上时钟，挂在物理骨下面的两个跟骨刚体从播放第一步起输入就不同；两次运行的动态刚体位置在 360 步内最多相差 0.11（模型高约 20）。所以逐位结论的口径是「同样的输入得到同样的输出」。
- 归档：两份轨迹、骨骼矩阵和带 SHA256 的清单在 `_archive/parity-oracles/mmd932-rossi-teo-20261203/`（不入 Git）。
- 影响范围：只新增测试与测试工具，插件源码与发布的 DLL 未变。README 里 broadphase 的说法（写成了 `btDbvtBroadphase`）改为实际的 `bt32BitAxisSweep3`。
- 未做：运行时驱动方式向 MMD 对齐（跟骨刚体改为只写运动状态、按 1/60 逐步给姿态）、跟骨刚体矩阵的逐位来源、第二个模型、PMX 编辑器目标。未打包、未 push。

## 2026-12-03 - v1.0.4-dev 恢复固定工具链并用 VC10 SP1 重建 MMD 目标解算器

- 上一条记录的阻塞已解除：经用户同意，从微软下载 `VC-Compiler-KB2519277.exe` 与 `GRMSDKX_EN_DVD.iso`（大小、签名、SHA1 均核对），只解包不安装，放在 `D:\Tools\mmd-station-toolchains`。取得与解包步骤写进 `native/mmd_physics_solver_mmd/README.md`。
- `build.ps1` 不再默认从 `%TEMP%` 找工具链（上次就是被系统清理掉的），改为 `MMD_TOOLCHAIN_ROOT`，未设置时用 `%LOCALAPPDATA%\mmd-station-toolchains`。编译器版本校验（`cl 16.00.40219.01`）不变。
- 重建 `mmd_physics_solver_mmd_abi6.dll`：源码为当前 HEAD（含 `mmd_solver_step_raw`），VC10 SP1，`/fp:fast /Ox`，原生测试 14/14。SHA256 由 `E84D2660…` 变为 `2239056B02995E1C20644134B470207E58312B301E5B52ED39A55724928CA619`。ABI 仍为 6，只多一个导出。
- 逐步对照（`tests/mmd_raw_multistep_parity.py`，4.4.3）：重建后的 DLL 在受控条件（挂采集钩子）下第 1 步 339 / 339、4068 / 4068 个浮点逐位相同；不挂钩子 165 / 339。重建前用现用 MSVC 构建的同一份源码是 46 / 339。第 2 步之后的不一致来自轨迹本身（MMD 在两步之间复位），不能用来判断连续模拟。
- 影响范围：所有使用「MMD 本体」目标的物理预览与烘焙，数值会与重建前略有不同（更接近 MMD）。PMX 编辑器目标的 DLL 未动。
- 验证：4.4.3 / 5.2.1 默认自包含矩阵 62/62；真实资产 19 项共 38/38（达妮婭 04 / 06 / 36、New Folder 00、Test 07，含预览管线、延迟、IK 隔离与交接、清空姿态、分材质代理、极速播放、共存）；离线 pytest 29/29。真实工程只读，SHA256 前后一致。
- 部署状态：替换时用户的 Blender 正占用旧 DLL，旧文件被改名为 `mmd_physics_solver_mmd_abi6.in-use-old.dll` 留在同目录，不入 Git，待 Blender 全部关闭后删除。已打开的 Blender 仍在用旧 DLL，重启后才加载新的。
- 未做：真实 MMD 连续播放的不复位轨迹、自然状态下 broadphase 顺序的验证、PMX 编辑器目标的工具链与对照。未打包、未 push。

## 2026-12-03 - v1.0.4-dev 与其它物理体系共存：实测、极速模式不接管模拟网格、共存回归

- 用户要求去掉模型的一部分 MMD 物理、换成其它插件的骨骼物理或软体 / 布料时「能兼容而不是报错」。在真实资产 `鳴潮-達妮婭/Test/07.blend` 上逐项实测当前行为：删掉胸部 9 个刚体而留下 13 个悬空 Joint、再连 Joint 一起删、另一个系统每 tick 改写被释放的胸部骨、给模型网格加布料和软体修改器，预览均正常运行，没有异常、自动重置或 tick 失败。
- 实测确认的所有权行为：被释放的骨不再出现在物理骨集合里；悬空 Joint 在构建描述时被跳过；别的系统写进这些骨的值在每个物理 tick 前后逐位不变（整块写回只改物理骨的通道）；带布料 / 软体修改器的网格不进展示代理（28 个里合并 26 个），保持可见且修改器栈不变。
- 修正一处：极速模式的 `presentable_meshes` 以前会把带布料、软体等修改器的网格也拿去 GPU 绘制并在视图中禁用，等于丢掉了它们的模拟效果。现在带 CLOTH / SOFT_BODY / FLUID / DYNAMIC_PAINT / PARTICLE_SYSTEM / MESH_CACHE / MESH_SEQUENCE_CACHE / NODES 的网格留给 Blender 自己绘制。
- 新增真实资产回归 `tests/mmd_07_coexistence_regression.py` 覆盖以上各项。
- 仍然存在的边界（未改，记录在设计文档）：重置与停止恢复的是整副骨架的启动姿态，会把别的系统当时的骨值和用户在预览期间摆的姿态一起还原；暂停状态下跳帧会被判为时间线跳转而触发这种重置。改成只恢复物理骨并按当前姿态重新摆放刚体，会改变现有重置语义和一批 IK / 清空姿态用例的期望，留到单独一轮做。
- 验证：4.4.3 / 5.2.1 上 `mmd_07_coexistence_regression`、`mmd_07_fast_transport_regression` 共 4/4；默认自包含矩阵 62/62 与离线 29/29 为本条之前同日的结果，本条只改了 `fast_presenter.py` 的网格筛选。未打包、未 push。

## 2026-12-03 - v1.0.4-dev MMD 目标解算器逐步对照：历史通过可复现，现用构建不是 bit 级

- 目的：核实「两个解算 DLL 已 bit 级还原」的说法。归档的 MMD 9.32 x64 原始轨迹（`_archive/headless-validation-runs/mmd-raw-core-parity-20260818/`）里其实录了 20 个正步长调用，旧测试 `mmd_raw_core_parity.py` 只比第一个就 `break`。
- 新增手动测试 `tests/mmd_raw_multistep_parity.py`：逐个重放全部调用，每步喂入轨迹里的骨骼跟随刚体矩阵并比较 339 个刚体的 12 个变换浮点，输出首个偏离的刚体、分量与两边的十六进制值，写 JSON 报告。可用 `SPX_MMD_ORACLE_DLL` 换被测 DLL、`SPX_MMD_ORACLE_HOOK` 挂采集钩子。
- 原生源码新增 `mmd_solver_step_raw`（`native/mmd_physics_solver_mmd/src/lib.rs`）：单次 `stepSimulation(dt, maxSubSteps, 1/60)`，不改动骨骼跟随刚体，即 MMD 本体的调用方式。`ffi.py` 以可选方式绑定，旧 DLL 没有该导出时 `Solver.step_raw` 报错。**DLL 未重建**，发布的 `mmd_physics_solver_mmd_abi6.dll`（`E84D2660…`）保持不变，所以此入口目前只存在于源码。
- 实测（4.4.3）：提交 `249193a` 里的 `12EA03E1…`（VC10 SP1 构建）挂钩子时第 1 步 339 / 339 逐位相同，不挂钩子 165 / 339；当前源码用现用 MSVC 14.4x 构建、挂钩子时起始状态 310 / 339、第 1 步后 46 / 339；发布的 abi6 因 `step()` 每子步覆盖骨骼跟随刚体，无法用原始轨迹判定。第 2 步起所有被测 DLL 都只有 44 / 339，原因在轨迹本身：MMD 在多数相邻调用之间把全部 295 个动态刚体改写并把速度清零，这份轨迹不是连续模拟。
- 重建被卡住：`build.ps1` 依赖的 VC10 SP1 与 Windows SDK 7.1 便携目录放在 `%TEMP%`，文件已被系统清理，只剩空目录；已安装的 VC10 是 RTM 且没有配套的 SDK 头文件。重新取得需要下载，未获用户同意前不做。
- 完整结论与下一步所需条件写入 `docs/physics-parity-audit-20261203.md` 第 5 节，设计文档第 6 节同步了 S1 进展。
- 行为边界：未改任何运行时行为与二进制；`ffi.py` 只多一个可选绑定。验证：4.4.3 / 5.2.1 默认自包含矩阵 62/62，离线 pytest 29/29。实验用的 DLL 与旧包快照只放在会话临时目录，已清理。未打包、未 push。

## 2026-12-03 - v1.0.4-dev 极速模式自带播放：动作姿态缓存、后台线程解算、顶点去重

- 用户问「极速模式动起来为什么只有十多帧、能不能优化」。实测拆分：手动改一根骨骼时，纯 Blender、不开任何物理就只有庄方宜 7.9 帧、心月狐 10.5 帧（重修改器关掉）；极速模式下同样的操作 13–16 帧，其中庄方宜约 48 ms 是 Blender 重绘大纲、属性等其它编辑器（改用不发通知的写法后 79.5 → 31.8 ms），心月狐约 36 ms 是 Blender 对骨架求值。Blender 自己播放动作：庄方宜 12.8 帧、心月狐 9.3 帧。结论是瓶颈在 Blender 对用户骨架的求值与界面重绘，与显示方式无关。
- 新增 `physics_preview/fast_transport.py`：极速模式自己的播放器。每一帧的求值后姿态只经 `scene.frame_set` 读取一次并缓存，之后由插件按墙钟推进、整数帧之间逐骨插值（`pose_math.interpolate_poses`），不推进 Blender 时间线。播放从起始帧开始时以该帧姿态重建启动快照（`PreviewSession.rebase_start_snapshot`）并重置物理；暂停或播完时把 Blender 时间线放到当前显示的帧，并让时间驱动接受该位置（`PreviewTimeDriver.resync_scene`），不被当成跳帧；播放期间时间驱动走 `sample_external`。改动关键帧（depsgraph 报告 Action 更新）清空缓存；帧范围或 fps 变化也清空。
- 面板在极速模式运行时多出一组按钮：播放动作 / 暂停、回到起点、预缓存动作、清空缓存，以及「帧 n / 起–止  已缓存 x / y」。「播放动作」在缓存不齐时先走预缓存再播放；预缓存是模态操作，期间暂停物理 tick，Esc 或右键取消，结束后回到原帧。
- 极速模式交互 tick 改为异步解算（`_tick_fast_async`）：本帧先取上一帧在后台线程算完的结果并显示，再提交目标、把下一步交给线程池，与 Blender 的重绘并行。显示的姿态与物理始终来自同一步。重置、关闭、切到同步或多会话路径前先 `drain`。后台模式与烘焙仍是同步路径。
- 交互与播放时只给 0 型刚体换算跟随目标（`kinematic_only`）；动态刚体的目标在原生侧只用于主机不读回的 2 型位置输出与快照记录。后台慢路径与烘焙仍提交全部目标。
- 极速绘制器把面角按（顶点、UV、法线）去重：心月狐 119.5 万 → 26.7 万个 GPU 顶点。
- 真实窗口实测，播放 120 帧动作并带物理：极速模式自带播放、缓存齐全时庄方宜与心月狐（工程原样，三个法向修改器都在）均为 15.6 ms / 64 帧，主线程每帧约 2.4 ms；极速模式配 Blender 时间线是 31.2 / 14.4 帧；Blender 显示配时间线是 13.4 / 6.7 帧。预缓存每帧庄方宜约 17 ms、心月狐约 62 ms。
- 行为边界：Blender 显示的路径只多了「交互时只换算 0 型目标」这一项，物理结果不变；极速播放期间用户骨架上的骨骼叠加层不随动作更新；播完停在末帧，不循环；手动拖骨骼的帧率仍由 Blender 决定。
- 验证：新增真实资产回归 `tests/mmd_07_fast_transport_regression.py`（极速模式不写骨架、每帧只求值一次、第二遍全程走缓存、暂停不触发重置、改关键帧清缓存、预缓存）。Blender 4.4.3 / 5.2.1：默认自包含矩阵 62/62；真实资产 18 项共 36/36；离线 pytest 29/29。绘制与帧率只在 4.4.3 的真实窗口验证；5.2 的窗口绘制、4.5 均未测。测量中临时 Blender 崩溃过一次，堆栈在 Blender 的启动画面弹窗处理里，由测量脚本在启动画面未关时切换全屏区域触发，不在插件代码内。
- 版本保持 v1.0.4-dev，未打包、未 push。真实工程只读使用，SHA256 前后一致。原有未提交的 ABI5 DLL 修改保持原样。

## 2026-12-03 - v1.0.4-dev 物理运行时 V3 第一批：整块回写、去掉交互强制求值、极速模式与面板重排

- 起因是心月狐工程（1051 根骨、720 刚体、23.6 万顶点）开「整个模型」预览只有约 1 帧。实测解算一步只要 2.4–2.8 ms，慢在每次姿态变化后的场景求值：三个 `后处理_乳首接缝法向` 数据传递修改器（素体网格加两个用小眼睛隐藏的 Mod 部件）每次约 0.8 s。去掉它们后，带材质由 Blender 变形并绘制的上限仍只有心月狐约 16 帧、庄方宜约 19 帧，这是 Blender 自身成本。设计、实测与对齐证据审计见 `docs/physics-runtime-v3-design.md` 与 `docs/physics-parity-audit-20261203.md`。
- 新增 `physics_preview/pose_math.py`：整块读取骨骼矩阵、按层级批量解算物理结果、把物理骨的 location / rotation_quaternion / scale 用三次 `foreach_set` 写回，非物理骨的通道原值写回不变；非默认继承或非四元数模式的骨走逐骨通用路径。`_apply_mmd_tools_step` 改用它，`_resolve_hierarchical_bone_targets` 保留作对照基准。
- `pose_pipeline.py` 改为整块比对输入：交互模式下输入变化后不再强制整场景求值，改为等 Blender 自己求值完成（`external_input_evaluated`）再读取，期间沿用上一次输入；物理骨及其子级由原始输入按 FK 重建。后台、多会话与烘焙保持原有的同步求值路径。骨骼跟随目标只对矩阵真正变化的骨重新经 DLL 换算。自动重置检测改为比对物理骨的原始行，阈值与判据不变。
- 新增显示方式设置 `preview_display_mode`：默认 `Blender 显示` 行为不变；`极速模式` 由 `physics_preview/fast_presenter.py` 在 GPU 上蒙皮并按 MMD 材质值绘制（面角法线、UV、每顶点最多 8 根骨，按 PMX 材质顺序混合），每帧只上传骨骼矩阵纹理，不写骨架。预览期间源网格与「看不见但依赖模型骨架」的网格设为在视图中禁用，停止时恢复原值。极速模式不显示 Blender 材质、刚体调试对象和其它物理体系的效果；拖动骨骼或播放动作时仍受 Blender 骨架求值与界面重绘限制。Toon / Sphere / 边缘线 / SDEF 未做。
- 烘焙会话显式固定 `fast_display=False`，不受显示方式设置影响；烘焙本来就在临时复制体上独立建会话、按帧固定步长解算，不依赖预览。
- 物理面板重排：标题行带状态；范围、模型列表、显示方式、启动 / 停止 / 重置、正在预览的模型依次排列；解算设置、刚体工具、说明收进 `layout.panel` 折叠分区。新增文案已进 `i18n/catalog.py`。
- 行为边界：Blender 显示下的物理结果语义不变（同一 DLL、同一目标换算、同一层级解算公式）；启动快照、重置、停止恢复、IK 兼容、展示代理、多模型并行均未改。交互模式下 0 型刚体目标可能落后用户编辑一个显示帧。
- 真实窗口实测（新旧代码同机对照）：心月狐关掉重修改器，Blender 显示静止 122 → 111 ms、持续改姿态 174 → 112 ms、开刚体显示 137 → 111 ms；庄方宜持续改姿态 87 → 66 ms。主机侧回写 17.8 → 1.9 ms，输入变化时的准备 53 → 5.7 ms。极速模式静止姿态：心月狐工程原样 16.2 ms（61.9 帧），庄方宜 15.5 ms（64.6 帧）；持续改姿态时 60–78 ms。
- 验证：新增 `tests/pose_math_regression.py`（对照 Blender 求值与旧解算器，含非默认继承、欧拉骨、极速全骨架解算），并入默认清单。Blender 4.4.3 / 5.2.1 默认自包含矩阵 31 项共 62/62；真实资产 17 项（04 / 06 / 36 / New Folder 00 / Test 07 上的预览管线、延迟、IK 隔离与交接、清空姿态、分材质代理）两版本共 34/34，改动前源码同清单 4.4.3 为 17/17；离线 pytest 29/29。`headless_smoke` 的假界面对象补了 `panel`。极速模式的绘制只在 4.4.3 的真实窗口里验证过（含截图），5.2 的窗口绘制未测；本机没有 Blender 4.5 可执行文件，4.5 未测。
- 未做（见设计文档第 5、6 节）：固定工具链重建与多帧对照、原生批处理接口、只恢复物理骨的快照、与其它物理体系的共存用例、IK 并入、烘焙改同一管线、GPU 调试叠加、性能诊断页、MMD 姿态来源。
- 版本保持 v1.0.4-dev，源码 Junction 直接生效，未打包、未 push。全部真实工程只读使用，SHA256 前后一致。原有未提交的 ABI5 DLL 修改保持原样。

## 2026-11-30 - v1.0.4-dev 整个模型物理预览停止后根集合拆分网格消失修复

- 稳定版 v1.0.3 后首个本地改动，重新进入开发模式：`tools/dev_link.ps1` 把真实 Blender 4.4 的 `addons\mmd_station` 换回源码 Junction（原独立正式安装被脚本移到同目录 `mmd_station.pre-dev-link-20261130-124102`，未删除），`bl_info` 升为 `(1, 0, 4)`，`_version.py` 设 `PRERELEASE = "dev"`，`RELEASE_NOTES_NEXT.md` 重置为 `## Unreleased`。
- 用户在 Endfield 庄方宜工程（无界面导入，模型直接放在场景根集合）中用“整个模型”物理预览，点停止后 76 个按材质拆分的 Mesh 全部消失。根因在 `physics_preview/presentation_proxy.py`：构建代理时按名字记录源 Mesh 的 `users_collection`，再移入不链接场景的 `_Sources` 暂存集合；停止时用 `bpy.data.collections.get(name)` 链回，而场景根集合 `Scene Collection` 不在 `bpy.data.collections` 中，源 Mesh 从暂存集合解链后不属于任何集合。命名集合中的模型不受影响，所以此前未暴露。
- 修复：记录时区分场景根集合，按所属 Scene 记为 `("SCENE", scene.name)`，普通集合记为 `("COLLECTION", name)`；停止时分别链回 `scene.collection` 或同名集合（`SourceMeshState.collection_names` 改名为 `collections`）。实测 4.4.3 / 5.2.1 刚链接后 `name in view_layer.objects` 仍为 False，所以先完成全部重链并删除暂存集合，执行一次 `view_layer.update()`，再恢复小眼睛、小相机和 modifier 开关。`physics_preview/README.md` 原写“源 Mesh 保留在原 Collection”与代码不符，改为如实描述暂存集合与恢复过程。合并条件、代理构建、ShapeKey 同步、IK/物理求解均未改动。
- 新增自包含回归 `tests/presentation_proxy_collection_restore_regression.py` 并加入 `run_blender_matrix.py` 默认清单：mmd_tools 新建模型，多材质 Mesh 按材质拆成 4 个分片，分别放在当前场景根集合、根集合 + 另一场景根集合、仅命名集合、根集合 + 命名集合；构建、关闭代理后（及再刷新视图层后）逐对象断言集合归属、可见性、隐藏标志、modifier 开关与原状态一致，暂存集合与临时 Mesh 均已删除。修复前源码（HEAD 归档）在 4.4.3 / 5.2.1 上均于 “after close” 失败（根集合分片集合为空），修复后均通过。
- 真实工程只读验证（不保存，SHA256 前后一致）：`庄方宜 (2)\Blender\..._02_手套.blend`（76 个 Mesh 全在根集合）与 `..._03_刚体组与集合.blend`（76 个 Mesh 在 `素体`）分别执行直接构建/关闭代理和 `runtime.start_preview` MODEL / `stop_preview`，4.4.3 与 5.2.1 均为停止后 76/76 链接、76/76 可见、状态差异 0、无残留集合；修复前源码在 02 工程上复现停止后 0/76 链接。
- 回归：4.4.3 / 5.2.1 默认自包含矩阵 30 项共 60/60；真实资产 `New Folder/00.blend` 的分材质边缘预览与分材质物理、`達妮婭/36.blend` 展示代理共 6/6（`--jobs 1`）；离线 pytest 29/29；经真实 4.4 Junction 启用、版本 `(1, 0, 4)` dev、卸载烟测通过。本机没有 Blender 4.5 可执行文件，4.5 LTS 未测；改动只用到集合链接、`bpy.data.scenes`、`scene.collection` 与 `view_layer.update()`，这些 API 在 4.4 与 5.2 行为一致。
- 版本 v1.0.4-dev，开发期不打 ZIP、不 push/tag。用户已打开的 Blender 4.4 仍运行旧代码，需重启或 Reload Scripts 才生效。原有未提交的 ABI5 DLL 修改保持原样，不纳入本次提交。日志超过 100 条，删去最旧两条（2026-08-28 Morph 详情智能材质添加与完整排序、Material Morph 详情批量显隐预设）。

## 2026-09-19 - 项目规则拆分与 CLAUDE.md 退役

- 工作区根 `AGENTS.md` 不再维护 Claude / Codex 双份同步副本，本项目原有的 `AGENTS.md` / `CLAUDE.md` 逐条对齐规则作废；此后 MMD Station 只维护一份项目规则。
- 删除仓库内 `CLAUDE.md`（与 `AGENTS.md` 逐字相同的冗余副本）。已确认 `.githooks/pre-push`、`tools/`、`pack.ps1` 及其它脚本均未引用该文件，删除不影响安全扫描、打包或测试链路。
- `AGENTS.md` 顶部补充项目根与工作区通用规则入口：项目边界、临时文件清理、代码注释语言、测试与验证策略、DEV_LOG 约定、文件整理、Blender MCP 等通用规则统一由上层 `D:\MOD\BlenderAddonProjects\AGENTS.md` 承载，本文件只保留项目专属规则（本地化、兼容性、凭据保护、发布后开发流程），冲突时以本文件为准。
- 本轮只改文档与项目规则，未触碰 `mmd_station/` 源码、本地化目录、打包脚本、物理/IK/Morph 逻辑与版本号；稳定版 v1.0.3 不因文档改动重新进入 dev，`_version.py` 与 `bl_info["version"]` 保持原样。
- 未运行 Blender 回归：改动不涉及 Blender API、注册、导出 hook 或用户可见文案，按风险相称原则不需要。本地提交只含 `AGENTS.md` / `CLAUDE.md` / `DEV_LOG.md`；工作树中原有的 `mmd_physics_solver_mmd_abi5.dll` 修改未提交。未 push / tag / 打包 / 发布。

## 2026-09-12 - v1.0.3 正式版

- 用户本轮明确授权 push 和发布；将 `_version.py` 的 PRERELEASE 设为 None，保留 `(1, 0, 3)` 版本，不在发布后自动返回 dev。合并 PR #1、本地 Morph/材质功能和 IK 清除修复均随本版本交付；原有未提交 ABI5 DLL 保持原样，正式包只取已提交的 Git 内容。
- 沿用 11b35b0 的全量验证结论：321 个 Blender 配置和 29 项离线测试通过；发布轮没有再修改功能代码。正式 ZIP 另外在 Blender 4.4.3 / 4.5.13 LTS / 5.2.1 LTS 各执行 headless、兼容 API、更新器、物理烘焙及真实 IK undo 五项，共 15/15；逐模块断言实际加载提取后的正式包而非仓库源码。离线测试本轮重新执行 29/29 通过。
- `pack.ps1` 对提交和 ZIP 均执行安全扫描；66 个文件的集合及内容与 Git 一致，二进制逐字节验证，文本只允许 Git 换行转换。最终包从精确 v1.0.3 tag 生成；稳定 ZIP 作为 GitHub Release asset，不包含测试、临时产物或本机配置。
- 真实 Blender 4.4 的开发 Junction 已移除，安装独立正式 ZIP；启用、版本、Scene/Object 属性、IK 导出 hook 及卸载烟测通过，全部安装文件与 ZIP 逐字节一致。未修改/保存用户偏好、未关闭用户窗口，保存工程后重启 Blender 生效。用户环境已有的 RetopoPlanes / SeparateMaterial / SymmetricTranslation unregister 异常仍独立存在，不归因于本插件。
- 发布目标为 AliciaSource/MMD-Station 的 main 和 v1.0.3，规范本地提交后经安全 pre-push hook 推送，GitHub Release 为非 draft、非 prerelease，英文说明与 ZIP 同版本。发布和验证临时产物限定在 `_temporary_cleanup/release-1.0.3-20260912/`，不纳入 Git 或安装包；正式 ZIP 保留在 dist/。

## 2026-09-12 - v1.0.3-dev IK 清除与撤销状态修复及多版本设计规则

- `evaluator.py` 修复无持久 PMX 的当前模型 live session 在 undo/redo 时被无条件关闭重建：记录不保留 RNA 指针的骨架/IK/Morph 定义签名及 authoring session ID，普通姿态撤销/F9 保持同一 session 和 solver，骨骼 rest/层级、IK 限制、附加变换、Morph 定义或会话身份变化仍重建。没有放宽原 F9 `<1e-6` / 链位置 `<1e-5` 门槛。
- 原 clear-user 用例的旧 import folder 已不存在；明确采用已有当前模型回退后，又复现了约 0.065973386 的输入旋转误差。`physics_preview/runtime.py` 仅在 live IK 启用且全骨骼清除触发自动重置时保留本模型已清除输入，不让旧的已求解启动姿态反灌 IK；仍恢复刚体/关节快照，未启用 live IK、显式手动重置和其它模型恢复规则不变；完整 smoke 已捕获并排除初版对非 IK 重置的影响。
- 原 `Basis.001` 失败重新归类为拆分输入与测试基线不一致：未启用 MMD Station 时，4.5.13 原生材质拆分已在新 Mesh 添加额外 key。没有更改代理合并生产代码或删除用户 ShapeKey；改测实际拆分输入的完整名称并集，并新增原始顶点 ID、162 个原 ShapeKey 全顶点坐标 SHA256、一切拆分源停止预览前后坐标一致性断言。性能门槛保持不变。
- 新增不依赖私有资产的 `mmd_ik_memory_undo_regression.py`：实际 `ed.undo` RNA 重建、清除/非零姿态撤销、定义变更重建、禁用会话、自动/显式快照恢复及 PMX 显式/唯一/歧义/缺失来源；F9 和重复清除增加同一会话身份断言，clear-user 增加 PMX 后端组合。同步 `AGENTS.md` / `CLAUDE.md`，涉及 Blender API 的功能设计或调整须主动检查并回归 4.4.x / 4.5 LTS / 5.2.x，未测版本须明示。
- 全量运行发现旧 authoring 测试在真实 undo/redo 后手动执行了错误的 load/rebuild timer，未跑实际调度的 undo-resume timer，导致 4.5 失效 RNA 映射。用例修正恢复入口并增加双向 undo/redo 的 session/solver 身份断言，三版本保存/重开通过。
- 本轮完整矩阵及定向复跑最终 321/321 个 Blender 配置通过：三版本主依赖各通用 29 + 原生烘焙 9 + 真实资产 31；MMD Tools 4.5.14 各通用 29 + 原生烘焙 9。离线 pytest 29/29，总计 350/350；不重复计诊断及复跑。F9/重复清除/clear-user 的原输入及姿态误差均为 0。两个性能波动用例预先固定三次独立串行复跑共 6/6，原门槛不改，原失败和最终数值均在验证报告中保留。三版本真实 undo 与 Morph 行选择保持会话、源码 AST、暂存树安全扫描通过。真实 4.4 Junction 启用/属性/导出 hook/卸载通过；用户配置的三项第三方 unregister 异常另行记录，不作为 MMD Station 功能通过证据。
- 继续 v1.0.3-dev，真实 Blender 4.4 使用已有源码 Junction；未保存输入工程或用户偏好，未改上游 mmd_tools、DLL、PMX 协议或所有权隔离。既存 ABI5 DLL 原样排除提交。本地提交后不 push/tag/打包/发布；临时产物仅在本项目 `_temporary_cleanup/ik-proxy-fixes-20260912/` 内；删除命令在进程执行前被策略拒绝，文件仍保留供用户手动清理，上轮 `pr1-compat-20260912/` 也仍保留。

## 2026-09-12 - v1.0.3-dev 本地合并 Blender 5.x PR 与三版本全量自动化验证

- 原日志已有版本条目超出工作区上限；本轮按规则保留最新 100 条，较旧的 55 条仍可从合并第一父提交或备份引用查回，不影响任何源码提交。
- 本地非快进合并 PR #1（e8c387c），保留本机 28bc2bb / f833b46 / 2d34f4b 三个领先提交；合并前引用 refs/backup/pr1-pre-merge-20260912 保留原状态。DEV_LOG、英文简报、i18n 冲突同时保留两侧有效内容；未 push、未 tag、未发布或打包。
- 新增 blender_compat.py 并将 Morph、VMD、IK、物理烘焙/缓存与骨骼选择接入兼容层。合并审阅额外修复 PR 首 channelbag 跨 owner 误取：ID/AnimData/NLA 精确 slot、复制和恢复保留 slot 标识、歧义拒绝、OBJECT/KEY 隔离、4.4 无 group_name 参数及旧 API 的 UNSPECIFIED slot。Morph 迁移按 action+slot 去重，烘焙修复只改所属槽位。
- Blender 5.x UV 选择准备 vert/edge/face 三个共享属性并经独立 BMesh 读回验证；显示帧隐藏状态使用 PoseBone.hide。本机新骨骼转换中新建 ShapeKey 显式为 0、已有值不改；缩放 sidecar hooks 保留 wrapper 元数据、依赖预探测与重复注册保护。不改上游 mmd_tools、DLL 或 PMX 协议。
- 新增永久兼容回归、旧模块故障探测、隔离 Blender bootstrap、三版本 runner 与 native bake manifest。修正测试中跨 Edit Mode/collection 删除的失效 RNA 引用、材质实际连接 shader、已过时的骨骼整子树排序/物理反灌 IK 期望；现有完整行为断言、数值门槛和下述失败用例未放宽。
- Blender 4.4.3 / 4.5.13 LTS / 5.2.1 LTS 实跑：MMD Tools 4.5.13、4.5.14 各自通用 28 项+原生烘焙 9 组，共 222/222；主依赖 4.5.13 的真实资产/运行时每版本 28 组，共 74/84。PMX/VMD 实际往返、MMD/PMX 两后端、authoring 保存重开、13 帧 PMX parity 通过；单进程性能门槛保持原值。离线 pytest 29/29（含 i18n 5 项），源码 AST、安全扫描和 diff 检查通过。
- 不记作全绿：三版本的 F9 第二轮清除误差 0.05000000074505806、重复清除误差 0.029427503803922683、clear-user-transforms 前置路径断言共 9 个失败；Blender 4.5.13 的材质拆分代理额外 Basis.001 再计 1 个失败。前三项用合并前源码在 4.4.3 复现，最后一项用合并前源码在 4.5.13 复现；没有为合并通过而修改这些生产行为或断言。
- 完整版本矩阵、失败对照、测试清单与复跑入口见 docs/blender-compatibility-validation.md。未执行 GUI INVOKE 后台锁时序、MMD 外部 oracle 或 5.0/5.1 实机测试；headless 不代替这些边界。
- 继续 1.0.3-dev；真实 Blender 4.4 addons Junction 经实际路径重新启用、属性/导出 hook 烟测通过，不改用户偏好或关闭用户窗口。原工程不保存；本轮临时下载/测试工程/导出/日志全部集中在 _temporary_cleanup/pr1-compat-20260912/，删除调用被执行策略拒绝，保留待手动清理，不纳入 Git 或发布。原有未提交 ABI5 DLL 的 SHA256 保持不变并排除本轮提交。

## 2026-09-09 - v1.0.3-dev 骨骼转顶点表情隔离

- 修复 Bone Morph 转 Vertex Morph 依赖当前场景求值导致的串入，以及调用 mmd_tools 嵌套 BIND/UNBIND 时活动对象丢失触发 AssertionError。合成 Blender 4.4 回归先失败：期望 `(0, 2, 2)`，旧路径为 `(0, 1, 9)`，复现姿势/驱动污染和缩放遗漏；原用户截图的上下文条件未直接复现，改为完全不调用这条嵌套 operator 链。
- 新增 `mmd_bone_conversion.py`：临时复制骨架与网格，清除副本动画、驱动、约束、ShapeKey 混合和非目标骨架修改器，重置骨骼局部姿势，仅施加指定 Morph 的位移/旋转/缩放，以原 Basis 采样；保留骨骼层级和权重。当前手工姿态、其他骨骼/顶点/组合表情及 IK/外部约束不进入结果；不修改原姿势、约束、动画、表情值、模式和活动对象。不新增物理或 IK 烘焙能力。
- `mmd_morph_editor.py` 单个/批量转换共用隔离路径，保留受影响骨骼及子孙权重过滤，排除已移出模型所在 Scene 的孤立网格；继续创建/更新 Vertex Morph、沿用源名加 B 和显示框行为，保留英文名及分类。删除本轮替代后无调用的旧顶点裁剪 helper，不修改 mmd_tools 上游。
- 所有网格先完成采样才写 ShapeKey；副本在 finally 清理，ShapeKey 写入异常恢复已更新坐标/relative_key 并撤销新增 ShapeKey。原工程未打开、未保存；不存在本轮临时 blend/导出文件。
- 新增永久 `tests/bone_conversion_isolation_blender.py`，覆盖非零其他 ShapeKey、Pose/driver/constraint、宿主骨骼/顶点/组合 Morph 同时开启（实际顶点值 1.5）、目标旋转+缩放+位移、无权重顶点、重复转换、Pose 模式、无活动对象、异常清理与写回回滚；Blender 4.4.3 通过。既有 Morph 编辑器及骨骼缩放回归通过，本地化 5 项通过。未做用户工程 GUI 点击验收；真实 Blender 用户环境的既有无关 addon 退出异常不计为本功能验收。
- 继续 v1.0.3-dev，已核实真实 Blender 4.4 addon Junction 指向仓库，重启生效；仅本地提交、不 push/tag/打包，既存 ABI5 DLL 修改保留且排除提交。

## 2026-09-09 - v1.0.3-dev 材质列表孤立对象、强制名称同步与 Morph 引用恢复

- 真实工程不保存复现：刷新前后均为 45 项、103 个材质 datablock，额外项来自仍 parent 到模型骨架但已不属于任何 Scene 的旧 Mesh，并非刷新新建材质。旧材质占据 MMD 原名，现用材质直接改名被 Blender 追加后缀；多个材质 Morph 仍指向旧材质与旧 Mesh，现有运行时只按模型内 pointer/Blender 名匹配而失效。
- `mmd_material_order.py` 与 Morph 的模型材质收集排除不属于模型所在 Scene 的 Mesh；正常隐藏、渲染关闭和其它 View Layer 内仍链接到 Scene 的对象不因可见性被排除。只修正收集边界，不删除孤立 Mesh、旧材质或用户其它资产。
- MMD → Blender 名称同步使用 Blender 4.4 `ID.rename(mode="ALWAYS")`，现用目标材质优先取得完整 MMD 日文名；原占名材质保留并由 Blender 改为可用后缀名。多个同步目标请求同名时只有首项能使用完整名，不能违反 Blender 全局唯一名称约束。同步前先恢复本模型 Morph 引用，不让占名者改名破坏旧引用线索。
- `mmd_morph_editor.py` 优先保持模型内有效材质 pointer；失效引用按 Blender 名或旧材质 MMD 日文名在本模型内唯一匹配。多义匹配不猜测，明确的未解析材质 ID 不降级为“全部材质”。查看器刷新、Morph 编辑器刷新及名称同步修复 pointer、material ID 和相关 Mesh，运行时匹配也支持此规则。材质 Morph 详情新增 MMD 材质名行，可查看/修改目标材质的 MMD 名；原 Blender 材质选择行保留。
- 新增 `tests/material_identity_blender.py` 覆盖孤立对象过滤、连续刷新零材质新增、旧引用恢复、Alpha 1/0 实际输出桥切换、强制占名及保留旧材质、再次改名保持 pointer、MMD 名兜底、歧义不绑定、全部材质哨兵和正常隐藏对象保留。真实工程回归刷新稳定 44 项，所有非空 Morph 材质引用唯一恢复，44 个材质同步后均使用完整 MMD 名；对应显示 Morph 的输出桥 Opacity 从 `[0,0]` 变为 `[1,1]`。原工程未保存。
- 本地化 5 项通过，Blender 4.4.3 新增材质 identity 回归、既有材质顺序及 Morph 编辑器回归通过；i18n 与骨骼缩放回归亦通过。未进行 GUI 点击验收；临时探针删除命令被运行环境拒绝，已集中留在 `_temporary_cleanup/material-diagnosis/`，永久合成回归保留。继续使用真实 Blender 4.4 的 1.0.3-dev Junction；不打包、不 push、不发布，既存 ABI5 DLL 修改原样排除。

## 2026-09-09 - v1.0.3-dev 骨骼 Morph 姿态与缩放附属文件

- 新增宿主模块 `mmd_bone_morph_scale.py` 与独立 JSON 协议模块 `morph_sidecar.py`；不改 mmd_tools 源码、PMX 骨骼二进制布局或模型注释，不修改任何 DLL。保留工作树原有未提交 ABI5 DLL，绝不纳入本轮提交。
- 骨骼 Tab 新增“将当前活动姿势保存”、缩放 XYZ 与“导入骨骼 Morph 缩放”。一键收集非默认局部位移/旋转/缩放，父级优先，同名更新；不抓取操作历史或仅由父级/constraint 产生的求值变化。普通加号捕获活动骨骼全部变换并更新已有同名条目，无活动骨骼仍可加空项；更新、编辑、查看、应用与清除配套支持缩放。RNA 扩展保存于 `.blend`，旧条目默认为 `(1,1,1)`。
- 缩放预览使用独立 TRANSFORM constraint，单 Morph 为 `1 + weight * (scale - 1)`，多 Morph 按乘法组合；复用现有 bind 目标，但不改原 bind bone 的缩放，不写用户 Pose scale/Action。群组有效权重接入原有求值路径，帧回调仅更新已存在约束；结构增删遵守安全 timer 门禁，卸载删除自有约束并恢复 hooks。已有 runtime 下新增/删除骨骼条目会重建绑定，操作后恢复原活动对象、骨骼及 Pose 模式。
- PMX 成功导出后按最终序列化的 Morph/骨骼身份生成 `<文件主名>.Morph.json`，仅保存非单位缩放。完整与 Shadow 快速导出均支持，覆盖写入采用同目录临时文件+原子替换；无扩展时删除已有本协议 JSON，拒绝误删其它格式文件。PMX 写入失败不更新 JSON；JSON 更新失败明确报出 PMX 已保存。
- 导入 PMX 自动查找同名 JSON；手动补导入允许任意名字/路径。按日文名及英文名共同唯一匹配 Morph/骨骼，索引仅留作导出证据，不依赖索引猜测重排后的对象；重复/缺失匹配跳过，非法 JSON 整体拒绝但自动导入不阻断标准模型。未涉及的缩放、位移/旋转和模型说明不改动。骨骼 Tab 展示自动补导入结果。
- 验证：21 项 sidecar/catalog/updater pytest 通过；Blender 4.4.3 新增 `bone_morph_scale_blender.py` 覆盖层级/去重、Euler 保存、加号/更新/编辑/查看/清除、半权重/负权重/负缩放/群组、Pose 通道无污染、完整与实际 fast Shadow 导出、JSON 覆盖/清理、同步改名自动回读、任意名重复补导入/错误匹配/非法格式、标准位移旋转和注释不变、blend 重开持久化及卸载/重注册。既有 Morph regression、headless smoke、i18n smoke、updater smoke 全部通过；未进行 MMD/PMX Editor GUI 实机测试。测试生成文件由 TemporaryDirectory 清理。
- 发布/安装：版本从正式 1.0.2 切换为 1.0.3-dev，真实 Blender 4.4 恢复源码 Junction，保留之前正式安装备份；重启/Reload Scripts 后生效。同步英文简报和双语手册，本轮仅本地提交，不打 ZIP、不 tag、不 push、不发布。

## 2026-09-07 - v1.0.2 正式版发布

- 按用户当前授权向 AliciaSource/MMD-Station 推送并发布正式 v1.0.2；将 PRERELEASE 设为 None，保留 1.0.2 版本及现有双语手册，英文 Release notes 描述按需 DLL、原生后台烘焙隔离、Morph 延迟结构初始化与线程 RNA 隔离，并明确第三方覆盖边界。
- 发布前重新通过 21 项离线回归与 HEAD 安全扫描。实现轮的 16 组预览/顺序网格烘焙及 mmd_tools 原生刚体 GUI 入口已通过；正式 tag 打包后另作安装与烘焙验证。
- 从精确 v1.0.2 tag 打包并上传 Release ZIP；本地真实 Blender 4.4 安装切换为独立正式版目录，不在发布完成后自动开启下一版 dev，不改其它插件或用户工程。既存未提交 ABI5 DLL 改动仍留仓库、不纳入 Release。

## 2026-09-07 - v1.0.2-dev 原生烘焙隔离与 DLL 按需加载

- 取消 register 阶段的双后端 DLL preload/预热；仅在实际启动对应 MMD/PMX 求解时加载该后端，普通插件启用和 mmd_tools 原生刚体烘焙均不加载自带求解 DLL。未改任何 DLL 或 ABI；既存未提交 ABI5 改动保持原样。
- 新增 execution_guard：先检查 Python 主线程，再读取 WindowManager.is_interface_locked。原生后台烘焙锁定期间，物理预览、IK frame/depsgraph 回调、代理同步、Morph 迁移/刷新/UV 预览、模型 ID 初始化等避免访问或写回场景；预览保留 session，恢复时重置时间采样基准而非把烘焙耗时补进模拟。自身 modal bake 在外部锁定期间暂停，骨骼 Action 与网格 Point Cache 仍分开、顺序执行。
- Morph frame handler 只使用已准备的绑定/材质桥，首次结构初始化排到安全 timer；Shadow 缓存遇到不安全回调只作 Python 缓存失效。更新检查回调经队列回到主线程，pre-release 偏好预先采样为 bool；多模型求解线程同样只接收主线程采样的 substeps，不读取 RNA。
- 新增 native_bake_isolation_blender.py：同一 MMD 模型、带 Armature modifier 和完整顶点权重的 Cloth/Soft Body 网格，覆盖 MMD/PMX 两后端、实时预览开启与骨骼烘焙后再烘焙网格两种顺序。8 组 headless 与 8 组真实 GUI INVOKE_DEFAULT 后台烘焙通过；GUI 每组 preview 均观察到 2-4 次 locked timer，锁定时零 preview tick，之后恢复；断言 cache.is_baked、Action 曲线不变、Modifier 不变、停止预览不清除网格缓存。另用 mmd_tools.ptcache_rigid_body_bake 真实 GUI 入口验证原生刚体缓存通过且 DLL 加载列表为空。
- 21 项离线回归通过；真实 Blender 4.4.3 的 headless_smoke、mmd_morph_editor_regression、physics_bake_regression、updater_blender_smoke、i18n_blender_smoke 均通过。测试最初的 factory-startup Morph 用例依赖中文 locale，随后在真实用户偏好进程重跑通过，未保存偏好或关闭用户窗口。临时 JSON/场景与本轮 sidecar 已清理。
- 真实 Blender 4.4 安装改为 v1.0.2-dev Junction，原 v1.0.1 独立安装已由 dev_link 备份。源码测试不等于覆盖所有第三方自定义烘焙或原反馈工程；未自动发布、未 tag、未 push、未打新 ZIP。用户保存工程并重启 Blender 后加载本次修复。

## 2026-09-07 - v1.0.1 真实 Blender 正式版安装

- 用户要求本地 Blender 使用正式版而非 dev：移除真实 Blender 4.4 addons/mmd_station 的 Junction，仅删除链接本身，随后安装已发布的 mmd_station-1.0.1.zip；仓库源码与既存 ABI5 改动保持不变。
- ZIP SHA256 与已发布 asset digest 一致，安装文件逐字节匹配 ZIP；真实用户环境 headless 验证加载路径为独立 addons 安装目录、v1.0.1/PRERELEASE=None、插件已启用、面板注册及 MMD/PMX ABI6 加载成功，输出 MMD_STATION_STABLE_INSTALL_OK。
- 未关闭用户正在运行的 Blender、未修改其它插件或保存偏好；当前 GUI 进程须保存工程后重启才能加载正式版。仓库仍保留 v1.0.2-dev，但已不桥接到 Blender；未 push、未重发 Release。

## 2026-09-07 - v1.0.2-dev 发布完成并重启开发桥接

- AliciaSource 已发布正式 v1.0.1，main/tag 指向 fab2d7b；Release 非 draft、非 prerelease，安装资产 mmd_station-1.0.1.zip，SHA256 cea7127b45512e4a791ba9e70ebf4d81585f3dd251bc0b3dbf56336343d34ce2，与 GitHub asset digest 一致。
- 精确 tag ZIP 已逐文件核对（文本允许 Git archive 的 CRLF 转换，二进制逐字节一致），并在独立解包路径断言真实加载位置、stable 版本及 ABI6；headless、updater、i18n 三项均通过。测试临时目录已清理；未执行 GUI 手动测试、未修改真实用户偏好。
- 按既有规则自动切换 v1.0.2-dev、重置 Unreleased 简报、恢复真实 Blender 4.4 源码 Junction。开发迭代仅本地 commit，不追加推送；既存 ABI5 DLL 未提交改动保持原样。

## 2026-09-07 - v1.0.1 正式发布准备

- 按用户授权发布到 AliciaSource/MMD-Station；版本设为 1.0.1 stable，保留英文与简体中文手册，更新器 smoke 改为根据版本元数据验证，避免硬编码 dev 版本。
- 发布前 13 项 catalog/updater/security 单测、安全扫描及 Blender 4.4.3 headless、updater、i18n、材质顺序回归通过。真实用户环境已启用插件，手工 register 型测试须先在当前测试进程 disable，未保存或修改用户偏好。未执行 GUI 手工验收。
- 既存未提交 mmd_physics_solver_mmd_abi5.dll 原样保留且不纳入发布；当前运行路径使用已提交 ABI6。从精确 v1.0.1 tag 打包，发布前验证隔离安装与 ZIP 安全扫描。

## 2026-09-03 - V1.0.1-dev 合并网格跨 View Layer 修复与乱序预合并回归

- 复现用户截图中的原始异常：MMD Root 层级仍包含 Mesh、但对象已脱离当前 View Layer 时，`mmd_tools.join_meshes` 会在 `FnContext.select_objects` 内对该对象执行 `select_set(True)`，并抛出“can't be selected because it is not in View Layer”。修复后，若当前模型正在运行物理 presentation proxy，先正常停止该模型预览并恢复被临时移出的源 Mesh；随后把仍不在当前 View Layer 的模型 Mesh 补链到 MMD Root 所在的可见 Collection，再委托原版 Join，不跳过任何模型部件。
- 强化 `tests/mmd_material_order_regression.py`：首个 Mesh 模拟已经手动合并的多材质部件，其实际槽位/面顺序为 `C, A`，其它对象提供 `B, D`，其中 `D` 对象主动从全部 Collection unlink 以稳定复现截图报错；MMD Station 保存顺序设为 `B, A, D, C`。修复前得到相同 View Layer traceback，修复后合并为一个 Mesh，材质槽严格重排成 `B, A, D, C`，四种面材质映射完整，预览临时材质仍被清除。
- Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，完整 `tests/headless_smoke.py` 输出 `MMD_STATION_SMOKE_OK`；`tests/test_i18n_catalog.py` 为 `5 passed`，`compileall` 与 `git diff --check` 通过。开发 Junction 已生效；未制作 ZIP、未 tag、未 push。

## 2026-09-03 - V1.0.1-dev 材质工具四等分布局

- 把同一行的“校对材质 ID 与物体编号”“按材质拆分（保留法向）”“合并”“形态键清理阈值”改为严格四等分；自动同步图标固定紧跟校对按钮，两者合计占第一组 `1/4`，不再夹在拆分与合并之间。
- 更新 `tests/mmd_material_order_regression.py` 的布局树契约，逐层断言 `1/4 → 剩余区域 1/3 → 剩余区域 1/2` 的四等分结构，并确认同步属性位于校对按钮右侧。Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`；`tests/test_i18n_catalog.py` 为 `5 passed`，`compileall` 与 `git diff --check` 通过。开发 Junction 已生效；未制作 ZIP、未 tag、未 push。

## 2026-09-03 - V1.0.1-dev 移植 mmd_tools 合并网格并保持 PMX 材质顺序

- 在材质工具行加入“合并”按钮；该入口只要求 MMD 查看器选择一个 MMD 模型，不增加活动 Mesh、选中数量、材质数量等额外拦截。`sort_shape_keys` 继续暴露为 Operator 重做属性，实际合并仍委托官方 `mmd_tools.join_meshes`，保留其 ShapeKey 排序、Material Morph 关联刷新和无用 Mesh 数据清理。
- 材质顺序在合并发生前处理：先调用官方 `clear_temp_materials` / `clear_uv_morph_view` 清除材质与 UV Morph 预览临时数据，再把官方将选作合并目标的首个 Mesh 材质槽预置为 MMD Station 保存的 PMX 顺序，同时同步原面片材质索引；随后让原版 Join 完成唯一一次网格合并。合并后不再重排材质槽，避免二次改写 `polygon.material_index`。
- `tests/mmd_material_order_regression.py` 新增真实 Operator 回归，构造与 Mesh 名称顺序不同的 `B, A, C` PMX 材质顺序和 `_temp_material_morphs` 预览材质，断言合并后只剩一个 Mesh、材质槽为 `B, A, C`、三种面材质映射完整且临时材质已由 mmd_tools 清除；同时覆盖新按钮布局。Blender 4.4.3 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，完整 `tests/headless_smoke.py` 输出 `MMD_STATION_SMOKE_OK`；`tests/test_i18n_catalog.py` 为 `5 passed`，`compileall` 与 `git diff --check` 通过。开发 Junction 已生效；未制作 ZIP、未 tag、未 push。

## 2026-09-03 - V1.0.1-dev 按材质拆分解除 MMD Root 与多实用材质限制

- 修正对 `mmd_tools` 原版功能的过度限制：“按材质拆分（保留法向）”现在只要求活动对象是 Mesh，不再要求 MMD 查看器已选择模型、活动 Mesh 属于该模型，也不再预判至少有两个被面实际使用的材质。普通 Mesh 直接进入 `mmd_tools` 同款拆分路径；若来自 P 分离且仅一种材质被面引用、材质槽仍残留多项，该路径会继续清除未使用槽而不是提前取消。
- 只有活动 Mesh 实际属于某个 MMD Root 时，才执行 Morph unbind、临时材质/UV 预览清理、PMX 材质顺序编号、UV Morph 空组清理和 Material Morph 关联刷新；无 MMD Root 时安全跳过这些模型专属后处理，ShapeKey 清理与保留法向拆分仍正常执行。若查看器选择了其它模型，也以活动 Mesh 自身的实际 Root 为准，不再形成无关耦合。
- `tests/mmd_material_order_regression.py` 新增无 MMD Root、一个实际使用材质、三个残余材质槽的真实 Operator 回归：修复前稳定报“活动 Mesh 不属于当前 MMD 模型”，修复后返回 `FINISHED` 且材质槽收敛为唯一被面使用的材质。Blender 4.4.3 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，完整 `tests/headless_smoke.py` 输出 `MMD_STATION_SMOKE_OK`；`tests/test_i18n_catalog.py` 为 `5 passed`，`compileall` 与 `git diff --check` 通过。开发 Junction 已生效；未制作 ZIP、未 tag、未 push。

## 2026-09-03 - V1.0.1-dev Morph ShapeKey 范围按需扩展

- Morph Runtime 建立前保存模型内各 ShapeKey 的现有 `slider_min` / `slider_max`，并在 `mmd_tools` 完成轻量绑定后原值恢复，避免其 `bind()` 将所有匹配 Vertex Morph 的 ShapeKey 统一永久改成 `-10～10`。既有自定义范围同样保留，不强制覆盖成默认值。
- Morph 面板继续使用 `0～1` 软范围，点击数值仍可输入任意有符号值；只有实际计算值越过某个相关 ShapeKey 当前边界时才把该边界精确扩展到输入/展开后的值，且累计保留另一侧历史边界，例如 `0～1 → -2.5～1 → -2.5～3.25`。未涉及的 ShapeKey 不变，不触及 Morph 权重计算、MMD I/O、材质、物理或 IK。
- `tests/mmd_morph_editor_regression.py` 增加 Runtime 初始化后仍保持 `0～1`、负向与正向精确累计扩展的断言，Blender 4.4.3 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`；完整 `tests/headless_smoke.py` 输出 `MMD_STATION_SMOKE_OK`，`compileall` 与 `git diff --check` 通过。开发 Junction 已生效；未制作 ZIP、未 tag、未 push。

## 2026-08-31 - V1.0.1-dev 动作跳帧物理爆炸与穿模修复

- 用真实 `New Folder/00.blend` 导入 `TOMBOY.vmd`，执行“更新刚体 / Joint 到当前姿态”后建立跳帧播放探针。严格逐帧时 MMD DLL 的动态刚体单步位移峰值为 `3.6921`、Joint 两端分离峰值为 `3.2726`；模拟 GUI 每次跳 2 帧后分别放大到 `17.1097` 与 `13.8382`。同条件 PMX DLL 未爆炸但直接传送骨骼追踪刚体，缺少中间碰撞姿态，符合用户观察到的穿模。
- 根因在两个 Rust/Bullet 求解器的运动目标推进，而不是 IK、动作导入、姿态对齐或展示代理。之前一帧只提交骨骼追踪刚体终点，再让 Bullet 一次执行多个 fixed substep；MMD 分支由 motion state 推导出的跨帧角速度会向 Joint 链注入过大冲量，PMX 分支则把完整 transform 直接传送。现在两套 DLL 都缓存上次已应用目标与本次目标，在每个 Bullet 子步前对位置和 quaternion 做插值；Root world delta、snapshot restore 与 MMD 精确目标写入同步维护该缓存。
- Native ABI 升至 v6，运行时改用 `mmd_physics_solver_abi6.dll` / `mmd_physics_solver_mmd_abi6.dll`，避免旧进程误载 ABI v5。新增两套 Rust 回归，要求跳过一帧的一次 `1/30` 推进与两个连续 `1/60` 运动目标得到一致的 Joint 链结果。
- 真实动作回归：MMD DLL 跳 2 帧后的位移/Joint 峰值降至 `3.2321` / `2.5173`；极端跳 5 帧播放至 650 帧时 MMD 为 `6.0014` / `2.5662`，PMX 为 `5.3590` / `2.6575`，均未爆炸。Rust 两分支各 `14 passed`；`MMD_TIME_DRIVER_UNIT_OK`、Python `13 passed`、`MMD_STATION_SMOKE_OK`、`MMD_00_IK_PHYSICS_ISOLATION_OK`、`MMD_PHYSICS_POSE_ALIGNMENT_OK`、`MMD_PHYSICS_BAKE_REGRESSION_OK` 以及 PMX/MMD 双分支 `PHYSICS_ROOT_OFFSET_REGRESSION_OK` 通过。当前机器缺少项目正式构建要求的 VS2013 RTM `cl.exe 18.00.21005.1`，因此本轮 ABI v6 DLL 是供开发 Junction 验证的当前 MSVC release build，未冒充正式兼容构建；发布前必须在具备固定工具链的环境重建。未制作 ZIP、未 tag、未 push。

## 2026-08-31 - V1.0.1-dev ??????? depsgraph ????

- ?????? `New Folder/00.blend` ? `01.blend` ?????????????? 294632 ???452226 polygons?98 ????????????? 162 ? ShapeKey?solver?Pose prepare?????? ShapeKey ???????????????? depsgraph ?????? Mesh ? `11.0 ms`?98 ???????? `17.4 ms`?????????????????? modifier??????? Scene/View Layer??????? depsgraph ? UI Outliner/draw-manager ???
- ???????????? Mesh ?????? Scene ????? Collection????? Collection ??????????????????? modifier ??/????????????? Scene ?????????? datablock ???? ShapeKey??????????????? Collection????????? modifier ?????????? Collection?????????? Mesh ????????
- ?? `00.blend` ??????? 98 ???? MMD physics tick ????? `35.5 ms` ?? `25.985 ms`?????? Mesh ??? `26.546 ms`????????? 30% ??? 20%?RGBA ???? D?IK ???ShapeKey ??????????????????????????? `36.blend` ?? 74/97 ???? Mesh ????????depsgraph ?? `18.836 ms -> 9.764 ms`??? Junction ???????????????? ZIP?? tag?? push?

## 2026-08-31 - V1.0.1-dev mmd_tools ??????????????

- ???? mmd_tools????????`mmd_edge_preview` Solidify ????????? modifier???????????????????????????????????????????????????????????????
- `mmd_edge_preview` ???????????????? Mesh ?????? Join?????????? Mesh ????? mmd_tools ????????????????? polygon material index ???? `mmd_edge.*` ????`mmd_edge_preview` Vertex Group ??? Solidify?`material_offset` ??????????????? Solidify ??? modifier ???????????
- ????? `New Folder/00.blend` ???????????? 5 ??? Join ???????????????/????????94 ?? Mesh?294632 ??????? 1 ??? Mesh?98 ????????? 98 ??????????????? polygon ??????????????? mmd_tools ?????? `mmd_edge_scale` ????????????????? modifier ??/??????????????????????????????????????? Junction ???????????????? ZIP?? tag?? push?

## 2026-08-31 - V1.0.1-dev 分材质预览物理语义与性能回归修复

- 用真实 `New Folder/00.blend` 在内存中执行 Blender 原生“按材质分离”，从 1 个 Mesh 生成 98 个 Mesh 后复现上一版展示代理错误。根因不是 IK：临时第二 Armature 删除了原骨架 constraint/driver，physics 只写临时父骨，RGBA 胸部依赖的 `胸01.L` 等辅助约束链仍停在 canonical 静态姿态；`足D`/`足D++` 混合链也因此可能产生错误层级变形。上一版只测 physics driver 与干净骨架成本，没有验证最终 deform bone/网格语义，结论不充分。
- 删除 physics presentation Armature。IK、constraint/driver 和 physics output 现在始终留在同一原生 Armature，通过 IK closure 与 physics driver ownership 隔离，而不是靠复制骨架隔离。MODEL 优化仅处理 Mesh：全部只有原生 Armature modifier、没有对象动画/约束的兼容分片直接 Join 为一个代理 Mesh，不同 ShapeKey 子集恢复为并集并从对应源对象同步值。源分片仍留在原 Collection，但预览期间同时关闭小眼睛、小相机以及全部 modifier 的视图/渲染开关；停止时逐对象恢复原值。含 `UV_WARP`、额外 modifier、对象动画或约束的 Mesh 不参与不安全合并。
- 真实 `00.blend` 分材质回归保持 294632 顶点、完整 ShapeKey/Vertex Group 与唯一原 Armature modifier；98 个分片只生成 1 个代理 Mesh。MMD physics 下 `胸上2.L` 位移 `0.0112585583`、约束子骨 `胸01.L` 位移 `0.00328183009`，足 D 移动后的展示包围盒比例 `0.996803`，不再静止或炸权重。单 Mesh 与98分片代理的 depsgraph 中位为 `8.194 ms -> 8.064 ms`，完整 tick 仍处于同一性能区间。
- 真实 `36.blend` 把可证明兼容的 74/97 个源 Mesh 合并为 1 个代理 Mesh，其余复杂管线保持原样；read-only depsgraph 中位 `15.543 ms -> 11.071 ms`。该路线不再用简化 rig 换取错误数字，并保留 RGBA、UV Morph、constraint/driver 与对象级行为。开发 Junction 直接生效；真实工程均未保存，未制作 ZIP、未 tag、未 push。

## 2026-08-31 - V1.0.1-dev Morph AI 设置宿主冲突修复

- 修复 Morph AI“设置”按钮点击后报 `MMD_STATION_AddonUpdaterPreferences` 缺少 `morph_ai_api_url` 的问题。根因是 Morph AI 与宿主更新器各自注册了一套相同 `bl_idname = "mmd_station"` 的 `AddonPreferences`，后注册的更新器类成为真实 Preferences 宿主，AI 代码却仍按另一套类读取属性。
- 删除重复的 `SPX_MorphAIAddonPreferences`，把 `morph_ai_api_url`、`morph_ai_api_key`、`morph_ai_model` 合并到唯一的 `MMD_STATION_AddonUpdaterPreferences`；URL、Key 与模型源码默认值均为空，已保存的 Blender 用户首选项仍沿用相同属性标识。`_addon_preferences()` 同时增加属性契约检查，未来宿主异常时返回可读错误而不是 `AttributeError`。
- Add-ons 首选项保留 Morph AI 与更新器两组设置；更新 Blender smoke 覆盖真实生效 Preferences 的三个 AI 属性。行为边界不改变 AI 请求协议或凭据本地保存位置，不触及 Morph 翻译结果、物理、IK、MMD I/O 或更新器下载逻辑。

## 2026-08-31 - V1.0.0 GitHub AI 翻译凭据与私有端点清理

- 审计公开 GitHub 默认分支、全部可达历史、tag、Release 文本与 `mmd_station-1.0.0.zip`：未发现实际 API Key 值，但确认 Morph AI 默认服务 URL 已进入源码历史与 Release ZIP。将该 URL 从全部可达历史移除，`morph_ai_api_url` / `morph_ai_api_key` 源码默认值均保持为空，并重建同版本 Release 资产。
- 新增 `tools/security_scan.py`、仓库自带 pre-push hook 与 `tools/install_git_hooks.ps1`。每次 push 会扫描全部可达 Git blob；`pack.ps1` 会在打包前扫描 Git ref 或工作树，并在打包后再次扫描 ZIP。命中凭据或真实 AI 翻译端点时硬阻断且不保留被拒 ZIP。
- `AGENTS.md` / `CLAUDE.md` 同步加入长期规则；`.gitignore` 增加本地 secret 文件边界。行为边界仅涉及安全审计、发布/推送门禁和 AI URL 空默认值，不改变 Morph AI 请求协议、Morph 编辑、物理、IK、MMD I/O 或更新器行为。

## 2026-08-31 - V1.0.1-dev MMD IK + MMD DLL Root 快移延迟与预览重复求值修复

## 2026-08-31 - V1.0.1-dev IK/物理彻底隔离与真实预览展示代理重构

- 删除 `MmdIkPhysicsAdapter`、`physics_bridge.py`、`physics_preview/integration.py` 及全部 physics feedback/handoff 路径。MMD IK 只读取并写回自身 IK dependency closure；物理预览只从 canonical Armature 读取 authored pose，并按刚体类型驱动 physics output。开关 IK 不再暂停、切换或重建当前 `PreviewSession`、`PreviewWorld`、solver 与 generation，MMD/PMX DLL 也不再知道当前骨骼是否由 IK 兼容接管。
- MODEL 物理预览新增临时 `PhysicsPresentationProxy`：canonical Armature 始终作为动画/IK 输入；预览期间建立无 Action、无 constraint、无 driver 的干净展示 Armature，物理输出只写入该骨架，结束后删除全部临时数据并原样恢复源 Mesh。安全模型会把同骨架 Mesh 合并为单个展示 Mesh；`36.blend` 含 `UV_WARP`、ShapeKey 与对象级管线，盲目 Join 会破坏语义，因此自动保留临时分片，但仍让 97 个 Mesh 共用一副干净展示骨架。第二副骨架只在预览期间存在，不保存到工程。
- 对真实 `36.blend/合并2` 进行当前模型内逐项剖析：97 个可见 Mesh、276292 顶点、127 个 modifier、71 个 ShapeKey Mesh；额外隐藏对象不是主因。临时展示代理保持全部源顶点、材质、Vertex Group、29 个 `UV_WARP`、162 个 ShapeKey 与对象级行为，且源模型不被 Join 或改写。相同 read-only depsgraph 探针中位数由 `20.734 ms` 降至 `10.027 ms`，约降低 52%；这是 headless 直接求值证据，不冒充 GUI FPS 保证。
- 回归覆盖真实 `00.blend` 的 MMD physics + IK 开关原地隔离、MMD/PMX 两个 solver 的 IK 响应、Root Empty 快移 type-0 同 tick 追踪、真实 `07.blend` Root motion，以及真实 `36.blend` 的展示代理形态同步、canonical physics bone 零污染和完整清理恢复。开发期 Junction 直接生效；未制作 ZIP、未 tag、未 push，真实工程均未保存。

## 2026-08-30 - V1.0.1-dev 物理修复爆炸与乱飞骨骼安全姿态修复

- 修复从物理快照直接开始修复烘焙仍会整条刚体链爆炸的问题。真实 `36.blend + TOMBOY.vmd` 证明 `.mspc` 虽保存刚体变换、速度与激活状态，但不包含 Bullet contact manifold、constraint warm-start impulse 等内部求解缓存；复杂衣物链无法仅靠该快照确定性热恢复。修复烘焙现在从所属独立段的原始 `simulation_start + simulation_preroll` 完整静默重放，且禁止一个修复范围跨越两个独立烘焙状态。
- 取消把单根修正骨骼直接回灌 Bullet 刚体的高风险路径。真实模型上仅 `0.02 m` 的单骨修正就可把相邻袖摆骨放大到约 `11.4 m` 偏差；无论硬改 Transform 还是速度牵引都不足以保证高密度 Joint 链稳定。修复层现作为平滑 Action-space 姿态增量应用到确定性重放结果，首尾保持零修正，并将按钮改名为“应用修复并衔接”，不再暗示手工修正已经参与碰撞反馈。
- 物理修复层新增“恢复所选到安全姿态”：在修复范围内选择乱飞的动态物理骨骼后，插件直接取修复起点的最后干净已烘焙姿态作为安全参考；即使后续整段都已卡住或乱飞，也不会把坏掉的结束姿态再次插值回来。用户只需在附近微调再记录，无需从远处手工拖回。该操作只改当前 Pose，不覆盖原 Action，也不改刚体/Joint 对象。
- 验证：`python -m pytest -q tests/test_i18n_catalog.py` 为 `5 passed`；Blender 4.4.3 合成回归输出 `MMD_PHYSICS_BAKE_REGRESSION_OK`，覆盖安全姿态恢复、完整重放、修正记录和首尾衔接；真实 `36.blend + TOMBOY.vmd` 不保存回归中，`1–300` 烘焙后修复 `180–220`、第 `200` 帧添加 `0.02 m` 修正，全部物理骨最大位置差由爆炸时约 `11.4 m` 降到 `0.01999998 m`。开发期 Junction 直接生效；未制作 ZIP、未 tag、未 push，真实工程未保存。

## 2026-08-30 - V1.0.1-dev 正式版后自动开启开发模式与 Junction 桥接

- 建立并写入 `AGENTS.md` / `CLAUDE.md` 同步规则：每次稳定版发布后的首次本地修改，必须自动将版本切到下一 patch 的 `-dev`，重置英文 `RELEASE_NOTES_NEXT.md`，并执行 `tools/dev_link.ps1` 开启真实 Blender 4.4 开发桥接；不得等待用户再次提醒。
- 本轮以 `v1.0.0` 为稳定基线，将 `bl_info["version"]` 改为 `(1, 0, 1)`、`PRERELEASE = "dev"`，面板显示统一为 `v1.0.1-dev`。新增安全的 Junction 管理脚本：创建时保留既有真实安装为时间戳备份，移除时拒绝删除非 Junction 目录。
- `RELEASE_NOTES_NEXT.md` 已恢复为英文 `## Unreleased`，并记录本轮既有 physics-bake 初始化状态修复；开发期不产出 ZIP，不创建 tag，不进行 GitHub Release。
- 行为边界：仅改变开发版本状态、开发安装方式和维护规则；除上一笔独立提交中的 physics-bake 修复外，不改变 MMD I/O、代理、Morph、物理、IK 或更新器功能语义。
- 验证：真实 Blender 4.4 插件路径已确认为指向仓库源码的 Junction，源路径与安装路径 `_version.py` SHA-256 一致；`compileall`、`git diff --check` 通过，本地化/更新器测试为 `11 passed`，Blender 4.4.3 输出 `MMD_STATION_UPDATER_SMOKE_OK` 与 `MMD_PHYSICS_BAKE_REGRESSION_OK`，`AGENTS.md` / `CLAUDE.md` 哈希一致。

## 2026-08-30 - V1.0.0 ??????????????????

- ?????????????????????????????????????????????????????? solver ???? Scene ??????????? `simulation_start`????????????????????????????????????????????? solver?
- ????????? checkpoint ????????????? DLL ?????/Joint ?????? Armature ????????????????????? Physics Bake Action ???? checkpoint ??????????? PoseInput ????? checkpoint ???????????????????????????????
- ????????? `252` ?????? solver ???? `1` ????? UI ???????????? job ??????????? checkpoint ??? Action ????????`python -m compileall -q mmd_station`?`python -m pytest -q tests/test_i18n_catalog.py`?`5 passed`??Blender 4.4.3 `tests/physics_bake_regression.py`?`MMD_PHYSICS_BAKE_REGRESSION_OK`?? `git diff --check` ????????????? ABI??????????

## 2026-08-30 - V1.0.0 首个正式版定版与双语使用手册

- 将 `bl_info["version"]` 正式定为 `(1, 0, 0)`，`PRERELEASE=None`，面板显示 `v1.0.0`。README 改为正式 Release ZIP 安装流程，不再保留“尚无稳定版”或开发安装主路径，并加入中英使用手册入口。
- 新增 `docs/user-manual.en.md` 与 `docs/user-manual.zh-CN.md`：两份手册均提供快速目录、安装与 MMD Tools 强依赖说明、活动项/批量勾选规则、PMX/VMD/VPD I/O、代理创建与恢复、代理物理、MMD 查看器五类页面、Morph 五类编辑、显示枠、原生物理预览、分段烘焙与修复、MMD IK、自动更新、常用完整流程及故障排除。所有相对链接和目录锚点均通过脚本校验。
- `RELEASE_NOTES_NEXT.md` 定稿为英文 `v1.0.0` 首发简报，补充双语手册和 MMD Tools 必需依赖；更新器 Blender 烟测同步断言正式版本显示。
- 验证：`compileall`、`git diff --check` 通过；本地化/更新器 `pytest` 为 `11 passed`；Blender 4.4.3 输出 `MMD_STATION_I18N_BLENDER_SMOKE_OK`、`MMD_STATION_UPDATER_SMOKE_OK`、`MMD_STATION_SMOKE_OK`；working-tree ZIP 为 60 项，包含 i18n catalog 与 ABI5 native DLL 且不含 `__pycache__` / `.pyc` / runtime updater state；隔离解包安装输出 `MMD_STATION_V1_ISOLATED_INSTALL_OK`。
- 发布边界：正式资产必须从 `v1.0.0` tag 重新运行 `pack.ps1` 生成并附加到 AliciaSource GitHub Release，确保自动更新器取得的是 tag 对应 ZIP；不得使用 GitHub 自动 source archive 代替安装包。

## 2026-08-30 - V0.1.8-dev README 依赖说明修正

- 移除 README 顶部 GitHub 灰底引用样式的开发状态提示，不再把内部开发阶段作为项目首页重点展示。
- 将 MMD Tools 从“兼容安装”明确改为 MMD Station 的必需依赖，说明其承担 MMD 数据 API 与 PMX/VMD/VPD 导入导出，并加入 Blender Extensions 官方页面及 `MMD-Blender/blender_mmd_tools` GitHub 源码链接；安装步骤同步要求先安装并启用 MMD Tools。
- 仅修改英文 README 与开发日志，不改插件源码、功能、版本号或发布状态；链接已对照 MMD Tools 官方 GitHub README 当前提供的 Blender Extensions 地址确认。

## 2026-08-30 - V0.1.8-dev 架构级中英双语 UI

- 新增中央 `mmd_station/i18n/` 本地化层：保留现有中文 msgid 与全部兼容标识，通过 Blender 原生 translations 生命周期统一提供英文 catalog。`zh_HANS` / `zh_HANT`（并兼容 `zh_CN` / `zh_TW` 别名）保持当前中文 UI，其它所有 Blender locale 复用同一套英文 UI，不按语言复制功能代码或维护多套非中文界面。
- 静态 RNA 标签、按钮、enum 与 hover description 由 Blender 原生翻译；所有运行期拼接的面板文字统一经过 `iface()`，全部 operator 状态、警告与错误统一经过 `report()`。本轮只改 UI 表达边界，不改 operator id、Scene 属性、custom property、数据模型、导入导出、Morph、物理、IK 或更新器功能语义。
- 新增 `tests/test_i18n_catalog.py` 覆盖门禁：扫描整个 package 的中文字符串，任何未来 UI 新文案若缺少英文 catalog 条目会直接失败；同时禁止动态 UI 绕开 `iface()` 或 operator 直接调用 `self.report()`。新增 Blender 4.4 四 locale 烟测，实测 `zh_HANS` / `zh_HANT` 为中文、`en_US` / `ja_JP` 为英文，并覆盖静态标签、operator context、悬停描述与动态状态消息。
- 新增同步的 `AGENTS.md` / `CLAUDE.md` 项目规则与 README 英文本地化说明，确保以后新增功能默认同时完成双语，不依赖用户再次提醒；`RELEASE_NOTES_NEXT.md` 同步写入英文更新简报。版本保持 `v0.1.8-dev`，不制作正式版、不 tag、不 push。
- 验证：`python -m pytest -q tests/test_i18n_catalog.py tests/test_host_updater.py` 为 `11 passed`；Blender 4.4.3 `tests/i18n_blender_smoke.py` 输出 `MMD_STATION_I18N_BLENDER_SMOKE_OK`；综合 `tests/headless_smoke.py` 输出 `MMD_STATION_SMOKE_OK`；显示枠、物理烘焙、姿态对齐、MMD I/O、材质顺序及用户排序六项 focused regression 均输出各自 `*_OK`。`mmd_morph_editor_regression.py` 在本轮基线 commit `35a1a28` 与当前树均于同一既有 Alpha 断言失败，已用独立 worktree 对照确认不是本地化改造引入；本轮未扩大到修改既有 Morph 行为。

## 2026-08-30 - V0.1.8-dev GitHub 发布准备与宿主级自动更新器

- 新增与 Velo Tools 同路线的宿主级 `updater/`：只读取 `AliciaSource/MMD-Station` 已发布的 GitHub Releases，普通 `main` commit 不会成为更新；稳定版默认接收，pre-release 需用户显式开启。更新过程保留单份 rollback backup，支持进度反馈，并把 `*.dll` 纳入覆盖规则，避免 native solver 停留在旧版。
- MMD Station 顶层面板新增“`MMD 模型制作工具` + GitHub 按钮 + `v0.1.8-dev`”信息区；`bl_info["doc_url"]` 固定指向 Alicia 账号仓库。新增 `_version.py`，当前保持开发标记，不创建 tag 或正式 Release。
- 将根 `README.md` 改为英文，新增英文 `RELEASE_NOTES_NEXT.md`、GPL-3.0 `LICENSE` 与纯打包 `pack.ps1`；自动更新只接受未来 Release 附带的 `mmd_station-X.Y.Z.zip`。本轮不实现 UI 国际化，只在 README 明确记录当前中文 UI 与下一阶段边界。
- 验证：`tests/test_host_updater.py` 6 项通过，`python -m compileall -q mmd_station` 通过，Blender 4.4.3 `tests/updater_blender_smoke.py` 输出 `MMD_STATION_UPDATER_SMOKE_OK`，working-tree package 内容校验为 58 项且不含 runtime updater state/`__pycache__`。未制作正式 ZIP、未 tag、未创建 Release。

## 2026-08-30 - V0.1.8 Blender 文件启动阶段 N 面板注册恢复

- 修复启用 MMD Station 后 N 面板整体消失的问题。新增的物理缓存服务在 Blender 从用户偏好自动注册插件、但当前 `.blend` 尚未完成载入时立即遍历 `bpy.data.actions`；此时 `bpy.data` 是受限的 `_RestrictData`，异常会中断 `mmd_station.register()`，导致包括 Morph 编辑器在内的全部面板与属性均未注册。
- `physics_preview/cache.py` 现在仍将 sidecar 扫描挂到 `load_post`，同时把“已打开工程中启用插件”的首次扫描改为可重试 Timer；遇到 `_RestrictData` 时延后 `0.1 s`，其它 `AttributeError` 仍正常抛出。卸载插件时同步注销未执行的 Timer，避免残留回调。
- `py_compile` 通过；以正常用户启动路径无保存加载 `D:\MMD\模型\Alicia\鳴潮-達妮婭\Show\00.blend`，输出 `MMD_STATION_PANEL_REGISTERED=True`，且不再出现 MMD Station 注册异常。源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 ???????????????

- ??????????? Action ????????????????????????????????????? 10 ??????????? world/interpolation transform??????force/torque?activation state ???????????Action ???? cache ID?????????????????? `<??>.blend.mmd_station_cache\physics\<cache-id>.mspc`?`Save`?`Save As` ? `load_post` ?????/????????? Blender ????????????????????????????????????Action????????/Joint ???? Action ?????????????????????????????????? `.blend`?????????????? 9 ?????????????? `.blend` ????????????
- Native PMX ? MMD ??? ABI ????? v5??? opaque snapshot size/write/restore ? body guide ???Bullet ?????????????????????? broadphase/AABB????????? Blender ??? DLL??????? ABI ?????? `mmd_physics_solver_abi5.dll` / `mmd_physics_solver_mmd_abi5.dll`?? ABI ????????????????????/?????? ABI v5?PMX VS2013 RTM ? MMD VC10 SP1 ??????SHA256 ??? `0EDB4E89F8019366F2C8A0C77C409A4836AE2ACBD6944CB0315B6A13463D84F6`?`73F9A52348686A37CA820FE1B97C8033C9DC91B157463B781CBDC628899D9D22`?
- ??????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????????? modal ??????????????????????????????????
- `tests/physics_bake_regression.py` ??????????/?????????????????Pose Mode ????????????????????????????? UI?PMX/MMD ?? DLL????? `Save -> open_mainfile` ?? sidecar ????????? `MMD_PHYSICS_BAKE_REGRESSION_OK`??? Rust release ??? `13/13` ???`MMD_PHYSICS_POSE_ALIGNMENT_OK` ? `PHYSICS_ROOT_OFFSET_REGRESSION_OK` ?????????????????????????????????????????? Bullet manifold/constraint warm-start ?? bit ?? world ???????? V0.1.8??? Blender 4.4 ?????? Junction???? ZIP?? push?????????? DLL ? Blender ? Reload Scripts ?????? ABI v5?


## 2026-08-30 - V0.1.8 描边材质被普通材质复位覆盖的 Alpha 修复

- 修复 Material Morph 已明确提供 `edge_color[3] = -1`，但自动补入 `Morph Output` 的 `mmd_edge.*` 描边材质最终仍显示 `Opacity = 1` 的问题。根因是 `_model_materials()` 把 MMD edge preview Mesh 使用的 `mmd_edge.*` 材质也收进普通基础材质集合：同一轮先按对应基础材质的 Edge Alpha 把描边更新为 `0`，随后普通材质的中性复位路径又把同一描边覆盖回 `1`。
- `_model_materials()` 现在排除以 `mmd_edge.` 命名或持有 `spx_morph_edge_parent_uid` 的描边预览材质。基础材质继续按 `diffuse_color[3]` 独立计算，描边继续按 `edge_color[3]` 独立计算；已撤销本轮早先错误加入的“描边透明度不得高于本体透明度”约束，不再用 Diffuse Alpha 干预 Edge Alpha。
- `tests/mmd_morph_editor_regression.py` 现在把描边材质也放入模型材质槽，复现真实工程中的二次复位覆盖，并同时断言 `diffuse A=-1 / edge A=-1` 各自生效及 `diffuse A=-1 / edge A=0` 时描边保持可见。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 通过。对 `D:\MMD\模型\Alicia\鳴潮-達妮婭\Show\00.blend` 做了不保存的内存验证：`袖子-*` 的 `袖子1` 数据确认为 Diffuse/Edge Alpha 均 `-1`，滑块置 `1` 后本体与 `mmd_edge.袖子1` 的 `Morph Output / Opacity` 均为 `0`。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 重复姿态对齐的物理烘焙回灌与刚体世界覆盖修复

- 修复“第 1 帧更新刚体 / Joint 正常，切到其它帧再次更新后位置爆炸”。问题不是第二次矩阵在第一次结果上累乘，而是当前活动 Action 已经是 `· Physics Bake` 时，旧实现又把烘焙得到的动态骨骼姿态当成物理输入：一份骨骼 Action 并不保存每个刚体的完整求解状态，尤其是多个刚体、交叉 Joint 与同骨骼绑定关系无法从烘焙骨骼反推出唯一且满足全部约束的刚体图；直接逐骨骼回灌会形成二次物理变换和互相冲突的 Joint 框架。切回源 Action 时，Blender 还会保留源 Action 未写曲线的动态骨骼通道，导致烘焙姿态残留；同时场景已有的 Blender `RigidBodyWorld` 会在 depsgraph 更新后重新覆盖刚写入的对象矩阵。
- `align_model_physics_to_pose()` 现在检测 MMD Station 生成的物理烘焙 Action，并通过 `mmd_station_physics_source_uid` 自动切回对应源 Action；切换前清空动态刚体绑定骨骼的 `matrix_basis`，随后在同一帧重新求值源 Action，因此源 Action 中确实存在的手工关键帧会重新应用，而烘焙 Action 独有的物理通道不会残留。若源 Action 已被删除则直接终止，不再拿不完整的烘焙结果冒险重建物理图。
- Rest 参考矩阵不再读取可能已被 Bullet/约束求值污染的 `Object.matrix_world`，而是沿对象父级用 `matrix_basis + matrix_parent_inverse` 重建作者态世界矩阵；这保留模型原始刚体与 Joint 的偏心、偏转和尺寸关系，也不会把当前帧 Blender 刚体缓存误存成新的 Rest。若场景已有启用的 Blender `RigidBodyWorld`，操作会将其停用并保持停用，避免下一次刷新再次抢回刚体控制权；MMD Station 的 Rust 预览/烘焙不依赖该 world。Operator 完成提示会明确说明“已切回源 Action”和“已停用 Blender Rigid Body World”。
- `tests/physics_pose_alignment_regression.py` 新增生成物理烘焙 Action、故意污染动态骨骼曲线、在两个帧重复点击、自动回源、源关键帧重新求值及 Blender world 停用回归。Blender 4.4.3 输出 `MMD_PHYSICS_POSE_ALIGNMENT_OK`。真实 `36.blend + TOMBOY.vmd` 另做不保存验证：快速烘焙 `1–250` 后分别在帧 `1` 与 `250` 从烘焙 Action 重复执行更新，均自动回到 `TOMBOY_bone`；修复前帧 `250` 两端推算的 Joint 框架最大位置/旋转冲突达到 `6.4655 m / 5.6894 rad`，修复后帧 `1` 为 `1.1203e-6 m / 0 rad`、帧 `250` 为 `6.7501e-7 m / 0 rad`，场景 Blender world 保持停用。版本保持 V0.1.8，真实工程未保存，不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 Rest Pose 到当前 Pose 的刚体与 Joint 对齐

- 物理预览面板新增“更新刚体 / Joint 到当前姿态”按钮。整个模型模式按现有勾选模型批量执行，当前代理模式作用于其 MMD Root；物理预览或物理烘焙运行时禁用，避免在 solver 使用对象矩阵期间改写输入。
- 对齐不是把刚体中心强制吸到骨骼中心：插件先在 Armature `REST` 状态取得并持久保存每个刚体、Joint 的参考世界矩阵，再用 `Pose Bone World × Rest Bone World⁻¹` 得到骨骼姿态增量；带骨骼刚体应用该增量，因此完整保留原有平移、旋转与尺度偏移。Joint 沿用 MMD/mmd_tools 的确定性语义，优先跟随 `object1` 的姿态增量、不可用时跟随 `object2`，同样保留原始 Joint 框架偏移；无有效骨骼的刚体和两端均无有效增量的 Joint 保持不变。
- 首次执行会把 Rest 参考矩阵写入对象自定义属性，后续切换动作或修改 Keyframe 后再次点击仍从同一 Rest Pose 计算，不会在上一次 Pose 结果上累积漂移；若 Armature 当前明确处于 `REST`，再次执行会刷新参考矩阵。已有 Blender RigidBodyWorld 时会在矩阵写入期间暂时停用并原样恢复 world，以清除旧求值缓存，防止动态刚体在 depsgraph 更新后弹回旧位置，不改变 MMD 刚体类型。
- 新增 `tests/physics_pose_alignment_regression.py`，覆盖偏心/偏转刚体、Joint、无骨骼刚体、二次换姿态无累积以及真实 Operator 注册。Blender 4.4.3 输出 `MMD_PHYSICS_POSE_ALIGNMENT_OK`、`MMD_PHYSICS_BAKE_REGRESSION_OK` 与 `MMD_TIME_DRIVER_UNIT_OK`。
- 对真实 `D:\MMD\模型\Alicia\鳴潮-達妮婭\達妮婭\36.blend` + `TOMBOY.vmd` 帧 `1` 做不保存验证：更新 `508` 个刚体与 `701` 个 Joint，全部对象实际发生 Pose 位移；刚体世界矩阵最大误差 `4.35114e-06`、骨骼相对偏移最大误差 `4.52623e-06`、Joint 最大误差 `2.65241e-06`，Armature Pose 与 Action 未被修改。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 直接生效，不保存测试工程、不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 续接物理烘焙初态与预热重放修复

- 修复“续接上一段”从首个新帧开始爆炸的问题。根因有两处：快速烘焙副本此前继承了当前输出 Action 已求解的动态骨骼姿态；同时续接虽然从最早 `simulation_start` 重放，却遗漏首段独立烘焙的预热步数，导致续接求解器状态与首段末尾状态并不一致。快速烘焙现在会先把副本中全部动态刚体绑定骨骼恢复为确定性初态，再应用源 Action；续接会继承并完整重放首段 `simulation_preroll`，不再把带速度状态的物理链仅按末帧姿态硬接。
- 临时模型复制不再把当前 depsgraph 求值后的 `matrix_world` 强写回副本对象；保留 `Object.copy()` 得到的本地变换、父级逆矩阵和重映射后的副本层级，避免把上一段当前帧的刚体/Joint 求值旋转固化成下一次 solver 的初始对象变换。新 segment 持久记录 `simulation_preroll`，旧 segment 则从最早独立段的既有 `preroll` 向后兼容恢复，因此已有正常的 `1–250` 首段无需删除。
- `tests/physics_bake_regression.py` 新增无源 Action 曲线的动态物理骨、故意污染本体物理姿态、预热继承及“分段续接结果等于一次性整段结果”的回归。Blender 4.4.3 合成回归输出 `MMD_PHYSICS_BAKE_REGRESSION_OK`，`MMD_TIME_DRIVER_UNIT_OK`、`compileall` 与 `git diff --check` 通过。
- 对真实 `D:\MMD\模型\Alicia\鳴潮-達妮婭\達妮婭\36.blend` + `TOMBOY.vmd` 做不保存验证：`1–250` 独立快速烘焙（预热 `30`）后续接 `251–300`，再与一次性 `1–300` 的 oracle 逐值比较；`439` 个动态骨骼、`153650` 个 location/rotation 分量最大差值为 `0.0`，续接副本初态污染从 `0.466153` 归零为 `0.0`。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 直接生效，不保存测试工程、不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 VMD Morph 滑块原生动画颜色修复

- 修复 VMD Morph 已联动但中央滑块始终保持蓝色的问题。根因是导入桥此前把 F-Curve 写到可求值的稳定 UID 路径 `spx_morph_states["uid"].value`，而 Blender 4.4 的 UI animation decoration 实际只按该 `CollectionProperty` 项目的原生索引路径 `spx_morph_states[index].value` 判断绿色、黄色与橘色状态；所以动画数值会变化，UI 却不认为当前滑块拥有 F-Curve，只有用户手动按 `I` 生成索引路径后才变色。
- 中央 Morph 动画现统一使用 `state.path_from_id("value")` 返回的 Blender 原生索引路径；Morph 新增、删除、排序或刷新导致状态索引变化时，会按稳定 UID 把 Root 当前 Action 与 NLA Action 中的 F-Curve 重映射到新索引。升级前已存在的 UID 路径和用户后来手动 `I` 生成的索引路径会自动合并为一条 UI 原生曲线，同帧以用户手动键值为准，避免重复 F-Curve 或关键帧错绑到其它 Morph。
- 插件注册、Reload Scripts 与 `.blend` `load_post` 现在都会扫描并接管当前工程中已存在的 VMD Morph 动画；无需重新导入即可把旧 UID 曲线转换成会变色的滑块曲线，仍留在 mmd_tools ShapeKey Action 的旧动画也会迁移后清除重复源曲线。回归覆盖 Keyframe 当前帧黄色、非 Keyframe 动画帧绿色、手动偏离曲线值橘色，以及旧 UID 曲线 + 手动索引曲线合并。
- Blender 4.4.3 对真实 `D:\MMD\模型\Alicia\鳴潮-達妮婭\達妮婭\36.blend` 和 `TOMBOY.vmd` 做不保存验证：生产 hook 为 `_import_vmd_execute`，导入得到 `32` 条中央 Morph F-Curve；`まばたき` 的 UI 原生路径为 `spx_morph_states[228].value`，成功取得 `502` 个 Keyframe，并逐项确认帧 `1` 为黄色条件、帧 `2` 为绿色条件、手动偏移后为橘色条件。`MMD_MORPH_EDITOR_REGRESSION_OK`、全包 `compileall` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 直接生效，不保存测试工程、不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 VMD Morph 滑块双向关键帧桥接

- MMD Station 注册时会立即安装 VMD I/O hook（仅在 `mmd_tools` 尚不可导入时才定时重试），并在 VMD 导入后把 `mmd_tools` 生成的 ShapeKey F-Curve 自动迁移到 MMD Root 的稳定 UID 路径 `spx_morph_states["..."].value`，因此中央 Morph 滑块会直接显示并编辑导入的 Keyframe；在数值滑块上按 `I` 新增的关键帧也使用同一条曲线，Vertex、Material、Bone、UV 与 Group Morph 共用一致入口。
- 新增 VMD 导出反向桥接：调用原 `mmd_tools.export_vmd` 前，把当前 Root Action 中的中央滑块曲线临时映射为 exporter 原生识别的 ShapeKey `value` F-Curve，保留帧值、插值、Handle、Easing 与 F-Curve Modifier；导出后恢复原 Action、占位 ShapeKey mute 状态并清除临时 Action/临时 ShapeKey，不修改上游源码，也不在 `.blend` 中留下双份动画数据。Root 活动时保留原版“骨骼 + Morph”语义，模型 Mesh 活动时保留“Morph only”，Armature 活动时仍只导出骨骼。
- `tests/mmd_morph_editor_regression.py` 新增真实 `mmd_tools` 双向往返：五类 Morph 的中央曲线导出 VMD、重新导入中央滑块、再次导出，逐 Morph 比较帧号与权重完全一致，并断言 ShapeKey Action、mute 和临时 Action 均恢复。Blender 4.4.3 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`、`MMD_IO_REGRESSION_OK`；全包 `compileall` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 ?????????????

- ????????? Pose ???????????????`????` ?????????? MMD ???????? Root ???????Armature ???? data?Mesh ?????? data????????????? Object/Pose constraint ? `target` / `pole_target`????? Joint `rigid_body_constraint.object1/object2` ?????????Action ?????? Pose ?????/Joint ????????????????? Pose ???????????????????
- ??????? Action ????? Physics Bake Action????????????????????? F-Curve ??????? Action????????????????? solver??????? Object/Armature data/Collection?????????? Pose ????????`????` ?????????????????????
- ??????????????????????????????? modal ???? `250 ms` ???????????????????????????????????????????
- `tests/physics_bake_regression.py` ???? Armature Action ????? Pose ????????????? Collection/Objects ??????????????? `36.blend + TOMBOY.vmd`?Root `??2` ??? MMD DLL ???????? `1314` ? Object?session ? `508` ?? / `701` Joint / `701` ?? Joint descriptor????? `1.5858 s`?`60` ??? `4.5228 s`?? `13.27 ?/?`?????????? Pose ??????? `0.0`?? Joint ?????????? `.MMD Station Bake*` ?? Collection?`MMD_PHYSICS_BAKE_REGRESSION_OK`?`MMD_TIME_DRIVER_UNIT_OK`?`compileall` ? `git diff --check` ??????? V0.1.8??? Junction ???????? ZIP?? push?

## 2026-08-30 - V0.1.8 ????????????

- ???????????????? MMD ??????????????????? Root?Armature?Mesh???? Joint ????????????????????????????? Pose/Object matrix ????? View3D ?????????????????????`????` ?????????????????????
- ?????????????????? depsgraph ???????????????? `view_layer.update()` ? `scene.frame_set()`????? `250 ms` ?????? `1 s`????????????????????????????????
- `tests/physics_bake_regression.py` ?????????? Root/Armature ??????? `36.blend + TOMBOY.vmd`?Root `??2`?`508` ?? / `701` Joint????? modal ????`60` ?????4 ?????????? `4.9097 s`?? `12.22 ?/?`??????????????? Pose ????????`MMD_PHYSICS_BAKE_REGRESSION_OK`?`MMD_TIME_DRIVER_UNIT_OK`?`compileall` ? `git diff --check` ??????? V0.1.8??? Junction ???????? ZIP?? push?

## 2026-08-30 - V0.1.8 MMD 导出路径与文件名记忆修复

- 修复 MMD Station 的 PMX/VMD/VPD 导出代理在二次调用 `mmd_tools` 文件选择器时丢失目标 operator 上一次 `filepath` 的问题；导出按钮现在会从 Blender 的 `operator_properties_last()` 读取对应 `mmd_tools` 导出记录，并在打开文件浏览器时回填非空路径，因此同一 Blender 会话内再次导出会沿用上一次目录与文件名，而不是重置为当前 `.blend` 名。
- 导入代理保持原行为，不跨类型复用路径；未找到历史导出记录时仍由上游 `ExportHelper` 使用默认初始化。`tests/mmd_io_regression.py` 覆盖三个导出入口、非空路径回填、空历史回退与导入隔离，Blender 4.4.3 输出 `MMD_IO_REGRESSION_OK`；全包 `compileall` 与 `git diff --check` 通过。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 ????????????????????

- ?????????????????????????????? `scene.frame_set()`???????? Action ? F-Curve ?????? Armature??????????? MMD Root ???????????? `250 ms` ?????????????????????????????????????????????????
- ??????????????????????? `1`??? `30` ??? `-29?0`??? VMD/MMD IK ??????????????????????????????????????????????????????segment ? `simulation_start` ?????????????????????????????
- ?? Esc/?????????????BakeJob ?????????? Root/Armature matrix??? Pose Bone `matrix_basis`???/Joint matrix?? Action???? View Layer ???????????????????????????? Action?????? MMD IK bridge ?????????????????????????? Pose ?????????????? VMD frame?
- ?????????????????????????????????????????? `0?2 ?/?`?????????? Armature ???? Action ??????? depsgraph ???
- `tests/physics_bake_regression.py` ???????????? Action ?????? Pose/Action/?/????????Blender 4.4.3 ?? `MMD_PHYSICS_BAKE_REGRESSION_OK`?`MMD_TIME_DRIVER_UNIT_OK`?`compileall`?`git diff --check` ??????????? `36.blend`?`TOMBOY.vmd`?Root `??2`?`508` ?? / `701` Joint????????? MMD DLL ???`60` ?????? `4.6249 s`?? `12.97 ?/?`?????????? `1?30`??? `30`?`simulation_start=1`??? Action/segment ?????????????????? V0.1.8??? Blender 4.4 ???? Junction ???????????????? ZIP?? push?

## 2026-08-30 - V0.1.8 未收录空 Morph 导出相对位置修复

- 修复 `mmd_tools` PMX 导出按“表情”显示枠重排后，把所有未收录 Morph 统一追加到 Morph 列表底部的问题。MMD Station 现在仍以显示枠顺序作为已收录 Morph 的主顺序，但会按各 Morph 类型的原始 collection 顺序把未收录项重新锚定：位于两个已收录项之间的空分隔 Morph 跟随其后方 Morph，位于末尾的未收录项跟随该类型最后一个已收录项；因此 `--衣服消失--` 这类空分隔项无需加入显示枠，也能继续位于对应 `袖子-*` 一类条目的上方。
- 新增独立导出代理 `mmd_export_morph_order.py`，只挂载 `mmd_tools` 的 Morph 索引映射，不修改上游源码、不改变 Blender 内 Morph collection 或显示枠成员；同一规则同时覆盖常规完整 PMX 导出、Group Morph 引用、显示枠引用及 MMD Station PMX Shadow 快速导出。完全没有同类型显示枠锚点的 Morph 继续按原顺序保守放在已锚定项之后。
- `tests/mmd_shadow_regression.py` 新增反向显示枠顺序与中间空分隔项回归，PMX 回读确认完整导出和 Shadow 快速导出均保持 `Skirt1-* < --Section-- < Sleeve-*`；Blender 4.4.3 输出 `MMD_SHADOW_REGRESSION_OK`、`MMD_DISPLAY_FRAME_REGRESSION_OK`、`MMD_EXPORT_PROFILE_REGRESSION_OK`，全包 `py_compile` 与 `git diff --check` 通过。另对截图对应的 `D:\MMD\模型\Alicia\鳴潮-達妮婭\達妮婭\36.blend` 做不保存的真实完整导出，PMX 回读确认 `--衣服消失--` 为索引 `25`、`袖子-*` 为索引 `26`，相邻顺序为 `見開く < --衣服消失-- < 袖子-* < 裙子1-*`。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-30 - V0.1.8 分 Action 分段物理烘焙与非阻塞双模式

- 物理预览页新增 `快速烘焙` 与 `播放烘焙`：前者关闭刚体/Joint 调试回写和 View3D redraw，并以最多约 `40 ms` 的主线程时间片连续求解后主动归还 UI；后者按场景 FPS 逐帧推进、显示最终物理姿态并同步采样，机器不足目标帧率时只降低播放速度、不跳过待烘焙帧。两者均使用持续进度框显示阶段、当前帧、已完成帧、平均速度与 ETA，支持 `Esc` / 右键取消；取消或失败会恢复原 Action、原时间帧和启动姿态，不提交半成品。
- 每个源 Action 通过稳定 UID 绑定独立的 `<源动作> · Physics Bake` 输出 Action，原 Action 不写入；只采样实际物理驱动骨骼的 `location` 与当前 rotation mode，Quaternion 连续修正符号，最后按 F-Curve 批量重建并写入每帧 `LINEAR` keyframe。输出 Action 持久记录已完成区间、模式、衔接方式、预热、速度与骨骼清单；UI 可逐段删除或清空当前动作全部烘焙，不同源 Action 的结果互不混用。
- 支持“独立烘焙”和“续接上一段”。独立段默认预热 `30` 帧且预热只求解不写键；续接段要求上一有效区间恰好结束于新起点前一帧，并从该链最早的 `simulation_start` 确定性静默重放后再写新范围，避免仅恢复末尾骨骼姿势而丢失刚体速度。删除或替换前段后，依赖它的后续续接段标记为“已过期”；当前 native ABI 尚无完整 Bullet state snapshot，因此跨会话续接优先正确性而不是伪快照。
- 新增 `tests/physics_bake_regression.py`，以真实 `mmd_tools` MMD Root、静态/动态刚体和 PMX/MMD 两套 DLL 覆盖快速/播放两种核心步进、Action 隔离、批量 F-Curve、`1–3` 独立段 + `4–5` 续接重放、区间绘制、逐段删除后过期传播及清空恢复源 Action，Blender 4.4.3 输出 `MMD_PHYSICS_BAKE_REGRESSION_OK`；`MMD_TIME_DRIVER_UNIT_OK`、全包 `py_compile` 与 `git diff --check` 通过。
- 对未保存的 `D:\MMD\模型\Alicia\Endfield-Rossi\洛茜\07.blend` 做 30 帧快速烘焙基准：Root `合并`、`339` 刚体、`471` Joint，包含 session 建立和最终批量写 Action 的总耗时 `1.3058 s`，即 `22.974 帧/秒`；烘焙区间自身记录 `24.66 帧/秒`。这是 headless PMX DLL 证据，不冒充播放烘焙的真实 GUI 体感。版本保持 V0.1.8，真实 Blender 4.4 继续通过源码 Junction 生效，不打包 ZIP、不 push。

## 2026-08-29 - V0.1.8 运行时 PMX Shadow 快速覆盖与另存为

- 新增 `mmd_shadow.py`，第一次完整 PMX 导出时直接保留 `mmd_tools` 已构建的 `pmx.Model`、骨骼/材质索引映射及安全签名，不再从磁盘重新解析旧 PMX。Shadow 只存在于当前 Blender 进程内，不在 `.blend` 同目录、导出目录或用户配置目录写缓存文件；关闭 Blender、切换 `.blend`、Reload Scripts 或禁用 MMD Station 后立即清空，因此每次新会话第一次导出仍是完整导出并重新建立 Shadow。
- 同一会话后续覆盖原路径或另存为新路径时，只要 Root、Mesh/Armature/ShapeKey/材质内容、导出结构选项和刚体/Joint 对象集合仍兼容，直接复用既有顶点、面、材质与骨骼数据，仅重建模型信息、显示枠、刚体、Joint、Bone/Material/Group Morph；支持这些 Morph 的新增、修改、删除，并支持既有 Vertex/UV Morph 改名与分类。Vertex/UV Morph 增删或类型变化、Mesh/权重/Modifier/材质/骨骼结构变化以及无法证明安全的状态会自动回退完整导出并重建 Shadow。
- 对受监控 datablock 的 depsgraph 更新先计算内容 fingerprint，避免 Morph 元数据或模型信息更新引起的无效完整导出，同时确保顶点坐标、拓扑、UV、ShapeKey 坐标、权重、Modifier、材质与骨骼内容变化不会误走快速路径。快速写盘使用同目录临时文件加 `os.replace()` 原子替换；准备或写盘失败会回滚内存模型并自动执行原完整导出，不留下半写 PMX。
- 使用完成工程 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\36.blend` 的 Root `合并2` 做真实验证：第一次完整导出 `35.106s`；微调刚体质量后覆盖同一路径 `2.045s`；新增 Group Morph 后另存为新路径 `1.961s`，两次均确认命中 Shadow，约比该工程此前 `26.710s` 的常规覆盖快 `13.1x–13.6x`。两个结果均经 `pmx.load()` 回读并验证刚体与新增 Morph，正式 `合并2.pmx` SHA256 保持 `3F45DC755DD322B7B2CD22C91BA4604B3B66E9336156CEEB5545C344145BDAC4` 不变。
- 新增 `tests/mmd_shadow_regression.py`，覆盖首次完整建立 Shadow、快速另存为、Bone/Material/Group Morph 新增与改名、模型名更新、Mesh 实改自动完整回退以及运行时清空。Blender 4.4.3 输出 `MMD_SHADOW_REGRESSION_OK`、`MMD_EXPORT_PROFILE_REGRESSION_OK`、`MMD_IO_REGRESSION_OK`；`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 仍通过源码 Junction 生效，不打包 ZIP、不 push。

## 2026-08-29 - V0.1.8 PMX 完整导出分阶段性能基线

- 新增 `mmd_export_profile.py`，由 MMD Station 在注册时挂载 `mmd_tools` PMX exporter 顶层入口，并只在单次导出期间临时计时 Bones、逐 Mesh 数据读取、顶点/面/材质构建、各类 Morph、显示枠、刚体、Joint、贴图处理和 PMX serialization；不修改上游 `mmd_tools` 源码，导出结束或异常时都会恢复原方法，同时保留最近一次结构化结果供后续快速覆盖实现和回归使用。
- 使用完成工程 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\36.blend` 的当前 Root `合并2` 做真实基准：98 个 Mesh、294632 个导出顶点、452226 个三角面、747 个骨骼、258 个 Morph、508 个刚体、701 个 Joint。关闭贴图复制后，临时 PMX 新增导出耗时 `28.244s`，紧接着覆盖同一文件耗时 `26.710s`，热缓存覆盖仅快约 `5.4%`；正式 `合并2.pmx` 的 SHA256 保持不变。
- 覆盖导出的主要耗时为逐 Mesh 数据读取 `20.229s / 75.7%`、顶点/面/材质构建 `2.768s / 10.4%`、PMX serialization `1.869s / 7.0%`；刚体与 Joint 生成合计仅约 `0.008s / 0.03%`。同一 30.25 MB PMX 的完整解析实测 `6.225s` 和 `7.097s`，因此第一版“加载旧 PMX、仅替换刚体/Joint、重新写盘”的保守预期约 `8–10s`，已可避开约 `86%` 的 Mesh 重算；后续若记录节区偏移和稳定索引映射，可再研究不构建完整旧 PMX 对象的原始节区复用。
- 新增 `tests/mmd_export_profile_regression.py`，覆盖阶段累计、调用次数、模型计数、serialization、输出大小、最近结果副本以及实际 hook 注册。Blender 4.4.3 focused regression 输出 `MMD_EXPORT_PROFILE_REGRESSION_OK`；真实新增/覆盖导出均成功，生成 PMX 又经 `pmx.load()` 解析验证。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push；基准临时 PMX、脚本和日志在本轮结束前清理。

## 2026-08-29 - V0.1.8 MMD I/O 快捷入口与自有代理层

- 在 MMD Station 六个功能 Tab 上方增加固定 I/O 快捷区，按“模型 / 运动 / 姿态”三列提供导入、导出按钮，覆盖 PMD/PMX 模型、VMD 运动与 VPD 姿态；切换代理创建、MMD 查看器、Morph 编辑器、显示枠、物理预览或 MMD IK 时入口始终保留。
- 新增六个 `mmd_station.*` 自有 I/O operator。当前代理层完整转交给 `mmd_tools.import_model/export_pmx/import_vmd/export_vmd/import_vpd/export_vpd`，保持原文件选择器、参数面板与上下文规则；UI 不再直接依赖上游 operator id，后续可只替换 MMD Station 的 PMX 导出实现来做性能定制。
- 新增 `tests/mmd_io_regression.py`，覆盖六个自有 operator 的注册与上游映射、三列按钮顺序，以及快捷区确实绘制在功能 Tab 之前。Blender 4.4.3 真实用户配置 focused regression 输出 `MMD_IO_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8；真实 Blender 4.4 安装目录仍是源码 Junction，改动已直接生效，不打包 ZIP、不 push；本轮未执行真实文件导入/导出，也未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 Morph 三段式滑块与 Group 详情实时刷新

- Morph 编辑器五类 Tab 共用的主列表数值区改为 `0 | 滑块 | 1`：两侧端点按钮通过同一个 `SPX_MorphState.value` 将值直接切到 `0` 或 `1`，各自固定为 `1 UI unit` 宽的正方形，不随面板横向拉伸；中间仍是原生可伸缩滑块，并独占 Keyframe 装饰，因此按钮切值后插帧仍写入原 `value` 动画路径，没有新增第二套状态或动画数据。
- 修复 Group Morph 已激活时直接编辑详情权重不立即更新的问题。原因是 `mmd_tools` 原生 `GroupMorphOffset.factor` 没有 MMD Station 求值回调；现在仅为 MMD Station 的 Group 详情 UI 增加无副本的实时代理属性，读写仍落到原生 `factor`，写入后立即对所属 Root 调用现有 `evaluate_morph_root()`。主详情列表与下方权重字段都走该入口，不修改上游 `mmd_tools` 属性定义，也不影响 PMX 数据存储格式。
- `tests/mmd_morph_editor_regression.py` 新增三段布局、固定端点宽度、中央 Keyframe 属性归属、按钮实际切值及 Group 权重实时重算回归。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8；真实 Blender 4.4 安装目录仍是源码 Junction，改动已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 诊断一键修复

- 诊断 Tab 在诊断列表上方右侧新增“一键修复”按钮。执行时先冻结当前诊断清单，再依次调用既有的确定性安全修复：材质描边 Alpha 同步、可折算的刚体 Scale 修复、空 MMD 骨骼名称补齐；没有安全修复路径、目标已失效或修复失败的项目只计为跳过，不会中断后续项目。
- 批处理结束后统一重新扫描诊断，并在状态栏报告已修复、已跳过与剩余项数；没有诊断项时按钮禁用。逐行右侧原有的单项安全修复入口保持不变，`RIGID_SCALE_UNFIXABLE` 等无法保证结果的诊断不会被一键修复误处理。
- `tests/mmd_material_order_regression.py` 新增按钮真实布局与批处理回归，在同一清单中放入 2 个可修的材质描边 Alpha 问题和 1 个仅可手动处理的项目，确认输出“已修复 2 项，跳过 1 项，剩余 0 项”且两种材质值均正确同步。Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 描边关闭时不诊断 Alpha

- 修正材质描边 Alpha 诊断的入口条件：现在无论材质 Alpha 是否为 `0`，都必须先确认“卡通边缘”已启用；描边关闭时描边 Alpha 不参与实际渲染，因此即使它与材质 Alpha 不一致也不报告。上一轮只在透明材质分支检查开关，导致 `Alpha 1 / 描边 0.5 / 卡通边缘关闭` 被误报，本轮已移除该错误行为。
- 卡通边缘启用时规则保持不变：透明材质的描边 Alpha 应归零，非透明材质的描边 Alpha 应与材质 Alpha 一致；自动修复仍只同步描边 Alpha，不改变 RGB、材质 Alpha 或卡通边缘开关。
- `tests/mmd_material_order_regression.py` 现在显式覆盖 `Alpha 1 / 描边 0.5 / 卡通边缘关闭` 与 `Alpha 0 / 描边 1 / 卡通边缘关闭` 均不误报，并让两种应报告案例都启用卡通边缘。Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 材质描边 Alpha 诊断与修复

- 诊断 Tab 新增材质描边 Alpha 一致性规则：材质 Alpha 为 `0` 时，仅在“卡通边缘”已启用且描边 Alpha 非 `0` 时报告；材质 Alpha 非 `0` 时，只要描边 Alpha 与材质 Alpha 不一致便报告。比较使用 `1e-6` 绝对容差，避免浮点存储微差产生误报；材质 Alpha 为 `0` 且卡通边缘未启用时不因无效描边值报警。
- 诊断项以 `MATERIAL_EDGE_ALPHA_SYNC` 标识并可直接跳转到对应材质。安全修复统一读取修复时的当前材质 Alpha，再只改写 `mmd_material.edge_color[3]`：透明材质会把描边 Alpha 归零，非透明材质会把描边 Alpha 同步成材质 Alpha；RGB、材质 Alpha、卡通边缘开关和其它材质字段均不改动，修复后立即重新扫描诊断。
- `tests/mmd_material_order_regression.py` 新增三种材质回归：`Alpha 0 / 描边 1 / 卡通边缘开启`、`Alpha 1 / 描边 0.5` 均进入诊断并分别修复为 `0 / 1`，`Alpha 1 / 描边 1` 不误报；同时断言修复后两项诊断自动消失。Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 材质详情折叠栏恢复

- MMD 查看器材质 Tab 的内嵌详情恢复为两个独立可折叠区域：“MMD 纹理”和“MMD 材质”标题现在使用原生三角箭头显示展开/收起状态，点击整段标题即可切换；两个区域分别保存展开状态，默认保持展开，因此不改变现有首次显示内容。
- 收起时只停止绘制对应详情控件，不修改活动材质、纹理节点、MMD 材质字段、勾选状态或批量同步逻辑；再次展开后继续显示原有完整字段。改动仅涉及材质详情布局和两个 Scene 布尔状态，不影响其它查看器 Tab。
- `tests/mmd_morph_editor_regression.py` 新增双区域默认展开、分别具备折叠状态及同时收起后详情字段和 Operator 均不再绘制的回归。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 PMX Editor Morph 剪贴板互通

- Morph 编辑器在五类 Tab 上方新增独立剪贴板操作区：“复制勾选 Morph”将勾选项（无勾选时回退活动项）写成 PMX Editor 的 Morph CSV 文本，“从剪贴板粘贴 Morph”读取 PMX Editor 复制内容并按原生 `material_morphs`、`bone_morphs`、`group_morphs` collection 自动归类；同类型同名 Morph 采用 PMX Editor 的追加/更新语义覆盖详情，不改变其它 Morph。
- 跨模型粘贴按 MMD 日文名、英文名及 Blender 名称解析骨骼与材质。Group Morph 的每一条引用都会原样保留：当前模型不存在目标 Morph 时也不丢弃该详情，继续由现有 Group 列表显示三角感叹号，用户可在详情区手动改成正确的 Morph；若剪贴板或当前模型能判定目标类型则自动填写，否则保守落到 Vertex 类型以保留名称。Vertex Morph 与 UV Morph 的 PMX 顶点索引依赖源模型拓扑，粘贴时明确安全跳过；复制同样跳过 Vertex 与顶点组型 UV，只允许可直接表达为 PMX Editor 索引行的旧式 `DATA` UV。
- `tests/mmd_morph_editor_regression.py` 覆盖 Material、UV、Bone、Vertex、Group 五类 CSV 识别，三类可移植 Morph 的写入/序列化回读、Vertex/UV 跳过、缺失 Group 引用保留及按钮真实布局；`tests/fixtures/pmx_editor_morph_clipboard.csv` 固化用户提供的 PMX Editor 样本。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`；另对 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\合并5.pmx` 确认五类 Morph 均存在，并在 `34.blend` 的 `合并2` Root 内存中粘贴样本，4 个 Morph 均更新成功、Group 的 5 条引用及 Material/Bone 详情数量正确，工程未保存。`py_compile`、`git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 智能重排序跳过隐藏 Morph

- “智能重排序表情枠”现在把 `mmd_tools` 中 `category == "SYSTEM"`（UI 显示为 Hidden/隐藏）的 Morph 与空 Morph 一样排除：即使隐藏 Morph 具备有效 Material/UV/Bone/Vertex/Group 详情，也不会被自动收录。该过滤仅作用于智能重排序；不删除或移动 Morph，不改变 Morph 编辑器顺序，也不限制用户通过显示枠页加号手动收录隐藏 Morph。
- `tests/mmd_display_frame_regression.py` 新增具有效 Material 详情的 `SYSTEM` Morph，断言智能重排序保留原 Morph 定义但不把它写入表情枠，同时继续覆盖五类非隐藏有效 Morph 与各类空 Morph。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile`、`git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 材质同步与校对范围修复

- 修复 MMD 查看器材质页两个名称同步按钮和“校对材质 ID 与物体编号”无视查看器选择范围、始终处理全部材质的问题。三项操作现在统一遵守同一范围规则：存在勾选项时只处理勾选材质；没有任何勾选项时只处理当前活动材质；不会再以“无勾选”解释为“全部”。没有有效活动材质时操作会取消并给出提示。
- 名称同步的两个方向都只读写目标范围；校对只为目标材质写入其全局 PMX 顺序对应的 0-based ID，只重命名使用目标材质的单材质物体，并只同步这些材质对应的 Material Morph ID。包含目标材质的多材质物体继续只统计、不改名；未处理材质保持原 ID、名称和物体编号，模型的“已完整校对”标记也会按全体材质的真实状态重新计算，而不是在局部校对后误标完成。
- `tests/mmd_material_order_regression.py` 新增无勾选时仅处理活动材质、勾选两项时仅处理两项的双向名称同步与分阶段校对回归，并继续覆盖完整校对、自动顺序同步、按材质拆分和 PMX round-trip。Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 材质拆分形态键阈值与紧凑工具栏

- MMD 查看器材质页的“按材质拆分（保留法向）”现在接入与 Velo Tools 相同语义的形态键清理阈值：默认 `0.0001 m`，拆分后逐个子网格比较各形态键相对 Basis 的最大局部坐标位移，最大位移不超过阈值时删除该近零形态键；超过阈值的有效形态键保持不变。既有 `mmd_tools` 拆分、法向保留、材质编号校对、UV Morph 顶点组清理与材质 Morph 关联刷新流程均保持不变。
- 材质工具栏改为三个等宽区域：左侧“校对材质 ID 与物体编号”，中间“按材质拆分（保留法向）+ 自动同步图标”，右侧“形态键清理阈值”。自动同步仍是原有可保存的开关，只隐藏文字、保留 `FILE_REFRESH` 图标和悬停说明；阈值是可保存的 Scene 属性并真实传入拆分清理逻辑。
- `tests/mmd_material_order_regression.py` 新增三等分布局树、自动同步图标化、阈值默认值、`0.00005 m` 近零形态键删除及 `0.0002 m` 有效形态键保留回归。Blender 4.4.3 focused regression 输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；未进行人工 GUI 视觉验收。

## 2026-08-29 - V0.1.8 Morph 顺序与显示枠彻底单向解耦

- 纠正 Morph 编辑器与“表情”显示枠之间错误的双向排序设计：Morph 编辑器的状态顺序现在只读取并写回各类原生 Morph collection，不再读取显示枠顺序；Morph 的新增、删除和六种排序操作也不再清空、补全或重排“表情”枠。显示枠只由显示枠页的显式添加、删除、排序与“智能重排序”操作改变；其中智能重排序继续只收录有有效详情的 Morph、跳过用于分段的空 Morph。
- Morph 日文主名称改变时仍只更新已经存在的显示项引用，以避免引用失效；该引用维护不改变 Morph collection 顺序、显示枠成员或显示枠顺序。回归加入反向排列的显示枠和位于 Morph collection 中间的空 `--Separator--`，断言被动刷新、Morph 新增与 Morph 排序均保持显示枠不变，空分隔 Morph 保持原位。
- 对用户工程 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\33.blend` 进行了不保存的只读验证：`合并2` 的 44 个 Material Morph 中，`--衣服消失--`、`--BDSM--`、`----------` 原始索引为 `0 / 19 / 32`；模拟切换 Morph Tab 后 Morph collection 与 253 项表情枠均逐项不变，编辑器状态顺序重新服从 Morph collection，三个空分隔项仍位于 `0 / 19 / 32`。
- Blender 4.4.3 回归输出 `MMD_MORPH_EDITOR_REGRESSION_OK` 与 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile`、`git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；真实工程未保存，未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 切换 Morph Tab 不再改写表情显示枠

- 修复从显示枠切到 Morph 编辑器再切回时，Morph 编辑器的被动状态刷新误调用完整 `_sync_morph_order()`，清空并用全部 Morph 重建“表情”枠的问题。被动刷新现在只重排编辑器状态缓存；若 Morph 确实被改名，只更新已经收录该 Morph 的显示项引用，不新增、删除或重排任何显示项。显式新增/删除/排序 Morph 与显示枠“智能重排序”的既有写回行为保持不变。
- 对用户工程 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\33.blend` 进行了不保存的只读复现：`合并2` 的表情枠为 253 项、Morph 状态为 256 项，未收录的 3 项均为空 Material Morph（`--衣服消失--`、`--BDSM--`、`----------`）；修复后执行同一被动刷新仍为 253 项，逐项内容不变且新增 0 项。
- `tests/mmd_morph_editor_regression.py` 新增“只保留一个已收录 Morph”的被动刷新与改名引用回归，防止未收录/空 Morph 再被自动补入。Blender 4.4.3 回归输出 `MMD_MORPH_EDITOR_REGRESSION_OK` 与 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile`、`git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；真实工程未保存，未进行人工 GUI 点击验收。

## 2026-08-29 - V0.1.8 UV Morph 改名 Runtime 失效与完整删除修复

- 修复已建立 Runtime 的顶点组型 UV Morph 在修改日文主名称后失效的问题：`mmd_tools` 会同步改名 `.placeholder` slider 与 `UV_<Morph名>±X/Y/Z/W` 顶点组，但既有 dummy-armature driver 的 `vertex_group_scale` 仍指向旧 Morph collection key。MMD Station 现在在稳定 UID 元数据刷新检测到 UV Morph 改名时强制重建轻量 Runtime，并清理由重建遗留的无效 driver；英文名仍只是导出名称，不触碰 Runtime。
- Morph 编辑器标题栏的刷新按钮不再只重建列表缓存：检测到模型已有已绑定 `.placeholder` 时，会无条件重建 Bone/UV Runtime 并重新同步当前 Morph 值，因而可以修复“旧工程已保存新 Morph 名、但 driver 仍指向改名前 collection key”的状态；从未建立 Runtime 的模型仍保持按需绑定，不因刷新提前生成 Runtime。
- UV Tab 主列表的减号现在不再只删除 Morph 元数据：删除前会在模型全部 Mesh 中精确移除该 Morph 的 `UV_<Morph名>±X/Y/Z/W` 附属顶点组及引用它们的 `UV_WARP` modifier，同时删除 `.placeholder` 同名 slider，并在已有 Runtime 时重建绑定以清理 dummy-armature 残留。不会按模糊前缀误删名称相近的其它 UV Morph 顶点组。
- `tests/mmd_morph_editor_regression.py` 新增已绑定 UV Morph 改名后的新 `vertex_group_scale` driver 路径、旧路径清除、旧工程式“名称已一致但 driver 仍旧”的刷新修复、附属顶点组保留，以及双 Mesh UV Morph 经减号删除后的元数据、顶点组、modifier、placeholder slider 全链路清理回归。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。
- 对用户工程 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\33.blend` 做了不保存的只读修复验证：`合并2 / Morph2切換` 的 `UV_Morph2切換+X` 顶点组原本仍存在，但 Runtime scale path 错误残留为 `mmd_root.uv_morphs["新建 Morph"].vertex_group_scale`；执行刷新 Operator 后变为 `mmd_root.uv_morphs["Morph2切換"].vertex_group_scale`，旧路径消失、Runtime Error 为空。工程未被保存。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；本轮未进行人工 GUI 视觉验收。

## 2026-08-29 - V0.1.8 活动显示枠 Morph / 骨骼统计

- 在显示枠编辑器的活动显示枠明细列表下方新增实时统计行，显示该枠的总项数、Morph 项数与骨骼项数；统计仅基于当前活动显示枠，不改变显示项选择、排序、清理、智能补充或 PMX 数据。
- `tests/mmd_display_frame_regression.py` 新增表情枠纯 Morph 与普通枠纯骨骼两种统计回归。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；本轮未进行人工 GUI 视觉验收。

## 2026-08-28 - V0.1.8 复制材质身份冲突与查看器漏项修复

- 修复 Blender 复制材质时连同 MMD Station 的 `surface_proxy_pmx_material_id` 自定义属性一起复制，导致 MMD 查看器按身份建表时由复制材质覆盖原材质的问题。`ordered_materials()` 现在会在当前模型实际使用的材质中检测重复身份：较早创建的原材质保留既有身份，后续复制材质获得新的唯一身份，并紧跟原身份插入现有 PMX 排序；不修改 `mmd_material.material_id`、材质内容或工程中的对象关系。
- 对用户工程 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\31.blend` 进行了不保存的只读检查：模型 `合并2` 实际有 96 个材质，存储排序只有 95 个身份；`手套` 与 `手套+` 共用身份 `fdf32d357d4545dc8a19fb22dbe30519`，修复后内存排序恢复为 96 项，`手套` 位于 73、`手套+` 位于 74 且身份已分离。测试工程未被保存。
- `tests/mmd_material_order_regression.py` 新增真实复制语义回归，覆盖复制项继承自定义属性、原材质身份保留、复制项身份修复、两项同时进入查看器以及删除复制项后的排序收敛。Blender 4.4.3 回归输出 `MMD_MATERIAL_ORDER_REGRESSION_OK` 与 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile`、`git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 MMD 材质详情恢复原版紧凑排列

- 将 MMD 查看器内嵌的“MMD 材质”从逐字段纵向堆叠恢复为 `mmd_tools` 原面板的紧凑横向组合：漫射颜色与 Alpha 同行、高光颜色与反射同行、双面与地面阴影同行、自身阴影贴图与自身阴影同行、边缘颜色与边权重同行；MMD 纹理区的“使用共用的卡通纹理”和共用编号也恢复同行。字段右侧的勾选材质批量复制小图标继续保留，不改变批量写回范围。
- `tests/mmd_morph_editor_regression.py` 继续覆盖完整 Material Tab 绘制路径、字段及批量复制按钮；Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；本轮未进行人工 GUI 视觉验收。

## 2026-08-28 - V0.1.8 MMD 查看器材质详情实际挂载与勾选批量字段同步

- 修复此前虽实现“MMD 纹理 / MMD 材质”绘制函数、但 Material Tab 在 `draw_material_name_sync()` 后提前 `return`，导致真实 MMD Station 面板完全不显示详情的接线错误。Material 分支现在先绘制活动材质的两块详情面板再返回；回归直接执行完整 `draw_browser()` Material 路径，防止只测私有绘制函数却再次漏接真实入口。
- Blender 原生 `layout.prop` 的 Alt+左键传播只识别当前 UI 上下文中的 Blender selection，不会把 MMD 查看器自定义 UIList 复选框视为 selected datablock，Python API 也不提供属性控件自身的 Alt 点击事件回调。因此采用确定性入口：所有可批量的 MMD Material 字段及球体/Toon 设置右侧新增 `COPYDOWN` 小图标，将活动材质的该字段复制到查看器中全部已勾选材质；`material_id` 保持唯一性，不提供批量复制。没有勾选材质时明确取消，不读取 3D 视图物体选择。
- `tests/mmd_morph_editor_regression.py` 覆盖真实 Material Tab 到详情面板的调用链、标量 `alpha` 与数组 `diffuse_color` 的勾选批量复制、空勾选拒绝及复制图标绘制。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；本轮未进行人工 GUI 视觉验收。

## 2026-08-28 - V0.1.8 Material Morph 详情按真实 PMX 材质顺序添加

- 修正 Material Morph 详情 `+` 在多选 Mesh 时按活动物体优先、再按 `context.selected_objects`/材质槽遍历而导致顺序偏离 PMX 的问题。现在先汇总所选 Mesh 涉及的材质集合，再复用 MMD 查看器与导出链路的 `ordered_materials()` 真实 PMX 顺序过滤候选材质；共享材质仍只添加一次，已存在于当前 Morph 的材质仍跳过。没有实际 PMX 顺序的未使用材质槽保留原能力，但统一追加在具真实顺序的材质之后。
- `tests/mmd_morph_editor_regression.py` 通过刻意打乱所选对象与材质顺序，断言新增详情严格服从存储的 PMX 材质顺序，同时验证 `related_mesh` 仍指向包含该材质的所选 Mesh。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，材质导出/回读回归输出 `MMD_MATERIAL_ORDER_REGRESSION_OK`；`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 Morph 详情减号批量删除语义

- 修正 Material、UV、Bone、Group Morph Offset 详情列表的减号行为：存在任意勾选详情行时，批量删除全部勾选项，不再误删蓝色活动行；没有勾选项时才回退删除蓝色活动行。删除后活动索引落在首个删除位置对应的有效邻近行，并立即重新计算当前 Morph Root。Vertex 详情行是模型中实时汇总的 Mesh/ShapeKey 命中结果，不是独立 Offset 数据，因此仍不显示减号。
- `tests/mmd_morph_editor_regression.py` 覆盖“勾选优先于活动行”的非连续批量删除，以及清空勾选后的活动行回退删除。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 Morph 详情区间选组补齐

- Morph 详情列表的选择工具栏在“全选 / 全不选 / 反选”后补齐“区间选组”。Material、UV、Bone、Group 的 Offset 详情行与 Vertex Morph 的 Mesh/ShapeKey 命中行共用相同语义：以当前详情列表中最前、最后两个已勾选行为端点，补选两者之间的全部详情行；只有一个端点时取消操作并保持原选择不变。
- 实现复用 `surface_proxy.select_morph_details`，未新增重复 Operator；`tests/mmd_morph_editor_regression.py` 覆盖五行 Material 详情的区间补选/单端点拒绝，以及 Vertex 详情的 Mesh 顺序区间补选/单端点拒绝。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 显示框同步入口、Morph 阈值清理与材质详情补齐

- 将普通骨骼显示框的“将勾选项选入 Blender”由整行大按钮收纳为选择工具栏末尾的 `RESTRICT_SELECT_OFF` 小图标；作用域与既有行为不变，仍只同步当前显示框中已勾选且有效的骨骼，表情框不显示该入口。
- Morph 编辑器 Vertex Tab 新增与 Velo Tools 同语义、同默认值的“形态键清理阈值”（默认 `0.000100 m`）。执行“清理”时，先逐 Mesh 计算勾选 Vertex Morph 的 ShapeKey 相对 Basis 的最大局部空间欧氏位移；不超过阈值的 ShapeKey 会被移除，只有当所有模型 Mesh 均不再保留同名有效 ShapeKey 时才继续删除空 Morph 元数据，避免局部空键误删仍有实际变形的 Morph。
- MMD 查看器 Material Tab 的活动材质详情区补齐“MMD 纹理”和“MMD 材质”两块内嵌面板，覆盖主纹理、球体纹理、Toon 纹理、MMD 名称/ID/注释、颜色、阴影和描边参数。纹理增删通过显式材质名操作，不依赖 Properties 编辑器当前活动材质，避免查看器列表活动行与 Blender 活动物体不一致时改错材质。
- 关键文件为 `mmd_station/mmd_display_frame.py`、`mmd_station/mmd_morph_editor.py`、`mmd_station/mmd_physics.py` 与 `tests/mmd_morph_editor_regression.py`。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`、`MMD_MORPH_EDITOR_REGRESSION_OK`、`MMD_MATERIAL_ORDER_REGRESSION_OK` 与 `MMD_ORDERING_USER_CONTROL_REGRESSION_OK`；`py_compile`、`git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push；本轮未进行人工 GUI 视觉验收。

## 2026-08-28 - V0.1.8 显示枠骨骼跳转与勾选同步

- 普通骨骼显示枠的每个 `BONE` 显示项行右侧新增与 MMD 查看器相同的 `RESTRICT_SELECT_OFF` 跳转按钮，并直接复用 `surface_proxy.select_mmd_item`：单击切入对应 Armature 的 Pose Mode 并独选该骨骼，按住 Shift 单击可扩展选择。表情枠以及 Morph 显示项不显示该骨骼跳转入口。
- 普通显示枠新增“将勾选项选入 Blender”，把当前枠内已勾选且仍有效的骨骼同步为 Blender Pose Mode 选择，并将最后一根有效骨骼设为活动骨骼；失效引用会被跳过，全部失效时提示先执行清理。`tests/mmd_display_frame_regression.py` 覆盖双骨骼勾选同步、模式切换与活动选择。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 显示枠失效项目清理

- 在当前显示枠的显示项选择工具条末尾新增“清理”按钮，批量移除因骨骼或 Morph 改名/删除而找不到真实目标的残余显示项。清理仅作用于当前显示枠的失效引用，不删除 Armature Bone、Morph 定义或任何仍可解析的显示项；若模型 Armature 本身不可用则拒绝清理，避免把全部 Bone 引用误判为残余。
- `tests/mmd_display_frame_regression.py` 覆盖失效 Bone、失效 Morph 与有效 Bone 保留。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 显示枠区间选组补齐

- 补齐显示枠编辑器首版遗漏的“区间选组”：显示枠列表与当前显示项列表的选择工具条现在都与 Morph 编辑器一致，在“全选 / 全不选 / 反选”后提供“区间选组”，以首尾两个已勾选项为端点补选中间全部项目；不足两个端点时明确提示且不改动选择。
- `tests/mmd_display_frame_regression.py` 同时覆盖显示枠和显示项的区间补选。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 PMX 显示枠编辑器与智能整理

- MMD Station 新增独立“显示枠”功能页，直接编辑 `mmd_tools` 原生 `display_item_frames`，提供显示枠日文名/英文名同屏编辑、特殊枠锁定、显示项详情编辑，以及显示枠与显示项两级复选框、加减、稳定块排序、全选/全不选/反选；普通显示枠的加号可把当前 Armature 在 Edit/Pose Mode 中所选骨骼批量写入，表情枠则接收 Morph 编辑器已勾选项。
- 新增“智能补充未收录的可见骨骼”：只向当前普通显示枠追加尚未出现在任何显示枠中的骨骼，保持 Armature 顺序，并排除 `Bone.hide` 或仅属于不可见 Bone Collection 的骨骼。新增“智能重排序表情枠”：只收录存在详情行/实际 ShapeKey 或 UV Vertex Group 的 Morph，按 Group → Material → UV → Bone → Vertex 重建表情枠；空 Morph 定义本身不删除，仍可保留作分段。
- 关键文件为 `mmd_station/mmd_display_frame.py`、`mmd_station/__init__.py` 与 `tests/mmd_display_frame_regression.py`；未修改 `mmd_tools` PMX 导入/导出核心，导入导出仍直接消费同一原生数据。Blender 4.4.3 focused regression 输出 `MMD_DISPLAY_FRAME_REGRESSION_OK`，既有 Morph 回归单进程重跑输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，真实 Blender 4.4 Junction 装载输出 `MMD_STATION_REAL_ADDON_SMOKE_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 `_M` 父子骨链代理恢复误拦截修复

- 修复 MMD 查看器从勾选骨骼恢复代理时，把 `Bone_Piao130_M -> Bone_Piao131_M` 这类明确父子骨链误判为“主体名称不一致”的问题。根因是中心后缀 `_M` 未被名称解析器识别，导致末尾编号没有被剥离；现在 `_M` 按无左右侧的中心后缀处理。
- 非旧式命名的代理恢复现在先以真实 Armature 父子拓扑拆分骨链，代理前缀只从每条独立骨链的根骨骼推导。因此同一条已确认连续的父子链不再因子骨骼名称解析差异被拒绝；多条互不连接的骨链仍需具有兼容主体名称，防止把无关主体误合成一个代理。
- `tests/proxy_creation_no_overwrite_smoke.py` 新增 `_M` 前缀解析和 `Bone_Piao130_M -> Bone_Piao131_M` 实际父子链创建回归。Blender 4.4.3 headless 输出 `PROXY_CREATION_NO_OVERWRITE_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 的源码 Junction 已直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 “稳定中长裙”实测参数同步

- 按真实裙摆物理验收结果更新内置“稳定中长裙”预设：刚体深度由 `0.10` 补间到 `0.40`，质量由 `12.00` 补间到 `1.00`，移动阻尼由 `0.99` 补间到 `0.9999`，旋转阻尼由 `0.9999` 补间到 `0.99`，摩擦起始值改为 `0.00`；盒体、刚体类型、碰撞组与屏蔽组保持既有设置。
- 纵 Joint 的移动/旋转限制及移动弹簧统一归零并关闭补间，但按用户要求保留旋转弹簧 `12/5/5 -> 4/2/2` 三轴补间，以兼容可能依赖该组参数的特殊情况。横 Joint 保持旋转限制与旋转弹簧设置，移动限制仍归零；按面板实测数据保留未启用补间的末端 Y 移动弹簧值 `40.00`。
- `tests/headless_smoke.py` 已同步精确预设断言。Blender 4.4.3 focused regression 输出 `STABLE_LONG_SKIRT_PRESET_FOCUSED_OK`，`py_compile` 与 `git diff --check` 通过；完整 `headless_smoke.py` 已通过本轮全部预设断言，随后在既有的骨骼名称修复断言（第 2204 行）失败，该失败不在本轮预设改动路径内，未扩张范围处理。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 Vertex Morph 刷新与真实 ShapeKey 删除

- 修正 Morph 编辑器“刷新”只重建面板缓存、不会从模型恢复缺失顶点 Morph 的问题。刷新现在扫描当前 MMD Root 的实际模型 Mesh ShapeKeys，按 `mmd_tools` 规则跳过 Basis 与 `mmd_` 内部键，并为面板中不存在的 ShapeKey 补建同名 Vertex Morph；Root 下的 `.placeholder` 不属于模型 Mesh，因此其中仅作为运行时滑块的孤立键不会被误补回面板。
- 顶点 Tab 的减号现在在删除 Vertex Morph 元数据前，同步移除当前勾选项（无勾选时为活动项）在全部模型 Mesh 及 `.placeholder` 中的同名 ShapeKey；其它 Morph Tab 的删除语义保持不变。`tests/mmd_morph_editor_regression.py` 覆盖双 Mesh 恢复、`.placeholder` 排除、无勾选活动项删除及实际/代理 ShapeKey 一并移除。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，真实 Blender 4.4 使用源码 Junction，未打包 ZIP、未 push。

## 2026-08-28 - V0.1.8 全局活动项快捷移动

- 统一 MMD Station 的列表移动规则：Morph 主列表、Morph 详情列表及 MMD 查看器的“置顶 / 上移 / 下移 / 置底”在没有任何勾选项时，直接作用于蓝色活动项；存在勾选项时仍按原有稳定块逻辑移动全部勾选项。三处悬停说明同步标明未勾选回退行为。
- 三处最后两个“插入活动项前 / 后”保持原边界，仍必须至少显式勾选一个项目作为待移动块，不会把活动项本身当作隐式待移动项。`tests/mmd_morph_editor_regression.py` 覆盖 Morph 主列表与详情列表的四向回退及锚点拒绝；`tests/mmd_ordering_user_control_regression.py` 覆盖 MMD 查看器的通用排序规则。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK` 与 `MMD_ORDERING_USER_CONTROL_REGRESSION_OK`，`py_compile` 和 `git diff --check` 通过。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 Group Morph 失效详情参与清理

- 扩展 Morph 编辑器“清理”的 Group Morph 判定：详情行引用的目标 Morph 已从其它 Tab 删除、并在详情列表显示三角感叹号时，该行不再算作有效详情；已勾选 Group Morph 的全部详情均失效时会被清理。混合包含有效引用与失效引用的 Group Morph 仍整体保留，避免因单条坏引用误删仍有用途的群组。
- `tests/mmd_morph_editor_regression.py` 新增“Vertex Morph 先清理后 Group 引用变为失效”的顺序回归，并覆盖全失效 Group 可清理、有效与失效混合 Group 保留。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`；`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 Morph 当前 Tab 空详情清理

- Morph 编辑器的材质、UV、骨骼、顶点、群组五个 Tab 在勾选操作行统一新增“清理”按钮；操作范围严格限定为当前 Tab 的已勾选项，只移除详情为空的 Morph，不再像普通删除按钮那样在无勾选时回退删除活动行。有详情的勾选项保持不变：材质/骨骼/群组按 offset 行判断，顶点按模型中的同名 ShapeKey 判断，UV 同时支持 offset 数据与 `VERTEX_GROUP` 模式下的对应 UV Vertex Group。
- `tests/mmd_morph_editor_regression.py` 新增五个 Tab 的空项清理、后续 Tab 不被提前波及、有详情项保留、无勾选及无空项拒绝执行的回归覆盖。Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`；`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 中线 `_M` 刚体参与镜像 Joint

- 修复“创建镜像 Joint / 同步镜像 Joint”在一端为中线 `_M` 刚体时直接计为跳过的问题。`_M` 仍保留为普通无左右名称的镜像副本标记；但当该刚体确实位于骨架局部 X 中线时，Joint 镜像端点解析现在允许左右两侧共享它，不再因为 `_source_side == "M"` 错误拒绝已有的另一侧端点。
- `tests/mirror_underscore_suffix_regression.py` 新增中线 `_M` 可共享、非中线 `_M` 不可误共享的边界回归。Blender 4.4.3 focused regression 输出 `MIRROR_UNDERSCORE_SUFFIX_REGRESSION_OK`；另以 `D:\MMD\模型\Alicia\鳴潮-達尼婭\達尼婭\24.blend` 只读载入并在内存中验证 `左Bone_Piao210`：创建得到右侧 Joint，随后同步成功，两个阶段均 `skipped=0`，未保存测试工程。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 单目标 Material Morph 预设免勾选

- 调整 Morph 编辑器材质详情中的“预设：隐藏 / 预设：显示”：当前 Material Morph 只有一个目标时，即使详情行未勾选也会直接对唯一目标应用预设；有两个或以上目标时仍必须至少勾选一行，未勾选会保持原警告并取消操作。按钮悬停说明同步明确单目标与多目标边界。
- `tests/mmd_morph_editor_regression.py` 新增单目标未勾选时隐藏、显示两个预设均成功，以及双目标全部未勾选时仍拒绝执行的回归覆盖；Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`，`py_compile` 与 `git diff --check` 通过。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 ??? MMD ?????????

- ???? Tab ? MMD ????????????????????? `_create_proxy_mesh()`????? Mesh ??????????? `MMD Station Proxies` Collection???????????? Armature ?????? Armature ????? Collection??? MMD Armature ????
- ????????????????????????? Joint????????? Joint???????? MMD Root ?? Collection?`rigidbodies` / `joints` ?? Empty ??????? `collection_organization.py` ???? Collection ????? `mmd_tools` ?????? Collection ??????????? MMD Root ??
- ?? `tests/collection_organization_regression.py`?? MMD Root Collection ????? Collection ?????????????????????????????????? `COLLECTION_ORGANIZATION_REGRESSION_OK`?`tests/proxy_creation_no_overwrite_smoke.py` ????????? Collection ????? `PROXY_CREATION_NO_OVERWRITE_OK`?`py_compile` ? `git diff --check` ??????? `headless_smoke.py` ???????????????????????????? `KeyError`?`bone_physics_creator_smoke.py` ????????????????????????? V0.1.8??? Junction ???????? ZIP?? push?

## 2026-08-28 - V0.1.8 Morph 改名面板闪烁与顺序保护

- 修复在 Morph 编辑器列表或详情区改名时整个插件内容消失一帧再刷新的问题。旧 `draw_morph_editor()` 把名称缓存或“表情”Display Frame 的短暂过期与 Morph 增删等结构失效混为一类，统一显示“正在读取 Morph…”并提前结束绘制；现在会独立验证稳定 UID、类型和数量结构，仅名称过期时继续完整绘制，后台 timer 再同步名称，因此文本编辑期间不再撤掉面板。
- 名称刷新路径不再先依据含旧名称的 Display Frame 重建状态顺序，而是保留现有稳定 UID 顺序、更新 `morph_name` 后再同步各类型 Collection 与“表情”Display Frame，避免改名项被暂时当成新 Morph 并漂到末尾。真正的 Morph 增删、UID 缺失或类型结构变化仍保留“正在读取 Morph…”保护。`tests/mmd_morph_editor_regression.py` 新增改名前后结构可绘制、UID 顺序不变、材质 Collection 位置不变与 Display Frame 名称同步回归；Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

## 2026-08-28 - V0.1.8 Group Morph 收集其它 Tab 勾选项

- Group Morph 详情区域的 `全选 / 全不选 / 反选` 下方新增“将其它 Tab 勾选 Morph 加入当前组”。按钮读取材质、UV、骨骼、顶点四个 Tab 中当前已勾选的 Morph，按编辑器状态顺序批量加入当前活动 Group Morph，每个新 offset 的默认权重为 `1.0`；Group Tab 自身不参与收集，避免引入 Group 嵌套和循环。
- 已存在于当前组内的相同 `morph_type + name` 自动跳过，防止重复叠加；新块插入当前活动详情行下方并激活第一条新增项。无勾选项或勾选项已全部存在时取消并给出明确提示。`tests/mmd_morph_editor_regression.py` 覆盖四类跨 Tab 收集、默认权重、重复去重及二次调用拒绝；Blender 4.4.3 focused regression 输出 `MMD_MORPH_EDITOR_REGRESSION_OK`。版本保持 V0.1.8，源码 Junction 直接生效，不打包 ZIP、不 push。

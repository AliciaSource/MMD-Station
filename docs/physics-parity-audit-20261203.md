# 物理解算 DLL 对齐证据审计（2026-12-03）

只读审计，未运行 MMD 或 PMX 编辑器，未修改任何文件。`R` 指仓库根目录。
【实】= 在文件或二进制里核实过；【记】= 只在日志里有记载。

**结论：** 对真实程序的通过记录只有一条：MMD 目标、一个模型、一个 Bullet 步，而且用的是已经不再发布的 DLL。PMX 编辑器方向没有可复现的证据。现在发布的 abi6 DLL 用的编译器与该结论依赖的编译器不同，且从未与任何一个目标程序比对过。

## 1. 两个 crate 实际实现了什么

**共同点【实】**
- 都内置 `mmd-anim-physics-bullet 0.4.1` 与 Bullet 2.75，单精度，`BT_USE_SSE`，x64。
- 固定步长 1/60（`native/mmd_physics_solver/src/lib.rs:524`、`native/mmd_physics_solver_mmd/src/lib.rs:680`）；最大子步默认 10，范围 1–32（`mmd_station/physics_preview/ui.py:289-295`）；求解迭代 10 次。
- Bullet 默认参数未改：ERP 0.2、ERP2 0.1、CFM 0、不用 split impulse、warm start 0.85；碰撞边距 0.04。
- 关闭休眠，`m_additionalDamping=false`；重力为宿主值乘 10；地面是 `btStaticPlaneShape`，分组 0x8000。
- Joint 用 `btGeneric6DofSpringConstraint(a,b,frameA,frameB,true)`，`addConstraint(c,false)`。0 型刚体质量为 0 并带 `CF_KINEMATIC_OBJECT`。

**PMX 目标【实】**（`native/mmd_physics_solver/vendor/mmd-anim-physics-bullet/native/mmd_bullet_api.cpp`）
- 世界：`btSoftRigidDynamicsWorld` + `btSoftBodyRigidBodyCollisionConfiguration` + `btDbvtBroadphase`；缩放 12.5。
- 特殊处理：手写 box 惯性；sin/cos 取自运行时加载的 `msvcr100.dll`；Z 向线性刚度写到轴 1；角弹簧始终启用；始终调用 `setEquilibriumPoint()`。
- `build.ps1:79-97` 固定 VS2013 RTM `cl 18.00.21005.1`，`/fp:fast /GL`，LTCG。

**MMD 目标【实】**（`native/mmd_physics_solver_mmd` 下同名文件）
- Bullet 源码与 PMX 目标的那份有 22 个文件不同。来源记录自相矛盾：`MMD_SOURCE_REVISION.txt` 写 `3da9c832`，vendor 的 `README.md` 写 `f919baf0`。
- 世界：`btDiscreteDynamicsWorld` + `bt32BitAxisSweep3`（±10000）。该 crate 的 `README.md:12` 写的是 `btDbvtBroadphase`，与代码不符。
- 地面反弹 0.88；初始调用一次 `stepSimulation(0,10,1/60)`；缩放 1.0。
- 只有刚度大于 0 才启用弹簧，有弹簧才设平衡点；Joint 坐标系与骨骼跟随旋转通过运行时加载的 `d3dx9_43.dll` 计算。
- `build.ps1:75-97` 固定 VC10 SP1 `cl 16.00.40219.01`，`/fp:fast /Ox`。

**证据之后步进方式改过【实】：** 提交 `d05a91f`（2026-08-31）起，两个 `step()` 循环都改成每个子步各调一次 `stepSimulation(step,1,1/60)`，每次之前把所有骨骼跟随刚体设为缓存目标的 nlerp 加归一化结果。`DEV_LOG.md` 把这记为有意改动。

## 2. 对照证据

下列测试都不在 `tests/run_blender_matrix.py` 的默认清单里，全部是手动项。

| 测试 | 比对对象 | 判定 | 状态 |
|---|---|---|---|
| `tests/mmd_raw_core_parity.py` | 真实 MMD 9.32 x64，对注入的隐藏 MMD 的 `stepSimulation` 做虚表钩子 | float32 逐位，339 个刚体，**一步** | 首次 165/339 失败；后来 339/339、4068/4068 通过 |
| `tests/rossi_four_way_bone_parity.py` | 经 MMDBridge 取真实 MMD 的骨骼矩阵，第 0–4 帧，680 根骨 | 逐位 | MMD IK + MMD DLL 为 346–349/680；mmd_tools + MMD DLL 为 6/680 |
| `mmd_runtime_physics_oracle.py`、`mmd_runtime_bone_oracle.py` | 外部 `--oracle` 文件 | 逐位 | 仓库里没有 oracle 文件，没有通过记录 |
| `pmx_runtime_bone_parity.py` | PMX DLL 与自己（两条适配路径） | 逐位 | 通过，但不涉及 PMX 编辑器数据 |
| `pmx_physics_reader_regression.py` | mmd_tools 的 PMX 解析 | 字段相等 | 不是物理测试 |
| `mmd_tools_root_motion_metric.py` | 外部 oracle | 只打印误差，无断言 | — |

唯一一次真实通过的细节【实】：
- 模型与动作：`Rossi Ver1.0.pmx` + `m7_teo_0918.vmd`。轨迹还在：`_archive/headless-validation-runs/mmd-raw-core-parity-20260818/rossi_mmd_raw_trace_constraints.bin`。
- 这个 oracle 是受控的：钩子在被比较的那一步之前移除并重新加入全部刚体，恢复保存的初始状态。
- 通过记录对应 DLL 的 SHA256 是 `12EA03E1…`，见 `mmd-raw-core-parity-fixed-20260818/summary.json`。
- 这个测试今天按原样跑不了：它钩的是 `mmd_physics_solver_mmd.dll`，而 `ffi.py` 加载的是 `..._mmd_abi6.dll`。

四方比对【实】（`rossi-four-way-bit-parity-20260818/summary.json`）：MMD 与自己的第二次运行只有 670–673/680 相等；插件最好组合的最大分量误差 1.88；`"confirmed_end_to_end_combinations": 0`。

PMX 对 PmxNLib 只有日志记载【记】：历史日志（`git show 249193a:DEV_LOG.md`）声称 120 帧的原始 `btTransform` 字节完全相同（Rossi、達妮婭、Laevatain），用的是一次性 harness。harness 和轨迹不在仓库、Git 历史和 `_archive` 里，这些日志条目也已被轮替出当前 `DEV_LOG.md`。

项目自己写下的保留意见【实】：
- `docs/blender-compatibility-validation.md`：依赖外部 MMD oracle 的诊断「未执行」；`mmd_raw_core_parity`「不作为本轮 ABI6 兼容验收」。
- `mmd_station/physics_preview/README.md`：「不能把视觉近似写成已证明的逐帧一致」。
- 面向用户的最强表述仍在：`ui.py:285`「使用已与 PmxNLib 2.5 对齐的 DLL」。

## 3. 本机上的目标程序【实】

- `D:\MMD\MikuMikuDance_v932x64\MikuMikuDance.exe`：x64 原生，Ver.9.32。Bullet 链接在 exe 内部（字符串 "Bullet Physics Library Ver.2.75"，RTTI 有 `btDiscreteDynamicsWorld`、`bt32BitAxisSweep3`、`btGeneric6DofSpringConstraint`）。导入 `MSVCR90.dll`。该目录下的 `d3d9.dll` 与 58 KB 的 `d3dx9_43.dll` 是 MMDBridge 的代理。
- 其它 x64 MMD 副本：`D:\MMD\MikuMikuDance\MikuMikudance.exe`、`D:\MMD\MikuMikuDance\MikuMikuBridge*\MikuMikuDance.exe`。
- PMX 编辑器 0.2.5.4 在 `D:\MMD\PE\PE0254`。物理在 `Lib\System\x64\PmxNLib.dll`（x64 混合模式 C++/CLI），RTTI 有 `btSoftRigidDynamicsWorld`、`btGeneric6DofSpringConstraint`，没有 Bullet 版本字符串。x86 版是另一份构建，从未比对过。

## 4. 缺口

1. **发布的二进制不是被测的那一个【实】。** 通过的 DLL 只存在于 Git 的 `249193a`。v1.0.1–v1.0.3 发布的 MMD 目标是 `E84D2660…`、PMX 目标是 `7571AB5D…`，Rich 头里没有 VC10 SP1 或 VS2013 RTM 的目标文件，C++ 目标是 MSVC 14.44。日志自己测过只换编译器就从 339 降到 310，也写过「发布前必须重建」，但没有提交过重建。
2. **证据之后源码改过【实】。** 通过记录之后有四次原生提交，包括第 1 节的步进改动，没有重跑对照。
3. **范围。** 只比了一个模型、从钩子复位状态起的一步。多步轨迹、速度、接触持续、多子步帧都没和 MMD 比过。端到端是 349/680。
4. **MMD 自身不可逐位重复**（670–673/680），端到端的 bit 级结论没有固定参照。
5. **PMX 方向没有可复现证据。** 另外 `PmxNLib.dll` x64 的链接器是 VS2013 Update 5（40629），构建脚本却以「PmxNLib 是 RTM」为由固定 21005。PmxNLib 内 Bullet 的修订版本未核实。
6. **x87 与 SSE 不是问题所在。** 被比的两个原程序都是 x64。
7. **宿主解析的运行库。** 结果依赖宿主进程解析到哪一份 `msvcr100.dll` 和 `d3dx9_43.dll`，而 MMD 用的是 `MSVCR90.dll` 的数学函数。

## 5. 追加实测（2026-12-03 当日，Blender 4.4.3）

用 `tests/mmd_raw_multistep_parity.py` 把归档的 MMD 轨迹里全部 20 个正步长调用逐个重放，每步比较 339 个刚体的 12 个变换浮点。【实】

| 被测 DLL | 构建方式 | 起始状态相同 | 第 1 步后相同 | 之后各步 |
|---|---|---:|---:|---|
| `12EA03E1…`（提交 `249193a`），装采集钩子 | VC10 SP1，单次 `stepSimulation` | 339 / 339 | **339 / 339** | 44 / 339 |
| 同上，不装钩子 | 同上 | 339 / 339 | 165 / 339 | 44 / 339 |
| 当前源码加原始步进入口，装钩子 | 现用 MSVC 14.4x，`/fp:fast /Ox` | 310 / 339 | 46 / 339（最大误差 0.43） | 44 / 339 |
| 发布的 abi6（`E84D2660…`） | 现用 MSVC | 339 / 339 | 0 / 339 | 无法用此测试判定 |
| **重建的 abi6（`2239056B…`）**，装钩子 | VC10 SP1 `16.00.40219.01`，当前源码 | 339 / 339 | **339 / 339**（4068 / 4068 个浮点） | 44 / 339 |
| 同上，不装钩子 | 同上 | 339 / 339 | 165 / 339 | 44 / 339 |

结论：

1. **历史上那一次通过可以复现，但只在「受控」条件下。** 采集钩子在第一步之前把 MMD 世界里的刚体全部移除再按序加回；被测 DLL 也要挂同一个钩子做同样的事，两边的 broadphase 才同序。不挂钩子只有 165 / 339。这说明自然状态下两边 broadphase 的插入顺序是否一致，从未被验证。
2. **用现用编译器构建就不是 bit 级。** 同一份源码换成现用 MSVC，起始状态就有 29 个刚体不同，一步之后只剩 46 / 339。发布的 abi6 正是用现用编译器构建的。
3. **发布的 abi6 没法用原始轨迹测试。** `d05a91f` 之后 `step()` 每个子步都用自己缓存的目标覆盖骨骼跟随刚体，测试通过 `set_body_target_basis` 喂进去的 MMD 原始矩阵被覆盖掉，骨骼跟随刚体停在初始位置。为此源码新增了 `mmd_solver_step_raw`（单次 `stepSimulation`，不动骨骼跟随刚体），需要重建 DLL 才可用。
4. **归档轨迹不是一段连续模拟。** 20 个调用里，MMD 在大多数相邻调用之间把全部动态刚体（1 型 257 个、2 型 38 个）的变换改写、速度清零，也就是每帧都在重置物理。第 1 步之后的速度高达每秒 80 个单位，本身就是从复位状态炸开的一步。所以这份轨迹只能证明「从复位状态走一步」，证明不了连续播放。连续播放时 MMD 在两步之间做什么（例如 2 型刚体的位置对齐）仍然未知。
5. **固定工具链曾经丢失，已恢复（见下）。** 以下是丢失时的状况： `build.ps1` 依赖放在 `%TEMP%` 下的 VC10 SP1 与 Windows SDK 7.1 便携目录，两个目录只剩空壳（文件被系统清理）。已安装的 VC10 是 RTM（`16.00.30319.01`），且没有可配套的 Windows SDK 头文件。重建前需要重新取得这两样，并放到不会被清理的位置。

下一步需要的东西：

- VC10 SP1 编译器（`cl 16.00.40219.01`）与 Windows SDK 7.1，存放到固定目录。
- 一段从真实 MMD 连续播放中抓到的轨迹（不触发复位），至少 300 步，含每步前后的刚体变换、速度和骨骼跟随目标。
- 被测 DLL 自然状态（不挂钩子）下的 broadphase 顺序与 MMD 一致性的验证。

### 工具链恢复与重建（同日）

- 经用户同意，从微软下载 `VC-Compiler-KB2519277.exe`（126,890,440 字节，微软签名有效，版本 10.0.40219.303）与 `GRMSDKX_EN_DVD.iso`（598,589,440 字节，SHA1 `9203529F5F70D556A60C37F118A95214E6D10B5A`），只解包不安装，放在 `D:\Tools\mmd-station-toolchains`。
- `build.ps1` 的默认工具链位置从 `%TEMP%` 改为 `MMD_TOOLCHAIN_ROOT`（未设置时 `%LOCALAPPDATA%\mmd-station-toolchains`）。
- 用 VC10 SP1 重建当前源码：14 项原生测试通过；产物 SHA256 `2239056B02995E1C20644134B470207E58312B301E5B52ED39A55724928CA619`，已替换发布目录里的 `mmd_physics_solver_mmd_abi6.dll`。
- 重建后的结果见上表：受控条件下第 1 步 339 / 339 逐位相同，与历史通过版一致，说明现在的源码在固定编译器下保住了单步对齐。
- 仍然未证明的（当时）：自然状态（不挂钩子）下的 broadphase 顺序、连续多步、骨骼跟随刚体目标的逐位来源、PMX 编辑器方向。前两项见下一小节。

### 连续播放轨迹的逐位重放（同日）

抓取与重放的工具：`tests/tools/capture_mmd_raw_trace.py`、`tests/mmd_raw_continuous_parity.py`、`tests/tools/mmd_raw_replay_hook.cpp`。轨迹和清单在 `_archive/parity-oracles/mmd932-rossi-teo-20261203/`。

| 轨迹 | 调用 | 正步长 | 逐位相同的调用 | 最长的「动态刚体零写入」区间 |
|---|---:|---:|---:|---|
| 第一份 | 401 | 376 | 401 | 386 次调用，362 个正步长 |
| 第二份 | 396 | 371 | 396 | 384 次调用，360 个正步长 |

- 比较的量：339 个刚体的世界变换、插值变换、运动状态、线速度、角速度、插值速度、激活状态、碰撞标志，全部逐位。Blender 4.4.3 与 5.2.1 各跑一遍。
- 输入：跟骨刚体每步写入 MMD 的运动状态；动态刚体只在 MMD 自己改写过的调用（未播放时的复位，共 12 / 9 次）写入。播放区间内动态刚体完全由解算器自己演化。
- broadphase：重放侧保持自己的建世界顺序才对得上。旧测试的「第一步前移除并重新加入全部刚体」只适用于同样受控抓取的轨迹；用在自然轨迹上，第 2 次调用只剩 162 / 339。
- 灵敏度：一个输入浮点改动最低一位，测试在该调用报出差异。
- 结论：L1（解算核心）在一个模型、连续 360 步上成立，口径是「同样的输入得到同样的输出」。

**MMD 的驱动方式【实】**（从轨迹读出，是运行时对齐的依据）：

1. 导出时每个 30 帧动作帧走两步，每步 `stepSimulation(1/60, 10, 1/60)`；中间穿插少量 `dt = 0` 的调用。
2. 44 个跟骨刚体的运动状态每一步都变，相邻步的变化量平滑过渡，且不等于前后两步的线性中点。由此推断 MMD 每 1/60 秒对动作求值一次（半帧姿态）；求值公式本身未验证。
3. 跟骨刚体只写运动状态，世界变换、线速度、角速度由 Bullet 的 `saveKinematicState` 得出（实测线速度最大 0.76、角速度最大 0.34）。
4. 未播放时每帧先把 295 个动态刚体复位（速度为 0），再走一步，步长取墙上时钟（实测 0.022、0.023）。
5. 播放区间内 MMD 不改写任何动态刚体。

**与插件现在的差别【实】**：`step` 每个子步对跟骨刚体调用 `set_rigidbody_position`，把世界变换和插值变换的位置一起改成目标，`saveKinematicState` 算出的线速度因此恒为 0（角速度是对的）；子步之间的姿态是上一帧与本帧刚体目标的线性插值，而不是半帧求值；刚体目标由四元数合成，不是 MMD 的矩阵乘法。

**已对齐的一项（同日）**：`step` 改为只写跟骨刚体的运动状态，线速度由 Bullet 算出。原生测试证明 `step` 在 1/60 步长下与「写同一运动状态 + `step_raw`」逐位相同。上面三条差别里剩下后两条。

**端到端量尺【实】**（`tests/mmd_end_to_end_probe.py`，mmd_tools 导入同一模型与动作，按烘焙方式逐帧推进，与第一份轨迹比较刚体位置，MMD 单位）：

| | 改动前 | 改动后 |
|---|---:|---:|
| 动态刚体平均偏差，第 5 / 10 / 20 / 30 帧 | 0.135 / 0.200 / 0.202 / 0.183 | 0.025 / 0.019 / 0.018 / 0.013 |
| 动态刚体偏差中位数，同上 | 0.129 / 0.178 / 0.147 / 0.124 | 0.015 / 0.010 / 0.004 / 0.004 |
| 动态刚体最大偏差（180 帧） | 1.93 | 0.61 |

跟骨刚体位置偏差的中位数是 0.0002，即 Blender 对动作的求值与 MMD 基本一致；例外是 IK 驱动的脚（0.27–0.60）和膝（0.14–0.19），量尺没有启用 MMD IK 矫正。改动后剩余的最大偏差集中在挂在脚上的刚体。mmd_tools 把动作第 0 帧放在 Blender 第 1 帧。

**MMD 自身的可重复性【实】**：两份轨迹来自同一程序、模型、动作，彼此不逐位相同。播放前空闲步的步长取墙上时钟，播放起点的动态状态因此不同（位置最大差 0.009）；挂在物理骨下面的两个跟骨刚体从播放第一步起输入就不同。对齐的区间内，两次运行的动态刚体位置最多相差 0.11（模型高约 20）。端到端比较没有比这更细的固定参照。

### 骨骼求值器与 MMD 姿态来源（同日）

对象：`mmd_bone_solver.dll`（直接读 PMX / VMD 的原生求值器）与 2026-12-03 抓的两份 MMD 播放轨迹、同时导出的骨骼矩阵（`bones.jsonl`）。方法：不经过 Blender，用 ctypes 调求值器，比较 `rigid_matrix` 与轨迹里跟骨刚体的运动状态（12 个 float32 逐位）。

| 求值器的状态 | 整帧步 44 个全对 | 半帧步 44 个全对 | 说明 |
|---|---:|---:|---|
| 原 DLL，按整帧连续求值 | 1 / 181（每帧 38–44，中位 40） | —（中位 4 / 44） | 物理骨下面的 2 个缺物理回灌；右高跟鞋二级 IK 常错 |
| 插值钳制改正 + 每 1/60 秒连续求值 | 137 / 181（除物理骨下的 2 个） | 128 / 180（同左） | |
| 再加上一步物理结果的回灌 | 136 / 181 | 128 / 180 | 合计 264 / 361 步全部逐位相同 |

- 插值钳制的出处：`MikuMikuDance.exe` 的两处关键帧取样（钳制的比较在 RVA `0xcd37b` 与 `0xd1e39`；前一处按整数帧取样、后一处按浮点帧，插值代码相同）。`1 - c*c == 0` 时直接取前一帧；`c > 1.0` 时取 0.999999，`c < -1.0` 时取 -0.999999；其余原样进 `acosf`。这段动作前 181 帧的 11222 个相邻关键帧对里，`1 - c*c == 0` 的 8036 个，`0.999999 < c <= 1` 的 1617 个，`c > 1` 的 725 个，其余 844 个。
- 导出的 `bones.jsonl` 不能直接当整帧的对照：MMD 导出时每帧记下的是当时那一个物理步的姿态，有的帧是整帧、有的帧是前半帧。按时刻对上之后，非物理侧的 349 根骨在抽查的半帧上 346–349 逐位相同，差的 3 根是右高跟鞋（改正之前在动作慢的帧上只有 283–328）。
- MMD 半帧步的求值时刻：对 44 个全不相同的步在 `k/2` 上下各 600 个 float 扫描，唯一能让干净的刚体全部逐位相同的是 `k/2` 的下一个 float。第一份轨迹这样的步是第 241、243、245 步；第二份是第 3、17、19、…、27 步等共 34 步。
- 复位：复位那次调用前，动态刚体的世界变换与「刚体初始矩阵 × 求值器的骨骼矩阵」284 / 295 逐位相同（第二份 282），速度与插值速度为零，插值变换与运动状态保留旧值。
- 暖启动状态：全新解算器 + 复位 + 一步，与 MMD 第 0 帧相比动态刚体 18 / 295 逐位相同，偏差中位数 0.0005；复位前先做 1 / 2 / 3 / 9 / 30 轮「复位 + 一步」：31 / 48 / 58 / 58 / 56 个逐位相同，中位数 2.8e-5 / 1.1e-5 / 9.7e-6 / 6.7e-6 / 6.7e-6。取 8 轮。
- 端到端（插件自己的管线，姿态来源「MMD 原生求值」，Blender 4.4.3 与 5.2.1）：

  | 动态刚体与 MMD 的偏差（MMD 单位，1 = 8 cm；180 帧） | Blender 求值（上一条） | MMD 原生求值 | MMD 自己的两次运行 |
  |---|---:|---:|---:|
  | 各帧偏差中位数的中位数 | 0.0036 | 0.0014 | 0.0016 |
  | 各帧 95 分位的中位数 | 0.054 | 0.018 | 0.020 |
  | 第 0 帧（复位后第一步）的中位数 | — | 0.000007 | 0（288 / 295 逐位相同） |

- 编译器与数学库：见 DEV_LOG 同日条目。VC10 构建与原 VC9 DLL 在 1602 次整帧 / 半帧求值上逐位相同，400 次随机小数时刻里 2 次不同；`msvcr90.dll` 的 `sinf / cosf / acosf / asinf / atan2f` 与 VC10 静态库的在 2002 次求值上结果相同。
- 仍然不同的：右高跟鞋二级 IK（65 步，中位 6e-8，最大 0.010）、腿 D 骨与「足+」（各 7–13 步，最大 0.001）。原因未查。
- 第二份轨迹的逐步结果差得多：361 步里 93 步全部逐位相同（整帧 0 / 181，半帧 93 / 180）。除了上面说的 34 个偏一位的半帧步，物理骨下面的两个跟骨刚体在全部 180 个整帧步上都不同（第一份只有 3 步），偏差 95 分位 0.00015、最大 0.056。把回灌改成早一步或晚一步都解释不了，原因未查。两份轨迹出自同一套抓取脚本。
- 以上逐步数字由 `tests/mmd_bone_evaluator_parity.py` 给出（不需要 Blender）：`python tests/mmd_bone_evaluator_parity.py --trace <mmd_trace.bin> --model <pmx> --motion <vmd>`。

### PMX 编辑器（PmxNLib）解算核心与工具链（同日）

- 对照对象：`D:\MMD\PE\PE0254\Lib\System\x64\PmxNLib.dll`（PMX Editor 0.2.5.4）。物理类是 `PmxPhysicsClass.PmxPhysics`（内部类，对 `PmxEditorLib`、`VmdViewLib` 可见），编辑器通过 `PmxEditor.TransformPhysics` 使用它。
- 编辑器的用法（IL 读出）：`ReconstructPhysics` 建 `PmxPhysics(-262243776)` 并设重力（方向 × 强度 × 10，默认强度 9.81）；`SetObject` 写刚体 65 字节、Joint 109 字节一条的缓冲并 `SetObjects`，读回初始矩阵，最后 `Step(1)`；变形视图每拍 `SetBodyTransform(只对 0 型)` → `Step(1)`，显示帧率低于 60 时再 `Step(1)` → `PullFarBodys` → `UpdateBoneTransform` → `FitBodyToBone`。
- 录制工具与重放测试：`tests/tools/capture_pmxeditor_trace.py`（独立桌面）+ `.ps1`，`tests/pmx_editor_core_parity.py`。

| 轨迹（Rossi Ver1.0，339 刚体 / 471 Joint） | 步数 | 全部 339 个刚体逐位相同的步数 |
|---|---:|---:|
| 跟骨刚体整体摆动，每拍一步 | 241 | 241 |
| 同上，每拍两步（编辑器低于 60 帧显示时的节奏） | 361 | 361 |
| 静止 | 301 | 301 |

- 判定是每个刚体的 3×3 基与原点共 12 个 float32 逐位相等，不经过四元数。
- 通过的条件：DLL 用 VS2013 RTM（`cl 18.00.21005.1`，`/fp:fast /GL`，同版链接器 LTCG）构建；数值直接取自 PMX 文件；跟骨刚体只写运动状态。按原先的整体传送写法，第一拍起 295 个动态刚体全部不同。
- 经 Blender 导入后的输入与文件不同（创建时 205 / 339 逐位相同；角阻尼被 Blender 截到 1），所以这里证明的是核心，不是「Blender 里看到的等于 PMX 编辑器里看到的」。
- 骨骼求值器换回 VC9（`cl 15.00.30729.01`）：对 MMD 轨迹的结果不变；VC9 与 VC10 两种构建在 1602 次整帧 / 半帧求值上逐位相同，2000 个随机小数时刻里 9 次不同。
- 安装包来源与哈希见 DEV_LOG 同日条目。

### PMX 编辑器宿主一侧：以导出的 PMX 为准（同日）

- 口径（用户定）：参照物是 Blender 导出的 PMX，也就是之后在 PMX Editor 里实际打开的文件。于是「导入会改数值」不再算差异：被 Blender 截断的角阻尼在导出文件里也是截断后的值。
- 编辑器的做法读自它自己的代码：
  - 动作视图 `VMDViewForm`（IL）：开播时复位（全部刚体放到「初始矩阵 × 蒙皮矩阵」→ `NormalizeJoint` → 清运动 → 一次走 5 步）；每拍写 0 型刚体 → 走一步，30 帧时再走一步 → `PullFarBodys` → 回写骨骼 → `FitBodyToBone`。`FitBodyToBone` 只修骨骼位置，不动刚体。
  - `PmxNLib.dll`（机器码）：`Step(n)` = `stepSimulation(n × dt, 10, dt)`；`SetData1` = 运动状态取矩阵、世界变换从运动状态读回、速度清零；`SetData1C` = 速度与插值速度清零、插值变换取世界变换、受力清零；`NormalizeJoint` 只重算 Joint 缓存的坐标系，对步进无影响。
  - `PullFarBodys` 里的向量运算是 SlimDX 的，平方和在 double 里求；按单精度求时拉回那一拍差最后一位。
- 插件一侧：`pmx_export.py` 用 mmd_tools 导出器的同一套运算取数值与顺序，`pmx_editor_host.py` 是上面的顺序，驱动方式「PMX Editor 动作视图」把两者接进预览与烘焙。
- 两层对照，判定都是每个刚体 12 个 float32 逐位相等：

| 对照 | 条件 | 比较次数 | 全部 339 个刚体逐位相同 | 拉回次数（编辑器 / 插件） |
|---|---|---:|---:|---:|
| 宿主序列（`pmx_editor_host_parity.py`，原始 PMX，纯 Python） | 每拍两步 240 拍，第 120 拍跳 40 单位 | 243 | 243 | 290 / 290 |
| 同上 | 每拍一步 300 拍，第 150 拍跳 | 303 | 303 | 285 / 285 |
| 经 Blender 的整链（`pmx_editor_export_parity.py`，mmd_tools 导出的 PMX，Teo 动作），4.4.3 | 30 帧 180 帧，第 90 帧骨架对象跳 40 单位 | 182 | 182 | 287 / 287 |
| 同上，5.2.1 | 同上 | 182 | 182 | 287 / 287 |
| 同上，4.4.3 | 60 帧 240 帧，不跳 | 242 | 242 | 0 / 0 |

- 整链对照里，插件算出的刚体与 Joint 字段和导出文件逐字段逐位比较，0 处不同；刚体顺序与文件一致。对照前先开着「显示刚体运动」跑过一遍预览再停，世界仍与文件逐位一致（靠的是停止时把刚体对象放回原值，原先的写回会让数值漂最后一位）。
- 这一层证明的是：同样的骨骼姿态进去，Blender 里的刚体与「PMX Editor 的物理库读导出文件」的刚体逐位相同。骨骼姿态本身是 Blender 求的，编辑器自己的动作求值（IK、付与、物理前后两段）没有复现；编辑器循环播放第二遍（只复位不重建世界）也没有对照。

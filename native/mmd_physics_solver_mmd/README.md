# MMD 9.32 x64 Physics Solver DLL

这是独立的 MMD 本体对齐分支，输出 `mmd_physics_solver_mmd_abi6.dll`。它不覆盖
`native/mmd_physics_solver/` 或 PMX Editor 对齐 DLL。

## 已确认的 MMD 9.32 x64 native 路径

- Bullet 2.75 快照：upstream commit `3da9c832aef0eea74ecc8221d834e9a879f43a43`（2009-09-16）。
- 该 revision 由 MMD 的 `STATIC_PLANE_PROXYTYPE == 26` 直接确认；下一提交
  `f65e829ca08c0856d1923e7008e2663486949493` 新增两个 2D shape type，使其变为 28，
  因而此前使用的后期 Bullet 2.75 source tree 并不匹配 MMD。
- `btDefaultCollisionConfiguration`、`btDiscreteDynamicsWorld`、`bt32BitAxisSweep3`、
  `btSequentialImpulseConstraintSolver` 及其默认 `btContactSolverInfo` 与 MMD 一致。
- MMD Joint 线性弹簧 Z 分量映射到 Bullet Z，不采用 PmxNLib 的 Z/Y 特殊映射。
- native C++ 固定使用 Visual C++ 2010 SP1 `cl.exe 16.00.40219.01`、`/fp:fast /Ox`。
- C ABI 版本为 6，与 Blender host adapter 保持一致，并提供刚体动态状态快照与修复引导。

源码 revision 证据另见：

`vendor/mmd-anim-physics-bullet/vendor/bullet-2.75/MMD_SOURCE_REVISION.txt`

## Raw bit parity 验证口径

`tests/mmd_raw_core_parity.py` 直接挂接双方的
`btDiscreteDynamicsWorld::stepSimulation`。Rossi 完整物理在以下输入完全一致时，
首个 clean positive step 的 339 个模型刚体全部通过：

- body / shape / constraint payload；
- ground + 339 bodies 的完整 pre-step state；
- broadphase body remove/reinsert 顺序与 handle 分配；
- pair 拓扑、solver configuration、timestep 与调用顺序。

验证结果为 `339/339` rigid-body transforms、`4068/4068` float32 components 逐 bit
相同，最大误差为 `0`。这个结论只证明 raw Bullet core；不把 Blender 骨架适配器或
MMD 每次播放产生的宿主层差异算作 native core parity。

## 连续播放轨迹的重放

`tests/mmd_raw_continuous_parity.py` 把 `tests/tools/capture_mmd_raw_trace.py` 抓到的
MMD 播放轨迹逐次调用重放：跟骨刚体每步写入 MMD 的运动状态，动态刚体只在 MMD 自己
改写过的调用写入。这里不重排 broadphase，两边都用各自建世界时的顺序。

Rossi + 一段 6 秒动作的两份轨迹：401 / 401 与 396 / 396 次调用逐位相同，各有连续
360 步以上动态刚体完全由解算器自己演化；世界变换、插值变换、运动状态、速度、
激活状态、碰撞标志都在比较之内。

## 跟骨刚体的驱动

`step` 对跟骨刚体只写运动状态（位置与旋转），世界变换与线速度、角速度由 Bullet 在
下一步的 `saveKinematicState` 里得出，这是 MMD 自己的做法。原生测试
`step_equals_the_raw_call_given_the_same_motion_states` 保证它与
`set_body_target_basis` + `step_raw` 逐位相同。复位与显式摆放仍用传送接口。

## 复位

`mmd_solver_reset_body_basis` 把任意模式的刚体放到给定矩阵并清零速度：世界变换、插值变换、运动状态设为该矩阵，线速度、角速度、插值速度与受力清零，broadphase 留给下一步更新。这是 MMD 复位物理时对动态刚体做的事（从播放轨迹读出）。它不改 `step` 用来插值的目标；调用它的一方用 `set_body_target_basis` 给跟骨刚体写运动状态，用 `step_raw` 推进。插件的「MMD 原生求值」姿态来源走的就是这一组入口。

## 构建

```powershell
.\build.ps1
```

`build.ps1` 要求（`<工具链根>` 取环境变量 `MMD_TOOLCHAIN_ROOT`，未设置时为
`%LOCALAPPDATA%\mmd-station-toolchains`；不要放在 `%TEMP%`，系统会清理）：

- Visual C++ 2010 SP1 compiler update（`cl 16.00.40219.01`），默认路径：
  `<工具链根>\vc10sp1\Program Files(64)\Microsoft Visual Studio 10.0`；
- Visual Studio 2010 RTM headers，默认路径：
  `%ProgramFiles(x86)%\Microsoft Visual Studio 10.0`；
- Windows SDK 7.1，默认路径：
  `<工具链根>\winsdk71\Program Files\Microsoft SDKs\Windows\v7.1`；
- 当前稳定版 Rust / Cargo 与 Visual Studio build environment。

可分别通过 `MMD_VC10_SP1_ROOT`、`MMD_VC10_ROOT`、`MMD_WINSDK71_ROOT`、
`MMD_VSDEVCMD` 覆盖路径。

取得工具链（只解包，不安装）：

1. 从微软下载 `VC-Compiler-KB2519277.exe`（126,890,440 字节，微软签名，版本
   10.0.40219.303）和 `GRMSDKX_EN_DVD.iso`（598,589,440 字节，SHA1
   `9203529F5F70D556A60C37F118A95214E6D10B5A`）。
2. `VC-Compiler-KB2519277.exe /x:<临时目录> /q`，再
   `msiexec /a <临时目录>\vc_stdamd64.msi /qn TARGETDIR=<工具链根>\vc10sp1`。
3. 挂载 ISO，
   `msiexec /a <盘符>:\Setup\WinSDKBuild_amd64\WinSDKBuild_amd64.msi /qn TARGETDIR=<工具链根>\winsdk71`。

输出复制到：

`mmd_station\physics_preview\bin\win_amd64\mmd_physics_solver_mmd_abi6.dll`

PMX Editor 版本继续由 `native/mmd_physics_solver/` 构建并输出
`mmd_physics_solver_abi6.dll`。

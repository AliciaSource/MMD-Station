param(
    [string]$Vc10Sp1Root = $env:MMD_VC10_SP1_ROOT,
    [string]$Vc10Root = $env:MMD_VC10_ROOT,
    [string]$WinSdk71Root = $env:MMD_WINSDK71_ROOT
)
$ErrorActionPreference = "Stop"

# Built with the VC10 SP1 compiler pinned for the MMD-target physics solver. The
# Visual C++ 9.0 package this file used before lived under %TEMP% and is gone;
# the two compilers were compared on identical source (see DEV_LOG 2026-12-03).
$root = $PSScriptRoot
$project = Split-Path (Split-Path $root -Parent) -Parent
$dest = Join-Path $project "mmd_station\mmd_ik_runtime\bin\win_amd64"
$toolchainRoot = $env:MMD_TOOLCHAIN_ROOT
if (-not $toolchainRoot) { $toolchainRoot = Join-Path $env:LOCALAPPDATA "mmd-station-toolchains" }
if (-not $Vc10Sp1Root) { $Vc10Sp1Root = Join-Path $toolchainRoot "vc10sp1\Program Files(64)\Microsoft Visual Studio 10.0" }
if (-not $Vc10Root) { $Vc10Root = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio 10.0" }
if (-not $WinSdk71Root) { $WinSdk71Root = Join-Path $toolchainRoot "winsdk71\Program Files\Microsoft SDKs\Windows\v7.1" }
$vc = Join-Path $Vc10Sp1Root "VC"
$bin = Join-Path $vc "bin\amd64"
$cl = Join-Path $bin "cl.exe"
$link = Join-Path $bin "link.exe"
$inc = @((Join-Path $Vc10Root "VC\include"), (Join-Path $WinSdk71Root "Include"))
$libs = @((Join-Path $vc "lib\amd64"), (Join-Path $WinSdk71Root "Lib\x64"))
foreach ($p in @($cl, $link) + $inc + $libs) { if (-not (Test-Path -LiteralPath $p)) { throw "VC10 SP1 input missing: $p" } }
$env:PATH = "$bin;$env:PATH"
$probe = New-Object Diagnostics.ProcessStartInfo $cl
$probe.UseShellExecute = $false
$probe.RedirectStandardOutput = $true
$probe.RedirectStandardError = $true
$process = [Diagnostics.Process]::Start($probe)
$banner = $process.StandardOutput.ReadToEnd() + $process.StandardError.ReadToEnd()
$process.WaitForExit()
if ($banner -notmatch "Version 16\.00\.40219\.01") { throw "Expected VC10 SP1 cl.exe 16.00.40219.01" }
$build = Join-Path $root "build"
New-Item -ItemType Directory -Force $build, $dest | Out-Null
& $cl /nologo /c /O2 /GL /fp:fast /EHsc /MT /D_CRT_SECURE_NO_WARNINGS "/I$($inc[0])" "/I$($inc[1])" `
    /Fo"$build\mmd_bone_solver.obj" "$root\mmd_bone_solver.cpp"
if ($LASTEXITCODE) { throw "cl failed: $LASTEXITCODE" }
& $link /nologo /DLL /LTCG /OUT:"$build\mmd_bone_solver.dll" "$build\mmd_bone_solver.obj" `
    "/LIBPATH:$($libs[0])" "/LIBPATH:$($libs[1])" kernel32.lib user32.lib
if ($LASTEXITCODE) { throw "link failed: $LASTEXITCODE" }
Copy-Item -LiteralPath "$build\mmd_bone_solver.dll" -Destination "$dest\mmd_bone_solver.dll" -Force
Get-FileHash "$dest\mmd_bone_solver.dll" -Algorithm SHA256

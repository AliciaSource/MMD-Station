param([string]$V90Root = $env:MMD_V90_ROOT)
$ErrorActionPreference = "Stop"

# MikuMikuDance 9.32 x64 is a Visual C++ 9.0 SP1 build; this evaluator is built with
# the same compiler (cl 15.00.30729.01, from "Microsoft Visual C++ Compiler for
# Python 2.7"), unpacked next to the other pinned toolchains, outside %TEMP%.
$root = $PSScriptRoot
$project = Split-Path (Split-Path $root -Parent) -Parent
$dest = Join-Path $project "mmd_station\mmd_ik_runtime\bin\win_amd64"
if (-not $V90Root) {
    $toolchainRoot = $env:MMD_TOOLCHAIN_ROOT
    if (-not $toolchainRoot) { $toolchainRoot = Join-Path $env:LOCALAPPDATA "mmd-station-toolchains" }
    $V90Root = Join-Path $toolchainRoot "vc9\Microsoft\Visual C++ for Python\9.0"
}
$vc = Join-Path $V90Root "VC"
$sdk = Join-Path $V90Root "WinSDK"
$cl = Join-Path $vc "bin\amd64\cl.exe"
$link = Join-Path $vc "bin\amd64\link.exe"
$inc = @((Join-Path $vc "include"), (Join-Path $sdk "include"))
$libs = @((Join-Path $vc "lib\amd64"), (Join-Path $sdk "lib\x64"))
foreach ($p in @($cl, $link) + $inc + $libs) { if (-not (Test-Path -LiteralPath $p)) { throw "VC9 input missing: $p" } }
$probe = New-Object Diagnostics.ProcessStartInfo $cl
$probe.UseShellExecute = $false
$probe.RedirectStandardOutput = $true
$probe.RedirectStandardError = $true
$process = [Diagnostics.Process]::Start($probe)
$banner = $process.StandardOutput.ReadToEnd() + $process.StandardError.ReadToEnd()
$process.WaitForExit()
if ($banner -notmatch "Version 15\.00\.30729\.01") { throw "Expected VC9 SP1 cl.exe 15.00.30729.01" }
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

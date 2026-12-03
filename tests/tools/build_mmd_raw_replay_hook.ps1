param(
    [string]$ToolchainRoot = $env:MMD_TOOLCHAIN_ROOT,
    [string]$Vc10Root = $env:MMD_VC10_ROOT
)

$ErrorActionPreference = "Stop"

# Same pinned toolchain as native\mmd_physics_solver_mmd\build.ps1.
if (-not $ToolchainRoot) {
    $ToolchainRoot = Join-Path $env:LOCALAPPDATA "mmd-station-toolchains"
}
if (-not $Vc10Root) {
    $Vc10Root = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio 10.0"
}
$vcRoot = Join-Path $ToolchainRoot "vc10sp1\Program Files(64)\Microsoft Visual Studio 10.0\VC"
$sdkRoot = Join-Path $ToolchainRoot "winsdk71\Program Files\Microsoft SDKs\Windows\v7.1"
$repoRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$bulletSource = Join-Path $repoRoot "native\mmd_physics_solver_mmd\vendor\mmd-anim-physics-bullet\vendor\bullet-2.75\src"
$source = Join-Path $PSScriptRoot "mmd_raw_replay_hook.cpp"
$output = Join-Path $PSScriptRoot "bin\mmd_raw_replay_hook.dll"
$compilerBin = Join-Path $vcRoot "bin\amd64"
$compiler = Join-Path $compilerBin "cl.exe"
$linker = Join-Path $compilerBin "link.exe"
$vcInclude = Join-Path $Vc10Root "VC\include"
$sdkInclude = Join-Path $sdkRoot "Include"
$vcLib = Join-Path $vcRoot "lib\amd64"
$sdkLib = Join-Path $sdkRoot "Lib\x64"
$object = Join-Path $env:TEMP ("mmd-raw-replay-hook-{0}.obj" -f ([guid]::NewGuid().ToString("N")))

foreach ($path in @($compiler, $linker, $source, $bulletSource, $vcInclude, $sdkInclude, $vcLib, $sdkLib)) {
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Raw replay hook build input is missing: $path"
    }
}

New-Item -ItemType Directory -Force -Path (Split-Path $output -Parent) | Out-Null
$env:PATH = "$compilerBin;$env:PATH"
try {
    & $compiler /nologo /O2 /EHsc /MT "/I$bulletSource" "/I$vcInclude" "/I$sdkInclude" /c $source "/Fo$object"
    if ($LASTEXITCODE -ne 0) {
        throw "Raw replay hook compilation failed with exit code $LASTEXITCODE"
    }
    & $linker /nologo /dll "/out:$output" $object kernel32.lib "/libpath:$sdkLib" "/libpath:$vcLib"
    if ($LASTEXITCODE -ne 0) {
        throw "Raw replay hook link failed with exit code $LASTEXITCODE"
    }
} finally {
    Remove-Item -LiteralPath $object -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath ([IO.Path]::ChangeExtension($output, ".lib")) -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath ([IO.Path]::ChangeExtension($output, ".exp")) -Force -ErrorAction SilentlyContinue
}

Get-FileHash $output -Algorithm SHA256

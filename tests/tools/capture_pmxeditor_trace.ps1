<#
Record what PMX Editor's physics does with a model, step by step.

PMX Editor 0.2.5.4 keeps its physics in Lib\System\x64\PmxNLib.dll and drives it from
PmxEditor.TransformPhysics. This script loads PmxNLib.dll (and SlimDX.dll for the maths
calls the editor makes) into its own process and repeats what the editor does:

  SetObject      the bodies and joints written the way WriteBody / WriteJoint write them
                 (rotations through SlimDX Quaternion.RotationYawPitchRoll), SetObjects,
                 the bodies' matrices read back as the initial ones, one Step(1)

Without -Drive (the solver core alone):

  every tick     each bone-following body gets  initial * bone transform  (SetData1),
                 Step(1) once or twice, every body's matrix read back (GetData1)

The bone transform is one rigid motion for the whole model, so every bone-following
body moves.

With -Drive (the editor's motion view, VMDViewForm, from the start of a playback):

  reset          UpdatePhysics_CurrentPose: every body gets the matrix the drive file
                 holds for it (SetData1), NormalizeJoint, SetData1C(body, true) for every
                 body, Step(reset steps)
  every tick     TransformCurrentPhysics: each bone-following body gets the tick's
                 matrix (SetData1), Step(1) once or twice, then PullFarBodys

PullFarBodys is repeated here with the same SlimDX calls: for every joint whose
translation is locked, when its two bodies are more than their rest distance plus 2
apart, the second body is moved towards the first by the excess (SetData1).

The matrices of the drive file are the ones the caller wants compared; where they come
from (bone poses) is the caller's business. The PMX file is parsed here: the editor's
own loader asks questions in message boxes, and none of its window code is loaded. Use
capture_pmxeditor_trace.py to run this on a desktop of its own.

Drive file, little endian:
  "PXDR", int32 version (1), bodies, static bodies, ticks, steps per tick, reset steps,
  pull (0 or 1)
  float32 * 16 * bodies          matrices of the reset, one per body
  per tick  float32 * 16 * static  matrices of the bone-following bodies

Trace, little endian:
  "PXTR", int32 version, bodies, joints, static bodies, steps, steps per tick
  version 3 only: int32 reset steps
  float32 gravity[3], float32 fps
  int32 * static          indices of the bone-following bodies
  byte * bodies           body modes
  float32 * 16 * bodies   initial matrices (after SetObjects, before the first step)
  float32 * 16 * bodies   matrices after SetObject's own step
  version 2, per tick     float32 * 16 * static (given to SetData1), then per step
                          float32 * 16 * bodies (GetData1 after Step)
  version 3               float32 * 16 * bodies after the reset; then per tick, per step
                          float32 * 16 * bodies, then int32 bodies pulled and
                          float32 * 16 * bodies after PullFarBodys
#>
param(
    [Parameter(Mandatory = $true)][string]$Editor,
    [Parameter(Mandatory = $true)][string]$Model,
    [Parameter(Mandatory = $true)][string]$Output,
    [int]$Ticks = 240,
    [int]$StepsPerTick = 1,
    [single]$Gravity = 9.8,
    [switch]$Still,
    [string]$Drive
)
$ErrorActionPreference = "Stop"
if ([IntPtr]::Size -ne 8) { throw "Run this in a 64-bit PowerShell: PmxNLib.dll is taken from Lib\System\x64" }

[void][Reflection.Assembly]::LoadFrom((Join-Path $Editor "Lib\SlimDX\x64\SlimDX.dll"))
$nativeAssembly = [Reflection.Assembly]::LoadFrom((Join-Path $Editor "Lib\System\x64\PmxNLib.dll"))
$all = [Reflection.BindingFlags]"Public,NonPublic,Instance,Static"

# --- the rigid bodies and joints of the PMX file, as stored ---
$reader = New-Object IO.BinaryReader ([IO.File]::OpenRead((Resolve-Path -LiteralPath $Model).Path))
function Skip([long]$count) { [void]$reader.BaseStream.Seek($count, [IO.SeekOrigin]::Current) }
function SkipText { Skip $reader.ReadInt32() }
function ReadIndex([int]$size) {
    if ($size -eq 1) { return [int]$reader.ReadSByte() }
    if ($size -eq 2) { return [int]$reader.ReadInt16() }
    return $reader.ReadInt32()
}
function ReadVector { return [single[]]@($reader.ReadSingle(), $reader.ReadSingle(), $reader.ReadSingle()) }
try {
    if ([Text.Encoding]::ASCII.GetString($reader.ReadBytes(4)) -ne "PMX ") { throw "not a PMX file" }
    [void]$reader.ReadSingle()
    $globals = $reader.ReadBytes([int]$reader.ReadByte())
    $extraUv = $globals[1]; $vertexSize = $globals[2]; $textureSize = $globals[3]; $materialSize = $globals[4]
    $boneSize = $globals[5]; $morphSize = $globals[6]; $rigidSize = $globals[7]
    1..4 | ForEach-Object { SkipText }
    $vertexCount = $reader.ReadInt32()
    for ($i = 0; $i -lt $vertexCount; $i++) {
        Skip (32 + 16 * $extraUv)
        switch ($reader.ReadByte()) {
            0 { Skip $boneSize }
            1 { Skip (2 * $boneSize + 4) }
            2 { Skip (4 * $boneSize + 16) }
            3 { Skip (2 * $boneSize + 40) }
            4 { Skip (4 * $boneSize + 16) }
            default { throw "unknown vertex deform" }
        }
        Skip 4
    }
    Skip ([long]$reader.ReadInt32() * $vertexSize)
    $count = $reader.ReadInt32(); for ($i = 0; $i -lt $count; $i++) { SkipText }
    $count = $reader.ReadInt32()
    for ($i = 0; $i -lt $count; $i++) {
        SkipText; SkipText; Skip (65 + 2 * $textureSize + 1)
        if ($reader.ReadByte()) { Skip 1 } else { Skip $textureSize }
        SkipText; Skip 4
    }
    $count = $reader.ReadInt32()
    for ($i = 0; $i -lt $count; $i++) {
        SkipText; SkipText; Skip (12 + $boneSize + 4)
        $flags = $reader.ReadUInt16()
        if ($flags -band 0x0001) { Skip $boneSize } else { Skip 12 }
        if ($flags -band 0x0300) { Skip ($boneSize + 4) }
        if ($flags -band 0x0400) { Skip 12 }
        if ($flags -band 0x0800) { Skip 24 }
        if ($flags -band 0x2000) { Skip 4 }
        if ($flags -band 0x0020) {
            Skip ($boneSize + 8)
            $links = $reader.ReadInt32()
            for ($k = 0; $k -lt $links; $k++) { Skip $boneSize; if ($reader.ReadByte()) { Skip 24 } }
        }
    }
    $count = $reader.ReadInt32()
    for ($i = 0; $i -lt $count; $i++) {
        SkipText; SkipText; Skip 1
        $kind = $reader.ReadByte()
        $items = $reader.ReadInt32()
        $size = switch ($kind) {
            0 { $morphSize + 4 } 1 { $vertexSize + 12 } 2 { $boneSize + 28 } 8 { $materialSize + 113 }
            9 { $morphSize + 4 } 10 { $rigidSize + 25 } default { $vertexSize + 16 }
        }
        Skip ([long]$items * $size)
    }
    $count = $reader.ReadInt32()
    for ($i = 0; $i -lt $count; $i++) {
        SkipText; SkipText; Skip 1
        $items = $reader.ReadInt32()
        for ($k = 0; $k -lt $items; $k++) { if ($reader.ReadByte()) { Skip $morphSize } else { Skip $boneSize } }
    }
    $bodies = @()
    $count = $reader.ReadInt32()
    for ($i = 0; $i -lt $count; $i++) {
        SkipText; SkipText; [void](ReadIndex $boneSize)
        $bodies += , @{
            Group = $reader.ReadByte(); Mask = $reader.ReadUInt16(); Shape = $reader.ReadByte()
            Size = ReadVector; Position = ReadVector; Rotation = ReadVector
            Mass = $reader.ReadSingle(); Damping = [single[]]@($reader.ReadSingle(), $reader.ReadSingle(), $reader.ReadSingle(), $reader.ReadSingle())
            Mode = $reader.ReadByte()
        }
    }
    $joints = @()
    $count = $reader.ReadInt32()
    for ($i = 0; $i -lt $count; $i++) {
        SkipText; SkipText
        $joint = @{ Kind = $reader.ReadByte(); A = ReadIndex $rigidSize; B = ReadIndex $rigidSize; Position = ReadVector; Rotation = ReadVector; Rest = @() }
        for ($k = 0; $k -lt 6; $k++) { $joint.Rest += , (ReadVector) }
        $joints += , $joint
    }
} finally {
    $reader.Close()
}
$bodyCount = $bodies.Count

# --- TransformPhysics.SetObject ---
$payload = New-Object IO.MemoryStream
$writer = New-Object IO.BinaryWriter $payload
function WriteRotation([single[]]$euler) {
    # WriteBody and WriteJoint: Quaternion.RotationYawPitchRoll(rotation.Y, rotation.X, rotation.Z).
    $q = [SlimDX.Quaternion]::RotationYawPitchRoll($euler[1], $euler[0], $euler[2])
    foreach ($value in $q.X, $q.Y, $q.Z, $q.W) { $writer.Write([single]$value) }
}
$writer.Write([int]$bodyCount)
foreach ($body in $bodies) {
    $writer.Write([byte]$body.Group); $writer.Write([uint16]$body.Mask); $writer.Write([byte]$body.Shape)
    foreach ($value in $body.Size + $body.Position) { $writer.Write([single]$value) }
    WriteRotation $body.Rotation
    $writer.Write([single]$body.Mass)
    foreach ($value in $body.Damping) { $writer.Write([single]$value) }
    $writer.Write([byte]$body.Mode)
}
$writer.Write([int]$joints.Count)
foreach ($joint in $joints) {
    $a = $joint.A; $b = $joint.B
    # A joint with a body out of range is written with both bodies 0.
    if ($a -lt 0 -or $a -ge $bodyCount -or $b -lt 0 -or $b -ge $bodyCount) { $a = 0; $b = 0 }
    $writer.Write([byte]$joint.Kind); $writer.Write([int]$a); $writer.Write([int]$b)
    foreach ($value in $joint.Position) { $writer.Write([single]$value) }
    WriteRotation $joint.Rotation
    foreach ($vector in $joint.Rest) { foreach ($value in $vector) { $writer.Write([single]$value) } }
}
$writer.Write([int]0)
$writer.Flush()

$nativeType = $nativeAssembly.GetType("PmxPhysicsClass.PmxPhysics", $true)
# The id TransformPhysics.ReconstructPhysics passes.
$native = $nativeType.GetConstructor($all, $null, [Type[]]@([int]), $null).Invoke(@(-262243776))
$getData1 = $nativeType.GetMethod("GetData1", $all)
$setData1 = $nativeType.GetMethod("SetData1", $all)
$setData1C = $nativeType.GetMethod("SetData1C", $all)
$normalizeJoint = $nativeType.GetMethod("NormalizeJoint", $all)
$step = $nativeType.GetMethod("Step", $all)
# TransformPhysics.SetGravity: direction * strength * 10, direction (0, -1, 0).
[single]$strength = $Gravity
[single]$scale = 10.0
[single]$gx = [single]0.0 * $strength * $scale
[single]$gy = [single]-1.0 * $strength * $scale
$nativeType.GetMethod("SetGravity", $all).Invoke($native, @($gx, $gy, $gx)) | Out-Null
if ($bodyCount + $joints.Count -gt 0) { $nativeType.GetMethod("SetObjects", $all).Invoke($native, @(, $payload.ToArray())) | Out-Null }
$fps = [single]$nativeType.GetMethod("GetFps", $all).Invoke($native, @())
$gravityNow = [single[]]$nativeType.GetMethod("GetGravity", $all).Invoke($native, @())

$static = @(); $modes = New-Object byte[] $bodyCount
for ($i = 0; $i -lt $bodyCount; $i++) { $modes[$i] = [byte]$bodies[$i].Mode; if ($modes[$i] -eq 0) { $static += $i } }
$bytes = New-Object byte[] 64
$stream = [IO.File]::Create($Output)
$out = New-Object IO.BinaryWriter $stream
function WriteMatrix([single[]]$values) { [Buffer]::BlockCopy($values, 0, $bytes, 0, 64); $out.Write($bytes) }
function WriteAll { for ($i = 0; $i -lt $bodyCount; $i++) { WriteMatrix ([single[]]$getData1.Invoke($native, @($i))) } }
function ToMatrix([single[]]$v) {
    $m = New-Object SlimDX.Matrix
    $m.M11 = $v[0]; $m.M12 = $v[1]; $m.M13 = $v[2]; $m.M14 = $v[3]
    $m.M21 = $v[4]; $m.M22 = $v[5]; $m.M23 = $v[6]; $m.M24 = $v[7]
    $m.M31 = $v[8]; $m.M32 = $v[9]; $m.M33 = $v[10]; $m.M34 = $v[11]
    $m.M41 = $v[12]; $m.M42 = $v[13]; $m.M43 = $v[14]; $m.M44 = $v[15]
    return $m
}
function ToVector([single[]]$v) { return New-Object SlimDX.Vector3 $v[0], $v[1], $v[2] }
if ($Drive) {
    $driveReader = New-Object IO.BinaryReader ([IO.File]::OpenRead((Resolve-Path -LiteralPath $Drive).Path))
    if ([Text.Encoding]::ASCII.GetString($driveReader.ReadBytes(4)) -ne "PXDR") { throw "not a drive file" }
    $driveVersion = $driveReader.ReadInt32(); $driveBodies = $driveReader.ReadInt32(); $driveStatic = $driveReader.ReadInt32()
    $Ticks = $driveReader.ReadInt32(); $StepsPerTick = $driveReader.ReadInt32(); $resetSteps = $driveReader.ReadInt32()
    $pull = $driveReader.ReadInt32() -ne 0
    if ($driveVersion -ne 1 -or $driveBodies -ne $bodyCount -or $driveStatic -ne $static.Count) { throw "the drive file does not belong to this model" }
    function ReadMatrix { $values = New-Object single[] 16; [Buffer]::BlockCopy($driveReader.ReadBytes(64), 0, $values, 0, 64); return , $values }
    # TransformPhysics.CreateBodyDiffer: rest distance through the joint, and whether
    # the joint's translation is locked.
    $locked = @()
    for ($j = 0; $j -lt $joints.Count; $j++) {
        $joint = $joints[$j]
        if ($joint.A -lt 0 -or $joint.A -ge $bodyCount -or $joint.B -lt 0 -or $joint.B -ge $bodyCount) { continue }
        $low = $joint.Rest[0]; $high = $joint.Rest[1]
        $isLock = switch ([int]$joint.Kind) {
            { $_ -eq 0 -or $_ -eq 1 } { $high[0] -eq 0 -and $low[0] -eq 0 -and $high[1] -eq 0 -and $low[1] -eq 0 -and $high[2] -eq 0 -and $low[2] -eq 0 }
            2 { $true } 3 { $true } 5 { $true }
            4 { $high[0] -eq 0 -and $low[0] -eq 0 }
            default { $false }
        }
        if (-not $isLock) { continue }
        $point = ToVector $joint.Position
        [single]$lengthA = [SlimDX.Vector3]::Subtract((ToVector $bodies[$joint.A].Position), $point).Length()
        [single]$lengthB = [SlimDX.Vector3]::Subtract((ToVector $bodies[$joint.B].Position), $point).Length()
        $locked += , @{ A = [int]$joint.A; B = [int]$joint.B; Distance = [single]([double]$lengthA + [double]$lengthB) }
    }
}
try {
    $out.Write([Text.Encoding]::ASCII.GetBytes("PXTR"))
    $version = if ($Drive) { 3 } else { 2 }
    foreach ($value in $version, $bodyCount, $joints.Count, $static.Count, ($Ticks * $StepsPerTick), $StepsPerTick) { $out.Write([int]$value) }
    if ($Drive) { $out.Write([int]$resetSteps) }
    foreach ($value in $gravityNow) { $out.Write([single]$value) }
    $out.Write($fps)
    foreach ($index in $static) { $out.Write([int]$index) }
    $out.Write($modes)
    $init = New-Object 'SlimDX.Matrix[]' $bodyCount
    for ($i = 0; $i -lt $bodyCount; $i++) {
        $values = [single[]]$getData1.Invoke($native, @($i))
        $init[$i] = ToMatrix $values
        WriteMatrix $values
    }
    if (-not [bool]$step.Invoke($native, @(1))) { throw "PmxNLib refused the first step" }
    WriteAll
    $pulledTotal = 0
    if ($Drive) {
        # VMDViewForm.UpdatePhysics_CurrentPose
        for ($i = 0; $i -lt $bodyCount; $i++) { $values = [single[]](ReadMatrix); $setData1.Invoke($native, @($values, [int]$i)) | Out-Null }
        $normalizeJoint.Invoke($native, @()) | Out-Null
        for ($i = 0; $i -lt $bodyCount; $i++) { $setData1C.Invoke($native, @([int]$i, $true)) | Out-Null }
        if (-not [bool]$step.Invoke($native, @([int]$resetSteps))) { throw "PmxNLib refused the reset steps" }
        WriteAll
        [single]$far = 2.0
        for ($tick = 1; $tick -le $Ticks; $tick++) {
            # VMDViewForm.TransformCurrentPhysics
            foreach ($index in $static) { $values = [single[]](ReadMatrix); $setData1.Invoke($native, @($values, [int]$index)) | Out-Null }
            for ($sub = 0; $sub -lt $StepsPerTick; $sub++) {
                if (-not [bool]$step.Invoke($native, @(1))) { throw "PmxNLib refused the step at tick $tick" }
                WriteAll
            }
            $pulled = 0
            if ($pull) {
                # TransformPhysics.PullFarBodys
                $now = New-Object 'single[][]' $bodyCount
                for ($i = 0; $i -lt $bodyCount; $i++) { $now[$i] = [single[]]$getData1.Invoke($native, @($i)) }
                foreach ($entry in $locked) {
                    $a = New-Object SlimDX.Vector3 $now[$entry.A][12], $now[$entry.A][13], $now[$entry.A][14]
                    $b = New-Object SlimDX.Vector3 $now[$entry.B][12], $now[$entry.B][13], $now[$entry.B][14]
                    [single]$excess = [single]([double][SlimDX.Vector3]::Distance($a, $b) - [double]$entry.Distance)
                    if (-not ($excess -gt $far)) { continue }
                    $move = [SlimDX.Vector3]::Multiply([SlimDX.Vector3]::Normalize([SlimDX.Vector3]::Subtract($a, $b)), $excess)
                    $target = $now[$entry.B]
                    $target[12] = [single]([double]$target[12] + [double]$move.X)
                    $target[13] = [single]([double]$target[13] + [double]$move.Y)
                    $target[14] = [single]([double]$target[14] + [double]$move.Z)
                    $setData1.Invoke($native, @($target, [int]$entry.B)) | Out-Null
                    $pulled++
                }
            }
            $pulledTotal += $pulled
            $out.Write([int]$pulled)
            WriteAll
        }
        $driveReader.Close()
    } else {
        for ($tick = 1; $tick -le $Ticks; $tick++) {
            if ($Still) {
                $bone = [SlimDX.Matrix]::Identity
            } else {
                # It turns about the vertical axis and sways.
                $angle = [single](0.6 * [Math]::Sin(2.0 * [Math]::PI * $tick / 90.0))
                $offset = New-Object SlimDX.Vector3 ([single](2.0 * [Math]::Sin(2.0 * [Math]::PI * $tick / 120.0))), ([single](0.5 * [Math]::Sin(2.0 * [Math]::PI * $tick / 45.0))), ([single](1.0 * [Math]::Sin(2.0 * [Math]::PI * $tick / 150.0)))
                $bone = [SlimDX.Matrix]::Multiply([SlimDX.Matrix]::RotationY($angle), [SlimDX.Matrix]::Translation($offset))
            }
            foreach ($index in $static) {
                $values = [single[]]([SlimDX.Matrix]::Multiply($init[$index], $bone).ToArray())
                $setData1.Invoke($native, @($values, [int]$index)) | Out-Null
                WriteMatrix $values
            }
            for ($sub = 0; $sub -lt $StepsPerTick; $sub++) {
                if (-not [bool]$step.Invoke($native, @(1))) { throw "PmxNLib refused the step at tick $tick" }
                WriteAll
            }
        }
    }
} finally {
    $out.Close()
}
$nativeType.GetMethod("Dispose", [Type]::EmptyTypes).Invoke($native, @()) | Out-Null
"PMX_EDITOR_TRACE_CAPTURED bodies={0} joints={1} static={2} ticks={3} steps_per_tick={4} fps={5} gravity=({6}) pulled={7}" -f $bodyCount, $joints.Count, $static.Count, $Ticks, $StepsPerTick, $fps, ($gravityNow -join ","), $pulledTotal

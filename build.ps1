param(
    [switch]$SkipRust,
    [switch]$SkipHassArchive
)

$ErrorActionPreference = 'Stop'
$pluginRoot = $PSScriptRoot
$cargoBin = Join-Path $env:USERPROFILE '.cargo\bin'
if (Test-Path -LiteralPath $cargoBin) { $env:PATH = "$cargoBin;$env:PATH" }
$env:CARGO_ZIGBUILD_PYTHON_PATH = (py -3 -c 'import sys; print(sys.executable)').Trim()
if (-not $SkipHassArchive) {
    py -3 (Join-Path $pluginRoot 'scripts\package_hass.py')
    if ($LASTEXITCODE -ne 0) { throw 'Home Assistant archive packaging failed.' }
}

if (-not $SkipRust) {
    if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
        throw 'Rust/Cargo is not installed. Install Rust stable and cargo-zigbuild to create ARM plugin packages.'
    }
    if (-not (Get-Command cargo-zigbuild -ErrorAction SilentlyContinue)) {
        throw 'Install cargo-zigbuild and Zig before building the ARM targets.'
    }
    py -3 -m ziglang version | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Install Zig with: py -3 -m pip install --user ziglang==0.15.2' }
    foreach ($target in @(
        @{ Triple = 'aarch64-unknown-linux-musl'; Arch = 'arm64' },
        @{ Triple = 'armv7-unknown-linux-musleabihf'; Arch = 'armv7' }
    )) {
        cargo zigbuild --release --locked --target $target.Triple
        if ($LASTEXITCODE -ne 0) { throw "Build failed for $($target.Triple)" }
        $binary = Join-Path $pluginRoot "target\$($target.Triple)\release\yajarvis-ha"
        py -3 (Join-Path $pluginRoot 'scripts\package_plugin.py') --arch $target.Arch --binary $binary
        if ($LASTEXITCODE -ne 0) { throw "Packaging failed for $($target.Arch)" }
    }
}

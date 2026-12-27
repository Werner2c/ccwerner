# Building CCWerner on Windows without admin rights (GNU toolchain)

The normal Tauri Windows build uses the MSVC toolchain from Visual Studio Build
Tools. On a machine where you cannot install MSVC (no admin rights), the Tauri
shell can still be compiled with Rust's `x86_64-pc-windows-gnu` target plus a
portable MSYS2/MinGW-w64 GCC. This is the route used for the verified
`CCWerner 0.1.0` build.

Everything is kept under `CCWerner/.toolchain/`, which is git-ignored.

## 1. Portable MinGW-w64

Run these commands from your CCWerner repository root. The toolchain directory
is created next to the checkout, so no machine-specific absolute path is needed.

```powershell
$root = (Get-Location).Path
$tool = "$root\.toolchain"
New-Item -ItemType Directory -Force -Path "$tool\downloads" | Out-Null

# Set this to the current msys2-base-x86_64-<date>.tar.xz shown on the mirror.
$msys2Version = "20261120"
curl.exe -L --fail -o "$tool\downloads\msys2-base.tar.xz" `
  "https://mirrors.tuna.tsinghua.edu.cn/msys2/distrib/x86_64/msys2-base-x86_64-${msys2Version}.tar.xz"
tar.exe -xf "$tool\downloads\msys2-base.tar.xz" -C $tool

# Use the fast Tsinghua MSYS2 mirror.
Set-Content -Encoding ascii "$tool\msys64\etc\pacman.d\mirrorlist.msys" `
  "Server = https://mirrors.tuna.tsinghua.edu.cn/msys2/msys/`$arch/`n"
Set-Content -Encoding ascii "$tool\msys64\etc\pacman.d\mirrorlist.mingw" `
  "Server = https://mirrors.tuna.tsinghua.edu.cn/msys2/mingw/`$repo/`n"

$env:MSYSTEM = "MINGW64"
& "$tool\msys64\usr\bin\bash.exe" -lc "pacman -Sy --noconfirm mingw-w64-x86_64-gcc"
```

The first `bash.exe` run performs MSYS2's initial setup (pacman keyring).

## 2. Rust GNU toolchain (project-local, no PATH changes)

```powershell
curl.exe -L --fail -o "$tool\downloads\rustup-init.exe" `
  "https://mirrors.tuna.tsinghua.edu.cn/rustup/rustup/dist/x86_64-pc-windows-msvc/rustup-init.exe"

$env:RUSTUP_HOME = "$tool\rustup"
$env:CARGO_HOME = "$tool\cargo"
$env:RUSTUP_DIST_SERVER = "https://mirrors.tuna.tsinghua.edu.cn/rustup"
$env:RUSTUP_UPDATE_ROOT = "https://mirrors.tuna.tsinghua.edu.cn/rustup/rustup"
& "$tool\downloads\rustup-init.exe" -y --no-modify-path --profile minimal `
  --default-host x86_64-pc-windows-gnu --default-toolchain stable-x86_64-pc-windows-gnu
```

Use the USTC crates mirror for Cargo; the Tsinghua crates index points downloads
at `static.crates.io`, which was very slow from this network.

```powershell
@'
[source.crates-io]
replace-with = "ustc"

[source.ustc]
registry = "sparse+https://mirrors.ustc.edu.cn/crates.io-index/"
'@ | Set-Content -Encoding ascii "$tool\cargo\config.toml"
```

## 3. Build CCWerner

The sidecar is a frozen Python executable and is independent of the Rust target,
but Tauri looks for it under the target triple name. Build it for the GNU triple:

```powershell
$env:TAURI_ENV_TARGET_TRIPLE = "x86_64-pc-windows-gnu"
Set-Location "$root\apps\desktop"
npm install
npm run sidecar:build
```

Then compile and bundle with Rust/Mingw on PATH and the local Rust homes set:

```powershell
$env:RUSTUP_HOME = "$tool\rustup"
$env:CARGO_HOME = "$tool\cargo"
$env:RUSTUP_TOOLCHAIN = "stable-x86_64-pc-windows-gnu"
$env:PATH = "$tool\cargo\bin;$tool\msys64\mingw64\bin;$env:PATH"

npx tauri build --no-bundle
npx tauri build --bundles nsis
```

Artifacts:

- executable: `src-tauri/target/release/ccwerner.exe`
- NSIS installer: `src-tauri/target/release/bundle/nsis/CCWerner_0.1.0_x64-setup.exe`

The Tauri CLI may warn that the identifier `com.ccwerner.app` ends in `.app`.
That is a macOS bundle-extension warning and does not affect the Windows build.

## Notes

- Keep `ccwerner-sidecar.exe` (`ccwerner-sidecar-<triple>.exe` at build time) and
  `WebView2Loader.dll` next to `ccwerner.exe` in an unpackaged build.
- The MSVC route remains fine when available: install rustup and Visual Studio
  Build Tools with the C++ desktop workload, then run the same npm commands
  without the GNU path entries.
- The NSIS build downloads NSIS 3.13 and `nsis_tauri_utils` 0.6.1 on first use.

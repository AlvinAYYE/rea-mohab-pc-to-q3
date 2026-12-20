# rea-mohab-pc-to-q3

**Medal of Honor: Above and Beyond — PC to Meta Quest 3 Enhancement Toolchain & Research**

A Python toolchain and technical research repository for porting PC-grade 3D meshes, 2K ASTC textures, safe VFX particle systems, sublevel density (including Normandy D-Day `P_312_BeachLanding`), and official Quest 3 UE4/Vulkan optimizations onto the native **Meta Quest 3** build (`com.Virtuos.R6DLM`) via additive, non-destructive Unreal Engine 4.25 (`Pak v9`) STORE `.obb` patch shards (`patch.21+`).

> **Disclaimer / Copyright Notice**  
> This repository contains **only custom Python scripts, binary format tooling, and technical documentation**. **Zero copyrighted game files, `.pak`, `.obb`, `.uasset`, `.uexp`, `.ubulk`, `.umap`, textures, audio, or compiled game binaries are included.** You must legally own both the PC (Oculus/Steam) and Meta Quest versions of *Medal of Honor: Above and Beyond* to run these scripts locally on your own files.

---

## Key Features & Engineering Highlights

- **Pure-Python UE 4.25 Pak v9 Reader & Packer (`tools/pak_tool.py`)**: Reads/extracts PC `.pak` and Quest `.obb` archives and writes valid Zlib-compressed `_P.pak` wrapped in uncompressed STORE `.obb` shards (`< 1.85 GB` each to stay safely under Android's signed 32-bit 2 GB OBB limit).
- **Exact `.uasset / .umap` NameMap Remapper (`tools/uasset_remap.py`)**: Recomputes UE 4.25 `NonCasePreservingHash` + `CasePreservingHash`, shifts header/export/bulk offsets, and patches `.uexp` scalar properties in place.
- **PC BCn/DXT → Quest 3 2K ASTC Texture Transcoder (`tools/tex_transcode.py`)**: Multi-core pipeline (`texture2ddecoder` + `Pillow` + ARM `astcenc-avx2`) converting PC `DXT1/DXT5/BC5/BC7/BGRA8/G8` to Android Vulkan `ASTC_6x6` (color), `ASTC_4x4` (reconstructed-Z normal), and `G8` up to `2048×2048`, with exact `.uexp` `FByteBulkData` offset rebasing for `R6 → R6DM` remaps.
- **Automated Safety Guardrails (learned from v1–v5 real-device Quest 3 testing)**:
  1. **PhysX Collision Parity**: Remaps PC `PhysXPC` → Android `PhysXGeneric` (identical PhysX 3.4 NXS binary payload) so bullets occlude properly and mission objectives/fuses attach cleanly.
  2. **Strict `FObjectExport` Class Whitelist**: Only ports verified `StaticMesh`, `SkeletalMesh`, and `ParticleSystem` exports — automatically blocks `UserDefinedStruct`, `DestructibleMesh`, PC `BlueprintGeneratedClass`, `PhysicsAsset`, and PC DXBC `Material` assets.
  3. **Strict Android VFX Shader Remap**: Forces particle material imports onto Quest-compiled `/Game/R6DM/Art/VFX/Materials/` transparent shaders to avoid solid black-square particle artifacts.
  4. **Static Lighting Preservation**: Matches PC sun color/skylight/fog while preserving primary DirectionalLight `Mobility=Static` and `2048px` shadow resolution (prevents pitch-black shadows under `r.MobileHDR=False`).
  5. **Official Quest 3 Engine Optimizations**: Enables `bPhaseSync`, `bLateLatching`, `r.Mobile.Oculus.EnableSubsampled=1`, `vr.HiddenAreaMask=1`, `bCompositesDepth=False`, `EColorSpace::P3`, `Android_Adreno7xx_Vulkan`, `r.Streaming.PoolSize=2000`, and fixes `AndroidScalability.ini` overrides.
- **Non-Destructive Additive Deployment (`tools/q3_test_runner.py`)**: Never modifies Quest's original `main.obb` or `patch.0`–`patch.20`; all patches live in `patch.21+` with one-command rollback (`clean`).

---

## Directory Layout

```text
tools/
├── pak_tool.py                   # UE 4.25 Pak v9 / STORE OBB reader, extractor & packer
├── uasset_remap.py               # Exact NameMap remapper & .uexp scalar property patcher
├── tex_transcode.py              # PC BCn/DXT -> Quest 3 Android Vulkan ASTC transcoder
├── build_full_pc_core_obbs.py    # Stage 1: Full-game meshes, safe VFX, sublevels & Q3 INIs -> patch.21..22
├── build_full_pc_textures_2k.py  # Stage 2: Full-game 2K ASTC texture transcoder & sharder -> patch.23+
├── q3_test_runner.py             # ADB deployer (deploy-full / deploy / clean / status / monitor)
└── build_normandy_exp_v1..v4.py  # Iterative Normandy D-Day experimental builders (v1 -> v4.2)

docs/
├── architecture_and_feasibility.md  # Feasibility analysis, optimization strategy & roadmap
├── phase1_analysis.md               # Initial Quest 3 file inventory & Normandy level diff
├── q3_official_optimizations.md     # Verified Horizon OS & UE4 OculusHMD/Vulkan optimizations
└── experiment_log.md                # Full v1 -> v5 real-device test log & bug root-cause record
```

---

## Quick Start (Build Locally From Your Own Legal Copies)

### 1. Prerequisites
- Python 3.10+
- Android Platform Tools (`adb` in `PATH`) with Quest 3 USB Debugging enabled
- ARM [astc-encoder](https://github.com/ARM-software/astc-encoder/releases) placed at `work/bin/astcenc-avx2.exe`
- Legal PC installation of *Medal of Honor: Above and Beyond* and Quest 3 installation (`com.Virtuos.R6DLM`)

Install Python dependencies:
```bash
pip install -r requirements.txt
```

Set your PC game `Paks` directory (optional if using default path):
```powershell
$env:MOHAB_PC_PAKS = "C:\Path\To\medal-of-honor-above-and-beyond\Mohab\Content\Paks"
```

### 2. Prepare Local Quest Reference Files
Extract Quest's `AssetRegistry.bin`, stock `Config/*.ini`, and Normandy `312` reference assets into `work/quest/` and PC `312` maps into `work/pc/312/` using `tools/pak_tool.py`.

### 3. Build Full-Game Sharded OBBs (`patch.21`+)
```powershell
# Stage 1: Core high-poly meshes, safe VFX, sublevels & Quest 3 INIs (~2.2 GB, patch.21..22)
python -u tools/build_full_pc_core_obbs.py

# Stage 2: Full-game 2K ASTC HD textures (~10.3 GB, patch.23..30, resumable disk cache)
python -u tools/build_full_pc_textures_2k.py --max-res 2048 --workers 14
```

### 4. Deploy / Rollback on Quest 3
```powershell
# Deploy all shards in work/out_full/ (automatically checks Quest 3 free space)
python -u tools/q3_test_runner.py deploy-full

# Optional: Enable Horizon OS system-level MQSR sharpening (resets on reboot)
adb shell setprop debug.oculus.layerFilter 4
adb shell setprop debug.oculus.pfr.autofilter 1

# One-command rollback to 100% stock Quest 3 build
python tools/q3_test_runner.py clean
```

---

## Known Issues / Ongoing Polish (v5.1)
- **Fixed in v5.1**:
  - Removed 110 leaked non-mesh assets (`UserDefinedStruct`, `DestructibleMesh`, PC `Blueprint`/`Material`) via strict binary `FObjectExport` class whitelisting (fixed main-menu `execStructMemberContext` crash).
  - Removed 115 leaked singular `/Head/` (`Sarge_Head`, `Ollie_Head`, `Manon_Head`, etc.), `/Characters/Hair/` (hair/beard/moustache), and individual helmet/hat/goggles meshes (fixed running NPC headless/face-shift bug while retaining 2K ASTC head/helmet textures).
  - Filtered out 16 PC `Beam2`/`Ribbon` bullet-trail & contrail VFX plus 50 VFX referencing non-`R6DM` materials (fixed horizontal solid-black rectangle glitch during gunfights).
- **Planned / Optional**:
  - Campaign-wide `*_Lighting.umap` batch sync (`patch.31`) as an optional lightweight follow-up.
  - Ongoing visual verification across additional campaign levels.

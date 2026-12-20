# Phase 1 Analysis — Medal of Honor: Above and Beyond (Quest 3 vs PC)

## 1. Environment & Packaging Summary

| Property | PC Version (Oculus Win64) | Quest 3 Version (`com.Virtuos.R6DLM`) |
|---|---|---|
| Engine | UE 4.25 (`Mohab`) | UE 4.25 (`Mohab`) |
| Pak Format | Pak v9, unencrypted (`bFrozenIndex=0`), Zlib | Pak v9, unencrypted (`bFrozenIndex=1`, Frozen Index), Zlib |
| Renderer | DirectX Deferred (SM5) | Android Vulkan Forward LDR (`r.MobileHDR=False`, `vr.MobileMultiView=True`) |
| Packaging | 52 `.pak` files (~142.4 GB) | `base.apk` (71 MB) + 22 STORE-mode `.obb` ZIPs (~40.8 GB) + 34 loose 360° `.mp4` |
| Quest Storage | — | 6.8 GB free (96G / 103G used) |
| Existing Quest Checkpoints | — | `Checkpoint_P_312_BeachLanding`, `Checkpoint_P_313_Beachhead`, etc. |

### PC Directory Integrity Issue (Action Pending)
In `F:\OcluceLibrary\Software\respawn-entertainment-medal-of-honor-above-and-beyond\`:
- Every file larger than `50,000,000` bytes (including `Mohab-Win64-Shipping.exe` and 42 main `.pak` files) is zero-filled (`0x00`) starting at byte `50,000,000`.
- User is reinstalling the PC version so full PC vs Quest asset/map diffing can proceed in Phase 2.

---

## 2. Quest 3 Engine & Graphics Bottlenecks Found in `main.obb`

Extracted 35 `.ini` files from `main.12297.com.Virtuos.R6DLM.obb::Mohab/Content/Paks/pakchunk0_optional_7-Android_ASTC.pak` into `work/quest/ini/`.

### Key Limitations Tuned for Quest 2
1. **Texture Resolution Caps (`Mohab/Config/DefaultDeviceProfiles.ini`)**:
   - `TEXTUREGROUP_World`, `Character`, `Weapon`, `Vehicle`, `Skybox`, `Lightmap`: **`MaxLODSize=1024`**
   - All NormalMaps & SpecularMaps (`WorldNormalMap`, `CharacterNormalMap`, `WeaponNormalMap`, `Effects`): **`MaxLODSize=512`**
   - `r.StaticMesh.StripMinLodDataDuringCooking=1`, `r.SkeletalMesh.StripMinLodDataDuringCooking=1` (higher-detail LODs were stripped during Quest cook — replacing meshes/textures from PC build will be needed to truly restore detail beyond Quest's cooked assets).
2. **Tracked Actor / Ragdoll / Debris Caps (`Mohab/Config/DefaultGame.ini`)**:
   - `[/Script/Mohab.RsTrackedActorManagerComponent]`
   - `TrackedActorLimits=(("Ragdoll", 10),("Helmets", 10),("Weapons", 12),("Shells", 10),("Magazines", 5))`
   - Directly limits how many dead bodies (ragdolls), helmets, weapons, shells, and magazines stay on the battlefield at once.
3. **Render / Scalability Settings (`DefaultEngine.ini`, `AndroidScalability.ini`, `BaseDeviceProfiles.ini`)**:
   - `OculusHMDRuntimeSettings`: `PixelDensityMin=0.5`, `PixelDensityMax=1.0`, `CPULevel=3`, `GPULevel=3`, `FFRLevel=FFR_Off`
   - `r.Streaming.PoolSize=1200` (1.2 GB texture pool; Quest 3 has 8 GB RAM)
   - `r.MobileHDR=False`, `;r.MobileMSAA=4` (disabled), `r.AllowOcclusionQueries=False`
   - `Android_Adreno6xx_Vulkan` inherits `Android_High` (`sg.* = 2`), where `fx.Niagara.QualityLevel=0` and `r.MaxAnisotropy=2`. (Adreno 740 on Quest 3 is not listed in UE 4.25 `BaseDeviceProfiles.ini`.)
   - `DefaultRespawn.ini`: `EnableBackgroundRendering=False` (`[/Script/Mohab.BackgroundSceneSettings]`)

---

## 3. Normandy D-Day (`312BeachLanding`) Architecture Found in `AssetRegistry.bin`

Quest 3's `Mohab/AssetRegistry.bin` (125 MB) reveals the exact sublevels and Blueprints driving the Normandy Landing scene:

### Sublevels
- `/Game/R6/Maps/312BeachLanding/P_312_BeachLanding` (Persistent level)
- `/Game/R6/Maps/312BeachLanding/levels/312_DesignLevel` (Gameplay / Spawner / AI triggers)
- `/Game/R6/Maps/312BeachLanding/levels/312_AudioLevel`
- `/Game/R6/Maps/312BeachLanding/levels/312_Navigation`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_DeadBodies`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_VFX`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_Exterior`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_Buliding`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_Landscape`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_Terrain`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_Lighting`
- `/Game/R6/Art/Level/312BeachLanding/Maps/312_Vegetation`

### Key NPC & Battlefield Blueprints
- `BP_312_RunnersManager` — Controls beach-storming NPC runners!
- `BP_312_SimpleSkitRunner` — Lightweight scripted runner NPCs!
- `BP_312_RandomMortarManager` — Random mortar/artillery strikes!
- `BP_312_WaterMortar` — Water mortar impacts!
- `BP_312_TurretLocationManager` — Bunker MG targeting/turrets!
- `BP_312_AIKillerMagicBullet` — Scripted beach casualties!

---

## 4. Next Steps (Phase 2)
1. **Verify Mod Loading on Quest 3**: Build a tiny UE4 Pak v9 `_P.pak` (e.g., tweaking `RsTrackedActorManagerComponent` / `AndroidScalability` / `DefaultEngine.ini`) and test whether `com.Virtuos.R6DLM` loads loose `_P.pak` from `/sdcard/Android/data/com.Virtuos.R6DLM/files/UE4Game/Mohab/Mohab/Content/Paks/` (or via an extra `patch.21` OBB).
2. **Pull & Inspect Quest `312BeachLanding` OBB**: Inspect `BP_312_RunnersManager`, `BP_312_RandomMortarManager`, `312_DesignLevel.umap`, and `312_DeadBodies.umap` on Quest.
3. **PC vs Quest Diff (once PC reinstall completes)**:
   - Compare `BP_312_RunnersManager` & `312_DesignLevel.umap` properties between PC and Quest to see exact NPC runner count / spawn wave / mortar / VFX differences.
   - Compare texture/mesh assets for `312BeachLanding` to plan PC → Quest ASTC texture & mesh upgrades.

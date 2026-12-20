"""Build Experiment v1: PC Normandy (312BeachLanding) enhancement patch for Quest 3.

Includes:
1. PC 312_DeadBodies.umap/.uexp (449 exports vs Quest 67 -> 6.7x fallen soldiers + blood decals)
   remapped to 100% native Quest R6DM/Mobile assets.
2. PC 312_Vegetation.umap/.uexp (774 exports vs Quest 14 -> restores cleared beach debris/crates/bushes/grass)
   remapped to 100% native Quest R6DM/Mobile assets.
3. PC 312_Buliding.umap/.uexp (40 exports vs Quest 20 -> restores PC bunker/debris layout)
   remapped to 100% native Quest R6DM/Mobile assets.
4. Tuned BP_312_RunnersManager & BP_312_HigginsFar (faster beach-storming NPC waves & landing craft).
5. Quest 3 hardware & rendering unlocks in DefaultEngine.ini / DefaultGame.ini / BaseDeviceProfiles.ini
   (CPULevel=4, GPULevel=4, FFR_Medium, Streaming.PoolSize=2200, MaxAnisotropy=8,
    Vulkan DelayAcquireBackBuffer=1, Niagara Quality=2, expanded TrackedActorLimits).
"""

from __future__ import annotations

import re
import shutil
import struct
import zipfile
from pathlib import Path
from typing import Dict, List, Set, Tuple

from pak_tool import PakReader, write_pak_v9
from uasset_remap import (
    parse_summary_offsets,
    patch_uexp_scalar_props,
    read_name_map,
    remap_uasset_names,
)

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
PC_312 = WORK / "pc" / "312"
Q3_312 = WORK / "quest" / "312"
Q3_INI = WORK / "quest" / "ini"
STAGE = WORK / "stage_v1"
OUT_DIR = WORK / "out"


def load_quest_registry_paths() -> Set[str]:
    ar = (WORK / "quest" / "AssetRegistry.bin").read_bytes()
    return set(m.group(0).decode("ascii") for m in re.finditer(rb"/Game/[A-Za-z0-9_/.-]+", ar))


def get_pkg_obj_pairs(umap_path: Path) -> List[Tuple[str, str, str]]:
    data = umap_path.read_bytes()
    f = parse_summary_offsets(data)
    names = [x[0] for x in read_name_map(data, f["name_off"], f["name_cnt"])[0]]
    imps = []
    p = f["imp_off"]
    for _ in range(f["imp_cnt"]):
        _, _, cn_i, _, outer, on_i, _ = struct.unpack_from("<iiiiiii", data, p)
        p += 28
        imps.append((names[cn_i], outer, names[on_i]))
    pairs = []
    for cn, outer, on in imps:
        if outer < 0:
            p_cn, _, p_on = imps[-outer - 1]
            if p_cn == "Package" and p_on.startswith("/Game/"):
                pairs.append((p_on, on, cn))
    return sorted(set(pairs))


def verify_all_imports_exist(umap_path: Path, q_objs: Set[str]) -> None:
    pairs = get_pkg_obj_pairs(umap_path)
    missing = [(cn, pkg, obj) for pkg, obj, cn in pairs if f"{pkg}.{obj}" not in q_objs]
    if missing:
        msg = "\n".join(f"  MISSING ({cn}) {pkg}.{obj}" for cn, pkg, obj in missing)
        raise RuntimeError(f"Unresolved Quest imports in {umap_path.name}:\n{msg}")
    print(f"  [VERIFIED 100%] {umap_path.name}: {len(pairs)}/{len(pairs)} imports exist in Quest AssetRegistry")


def build_auto_r6dm_map(umap_path: Path, q_objs: Set[str], manual: Dict[str, str]) -> Dict[str, str]:
    repl: Dict[str, str] = dict(manual)
    for pkg, obj, _cn in get_pkg_obj_pairs(umap_path):
        if pkg in repl:
            continue
        if f"{pkg}.{obj}" in q_objs:
            continue
        r6dm = pkg.replace("/Game/R6/", "/Game/R6DM/")
        if f"{r6dm}.{obj}" in q_objs:
            repl[pkg] = r6dm
    return repl


def build_ini_overrides(stage: Path) -> None:
    # 1. Mohab/Config/DefaultEngine.ini
    eng_src = Q3_INI / "Mohab/Config/DefaultEngine.ini"
    eng_txt = eng_src.read_text(encoding="utf-8")
    replacements = [
        ("r.Streaming.PoolSize=1200", "r.Streaming.PoolSize=2200"),
        ("CPULevel=3", "CPULevel=4"),
        ("GPULevel=3", "GPULevel=4"),
        ("FFRLevel=FFR_Off", "FFRLevel=FFR_Medium"),
        ("s.AsyncLoadingTimeLimit=2.000000", "s.AsyncLoadingTimeLimit=5.000000"),
    ]
    for old, new in replacements:
        assert old in eng_txt, f"Expected '{old}' in DefaultEngine.ini"
        eng_txt = eng_txt.replace(old, new)

    # Inject Quest 3 visual & low-latency CVars under [/Script/Engine.RendererSettings]
    cvar_block = (
        "\n; === Quest 3 Experiment v1 Unlocks ===\n"
        "r.MaxAnisotropy=8\n"
        "r.Vulkan.DelayAcquireBackBuffer=1\n"
        "r.StaticMeshLODDistanceScale=0.7\n"
        "r.SkeletalMeshLODBias=0\n"
        "fx.Niagara.QualityLevel=2\n"
        "r.ParticleLODBias=0\n"
    )
    anchor = "r.Streaming.PoolSize=2200"
    eng_txt = eng_txt.replace(anchor, anchor + cvar_block, 1)

    eng_dst = stage / "Mohab/Config/DefaultEngine.ini"
    eng_dst.parent.mkdir(parents=True, exist_ok=True)
    eng_dst.write_text(eng_txt, encoding="utf-8")
    print("[OK] Patched DefaultEngine.ini (CPU/GPU=4, FFR_Medium, PoolSize=2200, Aniso=8, LowLatency BackBuffer=1)")

    # 2. Mohab/Config/DefaultGame.ini (expand tracked ragdolls/helmets/weapons/shells)
    game_src = Q3_INI / "Mohab/Config/DefaultGame.ini"
    game_txt = game_src.read_text(encoding="utf-8")
    old_limits = 'TrackedActorLimits=(("Ragdoll", 10),("Helmets", 10),("Weapons", 12),("Shells", 10),("Magazines", 5))'
    new_limits = 'TrackedActorLimits=(("Ragdoll", 28),("Helmets", 25),("Weapons", 24),("Shells", 30),("Magazines", 15))'
    assert old_limits in game_txt, "Expected TrackedActorLimits in DefaultGame.ini"
    game_txt = game_txt.replace(old_limits, new_limits)
    game_dst = stage / "Mohab/Config/DefaultGame.ini"
    game_dst.write_text(game_txt, encoding="utf-8")
    print("[OK] Patched DefaultGame.ini (TrackedActorLimits 2.5x-3x)")

    # 3. Engine/Config/BaseDeviceProfiles.ini (lift Android_High / Adreno6xx limits)
    dp_src = Q3_INI / "Engine/Config/BaseDeviceProfiles.ini"
    dp_txt = dp_src.read_text(encoding="utf-8")
    dp_txt = dp_txt.replace("r.MaxAnisotropy=2", "r.MaxAnisotropy=8")
    dp_txt = dp_txt.replace("r.Vulkan.DelayAcquireBackBuffer=2", "r.Vulkan.DelayAcquireBackBuffer=1")
    dp_txt = dp_txt.replace("fx.Niagara.QualityLevel=0", "fx.Niagara.QualityLevel=2")
    dp_dst = stage / "Engine/Config/BaseDeviceProfiles.ini"
    dp_dst.parent.mkdir(parents=True, exist_ok=True)
    dp_dst.write_text(dp_txt, encoding="utf-8")
    print("[OK] Patched BaseDeviceProfiles.ini")


def main() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading Quest AssetRegistry.bin...")
    q_objs = load_quest_registry_paths()
    print(f"Loaded {len(q_objs)} Quest asset paths.")

    # --- 1. INI overrides ---
    build_ini_overrides(STAGE)

    # --- 2. Port PC Normandy sublevels with 100% verified Quest remapping ---
    map_specs = [
        (
            "R6/Art/Level/312BeachLanding/Maps/312_DeadBodies",
            {
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Decal/MI_BeachBlood01": "/Game/R6/Art/Level/313Beachhead/UniqueModel/Outside/Decal/MI_BeachBlood02",
                "/Game/R6/Art/Level/313Beachhead/UniqueModel/Outside/Decal/MI_BeachBlood01": "/Game/R6/Art/Level/313Beachhead/UniqueModel/Outside/Decal/MI_BeachBlood02",
                "MI_BeachBlood01": "MI_BeachBlood02",
            },
        ),
        (
            "R6/Art/Level/312BeachLanding/Maps/312_Buliding",
            {},
        ),
        (
            "R6/Art/Level/312BeachLanding/Maps/312_Vegetation",
            {
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_CrateBoardWood": "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_CrateBoardWood_2",
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_CrateBoardWoodWorn": "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_CrateBoardWoodWorn_2",
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_CrateGeneral": "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_CrateGeneral_2",
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/MI_DebrisGateBelgian": "/Game/R6DM/Art/Level/MP12PointeDuHoc/Merge/S_DebrisGateBelgian_Merge_01",
                "MI_DebrisGateBelgian": "M_S_DebrisGateBelgian_Merge_01",
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Debris/S_DebrisGateBelgian07": "/Game/R6DM/Art/Level/MP12PointeDuHoc/Merge/S_DebrisGateBelgian_Merge_01",
                "S_DebrisGateBelgian07": "S_DebrisGateBelgian_Merge_01",
                "/Game/R6/Art/SharedModel/Debris/DebrisRockMedium/MI_DebrisRockMedium": "/Game/R6DM/Art/SharedModel/Debris/DebrisRockMedium/S_DebrisRockMedium2",
                "MI_DebrisRockMedium": "M_S_DebrisRockMedium2",
                "/Game/R6/Art/SharedModel/Decoration/Military/CrateAllies/MI_CrateAlliesM1903SniperRifle": "/Game/R6DM/Art/SharedModel/Decoration/Military/CrateAllies/MI_CrateAlliesM1903SniperRifleCap",
                "MI_CrateAlliesM1903SniperRifle": "MI_CrateAlliesM1903SniperRifleCap",
                "/Game/R6/Art/SharedModel/Vegetation/Grass/GrassField/MI_GrassFieldWither01": "/Game/R6/Art/Level/621V1Research/UniqueModel/Vegetation/MI_GrassFieldWither01",
            },
        ),
    ]

    for rel_no_ext, manual in map_specs:
        src_umap = PC_312 / f"{rel_no_ext}.umap"
        src_uexp = PC_312 / f"{rel_no_ext}.uexp"
        dst_umap = STAGE / "Mohab/Content" / f"{rel_no_ext}.umap"
        dst_uexp = STAGE / "Mohab/Content" / f"{rel_no_ext}.uexp"

        repl = build_auto_r6dm_map(src_umap, q_objs, manual)
        changed, _ = remap_uasset_names(src_umap, dst_umap, repl)
        shutil.copy2(src_uexp, dst_uexp)
        print(f"[OK] Remapped PC {src_umap.name} ({changed} names remapped)")
        verify_all_imports_exist(dst_umap, q_objs)

    # --- 3. Patch Normandy NPC runner & landing craft spawn timers (in-place on Quest BPs) ---
    bp_patches = [
        (
            "R6/Maps/312BeachLanding/BP_312_RunnersManager",
            "Default__BP_312_RunnersManager_C",
            {"SpawnTimerMin": 0.35, "SpawnTimerMax": 0.95},
        ),
        (
            "R6/Maps/312BeachLanding/BP_312_HigginsFar",
            "Default__BP_312_HigginsFar_C",
            {
                "RespawnTimeMin": 1.0,
                "RespawnTimeMax": 2.5,
                "ShoreWaitMin": 4.0,
                "ShoreWaitMax": 5.0,
            },
        ),
    ]
    for rel_no_ext, export_name, floats in bp_patches:
        src_uasset = Q3_312 / f"{rel_no_ext}.uasset"
        src_uexp = Q3_312 / f"{rel_no_ext}.uexp"
        dst_uasset = STAGE / "Mohab/Content" / f"{rel_no_ext}.uasset"
        dst_uexp = STAGE / "Mohab/Content" / f"{rel_no_ext}.uexp"
        dst_uasset.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_uasset, dst_uasset)
        patched = patch_uexp_scalar_props(src_uasset, src_uexp, dst_uexp, export_name, float_overrides=floats)
        print(f"[OK] Patched {src_uasset.name} ({export_name}): {patched}")

    # --- 4. Pack into UE 4.25 Pak v9 + optional STORE OBB wrapper ---
    out_pak = OUT_DIR / "pakchunk999-Android_ASTC_P.pak"
    out_obb = OUT_DIR / "patch.21.12297.com.Virtuos.R6DLM.obb"
    cnt = write_pak_v9(STAGE, out_pak, mount_point="../../../", compress=True)
    with open(out_pak, "rb") as f:
        r = PakReader(f, out_pak.name)
        assert len(r.entries) == cnt
    print(f"[OK] Built {out_pak} ({out_pak.stat().st_size:,} bytes, {cnt} entries, Zlib)")

    with zipfile.ZipFile(out_obb, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(out_pak, arcname=f"Mohab/Content/Paks/{out_pak.name}")
    print(f"[OK] Wrapped {out_obb} ({out_obb.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()

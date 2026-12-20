"""Build Experiment v2: Full PC High-Poly Meshes (Weapons + Normandy Chars + Scene Props)
+ PC Smoke/Mortar/Artillery VFX + PC Normandy Sublevels + Q3 Unlocks -> patch.21 OBB.

Every ported .uasset/.umap is remapped to 100% native Quest AssetRegistry dependencies
so zero PC SM5 shaders or BC7 textures are referenced directly.
"""

from __future__ import annotations

import glob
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
PC_PAKS_DIR = Path(
    r"F:\OcluceLibrary\Software\respawn-entertainment-medal-of-honor-above-and-beyond\Mohab\Content\Paks"
)
PC_312 = WORK / "pc" / "312"
Q3_312 = WORK / "quest" / "312"
Q3_INI = WORK / "quest" / "ini"
STAGE = WORK / "stage_v2"
OUT_DIR = WORK / "out"


def load_quest_registry() -> Tuple[Set[str], Set[str]]:
    ar = (WORK / "quest" / "AssetRegistry.bin").read_bytes()
    q_objs = set(m.group(0).decode("ascii") for m in re.finditer(rb"/Game/[A-Za-z0-9_/.-]+", ar))
    q_pkgs = set(p for p in q_objs if "." not in p)
    return q_objs, q_pkgs


def norm_game_path(mount: str, rel: str) -> str:
    full = (mount + rel).replace("\\", "/")
    idx = full.find("Mohab/Content/")
    if idx >= 0:
        sub = full[idx + len("Mohab/Content/") :]
    elif full.startswith("Content/"):
        sub = full[len("Content/") :]
    else:
        sub = rel
    for ext in (".uasset", ".uexp", ".ubulk", ".umap"):
        if sub.endswith(ext):
            sub = sub[: -len(ext)]
            break
    return "/Game/" + sub.lstrip("/")


def get_pkg_obj_pairs_from_bytes(data: bytes) -> List[Tuple[str, str, str]]:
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


def compute_dep_remaps(data: bytes, q_objs: Set[str]) -> Tuple[bool, Dict[str, str]]:
    """Check if all /Game/ imports exist in Quest (directly or via R6->R6DM)."""
    repl: Dict[str, str] = {}
    for pkg, obj, _cn in get_pkg_obj_pairs_from_bytes(data):
        if f"{pkg}.{obj}" in q_objs:
            continue
        r6dm = pkg.replace("/Game/R6/", "/Game/R6DM/")
        if f"{r6dm}.{obj}" in q_objs:
            repl[pkg] = r6dm
        else:
            return False, {}
    return True, repl


def write_asset_to_stage(
    uasset_bytes: bytes,
    uexp_bytes: bytes,
    ubulk_bytes: bytes | None,
    src_gp: str,
    dst_gp: str,
    dep_repl: Dict[str, str],
    stage: Path,
) -> None:
    rel_no_ext = dst_gp[len("/Game/") :]
    dst_uasset = stage / "Mohab/Content" / f"{rel_no_ext}.uasset"
    dst_uexp = stage / "Mohab/Content" / f"{rel_no_ext}.uexp"
    dst_uasset.parent.mkdir(parents=True, exist_ok=True)

    repl = dict(dep_repl)
    # CRITICAL: UE 4.25 Android ARM64 looks up PhysX cooked collision under "PhysXGeneric",
    # whereas PC cooks identical NXS binary data under "PhysXPC".
    repl["PhysXPC"] = "PhysXGeneric"
    if dst_gp != src_gp:
        repl[src_gp] = dst_gp

    tmp_in = WORK / "_tmp_in.uasset"
    tmp_in.write_bytes(uasset_bytes)
    remap_uasset_names(tmp_in, dst_uasset, repl)

    dst_uexp.write_bytes(uexp_bytes)
    if ubulk_bytes is not None:
        (stage / "Mohab/Content" / f"{rel_no_ext}.ubulk").write_bytes(ubulk_bytes)


def build_ini_overrides(stage: Path) -> None:
    eng_txt = (Q3_INI / "Mohab/Config/DefaultEngine.ini").read_text(encoding="utf-8")
    for old, new in [
        ("r.Streaming.PoolSize=1200", "r.Streaming.PoolSize=2400"),
        ("CPULevel=3", "CPULevel=4"),
        ("GPULevel=3", "GPULevel=4"),
        ("FFRLevel=FFR_Off", "FFRLevel=FFR_Medium"),
        ("s.AsyncLoadingTimeLimit=2.000000", "s.AsyncLoadingTimeLimit=6.000000"),
    ]:
        assert old in eng_txt, f"Missing {old}"
        eng_txt = eng_txt.replace(old, new)

    cvar_block = (
        "\n; === Quest 3 Experiment v2 Unlocks ===\n"
        "r.MaxAnisotropy=8\n"
        "r.Vulkan.DelayAcquireBackBuffer=1\n"
        "r.StaticMeshLODDistanceScale=0.5\n"
        "r.SkeletalMeshLODBias=0\n"
        "fx.Niagara.QualityLevel=2\n"
        "r.ParticleLODBias=0\n"
    )
    eng_txt = eng_txt.replace("r.Streaming.PoolSize=2400", "r.Streaming.PoolSize=2400" + cvar_block, 1)
    eng_dst = stage / "Mohab/Config/DefaultEngine.ini"
    eng_dst.parent.mkdir(parents=True, exist_ok=True)
    eng_dst.write_text(eng_txt, encoding="utf-8")

    game_txt = (Q3_INI / "Mohab/Config/DefaultGame.ini").read_text(encoding="utf-8")
    old_limits = 'TrackedActorLimits=(("Ragdoll", 10),("Helmets", 10),("Weapons", 12),("Shells", 10),("Magazines", 5))'
    new_limits = 'TrackedActorLimits=(("Ragdoll", 28),("Helmets", 25),("Weapons", 24),("Shells", 30),("Magazines", 15))'
    assert old_limits in game_txt
    (stage / "Mohab/Config/DefaultGame.ini").write_text(game_txt.replace(old_limits, new_limits), encoding="utf-8")

    dp_txt = (Q3_INI / "Engine/Config/BaseDeviceProfiles.ini").read_text(encoding="utf-8")
    dp_txt = dp_txt.replace("r.MaxAnisotropy=2", "r.MaxAnisotropy=8")
    dp_txt = dp_txt.replace("r.Vulkan.DelayAcquireBackBuffer=2", "r.Vulkan.DelayAcquireBackBuffer=1")
    dp_txt = dp_txt.replace("fx.Niagara.QualityLevel=0", "fx.Niagara.QualityLevel=2")
    dp_dst = stage / "Engine/Config/BaseDeviceProfiles.ini"
    dp_dst.parent.mkdir(parents=True, exist_ok=True)
    dp_dst.write_text(dp_txt, encoding="utf-8")
    print("[OK] Patched INIs (CPU/GPU=4, FFR_Medium, PoolSize=2400, LODScale=0.5, Aniso=8, LowLatency=1)")


def port_normandy_maps_and_bps(stage: Path, q_objs: Set[str]) -> None:
    map_specs = [
        (
            "R6/Art/Level/312BeachLanding/Maps/312_DeadBodies",
            {
                "/Game/R6/Art/Level/312BeachLanding/UniqueModel/Decal/MI_BeachBlood01": "/Game/R6/Art/Level/313Beachhead/UniqueModel/Outside/Decal/MI_BeachBlood02",
                "/Game/R6/Art/Level/313Beachhead/UniqueModel/Outside/Decal/MI_BeachBlood01": "/Game/R6/Art/Level/313Beachhead/UniqueModel/Outside/Decal/MI_BeachBlood02",
                "MI_BeachBlood01": "MI_BeachBlood02",
            },
        ),
        ("R6/Art/Level/312BeachLanding/Maps/312_Buliding", {}),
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
        dst_umap = stage / "Mohab/Content" / f"{rel_no_ext}.umap"
        dst_uexp = stage / "Mohab/Content" / f"{rel_no_ext}.uexp"
        repl = dict(manual)
        repl["PhysXPC"] = "PhysXGeneric"
        for pkg, obj, _cn in get_pkg_obj_pairs_from_bytes(src_umap.read_bytes()):
            if pkg in repl or f"{pkg}.{obj}" in q_objs:
                continue
            r6dm = pkg.replace("/Game/R6/", "/Game/R6DM/")
            if f"{r6dm}.{obj}" in q_objs:
                repl[pkg] = r6dm
        remap_uasset_names(src_umap, dst_umap, repl)
        shutil.copy2(src_uexp, dst_uexp)
        # Verify 100%
        miss = [
            f"{pkg}.{obj}"
            for pkg, obj, _ in get_pkg_obj_pairs_from_bytes(dst_umap.read_bytes())
            if f"{pkg}.{obj}" not in q_objs
        ]
        assert not miss, f"Missing in {dst_umap.name}: {miss}"
        print(f"[OK] Verified PC map {dst_umap.name}")

    # Patch RunnersManager & HigginsFar spawn cadence
    for rel_no_ext, export_name, floats in [
        ("R6/Maps/312BeachLanding/BP_312_RunnersManager", "Default__BP_312_RunnersManager_C", {"SpawnTimerMin": 0.35, "SpawnTimerMax": 0.95}),
        ("R6/Maps/312BeachLanding/BP_312_HigginsFar", "Default__BP_312_HigginsFar_C", {"RespawnTimeMin": 1.0, "RespawnTimeMax": 2.5, "ShoreWaitMin": 4.0, "ShoreWaitMax": 5.0}),
    ]:
        src_ua = Q3_312 / f"{rel_no_ext}.uasset"
        src_ue = Q3_312 / f"{rel_no_ext}.uexp"
        dst_ua = stage / "Mohab/Content" / f"{rel_no_ext}.uasset"
        dst_ue = stage / "Mohab/Content" / f"{rel_no_ext}.uexp"
        dst_ua.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_ua, dst_ua)
        patched = patch_uexp_scalar_props(src_ua, src_ue, dst_ue, export_name, float_overrides=floats)
        print(f"[OK] Patched {src_ua.name}: {patched}")


def port_pc_meshes_and_vfx(stage: Path, q_objs: Set[str], q_pkgs: Set[str]) -> None:
    pc_paks = sorted(PC_PAKS_DIR.glob("*.pak"))
    counts = {"weapons": 0, "chars": 0, "scene": 0, "vfx": 0}
    sizes = {"weapons": 0, "chars": 0, "scene": 0, "vfx": 0}
    seen_targets: Set[str] = set()

    # Focused SharedModel keywords directly visible in Normandy Beach Landing & WWII combat
    scene_keywords = (
        "/military/",
        "/debris/",
        "/vehicle/",
        "/vegetation/",
        "/beachlandingexplosives/",
        "/infrastructure/",
        "/sandbag",
        "/crate",
        "/rock",
        "/bunker",
        "/lcvp",
        "/higgins",
        "/raft",
    )

    for p in pc_paks:
        with open(p, "rb") as fp:
            r = PakReader(fp, p.name)
            for k, e in r.entries.items():
                if not k.endswith(".uasset"):
                    continue
                gp = norm_game_path(r.mount_point, k)
                gpl = gp.lower()
                if "/audio/" in gpl or "/animation/" in gpl or "/anim" in gpl or "physicsasset" in gpl or "skeleton" in gpl or "foliagetype" in gpl:
                    continue

                cat = None
                if "/r6/weapons/" in gpl and ("staticmesh" in gpl or "skeletalmesh" in gpl):
                    cat = "weapons"
                elif "/r6/characters/" in gpl and ("staticmesh" in gpl or "skeletalmesh" in gpl) and any(
                    t in gpl for t in ("allies_american", "player/", "heads/male", "hats/male", "esparza", "coxswain")
                ):
                    cat = "chars"
                elif "/r6/art/sharedmodel/" in gpl and ("/s_" in gpl or "staticmesh" in gpl or "skeletalmesh" in gpl) and any(
                    kw in gpl for kw in scene_keywords
                ):
                    cat = "scene"
                elif "/fx/particles/" in gpl and any(
                    kw in gpl for kw in ("312_beachlanding", "mortar", "artillery", "smoke")
                ):
                    cat = "vfx"

                if not cat:
                    continue

                targets: List[str] = []
                if gp in q_pkgs:
                    targets.append(gp)
                r6dm_gp = gp.replace("/Game/R6/", "/Game/R6DM/")
                if r6dm_gp != gp and r6dm_gp in q_pkgs:
                    targets.append(r6dm_gp)
                if not targets:
                    continue

                uexp_k = k[:-7] + ".uexp"
                if uexp_k not in r.entries:
                    continue
                uasset_bytes = r.read_file(k)
                ok, dep_repl = compute_dep_remaps(uasset_bytes, q_objs)
                if not ok:
                    continue

                uexp_bytes = r.read_file(uexp_k)
                ubulk_k = k[:-7] + ".ubulk"
                ubulk_bytes = r.read_file(ubulk_k) if ubulk_k in r.entries else None

                for dst_gp in targets:
                    if dst_gp in seen_targets:
                        continue
                    seen_targets.add(dst_gp)
                    write_asset_to_stage(uasset_bytes, uexp_bytes, ubulk_bytes, gp, dst_gp, dep_repl, stage)
                    counts[cat] += 1
                    sizes[cat] += len(uasset_bytes) + len(uexp_bytes) + (len(ubulk_bytes) if ubulk_bytes else 0)

    tmp_in = WORK / "_tmp_in.uasset"
    if tmp_in.exists():
        tmp_in.unlink()

    for cat in ("weapons", "chars", "scene", "vfx"):
        print(f"[OK] Ported PC {cat:8s}: {counts[cat]:4d} assets ({sizes[cat] / 1024 / 1024:6.1f} MB uncompressed)")


def main() -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading Quest AssetRegistry.bin...")
    q_objs, q_pkgs = load_quest_registry()
    print(f"Loaded {len(q_objs)} Quest object paths.")

    build_ini_overrides(STAGE)
    port_normandy_maps_and_bps(STAGE, q_objs)
    port_pc_meshes_and_vfx(STAGE, q_objs, q_pkgs)

    out_pak = OUT_DIR / "pakchunk999-Android_ASTC_P.pak"
    out_obb = OUT_DIR / "patch.21.12297.com.Virtuos.R6DLM.obb"
    print("Packing UE 4.25 Pak v9 (Zlib)...")
    cnt = write_pak_v9(STAGE, out_pak, mount_point="../../../", compress=True)
    with open(out_pak, "rb") as f:
        r = PakReader(f, out_pak.name)
        assert len(r.entries) == cnt
    print(f"[OK] Built {out_pak} ({out_pak.stat().st_size / 1024 / 1024:.2f} MB, {cnt} entries)")

    print("Wrapping STORE OBB (patch.21.12297.com.Virtuos.R6DLM.obb)...")
    with zipfile.ZipFile(out_obb, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(out_pak, arcname=f"Mohab/Content/Paks/{out_pak.name}")
    print(f"[OK] Built {out_obb} ({out_obb.stat().st_size / 1024 / 1024:.2f} MB)")


if __name__ == "__main__":
    main()

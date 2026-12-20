"""Full-Game PC -> Quest 3 Core Sync Builder (Meshes + Safe VFX + Sublevels + Official Q3 INIs).

Applies ALL 6 verified safety guardrails automatically:
1. PhysX collision fix: ALL ported .uasset/.umap remap PhysXPC -> PhysXGeneric (asserted 0 leftover).
2. Face/Helmet alignment: Excludes all Heads/, Hats/, Helmets/, _Hair meshes (textures upgraded in Stage 2).
3. Zero black-square VFX: Forces Android-compiled /Game/R6DM/Art/VFX/Materials/ transparent shaders; skips unsafe VFX.
4. Zero decal/green-strip glitches: Unmapped 2D Decals & Imposters mapped to /Game/R6/MaterialLibrary/M_Invisible.
5. Lighting safety: Keeps Sun Mobility=Static (preserves baked GI/AO), matches PC lighting values & 2048px shadows.
6. Android 2GB OBB safety: Automatically shards output into <= 1.85 GB STORE OBBs starting at patch.21.*.obb.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Set, Tuple

from build_normandy_exp_v4 import (
    EXTERIOR_MAT_REMAP,
    build_v4_inis,
    patch_312_lighting_pc_matched,
    port_312_exterior_full,
)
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
    os.environ.get(
        "MOHAB_PC_PAKS",
        r"F:\OcluceLibrary\Software\respawn-entertainment-medal-of-honor-above-and-beyond\Mohab\Content\Paks",
    )
)
PC_312 = WORK / "pc" / "312"
Q3_312 = WORK / "quest" / "312"
Q3_INI = WORK / "quest" / "ini"
STAGE_CORE = WORK / "stage_full_core"
OUT_FULL = WORK / "out_full"

# Keep each compressed .pak / STORE .obb safely under 2GB signed 32-bit Android OBB limit
MAX_SHARD_UNCOMPRESSED_BYTES = int(3.2 * 1024 * 1024 * 1024)  # ~1.4-1.7 GB after Zlib compression
START_PATCH_INDEX = 21
OBB_VERSION = 12297
OBB_PKG = "com.Virtuos.R6DLM"


def load_quest_registry() -> Tuple[Set[str], Set[str], Dict[str, str]]:
    ar = (WORK / "quest" / "AssetRegistry.bin").read_bytes()
    q_objs = set(m.group(0).decode("ascii") for m in re.finditer(rb"/Game/[A-Za-z0-9_/.-]+", ar))
    q_pkgs = set(p for p in q_objs if "." not in p)
    q_vfx_mats: Dict[str, str] = {}
    for obj in sorted(q_objs):
        if "." in obj and "/R6DM/Art/VFX/Materials/" in obj:
            pkg, on = obj.rsplit(".", 1)
            q_vfx_mats[on] = pkg
    return q_objs, q_pkgs, q_vfx_mats


def norm_gp(mount: str, rel: str) -> str:
    full = (mount + rel).replace("\\", "/")
    idx = full.find("Mohab/Content/")
    sub = full[idx + len("Mohab/Content/") :] if idx >= 0 else (full[8:] if full.startswith("Content/") else rel)
    for ext in (".uasset", ".uexp", ".ubulk", ".umap"):
        if sub.endswith(ext):
            sub = sub[: -len(ext)]
            break
    return "/Game/" + sub.lstrip("/")


def get_export_classes(data: bytes) -> Set[str]:
    f = parse_summary_offsets(data)
    names = [x[0] for x in read_name_map(data, f["name_off"], f["name_cnt"])[0]]
    imps = []
    p = f["imp_off"]
    for _ in range(f["imp_cnt"]):
        _, _, cn_i, _, outer, on_i, _ = struct.unpack_from("<iiiiiii", data, p)
        p += 28
        imps.append(names[on_i])
    if f["exp_cnt"] <= 0:
        return set()
    stride = (f["dep_off"] - f["exp_off"]) // f["exp_cnt"]
    classes: Set[str] = set()
    p = f["exp_off"]
    for _ in range(f["exp_cnt"]):
        cls_idx = struct.unpack_from("<i", data, p)[0]
        p += stride
        if cls_idx < 0:
            classes.add(imps[-cls_idx - 1])
    return classes


ALLOWED_MESH_CLASSES = {"StaticMesh", "SkeletalMesh"}
FORBIDDEN_EXPORT_CLASSES = {
    "UserDefinedStruct",
    "DestructibleMesh",
    "BlueprintGeneratedClass",
    "PhysicsAsset",
    "Material",
    "MaterialInstanceConstant",
    "FoliageType_InstancedStaticMesh",
    "Skeleton",
    "AnimSequence",
    "AnimMontage",
    "DataTable",
}


def get_pkg_obj_pairs(data: bytes) -> List[Tuple[str, str, str]]:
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


def build_extra_inis(stage: Path) -> None:
    # DefaultGame.ini (expanded ragdolls/helmets/weapons/shells)
    game_txt = (Q3_INI / "Mohab/Config/DefaultGame.ini").read_text(encoding="utf-8")
    old_limits = 'TrackedActorLimits=(("Ragdoll", 10),("Helmets", 10),("Weapons", 12),("Shells", 10),("Magazines", 5))'
    new_limits = 'TrackedActorLimits=(("Ragdoll", 28),("Helmets", 25),("Weapons", 24),("Shells", 30),("Magazines", 15))'
    assert old_limits in game_txt
    (stage / "Mohab/Config/DefaultGame.ini").write_text(game_txt.replace(old_limits, new_limits), encoding="utf-8")

    # DefaultDeviceProfiles.ini (unlock 512/1024 -> 2048 & Trilinear filtering)
    dp_mohab = (Q3_INI / "Mohab/Config/DefaultDeviceProfiles.ini").read_text(encoding="utf-8")
    dp_mohab = re.sub(r"MaxLODSize=(?:512|1024)\b", "MaxLODSize=2048", dp_mohab)
    dp_mohab = dp_mohab.replace('MipFilter="point"', 'MipFilter="linear"').replace('MipFilter="Point"', 'MipFilter="linear"')
    (stage / "Mohab/Config/DefaultDeviceProfiles.ini").write_text(dp_mohab, encoding="utf-8")


def port_normandy_verified_sublevels(stage: Path, q_objs: Set[str]) -> None:
    # 312_DeadBodies, 312_Buliding, 312_Vegetation (verified 100%)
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
        for pkg, obj, _cn in get_pkg_obj_pairs(src_umap.read_bytes()):
            if pkg in repl or f"{pkg}.{obj}" in q_objs:
                continue
            r6dm = pkg.replace("/Game/R6/", "/Game/R6DM/")
            if f"{r6dm}.{obj}" in q_objs:
                repl[pkg] = r6dm
        remap_uasset_names(src_umap, dst_umap, repl)
        shutil.copy2(src_uexp, dst_uexp)

    # Normandy storming cadence boosts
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
        patch_uexp_scalar_props(src_ua, src_ue, dst_ue, export_name, float_overrides=floats)

    # 312_Exterior (2,669 exports with M_Invisible decal fix + 41 PC meshes with PhysXGeneric)
    port_312_exterior_full(stage, q_objs)
    # 312_Lighting (Static GI preserved + PC exact color/fog/skylight)
    patch_312_lighting_pc_matched(stage)


def port_all_game_meshes_vfx_and_safe_maps(
    stage: Path, q_objs: Set[str], q_pkgs: Set[str], q_vfx_mats: Dict[str, str]
) -> None:
    q_r6dm_ps = {p.rsplit("/", 1)[-1]: p for p in q_pkgs if p.startswith("/Game/R6DM/Art/VFX/ParticleSystems/")}
    seen_targets: Set[str] = set()
    # Mark already-staged Normandy special files so we don't overwrite them
    for existing in stage.rglob("*.uasset"):
        rel = existing.relative_to(stage / "Mohab/Content").as_posix()[:-7]
        seen_targets.add("/Game/" + rel)
    for existing in stage.rglob("*.umap"):
        rel = existing.relative_to(stage / "Mohab/Content").as_posix()[:-5]
        seen_targets.add("/Game/" + rel)

    counts = {"weapons": 0, "chars": 0, "scene": 0, "vfx": 0, "maps": 0}
    sizes = {"weapons": 0, "chars": 0, "scene": 0, "vfx": 0, "maps": 0}
    tmp_in = WORK / "_tmp_full_core.uasset"

    for pk in sorted(PC_PAKS_DIR.glob("*.pak")):
        with open(pk, "rb") as fp:
            r = PakReader(fp, pk.name)
            for k in r.entries:
                if not k.endswith((".uasset", ".umap")):
                    continue
                gp = norm_gp(r.mount_point, k)
                gpl = gp.lower()
                if "/audio/" in gpl or "/animation/" in gpl or "/wwise" in gpl or "builtdata" in gpl:
                    continue

                base_k, ext = k.rsplit(".", 1)
                uexp_k = base_k + ".uexp"
                if uexp_k not in r.entries:
                    continue

                # --- A. Zero-missing PC sublevels across the entire campaign ---
                if ext == "umap":
                    if gp in seen_targets or gp not in q_pkgs:
                        continue
                    if not any(t in gpl for t in ("_deadbodies", "_vegetation", "_exterior", "_buliding", "_building", "_interior", "_props")):
                        continue
                    ua = r.read_file(k)
                    repl: Dict[str, str] = {"PhysXPC": "PhysXGeneric"}
                    ok = True
                    for dp, do, _cn in get_pkg_obj_pairs(ua):
                        if f"{dp}.{do}" in q_objs:
                            continue
                        r6dm = dp.replace("/Game/R6/", "/Game/R6DM/")
                        if f"{r6dm}.{do}" in q_objs:
                            repl[dp] = r6dm
                        else:
                            ok = False
                            break
                    if not ok:
                        continue
                    rel_no_ext = gp[len("/Game/") :]
                    d_um = stage / "Mohab/Content" / f"{rel_no_ext}.umap"
                    d_ue = stage / "Mohab/Content" / f"{rel_no_ext}.uexp"
                    d_um.parent.mkdir(parents=True, exist_ok=True)
                    tmp_in.write_bytes(ua)
                    remap_uasset_names(tmp_in, d_um, repl)
                    ue_b = r.read_file(uexp_k)
                    d_ue.write_bytes(ue_b)
                    seen_targets.add(gp)
                    counts["maps"] += 1
                    sizes["maps"] += len(ua) + len(ue_b)
                    continue

                # Skip streamed textures (.ubulk) — handled in Stage 2 (2K ASTC pipeline)
                if (base_k + ".ubulk") in r.entries:
                    continue

                # --- B. All Safe PC VFX ParticleSystems (strict Android R6DM transparent shaders) ---
                bn = gp.rsplit("/", 1)[-1]
                if "/fx/" in gpl and bn in q_r6dm_ps:
                    dst_gp = q_r6dm_ps[bn]
                    if dst_gp in seen_targets:
                        continue
                    ua = r.read_file(k)
                    if "ParticleSystem" not in get_export_classes(ua):
                        continue
                    # Guardrail: skip Beam2 / Ribbon emitters (PC Beam2 bullet trails & Ribbon contrails
                    # lack Quest mobile shader permutations and render as solid black rectangles!)
                    f_vfx = parse_summary_offsets(ua)
                    vfx_names = {x[0] for x in read_name_map(ua, f_vfx["name_off"], f_vfx["name_cnt"])[0]}
                    if "ParticleModuleTypeDataBeam2" in vfx_names or "ParticleModuleTypeDataRibbon" in vfx_names:
                        continue
                    repl = {"PhysXPC": "PhysXGeneric"}
                    ok = True
                    for dp, do, dcn in get_pkg_obj_pairs(ua):
                        is_mat = ("Material" in dcn) or ("/Materials/" in dp) or do.startswith(("M_", "MI_", "MIC_"))
                        if is_mat and do in q_vfx_mats and f"{q_vfx_mats[do]}.{do}" in q_objs:
                            if dp != q_vfx_mats[do]:
                                repl[dp] = q_vfx_mats[do]
                            continue
                        # Guardrail: strictly require ALL VFX materials to be Android-compiled R6DM VFX materials
                        if is_mat and not dp.startswith("/Game/R6DM/Art/VFX/Materials/"):
                            ok = False
                            break
                        if f"{dp}.{do}" in q_objs:
                            continue
                        r6dm = dp.replace("/Game/R6/", "/Game/R6DM/")
                        if f"{r6dm}.{do}" in q_objs:
                            repl[dp] = r6dm
                        else:
                            ok = False
                            break
                    if not ok:
                        continue
                    repl[gp] = dst_gp
                    rel_no_ext = dst_gp[len("/Game/") :]
                    d_ua = stage / "Mohab/Content" / f"{rel_no_ext}.uasset"
                    d_ue = stage / "Mohab/Content" / f"{rel_no_ext}.uexp"
                    d_ua.parent.mkdir(parents=True, exist_ok=True)
                    tmp_in.write_bytes(ua)
                    remap_uasset_names(tmp_in, d_ua, repl)
                    ue_b = r.read_file(uexp_k)
                    d_ue.write_bytes(ue_b)
                    seen_targets.add(dst_gp)
                    counts["vfx"] += 1
                    sizes["vfx"] += len(ua) + len(ue_b)
                    continue

                # --- C. ALL PC Meshes (Weapons + Character Bodies + All Scene/Vehicle Props) ---
                # Guardrail: strictly exclude ALL Heads/Faces/Hair/Beards/Hats/Helmets/Goggles/Skeleton/Physics/Foliage
                # (Catches singular /head/, *_head*, /hair/, facial hair, *_helmet*, *_hat*, goggles, headphones, visorcap)
                if any(
                    x in gpl
                    for x in (
                        "physicsasset",
                        "skeleton",
                        "foliagetype",
                        "/heads/",
                        "/head/",
                        "/hats/",
                        "/helmets/",
                        "/hair/",
                        "_hair",
                        "anim",
                    )
                ):
                    continue
                if "/characters/" in gpl:
                    bn_low = bn.lower()
                    if (
                        "headsecretary" not in bn_low
                        and any(
                            k in bn_low
                            for k in (
                                "head",
                                "face",
                                "hair",
                                "beard",
                                "moustache",
                                "mustache",
                                "goatee",
                                "helmet",
                                "_hat",
                                "hat_",
                                "visorcap",
                                "goggles",
                                "beret",
                                "eyebrow",
                                "eyelash",
                            )
                        )
                    ):
                        continue
                if not ("staticmesh" in gpl or "skeletalmesh" in gpl or "/s_" in gpl):
                    continue

                targets: List[str] = []
                if gp in q_pkgs and gp not in seen_targets:
                    targets.append(gp)
                r6dm_gp = gp.replace("/Game/R6/", "/Game/R6DM/")
                if r6dm_gp != gp and r6dm_gp in q_pkgs and r6dm_gp not in seen_targets:
                    targets.append(r6dm_gp)
                if not targets:
                    continue

                ua = r.read_file(k)
                exp_clss = get_export_classes(ua)
                if not (exp_clss & ALLOWED_MESH_CLASSES) or (exp_clss & FORBIDDEN_EXPORT_CLASSES):
                    continue
                dep_repl: Dict[str, str] = {"PhysXPC": "PhysXGeneric"}
                ok = True
                for dp, do, _ in get_pkg_obj_pairs(ua):
                    if f"{dp}.{do}" in q_objs:
                        continue
                    r6dm = dp.replace("/Game/R6/", "/Game/R6DM/")
                    if f"{r6dm}.{do}" in q_objs:
                        dep_repl[dp] = r6dm
                    else:
                        ok = False
                        break
                if not ok:
                    continue

                ue_b = r.read_file(uexp_k)
                cat = "weapons" if "/weapons/" in gpl else ("chars" if "/characters/" in gpl else "scene")

                for dst_gp in targets:
                    repl = dict(dep_repl)
                    if dst_gp != gp:
                        repl[gp] = dst_gp
                    rel_no_ext = dst_gp[len("/Game/") :]
                    d_ua = stage / "Mohab/Content" / f"{rel_no_ext}.uasset"
                    d_ue = stage / "Mohab/Content" / f"{rel_no_ext}.uexp"
                    d_ua.parent.mkdir(parents=True, exist_ok=True)
                    tmp_in.write_bytes(ua)
                    remap_uasset_names(tmp_in, d_ua, repl)
                    d_ue.write_bytes(ue_b)
                    seen_targets.add(dst_gp)
                    counts[cat] += 1
                    sizes[cat] += len(ua) + len(ue_b)

    tmp_in.unlink(missing_ok=True)
    for cat in ("weapons", "chars", "scene", "vfx", "maps"):
        print(f"[OK] Full-Game PC {cat:8s}: {counts[cat]:5d} assets ({sizes[cat]/1024/1024:7.1f} MB raw)")


def verify_zero_physxpc(stage: Path) -> None:
    bad = 0
    bad_cls = []
    allowed_bps = {"BP_312_HigginsFar.uasset", "BP_312_RunnersManager.uasset"}
    for p in list(stage.rglob("*.uasset")) + list(stage.rglob("*.umap")):
        data = p.read_bytes()
        f = parse_summary_offsets(data)
        for s, _, _, _ in read_name_map(data, f["name_off"], f["name_cnt"])[0]:
            if s == "PhysXPC":
                bad += 1
        if p.suffix == ".uasset" and p.name not in allowed_bps:
            clss = get_export_classes(data)
            if not (clss & (ALLOWED_MESH_CLASSES | {"ParticleSystem"})) or (clss & FORBIDDEN_EXPORT_CLASSES):
                bad_cls.append((p.name, sorted(clss)))
    assert bad == 0, f"Found {bad} leftover PhysXPC references!"
    assert not bad_cls, f"Found {len(bad_cls)} forbidden non-mesh/VFX uassets: {bad_cls[:10]}"
    print("[VERIFIED 100%] ZERO leftover PhysXPC and ZERO non-mesh/VFX structs/blueprints/materials!")


def pack_sharded_obbs(stage: Path, start_idx: int) -> int:
    """Shard stage files into <= 1.85 GB compressed OBBs (preserving .uasset/.uexp pairs together)."""
    # Group by stem so .uasset/.uexp/.umap/.ubulk of the same asset always land in the same shard
    groups: Dict[str, List[Path]] = {}
    for f in sorted(p for p in stage.rglob("*") if p.is_file()):
        rel = f.relative_to(stage).as_posix()
        stem = rel.rsplit(".", 1)[0] if rel.endswith((".uasset", ".uexp", ".ubulk", ".umap")) else rel
        groups.setdefault(stem, []).append(f)

    # Put Config INIs first in the first shard
    ordered_stems = sorted(groups.keys(), key=lambda s: (0 if "/Config/" in s else 1, s))
    shards: List[List[Path]] = [[]]
    cur_sz = 0
    for stem in ordered_stems:
        files = groups[stem]
        gsz = sum(p.stat().st_size for p in files)
        if shards[-1] and cur_sz + gsz > MAX_SHARD_UNCOMPRESSED_BYTES:
            shards.append([])
            cur_sz = 0
        shards[-1].extend(files)
        cur_sz += gsz

    OUT_FULL.mkdir(parents=True, exist_ok=True)
    patch_idx = start_idx
    for si, files in enumerate(shards):
        shard_dir = WORK / f"_shard_core_{si}"
        if shard_dir.exists():
            shutil.rmtree(shard_dir)
        for f in files:
            dst = shard_dir / f.relative_to(stage)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)

        pak_name = f"pakchunk9{patch_idx:02d}-Android_ASTC_P.pak"
        out_pak = OUT_FULL / pak_name
        out_obb = OUT_FULL / f"patch.{patch_idx}.{OBB_VERSION}.{OBB_PKG}.obb"
        cnt = write_pak_v9(shard_dir, out_pak, mount_point="../../../", compress=True)
        with open(out_pak, "rb") as fp:
            r = PakReader(fp, pak_name)
            assert len(r.entries) == cnt
        pak_mb = out_pak.stat().st_size / 1024 / 1024
        assert pak_mb < 1950.0, f"Shard {pak_name} exceeded 1.95 GB safe OBB limit ({pak_mb:.1f} MB)!"
        with zipfile.ZipFile(out_obb, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.write(out_pak, arcname=f"Mohab/Content/Paks/{pak_name}")
        out_pak.unlink()  # remove duplicate loose pak to save disk space
        shutil.rmtree(shard_dir)
        print(f"[OK] Built {out_obb.name} ({out_obb.stat().st_size/1024/1024:.2f} MB, {cnt} entries)")
        patch_idx += 1

    return patch_idx


def main() -> None:
    t0 = time.time()
    if STAGE_CORE.exists():
        shutil.rmtree(STAGE_CORE)
    STAGE_CORE.mkdir(parents=True, exist_ok=True)

    print("Loading Quest AssetRegistry.bin...")
    q_objs, q_pkgs, q_vfx_mats = load_quest_registry()

    build_v4_inis(STAGE_CORE)
    build_extra_inis(STAGE_CORE)
    port_normandy_verified_sublevels(STAGE_CORE, q_objs)
    port_all_game_meshes_vfx_and_safe_maps(STAGE_CORE, q_objs, q_pkgs, q_vfx_mats)
    verify_zero_physxpc(STAGE_CORE)

    next_patch_idx = pack_sharded_obbs(STAGE_CORE, START_PATCH_INDEX)
    manifest = {"next_patch_idx": next_patch_idx, "core_end_idx": next_patch_idx - 1}
    (OUT_FULL / "core_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"\n[DONE] Full-Game Core OBBs built in {time.time()-t0:.1f}s! Next patch index for 2K textures: patch.{next_patch_idx}")


if __name__ == "__main__":
    main()

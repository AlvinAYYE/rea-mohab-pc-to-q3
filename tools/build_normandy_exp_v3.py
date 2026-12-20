"""Build Experiment v3:
- Everything in v2.1 (1,080 PC high-poly meshes with PhysXPC->PhysXGeneric collision fix,
  PC Normandy sublevels 312_DeadBodies/312_Vegetation/312_Buliding, faster storming NPC waves)
- PLUS: PC 2K ASTC HD Texture Transcoding (Weapons + Normandy Beach/Props + Player Hands & Normandy Soldiers)
  using multi-core ARM astcenc-avx2.exe (PF_ASTC_6x6 color, PF_ASTC_4x4 normal, PF_G8 grayscale)
- PLUS: Realistic Lighting Overhaul:
  - 312_Lighting.umap: DirectionalLight Static -> Movable (real-time sun specular & 2048px CSM shadows),
    PC Normandy cold lighting temperature (8500K), SkyLight 0.2 -> 0.65, HeightFog 0.027 -> 0.036
  - DefaultEngine.ini: EnableStaticAndCSMShadowReceivers=True, MaxMobileCascades=2,
    MaxCSMResolution=2048, MobileMSAA=4, Streaming.PoolSize=2800, Tonemapper.Sharpen=0.6
  - DefaultDeviceProfiles.ini: Unlock MaxLODSize=512/1024 -> 2048 & MipFilter="point" -> "linear"
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import struct
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from pak_tool import PakReader, write_pak_v9
from tex_transcode import transcode_pc_texture_to_quest_astc
from uasset_remap import parse_summary_offsets, patch_uexp_scalar_props, read_name_map

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
PC_PAKS_DIR = Path(
    r"F:\OcluceLibrary\Software\respawn-entertainment-medal-of-honor-above-and-beyond\Mohab\Content\Paks"
)
Q3_312 = WORK / "quest" / "312"
Q3_INI = WORK / "quest" / "ini"
STAGE_V2 = WORK / "stage_v2"
STAGE_V3 = WORK / "stage_v3"
TEX_CACHE = WORK / "tex_cache_v3"
OUT_DIR = WORK / "out"

MAX_TEX_RES = 2048


def load_quest_pkgs() -> Set[str]:
    ar = (WORK / "quest" / "AssetRegistry.bin").read_bytes()
    return set(
        m.group(0).decode("ascii")
        for m in re.finditer(rb"/Game/[A-Za-z0-9_/-]+", ar)
        if b"." not in m.group(0)
    )


def norm_gp(mount: str, rel: str) -> str:
    full = (mount + rel).replace("\\", "/")
    idx = full.find("Mohab/Content/")
    sub = full[idx + len("Mohab/Content/") :] if idx >= 0 else (full[8:] if full.startswith("Content/") else rel)
    return "/Game/" + sub[:-7].lstrip("/")


def build_v3_inis(stage: Path) -> None:
    # 1. DefaultEngine.ini
    eng_txt = (Q3_INI / "Mohab/Config/DefaultEngine.ini").read_text(encoding="utf-8")
    for old, new in [
        ("r.Streaming.PoolSize=1200", "r.Streaming.PoolSize=2800"),
        ("CPULevel=3", "CPULevel=4"),
        ("GPULevel=3", "GPULevel=4"),
        ("FFRLevel=FFR_Off", "FFRLevel=FFR_Medium"),
        ("s.AsyncLoadingTimeLimit=2.000000", "s.AsyncLoadingTimeLimit=6.000000"),
        ("r.Mobile.EnableStaticAndCSMShadowReceivers=False", "r.Mobile.EnableStaticAndCSMShadowReceivers=True"),
        (";r.Shadow.CSM.MaxMobileCascades=2", "r.Shadow.CSM.MaxMobileCascades=2"),
        (";r.MobileMSAA=4  Disable MSAA", "r.MobileMSAA=4"),
    ]:
        assert old in eng_txt, f"Expected '{old}' in DefaultEngine.ini"
        eng_txt = eng_txt.replace(old, new)

    cvar_block = (
        "\n; === Quest 3 Experiment v3: HD 2K + Realistic Lighting + MSAA + LowLatency ===\n"
        "r.MaxAnisotropy=8\n"
        "r.Vulkan.DelayAcquireBackBuffer=1\n"
        "r.StaticMeshLODDistanceScale=0.5\n"
        "r.SkeletalMeshLODBias=0\n"
        "fx.Niagara.QualityLevel=2\n"
        "r.ParticleLODBias=0\n"
        "r.Shadow.MaxCSMResolution=2048\n"
        "r.Shadow.MaxResolution=2048\n"
        "r.Shadow.RadiusThreshold=0.01\n"
        "r.Shadow.DistanceScale=1.5\n"
        "r.Shadow.CSM.TransitionScale=1.0\n"
        "r.ShadowQuality=3\n"
        "r.LightFunctionQuality=1\n"
        "r.DetailMode=2\n"
        "r.Tonemapper.Sharpen=0.6\n"
    )
    eng_txt = eng_txt.replace("r.Streaming.PoolSize=2800", "r.Streaming.PoolSize=2800" + cvar_block, 1)
    eng_dst = stage / "Mohab/Config/DefaultEngine.ini"
    eng_dst.parent.mkdir(parents=True, exist_ok=True)
    eng_dst.write_text(eng_txt, encoding="utf-8")

    # 2. DefaultGame.ini
    game_txt = (Q3_INI / "Mohab/Config/DefaultGame.ini").read_text(encoding="utf-8")
    old_limits = 'TrackedActorLimits=(("Ragdoll", 10),("Helmets", 10),("Weapons", 12),("Shells", 10),("Magazines", 5))'
    new_limits = 'TrackedActorLimits=(("Ragdoll", 28),("Helmets", 25),("Weapons", 24),("Shells", 30),("Magazines", 15))'
    assert old_limits in game_txt
    (stage / "Mohab/Config/DefaultGame.ini").write_text(game_txt.replace(old_limits, new_limits), encoding="utf-8")

    # 3. DefaultDeviceProfiles.ini — unlock 512/1024 caps to 2048 & Trilinear MipFilter
    dp_mohab_txt = (Q3_INI / "Mohab/Config/DefaultDeviceProfiles.ini").read_text(encoding="utf-8")
    dp_mohab_txt = re.sub(r"MaxLODSize=(?:512|1024)\b", "MaxLODSize=2048", dp_mohab_txt)
    dp_mohab_txt = dp_mohab_txt.replace('MipFilter="point"', 'MipFilter="linear"')
    dp_mohab_txt = dp_mohab_txt.replace('MipFilter="Point"', 'MipFilter="linear"')
    (stage / "Mohab/Config/DefaultDeviceProfiles.ini").write_text(dp_mohab_txt, encoding="utf-8")

    # 4. Engine/Config/BaseDeviceProfiles.ini
    dp_eng_txt = (Q3_INI / "Engine/Config/BaseDeviceProfiles.ini").read_text(encoding="utf-8")
    dp_eng_txt = dp_eng_txt.replace("r.MaxAnisotropy=2", "r.MaxAnisotropy=8")
    dp_eng_txt = dp_eng_txt.replace("r.Vulkan.DelayAcquireBackBuffer=2", "r.Vulkan.DelayAcquireBackBuffer=1")
    dp_eng_txt = dp_eng_txt.replace("fx.Niagara.QualityLevel=0", "fx.Niagara.QualityLevel=2")
    dp_eng_dst = stage / "Engine/Config/BaseDeviceProfiles.ini"
    dp_eng_dst.parent.mkdir(parents=True, exist_ok=True)
    dp_eng_dst.write_text(dp_eng_txt, encoding="utf-8")
    print("[OK] Built v3 INIs (2K TextureLOD unlocked, Trilinear, 4x MSAA, 2048px CSM Shadows, PoolSize=2800)")


def patch_312_lighting(stage: Path) -> None:
    """Enhance Quest 312_Lighting.umap in-place:
    - Primary Sun LightComponent0: Mobility Static -> Movable (real-time specular & CSM shadows),
      Intensity 3.5 -> 4.2, Temperature 6000 -> 8500 (PC cold Normandy atmosphere)
    - SkyLightComponent0: Intensity 0.2 -> 0.65 (PC is 0.7)
    - HeightFogComponent0: FogDensity 0.027 -> 0.036 (PC is 0.0376)
    """
    src_umap = Q3_312 / "R6/Art/Level/312BeachLanding/Maps/312_Lighting.umap"
    src_uexp = Q3_312 / "R6/Art/Level/312BeachLanding/Maps/312_Lighting.uexp"
    dst_umap = stage / "Mohab/Content/R6/Art/Level/312BeachLanding/Maps/312_Lighting.umap"
    dst_uexp = stage / "Mohab/Content/R6/Art/Level/312BeachLanding/Maps/312_Lighting.uexp"
    dst_umap.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_umap, dst_umap)

    # First patch scalar floats on LightComponent0 (the first export named LightComponent0 is the sun),
    # SkyLightComponent0, and HeightFogComponent0.
    tmp_uexp = WORK / "_tmp_lighting.uexp"
    p1 = patch_uexp_scalar_props(
        src_umap, src_uexp, tmp_uexp, "LightComponent0", float_overrides={"Intensity": 4.2, "Temperature": 8500.0}
    )
    p2 = patch_uexp_scalar_props(
        src_umap, tmp_uexp, tmp_uexp, "SkyLightComponent0", float_overrides={"Intensity": 0.65}
    )
    p3 = patch_uexp_scalar_props(
        src_umap, tmp_uexp, dst_uexp, "HeightFogComponent0", float_overrides={"FogDensity": 0.036}
    )
    tmp_uexp.unlink(missing_ok=True)

    # Also switch primary sun LightComponent0's Mobility ByteProperty from EComponentMobility::Static -> Movable
    hdr = dst_umap.read_bytes()
    f = parse_summary_offsets(hdr)
    names = [x[0] for x in read_name_map(hdr, f["name_off"], f["name_cnt"])[0]]
    idx_mob = names.index("Mobility")
    idx_static = names.index("EComponentMobility::Static")
    idx_movable = names.index("EComponentMobility::Movable")

    stride = (f["dep_off"] - f["exp_off"]) // f["exp_cnt"]
    sun_span = None
    for i in range(f["exp_cnt"]):
        eb = f["exp_off"] + i * stride
        _, _, _, _, on_i, on_n, _ = struct.unpack_from("<iiiiiiI", hdr, eb)
        sz, off = struct.unpack_from("<qq", hdr, eb + 28)
        if names[on_i] == "LightComponent0" and on_n == 0:
            sun_span = (off - f["total_hdr_sz"], sz)
            break
    assert sun_span is not None
    uexp = bytearray(dst_uexp.read_bytes())
    base, span_sz = sun_span
    # Find ByteProperty "Mobility" inside sun_span and replace value FName idx_static -> idx_movable
    pat_mob = struct.pack("<ii", idx_mob, 0)
    mpos = uexp.find(pat_mob, base, base + span_sz)
    assert mpos >= 0, "Mobility property not found in primary sun LightComponent0"
    # ByteProperty layout: Name(8) + Type(8) + Size(4=8) + ArrIdx(4=0) + EnumName(8) + GuidFlag(1=0) + ValueFName(8)
    val_off = mpos + 8 + 8 + 8 + 8 + 1
    cur_val, cur_num = struct.unpack_from("<ii", uexp, val_off)
    assert cur_val == idx_static, f"Expected EComponentMobility::Static ({idx_static}), got {cur_val}"
    struct.pack_into("<ii", uexp, val_off, idx_movable, 0)
    dst_uexp.write_bytes(bytes(uexp))

    print(f"[OK] Patched 312_Lighting.umap: Sun={p1} (Static->Movable!), SkyLight={p2}, Fog={p3}")


def _transcode_worker(task: Tuple[str, str, str, List[str], int]) -> Tuple[str, bool, str]:
    pak_path_str, uasset_key, src_gp, dst_gps, max_res = task
    cache_key = src_gp.lstrip("/").replace("/", "__")
    c_dir = TEX_CACHE / cache_key
    c_ua = c_dir / "tex.uasset"
    c_ue = c_dir / "tex.uexp"
    c_ub = c_dir / "tex.ubulk"
    c_meta = c_dir / "meta.txt"

    try:
        if c_meta.exists() and c_ua.exists() and c_ue.exists():
            # Cached under src_gp; if all dst_gps match src_gp we copy directly, else remap name
            nua = c_ua.read_bytes()
            nue = c_ue.read_bytes()
            nub = c_ub.read_bytes() if c_ub.exists() else None
            info = c_meta.read_text(encoding="utf-8").strip()
        else:
            with open(pak_path_str, "rb") as fp:
                r = PakReader(fp, Path(pak_path_str).name)
                ua = r.read_file(uasset_key)
                ue = r.read_file(uasset_key[:-7] + ".uexp")
                ub = r.read_file(uasset_key[:-7] + ".ubulk")
            nua, nue, nub, tpf, (w, h) = transcode_pc_texture_to_quest_astc(
                ua, ue, ub, src_gp, src_gp, max_res=max_res
            )
            c_dir.mkdir(parents=True, exist_ok=True)
            c_ua.write_bytes(nua)
            c_ue.write_bytes(nue)
            if nub is not None:
                c_ub.write_bytes(nub)
            info = f"{tpf} {w}x{h} ub={len(nub) if nub else 0}"
            c_meta.write_text(info, encoding="utf-8")

        # Write to all target Quest paths in STAGE_V3
        for dst_gp in dst_gps:
            rel_no_ext = dst_gp[len("/Game/") :]
            d_ua = STAGE_V3 / "Mohab/Content" / f"{rel_no_ext}.uasset"
            d_ue = STAGE_V3 / "Mohab/Content" / f"{rel_no_ext}.uexp"
            d_ub = STAGE_V3 / "Mohab/Content" / f"{rel_no_ext}.ubulk"
            d_ua.parent.mkdir(parents=True, exist_ok=True)
            if dst_gp != src_gp:
                # Re-transcode/rebase with exact dst_gp so header delta adjusts SkipOffset & all bulk_off in .uexp!
                with open(pak_path_str, "rb") as fp:
                    r = PakReader(fp, Path(pak_path_str).name)
                    ua0 = r.read_file(uasset_key)
                    ue0 = r.read_file(uasset_key[:-7] + ".uexp")
                    ub0 = r.read_file(uasset_key[:-7] + ".ubulk")
                nua_d, nue_d, nub_d, _, _ = transcode_pc_texture_to_quest_astc(
                    ua0, ue0, ub0, src_gp, dst_gp, max_res=max_res
                )
                d_ua.write_bytes(nua_d)
                d_ue.write_bytes(nue_d)
                if nub_d is not None:
                    d_ub.write_bytes(nub_d)
            else:
                d_ua.write_bytes(nua)
                d_ue.write_bytes(nue)
                if nub is not None:
                    d_ub.write_bytes(nub)
        return src_gp, True, info
    except Exception as exc:
        return src_gp, False, str(exc)


def collect_priority_textures(q_pkgs: Set[str]) -> List[Tuple[str, str, str, List[str], int]]:
    """Collect priority PC textures:
    1. All Weapons (2048px)
    2. Normandy Beach / Explosives / Tanktraps / Ramps / Higgins Boats (2048px)
    3. Player hands/torso + Normandy ArmyRangers / Medics / Helmets / Esparza / Coxswain / Key Male Heads (2048px)
    """
    pc_paks = sorted(PC_PAKS_DIR.glob("*.pak"))
    tasks: List[Tuple[str, str, str, List[str], int]] = []
    seen: Set[str] = set()

    normandy_char_tokens = (
        "player/",
        "armyrangers",
        "armymedics",
        "army/helmets",
        "esparza",
        "coxswain",
        "head_male_02",
        "head_male_03",
        "head_male_11",
        "head_male_19",
        "head_male_21",
        "head_male_25",
        "head_male_28",
        "head_male_33",
    )

    for p in pc_paks:
        with open(p, "rb") as fp:
            r = PakReader(fp, p.name)
            for k in r.entries:
                if not k.endswith(".uasset"):
                    continue
                if (k[:-7] + ".ubulk") not in r.entries or (k[:-7] + ".uexp") not in r.entries:
                    continue
                gp = norm_gp(r.mount_point, k)
                if gp in seen:
                    continue
                gpl = gp.lower()
                if "/audio/" in gpl or "builtdata" in gpl or "lightmap" in gpl or "shadowmap" in gpl:
                    continue

                pick = False
                if "/r6/weapons/" in gpl:
                    pick = True
                elif any(
                    kw in gpl
                    for kw in (
                        "312beachlanding",
                        "/beachlandingexplosives/",
                        "/barriertanktrap/",
                        "/rampwood/",
                        "/lcvp/",
                        "/higgins",
                    )
                ):
                    pick = True
                elif "/r6/characters/" in gpl and any(tok in gpl for tok in normandy_char_tokens):
                    pick = True

                if not pick:
                    continue

                targets: List[str] = []
                if gp in q_pkgs:
                    targets.append(gp)
                r6dm = gp.replace("/Game/R6/", "/Game/R6DM/")
                if r6dm != gp and r6dm in q_pkgs:
                    targets.append(r6dm)
                if not targets:
                    continue

                seen.add(gp)
                tasks.append((str(p), k, gp, targets, MAX_TEX_RES))

    return tasks


def main() -> None:
    t0 = time.time()
    assert STAGE_V2.exists(), "Run v2.1 build first so work/stage_v2 exists"
    if STAGE_V3.exists():
        shutil.rmtree(STAGE_V3)
    print("Cloning v2.1 stage (1,080 PhysX-fixed PC meshes + maps) -> stage_v3...")
    shutil.copytree(STAGE_V2, STAGE_V3)
    TEX_CACHE.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    q_pkgs = load_quest_pkgs()
    build_v3_inis(STAGE_V3)
    patch_312_lighting(STAGE_V3)

    tasks = collect_priority_textures(q_pkgs)
    print(f"Transcoding {len(tasks)} priority PC textures -> Quest 3 2K ASTC using {os.cpu_count()} CPU threads...")

    ok_cnt = fail_cnt = 0
    workers = max(2, min(os.cpu_count() or 4, 12))
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
        for i, (gp, ok, info) in enumerate(ex.map(_transcode_worker, tasks), 1):
            if ok:
                ok_cnt += 1
            else:
                fail_cnt += 1
                print(f"  [SKIP] {gp}: {info}")
            if i % 25 == 0 or i == len(tasks):
                print(f"  Progress: {i}/{len(tasks)} (ok={ok_cnt}, skip={fail_cnt}, elapsed={time.time()-t0:.1f}s)")

    out_pak = OUT_DIR / "pakchunk999-Android_ASTC_P.pak"
    out_obb = OUT_DIR / "patch.21.12297.com.Virtuos.R6DLM.obb"
    print("Packing v3 UE 4.25 Pak v9 (Zlib)...")
    cnt = write_pak_v9(STAGE_V3, out_pak, mount_point="../../../", compress=True)
    with open(out_pak, "rb") as f:
        r = PakReader(f, out_pak.name)
        assert len(r.entries) == cnt
    print(f"[OK] Built {out_pak} ({out_pak.stat().st_size / 1024 / 1024:.2f} MB, {cnt} entries)")

    print("Wrapping STORE OBB (patch.21.12297.com.Virtuos.R6DLM.obb)...")
    with zipfile.ZipFile(out_obb, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.write(out_pak, arcname=f"Mohab/Content/Paks/{out_pak.name}")
    print(f"[OK] Built {out_obb} ({out_obb.stat().st_size / 1024 / 1024:.2f} MB) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()

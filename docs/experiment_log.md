# Meta Quest 3 實測與除錯紀錄 (Experiment Log)

## Experiment v1 — 散裝 `_P.pak` 掛載測試（無效）
- **日期**：2026-12-20
- **部署路徑**：`/sdcard/Android/data/com.Virtuos.R6DLM/files/UE4Game/Mohab/Mohab/Content/Paks/pakchunk999-Android_ASTC_P.pak` (181 KB)
- **結果**：實機幾乎無明顯變化。
- **根因分析**：反組譯 `libUE4.so` (`0x7c99568`) 確認 Virtuos 修改了 Android OBB 掛載邏輯，直接從 `/storage/emulated/0/Android/obb/com.Virtuos.R6DLM` 以無上限迴圈掛載 `patch.%d.%d.%s.obb`（`patch.0` ~ `patch.20` 之後新增 `patch.21.12297.com.Virtuos.R6DLM.obb` 即可被原生載入）。

---

## Experiment v2 — `patch.21.*.obb` 掛載 + 1.31 GB PC 高模實測（大突破！）
- **建置腳本**：[build_normandy_exp_v2.py](../tools/build_normandy_exp_v2.py)
- **部署路徑**：`/sdcard/Android/obb/com.Virtuos.R6DLM/patch.21.12297.com.Virtuos.R6DLM.obb` (590.74 MB, 2,178 entries)
- **內容**：
  - PC 全套槍枝高模：**157 個**（77.0 MB）
  - PC 玩家雙手／諾曼底人物／NPC／頭盔／人頭高模：**164 個**（352.2 MB，恢復被 Quest 砍掉的 LOD0）
  - PC 共用軍事／載具／殘骸／植被場景高模：**747 個**（884.1 MB）
  - PC 諾曼底爆炸／迫擊砲／煙霧粒子：**12 個**（1.1 MB）
  - PC 諾曼底 3 張子關卡：`312_DeadBodies` (6.7x 屍體)、`312_Vegetation` (774 Exports)、`312_Buliding`
  - 衝鋒士兵與遠方登陸艇重生速率調快 + Q3 硬體解鎖 (`CPU/GPU=4`, `FFR_Medium`, `Streaming.PoolSize=2400`, `MaxAnisotropy=8`, `Vulkan DelayAcquireBackBuffer=1`)
- **實測結果（使用者回饋）**：
  - **效能表現**：搭配 QGO 拉到 **2200 解析度 + 120 FPS**，全程**完全沒有卡頓，非常流暢**！證明 Quest 3 XR2 Gen 2 完全能負荷 PC 級原版高模。
  - **發現兩個 Bug**：
    1. 上岸後安放炸藥／引信時定位錯亂，無法裝上引信繼續推進。
    2. 敵方子彈無法被掩體遮擋（穿牆／穿障礙物）。

---

## Experiment v2.1 — PhysX 物理碰撞格式修復 (`PhysXPC` → `PhysXGeneric`)
- **根因定位**：
  - 比對 PC 與 Quest 3 的 `FuseLighter_staticMesh`、`ChargeBlockBundle_noLighter_staticMesh`、`S_RampWood01`、`S_BarrierTanktrapCementDamage02` 後發現：
    - PC 版 `UBodySetup::CookedFormatData` 使用格式標籤 **`PhysXPC`**；
    - Quest 3 (Android ARM64) 版使用格式標籤 **`PhysXGeneric`**；
    - 兩邊內嵌的 PhysX 3.4 二進位資料（無論 Convex `NXS\x01CVXM` 或複雜三角網格 `NXS\x01MESH`）**100% 完全相同**！
  - 因為 Android 引擎只查詢 `PhysXGeneric`，導致所有直接移植過來的 PC `StaticMesh` 碰撞體全部失效變成空氣，進而造成「子彈穿過掩體」與「炸藥／引信碰撞互動失效」。
- **修復方式**：
  - 在 `build_normandy_exp_v2.py` 對所有移植過來的 `.uasset` / `.umap` 自動將 NameMap 中的 `PhysXPC` 重映射為 `PhysXGeneric`（並自動重算 UE4 FName 雙雜湊與所有 Header/Export Offset，斷言零殘留 `PhysXPC`）。

---

## Experiment v3 — PC 2K ASTC 高清貼圖 + 電影級即時太陽 CSM 光線 + 4x MSAA
- **建置腳本**：[build_normandy_exp_v3.py](../tools/build_normandy_exp_v3.py)（貼圖轉碼引擎：[tex_transcode.py](../tools/tex_transcode.py)）
- **部署檔案**：`/sdcard/Android/obb/com.Virtuos.R6DLM/patch.21.12297.com.Virtuos.R6DLM.obb`（**1,026.44 MB**, **2,751 entries**）
- **新增升級項目**（完整保留 v2.1 的 1,080 個 PhysX 修復 PC 高模與諾曼底 3 張子關卡）：
  1. **PC 2K 高清 ASTC 貼圖（191/191 張零失敗）**：
     - 全套槍枝（87 張）、諾曼底海灘／炸藥／反戰車拒馬／木斜坡／登陸艇（39 張）、玩家雙手與諾曼底美軍／頭盔／人頭（65 張）。
     - 顏色與遮罩壓為 `PF_ASTC_6x6`（2048×2048）、法線重建 Z 軸並壓為最高品質 `PF_ASTC_4x4`（2048×2048）、灰階保留原生 `PF_G8`。
     - 同步解鎖 `DefaultDeviceProfiles.ini` 的 `MaxLODSize=512/1024 → 2048`，並把 `MipFilter` 從 `"point"` 改為 `"linear"`（三線性過濾＋8x 各向異性過濾）。
  2. **真實光線與抗鋸齒大升級**：
     - `312_Lighting.umap` 主太陽 (`LightComponent0`)：`Mobility` 由 `Static` 升級為 **`Movable`**（開啟即時太陽高光反光＋2048px 動態級聯陰影 CSM），`Intensity 3.5 → 4.2`、`Temperature 6000K → 8500K`（還原 PC 諾曼底冷峻戰場色調）。
     - `SkyLightComponent0`：`Intensity 0.2 → 0.65`（還原環境天空漫射與金屬反光層次）。
     - `HeightFogComponent0`：`FogDensity 0.027 → 0.036`（還原海灘戰場海霧縱深感）。
     - `DefaultEngine.ini`：開啟 `r.Mobile.EnableStaticAndCSMShadowReceivers=True`、`r.Shadow.CSM.MaxMobileCascades=2`、`r.Shadow.MaxCSMResolution=2048`、`r.MobileMSAA=4`、`r.Streaming.PoolSize=2800`、`r.Tonemapper.Sharpen=0.6`。
- **實機錄影檢視（591 秒實測）**：
  - M1 Garand 槍枝 2K 高模＋貼圖反光、隊友臂章與沙包質感大幅提升，且 `PhysXGeneric` 修復讓玩家順利完成引信安放一路推進至下一關 (`313_Beachhead`)。
  - 發現 3 個待修項目：① 諾曼底主太陽改為 `Movable` 在 Mobile LDR 下覆蓋靜態間接光導致背光面純黑剪影；② PC 人頭／頭盔網格與 Quest 骨架/頭盔穿模位移；③ `4x MSAA` 疊加 2200 解析度造成錄影平均掉到 ~48 FPS。

---

## Experiment v4 — 修臉位移＋PC 光線＋SSAO/SSR 實測＋316 組 PC 特效粒子＋2,669 Exports `312_Exterior` 滿海灘鐵絲網
- **建置腳本**：[build_normandy_exp_v4.py](../tools/build_normandy_exp_v4.py)
- **修改重點**：
  1. **修好臉／頭盔位移**：移除 226 個 PC 人頭／頭盔網格覆寫（改回 Quest 原生對齊幾何），保留全部 2K ASTC 高清人臉與頭盔貼圖。
  2. **PC 光線＋消除死黑陰影**：諾曼底 `312_Lighting.umap` 保留主太陽 `Static`（維持烘培環境光），其餘完全比照 PC 數值（太陽 `9500K / 4.6 / Indirect 0.85`、天空光 `0.7 / Indirect 1.0`、冷藍海霧 `0.0376 / (0.207, 0.259, 0.328)`）；陰影解析度依使用者要求維持 **`2048px`**。
  3. **MSAA 釋放＋實驗性 SSAO/SSR**：移除強制 `4x MSAA` 由使用者自由調整，並於 `DefaultEngine.ini` 實測開啟 `AmbientOcclusionLevels=2`、`DefaultFeature.AmbientOcclusion=True`、`SSR.Quality=2`、`SSR.MaxRoughness=0.6`。
  4. **滿海灘鐵絲網 (`312_Exterior.umap`)**：抽出 41/41 個缺失 PC 鐵絲網／比利時大門／水泥拒馬／殘骸模型（附 `PhysXGeneric` 物理碰撞），移植完整 PC `312_Exterior.umap`（**2,669 Exports** vs Quest 原版 123 Exports，100% 依賴零缺失）。
  5. **PC 爆炸／濃煙／火海／水花／衝鋒大軍粒子**：移植 **316 組** PC 粒子系統至 Quest `R6DM/Art/VFX/ParticleSystems/`。

---

## Experiment v4.1 / v4.2 — 全片破圖根治＋官方 Quest 3 底層優化全餐＋R6DM ASTC +2B 偏移修復
- **實機全片檢視（218.5s v4 錄影每 4 秒逐幀掃描）**：
  - 確認死黑陰影、臉部／頭盔穿模位移全數修好，QGO 2200px / 120Hz / CPU 7 / GPU 7 下僅瞬間微卡。
  - 抓出並根治全部 5 個破圖根因：
    1. **海面／著火船邊大黑方塊 (`76s~112s`)**：舊 `/Game/R6/FX/Materials/` 缺 Android 透明粒子 Shader → 改為強制優先走 `/Game/R6DM/Art/VFX/Materials/`（保留 277 組安全粒子，剔除 96 組無 Android Shader 粒子）。
    2. **沙灘綠色長條 (`136s/140s/152s`)**：`S_SeaweedDecal*` 誤套 3D 鮮綠海草材質 → 改為 `M_Invisible`。
    3. **沙地正方形色塊 (`188s`) & 木斜坡鏽棕色假板 (`168s/172s`)**：`S_Sand01..04`、`MI_Decal*`、`S_RampWoodImposter01` 誤套不透明材質 → 全部改為 `M_Invisible`。
    4. **陣亡士兵白臉黑線粉紅點 (`164s`)**：重映射 `R6 → R6DM` 貼圖時 `.uasset` 檔頭增加 `+2 bytes`，但 `.uexp` 內 `bulk_off` 未同步偏移導致 ASTC 16-byte 區塊錯位解碼失敗（整張呈洋紅錯誤色） → 修正全部 **10 張** `R6DM` 2K 貼圖（含 `T_Head_Male_02_col/nml`、玩家皮手套、`M191930cal`），並以 `astcenc` 逐張反解碼斷言 0 張洋紅錯誤塊，同時修補 [build_normandy_exp_v3.py](../tools/build_normandy_exp_v3.py) 原始程式。
- **整合 [q3_official_optimizations.md](q3_official_optimizations.md) 官方底層優化**：
  - `bPhaseSync=True`、`bLateLatching=True`、`r.Mobile.Oculus.EnableSubsampled=1`、`vr.HiddenAreaMask=1`、`bCompositesDepth=False`、`FFRDynamic=True`、`ColorSpace=EColorSpace::P3`、`r.Streaming.PoolSize=2000`、新增 `Android_Adreno7xx_Vulkan`、修復 `AndroidScalability.ini` 偷降 `Anisotropy`/`Niagara` 覆蓋地雷，完整保留 `2048px` 陰影與自調 MSAA。

---

## Experiment v5 — 全遊戲 PC 同步分卷版 (`patch.21` ～ `patch.30`, `12.23 GB`)
- **建置腳本**：
  - 核心資產（模型／VFX／關卡／INI）：[build_full_pc_core_obbs.py](../tools/build_full_pc_core_obbs.py) → `patch.21` ～ `patch.22`（`2,247.1 MB`，`8,469` 條目）
  - 全遊戲 2K ASTC 貼圖：[build_full_pc_textures_2k.py](../tools/build_full_pc_textures_2k.py) → `patch.23` ～ `patch.30`（`10,275.1 MB`，`19,764` 條目，`6,394 / 6,411` 張成功轉檔、`17` 張非 2D／異常貼圖安全略過）
  - 一鍵部署／回滾工具：[q3_test_runner.py](../tools/q3_test_runner.py)（`deploy-full` / `clean`）
- **同步範圍**：
  - 全遊戲 PC 高面數武器（`161`）、角色身體（`817`，自動排除 Head/Hat/Helmet/Hair）、場景載具物件（`2,752`）、安全 PC 粒子特效（`431`）、零缺件戰役子關卡（`23` 張）＋已驗證諾曼底 4 大子關卡（`312_Exterior` 2,669 Exports、`312_DeadBodies`、`312_Buliding`、`312_Vegetation`）＋`312_Lighting`＋官方 Quest 3 底層優化 INI。
  - 全遊戲 **6,394 張 2K ASTC 高清貼圖**（`ASTC_6x6` 色彩、`ASTC_4x4` 重建 Z 法線、`G8` 灰階，含 `R6DM` 自動 `rebase_texture_uexp_for_new_header()` 位移修正）。
- **自動化防線與上機驗證**：
  - 全 10 顆 OBB 皆 `< 1.58 GB`（STORE 無壓縮）、`PakReader` 完整解析通過、`Split asset stems = 0`（零跨卷切斷）。
  - 零殘留 `PhysXPC`；抽測 `patch.25` 中 `R6DM/.../T_Head_Male_02_col` 確認 `BulkDataOffsetInFile + BulkDataStartOffset = 0`、`astcenc` 反解碼 `magenta_samples = 0`。
  - 已透過 USB 全數推送至 Quest 3（USB ADB），10 顆檔案位元組大小 100% 吻合，原版 22 顆 OBB 完好無動，頭顯剩餘可用空間 **`14 GB`**。

---

## Experiment v5.1 — 根治主選單閃退、跑步無頭／臉位移與天空黑色長方形彈道破圖
- **修正項目**（僅重包並覆寫 `patch.21` `1,524.91 MB` 與 `patch.22` `568.08 MB`，`patch.23`～`patch.30` 貼圖完全不需更動）：
  1. **主選單啟動閃退 (`SIGSEGV 0x4c @ UObject::execStructMemberContext`)**：因檔名 `S_` 過濾誤抓 55 個 PC `UserDefinedStruct`（如 `S_Shell_LevelData`）、47 個 `DestructibleMesh`、2 個 PC 藍圖、2 個物理資產與 2 個 PC 材質 → 在 [build_full_pc_core_obbs.py](../tools/build_full_pc_core_obbs.py) 加入二進位 `FObjectExport` 嚴格白名單，徹底清零（`0` 個非模型／VFX 資產混入）。
  2. **跑步中士兵／班長 Sarge 頭雕位移或消失**：原過濾只擋複數 `/heads/` 與 `_hair`，漏掉 **115 個**單數 `/Head/` 主角頭雕（`Sarge_Head`、`Ollie_Head`、`Manon_Head`、`Marcel_Head`、`Juliette_head`）、`/Characters/Hair/` 80+ 個頭髮與鬍子模型，以及個人頭盔／軍帽／護目鏡 → 全面封鎖並斷言 `0` 殘留（角色身體高模保留 `702` 個，全人臉／頭盔 2K ASTC 貼圖照常保留）。
  3. **交火時天空出現橫向純黑長方形**：透過截圖左右眼視差確認為眼前 1～2m 飛過的 PC `Beam2` 彈道特效（`P_DefaultBulletTrail`、`P_Garand_BulletTrail`、`P_USAsmg_BulletTrail`、`P_ScopeRifle_BulletTrail`）與 `Ribbon` 拖尾缺乏 Quest Android 材質變體，外加 50 組引用非 `/Game/R6DM/Art/VFX/Materials/` 的粒子 → 嚴格跳過全部 `Beam2/Ribbon`（16 組）與非 `R6DM` 材質粒子（50 組），保留 `365` 組純淨 Android 安全粒子特效。
  4. **次要修正**：修正 [tex_transcode.py](../tools/tex_transcode.py) `_is_srgb_texture` 的 `_n` 判斷為 `endswith("_n")` 避免誤傷含 `_n` 子字串的檔名。

# 專案架構、技術可行性與優化評估報告

> 專案：`rea-mohab-pc-to-q3`（*Medal of Honor: Above and Beyond* — PC to Meta Quest 3）  
> 策略原則：**先實測、用實機效能數據定位瓶頸，再針對性優化。**

---

## 1. 專案目標與核心路線

### 1.1 核心痛點與目標
《Medal of Honor: Above and Beyond》的 Quest 原生版（`com.Virtuos.R6DLM`）是針對 2021 年 **Quest 2（XR2 Gen 1 / 6GB RAM）** 深度刪減的移植版，與 PC 版在**場景畫面表現力**與**關卡戰場規模**上有顯著落差（例如諾曼底登陸 `P_312_BeachLanding` 的搶灘 NPC 數量、砲火密度、屍體殘骸與貼圖/模型細節）。

本專案目標是在 **Meta Quest 3（XR2 Gen 2 / 8GB RAM）** 上，透過實驗逐步將 PC 版的關卡參數、戰場密度與高畫質資產帶回一體機版本。

### 1.2 為什麼不「直接將 PC 版打包成獨立 Quest APK」？
直接重打包 PC 發行版存在三項技術硬限制：
1. **CPU / 作業系統架構不同（無原始碼無法重編）**：PC 版 `Mohab-Win64-Shipping.exe` 為 `Win64 (x86_64)` 原生 C++ 機器碼，無法直接轉為 Quest 3 的 `Android ARM64` 執行檔。
2. **渲染管線與 Shader 不相容**：PC 版採用 DirectX Deferred（SM5 Shader），Quest 版採用 Android Vulkan Forward LDR（`r.MobileHDR=False`），已編譯（Cooked）的 PC Shader 無法直接於 Quest 上執行。
3. **發行資產已 Cook**：缺少原始 UE4 編輯器專案與 C++ 原始碼，無法無損還原並跨平台重編。

### 1.3 採用的實作架構
**以 Quest 3 原生版 APK 為底層引擎，製作 Q3 專屬強化補丁（`_P.pak`）**：
- 經實機驗證，PC 版與 Quest 版同為 **Unreal Engine 4.25（`Mohab`）**、**Pak Version 9**、**索引未加密**、標準 **Zlib** 壓縮（差異僅在於 Quest 版啟用了 `bFrozenIndex=1` 加速行動端載入）。
- 我們可直接在資產、設定檔（`.ini`）、DataTable 與關卡（`.umap`）層級進行精準比對與覆寫。

### 1.4 逆向工具選型（Python Pak 工具 vs `morluto/rea`）
- **第一～二階段（資產 / 設定 / 關卡比對與修改）**：使用專案自研的 Python Pak v9 工具（`tools/pak_tool.py`）直接讀寫 `.pak` / `.obb` / `.uasset`，速度與精準度遠高於二進位反編譯。
- **進階階段（若有需要）**：若後續發現 `libUE4.so` 或 `classes.dex` 中存在寫死（Hardcode）的限制（如強制 OBB 白名單、C++ 硬鎖 NPC 上限、或實驗性 Hook 注入），再導入 **[morluto/rea](https://github.com/morluto/rea) + Ghidra** 進行原生二進位剖析。

---

## 2. Quest 3 實機與檔案盤點（實證數據）

### 2.1 雙版本規格對照

| 項目 | PC 版（Oculus Win64） | Quest 3 原生版（`com.Virtuos.R6DLM`） |
|---|---|---|
| 引擎與專案名 | UE 4.25 / `Mohab` | UE 4.25 / `Mohab` |
| Pak 格式 | Pak v9，未加密，`bFrozenIndex=0`，Zlib | Pak v9，未加密，`bFrozenIndex=1`，Zlib |
| 渲染管線 | DirectX Deferred（SM5） | Vulkan Forward LDR（`r.MobileHDR=False`、`vr.MobileMultiView=True`） |
| VR SDK | Oculus PC SDK | 舊版 `libvrapi.so` + `libOVRPlugin.so`（非 OpenXR） |
| 檔案規模 | 52 個 `.pak`（約 142.4 GB） | `base.apk`（71 MB）+ 22 個 STORE-mode `.obb`（約 40.8 GB）+ 34 個 360° `.mp4` |
| 裝置宣告（Manifest） | — | 僅宣告 `quest`（Q1）與 `delmar`（Q2），**未認識 Quest 3（`eureka`）** |
| 實機可用空間與存檔 | — | 剩餘 **6.8 GB**（96G / 103G）；已具備 `Checkpoint_P_312_BeachLanding` 與 `Checkpoint_P_313_Beachhead` |

> **PC 檔案狀態註記**：原 PC 目錄 `F:\OcluceLibrary\Software\respawn-entertainment-medal-of-honor-above-and-beyond\` 中，所有大於 50 MB 的檔案皆在 `50,000,000` 位元組後異常填零（`0x00`），目前已安排重新安裝完整 PC 版以進行雙邊資產 Diff。

### 2.2 已從 Quest `main.obb` 抓出的主要畫質／規模枷鎖
1. **貼圖與模型上限（`Mohab/Config/DefaultDeviceProfiles.ini`）**：
   - World / Character / Weapon / Vehicle / Skybox / Lightmap 全鎖在 **`MaxLODSize=1024`**。
   - 所有法線圖（NormalMap）與高光圖（SpecularMap）全鎖在 **`MaxLODSize=512`**。
   - 開啟 `r.StaticMesh.StripMinLodDataDuringCooking=1` 與 `r.SkeletalMesh.StripMinLodDataDuringCooking=1`，高細節模型 LOD 於 Cook 階段已被剝除。
2. **戰場物件上限（`Mohab/Config/DefaultGame.ini`）**：
   - `[/Script/Mohab.RsTrackedActorManagerComponent]`：
     `TrackedActorLimits=(("Ragdoll", 10),("Helmets", 10),("Weapons", 12),("Shells", 10),("Magazines", 5))`
3. **渲染、特效與裝置時脈（`DefaultEngine.ini`、`AndroidScalability.ini`、`BaseDeviceProfiles.ini`）**：
   - `OculusHMDRuntimeSettings`：`PixelDensityMin=0.5`、`PixelDensityMax=1.0`、`CPULevel=3`、`GPULevel=3`、`FFRLevel=FFR_Off`。
   - `r.Streaming.PoolSize=1200`（僅 1.2 GB 貼圖串流池）。
   - `Android_Adreno6xx_Vulkan` 對應 `Android_High`（`sg.*=2`），其中 `fx.Niagara.QualityLevel=0`、`r.MaxAnisotropy=2`。
   - `r.Vulkan.DelayAcquireBackBuffer=2`。

### 2.3 諾曼底登陸（`312BeachLanding`）核心架構定位
從 `Mohab/AssetRegistry.bin` 已定位出關鍵藍圖與子關卡：
- **核心 NPC 與砲火控制藍圖**：
  - `BP_312_RunnersManager`（搶灘衝鋒 NPC 管理器）
  - `BP_312_SimpleSkitRunner`（輕量腳本化衝鋒士兵）
  - `BP_312_RandomMortarManager`（隨機迫擊砲轟炸管理器）
  - `BP_312_WaterMortar`、`BP_312_TurretLocationManager`、`BP_312_AIKillerMagicBullet`
- **子關卡結構**：
  - `P_312_BeachLanding`（主關卡）、`312_DesignLevel`（事件與 Spawner）、`312_DeadBodies`（戰場靜態屍體）、`312_VFX`、`312_Exterior`、`312_Buliding`、`312_Landscape`、`312_Terrain`、`312_Lighting`、`312_Vegetation`、`312_AudioLevel`、`312_Navigation`。

---

## 3. PC 資產與設定移植至 Quest 3：相容性與優化評估

### 3.1 必做的相容性轉換（不做會破圖或閃退）

| 項目 | PC 原生格式 | Quest 3 需求 | 轉換策略 |
|---|---|---|---|
| **貼圖壓縮** | DXT1/DXT5/BC5/BC7 | **ASTC**（Vulkan Mobile 原生） | 批次轉碼：Albedo 用 `ASTC_6x6`、NormalMap 用 `ASTC_4x4`～`6x6`、AO/Roughness 用 `ASTC_8x8` |
| **材質 / Shader** | DirectX Deferred SM5 | Vulkan Mobile Forward LDR | **保留 Quest 版 Master Material / Shader**，只替換引用的 ASTC 貼圖與 Material Instance 參數 |
| **光照貼圖** | HQ HDR Lightmap（`_BuiltData`） | LQ LDR Lightmap | **保留 Quest 烘焙光照**，避免直接蓋寫造成過曝或色偏；改強化動態陰影（CSM）與法線貼圖細節 |

### 3.2 實驗預期與四大瓶頸優化策略（先跑數據，再按瓶頸收斂）

Quest 3（XR2 Gen 2）GPU 算力為 Quest 2 的 **2～2.5 倍**，記憶體 8GB（扣掉系統後遊戲安全可用約 **5.0～5.5 GB**）。我們先將 **PC 關卡數值 + 適度降階模型** 推上實機測試，透過 ADB 收集真實 FPS、CPU/GPU 幀時間（ms）與記憶體（MB），再依序針對撞牆項目優化：

1. **記憶體防爆（OOM 閃退，最優先監控）**
   - 貼圖串流池 `r.Streaming.PoolSize` 由 `1200 MB` 調整至 **`2000～2400 MB`**。
   - 採分級解析度而非全場無腦 4K：武器／角色／登陸艇／近景掩體升至 **2K**；一般場景與地形 **1K～2K**；法線圖全面從 **512 解放至 1K（重點物件 2K）**。
   - 兼顧實機剩餘空間（目前 6.8 GB），補丁只打包視覺有感的核心資產。
2. **模型面數與 Draw Call（3D 幾何與環境 Props）**
   - 近景焦點（角色、武器、載具）優先採用 PC **LOD0**；中遠景建築與大量 Props 採用 **LOD1**，並保留/設定合理的遠景 **LOD2/HLOD** 與剔除距離（Cull Distance）。
   - 重複海灘障礙物（拒馬、沙包、鐵絲網）若補回密度，優先使用 `InstancedStaticMesh` 壓低 Draw Call（行動端 TBDR 建議控制在 ~1,500～2,000 內）。
3. **諾曼底大量 NPC 的 CPU 負載**
   - 善用 Respawn 原生分層設計：**優先拉高 `BP_312_RunnersManager` / `BP_312_SimpleSkitRunner`（腳本化衝鋒兵）的數量與波次**，相較完整尋路戰鬥 AI 對 CPU 友善得多，最能還原萬人搶灘臨場感。
   - 若遠距離衝鋒兵造成主執行緒瓶頸，再對中遠景 NPC 套用較低骨骼 LOD 與動畫降頻更新（URO）。
   - `TrackedActorLimits` 的 `Ragdoll` 上限從 `10` 漸進測試至 `20～25`，並搭配補齊 `312_DeadBodies` 靜態屍體子關卡。
4. **粒子與爆炸 Overdraw（砲火、水花、煙霧）**
   - 保留 Quest 輕量粒子材質，提高 `BP_312_RandomMortarManager` / `BP_312_WaterMortar` 轟炸頻率並實測 `fx.Niagara.QualityLevel=1`。
   - 若近距離爆炸瞬間掉幀，針對半透明大面積煙霧的覆蓋面積與重疊層數收斂。

---

## 4. 畫質超分、低延遲技術與五指手勢追蹤可行性評估

基於對 `base.apk`（`AndroidManifest.xml` 與 `libOVRPlugin.so`）的實際掃描結果：

| 功能／技術 | 支援狀態 | 實證依據與技術說明 |
|---|---|---|
| **固定注視點渲染（Vulkan FFR）** | ✅ **立即可用** | `libOVRPlugin.so` 已含 `FoveationVulkan`，目前遊戲預設關閉（`FFRLevel=FFR_Off`）。開啟 Low/Medium 可省 15%～30% GPU 算力換取中心清晰度或特效。 |
| **Quest 3 高時脈解鎖（CPU/GPU Level）** | ✅ **立即可用** | 目前設定僅 `CPULevel=3, GPULevel=3`；可透過設定或 ADB/QGO 解放至 Q3 高檔位。 |
| **Meta 系統級銳化 / 動態解析度** | ✅ **立即可用** | 可搭配 Quest OS Compositor 銳化（含機上已裝的 QGO / ADB 屬性）與動態解析度，為目前零引擎風險下最接近空間超分的方案。 |
| **低延遲參數微調** | ✅ **可實驗** | 可實測把 `r.Vulkan.DelayAcquireBackBuffer` 從 `2` 降至 `1`（降低約 1 幀顯示延遲），並觀察穩定度與 Phase Sync 表現。 |
| **AMD FSR 2 / FSR 3** | ❌ **無法直接加入** | 需要 OpenXR + 引擎逐幀輸出 Motion Vector 與深度圖；UE 4.25 Mobile Forward LDR + `libvrapi.so` 無此管線。 |
| **Meta AppSW（Application SpaceWarp）** | ❌ **無法直接加入** | 同上，需 OpenXR `XR_FB_space_warp` 與 Motion Vector 緩衝區，舊版 VrApi 引擎不支援。 |
| **FSR 1.0 / Snapdragon GSR Shader** | ❌ **無法靠設定檔塞入** | 需修改引擎後處理管線並重編 Vulkan Shader，無原始碼難以安全注入。 |
| **完整五指光學手勢追蹤（Hand Tracking）** | ⚠️ **極高難度（不建議初期投入）** | 詳見下方 4.1 節。 |

### 4.1 五指手勢追蹤深度評估
- **現況查證**：`libOVRPlugin.so` 內雖有編進舊版 VrApi 的 `ovrp_GetHandState2` / `ovrp_GetHandTrackingEnabled`，但 `AndroidManifest.xml` **未宣告手勢權限**，遊戲本身也未實作手勢輸入與 26 節手指骨骼綁定。
- **兩大硬傷**：
  1. **逆向工程成本極高**：需修改 Manifest 重簽 APK、撰寫原生 ARM64 C++ `.so` Hook 注入 `libUE4.so` 擷取手部關節座標，並改寫主角手部動畫藍圖（ABP）與武器抓取／開火邏輯（遠超資產與關卡強化工程量）。
  2. **無多模態（Multimodal）支援且不適合 FPS**：舊版 `libvrapi.so` 不支援 Meta 2024 於 OpenXR 推出的「手把 + 裸手同時追蹤」。握著 Touch Plus 手把時硬體無法偵測無名指與小指獨立彎曲；純裸手則欠缺搖桿移動與實體板機，嚴重影響射擊、拉栓與換彈操作。
- **結論**：列為長期獨立研究議題，不納入前期主線里程碑。

---

## 5. 分階段實驗與開發路線圖（Roadmap）

- **Phase 1（已完成）**：建立專案與 UE4 Pak v9（含 Frozen Index）解析工具、完成 Quest 3 `base.apk` 與 `main.obb` 盤點、定位諾曼底 `312BeachLanding` 關鍵藍圖與 Quest 2 畫質枷鎖（見 [phase1_analysis.md](phase1_analysis.md)）。
- **Phase 2（補丁管線驗證 + 雙邊 Diff）**：
  1. 撰寫輕量 `_P.pak` 打包工具，實測確認 Quest 3 外部補丁載入路徑與 ADB 即時效能監控（FPS / CPU / GPU / RAM）。
  2. 待完整 PC 版重裝就緒後，比對 PC 與 Quest 的 `BP_312_RunnersManager`、`BP_312_RandomMortarManager`、`312_DesignLevel.umap`、`312_DeadBodies.umap` 及核心貼圖/模型差異。
- **Phase 3（實驗優先：PC 關卡規模 + Q3 引擎解放實測）**：
  - 直接將 PC 版諾曼底關卡參數（NPC 數量、砲火頻率、屍體上限）搭配 FFR、高時脈與低延遲設定推上 Quest 3，直接讀 `Checkpoint_P_312_BeachLanding` 跑實機壓力測試並記錄數據。
- **Phase 4（畫質升級與數據驅動優化）**：
  - 導入 PC 高解析貼圖（BC7 → ASTC 分級壓縮）與適度降階 PC 3D 模型（LOD0/LOD1），依據 Phase 3～4 的實機剖析數據微調記憶體池、LOD、粒子 Overdraw 與 NPC 動畫更新率，達成畫面表現力與流暢度最佳平衡。

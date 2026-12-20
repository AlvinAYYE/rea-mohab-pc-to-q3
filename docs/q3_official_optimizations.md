# Meta Quest 3 官方內建效能與畫質優化研究報告

> 專案：`rea-mohab-pc-to-q3`（*Medal of Honor: Above and Beyond* — `com.Virtuos.R6DLM`）  
> 實測環境：Meta Quest 3（`oculus/eureka`，Snapdragon XR2 Gen 2 / Adreno 740，Horizon OS Android 14 `releases-oculus-14.0-v210`）  
> 驗證依據：`work/quest/base.apk`（`libUE4.so`、`libOVRPlugin.so` v1.55.0、`libvrapi.so`）、`work/quest/ini/`、實機 `adb shell getprop` 與 `work/last_q3_run.log`

---

## 1. 實機現況診斷（v3 瓶頸盤點）

從實機錄得的 `work/last_q3_run.log`（v3：PC 高模 + 2K ASTC + 即時太陽 CSM + 4x MSAA）可觀察到五個明確的官方機制未對齊或反優化問題：

| 觀測指標（實機 Log） | 數值 | 根因分析 |
|---|---|---|
| `FPS` / `LCnt` / `App` / `CPU&GPU` | `40/120`、`DR120`、`App=21~29ms`、`CPU&GPU=46ms`、`GPU%=0.98~0.99`、`CPU%=0.38~0.55` | **嚴重 GPU 瓶頸**；120Hz 單幀預算僅 8.33ms，超時後被 VSync 摔至 1/3 幀率（40 FPS，`Stale=120`）。CPU 尚有大量餘裕。 |
| `VrApi_Session` / `Prd` | `PhaseSync disabled`、`Prd=34ms`、`Lat=1` | 官方 **Phase Sync** 動態幀時序同步未啟用，導致運動到顯示延遲偏高且容易掉幀。 |
| `Fov` | `Fov=2D`（缺少 `S`） | 僅開啟 Level 2 動態 FFR，**未啟用 Vulkan Subsampled Layout**，浪費 Adreno 740 Tile 記憶體頻寬。 |
| `ShrpLCnt` / `SSLCnt` | 遊戲無輸出（對照組 Quest Home 為 `ShrpLCnt=2, ShrpR=0.500`） | 舊版 `libOVRPlugin.so` v1.55 未向合成器請求 **MQSR 銳化／超分**；且 v3 在 `DefaultEngine.ini` 加的 `r.Tonemapper.Sharpen=0.6` 在 `r.MobileHDR=False` 下無效。 |
| `Free` / `MEMINFO` | `Free=398MB`、`TOTAL PSS=3.77GB`、`TOTAL SWAP PSS=1.43GB` | `r.Streaming.PoolSize=2800` 過大，加上 4x MSAA 與 2K 資源造成大量 ZRAM 換頁拖慢效能。 |

---

## 2. 第一層：Horizon OS 系統級官方內建功能（零改包、即時生效）

以下屬性皆已透過實機 `adb shell getprop` 確認存在於 Quest 3 Horizon OS，屬於系統與 Compositor 層級控制，**即使遊戲使用舊版 `libvrapi.so` + `libOVRPlugin.so` v1.55 也能直接受益**。

### 2.1 核心可用項目

| 官方功能 | ADB 屬性 | 機制與優化效益 |
|---|---|---|
| **MQSR 系統級超分與銳化（Compositor Layer Filter）** | `debug.oculus.layerFilter`<br>`debug.oculus.pfr.autofilter` | 在 TimeWarp 合成階段由 Quest 3 硬體管線執行邊緣感知銳化／超分（含 Meta Quest Super Resolution 路徑），成本僅 ~0.1–0.3ms，且不受 `r.MobileHDR=False` 限制。可搭配適度降低渲染倍率（如 `SF=1.10~1.15`）換取高幀率與更高清晰度。 |
| **更新率對齊** | `debug.oculus.refreshRate` | 設為 **`72`**（預算 13.89ms）或 **`90`**（預算 11.11ms），避免硬開 `120` 導致幀時間超標並重摔至 40 FPS。 |
| **系統級 FFR 覆寫** | `debug.oculus.foveation.level`<br>`debug.oculus.foveation.dynamic` | `dynamic=0` 可關閉自動降檔，再用 `level=2`（Medium）或 `3`（High）強制維持邊緣降採樣，穩定節省 20%～35% GPU 像素著色負載。 |
| **顯示色域覆寫** | `debug.oculus.colorspace.overrideColorspace` | 可覆寫為 `P3` 或 `Rec.709`（也可由引擎層永久寫入），零 GPU 成本改善發色與暗部對比。 |
| **邊緣視場微裁切（選用）** | `debug.oculus.eyeFovUp`<br>`debug.oculus.eyeFovDown`<br>`debug.oculus.eyeFovInward`<br>`debug.oculus.eyeFovOutward` | 在幾乎不影響可視範圍下微裁鏡片最外緣 5%～8%，可直接省下約 12%～18% 像素填充率。 |
| **系統級解析度覆寫** | `debug.oculus.textureWidth`<br>`debug.oculus.textureHeight` | 與 QGO 相同原理，用於精準微調單眼渲染解析度以對齊 72Hz／90Hz 預算。 |

### 2.2 常用 ADB 實測與還原指令

> 注意：所有 `debug.oculus.*` 屬性皆為暫存性質，**重開機即自動恢復預設**；測試建議搭配官方 **Meta Quest Developer Hub (MQDH)** 的 VrRuntime Debugging Tool 或 `tools/q3_test_runner.py monitor` 觀察 VrApi 數據。

```powershell
# 鎖定 90Hz（或改為 72 取得 13.89ms 寬裕幀預算）
adb shell setprop debug.oculus.refreshRate 90

# 測試合成器層銳化／自動濾鏡（觀察 Log 是否出現 ShrpLCnt > 0）
adb shell setprop debug.oculus.layerFilter 4
adb shell setprop debug.oculus.pfr.autofilter 1

# 強制固定 FFR Level 2 或 3（關閉動態降檔）
adb shell setprop debug.oculus.foveation.dynamic 0
adb shell setprop debug.oculus.foveation.level 2

# 測試色域覆寫（P3 / Rec.709）
adb shell setprop debug.oculus.colorspace.overrideColorspace P3

# 還原所有覆寫（設為空字串）
adb shell setprop debug.oculus.refreshRate ""
adb shell setprop debug.oculus.layerFilter ""
adb shell setprop debug.oculus.pfr.autofilter ""
adb shell setprop debug.oculus.foveation.dynamic ""
adb shell setprop debug.oculus.foveation.level ""
adb shell setprop debug.oculus.colorspace.overrideColorspace ""
```

---

## 3. 第二層：UE4 `OculusHMD` / Vulkan 引擎內建官方功能（改 `.ini` 永久生效）

經反查 `work/quest/base.apk` 內的 `libUE4.so`（C++ 反射符號 `UOculusHMDRuntimeSettings` 與 UTF-16LE CVar 表），以下 Meta／Oculus 官方功能**皆已完整編譯於遊戲執行檔內**，只需透過 `patch.21.*.obb` 覆寫 `DefaultEngine.ini` 即可啟用，**無須修改或重簽 APK**：

### 3.1 二進位驗證清單與效益

| 官方功能 | 設定鍵名 | `libUE4.so` 二進位驗證依據 | 預期效益與注意事項 |
|---|---|---|---|
| **Vulkan Subsampled FFR** | `r.Mobile.Oculus.EnableSubsampled=1` | 已編入 `VK_EXT_fragment_density_map`、`VK_EXT_fragment_density_map2` 及 `r.Mobile.Oculus.EnableSubsampled` | **高優先**。讓 Adreno 740 以真正的 Subsampled Tile Layout 渲染邊緣區域，大幅降低記憶體頻寬並減少邊緣顆粒感（生效時 Log 預期出現含 `S` 的 `Fov` 標記）。 |
| **Phase Sync 動態幀同步** | `bPhaseSync=True` | `UOculusHMDRuntimeSettings::NewProp_bPhaseSync` 存在；目前 Log 顯示 `PhaseSync disabled` | **高優先**。動態對齊應用渲染與顯示掃描時機，顯著降低 `Prd` 運動延遲（目前 34ms）並減少微卡頓。 |
| **Late Latching 延遲鎖定** | `bLateLatching=True` | `NewProp_bLateLatching`、`PreLateLatchingViewFamily_RenderThread` 與 `r.ForceDisableLateLatching` 皆存在，且遊戲已啟用 Vulkan + Mobile Multi-View | **中～高優先**。在 GPU 繪製前最後一刻寫入最新頭顯與手把姿態，大幅提升轉頭與舉槍瞄準跟手度。若出現特定動畫／武器抖動，可用 `r.ForceDisableLateLatching=1` 回退。 |
| **隱藏區域遮罩（Occlusion Mesh）** | `vr.HiddenAreaMask=1` | `FOculusHMD::SetupOcclusionMeshes()`、`ovrp_GetLayerOcclusionMesh`、`vr.HiddenAreaMask` 皆存在 | **高優先**。跳過圓形鏡片外看不見的矩形四角像素渲染，無損畫質免費省約 10%～15% 片元負載。 |
| **動態 FFR** | `FFRDynamic=True` | `UOculusHMDRuntimeSettings::NewProp_FFRDynamic`、`ovrp_SetTiledMultiResDynamic` | 依 GPU 負載自動在 `FFR_Off`～`FFRLevel` 之間切換，平時高清晰、重載時自動保幀。 |
| **引擎原生動態解析度** | `r.DynamicRes.OperationMode=2`<br>`PixelDensityMin` / `PixelDensityMax` | `OculusHMD::FDynamicResolutionState` 與全套 `r.DynamicRes.*` CVar 皆已編入（原 `DefaultEngine.ini` 被註解） | 可取代固定超高倍率：平時自動拉高清晰度（如 `1.20`），海灘大爆炸時自動微降至 `0.85~0.95` 防止摔幀。 |
| **官方色域校正** | `bEnableSpecificColorGamut=True`<br>`ColorSpace=EColorSpace::P3` | `NewProp_bEnableSpecificColorGamut`、`EColorSpace::{P3,Quest,Rec_709,Rift_CV1,Rec_2020}`、`ovrp_SetClientColorDesc` | 無 GPU 成本改善色彩準確度與暗部層次；可比較 `EColorSpace::P3` 與 `EColorSpace::Rift_CV1`（還原 PC Rift 發色）。 |
| **高畫質畸變濾波（選用）** | `bHQDistortion=True`（或 `vr.oculus.bHQBuffer`） | `NewProp_bHQDistortion`、`HQDistortionCommandHandler`、`HQBufferCommandHandler` | 每幀生成眼部緩衝區 Mipmap，明顯減輕遠處鐵絲網／線條閃爍（shimmering），但會多花約 1～2ms GPU 時間，建議待幀率穩定後再開。 |

### 3.2 建議寫入 `DefaultEngine.ini` 的設定參考

```ini
[/Script/OculusHMD.OculusHMDRuntimeSettings]
bSupportsDash=True
; 關閉 PC 遺留的深度合成，避免 Adreno TBDR 每幀將深度緩衝寫回主記憶體（需實機驗證無副作用）
bCompositesDepth=False
bHQDistortion=False
PixelDensityMin=0.850000
PixelDensityMax=1.250000
CPULevel=4
GPULevel=4
FFRLevel=FFR_Medium
FFRDynamic=True
bPhaseSync=True
bLateLatching=True
bEnableSpecificColorGamut=True
ColorSpace=EColorSpace::P3
bRecenterHMDWithController=True

[/Script/Engine.RendererSettings]
; 開啟 Vulkan Subsampled FFR 與鏡片隱藏區域遮罩
r.Mobile.Oculus.EnableSubsampled=1
vr.HiddenAreaMask=1
; 視需求啟用引擎原生動態解析度（0=關, 1=依設定, 2=強制開啟）
;r.DynamicRes.OperationMode=2
;r.DynamicRes.FrameTimeBudget=10.5
```

---

## 4. 第三層：現有設定的 Adreno 740 / UE4 反優化地雷與修正

在核對 `work/quest/ini/Mohab/Config/DefaultEngine.ini`、`work/quest/ini/Engine/Config/BaseDeviceProfiles.ini`、`work/quest/ini/Engine/Config/Android/AndroidScalability.ini` 與 [build_normandy_exp_v3.py](../tools/build_normandy_exp_v3.py) 後，發現四個立即可修復的效能地雷：

1. **`bCompositesDepth=True`（行動端 TBDR 頻寬殺手）**
   - 位置：`work/quest/ini/Mohab/Config/DefaultEngine.ini`
   - 問題：這是 PC Rift 遺留設定。在 Adreno 740 TBDR 架構下，正常情況 Depth Buffer 留在片上 GMEM 即可直接丟棄；開啟後可能強制每幀 Resolve 並寫回 LPDDR5 主記憶體，平白消耗約 1～2ms GPU 與記憶體頻寬。
   - 修正：改為 `bCompositesDepth=False`，並於實機確認系統選單／UI 疊層無異常。

2. **Adreno 740 沒命中專屬 Profile ＋ `AndroidScalability.ini` 覆蓋 Bug**
   - 位置：`work/quest/ini/Engine/Config/BaseDeviceProfiles.ini` 與 `work/quest/ini/Engine/Config/Android/AndroidScalability.ini`
   - 問題：
     - UE 4.25 只認到 `Adreno 6xx`，Quest 3 的 **Adreno 740** 會落入 `Android_Unknown_Vulkan` → `Android_High`（`sg.*=2`）。
     - [build_normandy_exp_v3.py](../tools/build_normandy_exp_v3.py#L115-L119) 嘗試替換 `BaseDeviceProfiles.ini` 中的 `r.MaxAnisotropy=2` 與 `fx.Niagara.QualityLevel=0`，但這兩個值其實定義在 `AndroidScalability.ini` 的 `[TextureQuality@2]` / `[EffectsQuality@2]` 中，啟動時會反過來覆蓋掉 `DefaultEngine.ini` 的高畫質設定。
   - 修正：
     - 在 `BaseDeviceProfiles.ini` 新增 `Android_Adreno7xx_Vulkan` 匹配規則（`Adreno \(TM\) 7[0-9][0-9]`），並將 `sg.*` 升至 `3` 或直接指定 Q3 專屬 CVar；
     - 同步打包修改後的 `Engine/Config/Android/AndroidScalability.ini`，確保 `@2` / `@3` 不會將 `r.MaxAnisotropy`、`fx.Niagara.QualityLevel` 與 `r.ShadowQuality` 降回低檔。

3. **`r.MobileMSAA=4` 疊加高解析度過重**
   - 問題：在 `SF=1.32` + 2048px Movable Sun CSM 下開 4x MSAA，會大幅縮小 Adreno GMEM Tile 尺寸、倍增 Resolve 頻寬，是 v3 `GPU%=99%` 的主因之一。
   - 修正：改為 **`r.MobileMSAA=2`**，搭配 **Horizon OS MQSR 銳化**＋**2K ASTC 貼圖**＋**8x 各向異性過濾**，可大幅釋放 GPU 算力且畫面銳利度通常更好。

4. **`r.Streaming.PoolSize=2800` 過大與 `r.Tonemapper.Sharpen` 無效**
   - 問題：`PoolSize=2800` 讓剩餘實體 RAM 跌至 398MB、Swap 膨脹到 1.43GB，引發換頁卡頓；`r.Tonemapper.Sharpen=0.6` 在 `r.MobileHDR=False` 下無後處理 Tonemapper Pass 可執行。
   - 修正：將 `r.Streaming.PoolSize` 調回 **`1800~2000`**（觀察 `TOTAL SWAP PSS` 降至接近 0），銳化改交給第一層的 **Horizon OS `debug.oculus.layerFilter`**。

---

## 5. 明確不可行／硬體不支援項目

| 功能 | 狀態 | 原因 |
|---|---|---|
| **Application SpaceWarp (AppSW)** / `debug.oculus.forceSpaceWarp` | ❌ 不可行 | 需要 OpenXR `XR_FB_space_warp` 與引擎每幀輸出 Motion Vector 緩衝區；舊版 UE 4.25 Mobile Forward LDR + `libOVRPlugin.so` v1.55 + VrApi 無此管線。 |
| **Local Dimming (`LD=0`)** | ❌ 硬體不支援 | 僅限配備 Mini-LED 分區背光的 Quest Pro；Quest 3 為標準單區背光 LCD。 |
| **Vulkan SM5 / `r.MobileHDR=True`** | ❌ 不可行 | 全套遊戲材質與 Shader 皆已依 Mobile Forward LDR Cook，無法僅靠 `.ini` 切換管線。 |

---

## 6. 建議實測驗證流程

### Phase A：零重打包 ADB A/B 實測（最快見效）
1. 保持現有 v3 OBB，先透過 ADB 將更新率由 120Hz 改為 **90Hz**（或 **72Hz**），並開測 `debug.oculus.layerFilter`、`debug.oculus.pfr.autofilter`。
2. 執行 `python tools/q3_test_runner.py monitor --duration 90`，記錄：
   - `ShrpLCnt` 是否從無變為 `>= 1`（確認系統級 MQSR 銳化接管成功）；
   - `FPS`、`Stale`、`App` ms、`GPU%` 變化。

### Phase B：打包 v3.1 官方特性驗證版（僅調整 `.ini`）
1. 整合第 3、4 節設定：`r.Mobile.Oculus.EnableSubsampled=1`、`bPhaseSync=True`、`bLateLatching=True`、`vr.HiddenAreaMask=1`、`bCompositesDepth=False`、`ColorSpace=EColorSpace::P3`、`r.MobileMSAA=2`、`r.Streaming.PoolSize=2000`、新增 `Android_Adreno7xx_Vulkan` 與修正 `AndroidScalability.ini`。
2. 透過 `q3_test_runner.py monitor` 逐項驗收 Log 驗明正身：
   - **Phase Sync 生效**：不再出現 `PhaseSync disabled`，且 `Prd` 延遲明顯下降（目標 `< 25ms`）；
   - **Subsampled FFR 生效**：`Fov` 標記包含 `S`（如 `Fov=2DS`）；
   - **記憶體健康**：`TOTAL SWAP PSS` 大幅下降、`Free` 保持充裕；
   - **流暢度達標**：諾曼底搶灘高負載段穩跑 **72/72** 或 **90/90 FPS**、`GPU% < 0.90`。

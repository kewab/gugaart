# 项目构建与上游合并约定

通用项目说明见 `README.md`。以下规则记录用户在 TCL 电视端图标与灵控桌面适配上确认过的偏好和纠正，优先级高于临时推断。

## 口令：「合并上游并打包」

当用户说出 **「合并上游并打包」**（或明确要求合并上游最新代码并打出 TCL 电视包）时，无需再逐项询问，直接按本流程执行到底。

**预期产物**：适配 TCL 85T7G **灵控桌面** 的轻量安装包，放在 `dist/`，大小严格小于 `220,000,000` 字节（通常约 `135 MB`），保留用户选定的 **C2「荧光青柠 · 声波与喙」扁平几何图标**、灵控全幅卡片和中文应用名。打包脚本默认打出 **TVBox 版（`tvTvbox`）**，应用名为「咕咕嘎嘎 TVBox」；需要电视标准版（`tvStandard`，「咕咕嘎嘎」）时传 `standard`，或传 `both` 两个一起打。

### 1. 拉取合并上游

- 上游原仓库：`https://github.com/camille3344520/gugaart.git`（分支 `main`）。`origin` 是用户自己的 fork（`kewab/gugaart`）。
- 先确认本地工作区干净，记录合并前的提交 `PRE=$(git rev-parse HEAD)`，然后：
  ```bash
  git fetch https://github.com/camille3344520/gugaart.git main
  git merge --no-commit --no-ff FETCH_HEAD
  ```
- 不要向 `upstream` 或 `origin` 推送，除非用户明确要求。不要改动两个上游 PR 对应的特性分支（`feat/tcl-lingkong-card`、`feat/app-icon-c2`）。

### 2. 解决图标/卡片冲突（一律保留我方 C2 资源）

上游可能替换、改名或转换图标格式（例如 v2.6.0 把 `.png` 改成 `.webp` 并改背景色）。合并时**保留上游的功能代码与无关清单更新**，但图标与灵控卡片必须恢复成合并前 `PRE` 中的 C2 版本：

1. 删除上游带进来或残留的同名旧吉祥物位图资源，避免 aapt2 报重复资源或运行时按目录优先级覆盖 C2：
   - 所有 `ic_launcher*.webp`、`ic_launcher_round.webp`、`tv_banner.webp`；
   - `res/drawable-nodpi/` 或任何非 `res/drawable/ic_launcher_fg.xml` 路径下的 `ic_launcher_fg.*`（不同目录同资源名不会触发编译报错，但运行时可能顶掉矢量前景）。
2. 从 `PRE` 恢复以下我方文件（若上游也新增同名 `src/tv` 清单冲突，手工合并，但确保 `beidouui_icon` 只在 `src/tv` 生效）：
   ```bash
   git checkout "$PRE" -- \
     shell-android/src/main/res/drawable/ic_launcher_fg.xml \
     shell-android/src/main/res/values/ic_launcher_bg.xml \
     shell-android/src/main/res/mipmap-mdpi shell-android/src/main/res/mipmap-hdpi \
     shell-android/src/main/res/mipmap-xhdpi shell-android/src/main/res/mipmap-xxhdpi \
     shell-android/src/main/res/mipmap-xxxhdpi \
     shell-android/src/main/res/drawable-xhdpi/tv_banner.png \
     shell-android/src/main/res/drawable-xxxhdpi/tv_banner.png \
     shell-android/src/tvbox/res/drawable-xhdpi/tv_banner.png \
     shell-android/src/tvbox/res/drawable-xxxhdpi/tv_banner.png \
     shell-android/src/tv shell-android/src/tvStandard shell-android/src/tvTvbox \
     design/brand/icon-c2-mark-108.svg design/brand/icon-c2-tcl-card.svg
   ```
3. 确认 `mipmap-anydpi-v26/ic_launcher.xml` 和 `ic_launcher_round.xml` 仍为 `@color/ic_launcher_bg` + `@drawable/ic_launcher_fg` 双层结构。
4. 检查没有任何未解决冲突（`UU`/`UD`/`DU` 等）后提交合并。

### 3. 恢复中文应用名

上游 v2.6.0 起把 `shell-android/build.gradle.kts` 里的 `manifestPlaceholders["appLabel"]` 改成了英文 `gugaart` / `gugaart TVBox`。用户要求应用名保持中文：无论上游改成什么，合并后都必须改回：
- `standard`：`manifestPlaceholders["appLabel"] = "咕咕嘎嘎"`
- `tvbox`：`manifestPlaceholders["appLabel"] = "咕咕嘎嘎 TVBox"`

（不要把这一行提交成英文；如果因此产生改动，与合并提交一起提交，保持工作区干净。）

### 4. 执行一键构建脚本

源码合并提交完成后、工作区无未提交源码改动时运行（默认打 TVBox 版）：

```bash
python3 scripts/build_tcl_c2_package.py            # 默认：tvbox（TVBox 版）
python3 scripts/build_tcl_c2_package.py standard   # 标准版
python3 scripts/build_tcl_c2_package.py both       # 两个版本都打
```

脚本会自检 C2 资源与中文应用名，自动准备临时 Android SDK（`/tmp/guga-android-sdk`，若 Mac 重启被清空会自动下载最小组件）并使用 `scripts/gw.mjs` 打对应 flavor（默认 `assembleTvTvboxDebug`，标准版 `assembleTvStandardDebug`），随后自动：
- 只剔除 APK 内的 `lib/x86/` 与 `lib/x86_64/`（保留 `arm64-v8a` + `armeabi-v7a`，不改项目 `build.gradle.kts` 的 ABI 配置），压到约 135 MB；
- `zipalign -f 4` 对齐、使用本机 Debug 证书纯 **v2** 签名（关闭 v1/v3/v4 和 `.idsig` 附带文件）；
- 逐项验证签名、对齐、压缩完整性、`application-label`（TVBox 为「咕咕嘎嘎 TVBox」，标准版为「咕咕嘎嘎」）、`beidouui_icon` 存在、包内无冲突 `.webp` 图标、对应 `src/tvTvbox` 或 `src/tvStandard` 卡片哈希一致且小于 `220,000,000` 字节；
- 清理旧 APK 后把成品放进 `dist/`（默认单版本只保留一个成品 APK：TVBox 文件名为 `gugaart-<versionName>-tv-tvbox-tcl-c2-arm-debug.apk`，标准版为 `gugaart-<versionName>-tv-tcl-c2-arm-debug.apk`；`both` 时保留这两个），并恢复执行前的 `local.properties`（原本没有则删除），保证工作区干净。
- **局域网自动更新集成（默认开启）**：脚本每次自增 `versionCode`（持久化在 `~/.gugaart-lan-update/version-code.json`）并通过 `-Pgugaart.testTag=r<versionCode>` 生成如 `2.6.0-r20601` 的 `versionName`，同时注入 `-Pgugaart.lanUpdateBaseUrl=http://<Mac局域网IP>:18080` 与本地 Ed25519 公钥（密钥对在 `~/.gugaart-lan-update/`，由 JDK 17 原生生成与签名）。App 端检测到这两个 `BuildConfig` 字段非空时，即使 Debug 包也启用原生更新检查与 `PackageInstaller` 安装。打包后脚本自动生成 `dist/v1/manifest/stable.json`（Ed25519 签名清单）与 `dist/v1/files/<apk>` 硬链接，并自动以**常驻模式**（`--minutes 0`）启动 `scripts/serve_dist_temp.py`（已支持 HTTP Range 206 分块下载与 `Cache-Control: no-store`），可用 `--port` 改端口、`--no-serve` 只生成清单不启动服务。
- 合并上游时若冲突，注意保留上述 `shell-android/build.gradle.kts`（`gugaart.versionCode` 覆盖、`LAN_UPDATE_*` BuildConfig）、`MainActivity.kt`（`lanUpdateConfig` / `lanUpdateHost` 分支）以及 `native/app/src/commonMain/kotlin/com/gugugaga/app/update/UpdateCheck.kt`（`CancellationException` 分支先 `ensureActive()`，将请求超时转为 `UpdateCheck.Failed` 而非 rethrow，防止状态永久卡在 `Checking` 无法再次检查）中的局域网更新相关改动。

### 5. 汇报

- 给出 `dist/` 成品 APK 路径、精确大小（MB 和字节数）、版本号、包名（`.debug` 包可与电视正式版共存；同证书同包名后续可直接覆盖升级）。
- **局域网共享 / 更新服务已由打包脚本自动启动**：脚本末尾会输出 `LAN_UPDATE_READY`（含局域网下载与更新地址），此时**不要再手动另起默认 10 分钟退出的 `serve_dist_temp.py` 实例**，以免顶掉常驻服务导致电视后续检查更新失败。直接把 `http://<局域网IP>:18080/<文件名>` 下载链接汇报给用户即可。若用户明确不需要服务或要停止它，停止监听 `18080` 端口的进程即可（`lsof -tiTCP:18080 -sTCP:LISTEN | xargs kill`），日志在 `/tmp/gugaart-serve-dist.log`。
- **电视端使用局域网更新**：首次需在电视上手动安装一次带局域网更新功能的包（旧包未开启更新）；之后在电视「设置 → 检查更新 → 检查」（或 24 小时间隔外的冷启动自动检查）即可发现局域网新版本并覆盖安装，首次安装需在系统弹窗允许「安装未知来源应用」。若 Mac 局域网 IP 变化，重新打包即可把新 IP 写进新包；旧包则需等 IP 恢复或重打后更新。
- 简述本次上游更新内容、是否发生冲突以及如何保留了 C2 图标与中文应用名。完成后不要擅自推送远程。

### 6. 局域网更新与电视真机排障约定

- **原生更新模块接口约束**：TVBox 的 `assetKey` 必须是 `android-tv-tvbox`；`UpdateController` 优先按 `host.assetKey` 匹配 asset，覆盖 `assetKey` 时必须同时覆盖 `UpdateHost`（当前用接口委托实现），只改 `UpdateConfig.assetKey` 会找不到包。局域网检查不得直接用默认参数的 `UpdateCheckTransport`（默认拿 GitHub 公钥做校验排序会拒绝局域网清单），当前直连用 `KtorTransport(platformHttpClient())`。`both` 同次打出的多个 flavor 必须共用一个 `versionCode`（清单顶层只有一个 `versionCode`）。
- **电视 ADB 安装限制**：用户的 TCL 85T7G（`tcl_mt5879_cn`）上，实测 `adb install -r`（含 `-i com.tcl.appmarket2`）会被系统拒绝 `INSTALL_FAILED_VERIFICATION_FAILURE`（与上游 README 的通用说明不同），不得反复尝试 ADB 推包安装；首次装包走 `com.tcl.appmarket2` 手动安装或应用内更新安装。电视无线 ADB（5555）需用户在电视弹窗授权；TVBox 版包名为 `com.gugugaga.art.tv.tvbox.debug`，与标准版独立并存。
- **更新排障顺序**：先看 Mac `/tmp/gugaart-serve-dist.log` 是否有来自**电视自身 IP** 的 `GET /v1/manifest/stable.json`（下载日志里的来源 IP 可能是手机/电脑，需先核对）；请求未到 Mac 时，用只读 ADB 命令查真机状态：`uiautomator dump` 看屏幕文字（用完删 `/sdcard/ui.xml`），`run-as <pkg> cat shared_prefs/gugaart_local.xml` 看 `gugu.update.v1` 的 `lastCheckAt/lastResult`。若旧包卡在「检查中…」，可用 `am force-stop <pkg>` 清内存态后手动点「检查」（`lastCheckAt` 已持久化，24h 内冷启动不会自动重查）。不要用盲方向键模拟导航（易误触进搜索/播放页），优先请用户用遥控器点目标项，或按 `uiautomator` 坐标精确 `input tap`。

---

## 用户纠正记录（避免重犯）

1. **是「灵控桌面」，不是「灵动岛」**：指 TCL 灵控桌面（Lingkong UI，用户曾称「灵动桌面」「灵动岛」，均为笔误/口误），目标机型为 TCL 85T7G 电视；与 iOS Dynamic Island 无关。
2. **灵控「我的应用」页有独立卡片机制**：该页对普通侧载应用走「蓝灰底卡 + 居中 `android:icon` 小方图 + 下方应用名」模板，不读标准 `android:banner`；市场应用的满版品牌卡对应灵控私有接口 `beidouui_icon`（`MainActivity` 上的 meta-data，`value` 为 assets 根目录下的相对文件名）。
3. **卡片规格与隔离规则**：`tcl_launcher_card.png` 必须严格 `306×196`（灵控 `fitXY` 铺卡，圆角由桌面裁），直角满版不预裁圆角，应用名称直接画进图片像素内；标准 TV 与 TVBox TV 卡片分开防止同时安装撞卡；声明只能放 `src/tv/AndroidManifest.xml`，资产放 `src/tvStandard/assets/` 与 `src/tvTvbox/assets/`，手机包不能带声明或卡片。
4. **图标风格选定 C2**：用户最终选定 C2「荧光青柠 · 声波与喙」简洁扁平几何标志，明确放弃原 3D 毛绒小电视机黑底 + `GUGA TV` 微缩铭牌方案，也不走文字堆砌或黑框黑影方案。配色基准：方图标底 `#C8FA33`、卡片底渐变 `#D4FF3F`→`#B6F22A`、音柱深靛 `#14203C`、喙珊瑚红 `#FF4B2E`；标准字统一中文「咕咕嘎嘎」。
5. **应用名保持中文**：用户明确要求安装后的应用名仍是「咕咕嘎嘎」（TVBox 版「咕咕嘎嘎 TVBox」），不接受上游改成 `gugaart`。
6. **上传包体限制 220 MB**：用户的电视推送/上传渠道拒绝超过 220 MB 的包。全 ABI Debug 包约 240 MB 会超限；解决办法是打包后剔除 `x86`/`x86_64` 库做双 ARM 精简包（约 135 MB），而不是把项目源码的 ABI 列表改死。签名对齐以 Android 9+（85T7G）兼容的原版纯 v2 方案为准。
7. **工作区与远程纪律**：用户重视干净的 `git status` 和不擅自推送远程；临时下载的 SDK/脚本不要污染仓库根目录，生成的 `local.properties` 要复原。

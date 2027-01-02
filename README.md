# SmartCapture · 手机控制端（MiniCamControl）

> 本分支 `liuzhiyanzx-手机控制端` 是「手机控制端」的独立干净分支：仓库根目录就是完整安卓工程（源码、资源、构建配置、安装包、文档），只包含手机控制端的内容，不含 `main` 分支的机械臂 / 视觉 / 工作台等其它部分。它装在第二台安卓手机上，用来控制跑着「拍摄端手机版」（MiniCam）的拍摄手机。
> 当前版本：**0.5.0**（versionCode **3**），更新日期：2027-01-02。

## 1. 版本与安装包

| 项 | 内容 |
|---|---|
| 应用名 | 手机控制端（`strings.xml` 的 `app_name`） / MiniCamControl（工程名） |
| 包名 / applicationId | `com.recorder.minicamcontrol` |
| 版本 | `versionName = "0.5.0"`，`versionCode = 3`（见 `app/build.gradle.kts`） |
| 安装包位置 | 分支根目录 `手机控制端.apk` |
| 安装包大小 | 2,759,651 字节（约 2.63 MB，debug 签名） |
| SHA-256 | `f40a5e942e5dc340654266543c626de24f0c03a3f1486ca7ecd4d34bfca74974` |
| 系统要求 | Android 7.0（API 24）及以上；直连热点需 Android 10（API 29）及以上；扫码直连需手机有摄像头（清单已把相机声明为非必需）；扫描附近热点需系统定位开关打开 |

- 安装：把 `手机控制端.apk` 传到控制手机点开安装；已装旧版可直接覆盖安装（保持同一签名即可覆盖）。
- 安装包与源码同版本：由本分支根目录的源码 `gradlew.bat assembleDebug` 打出，产物在 `app/build/outputs/apk/debug/app-debug.apk`；分支根目录的 `手机控制端.apk` 即该产物（取自 `D:/拍摄项目/拍摄项目工程版/安装包/手机控制端.apk`）。
- 配套拍摄端版本：0.3.0 及以上（管理员密码 / 会话令牌）、0.5.0 及以上（远程拍照接口）、0.7.0 及以上（拍摄端「直连热点」二维码与局域网地址面板）；拍摄端版本较旧时，对应页面会给出升级提示，其它功能不受影响。

## 2. 功能概述

装在安卓手机上的控制软件，通过局域网 HTTP 接口控制另一台跑着拍摄端（MiniCam）的手机；功能与电脑端「拍摄端控制台」一致：连接、设备、录制、片段、回执、校验、连跑、日志，另有「拍照」页与「直连热点 / 扫码直连」。

- **界面（方案 A · 流光玻璃）**：深色 Liquid Glass 风格，实时预览全屏铺满（与屏幕同向时等比裁切，方向不一致时完整显示留边）；顶部两枚毛玻璃胶囊显示「实时 / 画面停滞」「当前状态 / 录制计时」；左下角显示「宽×高 · 横拍/竖拍」；右下角胶囊「清晰度 · 标准 ›」点开可切 4 档清晰度；底部悬浮 Dock 9 项（连接 / 设备 / 录制 / 拍照 / 片段 / 回执 / 校验 / 连跑 / 日志），录制中「录制」变红并显示计时。
- **横竖屏自适应**：`screenOrientation="fullSensor"`，`configChanges` 不重建，`onConfigurationChanged` 重算边距；拍摄端竖拍/横拍切换时按 `X-Frame-Rotation` 跟着转正。
- **连接与安全**：填拍摄端 IP、端口和管理员密码（出厂默认 `123456`，自动记住）；点【连接手机】先在本机弹授权确认框，点【允许】才向拍摄端验证（拍摄端无需操作）；`POST /v1/auth/login` 换 `token`，后续请求都带 `X-Session-Token`；同一时间只允许一台控制设备，新设备接入旧设备立即下线；内置「演示模式」（模拟设备，固定密码 `123456`，不弹确认框）。
- **直连热点与扫码直连（0.5.0）**：没有路由器时，拍摄端「直连热点」会显示二维码（`minicam://wifi?ssid=..&pwd=..&port=8765`）。控制端底部「连接」卡片里点【扫码直连（扫一下自动填）】用内置扫码（zxing）识别二维码，App 内用 `WifiNetworkSpecifier` 直接连上该热点（不跳系统设置页，Android 10+），连上后自动取热点网关作为拍摄端地址并填入端口、验证管理员密码；也可点【扫描附近热点】从列表选（`AndroidShare_` 开头的排前标绿）再填热点密码与端口。热点掉线或切后台回来自动重连；断开连接 / 释放时恢复原来的网络。
- **预览清晰度 4 档**：流畅 480×360 / 50、标准 640×360 / 60（默认）、高清 1280×720 / 72、超清 1920×1080 / 82（实际分辨率由拍摄端在相机支持的尺寸里挑最接近的）；只影响实时预览，不改录制画质；录制中禁止切换（409 `BUSY_RECORDING`）。
- **录制与连跑**：任务前缀、最长录制秒数（5–60 秒，到点自动停）、实时计时与手动停止；「录完自动保存到相册」默认开；连跑支持多轮，每轮录完自动拉片、校验并存相册，可中途停止。
- **片段页（只读）**：数据来自拍摄端 `GET /v1/clips`，按时间倒序显示全部片段；未下载的显示「未下载」胶片图标，点【下载】或整行拉取并校验大小与 SHA-256 后存进应用私有目录 `filesDir/clips/<任务>/<片段>.mp4`；已下载的用 `FileProvider` 交给系统播放器播放；不可播放的标红并写明原因。
- **回执 / 校验 / 日志**：回执显示状态、失败原因、文件时长 / 大小 / SHA-256、两边相册状态，可重试存相册或重试存拍摄端相册；校验按与电脑端 `clipcheck.py` 相同的 9 项检查逐条打 ✓/✗（回执状态为 DONE、回执含文件信息、文件已保存到本机、文件大小大于零、字节数与回执一致、SHA-256 与回执一致、MP4 顶层块完整 ftyp/moov/mdat、时长可读出、时长与回执一致 ±250 毫秒）；日志页可导出记录表 CSV（含「相册保存 / 相册文件」两列）、打开保存目录、查看拍摄端事件日志与本机日志。
- **相册保存**：录制收尾校验为 DONE 后自动拉片 → 9 项校验 → 存进控制手机相册 `Movies/MiniCamControl/<任务>_<片段>.mp4`（Android 10+ 走 MediaStore 免权限，Android 8/9 才要存储权限）；同名不重复存；失败可手动重试。
- **远程拍照（0.4.0）**：Dock「拍照」页，上方大快门调拍摄端 `/v1/photo/capture` 远程拍一张（录制中会被拒 `BUSY_RECORDING`），下方 3 列照片墙列出拍摄端 `/v1/photos` 的照片（来自 `/v1/photo/file`），点缩略图全屏看大图，可「保存到本机相册」（`Pictures/MiniCamControl`，同名不重复存）；演示模式自带 3 张演示照片。
- **设备页**：显示拍摄端机型、系统、相机绑定、权限（相机 / 麦克风）、应用与接口版本、预览分辨率、存储空闲、探测耗时，可刷新。

## 3. 目录结构

```
（分支根目录 = 安卓工程根目录）
├── README.md                          本文档（项目说明 + 文件清单 + 更新说明 + 使用注意事项）
├── 保存与清晰度调整方案.md            2026-12-18 的设计分析文档（录制文件保存机制 + 预览清晰度 4 档方案）
├── 手机控制端.apk                      最新安装包（0.5.0 / versionCode 3，2,759,651 字节）
├── .gitignore                         忽略规则（.gradle、build、local.properties、.idea 等）
├── settings.gradle.kts                工程名 MiniCamControl、模块声明（:app）、仓库配置
├── build.gradle.kts                   根构建脚本（只声明 Android 应用插件）
├── gradle.properties                  Gradle 全局参数（含中文路径开关 android.overridePathCheck=true）
├── gradlew / gradlew.bat              Gradle Wrapper 启动脚本
├── gradle/
│   ├── libs.versions.toml             版本目录（Android Gradle 插件 agp = 9.5.0）
│   └── wrapper/
│       ├── gradle-wrapper.jar         Wrapper 程序
│       └── gradle-wrapper.properties  固定 Gradle 9.6.0 及校验和
└── app/                               唯一业务模块
    ├── build.gradle.kts               模块构建配置（SDK 版本、应用 ID、版本号、依赖）
    ├── .gitignore                     忽略模块 build 目录
    └── src/main/
        ├── AndroidManifest.xml        清单：权限、Activity（横竖屏）、明文 HTTP、FileProvider
        ├── keepRules/rules.keep       R8 混淆保留规则（AGP 自动收集，目前为空模板）
        ├── java/com/recorder/minicamcontrol/
        │   ├── MainActivity.kt        主界面 + 9 个 Dock 页 + 轮询线程 + 录制/相册/清晰度/热点流程（3513 行）
        │   ├── Backend.kt             网络后端：HttpBackend（真实拍摄端）与 SimBackend（演示）（958 行）
        │   ├── DirectWifi.kt          直连热点：二维码解析、HotspotLink（WifiNetworkSpecifier）、WifiScan（314 行）
        │   ├── QrScanner.kt           内置全屏扫码（Camera + zxing，仅识别二维码）（296 行）
        │   ├── PhotoCenter.kt         拍照页：远程快门、照片墙、全屏看图、存本机相册（754 行）
        │   ├── PhotoSaver.kt          照片保存到系统相册 Pictures/MiniCamControl（121 行）
        │   ├── Gallery.kt             录像保存到系统相册 Movies/MiniCamControl（151 行）
        │   ├── Verify.kt              片段 9 项校验 ClipVerify（116 行）
        │   └── Ui.kt                  配色、圆角背景、输入框、密码框、按钮、底部抽屉等界面工具（238 行）
        └── res/
            ├── drawable/              12 个 xml：ic_camera、ic_check、ic_film、ic_link、ic_list、ic_play、
            │                          ic_receipt、ic_record、ic_run、ic_shutter、ic_x 与图标底图 ic_launcher_background
            ├── mipmap-anydpi-v26/     自适应图标描述（ic_launcher.xml、ic_launcher_round.xml）
            ├── mipmap-{m,h,xh,xxh,xxxh}dpi/
            │                          ic_launcher.webp、ic_launcher_round.webp、ic_launcher_foreground.png
            ├── values/strings.xml     应用名（app_name = 手机控制端）
            ├── values/themes.xml      主题 Theme.MiniCamControl（深色）
            └── xml/                   备份/解包规则（backup_rules.xml、data_extraction_rules.xml）
                                       与 FileProvider 路径（file_paths.xml，files-path 的 clips/）
```

归类说明：沿用安卓 Gradle 工程约定（`app/src/main/java`、`app/src/main/res`，根目录放 Gradle 配置、安装包与文档），没有改动任何约定路径。本分支为独立干净分支（不继承 `main` 的提交），根目录只放手机控制端一个工程的内容。

## 4. 模块与文件用途

| 文件 | 作用 |
|---|---|
| `MainActivity.kt` | 界面搭建与 9 个 Dock 页（连接 / 设备 / 录制 / 拍照 / 片段 / 回执 / 校验 / 连跑 / 日志）；预览与状态轮询线程；录制与连跑、自动拉片校验存相册、清晰度切换、片段下载与播放、管理员密码登录与本机授权确认；直连热点流程（扫码 / 扫描 / 连接 / 掉线重连 / 释放）；运行时权限申请 |
| `Backend.kt` | `Backend` 接口、`HttpBackend`（真实拍摄端：`HttpURLConnection` + `X-Session-Token`，覆盖 `/v1/*` 接口与 401 原因码）与 `SimBackend`（演示模式模拟设备）；数据模型 `PreviewLevel` / `Frame` / `RemoteClip` / `RemotePhoto`；清晰度档位表 `PREVIEW_LEVELS` |
| `DirectWifi.kt` | `WifiTicket` 与 `WifiTickets.parse`（解析 `minicam://wifi?ssid=..&pwd=..&port=..`，兼容标准 `WIFI:` 与 JSON）；`HotspotLink`（`WifiNetworkSpecifier` + `ConnectivityManager.requestNetwork` 连热点，`bindProcessToNetwork` 把进程流量绑到热点并取默认网关作为拍摄端 IP，Android 10+）；`WifiScan`（扫描附近 Wi-Fi，`AndroidShare_` / `DIRECT-` 标为可能是拍摄端） |
| `QrScanner.kt` | 内置全屏扫码：系统 Camera + `SurfaceView` 预览，zxing `MultiFormatReader` 只识别 QR，返回二维码文本 |
| `PhotoCenter.kt` | 「拍照」页：远程快门（`/v1/photo/capture`）、3 列照片墙（`/v1/photos` + `/v1/photo/file` 缩略图与原图）、全屏看图、调 `PhotoSaver` 存本机相册 |
| `PhotoSaver.kt` | 照片存系统相册 `Pictures/MiniCamControl`：MediaStore 写入、按 `RELATIVE_PATH + DISPLAY_NAME` 查重、错误码转中文 |
| `Gallery.kt` | 录像存系统相册 `Movies/MiniCamControl`：Android 10+ 走 MediaStore（`IS_PENDING` 事务，失败回滚），Android 8/9 写公共目录并通知媒体扫描 |
| `Verify.kt` | `ClipVerify`：与电脑端 `clipcheck.py` 一致的 9 项校验（回执状态 DONE、回执含文件信息、文件已存在、大小大于零、字节数一致、SHA-256 一致、MP4 顶层块 ftyp/moov/mdat 完整、时长可读出、时长与回执一致 ±250ms），产出 `CheckItem` 列表 |
| `Ui.kt` | 颜色 `Palette` 与工具对象 `Ui`：圆角背景、输入框、`pwdInput`（管理员密码框，只允许数字、圆点遮住）、主按钮 / 描边按钮、底部抽屉卡片等 |
| `app/build.gradle.kts` | `namespace/applicationId = com.recorder.minicamcontrol`、`compileSdk = release(37)`、`minSdk 24`、`targetSdk 37`、`versionCode 3`、`versionName "0.5.0"`、Java 11、依赖声明 |
| `settings.gradle.kts` / `build.gradle.kts` | 仓库（google、mavenCentral、gradlePluginPortal）、`rootProject.name = "MiniCamControl"`、`include(":app")`；根插件 `com.android.application` |
| `gradle.properties` | JVM 参数、并行 / 缓存 / 配置缓存开关；`android.overridePathCheck=true`（允许中文路径构建） |
| `保存与清晰度调整方案.md` | 2026-12-18 的分析与方案文档：录制文件保存链路、成片进相册方案、预览清晰度 4 档设计；文中目录名为整理前的旧路径，现状以本 README 和代码为准 |

## 5. 权限说明（`AndroidManifest.xml`）

| 权限 | 用途 |
|---|---|
| `INTERNET` | 访问拍摄端局域网 HTTP 接口 |
| `ACCESS_NETWORK_STATE` | 判断网络状态 |
| `ACCESS_LOCAL_NETWORK` | Android 17（API 37）起访问局域网设备必须声明并在运行时申请，属于「附近的设备」权限组；不给会一直超时 |
| `CHANGE_WIFI_STATE`、`ACCESS_WIFI_STATE`、`CHANGE_NETWORK_STATE` | 直连拍摄端热点（`WifiNetworkSpecifier`）、扫描附近热点、读 Wi-Fi 状态 |
| `NEARBY_WIFI_DEVICES`（`neverForLocation`） | Android 13+ 扫描 / 连接附近 Wi-Fi |
| `ACCESS_FINE_LOCATION`、`ACCESS_COARSE_LOCATION` | Android 11/12 连热点与扫描附近热点；扫描列表在 Android 13+ 也需系统定位开关打开 |
| `CAMERA` | 「扫码直连」扫拍摄端屏幕上的二维码（`uses-feature camera.any required=false`） |
| `WRITE_EXTERNAL_STORAGE`（`maxSdkVersion=28`） | 仅 Android 8/9 写相册目录；Android 10+ 用 MediaStore 免权限 |

- `FileProvider` 授权 `${applicationId}.fileprovider`，路径在 `res/xml/file_paths.xml`（`files-path` 的 `clips/`），供片段页把下载好的 mp4 交给系统播放器播放。
- 清单设置 `allowBackup="false"`、`usesCleartextTraffic="true"`；Activity `.MainActivity` 为 `screenOrientation="fullSensor"`、`configChanges="orientation|screenSize|keyboardHidden|screenLayout"`（横竖屏不重建）；`android.hardware.wifi` 声明为非必需。

## 6. 依赖与构建环境

| 依赖 | 版本 | 用途 |
|---|---|---|
| Android Gradle Plugin（`com.android.application`，内置 Kotlin 编译支持） | 9.5.0 | 构建插件 |
| `androidx.core:core` | 1.13.1 | 只用到 `FileProvider`（把下载的片段以 content:// Uri 交给系统播放器） |
| `com.google.zxing:core` | 3.5.3 | 扫二维码（纯 Java 解码器，离线） |

其余全部使用安卓框架自带 API（`View` / `Canvas` / `HttpURLConnection` / `org.json` / 系统 Camera），不依赖 CameraX 或 Compose。

| 环境项 | 要求 |
|---|---|
| JDK | JDK 21（已验证 Temurin 21.0.13.1） |
| Gradle | Wrapper 固定 9.6.0（首次构建需联网，或已有本地缓存） |
| Android SDK | 需 Platform 37（`compileSdk = release(37)`）及构建工具；`ANDROID_HOME` 指向 SDK，或本地新建不入库的 `local.properties`（`sdk.dir=...`） |
| 工程路径 | 允许中文路径，依赖 `gradle.properties` 中的 `android.overridePathCheck=true` |

命令行构建（Windows，路径按实际替换）：

```bat
set JAVA_HOME=C:\Users\Administrator\Work Time\jdk21\jdk-21.0.13.1+2
set ANDROID_HOME=C:\Users\Administrator\AppData\Local\Android\Sdk
gradlew.bat assembleDebug
```

- 产物：`app\build\outputs\apk\debug\app-debug.apk`（重打包后复制覆盖 `手机控制端.apk`）。
- Android Studio：直接 Open 本分支根目录，等待 Sync 后运行。
- 未入库（本机生成物）：`local.properties`、`build/`、`app/build/`、`.gradle/`、`.kotlin/`、`.idea/`（均被 `.gitignore` 忽略）。

## 7. 使用说明

1. **准备拍摄端（手机 A）**：装「拍摄端手机版」（0.7.x），保持前台亮屏；画面右下角参数卡片或主界面能看到本机 IP 与端口（默认 8765）；管理员密码在拍摄端「参数 → 管理员密码」（出厂默认 `123456`）。
2. **手机控制端（手机 B）连接**：连同一个 Wi-Fi，打开手机控制端 → 底部「连接」→ 填 IP、端口、管理员密码 → 点【连接手机】→ 手机 B 自己弹出授权确认框，点【允许】才开始验证并连接（拍摄端不需要任何操作）。地址和密码会自动记住，下次打开自动连接同样先弹本机确认框。
3. **没有路由器时（直连热点）**：拍摄端打开「直连热点」显示二维码 → 控制端底部「连接」里填好管理员密码 →【扫码直连（扫一下自动填）】对准二维码；连上热点后会自动把拍摄端地址（热点网关，如 `192.168.43.1`）和端口填好并去验证密码。也可以【扫描附近热点】→ 选 `AndroidShare_` 开头的热点 → 填拍摄端页面上显示的热点密码和端口。热点只连不供外网，连接期间这台手机暂时不能上网，用完在控制端里断开即可恢复；拍摄端每次重开热点，热点名和密码都会变，需要重新扫。
4. **演示模式**：没有拍摄端手机时，在「连接」里点【演示模式】，固定密码 `123456`，不弹确认框，界面与流程都能点一遍（数据为模拟）。
5. **录制与连跑**：底部「录制」→ 选任务前缀、最长秒数 → 开始 / 停止；录制结束拍摄端校验 DONE 后，控制端自动拉片、9 项校验并存入本机相册（可在录制卡片关掉「录完自动保存到相册」）。连跑页可设轮数与每轮秒数，自动循环录制与保存。
6. **片段 / 回执 / 拍照**：未下载的片段点【下载】或整行拉取，校验通过后可点蓝色播放钮用系统播放器播放；回执页可重试存相册；拍照页大快门远程拍照，照片墙看图并存本机相册。
7. **首次权限弹窗**：按系统版本会依次申请「附近的设备 / 位置信息」（Android 17、Android 13+/11-12）、相机（扫码时）、存储（仅 Android 8/9 存相册）；被拒绝后可重新申请或到系统设置里打开。

## 8. 版本记录

> 接口只增不改；控制端对旧版拍摄端缺少的新接口会给出中文升级提示。

- **0.3.0 及以前（基线）**：8 个 Dock 页（连接 / 设备 / 录制 / 片段 / 回执 / 校验 / 连跑 / 日志）；4 档预览清晰度；成片自动拉片校验并存本机相册 `Movies/MiniCamControl`；管理员密码 + 多机控制（`/v1/auth/login`、`X-Session-Token` 单会话、本机授权确认框、被新设备接管下线、`/v1/auth/logout`）；片段页只读列表与下载播放。
- **0.4.0 远程拍照**：Dock 新增「拍照」页（`PhotoCenter.kt`、`PhotoSaver.kt`、`ic_shutter.xml`），大快门远程拍照 + 3 列照片墙 + 全屏看图 + 保存到本机相册 `Pictures/MiniCamControl`；对接拍摄端 `/v1/photo/capture`、`/v1/photos`、`/v1/photo/file`（拍摄端 0.5.0 起）。
- **0.5.0 直连热点 + 扫码直连（当前版本，versionCode 3）**：新增 `DirectWifi.kt`（二维码解析 `WifiTicket` / `WifiTickets`、`HotspotLink` 用 `WifiNetworkSpecifier` 在 App 内连热点并自动填地址、`WifiScan` 扫描附近热点）、`QrScanner.kt`（内置扫码）；「连接」卡片新增【扫码直连（扫一下自动填）】【扫描附近热点】，掉线 / 切后台回来自动重连；清单新增 Wi-Fi / 网络 / 相机 / 附近设备等权限。

## 9. 本次仓库整理与核对（2027-01-02）

- **清理旧分支**：原分支 `liuzhiyanzx-（手机控制端）` 由 `main` 创建，混入了 `main` 上整库的其它内容（`android_minicam/` 旧拍摄端、`docs/`、`edge/`、`esp/`、`esp32/`、`host/`、`termux/`、`tests/`、`tools/`、`training/`、`workbench/`、`PORTS_AND_DEBUG.md`、`requirements.txt`、根 `README.md`、`.gitignore`、`.gitattributes` 等，204 个跟踪文件里 145 个与手机控制端无关），已整分支删除（远端与本地）。
- **新建干净分支**：`liuzhiyanzx-手机控制端` 为独立分支（不继承 `main` 的历史，首个提交即全部内容），分支根目录就是安卓工程根目录，只放手机控制端内容：源码 9 个 `.kt`、资源（`drawable` 12 个、5 套密度 `mipmap`、`values`、`xml`）、`AndroidManifest.xml`、`keepRules/rules.keep`、`app/build.gradle.kts`、根目录 `settings.gradle.kts` / `build.gradle.kts` / `gradle.properties` / `gradlew(.bat)` / `gradle/` / `.gitignore`、安装包 `手机控制端.apk`、`README.md`、`保存与清晰度调整方案.md`，共 59 个文件。
- **同步内容**：来自 `D:/拍摄项目/拍摄项目工程版/手机控制端/` 的 0.5.0 工程，逐文件比对一致（`local.properties` 为本机路径不入库；`README.md` 按独立分支重写）。
- **安装包**：根目录 `手机控制端.apk` 取自 `D:/拍摄项目/拍摄项目工程版/安装包/手机控制端.apk`（唯一 APK 来源），2,759,651 字节，SHA-256 `f40a5e942e5dc340654266543c626de24f0c03a3f1486ca7ecd4d34bfca74974`；已用 aapt2 核对 `versionCode=3`、`versionName=0.5.0`、`minSdk 24`、`targetSdk 37` 与权限清单。
- **未包含（不属于手机控制端 / 其他人的内容）**：`main` 分支上的全部目录与文件；`安装包/` 里的 `拍摄端手机版.apk`、`电脑端控制台.exe`、`使用说明.txt`、`录制数据/`。
- **未入库（本机生成物）**：`local.properties`、`build/`、`app/build/`、`.gradle/`、`.kotlin/`、`.idea/`。
- **核对结果**：新分支根目录与本地 0.5.0 工程逐项一致，无其他人的内容、无无关文件；`main` 分支未做任何改动。

## 10. 注意事项与已知差异

1. **Android 17 局域网权限**：不给 `ACCESS_LOCAL_NETWORK`（「附近的设备」）时，控制端连不上同一 Wi-Fi 下的任何设备，表现为一直超时；被拒绝后可在提示卡片里重新申请或去系统设置打开。
2. **扫描附近热点要开定位**：安卓规定扫描附近 Wi-Fi 必须打开系统定位开关；Android 13+ 扫描还需「附近的设备」权限；不想开定位就改用【扫码直连】（只需相机权限）。
3. **直连热点限制**：需 Android 10 及以上（更低版本会提示不支持）；热点是拍摄端的 `LocalOnlyHotspot`，没有外网，连接期间控制手机暂时不能上网；拍摄端每次重开热点名称和密码都会变；控制端尽量保持前台，切后台再回来会自动重连；断开 / 释放时恢复原网络。个别厂商系统对 `WifiNetworkSpecifier` 兼容性不同，失败时进度框会直接写原因。
4. **单会话**：同一时间只允许一台控制设备；新设备验证通过后旧设备立刻下线（被接管 / 拍摄端改密码 / 手动断开后需重新验证）。
5. **录制限制**：录制中不能切预览清晰度（409 `BUSY_RECORDING`）、不能远程拍照（409 `BUSY_RECORDING`）；录制中控制端会轮询状态并计时。
6. **演示模式**：固定密码 `123456`、不弹本机授权确认框；片段是模拟字节（下载走流程但播放会提示不能真播），照片是演示图；设备页「应用版本」固定显示 `0.3.0`（`SimBackend` 里的常量，真机连接时显示拍摄端真实版本），属演示数据的小差异。
7. **真机验证范围**：0.2.0 基线曾在小米 9（Android 11）真机实测；0.4.0 拍照、0.5.0 直连热点 / 扫码只做了编译打包，未逐项真机复测。首次使用建议按「连接 → 录制 → 拍照 → 扫码直连 / 扫描附近热点」顺序过一遍。
8. **签名**：工程未配置 `signingConfigs`，`assembleDebug` 为 debug 签名，`assembleRelease` 产物未签名，正式发布签名方式待补充。
9. **文档范围**：`保存与清晰度调整方案.md` 是 2026-12-18 的方案分析（文中路径为整理前的旧目录名），行为请以本 README 和当前代码为准；接口字段语义以团队接口契约文档为准，本分支只含控制端代码与说明。

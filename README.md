# SmartCapture · 手机拍摄端（MiniCam）项目说明

> 本分支对应仓库的「手机端」部分（分支 `liuzhiyanzx-（手机拍摄端）`）。仓库根目录就是整理后的完整安卓工程，可直接用 Android Studio 打开，或用 Gradle 命令行构建。
> 当前版本：**0.7.1**（versionCode **6**），更新日期：2026-12-30。

## 1. 版本与安装包

| 项 | 内容 |
|---|---|
| 应用名 | 拍摄端（界面显示） / MiniCam（工程名、旧应用名） |
| 包名 / applicationId | `com.recorder.minicam` |
| 版本 | `versionName = "0.7.1"`，`versionCode = 6`（见 `app/build.gradle.kts`；`MainActivity.kt` 的 `APP_VERSION` 同为 `"0.7.1"`） |
| 安装包位置 | 仓库根目录 `拍摄端手机版.apk` |
| 安装包大小 | 4,778,536 字节（约 4.56 MB，debug 签名） |
| SHA-256 | `f715eeeab666159cbe1c86c039e2d2c137cb0702e0f18acf66d6443b74bea4c9` |
| 系统要求 | Android 7.0（API 24）及以上，带后置摄像头的真机；没有麦克风的设备也能装，只是录出来没有声音 |

- 安装：把 `拍摄端手机版.apk` 传到手机点开安装；原来的 MiniCam 可直接覆盖安装（保持同一签名即可覆盖）。
- 安装包与源码同版本：安装包由本目录源码 `gradlew.bat assembleDebug` 打出，产物在 `app/build/outputs/apk/debug/app-debug.apk`。
- 首次打开会依次申请相机、麦克风（录音）与「附近的设备」权限：相机、麦克风请点允许；拒绝麦克风也能正常录像，只是录无声视频（会弹提示），点左上角胶囊或到系统设置里可重新授权。

## 2. 功能概述

MiniCam 是装在拍摄手机上的「拍摄端」安卓应用：在本机用 CameraX 驱动后置相机做录像、取帧预览与拍照，同时内置一个基于 `ServerSocket` 的轻量 HTTP 服务，让同一局域网内的控制端（电脑端「拍摄端控制台」、安卓「手机控制端」、鸿蒙「手机控制端」）通过 HTTP 接口远程开始/停止录制、查看实时预览、拉取片段、远程拍照，并核对文件。

- 界面（「原味相机」改版）：全屏取景 + 顶部两枚状态胶囊 + 底部快门行与「片段 · 录制 · 日志」底栏；参数收进右下角弹出卡片；竖屏锁定、前台常亮。
- 录像：CameraX `VideoCapture`，首选 FHD（不支持时回落 SD 及以下），支持「开始录制 → 达到最大时长自动停止 / 手动停止 → 收尾完成」的完整状态机与回执；本机快门也可直接录制（任务号 `L+yyyyMMdd-HHmmss`）。
- 录像声音（0.7.1）：默认带声音（CameraX `PendingRecording.withAudioEnabled()`，AAC 音轨与视频写在同一个 mp4）；有麦克风权限就带音轨，没有权限或麦克风被占用时自动退回无声录制，不拦录制。
- 实时预览：`ImageAnalysis` 分析流取最新帧，经 `/v1/preview.jpg` 以 JPEG 返回；4 档清晰度（流畅 / 标准 / 高清 / 超清）可切换；重力传感器识别手机姿态，响应头带方向角（竖拍 / 横拍 / 倒拿都正立）。
- 拍照：底部「录像 | 拍照」分段开关切换；拍照同时存手机相册 `Pictures/MiniCam` 与 App 内索引，支持控制端远程拍照（`/v1/photo/capture`、`/v1/photos`、`/v1/photo/file`）。
- 片段管理：列表统计、首帧缩略图、系统播放器播放、单删 / 多选批量删 / 一键删除（同步清工作副本、相册副本、对应回执）。
- 相册保存：录像收尾校验通过（DONE）后自动把成片复制进系统相册 `Movies/MiniCam/<任务>_<片段>.mp4`；工作副本超过保留时长（1 / 6 / 24 / 72 小时）后由启动清理任务删除，之后下载自动回退读相册。
- 管理员密码 + 多机控制（0.3.0）：`/v1/auth/login` 验证密码并签发单会话令牌；除登录/登出外所有 `/v1/*` 接口都要带 `X-Session-Token`；参数卡片可改密码（出厂 `123456`，4–8 位数字）、查看已连接设备、手动断开。
- 直连热点（0.7.0）：用系统 `LocalOnlyHotspot` 在拍摄端开一个只给控制端连的本地热点，页面显示热点名 / 密码 / 二维码（`minicam://wifi?ssid=...&pwd=...&port=8765`）；没开热点时面板先显示本机局域网 IP 与端口，可直接在控制端输入连接。
- 本地日志：`filesDir/logs_cn.jsonl` 记录中文操作日志、停止后文件完成证明（收尾 / 大小 / 时长 / 首帧 / SHA-256 / 相册）、片段↔任务编号对照表、失败记录，支持导出。
- 网络：仅 HTTP 明文（`android:usesCleartextTraffic="true"`），默认端口 `8765`（可在参数卡片改 1024–65535，保存在 `prefs.server_port`，改动后重启 HTTP 服务）。

## 3. 目录结构

```
（仓库根目录 = 安卓工程根目录）
├── README.md                          本文档（项目说明 + 更新说明 + 文件清单）
├── 拍摄端手机版.apk                    最新安装包（0.7.1 / versionCode 6，4,778,536 字节）
├── settings.gradle.kts                工程名（MiniCam）、模块声明（:app）、仓库配置
├── build.gradle.kts                   根构建脚本（只声明 Android 应用插件）
├── gradle.properties                  Gradle 全局参数（含中文路径开关 android.overridePathCheck=true）
├── gradlew / gradlew.bat              Gradle Wrapper 启动脚本
├── .gitignore                         忽略规则（.gradle、build、local.properties、.idea 等）
├── gradle/
│   ├── libs.versions.toml             版本目录（Android Gradle 插件版本 agp = 9.5.0）
│   └── wrapper/
│       ├── gradle-wrapper.jar         Wrapper 程序
│       └── gradle-wrapper.properties  固定 Gradle 9.6.0 及校验和
└── app/                               唯一业务模块
    ├── build.gradle.kts               模块构建配置（SDK 版本、应用 ID、版本号、依赖）
    ├── .gitignore                     忽略模块 build 目录
    └── src/main/
        ├── AndroidManifest.xml        清单：权限（相机 / 麦克风 / 局域网 / 热点 / 存储）、应用/Activity 属性、竖屏、明文 HTTP、FileProvider
        ├── java/com/recorder/minicam/
        │   ├── MainActivity.kt        主 Activity + HTTP 服务 + 录像（含音轨）/拍照/回执/鉴权/恢复（3663 行）
        │   ├── CaptureUi.kt           全部界面层（主界面、参数卡片、日志页、片段页、热点面板等，2093 行）
        │   ├── Hotspot.kt             直连热点（LocalOnlyHotspot）与热点二维码生成（176 行）
        │   ├── Photos.kt              拍照、照片索引、相册保存与删除（274 行）
        │   ├── Gallery.kt             录像成片存系统相册 / 删相册副本（193 行）
        │   ├── Logs.kt                中文日志、完成证明、片段对照表、ClipRow（291 行）
        │   └── Ui.kt                  配色、圆角背景、自定义控件（快门/缩略图/开关等，338 行）
        ├── keepRules/rules.keep       R8 混淆保留规则（AGP 自动收集，目前为空模板）
        └── res/
            ├── drawable/              线性图标（ic_camera、ic_check、ic_chev、ic_film、ic_info、ic_log、
            │                          ic_photos、ic_play、ic_share、ic_sliders、ic_trash、ic_video、ic_wifi、ic_x）
            │                          与启动图标矢量底图 ic_launcher_background.xml
            ├── mipmap-anydpi-v26/     自适应图标描述（ic_launcher、ic_launcher_round；前景指向 @mipmap/ic_launcher_foreground）
            ├── mipmap-{m,h,xh,xxh,xxxh}dpi/
            │                          ic_launcher.webp、ic_launcher_round.webp、ic_launcher_foreground.png
            ├── values/strings.xml     应用名（app_name = 拍摄端）
            ├── values/themes.xml      主题 Theme.MiniCam（深色黑底、状态栏白图标）
            └── xml/                   备份/解包规则（backup_rules.xml、data_extraction_rules.xml）
                                      与 FileProvider 路径（file_paths.xml，external-files-path Movies/clips/）
```

归类说明：安卓 Gradle 工程对源码、资源、清单路径有硬性约定（`src/main/java`、`src/main/res` 等），本分支沿用仓库原有的根目录平铺分类（构建配置 + `app/` 模块），没有改动任何 Gradle 约定路径，也没有新增额外层级。

## 4. 模块与文件用途

| 文件 | 作用 |
|---|---|
| `MainActivity.kt` | 生命周期与相机绑定（`Preview` + `VideoCapture` + `ImageAnalysis` + `ImageCapture`）；HTTP 服务 `ServerSocket`、路由与全部接口；录像状态机（`startRecordingCmd` 中按麦克风权限 `withAudioEnabled()` 是否带音轨）、回执落盘与恢复；鉴权（`handleLogin` / `handleLogout` / 单会话令牌）；照片接口与热点宿主桥接 |
| `CaptureUi.kt` | 界面全部用代码搭建：主界面顶栏胶囊与快门行、参数卡片（端口 / 本机地址 / 服务状态 / 预览清晰度 / 管理员密码 / 多机控制 / 自动存相册 / 工作副本保留 / 直连热点 / 恢复默认参数）、数字键盘、日志页、片段页（含多选与删除确认）、拍照模式、热点面板（二维码 / 热点名 / 密码 / 未开热点时的局域网 IP 提示） |
| `Hotspot.kt` | 封装 `WifiManager.startLocalOnlyHotspot`：状态 `OFF / STARTING / ON / FAILED`，读取系统分配的 SSID / 密码，失败时给出中文原因；用 zxing 在本机生成二维码位图，不联网 |
| `Photos.kt` | 拍照落盘到 `Pictures/photos/`（App 外部私有目录）、维护 `filesDir/photos.json` 索引、复制到系统相册 `Pictures/MiniCam`、删除相册副本、读取缩略图 |
| `Gallery.kt` | 录像成片发布到系统相册 `Movies/MiniCam/<任务>_<片段>.mp4`：Android 10+ 走 MediaStore（`IS_PENDING` 事务，失败回滚），Android 8/9 写公共目录并通知媒体扫描；提供删除相册副本 |
| `Logs.kt` | 中文日志与格式化：`failReasonCn` / `galleryErrCn`、`LocalLog`（`filesDir/logs_cn.jsonl`，最多 600 条）、停止后文件完成证明（`ProofCard`）、片段↔任务编号对照表、片段列表行数据（`ClipRow`）、`CaptureHost` 接口 |
| `Ui.kt` | 配色 `Palette`、圆角/渐变背景、`ShutterButton`、`RoundThumbView`、`ClipThumbView`、`ToggleSwitch` 等自绘控件 |
| `app/build.gradle.kts` | `namespace/applicationId = com.recorder.minicam`、`compileSdk = release(37)`、`minSdk 24`、`targetSdk 37`、`versionCode 6`、`versionName "0.7.1"`、Java 11、依赖声明 |
| `settings.gradle.kts` / `build.gradle.kts` | 仓库（google、mavenCentral、gradlePluginPortal）、`rootProject.name = "MiniCam"`、`include(":app")`；根插件 `com.android.application` |
| `gradle.properties` | JVM 参数、并行/缓存/配置缓存开关；`android.overridePathCheck=true`（允许中文路径构建） |

## 5. 对外 HTTP 接口（默认端口 8765）

> 0.3.0 起：除 `POST /v1/auth/login` 与 `POST /v1/auth/logout` 外，下表所有接口都必须在请求头带 `X-Session-Token`（登录返回的 `token`）。没有会话或没带令牌返回 401 `AUTH_REQUIRED`；令牌对不上（被新设备接管）返回 401 `SESSION_REPLACED`。

| 方法与路径 | 用途 | 关键返回 / 请求要点 |
|---|---|---|
| `POST /v1/auth/login` | 验证管理员密码并接入 | `{"password","device":{"id","name","type"}}`；200 返回 `token / client / replaced / single_session`；密码错 401 `WRONG_PASSWORD`（带 `attempts_left`）；连错 5 次锁 30 秒，429 `TOO_MANY_ATTEMPTS` |
| `POST /v1/auth/logout` | 控制端主动下线（只下线自己） | 需带 `X-Session-Token` |
| `GET /v1/health` | 健康与设备信息 | 品牌型号、安卓版本、应用版本、`camera{bound,preview,preview_level,preview_target,preview_quality,preview_rotation}`、`permission{camera,audio}`（`audio` 为 `granted` / `denied`）、`photo{supported,ready,busy,mode}`、`hotspot{active,state,ssid}`、`state`、`ip`、`port`、`auth{required,single_session,connected}`、`storage_free_bytes`、`clock{epoch_ms,mono_ms}` |
| `GET /v1/status` | 运行状态 | `state`、`current{task_id,segment_id,max_duration_ms,elapsed_ms}`、`last_receipt`、`permission`、`storage_free_bytes`、`now_epoch_ms / now_mono_ms` |
| `GET /v1/preview.jpg` | 预览画面 | JPEG 字节；响应头 `X-Frame-Mono-Ms`、`X-Frame-Epoch-Ms`、`X-Frame-Width`、`X-Frame-Height`、`X-Frame-Seq`、`X-Frame-Rotation`（0/90/180/270，顺时针）、`X-Preview-Level`、`X-Preview-Quality`；无帧 503 `NO_PREVIEW` |
| `POST /v1/preview/config` | 切换预览清晰度 | `{"level":"smooth|standard|hd|ultra"}`；录制中 409 `BUSY_RECORDING`；返回 `level / target / quality / effective` |
| `GET /v1/clips` | 只读片段列表（给控制端「片段」页） | `clips[]`（`task_id`、`segment_id`、`playable`、`state`、`fail_reason`、`duration_ms`、`size_bytes`、`sha256`、`finalized_epoch_ms`、`gallery_saved`、`gallery_relative_path`、`gallery_error`）、`current`、`storage_free_bytes` |
| `GET /v1/file?task_id=&segment_id=` | 下载录像片段 | `video/mp4`；头 `X-Clip-Sha256`、`X-Clip-Duration-Ms`、`X-Clip-State`（`DONE` / `FAILED` / `UNVERIFIED`）、`X-Clip-Source`（`gallery` / `working`）；不存在 404 `SEGMENT_NOT_FOUND` |
| `POST /v1/record/start` | 开始录制 | `request_id`、`task_id`、`segment_id`、`max_duration_ms`（限制 5000–60000）、可选 `precondition`；幂等重放同一 `request_id`；进行中 409 `ALREADY_RECORDING`；片段已存在 409 `SEGMENT_EXISTS`；`accepted` 只代表受理，完成以回执 `state=DONE` 为准；启动回执带 `audio`（`true`=本段带声音，`false`=无声录制） |
| `POST /v1/record/stop` | 停止录制 | 返回并持久化收尾回执（`DONE` / `FAILED` 与 `fail_reason`） |
| `POST /v1/gallery/save` | 重试把某段成片存拍摄端相册 | `{"task_id","segment_id"}`；失败 403 权限 / 500 其它，响应带 `gallery` |
| `POST /v1/photo/capture` | 远程拍一张照片 | 同步等待（最多 15 秒）；正在录制 409 `BUSY_RECORDING`；不支持 409 `PHOTO_UNSUPPORTED`；无权限 403 `PERMISSION_DENIED`；返回照片名 / 尺寸 / 大小 / 是否已存相册 |
| `GET /v1/photos` | 列出拍过的照片 | `photos[]`、`count`、`total_bytes`、`photo_supported`、`photo_ready`、`capture_mode`、`capture_busy` |
| `GET /v1/photo/file?name=IMG_...jpg[&thumb=1]` | 取照片原图或缩略图 | JPEG；`thumb=1` 返回最长边 480 的缩略图（缓存）；不存在 404 `PHOTO_NOT_FOUND` |
| `GET /v1/events?tail=200` | 事件日志 | `text/plain`，JSON 行，`tail` 取最后 N 条（1–2000） |

## 6. 本机数据位置

| 数据 | 位置 |
|---|---|
| 录像工作副本 | `getExternalFilesDir(Movies)/clips/<task_id>/<segment_id>.mp4` |
| 录像回执记录 | `filesDir/receipts.jsonl`（每次回执追加一行，启动时读最后一行恢复状态） |
| 录像相册副本 | 系统相册 `Movies/MiniCam/<task_id>_<segment_id>.mp4` |
| 拍照工作副本 | `getExternalFilesDir(Pictures)/photos/IMG_yyyyMMdd-HHmmss.jpg` |
| 照片索引 | `filesDir/photos.json` |
| 照片相册副本 | 系统相册 `Pictures/MiniCam/` |
| 事件日志 | `filesDir/events-<启动时间戳>.jsonl`（每次启动一个新文件） |
| 中文操作日志 | `filesDir/logs_cn.jsonl`（最多 600 条） |
| 相册保存重试队列 | `filesDir/gallery_pending.json` |
| 界面配置（SharedPreferences `minicam`） | `server_port`、`preview_level`、`auto_gallery`、`gallery_ttl_ms`、`local_seg_seq`、`admin_pin` |

## 7. 权限说明（`AndroidManifest.xml`）

| 权限 | 用途 |
|---|---|
| `CAMERA` | 相机预览、录像、拍照 |
| `RECORD_AUDIO` | 录像带声音（默认开，运行时申请）；不给就录无声视频，不影响录像 |
| `INTERNET` | 监听局域网 HTTP 服务 |
| `ACCESS_LOCAL_NETWORK` | Android 17（API 37）起接受控制端局域网 TCP 连接需要，属于「附近的设备」权限组 |
| `CHANGE_WIFI_STATE`、`ACCESS_WIFI_STATE` | 直连热点（`LocalOnlyHotspot`）开关与读取热点配置 |
| `NEARBY_WIFI_DEVICES`（`neverForLocation`） | Android 13+ 开直连热点 / 读取热点信息 |
| `ACCESS_FINE_LOCATION`、`ACCESS_COARSE_LOCATION`（`maxSdkVersion=32`） | Android 11/12 开热点用 |
| `WRITE_EXTERNAL_STORAGE`（`maxSdkVersion=28`） | 仅 Android 8/9 写公共相册目录；Android 10+ 用 MediaStore 免权限 |

- `FileProvider` 授权 `${applicationId}.fileprovider`，路径配置在 `res/xml/file_paths.xml`（`external-files-path` 的 `Movies/clips/`），供片段管理器把工作副本交给系统播放器播放。
- `uses-feature`：`android.hardware.camera.any` 与 `android.hardware.microphone` 均声明为 `required="false"`，没有麦克风的设备也能安装（只是录无声视频）。
- 清单设置 `allowBackup="false"`、`usesCleartextTraffic="true"`、`screenOrientation="portrait"`；启动 Activity 为 `.MainActivity`。

## 8. 依赖与构建环境

| 依赖 | 版本 | 用途 |
|---|---|---|
| Android Gradle Plugin（`com.android.application`，内置 Kotlin 编译支持） | 9.5.0 | 构建插件 |
| `androidx.core:core-ktx` | 1.13.1 | 核心扩展 |
| `androidx.activity:activity-ktx` | 1.9.0 | Activity 与权限申请结果 API |
| `androidx.camera:camera-core / camera-camera2 / camera-lifecycle / camera-video / camera-view` | 1.3.4 | 相机预览、录像、帧分析 |
| `com.google.zxing:core` | 3.5.3 | 生成直连热点二维码（纯 Java，离线） |

| 环境项 | 要求 |
|---|---|
| JDK | JDK 21（已验证 Temurin 21.0.13.1） |
| Gradle | Wrapper 固定 9.6.0（首次构建需联网，或已有本地缓存） |
| Android SDK | 需 Platform 37（`compileSdk = release(37)`）及构建工具；`ANDROID_HOME` 指向 SDK，或在本机新建不入库的 `local.properties` |
| 工程路径 | 允许中文路径，依赖 `gradle.properties` 中的 `android.overridePathCheck=true` |

命令行构建（本机示例路径按实际替换）：

```bat
set JAVA_HOME=C:\Users\Administrator\Work Time\jdk21\jdk-21.0.13.1+2
set ANDROID_HOME=C:\Users\Administrator\AppData\Local\Android\Sdk
gradlew.bat assembleDebug
```

- 产物：`app\build\outputs\apk\debug\app-debug.apk`。
- Android Studio：直接 Open 本目录，等待 Sync 后运行；首次启动需授予相机、麦克风（录音）与「附近的设备」权限。
- 使用提醒：拍摄端必须保持前台、屏幕常亮（退到后台或锁屏后 CameraX 解绑相机，不再出新帧，控制端会显示「画面停滞」）；控制端填 `手机IP : 端口` 并输入拍摄端当前的管理员密码（出厂 `123456`）。

## 9. 版本记录（0.2.0 → 0.7.1）

> 以下按能力累积整理，接口只增不改，老版本控制端遇到缺少的新接口会给出提示。

- **0.2.0 基线**：单文件 `MainActivity.kt`；录像、实时预览、回执/事件接口；竖拍/横拍自适应（`X-Frame-Rotation`、`camera.preview_rotation`）；成片自动存相册 `Movies/MiniCam`（`gallery` 字段、`/v1/gallery/save`）；预览清晰度 4 档（`/v1/preview/config`）并按相机实际支持的分析尺寸选档；工作副本 TTL 清理与从相册回读；`GET /v1/clips` 只读片段列表。
- **界面改版与片段页（0.2.0 之后、0.4.0 之前陆续加入，与版本号未逐项对应）**：全屏取景「原味相机」界面（顶栏胶囊 + 快门行 + 参数卡片 + 日志页 + 片段管理器）；本机快门直接录制；参数卡片可改端口（运行时 `serverPort`）、预览清晰度、自动存相册、工作副本保留时长；中文日志页与停止后文件完成证明；片段页单删 / 多选批量删 / 一键删除（同步清工作副本、相册副本、对应回执，正在录制的那段不删）。
- **0.3.0 管理员密码 + 多机控制**：参数卡片可改管理员密码（出厂 `123456`，4–8 位数字）；新增 `/v1/auth/login`、`/v1/auth/logout`，单会话令牌 `X-Session-Token`，新设备接入替换旧会话（旧设备 401 `SESSION_REPLACED`）；参数卡片显示已连接设备并可【断开】；`/v1/health` 增加 `auth`；连续错 5 次锁 30 秒。
- **0.4.0 录像 / 拍照双模式**：底部「录像 | 拍照」分段开关；拍照同时存相册与 App 内索引（`Photos.kt`）；片段页按「全部 / 视频 / 照片」筛选，看照片浮层支持存相册 / 分享 / 删除；录像与拍照共用后置相机，录制中不能切模式。
- **0.5.0 远程拍照接口**：新增 `/v1/photo/capture`、`/v1/photos`、`/v1/photo/file`（原图 / 缩略图），`/v1/health` 增加 `photo{supported,ready,busy,mode}`；录制中拒绝拍照；供手机控制端「拍照」页使用。
- **0.6.0 直连热点 + 二维码**（versionCode 4）：新增 `Hotspot.kt`（`WifiManager.startLocalOnlyHotspot`）与热点面板，显示热点名 / 密码 / 二维码（`minicam://wifi?ssid=..&pwd=..&port=8765`，zxing 3.5.3 离线生成）；新增 `CHANGE_WIFI_STATE / ACCESS_WIFI_STATE / NEARBY_WIFI_DEVICES` 等权限；`/v1/health` 增加 `hotspot{active,state,ssid}`。
- **0.7.0 直连面板显示局域网地址**（versionCode 5）：没开热点时面板先显示本机地址卡片（局域网 IP + 端口、管理员密码出厂提示）与同一 Wi-Fi 下的连接说明，没连 Wi-Fi 时提示先连路由器或开热点；已开热点仍按原二维码 / 热点名 / 密码逻辑；`localIp()` 优先取 `wlan / eth / swlan / ap` 的站点内 IPv4，跳过 `rmnet / ccmni / tun / dummy / p2p`，避免把移动数据地址当成局域网 IP。
- **0.7.1 录像默认带声音**（versionCode 6）：清单新增 `RECORD_AUDIO`（`android.hardware.microphone` 设为 `required="false"`）；启动时随相机一起申请麦克风权限，左上角胶囊可重新申请；`startRecordingCmd` 在有权限时调用 `PendingRecording.withAudioEnabled()` 把 AAC 音轨写进同一个 mp4，没权限 / 麦克风不可用自动退回无声录制并提示「没有麦克风权限，这段视频没有声音」；只补授麦克风时不再重绑相机（不打断正在录制的片段）；`/v1/record/start` 回执新增 `audio`（`true` / `false`），`/v1/health` 的 `permission.audio` 由固定 `"not_requested"` 改为真实状态 `granted` / `denied`；事件日志新增 `START_AUDIO`，`PERMISSION_RESULT` 增加 `audio`；`APP_VERSION` 由 `0.6.0` 改为 `0.7.1`，与 `versionName` 一致。

## 10. 仓库整理与核对记录

### 2026-12-30（0.7.1：录像默认带声音）

- **同步源码**：用 `D:\拍摄项目\拍摄项目工程版\手机拍摄端\` 的 0.7.1 工程更新，只改动了 3 个文件：`app/build.gradle.kts`（versionCode 5 → 6、versionName 0.7.0 → 0.7.1）、`app/src/main/AndroidManifest.xml`（新增 `RECORD_AUDIO` 权限与 `android.hardware.microphone` 非必需特性）、`app/src/main/java/com/recorder/minicam/MainActivity.kt`（录音逻辑与 `APP_VERSION` 0.6.0 → 0.7.1，3627 → 3663 行）；其余源码、资源、配置、Gradle Wrapper 与上一版逐字节一致，没有新增或删除工程文件（`app/build/` 等本机构建产物不入库）。
- **更新安装包**：仓库根目录 `拍摄端手机版.apk` 取自 `D:\拍摄项目\拍摄项目工程版\安装包\拍摄端手机版.apk`（唯一 APK 来源），由 4,778,480 字节（0.7.0 / versionCode 5）更新为 4,778,536 字节（0.7.1 / versionCode 6），SHA-256 `f715eeeab666159cbe1c86c039e2d2c137cb0702e0f18acf66d6443b74bea4c9`；已用 aapt2 核对清单中的 versionCode / versionName / `RECORD_AUDIO` / `android.hardware.microphone`。
- **更新文档**：本 README（版本与安装包、功能概述、目录结构、模块与文件用途、HTTP 接口、权限说明、依赖与构建环境、版本记录、本记录与待确认项）。
- **删除文件**：`zmh_识别`（早期遗留的 2 字节占位文件，main 分支已删除，本次一并移除，目录结构中不再列出）。
- **未上传（不属于手机拍摄端）**：同目录下的 `手机控制端.apk`、`电脑端控制台.exe`、`使用说明.txt`、`录制数据/` 属于其它端或交付文档，不在本分支范围内。
- **未入库（本机生成物）**：`build/`、`app/build/`、`.gradle/`、`.kotlin/`、`.idea/`、`local.properties`（均被 `.gitignore` 忽略，仓库中不存在）。
- **核对结果**：仓库内 `app/` 与根目录 Gradle 配置和本地 0.7.1 工程逐项一致（除本 README 与根目录 APK）；无遗漏、无多余文件。

### 2026-12-21（0.7.0：整体替换 0.2.0 单文件版本）

- **同步源码**：用 `D:\拍摄项目\拍摄项目工程版\手机拍摄端\` 的 0.7.0 工程整体替换原 0.2.0 单文件版本；沿用本分支原有根目录平铺层级（根目录放 Gradle 配置与安装包，`app/` 放模块），没有移动 / 重命名既定目录。
- **更新安装包**：`拍摄端手机版.apk` 由 13,611,590 字节（0.2.0）更新为 4,778,480 字节（0.7.0 / versionCode 5），覆盖到仓库根目录。
- **更新文件**：`app/build.gradle.kts`（版本 0.7.0 / 5、新增 zxing 依赖）、`AndroidManifest.xml`（热点与局域网权限、FileProvider）、`MainActivity.kt`（扩至 3627 行）、启动图标资源（`ic_launcher_background.xml`、各密度 `ic_launcher*.webp`、新增各密度 `ic_launcher_foreground.png`、`mipmap-anydpi-v26/*.xml` 改指 `@mipmap/ic_launcher_foreground`）、`strings.xml`（app_name 改为「拍摄端」）、`themes.xml`（深色主题）。
- **新增文件**：`CaptureUi.kt`、`Gallery.kt`、`Hotspot.kt`、`Logs.kt`、`Photos.kt`、`Ui.kt`；`res/drawable/ic_camera|check|chev|film|info|log|photos|play|share|sliders|trash|video|wifi|x.xml`；各密度 `ic_launcher_foreground.png`；`res/xml/file_paths.xml`。
- **删除文件**：`app/src/main/res/drawable/ic_launcher_foreground.xml`（旧版矢量前景图标，0.7.0 已改用 `mipmap-*/ic_launcher_foreground.png`，避免同名资源重复）。
- **保留未动**：`zmh_识别`（分支原有占位文件，2026-12-30 已删除）、`.gitignore`、`gradle.properties`（含 `android.overridePathCheck=true`）、`gradlew(.bat)`、`gradle/wrapper/*`、`gradle/libs.versions.toml`、`keepRules/rules.keep`、`values/backup_rules.xml`、`data_extraction_rules.xml`。
- **未入库（本机生成物）**：`build/`、`app/build/`、`.gradle/`、`.kotlin/`、`.idea/`、`local.properties`（均已被 `.gitignore` 忽略，仓库中不存在）。
- **核对结果**：仓库内工程文件清单与本地 0.7.0 工程逐项一致（除本 README 与分支保留的 `zmh_识别`、安装包）；未发现重复文件、失效引用或路径不一致。

## 11. 已知差异与待确认

1. **真机验证范围**：0.2.0 的录像 / 预览 / 回执 / 拉片链路曾在小米 9（Android 11）真机实测；后续的界面改版、拍照、片段删除、0.6.0 / 0.7.0 的直连热点、0.7.1 的录像带声音均只做了编译打包（0.7.1 另核对了 APK 清单），未在真机上复测。首次使用建议按「授予麦克风权限 → 录一段确认视频有声音 → 拍照 → 片段删除 → 直连热点 / 未开热点时按 IP 直连」过一遍；并确认拒绝麦克风权限时录像仍能正常进行（无声）。
2. **录音相关的机型差异**：个别机型麦克风被其它应用占用或不允许本应用录音时，`withAudioEnabled()` 可能失败或录制报错，此时会退回无声录制并写日志（「麦克风不可用，本次录无声视频」/ `START_FAILED`），不影响其它功能。
3. **直连热点的机型差异**：个别厂商不允许应用开 `LocalOnlyHotspot` 时页面会显示中文原因，可改用系统个人热点或同一路由器；Android 11/12 首次开热点需授予位置信息权限。
4. **release 签名**：工程未配置 `signingConfigs`，`assembleRelease` 产物未签名，正式发布签名方式待补充。
5. **接口契约**：字段语义以团队接口契约文档为准；本仓库仅包含代码与说明，未包含契约文档。

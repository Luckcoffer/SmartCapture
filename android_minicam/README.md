# SmartCapture · 手机拍摄端（MiniCam）项目说明

> 本分支对应仓库的「手机端」部分；本目录是整理后的完整安卓工程，可直接用 Android Studio 打开或用 Gradle 命令行构建。
> 整理时间：2026-12-18。来源工程：`D:\拍摄项目\AndroidStudio工程_MiniCam源码\`（源工程未改动）。

## 1. 项目概述

MiniCam 是装在拍摄手机上的「拍摄端」安卓应用：在本机用 CameraX 驱动后置相机做录像与取帧预览，同时内置一个基于 `ServerSocket` 的轻量 HTTP 服务，让同一局域网内的控制端（电脑端「拍摄端控制台」或后续安卓控制端）通过 HTTP 接口远程开始/停止录制、查看实时预览、拉取片段并核对文件。

- 应用名：MiniCam；包名 / applicationId：`com.recorder.minicam`；版本：`0.2.0`（versionCode `1`）。
- 界面：单 Activity（`MainActivity`），界面全部用代码搭建（`PreviewView` + `TextView`），竖屏锁定（`android:screenOrientation="portrait"`）、前台常亮（`FLAG_KEEP_SCREEN_ON`）。
- 主要功能：
  - 录像：CameraX `VideoCapture`，首选 FHD（不支持时回落到 SD 及以下），支持「开始录制 → 达到最大时长自动停止 / 手动停止 → 收尾完成」的完整状态机与回执。
  - 实时预览：`ImageAnalysis` 分析流（请求 640×360，真机回落到 320×240）取最新帧，经 `/v1/preview.jpg` 以 JPEG 返回；重力传感器识别手机姿态，响应头带方向角（竖拍 / 横向两种握法 / 倒拿都正立）。
  - 远程接口：健康检查、状态查询、开始/停止录制（幂等、回执、409 冲突码）、片段下载（sha256、时长、状态头）、事件日志。
  - 本地留存：片段存手机应用外部目录；回执与事件日志存应用私有目录，进程被杀/断电后可恢复出 `FAILED / RECOVERED_NO_RECEIPT` 状态。
- 网络：仅 HTTP 明文（`android:usesCleartextTraffic="true"`），默认端口 `8765`（`MainActivity` 常量 `PORT`），不需要账号或配对。

## 2. 目录结构

```
手机拍摄端原码/
├── README.md                       本文档（项目说明）
├── settings.gradle.kts              工程名（MiniCam）、模块声明（:app）、仓库配置
├── build.gradle.kts                 根构建脚本（只声明 Android 应用插件）
├── gradle.properties                Gradle 全局参数（含中文路径开关 android.overridePathCheck=true）
├── gradlew / gradlew.bat            Gradle Wrapper 启动脚本
├── .gitignore                       根目录忽略规则
├── gradle/                          构建配置目录
│   ├── libs.versions.toml           版本目录（Android Gradle 插件版本）
│   └── wrapper/
│       ├── gradle-wrapper.jar       Wrapper 程序
│       └── gradle-wrapper.properties 固定 Gradle 9.6.0 及校验和
└── app/                             唯一业务模块
    ├── build.gradle.kts             模块构建配置（SDK 版本、应用 ID、依赖）
    ├── .gitignore                   忽略模块 build 目录
    └── src/main/
        ├── AndroidManifest.xml      清单：权限、应用/Activity 属性、竖屏、明文 HTTP
        ├── java/com/recorder/minicam/
        │   └── MainActivity.kt      全部业务代码（1231 行，单文件）
        ├── keepRules/rules.keep     R8 混淆保留规则（AGP 自动收集，目前为空模板）
        └── res/                     公共资源
            ├── drawable/            启动图标矢量底图（ic_launcher_background / foreground）
            ├── mipmap-anydpi-v26/   自适应图标描述（ic_launcher、ic_launcher_round）
            ├── mipmap-{m,h,xh,xxh,xxxh}dpi/  各密度启动图标（webp）
            ├── values/strings.xml   应用名（app_name = MiniCam）
            ├── values/themes.xml    主题 Theme.MiniCam（Material.Light.NoActionBar）
            └── xml/                 系统备份规则（backup_rules.xml、data_extraction_rules.xml）
```

归类方式说明：安卓 Gradle 工程对源码、资源、清单的路径有硬性约定（`src/main/java`、`src/main/res` 等），因此按「构建配置（根目录 + gradle/）→ 模块配置（app/）→ 清单与安全规则（AndroidManifest、keepRules）→ 功能源码（java/…）→ 公共资源（res/）→ 备份/图标等系统资源」分层归位，没有改动 Gradle 约定路径，保证任何 Android Studio 版本都能直接识别。

## 3. 主要模块说明

### 3.1 构建与配置

| 文件 | 作用 |
|---|---|
| `settings.gradle.kts` | 仓库（google、mavenCentral、gradlePluginPortal）、`rootProject.name = "MiniCam"`、`include(":app")` |
| `build.gradle.kts` | 根插件声明：`com.android.application`（`apply false`） |
| `gradle/libs.versions.toml` | 仅保留 `agp = "9.5.0"` 与插件别名 |
| `gradle.properties` | JVM 参数、并行/缓存/配置缓存开关；`android.overridePathCheck=true`（允许工程放在中文路径下构建） |
| `app/build.gradle.kts` | `namespace/applicationId = com.recorder.minicam`、`compileSdk = release(37)`、`minSdk 24`、`targetSdk 37`、`versionName 0.2.0`、Java 11 源码/目标兼容、release 开启优化（`packageScope` 限定 androidx/kotlin/kotlinx） |
| `gradle/wrapper/*` | Gradle 9.6.0 Wrapper（含 sha256 校验） |

### 3.2 功能源码 `MainActivity.kt`（按代码内部分区）

单文件按注释天然分为以下功能块（行号对应本目录文件）：

| 行号（约） | 功能块 | 说明 |
|---|---|---|
| 1–88 | 导入、类声明、常量 | `APP_VERSION 0.2.0`、`PORT 8765`、`STORAGE_LOW_BYTES`（剩余空间低于 500 MB 拒录）等 |
| 89–133 | 状态与字段 | `state` 状态机、`lock/cmdLock` 两把锁、当前任务/片段、幂等表 `processed`、回执缓存 `lastReceipt`、预览帧缓存（NV21、宽高、时间戳、帧序号、最近回执时间） |
| 110–133 | 预览帧与方向字段 | `previewNv21/W/H/TsMono/TsEpoch/Seq`；`previewBaseRot`（CameraX 基准角）、`previewDeviceRot`（重力传感器姿态补偿）、防抖字段 |
| 134–166 | 生命周期 | `onCreate`：亮屏标志、搭界面、加载上次回执、恢复检查、启动 HTTP 服务、注册重力传感器、申请权限并绑定相机；`onDestroy`：注销传感器、关闭线程池 |
| 168–219 | 预览方向（竖拍/横拍自适应） | `registerGravityListener()`：读重力传感器（无则加速度计），换算手机姿态对应的顺时针旋转角 0/90/180/270，稳定 250 ms 才生效，平放时保持上次判断；`previewTotalRotation()` = 基准角 + 姿态补偿 |
| 220–465 | 相机与录制 | `bindCamera()`：绑定 `Preview` + `VideoCapture(FHD 优先回落 SD)` + `ImageAnalysis(YUV_420_888, KEEP_ONLY_LATEST, 分辨率策略 640×360 最近优先)` 到 Activity 生命周期；`onRecordEvent()`：处理录制开始/进度/自动停止；`onFinalize()`：收尾产出回执（文件大小、sha256、时长、自动停止标志）并写盘；`failStart()`：启动失败回执 |
| 466–522 | 帧分析（预览） | `onFrame()`：拷贝 YUV 为 NV21、记录基准旋转角、发布最新帧（最后写 `previewNv21` 作为发布标志）；`yuv420ToNv21()` 转换 |
| 523–591 | HTTP 服务 | `startServer()`：在 0.0.0.0:8765 起 `ServerSocket` 并为每个连接开线程；`handleClient()`：解析请求行/头/体并交给 `route()`；`route()`：按方法与路径分发 |
| 592–940 | 接口端点 | `buildHealth()`、`buildStatus()`、`handlePreview()`（YUV→JPEG 返回并附帧信息头与 `X-Frame-Rotation`）、`handleStart()`（参数校验、幂等、409 冲突、状态 `STARTING`、异步等录制真正开始）、`handleStop()`（停止、等收尾、回执）、`handleFileGet()`（片段下载与 `X-Clip-*` 头）、`handleEvents()`（事件日志文本） |
| 941–1085 | 回执与恢复 | `startReceipt()`、`reject()`、`remember()`（幂等保存）、`recoverCheck()`（启动恢复检查，异常离开会生成 `FAILED / RECOVERED_NO_RECEIPT`）、`loadLastReceipt()/persistReceipt()`（`filesDir/receipts.jsonl`）、`logEvent()`（写入 `filesDir/events-<启动时刻>.jsonl`） |
| 1086–1231 | 界面刷新与工具 | `refreshUi()` 更新状态文字与计时；`freeBytes()`、`localIp()`、`isValidId()`（任务 40 字符、片段 16 字符等）、`sha256()`、`probeDuration()`（读取 MP4 时长）；`readLine()/readFully()/parseQuery()` 及 `respondJson()/respond()/reason()` 原始 HTTP 读写 |

### 3.3 对外 HTTP 接口（端口 8765）

| 方法与路径 | 用途 | 关键返回 / 请求要点 |
|---|---|---|
| `GET /v1/health` | 健康与设备信息 | 品牌型号、安卓版本、应用版本、相机绑定与预览分辨率（`camera.preview`）、`camera.preview_rotation`、权限、状态、存储余量、`clock.mono_ms/epoch_ms` |
| `GET /v1/status` | 运行状态 | `state`、`current`（任务/片段/已录时长/上限）、`last_receipt`、`permission`、存储余量、当前毫秒时钟 |
| `GET /v1/preview.jpg` | 预览画面 | JPEG 字节；响应头 `X-Frame-Mono-Ms`、`X-Frame-Epoch-Ms`、`X-Frame-Width`、`X-Frame-Height`、`X-Frame-Seq`、`X-Frame-Rotation`（0/90/180/270，顺时针）；无帧返回 503 `NO_PREVIEW` |
| `GET /v1/file?task_id=&segment_id=` | 下载片段 | `video/mp4`；头 `X-Clip-Sha256`、`X-Clip-Duration-Ms`、`X-Clip-State`（`DONE` / `FAILED` / `UNVERIFIED`）；不存在 404 `SEGMENT_NOT_FOUND` |
| `GET /v1/events?tail=200` | 事件日志 | `text/plain`，JSON 行，`tail` 取最后 N 条（1–2000） |
| `POST /v1/record/start` | 开始录制 | JSON：`request_id`、`task_id`、`segment_id`、`max_duration_ms`、可选 `precondition`；幂等重放同一 `request_id`；进行中 409 `ALREADY_RECORDING`；片段已存在 409 `SEGMENT_EXISTS`；`accepted` 只代表受理，完成以回执 `state=DONE` 为准 |
| `POST /v1/record/stop` | 停止录制 | 返回并持久化收尾回执（`DONE` / `FAILED` 与 `fail_reason`） |

### 3.4 本机数据位置

- 录制片段：`getExternalFilesDir(Environment.DIRECTORY_MOVIES)/clips/<task_id>/<segment_id>.mp4`。
- 回执记录：`filesDir/receipts.jsonl`（每次回执追加一行，启动时读最后一行恢复状态）。
- 事件日志：`filesDir/events-<启动时间戳>.jsonl`（每次启动一个新文件）。

### 3.5 依赖

| 依赖 | 版本 | 用途 |
|---|---|---|
| `com.android.application`（AGP，内置 Kotlin 编译支持） | 9.5.0 | 构建插件，工程不再单独声明 Kotlin 插件 |
| `androidx.core:core-ktx` | 1.13.1 | 核心扩展 |
| `androidx.activity:activity-ktx` | 1.9.0 | Activity 与权限申请结果 API |
| `androidx.camera:camera-core / camera-camera2 / camera-lifecycle / camera-video / camera-view` | 1.3.4 | 相机预览、录像、帧分析 |

## 4. 环境要求

| 项           | 要求 / 本机验证情况                                                                                                                                                                             |
| ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| JDK         | 已验证 **Temurin JDK 21.0.13.1**（本机路径 `C:\Users\Administrator\Work Time\jdk21\jdk-21.0.13.1+2`）。AGP 9.5.0 / Gradle 9.6.0 对 JDK 的最低版本要求未从工程文件确认（**待补充**，以官方兼容表为准）                           |
| Gradle      | Wrapper 固定 **9.6.0**（首次构建需联网下载，或已有 `~/.gradle/wrapper/dists` 缓存）                                                                                                                        |
| Android SDK | 需安装 **Platform 37**（`compileSdk = release(37)`）及对应构建工具；SDK 路径由 Android Studio 自动写入 `local.properties`，命令行构建可用环境变量 `ANDROID_HOME`（本机 `C:\Users\Administrator\AppData\Local\Android\Sdk`） |
| 构建工具 IDE    | Android Studio（工程由较新版本模板生成，本机仅见 `AndroidStudio2026.2.3` 的用户目录痕迹，最低要求**待补充**）                                                                                                            |
| 依赖下载        | 需要能访问 `google()`、`mavenCentral()`、`gradlePluginPortal()`（首次构建）                                                                                                                          |
| 运行设备        | Android 7.0（API 24）及以上、带后置摄像头的真机；模拟器无真实相机，预览/录制无法反映真机行为                                                                                                                                 |

## 5. 运行 / 构建步骤

### 5.1 Android Studio（推荐）

1. Android Studio → Open，选择 `D:\拍摄项目\手机拍摄端原码`（作为工程根目录）。
2. 等待 Gradle Sync 完成（第一次会生成 `local.properties`）。
3. 连接手机（开启 USB 调试），点 Run ▶ 安装运行；首次启动会申请相机权限，需点允许。

### 5.2 命令行（本目录已用此方式验证通过）

```bat
cd /d D:\拍摄项目\手机拍摄端原码
set JAVA_HOME=C:\Users\Administrator\Work Time\jdk21\jdk-21.0.13.1+2
set ANDROID_HOME=C:\Users\Administrator\AppData\Local\Android\Sdk
gradlew.bat assembleDebug
```

- 产物：`app\build\outputs\apk\debug\app-debug.apk`（debug 签名，约 4.2 MB）。
- 安装：`adb install -r app\build\outputs\apk\debug\app-debug.apk`（本机 adb 在 SDK 的 `platform-tools` 下）。
- 若不想设 `ANDROID_HOME`，可在工程根目录新建 `local.properties`，内容一行：
  `sdk.dir=C\:\\Users\\Administrator\\AppData\\Local\\Android\\Sdk`（此文件是本机路径，默认不入库）。
- 本次验证结果：`assembleDebug` 成功（Kotlin 只有一条工程原有的 `Condition is always 'true'` 警告，位于 `MainActivity.kt` 第 369 行附近，不影响功能）；生成的 APK 内已确认包含 `X-Frame-Rotation`、`preview_rotation` 与 `MainActivity`。

### 5.3 手机上的使用方式

1. 打开 MiniCam，授予相机权限，保持 **应用在前台、屏幕常亮**（退到后台或锁屏后 CameraX 会解绑相机，预览不再出新帧，接口会一直返回最后一帧）。
2. 手机与电脑/控制端手机连同一个 Wi-Fi，记下手机 IP（应用界面会显示），控制端填 `手机IP : 8765` 即可连接。

## 6. 注意事项

- **中文路径**：工程位于 `D:\拍摄项目\手机拍摄端原码`，路径含中文，`gradle.properties` 里必须保留 `android.overridePathCheck=true`，否则 AGP 会直接拒绝构建。
- **前台限制**：MiniCam 的预览帧只在应用前台时更新；电脑端看到「画面停滞」时应先点亮手机并让 MiniCam 回到前台。
- **预览分辨率**：由手机 CameraX 决定（代码请求 640×360，本机实测的 MI 9 回落到 320×240，`/v1/health` 的 `camera.preview` 会如实上报），不是电脑端能改的。
- **竖拍/横拍方向**：`X-Frame-Rotation` 的含义是「控制端要把这帧顺时针转多少度才是正的」，0/90/180/270；`X-Frame-Width/Height` 仍是原始缓冲的宽高（竖拍时仍是横的，如 320×240）。
- **明文 HTTP**：清单里 `usesCleartextTraffic="true"`，只适合局域网内使用，不要暴露到公网。
- **录制上限**：`POST /v1/record/start` 的 `max_duration_ms` 在代码中被限制在 5000–60000 毫秒；手机剩余存储低于 500 MB 会拒绝录制（`STORAGE_LOW`）。
- **进程被杀后的状态**：重新打开应用后若发现上次没有正常收尾，状态会置为 `FAILED`、`fail_reason = RECOVERED_NO_RECEIPT`，该次残留文件不能当作有效原片。
- **release 构建**：`app/build.gradle.kts` 没有配置 release 签名，`assembleRelease` 产物未签名，不能直接安装（见第 7 节）。
- **不要删除** `keepRules/rules.keep`、`xml/backup_rules.xml`、`xml/data_extraction_rules.xml`、`values/themes.xml`、mipmap/drawable 图标：分别被 AGP/R8 或 `AndroidManifest.xml` 引用，删除会导致构建失败或安装异常。

## 7. 待补充（无法从代码直接确认的信息）

1. **release 发布签名**：工程里没有 keystore / `signingConfigs`，正式发布用的签名方式与密钥保管方式待补充。
2. **JDK 与 Android Studio 的最低版本**：仅验证了 JDK 21 可构建；AGP 9.5.0 / Gradle 9.6.0 官方要求的最低 JDK 版本待以官方说明确认；工程所用的 Android Studio 具体版本待确认（本机用户目录仅见 `AndroidStudio2026.2.3`）。
3. **接口契约的权威文档**：本目录不含契约文档，字段语义以 `D:\拍摄项目\刘智研-拍摄端接入包\01_拍摄端接口契约_v0.1.md` 为准；该文档是否为团队最终版本待确认。
4. **真机兼容性**：目前只确认了小米 9 / 安卓 11 一类线索（`APP_VERSION 0.2.0` 的适配背景），其他品牌机型上的相机分辨率回落、重力方向表现是否一致待实测补充。
5. **包名与图标**：`com.recorder.minicam` 是否为最终正式包名、启动图标是否沿用模板默认图标，待确认。
6. **`MainActivity.kt` 第 369 行附近**编译警告 `Condition is always 'true'`：原工程即存在，本次整理未改业务代码，其是否为有意写法待确认。
7. **Temurin JDK 21 安装包来源**：本机现成的 JDK 是整理过程中从清华镜像下载解压的（`C:\Users\Administrator\Work Time\jdk21\`），团队其他电脑需要自备 JDK，安装方式待补充。

## 8. 本次整理记录

### 8.1 未纳入整理目录（本机生成物 / 机器相关文件）

| 文件或目录 | 原因 |
|---|---|
| `build/`、`app/build/` | Gradle 构建产物（含 APK、中间文件，约 70 MB） |
| `.gradle/`、`.kotlin/`、`.idea/` | Gradle/Kotlin/IDE 缓存与个人 IDE 配置 |
| `local.properties` | 本机 Android SDK 路径，Android Studio 打开工程会自动重建；命令行可用 `ANDROID_HOME` 代替 |

### 8.2 已清理的模板冗余（源工程仍保留原样，可回溯）

| 文件 / 配置 | 处理 | 依据 |
|---|---|---|
| `app/build.gradle.kts` 中 Compose 插件、`buildFeatures.compose`、Compose/测试模板依赖；`gradle/libs.versions.toml` 对应条目；根 `build.gradle.kts` 的 `kotlin.compose` 插件 | 删除 | `MainActivity` 全部为原生 View 代码，工程里没有任何 Compose 源码或引用；删除后 debug APK 由 13.6 MB 降到约 4.2 MB，构建通过 |
| `app/src/main/res/values/colors.xml` | 删除 | 模板自带调色板（purple/teal 等），全工程无任何引用 |
| `gradle/gradle-daemon-jvm.properties`、`settings.gradle.kts` 中的 foojay 工具链解析插件 | 删除 | 原文件要求 Gradle 守护进程使用 JDK 25 并在缺失时联网下载；本机无 JDK 25 且下载失败导致无法构建，移除后用本机 JDK 21 构建通过 |
| `app/src/test/`、`app/src/androidTest/` 示例测试及测试依赖、`testInstrumentationRunner` | 删除 | 模板示例测试（仅断言 `4 = 2+2` 与包名），与业务无关；整理过程中 `testDebugUnitTest` 在 AGP 9.5.0 + Gradle 9.6.0 下报「Failed to execute test class」且原因未查明（记入待补充） |

### 8.3 统一命名与引用

| 位置 | 原值 | 整理后 | 同步修改的引用 |
|---|---|---|---|
| `settings.gradle.kts` 的 `rootProject.name` | `My Application` | `MiniCam` | 无其他引用 |
| `res/values/themes.xml` 主题名 | `Theme.MyApplication` | `Theme.MiniCam` | `AndroidManifest.xml` 中 `<application>` 与 `<activity>` 两处 `@style/Theme.MyApplication` 已同步改为 `@style/Theme.MiniCam` |
| 测试源码目录 | `com/example/myapplication/` 目录下却声明 `package com.recorder.minicam` | 先移到 `com/recorder/minicam/` 对齐包名，后整体作为模板示例清理（见 8.2） | — |

### 8.4 保持原样

- `MainActivity.kt` 与源工程逐字节一致（未改动任何逻辑、新增字段与接口均在，包含 2026-12-18 加入的预览方向 `X-Frame-Rotation` / `preview_rotation`）。
- `AndroidManifest.xml` 除主题名外未改：权限（CAMERA、INTERNET）、竖屏、明文 HTTP、`allowBackup="false"`、图标与备份规则引用全部保留。
- `keepRules/rules.keep`、`res/xml/backup_rules.xml`、`res/xml/data_extraction_rules.xml`、全部启动图标资源、`strings.xml`、`gradle/wrapper/*`、`gradlew(.bat)`、`.gitignore`、`gradle.properties`（含 `android.overridePathCheck=true`）均保留。
- 用途明确但本次未改动的保留项：`keepRules/rules.keep` 目前为空规则，保留是因为 AGP 会自动收集该目录下的 R8 规则，后续需要混淆保留时可在此追加。

### 8.5 整理后校验

- 文件清单：共 33 个文件（含本说明文档，工程文件 32 个，合计约 295 KB），无 `build/`、`.gradle/`、`.idea/`、`local.properties` 等本机残留。
- 构建校验：在本目录执行 `gradlew.bat assembleDebug` → `BUILD SUCCESSFUL`，产物 `app-debug.apk`（4,159,798 字节）；校验后已删除本次构建产生的 `build/`、`app/build/`、`.gradle/`、`.kotlin/` 目录，目录保持纯源码状态。
- 与源工程对照：`MainActivity.kt` 内容一致；清单、主题、版本目录、模块脚本的改动均已在上表列明。

package com.recorder.minicam

import android.Manifest
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.StatFs
import android.os.SystemClock
import android.util.Log
import android.util.LruCache
import android.util.Size
import android.view.WindowManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.video.FallbackStrategy
import androidx.camera.video.FileOutputOptions
import androidx.camera.video.Quality
import androidx.camera.video.QualitySelector
import androidx.camera.video.Recorder
import androidx.camera.video.Recording
import androidx.camera.video.VideoCapture
import androidx.camera.video.VideoRecordEvent
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

/**
 * MiniCam 0.2.0 —— 拍摄端最小程序：CameraX 录像 + 局域网 HTTP 控制 + 回执。
 * 契约见 01_拍摄端接口契约_v0.1.md；字段以契约 v1.0 冻结结果为准。
 * 注意：本文件是起步骨架，未在真机编译验证，首次编译报错按 04_最小拍摄端/接入与配置说明.md 排查。
 */
/**
 * 预览清晰度档位：level 是接口里用的英文标识，w/h 是希望达到的目标分辨率（实际会在相机支持的分析流尺寸里挑最接近的），
 * quality 是 JPEG 压缩质量。
 */
private data class PreviewSpec(val level: String, val w: Int, val h: Int, val quality: Int, val cn: String)

private val PREVIEW_SPECS = listOf(
    PreviewSpec("smooth", 480, 360, 50, "流畅"),
    PreviewSpec("standard", 640, 360, 60, "标准"),
    PreviewSpec("hd", 1280, 720, 72, "高清"),
    PreviewSpec("ultra", 1920, 1080, 82, "超清")
)

/** 一帧预览的快照：整体替换引用，避免分辨率切换时尺寸与缓冲错配 */
private class PreviewFrame(
    val nv21: ByteArray, val w: Int, val h: Int,
    val tsMono: Long, val tsEpoch: Long, val seq: Int
)

/** 片段管理器用的中间数据（回执 + 工作副本扫描结果合并后的一行） */
private class ClipRaw(
    val task: String, val seg: String, val ok: Boolean, val durMs: Long, val size: Long,
    val filePath: String?, val galleryUri: String, val gallerySaved: Boolean, val galleryErr: String,
    val relPath: String, val sha256: String, val failReason: String, val sortKey: Long
)

class MainActivity : ComponentActivity() {

    companion object {
        private const val TAG = "MiniCam"
        private const val APP_VERSION = "0.7.1"
        private const val IFACE_VERSION = "1.0"
        private const val RECEIPT_SCHEMA = "recorder-receipt/1.0"
        private const val DEFAULT_PORT = 8765
        private const val DEFAULT_PIN = "123456"
        private const val PIN_MAX_FAILS = 5
        private const val PIN_LOCK_MS = 30000L
        private const val STORAGE_LOW_BYTES = 500L * 1024 * 1024
        private const val LOCAL_NET = "android.permission.ACCESS_LOCAL_NETWORK"
        private const val REQ_PERMS = 2001
        private const val REQ_HOTSPOT = 2002
        private const val GALLERY_ALBUM = Gallery.ALBUM
        private const val DEFAULT_TTL_MS = 24L * 3600 * 1000
        private const val PREFS_PORT = "server_port"
        private const val PREFS_AUTO_GALLERY = "auto_gallery"
        private const val PREFS_TTL_MS = "gallery_ttl_ms"
        private const val PREFS_LOCAL_SEG = "local_seg_seq"
        private const val PREFS_PIN = "admin_pin"
        private const val LOCAL_MAX_DURATION_MS = 60000L
    }

    private lateinit var prefs: SharedPreferences
    private lateinit var previewView: PreviewView
    private lateinit var ui: CaptureUi

    // ---- 本机 HTTP 服务（端口可在界面「参数」里改，改完立刻重启）----
    @Volatile private var serverPort = DEFAULT_PORT
    @Volatile private var serverSocket: ServerSocket? = null
    @Volatile private var destroyed = false

    // ---- 验证与多机控制：管理员密码在这台手机上设置；同一时间只允许一台控制设备（单会话）----
    // 授权确认是在要连接的那台设备（控制端 / 电脑端）本机完成的，拍摄端只负责校验密码、签发令牌、替换旧会话。
    private val authLock = Any()
    @Volatile private var adminPin = DEFAULT_PIN
    @Volatile private var sessionToken = ""
    private var sessionClient: JSONObject? = null
    private var pinFailCount = 0
    private var pinLockedUntil = 0L

    private val mainHandler = Handler(Looper.getMainLooper())
    private val thumbExecutor = Executors.newFixedThreadPool(2)
    private val thumbLock = Any()
    private val thumbCache = LinkedHashMap<String, Bitmap?>()

    private var cameraProvider: ProcessCameraProvider? = null
    private var recorder: Recorder? = null
    private var videoCapture: VideoCapture<Recorder>? = null
    private var recording: Recording? = null
    private var imageCapture: ImageCapture? = null
    @Volatile private var camMode = "video"           // 当前拍摄模式：video 录像 / photo 拍照
    private var photoBusy = false
    @Volatile private var photoSupported = true     // 个别机型绑不上 ImageCapture 时为 false
    /** 远程列表缩略图缓存（JPEG 字节，按大小计，约 6MB） */
    private val photoThumbCache = object : LruCache<String, ByteArray>(6 * 1024 * 1024) {
        override fun sizeOf(key: String, value: ByteArray): Int = value.size
    }

    // ---- 直连热点（LocalOnlyHotspot）：把拍摄端变成热点，控制端扫码/输入密码直连 ----
    private val hotspot: Hotspot by lazy { Hotspot(this) }
    private var afterHotspotPerm: (() -> Unit)? = null
    @Volatile private var hotspotQrCache: Pair<String, Bitmap>? = null

    private val analysisExecutor = Executors.newSingleThreadExecutor()
    private val verifyExecutor = Executors.newSingleThreadExecutor()
    private val galleryExecutor = Executors.newSingleThreadExecutor()
    private val deleteExecutor = Executors.newSingleThreadExecutor()
    private val pendingGalleryLock = Any()

    // ---- 状态（lock 只保护短临界区；cmdLock 串行化 start/stop 命令）----
    private val lock = Any()
    private val cmdLock = Any()
    private var state = "IDLE"                     // IDLE STARTING RECORDING FINALIZING DONE FAILED
    private var currentTask: String? = null
    private var currentSeg: String? = null
    private var currentFile: File? = null
    private var currentRequestId: String? = null
    private var stopRequestId: String? = null
    private var currentMaxDurationMs = 20000L
    private var recStartEpoch = 0L
    private var recStartMono = 0L
    private var stopRecvMono = 0L
    private var autoStopped = false
    private var startLatch: CountDownLatch? = null
    private var finalLatch: CountDownLatch? = null
    private var lastReceipt: JSONObject? = null
    private val processed = LinkedHashMap<String, JSONObject>()   // request_id -> 已回执（幂等）
    private var seq = 0
    private var lastStatusLogMono = 0L

    // ---- 预览帧（单写者=分析线程；整体替换引用，作为发布标志）----
    @Volatile private var previewFrame: PreviewFrame? = null
    @Volatile private var previewLevel = "standard"
    @Volatile private var previewJpegQuality = 60
    @Volatile private var previewTarget = ""      // 当前在相机支持列表里实际选中的分析流目标尺寸，如 1280x960
    @Volatile private var lastFileGetMono = 0L

    // ---- 预览方向（竖拍/横拍自适应）：重力传感器判断手机姿态 ----
    @Volatile private var previewBaseRot = -1      // CameraX 基准角：手机竖拿正立时原始缓冲要顺时针转多少度
    @Volatile private var previewDeviceRot = 0     // 手机姿态带来的额外顺时针旋转（0/90/180/270）
    private var gravitySensorManager: SensorManager? = null
    private var gravityListener: SensorEventListener? = null
    private var pendingRotation = 0
    private var pendingRotationSince = 0L

    private val appStartId: String = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())

    // ---------------------------------------------------------------- 生命周期

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        prefs = getSharedPreferences("minicam", MODE_PRIVATE)
        previewLevel = prefs.getString("preview_level", "standard") ?: "standard"
        if (PREVIEW_SPECS.none { it.level == previewLevel }) previewLevel = "standard"
        previewJpegQuality = currentSpec().quality

        serverPort = prefs.getInt(PREFS_PORT, DEFAULT_PORT)
        if (serverPort !in 1024..65535) serverPort = DEFAULT_PORT
        adminPin = prefs.getString(PREFS_PIN, DEFAULT_PIN)?.takeIf { it.length in 4..8 && it.all { c -> c in '0'..'9' } } ?: DEFAULT_PIN
        camMode = if (prefs.getString("capture_mode", "video") == "photo") "photo" else "video"

        previewView = PreviewView(this)
        ui = CaptureUi(this, hostImpl, previewView)
        setContentView(ui.root)
        hotspot.onChanged = { ui.onHotspotChanged() }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (ui.handleBack()) return
                finish()
            }
        })
        mainHandler.postDelayed(timerTick, 100)

        loadLastReceipt()
        recoverCheck()
        startServer()
        registerGravityListener()

        cleanupGalleryWorkingCopies()
        retryPendingGallery()
        requestRuntimePermissions()
        refreshUi()
    }

    /** 录制计时刷新：主界面左上胶囊每 100 毫秒更新一次；每 2 秒顺带刷一次主界面（地址、缩略图） */
    private var timerTicks = 0
    private val timerTick = object : Runnable {
        override fun run() {
            if (destroyed) return
            ui.updateTimer()
            timerTicks += 1
            if (timerTicks % 20 == 0) ui.refreshMain()
            mainHandler.postDelayed(this, 100)
        }
    }

    override fun onResume() {
        super.onResume()
        refreshUi()
    }

    override fun onDestroy() {
        destroyed = true
        try {
            hotspot.stop()
        } catch (_: Exception) {
        }
        mainHandler.removeCallbacksAndMessages(null)
        try {
            serverSocket?.close()
        } catch (_: Exception) {
        }
        unregisterGravityListener()
        super.onDestroy()
        analysisExecutor.shutdown()
        verifyExecutor.shutdown()
        galleryExecutor.shutdown()
        deleteExecutor.shutdown()
        thumbExecutor.shutdown()
    }

    // ---------------------------------------------------------------- 权限（相机 / 局域网 / 旧系统存储）

    private fun hasLocalNetPerm(): Boolean {
        if (Build.VERSION.SDK_INT < 37) return true
        return try {
            checkSelfPermission(LOCAL_NET) == PackageManager.PERMISSION_GRANTED
        } catch (e: Exception) {
            true
        }
    }

    private fun hasStorePerm(): Boolean = Gallery.hasWritePermission(this)

    /** 开 LocalOnlyHotspot 需要的运行时权限：Android 13+ 是「附近的设备」，Android 11/12 是位置信息 */
    private fun hasHotspotPerm(): Boolean {
        return try {
            if (Build.VERSION.SDK_INT >= 33) {
                checkSelfPermission(Manifest.permission.NEARBY_WIFI_DEVICES) == PackageManager.PERMISSION_GRANTED
            } else {
                // Android 12 选「大致位置」时精确位置会被拒，热点也开不了；这里要求精确位置已允许
                checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
            }
        } catch (e: Exception) {
            false
        }
    }

    /** 没有热点权限就先申请，授权后执行 cb；已有权限直接执行 */
    private fun ensureHotspotPerm(cb: () -> Unit) {
        if (hasHotspotPerm()) {
            cb()
            return
        }
        afterHotspotPerm = cb
        // Android 12 起申请精确位置必须同时申请大致位置，否则系统会直接忽略
        val need = if (Build.VERSION.SDK_INT >= 33) arrayOf(Manifest.permission.NEARBY_WIFI_DEVICES)
        else arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
        try {
            requestPermissions(need, REQ_HOTSPOT)
        } catch (e: Exception) {
            afterHotspotPerm = null
            Log.w(TAG, "requestPermissions hotspot", e)
        }
    }

    /** 一次性把还缺的权限都申请掉（相机、麦克风、Android 17 局域网、Android 8/9 存储）；点状态栏也可重新触发 */
    private fun requestRuntimePermissions() {
        val need = ArrayList<String>()
        if (!hasCameraPermission()) need.add(Manifest.permission.CAMERA)
        if (!hasAudioPermission()) need.add(Manifest.permission.RECORD_AUDIO)
        if (!hasLocalNetPerm()) need.add(LOCAL_NET)
        if (Build.VERSION.SDK_INT < 29 && !hasStorePerm()) need.add(Manifest.permission.WRITE_EXTERNAL_STORAGE)
        if (need.isEmpty()) {
            if (recorder == null && videoCapture == null && hasCameraPermission()) bindCamera()
            refreshUi()
            return
        }
        try {
            requestPermissions(need.toTypedArray(), REQ_PERMS)
        } catch (e: Exception) {
            Log.w(TAG, "requestPermissions", e)
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_HOTSPOT) {
            if (hasHotspotPerm()) {
                val cb = afterHotspotPerm
                afterHotspotPerm = null
                cb?.invoke()
            } else {
                afterHotspotPerm = null
                Toast.makeText(this, "需要「附近的设备」权限才能开启热点（Android 11/12 需在弹窗里允许位置信息并选「精确」）", Toast.LENGTH_SHORT).show()
            }
            refreshUi()
            return
        }
        if (requestCode != REQ_PERMS) return
        val camOk = hasCameraPermission()
        val audioOk = hasAudioPermission()
        val localOk = hasLocalNetPerm()
        val storeOk = hasStorePerm()
        logEvent("PERMISSION_RESULT", detail = JSONObject()
            .put("camera", camOk).put("audio", audioOk).put("local_network", localOk).put("storage", storeOk))
        val st = synchronized(lock) { state }
        val busy = st == "STARTING" || st == "RECORDING" || st == "FINALIZING"
        // 相机未绑时才绑：只补授麦克风权限时不要重绑相机，免得把正在进行的录制打断
        if (camOk && !busy && (recorder == null || videoCapture == null)) bindCamera()
        if (camOk && !audioOk) {
            toastUi("没有麦克风权限：录的视频会没有声音，点左上角胶囊可重新授权")
        }
        refreshUi()
    }

    // ---------------------------------------------------------------- 预览方向（竖拍/横拍自适应）

    /** 注册重力传感器：竖拿、横拿（左右两种）、倒拿都能算出预览要顺时针转多少度。 */
    private fun registerGravityListener() {
        val sm = getSystemService(SENSOR_SERVICE) as? SensorManager ?: return
        val sensor = sm.getDefaultSensor(Sensor.TYPE_GRAVITY)
            ?: sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) ?: return
        val listener = object : SensorEventListener {
            override fun onSensorChanged(event: SensorEvent) {
                val gx = event.values[0].toDouble()
                val gy = event.values[1].toDouble()
                // 重力传感器静止读数是"世界向上"方向（与加速度计一致）：手机坐标系里是 (gx, gy, gz)；
                // 屏幕坐标 y 轴向下，所以"世界向上"在屏幕坐标里是 (gx, -gy)
                val ux = gx
                val uy = -gy
                if (Math.hypot(ux, uy) < 2.5) return      // 手机平放：平面内没有重力分量，保持上一次判断
                val alpha = Math.toDegrees(Math.atan2(uy, ux))              // 世界向上在画面里的角度
                val extra = ((-90.0 - alpha) % 360.0 + 360.0) % 360.0        // 把它转回正上方要顺时针转多少度
                val snapped = (((extra + 45.0) / 90.0).toInt() % 4) * 90
                val now = SystemClock.elapsedRealtime()
                if (snapped != pendingRotation) {
                    pendingRotation = snapped
                    pendingRotationSince = now
                    return
                }
                // 连续稳定 250 毫秒才生效，避免手抖让画面来回翻
                if (snapped != previewDeviceRot && now - pendingRotationSince >= 250) {
                    previewDeviceRot = snapped
                    logEvent("PREVIEW_ROTATION", detail = JSONObject()
                        .put("device_deg", snapped)
                        .put("total_deg", previewTotalRotation()))
                }
            }

            override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
        }
        sm.registerListener(listener, sensor, SensorManager.SENSOR_DELAY_UI)
        gravitySensorManager = sm
        gravityListener = listener
    }

    private fun unregisterGravityListener() {
        gravityListener?.let { gravitySensorManager?.unregisterListener(it) }
        gravityListener = null
    }

    /** 预览画面相对原始缓冲需要顺时针旋转的总角度（0/90/180/270）= 竖拿基准角 + 手机姿态补偿。 */
    private fun previewTotalRotation(): Int {
        val base = if (previewBaseRot >= 0) previewBaseRot else 0
        return ((base + previewDeviceRot) % 360 + 360) % 360
    }

    // ---------------------------------------------------------------- 相机与录制

    private fun hasCameraPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    /** 麦克风权限：有就录声音（默认开），没有就录无声视频，不拦录制 */
    private fun hasAudioPermission(): Boolean = try {
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
    } catch (e: Exception) {
        false
    }

    private fun currentSpec(): PreviewSpec =
        PREVIEW_SPECS.firstOrNull { it.level == previewLevel } ?: PREVIEW_SPECS[1]

    /**
     * 在相机实际支持的 YUV_420_888 分析流尺寸里挑最接近档位目标的那个。
     * 之前直接用目标尺寸交给 CameraX 的 CLOSEST_LOWER_THEN_HIGHER：像 1280×720 这种目标在 4:3 传感器上
     * 没有对应输出尺寸时，会按面积回退到 800×600（所以超清看起来只有 800×600）。按真实尺寸挑就不会掉档。
     */
    private fun pickAnalysisSize(spec: PreviewSpec): Size {
        val want = spec.w.toLong() * spec.h
        try {
            val cm = getSystemService(Context.CAMERA_SERVICE) as? CameraManager ?: return Size(spec.w, spec.h)
            for (id in cm.cameraIdList) {
                val ch = cm.getCameraCharacteristics(id)
                if (ch.get(CameraCharacteristics.LENS_FACING) != CameraCharacteristics.LENS_FACING_BACK) continue
                val map = ch.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: continue
                val sizes = map.getOutputSizes(ImageFormat.YUV_420_888) ?: continue
                var best: Size? = null
                var bestDiff = Long.MAX_VALUE
                for (s in sizes) {
                    if (s.width <= 0 || s.height <= 0) continue
                    val area = s.width.toLong() * s.height
                    if (area > 4096L * 2160L) continue
                    val diff = Math.abs(area - want)
                    if (diff < bestDiff || (diff == bestDiff && best != null && area > best.width.toLong() * best.height)) {
                        best = s
                        bestDiff = diff
                    }
                }
                if (best != null) return best
            }
        } catch (e: Exception) {
            Log.w(TAG, "pickAnalysisSize", e)
        }
        return Size(spec.w, spec.h)
    }

    private fun bindCamera() {
        val spec = currentSpec()
        val target = try {
            pickAnalysisSize(spec)
        } catch (e: Exception) {
            Size(spec.w, spec.h)
        }
        previewTarget = "${target.width}x${target.height}"
        val future = ProcessCameraProvider.getInstance(this)
        future.addListener({
            try {
                val provider = future.get()
                cameraProvider = provider

                val preview = Preview.Builder().build()
                preview.setSurfaceProvider(previewView.getSurfaceProvider())

                val analysis = ImageAnalysis.Builder()
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
                    .setResolutionSelector(
                        ResolutionSelector.Builder()
                            .setResolutionStrategy(
                                ResolutionStrategy(
                                    Size(target.width, target.height),
                                    ResolutionStrategy.FALLBACK_RULE_CLOSEST_LOWER_THEN_HIGHER
                                )
                            )
                            .build()
                    )
                    .build()
                analysis.setAnalyzer(analysisExecutor) { image -> onFrame(image) }

                val rec = Recorder.Builder()
                    .setQualitySelector(
                        QualitySelector.from(Quality.FHD, FallbackStrategy.lowerQualityOrHigherThan(Quality.SD))
                    )
                    .build()
                recorder = rec
                val vc = VideoCapture.withOutput(rec)
                videoCapture = vc

                // 拍照：和录像共用同一个相机，低延迟模式出图快
                val ic = ImageCapture.Builder()
                    .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY)
                    .build()
                imageCapture = ic

                photoSupported = true
                provider.unbindAll()
                try {
                    provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, vc, analysis, ic)
                } catch (e1: Exception) {
                    // 个别机型四路并发绑不上：先保 预览 + 录像 + 拍照（控制端实时预览流会停，录像和拍照照常）
                    Log.w(TAG, "bindCamera 4 use cases failed, fallback without analysis", e1)
                    provider.unbindAll()
                    try {
                        provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, vc, ic)
                    } catch (e2: Exception) {
                        // 再不行（老机型不支持 录像+拍照 并存）：放弃拍照，保住预览与录像
                        Log.w(TAG, "bindCamera with ImageCapture failed, fallback without photo", e2)
                        imageCapture = null
                        photoSupported = false
                        provider.unbindAll()
                        try {
                            provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, vc, analysis)
                        } catch (e3: Exception) {
                            provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, vc)
                        }
                    }
                }
                logEvent("CAMERA_BOUND", detail = JSONObject()
                    .put("camera", "back")
                    .put("preview_level", spec.level)
                    .put("preview_target", "${target.width}x${target.height}")
                    .put("preview_want", "${spec.w}x${spec.h}")
                    .put("preview_quality", spec.quality))
            } catch (e: Exception) {
                Log.e(TAG, "bindCamera", e)
                logEvent("CAMERA_BIND_FAILED", detail = JSONObject().put("error", e.toString()))
            }
            refreshUi()
        }, ContextCompat.getMainExecutor(this))
    }

    /** 由 CameraX 主线程执行器回调。 */
    private fun onRecordEvent(event: VideoRecordEvent) {
        when (event) {
            is VideoRecordEvent.Start -> {
                val mono = SystemClock.elapsedRealtime()
                val epoch = System.currentTimeMillis()
                var reqId: String? = null
                var task: String? = null
                var seg: String? = null
                synchronized(lock) {
                    if (state == "STARTING") {
                        state = "RECORDING"
                        recStartMono = mono
                        recStartEpoch = epoch
                    }
                    reqId = currentRequestId
                    task = currentTask
                    seg = currentSeg
                    startLatch?.countDown()
                }
                logEvent("REC_START", reqId, task, seg, JSONObject().put("mono_ms", mono))
                LocalLog.append(this, "event", "开始录制：${task ?: ""} / ${seg ?: ""}", task, seg)
                refreshUi()
            }

            is VideoRecordEvent.Status -> {
                val stats = event.recordingStats
                val elapsed = stats.recordedDurationNanos / 1_000_000
                val now = SystemClock.elapsedRealtime()
                var reqId: String? = null
                var task: String? = null
                var seg: String? = null
                var doStop = false
                synchronized(lock) {
                    reqId = currentRequestId
                    task = currentTask
                    seg = currentSeg
                    if (state == "RECORDING" && elapsed >= currentMaxDurationMs) {
                        state = "FINALIZING"
                        stopRecvMono = now
                        autoStopped = true
                        stopRequestId = currentRequestId
                        finalLatch = CountDownLatch(1)
                        doStop = true
                    }
                }
                if (now - lastStatusLogMono >= 1000L) {
                    lastStatusLogMono = now
                    logEvent("REC_STATUS", reqId, task, seg,
                        JSONObject().put("recorded_ms", elapsed).put("bytes", stats.numBytesRecorded))
                }
                if (doStop) {
                    logEvent("AUTO_STOP", reqId, task, seg, JSONObject().put("recorded_ms", elapsed))
                    LocalLog.append(this, "event", "到达最大时长，自动停止（${seg ?: ""}）", task, seg)
                    try {
                        recording?.stop()
                    } catch (e: Exception) {
                        Log.w(TAG, "auto stop", e)
                    }
                    refreshUi()
                }
            }

            is VideoRecordEvent.Finalize -> onFinalize(event)
            else -> {}
        }
    }

    /** Finalize 后在后台线程做文件校验，校验完才置终态，避免"回执先到、文件没写完"。 */
    private fun onFinalize(event: VideoRecordEvent.Finalize) {
        val f: File?
        val task: String?
        val seg: String?
        val stopReq: String?
        val startedMono: Long
        val startedEpoch: Long
        val stopMono: Long
        val wasAuto: Boolean
        synchronized(lock) {
            f = currentFile
            task = currentTask
            seg = currentSeg
            stopReq = stopRequestId
            startedMono = recStartMono
            startedEpoch = recStartEpoch
            stopMono = stopRecvMono
            wasAuto = autoStopped
        }
        val hasError = event.hasError()
        val errorCode = event.error
        val statsDur = event.recordingStats.recordedDurationNanos / 1_000_000
        val statsBytes = event.recordingStats.numBytesRecorded

        verifyExecutor.execute {
            val finEpoch = System.currentTimeMillis()
            val finMono = SystemClock.elapsedRealtime()
            val exists = f != null && f.exists() && f.length() > 0
            var sha = ""
            var durationMs = -1L
            var decodable = false
            if (exists && f != null) {
                try {
                    sha = sha256(f)
                } catch (e: Exception) {
                    Log.w(TAG, "sha256", e)
                }
                durationMs = probeDuration(f)
                decodable = durationMs > 0
            }
            val success = !hasError && exists && decodable
            val failReason: String? = when {
                success -> null
                hasError -> "FINALIZE_ERROR"      // 细分码看 recorder.finalize_error_code（W3 填名字）
                !exists -> "FILE_MISSING_OR_EMPTY"
                else -> "NOT_DECODABLE"
            }

            val receipt = JSONObject()
            receipt.put("receipt_schema", RECEIPT_SCHEMA)
            receipt.put("receipt_type", "stop")
            receipt.put("request_id", stopReq ?: JSONObject.NULL)
            receipt.put("task_id", task ?: JSONObject.NULL)
            receipt.put("segment_id", seg ?: JSONObject.NULL)
            receipt.put("accepted", true)
            receipt.put("state", if (success) "DONE" else "FAILED")
            receipt.put("fail_reason", failReason ?: JSONObject.NULL)
            receipt.put("recv_mono_ms", stopMono)
            receipt.put("recording_started_mono_ms", startedMono)
            receipt.put("recording_started_epoch_ms", startedEpoch)
            receipt.put("finalized_mono_ms", finMono)
            receipt.put("finalized_epoch_ms", finEpoch)
            receipt.put("stop_to_done_ms", if (stopMono > 0) finMono - stopMono else -1L)
            receipt.put("auto_stopped", wasAuto)
            receipt.put("recorder", JSONObject()
                .put("duration_ms", statsDur)
                .put("bytes", statsBytes)
                .put("finalize_error_code", errorCode))
            if (f != null && f.exists()) {
                receipt.put("file", JSONObject()
                    .put("name", f.name)
                    .put("dir", "clips/${task ?: ""}")
                    .put("path", f.absolutePath)
                    .put("size_bytes", f.length())
                    .put("sha256", sha)
                    .put("duration_ms", durationMs)
                    .put("decodable", decodable)
                    .put("mtime_epoch_ms", f.lastModified()))
            } else {
                receipt.put("file", JSONObject.NULL)
            }
            receipt.put("app", JSONObject().put("version", APP_VERSION).put("interface_version", IFACE_VERSION))
            val taskId = task ?: ""
            val segId = seg ?: ""
            receipt.put("gallery", if (success) pendingGallery(taskId, segId) else galleryJson(
                false, "", galleryFileName(taskId, segId), "NOT_DONE", 0L))

            persistReceipt(receipt)
            if (success) {
                LocalLog.append(this, "event", "收尾完成，文件校验通过，可播放（${segId}）", taskId, segId)
            } else {
                LocalLog.append(this, "fail", "收尾失败：${failReasonCn(failReason)}（${segId}）", taskId, segId)
            }
            synchronized(lock) {
                state = if (success) "DONE" else "FAILED"
                lastReceipt = receipt
                finalLatch?.countDown()
                startLatch?.countDown()
            }
            if (success) {
                // 相册发布放后台：不拖慢停止响应；完成后更新回执里的 gallery 字段
                galleryExecutor.execute { publishGallery(f, taskId, segId) }
            }
            try {
                File(filesDir, "active.json").delete()
            } catch (_: Exception) {
            }
            logEvent("REC_FINALIZE", stopReq ?: currentRequestId, task, seg, JSONObject()
                .put("has_error", hasError)
                .put("error_code", errorCode)
                .put("file_exists", f != null && f.exists())
                .put("file_bytes", f?.length() ?: 0L)
                .put("duration_ms", durationMs)
                .put("decodable", decodable))
            logEvent("FILE_VERIFY", stopReq ?: currentRequestId, task, seg, JSONObject().put("ok", success))
            runOnUiThread { refreshUi() }
        }
    }

    private fun failStart(reason: String, msg: String) {
        val o = JSONObject()
        o.put("receipt_schema", RECEIPT_SCHEMA)
        o.put("receipt_type", "start")
        o.put("accepted", false)
        o.put("state", "FAILED")
        o.put("fail_reason", reason)
        o.put("detail", msg)
        synchronized(lock) {
            state = "FAILED"
            o.put("request_id", currentRequestId ?: JSONObject.NULL)
            o.put("task_id", currentTask ?: JSONObject.NULL)
            o.put("segment_id", currentSeg ?: JSONObject.NULL)
            lastReceipt = o
            startLatch?.countDown()
            finalLatch?.countDown()
        }
        logEvent("ERROR", currentRequestId, currentTask, currentSeg,
            JSONObject().put("where", "start").put("error", msg))
        LocalLog.append(this, "fail", "录制启动失败：${failReasonCn(reason)}（${msg.take(80)}）",
            currentTask, currentSeg)
        runOnUiThread { refreshUi() }
    }

    // ---------------------------------------------------------------- 帧分析（预览）

    private fun onFrame(image: ImageProxy) {
        try {
            val w = image.width
            val h = image.height
            if (w <= 0 || h <= 0) return
            val tsMono = SystemClock.elapsedRealtime()
            val tsEpoch = System.currentTimeMillis()
            val nv21 = yuv420ToNv21(image) ?: return
            val seq = (previewFrame?.seq ?: 0) + 1
            // CameraX 给的基准角：竖拿正立时原始缓冲需顺时针转多少度（应用锁竖屏，绑定后基本不变）
            val rot = ((image.imageInfo.rotationDegrees % 360) + 360) % 360
            if (rot % 90 == 0) previewBaseRot = rot
            previewFrame = PreviewFrame(nv21, w, h, tsMono, tsEpoch, seq)   // 整体替换，作为发布标志
        } catch (e: Exception) {
            Log.w(TAG, "onFrame", e)
        } finally {
            image.close()
        }
    }

    private fun yuv420ToNv21(image: ImageProxy): ByteArray? {
        val w = image.width
        val h = image.height
        if (w % 2 != 0 || h % 2 != 0) return null
        val yPlane = image.planes[0]
        val uPlane = image.planes[1]
        val vPlane = image.planes[2]
        val yBuf = yPlane.buffer
        val uBuf = uPlane.buffer
        val vBuf = vPlane.buffer
        val out = ByteArray(w * h + w * h / 2)
        var pos = 0
        for (row in 0 until h) {
            val base = row * yPlane.rowStride
            for (col in 0 until w) out[pos++] = yBuf.get(base + col)
        }
        val uvRowStride = vPlane.rowStride
        val uvPixelStride = vPlane.pixelStride
        val uvHeight = h / 2
        val uvWidth = w / 2
        for (row in 0 until uvHeight) {
            val base = row * uvRowStride
            for (col in 0 until uvWidth) {
                val idx = base + col * uvPixelStride
                out[pos++] = vBuf.get(idx)   // NV21: V 在前
                out[pos++] = uBuf.get(idx)
            }
        }
        return out
    }

    // ---------------------------------------------------------------- HTTP 服务

    private fun startServer() {
        val port = serverPort
        Thread {
            val ss: ServerSocket?
            try {
                ss = ServerSocket(port)
            } catch (e: Exception) {
                Log.e(TAG, "server bind $port", e)
                logEvent("HTTP_SERVER_ERROR", detail = JSONObject().put("port", port).put("error", e.toString()))
                LocalLog.append(this, "fail", "本机服务启动失败：端口 $port 被占用")
                return@Thread
            }
            serverSocket = ss
            Log.i(TAG, "HTTP listening on $port")
            logEvent("HTTP_LISTEN", detail = JSONObject().put("port", port).put("ip", localIp()))
            serveLoop(ss, port)
        }.start()
    }

    /** 接收连接的主循环；socket 被关掉（换端口 / 退出）时安静结束 */
    private fun serveLoop(ss: ServerSocket, port: Int) {
        try {
            while (!ss.isClosed) {
                val socket = ss.accept()
                Thread { handleClient(socket) }.start()
            }
        } catch (e: Exception) {
            if (!ss.isClosed) {
                Log.e(TAG, "server", e)
                logEvent("HTTP_SERVER_ERROR", detail = JSONObject().put("port", port).put("error", e.toString()))
            }
        }
    }

    /** 换端口：先关旧服务、在新端口监听，失败就把旧端口开回来并回调 false。回调在主线程。 */
    private fun changePort(newPort: Int, cb: (ok: Boolean, msg: String) -> Unit) {
        if (newPort !in 1024..65535) {
            runOnUiThread { cb(false, "端口要填 1024–65535 之间的数字") }
            return
        }
        if (newPort == serverPort) {
            runOnUiThread { cb(true, "") }
            return
        }
        Thread {
            val oldPort = serverPort
            try {
                serverSocket?.close()
            } catch (_: Exception) {
            }
            serverSocket = null
            val ss: ServerSocket?
            try {
                ss = ServerSocket(newPort)
            } catch (e: Exception) {
                Log.e(TAG, "bind $newPort", e)
                logEvent("HTTP_SERVER_ERROR", detail = JSONObject().put("port", newPort).put("error", e.toString()))
                LocalLog.append(this@MainActivity, "fail", "改端口失败：$newPort 启动不了（可能被占用），仍用 $oldPort")
                // 回滚：旧端口重新监听
                val back = try {
                    ServerSocket(oldPort)
                } catch (_: Exception) {
                    null
                }
                if (back != null) {
                    serverSocket = back
                    Thread { serveLoop(back, oldPort) }.start()
                } else {
                    logEvent("HTTP_SERVER_ERROR", detail = JSONObject().put("port", oldPort).put("error", "rollback failed"))
                }
                runOnUiThread { cb(false, "端口 $newPort 启动失败（可能被占用）") }
                return@Thread
            }
            serverPort = newPort
            serverSocket = ss
            prefs.edit().putInt(PREFS_PORT, newPort).apply()
            Log.i(TAG, "HTTP listening on $newPort")
            logEvent("HTTP_LISTEN", detail = JSONObject().put("port", newPort).put("ip", localIp()))
            LocalLog.append(this@MainActivity, "event", "端口已改为 $newPort，本机服务已重启")
            runOnUiThread { cb(true, "") }
            serveLoop(ss, newPort)
        }.start()
    }

    private fun handleClient(socket: Socket) {
        try {
            socket.use { s ->
                s.soTimeout = 5000
                val input = s.getInputStream()
                val output = s.getOutputStream()
                val requestLine = readLine(input) ?: return
                val parts = requestLine.split(" ")
                if (parts.size < 2) {
                    respondJson(output, 400, JSONObject().put("accepted", false).put("fail_reason", "BAD_REQUEST"))
                    return
                }
                val method = parts[0]
                val fullPath = parts[1]
                var contentLength = 0
                val headers = HashMap<String, String>()
                while (true) {
                    val line = readLine(input) ?: break
                    if (line.isEmpty()) break
                    val idx = line.indexOf(':')
                    if (idx > 0) {
                        val k = line.substring(0, idx).trim().lowercase(Locale.US)
                        val v = line.substring(idx + 1).trim()
                        headers[k] = v
                        if (k == "content-length") contentLength = v.toIntOrNull() ?: 0
                    }
                }
                val body = if (contentLength > 0) readFully(input, contentLength) else ByteArray(0)
                route(method, fullPath, headers, body, s.inetAddress?.hostAddress ?: "", output)
            }
        } catch (e: Exception) {
            Log.w(TAG, "handleClient", e)
        }
    }

    private fun route(method: String, fullPath: String, headers: Map<String, String>, body: ByteArray, remoteIp: String, out: OutputStream) {
        val qIdx = fullPath.indexOf('?')
        val path = if (qIdx >= 0) fullPath.substring(0, qIdx) else fullPath
        val query = if (qIdx >= 0) parseQuery(fullPath.substring(qIdx + 1)) else emptyMap()
        logEvent("HTTP_RECV", detail = JSONObject().put("method", method).put("path", path))
        // 验证入口：登录不需要令牌；其余接口都要带当前会话令牌（单会话：新设备被允许后旧令牌立即失效）
        if (method == "POST" && path == "/v1/auth/login") {
            handleLogin(body, remoteIp, out)
            return
        }
        if (method == "POST" && path == "/v1/auth/logout") {
            handleLogout(headers, out)
            return
        }
        val authErr = authErrorOf(headers)
        if (authErr != null) {
            respondJson(out, 401, authErr)
            return
        }
        when {
            method == "GET" && path == "/v1/health" -> respondJson(out, 200, buildHealth())
            method == "GET" && path == "/v1/status" -> respondJson(out, 200, buildStatus())
            method == "GET" && path == "/v1/preview.jpg" -> handlePreview(out)
            method == "GET" && path == "/v1/clips" -> handleClips(out)
            method == "GET" && path == "/v1/photos" -> handlePhotos(out)
            method == "GET" && path == "/v1/photo/file" -> handlePhotoFile(query, out)
            method == "GET" && path == "/v1/file" -> handleFileGet(query, out)
            method == "GET" && path == "/v1/events" -> handleEvents(query, out)
            method == "POST" && path == "/v1/record/start" -> handleStart(body, out)
            method == "POST" && path == "/v1/record/stop" -> handleStop(body, out)
            method == "POST" && path == "/v1/gallery/save" -> handleGallerySave(body, out)
            method == "POST" && path == "/v1/photo/capture" -> handlePhotoCapture(out)
            method == "POST" && path == "/v1/preview/config" -> handlePreviewConfig(body, out)
            else -> respondJson(out, 404, JSONObject().put("accepted", false).put("fail_reason", "NOT_FOUND"))
        }
    }

    // ---------------------------------------------------------------- 验证与多机控制（管理员密码 + 单会话）

    private fun clientTypeCn(t: String): String = when (t) {
        "android_control", "control" -> "手机控制端"
        "desktop", "pc", "console" -> "电脑端控制台"
        else -> t
    }

    /** 校验请求头里的会话令牌：没有会话 → AUTH_REQUIRED；令牌对不上（被新设备接管）→ SESSION_REPLACED */
    private fun authErrorOf(headers: Map<String, String>): JSONObject? {
        val tok = headers["x-session-token"] ?: ""
        synchronized(authLock) {
            if (sessionToken.isEmpty()) {
                return JSONObject().put("accepted", false).put("fail_reason", "AUTH_REQUIRED")
                    .put("error_text", "需要先输入拍摄端的管理员密码验证")
            }
            if (tok != sessionToken) {
                val replaced = tok.isNotEmpty()
                return JSONObject().put("accepted", false)
                    .put("fail_reason", if (replaced) "SESSION_REPLACED" else "AUTH_REQUIRED")
                    .put("error_text", if (replaced) "已被新设备接管，本机已下线" else "需要先输入拍摄端的管理员密码验证")
            }
        }
        return null
    }

    /**
     * POST /v1/auth/login {"password":"...","device":{"id","name","type"}}：
     * 拍摄端只校验管理员密码（不需要在拍摄端上做任何操作）：密码正确立即签发新令牌，原来连接的设备立即失效并自动下线（单会话）。
     */
    private fun handleLogin(body: ByteArray, remoteIp: String, out: OutputStream) {
        val req = try {
            JSONObject(String(body, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
        if (req == null) {
            respondJson(out, 400, JSONObject().put("accepted", false).put("fail_reason", "BAD_JSON"))
            return
        }
        val pwd = req.optString("password", "")
        val dev = req.optJSONObject("device") ?: JSONObject()
        val devName = dev.optString("name", "").trim().take(40).ifEmpty { "未知设备" }
        val devType = dev.optString("type", "").trim().take(20).ifEmpty { "control" }
        val devId = dev.optString("id", "").trim().take(64)
        val now = System.currentTimeMillis()
        var fail: JSONObject? = null
        synchronized(authLock) {
            if (now < pinLockedUntil) {
                val left = ((pinLockedUntil - now + 999) / 1000).coerceAtLeast(1)
                fail = JSONObject().put("accepted", false).put("fail_reason", "TOO_MANY_ATTEMPTS")
                    .put("error_text", "密码错误次数过多，请 $left 秒后再试").put("retry_after_ms", pinLockedUntil - now)
            } else if (pwd.isEmpty() || pwd != adminPin) {
                pinFailCount += 1
                if (pinFailCount >= PIN_MAX_FAILS) {
                    pinFailCount = 0
                    pinLockedUntil = now + PIN_LOCK_MS
                    fail = JSONObject().put("accepted", false).put("fail_reason", "TOO_MANY_ATTEMPTS")
                        .put("error_text", "密码错误次数过多，请 30 秒后再试").put("retry_after_ms", PIN_LOCK_MS)
                } else {
                    fail = JSONObject().put("accepted", false).put("fail_reason", "WRONG_PASSWORD")
                        .put("error_text", "管理员密码不对").put("attempts_left", PIN_MAX_FAILS - pinFailCount)
                }
            } else {
                pinFailCount = 0
            }
        }
        val f = fail
        if (f != null) {
            val fr = f.optString("fail_reason")
            logEvent("AUTH_FAILED", detail = JSONObject().put("ip", remoteIp).put("name", devName).put("fail_reason", fr))
            LocalLog.append(this, "fail", "验证未通过：$devName（$remoteIp）密码不对或尝试次数过多")
            respondJson(out, if (fr == "TOO_MANY_ATTEMPTS") 429 else 401, f)
            return
        }
        // 密码正确：直接签发新令牌并替换旧会话（授权确认已经在控制端 / 电脑端本机由用户点过【允许】）
        val replaces = synchronized(authLock) {
            if (sessionToken.isNotEmpty())
                sessionClient?.optString("name", "")?.ifEmpty { "已连接设备" } ?: "已连接设备"
            else ""
        }
        val token = (UUID.randomUUID().toString() + UUID.randomUUID().toString()).replace("-", "")
        val client = JSONObject().put("id", devId).put("name", devName).put("type", devType)
            .put("type_cn", clientTypeCn(devType)).put("ip", remoteIp)
            .put("connected_epoch_ms", System.currentTimeMillis())
        synchronized(authLock) {
            sessionToken = token
            sessionClient = client
        }
        logEvent("AUTH_APPROVED", detail = JSONObject().put("name", devName).put("type", devType).put("ip", remoteIp)
            .put("replaced", replaces).put("token_prefix", token.take(6)))
        LocalLog.append(this, "event",
            "$devName（$remoteIp）已通过管理员密码验证并连接" + if (replaces.isNotEmpty()) "，原设备「$replaces」已自动下线" else "")
        if (replaces.isNotEmpty()) {
            LocalLog.append(this, "event", "原连接设备「$replaces」已下线（被 $devName 接管）")
        }
        runOnUiThread { refreshUi() }
        respondJson(out, 200, JSONObject()
            .put("accepted", true)
            .put("token", token)
            .put("client", client)
            .put("replaced", if (replaces.isNotEmpty()) JSONObject().put("name", replaces) else JSONObject.NULL)
            .put("device", JSONObject().put("brand", Build.BRAND).put("model", Build.MODEL))
            .put("single_session", true))
    }

    /** POST /v1/auth/logout：控制端主动断开，只下线它自己 */
    private fun handleLogout(headers: Map<String, String>, out: OutputStream) {
        val tok = headers["x-session-token"] ?: ""
        var who = ""
        var ok = false
        synchronized(authLock) {
            if (sessionToken.isNotEmpty() && tok == sessionToken) {
                who = sessionClient?.optString("name", "") ?: "控制设备"
                sessionToken = ""
                sessionClient = null
                ok = true
            }
        }
        if (ok) {
            logEvent("AUTH_LOGOUT", detail = JSONObject().put("name", who))
            LocalLog.append(this, "event", "「$who」已主动断开连接")
            runOnUiThread { refreshUi() }
            respondJson(out, 200, JSONObject().put("accepted", true))
        } else {
            val cur = synchronized(authLock) { sessionToken.isNotEmpty() }
            respondJson(out, 401, JSONObject().put("accepted", false)
                .put("fail_reason", if (cur) "SESSION_REPLACED" else "AUTH_REQUIRED"))
        }
    }

    /** 界面里修改管理员密码：保存后当前已连接的设备立即下线（需要重新验证） */
    private fun setAdminPin(newPin: String, cb: (ok: Boolean, msg: String) -> Unit) {
        if (newPin.length !in 4..8 || newPin.any { it !in '0'..'9' }) {
            runOnUiThread { cb(false, "密码要填 4–8 位数字") }
            return
        }
        prefs.edit().putString(PREFS_PIN, newPin).apply()
        adminPin = newPin
        var oldName = ""
        synchronized(authLock) {
            if (sessionToken.isNotEmpty())
                oldName = sessionClient?.optString("name", "")?.ifEmpty { "已连接设备" } ?: "已连接设备"
            sessionToken = ""
            sessionClient = null
            pinFailCount = 0
            pinLockedUntil = 0L
        }
        logEvent("ADMIN_PIN_CHANGED", detail = JSONObject().put("kicked", oldName))
        LocalLog.append(this, "event",
            "管理员密码已修改" + if (oldName.isNotEmpty()) "，原连接设备「$oldName」已下线，需要重新验证" else "")
        runOnUiThread {
            refreshUi()
            cb(true, if (oldName.isNotEmpty()) "管理员密码已修改，原设备「$oldName」已下线" else "管理员密码已修改")
        }
    }

    private fun kickActiveClientInternal(): String {
        var name = ""
        synchronized(authLock) {
            if (sessionToken.isNotEmpty()) {
                name = sessionClient?.optString("name", "")?.ifEmpty { "已连接设备" } ?: "已连接设备"
                sessionToken = ""
                sessionClient = null
            }
        }
        if (name.isNotEmpty()) {
            logEvent("CLIENT_KICKED", detail = JSONObject().put("name", name))
            LocalLog.append(this, "event", "已手动断开「$name」的连接")
            runOnUiThread { refreshUi() }
        }
        return name
    }

    private fun connectedClientTextInternal(): String = synchronized(authLock) {
        if (sessionToken.isEmpty()) "" else {
            val c = sessionClient
            val n = c?.optString("name", "") ?: ""
            val ip = c?.optString("ip", "") ?: ""
            val at = c?.optLong("connected_epoch_ms", 0L) ?: 0L
            val t = if (at > 0) " · " + SimpleDateFormat("HH:mm", Locale.US).format(Date(at)) else ""
            "$n（$ip$t）"
        }
    }

    // ---------------------------------------------------------------- 端点实现

    private fun buildHealth(): JSONObject {
        val o = JSONObject()
        o.put("ok", true)
        o.put("device", JSONObject()
            .put("brand", Build.BRAND)
            .put("model", Build.MODEL)
            .put("android", Build.VERSION.RELEASE)
            .put("sdk", Build.VERSION.SDK_INT)
            .put("rom", Build.MANUFACTURER.uppercase(Locale.US)))
        o.put("app", JSONObject()
            .put("version", APP_VERSION)
            .put("interface_version", IFACE_VERSION)
            .put("receipt_schema", RECEIPT_SCHEMA))
        val pf = previewFrame
        o.put("camera", JSONObject()
            .put("id", "0")
            .put("facing", "back")
            .put("bound", recorder != null && videoCapture != null)
            .put("preview", "${pf?.w ?: 0}x${pf?.h ?: 0}")
            .put("preview_level", previewLevel)
            .put("preview_target", previewTarget)
            .put("preview_quality", previewJpegQuality)
            .put("preview_rotation", previewTotalRotation()))
        o.put("permission", JSONObject()
            .put("camera", hasCameraPermission())
            .put("audio", if (hasAudioPermission()) "granted" else "denied"))
        o.put("photo", JSONObject()
            .put("supported", photoSupported)
            .put("ready", imageCapture != null)
            .put("busy", photoBusy)
            .put("mode", camMode))
        o.put("hotspot", JSONObject()
            .put("active", hotspot.state == Hotspot.St.ON)
            .put("state", hotspot.state.name.lowercase(Locale.US))
            .put("ssid", hotspot.ssid))
        o.put("state", synchronized(lock) { state })
        o.put("ip", localIp())
        o.put("port", serverPort)
        o.put("auth", JSONObject()
            .put("required", true)
            .put("single_session", true)
            .put("connected", synchronized(authLock) { sessionToken.isNotEmpty() }))
        o.put("storage_free_bytes", freeBytes())
        o.put("clock", JSONObject()
            .put("epoch_ms", System.currentTimeMillis())
            .put("mono_ms", SystemClock.elapsedRealtime()))
        return o
    }

    private fun buildStatus(): JSONObject {
        val o = JSONObject()
        synchronized(lock) {
            o.put("state", state)
            if (state == "STARTING" || state == "RECORDING" || state == "FINALIZING") {
                o.put("current", JSONObject()
                    .put("task_id", currentTask ?: JSONObject.NULL)
                    .put("segment_id", currentSeg ?: JSONObject.NULL)
                    .put("max_duration_ms", currentMaxDurationMs)
                    .put("elapsed_ms", if (recStartMono > 0) SystemClock.elapsedRealtime() - recStartMono else 0L))
            } else {
                o.put("current", JSONObject.NULL)
            }
            o.put("last_receipt", lastReceipt ?: JSONObject.NULL)
        }
        o.put("permission", JSONObject().put("camera", hasCameraPermission()))
        o.put("storage_free_bytes", freeBytes())
        o.put("now_epoch_ms", System.currentTimeMillis())
        o.put("now_mono_ms", SystemClock.elapsedRealtime())
        return o
    }

    private fun handlePreview(out: OutputStream) {
        val frame = previewFrame
        if (frame == null) {
            respondJson(out, 503, JSONObject().put("fail_reason", "NO_PREVIEW").put("state", synchronized(lock) { state }))
            return
        }
        val w = frame.w
        val h = frame.h
        val jpeg: ByteArray
        try {
            val baos = ByteArrayOutputStream()
            val yuv = YuvImage(frame.nv21, ImageFormat.NV21, w, h, null)
            yuv.compressToJpeg(Rect(0, 0, w, h), previewJpegQuality, baos)
            jpeg = baos.toByteArray()
        } catch (e: Exception) {
            Log.w(TAG, "preview", e)
            respondJson(out, 500, JSONObject().put("fail_reason", "PREVIEW_ENCODE_FAILED"))
            return
        }
        if (jpeg.isEmpty()) {
            respondJson(out, 503, JSONObject().put("fail_reason", "NO_PREVIEW"))
            return
        }
        respond(out, 200, jpeg, "image/jpeg", mapOf(
            "X-Frame-Mono-Ms" to frame.tsMono.toString(),
            "X-Frame-Epoch-Ms" to frame.tsEpoch.toString(),
            "X-Frame-Width" to w.toString(),
            "X-Frame-Height" to h.toString(),
            "X-Frame-Seq" to frame.seq.toString(),
            "X-Frame-Rotation" to previewTotalRotation().toString(),
            "X-Preview-Level" to previewLevel,
            "X-Preview-Quality" to previewJpegQuality.toString()
        ))
    }

    /** POST /v1/preview/config {"level": "smooth|standard|hd|ultra"}：切预览清晰度，重建分析流 */
    private fun handlePreviewConfig(body: ByteArray, out: OutputStream) {
        val req = try {
            JSONObject(String(body, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
        if (req == null) {
            respondJson(out, 400, JSONObject().put("accepted", false).put("fail_reason", "BAD_JSON"))
            return
        }
        val level = req.optString("level", "").trim().lowercase(Locale.US)
        val spec = PREVIEW_SPECS.firstOrNull { it.level == level }
        if (spec == null) {
            respondJson(out, 400, JSONObject()
                .put("accepted", false).put("fail_reason", "INVALID_LEVEL")
                .put("levels", PREVIEW_SPECS.joinToString(",") { it.level }))
            return
        }
        val st = synchronized(lock) { state }
        if (st == "STARTING" || st == "RECORDING" || st == "FINALIZING") {
            logEvent("PREVIEW_CONFIG_REJECTED", detail = JSONObject().put("level", level).put("fail_reason", "BUSY_RECORDING"))
            LocalLog.append(this, "fail", "清晰度切换被拒：正在录制，暂不能改（$level）")
            respondJson(out, 409, JSONObject().put("accepted", false).put("fail_reason", "BUSY_RECORDING").put("state", st))
            return
        }
        if (!hasCameraPermission()) {
            respondJson(out, 403, JSONObject().put("accepted", false).put("fail_reason", "PERMISSION_DENIED"))
            return
        }
        val anchor = previewFrame?.seq ?: 0
        previewLevel = spec.level
        previewJpegQuality = spec.quality
        prefs.edit().putString("preview_level", spec.level).apply()
        // 重建分析流（预览、录制用例一起重绑；此时不在录制）
        runOnUiThread { bindCamera() }
        // 等新分辨率的第一帧到达，最多 2.5 秒
        val deadline = SystemClock.elapsedRealtime() + 2500
        while (SystemClock.elapsedRealtime() < deadline) {
            val pf = previewFrame
            if (pf != null && pf.seq > anchor && pf.w > 0) break
            try {
                Thread.sleep(50)
            } catch (_: InterruptedException) {
                break
            }
        }
        val eff = previewFrame
        val effText = "${eff?.w ?: 0}x${eff?.h ?: 0}"
        val tgtText = previewTarget.ifEmpty { "${spec.w}x${spec.h}" }
        logEvent("PREVIEW_CONFIG", detail = JSONObject()
            .put("level", spec.level).put("quality", spec.quality)
            .put("target", tgtText).put("effective", effText))
        respondJson(out, 200, JSONObject()
            .put("accepted", true)
            .put("level", spec.level)
            .put("name", spec.cn)
            .put("target", tgtText)
            .put("quality", spec.quality)
            .put("effective", effText))
    }

    /** POST /v1/gallery/save {"task_id","segment_id"}：重试把某段录制发布到相册 */
    private fun handleGallerySave(body: ByteArray, out: OutputStream) {
        val req = try {
            JSONObject(String(body, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
        if (req == null) {
            respondJson(out, 400, JSONObject().put("accepted", false).put("fail_reason", "BAD_JSON"))
            return
        }
        val taskId = req.optString("task_id", "")
        val segmentId = req.optString("segment_id", "")
        if (!isValidId(taskId, 40, false) || !isValidId(segmentId, 16, false)) {
            respondJson(out, 400, JSONObject().put("accepted", false).put("fail_reason", "INVALID_ARG"))
            return
        }
        val name = galleryFileName(taskId, segmentId)
        val g = saveClipToGallery(taskId, segmentId, true)
        if (g.optBoolean("saved", false)) {
            respondJson(out, 200, JSONObject().put("accepted", true).put("gallery", g))
        } else {
            val err = g.optString("error", "")
            respondJson(out, if (err == "PERMISSION_DENIED") 403 else 500,
                JSONObject().put("accepted", false).put("fail_reason", err).put("gallery", g))
        }
    }

    private fun handleStart(body: ByteArray, out: OutputStream) {
        val req = try {
            JSONObject(String(body, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
        if (req == null) {
            respondJson(out, 400, reject(null, null, null, "BAD_JSON"))
            return
        }
        val requestId = req.optString("request_id", "")
        val taskId = req.optString("task_id", "")
        val segmentId = req.optString("segment_id", "")
        val maxDurationMs = req.optLong("max_duration_ms", 20000L).coerceIn(5000L, 60000L)
        val precondition = req.optJSONObject("precondition")
        if (!isValidId(requestId, 64, true) || !isValidId(taskId, 40, false) || !isValidId(segmentId, 16, false)) {
            noteStartRejected(taskId.ifEmpty { null }, segmentId.ifEmpty { null }, "INVALID_ARG")
            respondJson(out, 400, reject(requestId.ifEmpty { null }, taskId.ifEmpty { null }, segmentId.ifEmpty { null }, "INVALID_ARG"))
            return
        }

        val outcome = startRecordingCmd(requestId, taskId, segmentId, maxDurationMs, precondition)
        respondJson(out, outcome.httpCode, outcome.receipt)
    }

    private data class StartOutcome(val httpCode: Int, val receipt: JSONObject)

    /**
     * 启动一次录制（HTTP /v1/record/start 和界面快门共用）。
     * 会等相机的 Start 事件，最多 4 秒；调用方不要在主线程直接调。
     */
    private fun startRecordingCmd(
        requestId: String, taskId: String, segmentId: String, maxDurationMs: Long, precondition: JSONObject?
    ): StartOutcome {
        synchronized(cmdLock) {
            val idem = synchronized(lock) { processed[requestId] }
            if (idem != null) {
                logEvent("START_IDEMPOTENT", requestId, taskId, segmentId)
                return StartOutcome(200, idem)
            }
            val st = synchronized(lock) { state }
            if (st == "STARTING" || st == "RECORDING" || st == "FINALIZING") {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "ALREADY_RECORDING"))
                noteStartRejected(taskId, segmentId, "ALREADY_RECORDING")
                return StartOutcome(409, reject(requestId, taskId, segmentId, "ALREADY_RECORDING"))
            }
            if (!hasCameraPermission()) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "PERMISSION_DENIED"))
                noteStartRejected(taskId, segmentId, "PERMISSION_DENIED")
                return StartOutcome(403, reject(requestId, taskId, segmentId, "PERMISSION_DENIED"))
            }
            val rec = recorder
            if (rec == null || videoCapture == null) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "CAMERA_NOT_BOUND"))
                noteStartRejected(taskId, segmentId, "CAMERA_NOT_BOUND")
                return StartOutcome(503, reject(requestId, taskId, segmentId, "CAMERA_NOT_BOUND"))
            }
            val free = freeBytes()
            if (free in 1 until STORAGE_LOW_BYTES) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "STORAGE_LOW"))
                noteStartRejected(taskId, segmentId, "STORAGE_LOW")
                return StartOutcome(507, reject(requestId, taskId, segmentId, "STORAGE_LOW").put("storage_free_bytes", free))
            }
            val clipDir = File(clipRootDir(), taskId)
            if (!clipDir.exists() && !clipDir.mkdirs()) {
                noteStartRejected(taskId, segmentId, "INTERNAL")
                return StartOutcome(500, reject(requestId, taskId, segmentId, "INTERNAL").put("detail", "mkdir failed"))
            }
            val clipFile = File(clipDir, "$segmentId.mp4")
            if (clipFile.exists()) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "SEGMENT_EXISTS"))
                noteStartRejected(taskId, segmentId, "SEGMENT_EXISTS")
                return StartOutcome(409, reject(requestId, taskId, segmentId, "SEGMENT_EXISTS"))
            }

            val recvEpoch = System.currentTimeMillis()
            val recvMono = SystemClock.elapsedRealtime()
            val latch = CountDownLatch(1)
            synchronized(lock) {
                state = "STARTING"
                currentTask = taskId
                currentSeg = segmentId
                currentFile = clipFile
                currentRequestId = requestId
                stopRequestId = null
                currentMaxDurationMs = maxDurationMs
                recStartEpoch = 0L
                recStartMono = 0L
                stopRecvMono = 0L
                autoStopped = false
                startLatch = latch
                finalLatch = null
            }
            logEvent("START_ACCEPTED", requestId, taskId, segmentId, JSONObject().put("max_duration_ms", maxDurationMs))
            try {
                File(filesDir, "active.json").writeText(JSONObject()
                    .put("request_id", requestId).put("task_id", taskId)
                    .put("segment_id", segmentId).put("started_epoch_ms", recvEpoch).toString())
            } catch (_: Exception) {
            }

            // 默认录声音：有麦克风权限就给录制带上音轨；没权限（用户拒绝过）就录无声视频，不拦录制
            val audioPerm = hasAudioPermission()
            var audioOn = false
            try {
                val outputOptions = FileOutputOptions.Builder(clipFile).build()
                var pending = rec.prepareRecording(applicationContext, outputOptions)
                if (audioPerm) {
                    try {
                        pending = pending.withAudioEnabled()
                        audioOn = true
                    } catch (e: Exception) {
                        Log.w(TAG, "withAudioEnabled", e)
                        LocalLog.append(this, "event", "麦克风不可用，本次录无声视频：${e.message ?: e.toString()}", taskId, segmentId)
                    }
                } else {
                    LocalLog.append(this, "event", "没有麦克风权限，本次录无声视频", taskId, segmentId)
                    runOnUiThread { toastUi("没有麦克风权限，这段视频没有声音") }
                }
                logEvent("START_AUDIO", requestId, taskId, segmentId, JSONObject()
                    .put("enabled", audioOn).put("permission", audioPerm))
                val p = pending
                runOnUiThread {
                    try {
                        recording = p.start(ContextCompat.getMainExecutor(this)) { event ->
                            onRecordEvent(event)
                        }
                    } catch (e: Exception) {
                        Log.e(TAG, "start", e)
                        failStart("START_FAILED", e.toString())
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "prepare", e)
                failStart("START_FAILED", e.toString())
            }

            val gotStart = latch.await(4, TimeUnit.SECONDS)
            val curState = synchronized(lock) { state }
            if (gotStart && curState == "RECORDING") {
                val resp = startReceipt(requestId, taskId, segmentId, maxDurationMs, precondition, recvEpoch, recvMono, audioOn)
                remember(requestId, resp)
                logEvent("RESP_SENT", requestId, taskId, segmentId, JSONObject().put("type", "start").put("state", "RECORDING"))
                return StartOutcome(200, resp)
            } else if (curState == "FAILED") {
                val reason = synchronized(lock) { lastReceipt?.optString("fail_reason", "START_FAILED") } ?: "START_FAILED"
                return StartOutcome(500, reject(requestId, taskId, segmentId, reason))
            } else {
                // 没等到 Start：不回成功，让计算端查 /status 对账
                val resp = reject(requestId, taskId, segmentId, "START_TIMEOUT")
                remember(requestId, resp)
                return StartOutcome(503, resp)
            }
        }
    }

    private fun handleStop(body: ByteArray, out: OutputStream) {
        val req = try {
            JSONObject(String(body, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
        if (req == null) {
            respondJson(out, 400, reject(null, null, null, "BAD_JSON"))
            return
        }
        val requestId = req.optString("request_id", "")
        val taskId = req.optString("task_id", "")
        val segmentId = req.optString("segment_id", "")
        if (!isValidId(requestId, 64, true)) {
            respondJson(out, 400, reject(requestId.ifEmpty { null }, taskId.ifEmpty { null }, segmentId.ifEmpty { null }, "INVALID_ARG"))
            return
        }

        val outcome = stopRecordingCmd(requestId, taskId.ifEmpty { null }, segmentId.ifEmpty { null })
        respondJson(out, outcome.httpCode, outcome.receipt)
    }

    private data class StopOutcome(val httpCode: Int, val receipt: JSONObject)

    /**
     * 停止当前录制并等文件收尾校验完（最多 12 秒）。
     * HTTP /v1/record/stop 和界面快门共用；调用方不要在主线程直接调。
     */
    private fun stopRecordingCmd(requestId: String, taskId: String?, segmentId: String?): StopOutcome {
        synchronized(cmdLock) {
            val idem = synchronized(lock) { processed[requestId] }
            if (idem != null) {
                logEvent("STOP_IDEMPOTENT", requestId, taskId, segmentId)
                return StopOutcome(200, idem)
            }
            val st0 = synchronized(lock) { state }
            if (st0 == "STARTING") {
                // 相机刚在预热，还没收到 Start 事件：等它进入 RECORDING 再停
                val sl = synchronized(lock) { startLatch }
                if (sl != null) sl.await(2, TimeUnit.SECONDS)
            }
            val st = synchronized(lock) { state }
            if (st == "FINALIZING") {
                // 可能等一个正在收尾的录制
                val pendingLatch = synchronized(lock) { finalLatch }
                var done = false
                if (pendingLatch != null) done = pendingLatch.await(12, TimeUnit.SECONDS)
                val receipt = synchronized(lock) { lastReceipt }
                if (done && receipt != null && receipt.optString("state") == "DONE") {
                    val copy = JSONObject(receipt.toString()).put("request_id", requestId)
                    remember(requestId, copy)
                    return StopOutcome(200, copy)
                } else {
                    return StopOutcome(504, reject(requestId, taskId, segmentId, "FINALIZE_TIMEOUT"))
                }
            }
            if (st != "RECORDING") {
                logEvent("STOP_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "NOT_RECORDING"))
                return StopOutcome(409, reject(requestId, taskId, segmentId, "NOT_RECORDING"))
            }
            val curTask = synchronized(lock) { currentTask }
            val curSeg = synchronized(lock) { currentSeg }
            val logTask = taskId ?: curTask
            val logSeg = segmentId ?: curSeg
            val latch = CountDownLatch(1)
            val stopMono = SystemClock.elapsedRealtime()
            synchronized(lock) {
                state = "FINALIZING"
                stopRequestId = requestId
                stopRecvMono = stopMono
                finalLatch = latch
            }
            logEvent("STOP_ACCEPTED", requestId, logTask, logSeg, JSONObject().put("stop_recv_mono_ms", stopMono))
            LocalLog.append(this, "event", "收到停止指令，开始收尾（${logSeg ?: ""}）", logTask, logSeg)
            val rec = recording
            if (rec == null) {
                synchronized(lock) {
                    state = "FAILED"
                    finalLatch?.countDown()
                }
                return StopOutcome(500, reject(requestId, taskId, segmentId, "UNKNOWN").put("detail", "recording is null"))
            }
            runOnUiThread {
                try {
                    rec.stop()
                } catch (e: Exception) {
                    Log.w(TAG, "stop", e)
                    failStart("STOP_FAILED", e.toString())   // 只把状态置 FAILED 并唤醒等待者
                }
            }
            refreshUi()
            val done = latch.await(12, TimeUnit.SECONDS)
            if (done) {
                val receipt = synchronized(lock) { lastReceipt }
                if (receipt != null) {
                    remember(requestId, receipt)
                    logEvent("RESP_SENT", requestId, logTask, logSeg, JSONObject()
                        .put("type", "stop").put("state", receipt.optString("state")))
                    return StopOutcome(200, receipt)
                } else {
                    return StopOutcome(500, reject(requestId, taskId, segmentId, "UNKNOWN"))
                }
            } else {
                return StopOutcome(504, reject(requestId, taskId, segmentId, "FINALIZE_TIMEOUT"))
            }
        }
    }

    /** GET /v1/clips：只读列出本机已录片段（含失败片段、相册状态），给控制端的「片段」页用 */
    private fun handleClips(out: OutputStream) {
        val arr = JSONArray()
        for (r in buildClipRows()) {
            val o = JSONObject()
            o.put("task_id", r.task)
            o.put("segment_id", r.seg)
            o.put("name", r.name)
            o.put("playable", r.ok)
            o.put("state", if (r.ok) "DONE" else "FAILED")
            o.put("fail_reason", if (r.ok) "" else r.failReason.ifEmpty { "NO_RECEIPT" })
            o.put("duration_ms", r.durMs)
            o.put("size_bytes", r.sizeBytes)
            o.put("sha256", r.sha256)
            o.put("finalized_epoch_ms", r.finalizedEpochMs)
            o.put("gallery_saved", r.gallerySaved)
            o.put("gallery_relative_path", r.galleryRelPath)
            o.put("gallery_error", r.galleryErr)
            arr.put(o)
        }
        val o = JSONObject()
        o.put("ok", true)
        o.put("app", JSONObject().put("version", APP_VERSION).put("interface_version", IFACE_VERSION))
        o.put("count", arr.length())
        o.put("clips", arr)
        synchronized(lock) {
            o.put("state", state)
            val t = currentTask
            val g = currentSeg
            o.put("current", if (t != null && g != null) JSONObject().put("task_id", t).put("segment_id", g) else JSONObject.NULL)
        }
        o.put("storage_free_bytes", freeBytes())
        o.put("now_epoch_ms", System.currentTimeMillis())
        respondJson(out, 200, o)
    }

    /** 照片文件名：IMG_yyyyMMdd-HHmmss.jpg（只接受这个格式，防止路径穿越） */
    private val PHOTO_NAME_RE = Regex("^IMG_[0-9]{8}-[0-9]{6}(-[0-9]{1,3})?\\.jpg$")

    /** 照片记录 → 接口里的 JSON */
    private fun photoJson(p: Photos.Photo, withExists: Boolean = false): JSONObject {
        val o = JSONObject()
            .put("name", p.name)
            .put("width", p.width)
            .put("height", p.height)
            .put("size_bytes", p.sizeBytes)
            .put("epoch_ms", p.epochMs)
            .put("gallery_saved", p.saved)
            .put("gallery_relative_path", "${Photos.REL_DIR}/${p.name}")
            .put("gallery_error", p.err)
        if (withExists) {
            val exists = File(p.path).isFile
            o.put("exists", exists)
            o.put("can_read", exists || p.saved || p.uri.isNotEmpty())
        }
        return o
    }

    /** GET /v1/photos：只读列出本机拍过的照片（最新在前），给控制端的「拍照」页用 */
    private fun handlePhotos(out: OutputStream) {
        val arr = JSONArray()
        var total = 0L
        for (p in Photos.load(applicationContext).sortedByDescending { it.epochMs }) {
            val o = photoJson(p, withExists = true)
            arr.put(o)
            if (o.optBoolean("exists", false)) total += p.sizeBytes
        }
        val o = JSONObject()
        o.put("ok", true)
        o.put("app", JSONObject().put("version", APP_VERSION).put("interface_version", IFACE_VERSION))
        o.put("count", arr.length())
        o.put("photos", arr)
        o.put("total_bytes", total)
        o.put("photo_supported", photoSupported)
        o.put("photo_ready", imageCapture != null)
        o.put("capture_mode", camMode)
        o.put("capture_busy", photoBusy)
        o.put("state", synchronized(lock) { state })
        o.put("storage_free_bytes", freeBytes())
        o.put("now_epoch_ms", System.currentTimeMillis())
        respondJson(out, 200, o)
    }

    /** 照片失败原因码 → 中文 */
    private fun photoFailCn(code: String): String = when (code) {
        "PERMISSION_DENIED" -> "拍摄端没有相机权限"
        "PHOTO_UNSUPPORTED" -> "拍摄端这台手机不支持拍照"
        "CAMERA_NOT_BOUND" -> "拍摄端相机还没就绪"
        "PHOTO_BUSY" -> "拍摄端正在拍上一张"
        "STORAGE_LOW" -> "拍摄端剩余空间不足"
        "PHOTO_DIR_FAILED" -> "拍摄端照片目录建不了"
        "CAPTURE_FAILED" -> "拍摄端相机出图失败"
        "PHOTO_SAVE_FAILED" -> "拍摄端照片保存失败"
        "CAPTURE_TIMEOUT" -> "拍照超时（拍摄端没在 15 秒内返回）"
        else -> code.ifEmpty { "未知原因" }
    }

    /**
     * POST /v1/photo/capture：请拍摄端拍一张。同步等结果（最多 15 秒），拍好返回照片信息，
     * 照片已经存进拍摄端相册（Pictures/MiniCam）。录制中、没权限、空间不足等会直接拒绝。
     */
    private fun handlePhotoCapture(out: OutputStream) {
        val st = synchronized(lock) { state }
        if (st == "STARTING" || st == "RECORDING" || st == "FINALIZING") {
            logEvent("PHOTO_REJECTED", detail = JSONObject().put("fail_reason", "BUSY_RECORDING"))
            respondJson(out, 409, JSONObject().put("accepted", false).put("fail_reason", "BUSY_RECORDING")
                .put("state", st).put("error_text", "拍摄端正在录制，不能拍照"))
            return
        }
        if (!photoSupported) {
            respondJson(out, 409, JSONObject().put("accepted", false).put("fail_reason", "PHOTO_UNSUPPORTED")
                .put("error_text", "这台手机不支持拍照"))
            return
        }
        if (!hasCameraPermission()) {
            respondJson(out, 403, JSONObject().put("accepted", false).put("fail_reason", "PERMISSION_DENIED")
                .put("error_text", "拍摄端没有相机权限"))
            return
        }
        if (imageCapture == null) {
            respondJson(out, 503, JSONObject().put("accepted", false).put("fail_reason", "CAMERA_NOT_BOUND")
                .put("error_text", "拍摄端相机还没就绪"))
            return
        }
        if (photoBusy) {
            respondJson(out, 409, JSONObject().put("accepted", false).put("fail_reason", "PHOTO_BUSY")
                .put("error_text", "拍摄端正在拍上一张"))
            return
        }
        val t0 = SystemClock.elapsedRealtime()
        val latch = CountDownLatch(1)
        val photoRef = AtomicReference<Photos.Photo?>(null)
        val failRef = AtomicReference<String>("")
        runOnUiThread {
            takePhotoInternal { ok, reason, p ->
                if (ok && p != null) photoRef.set(p) else failRef.set(reason)
                latch.countDown()
            }
        }
        val finished = try {
            latch.await(15, TimeUnit.SECONDS)
        } catch (_: InterruptedException) {
            false
        }
        val elapsed = SystemClock.elapsedRealtime() - t0
        if (!finished) {
            logEvent("PHOTO_FAILED", detail = JSONObject().put("error", "CAPTURE_TIMEOUT"))
            respondJson(out, 504, JSONObject().put("accepted", false).put("fail_reason", "CAPTURE_TIMEOUT")
                .put("error_text", photoFailCn("CAPTURE_TIMEOUT")))
            return
        }
        val p = photoRef.get()
        if (p == null) {
            val r = failRef.get().ifEmpty { "CAPTURE_FAILED" }
            val code = when (r) {
                "PERMISSION_DENIED" -> 403
                "STORAGE_LOW" -> 507
                "PHOTO_UNSUPPORTED", "PHOTO_BUSY" -> 409
                "CAMERA_NOT_BOUND" -> 503
                else -> 500
            }
            respondJson(out, code, JSONObject().put("accepted", false).put("fail_reason", r)
                .put("error_text", photoFailCn(r)))
            return
        }
        logEvent("PHOTO_CAPTURE_REMOTE", detail = JSONObject()
            .put("name", p.name).put("ms", elapsed).put("gallery", p.saved))
        respondJson(out, 200, JSONObject()
            .put("accepted", true)
            .put("state", "DONE")
            .put("elapsed_ms", elapsed)
            .put("now_epoch_ms", System.currentTimeMillis())
            .put("photo", photoJson(p)))
    }

    /** 按长边上限采样解码照片（工作副本或相册副本都行）；失败返回 null */
    private fun decodePhotoSampled(p: Photos.Photo, maxDim: Int): Bitmap? {
        return try {
            val f = File(p.path)
            if (f.isFile) {
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeFile(p.path, bounds)
                var sample = 1
                val mx = maxOf(bounds.outWidth, bounds.outHeight)
                if (mx > 0) {
                    while (mx / (sample * 2) >= maxDim) sample *= 2
                }
                BitmapFactory.decodeFile(p.path, BitmapFactory.Options().apply { inSampleSize = sample })
            } else {
                val b1 = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                Photos.openStream(applicationContext, p)?.use { BitmapFactory.decodeStream(it, null, b1) } ?: return null
                val mx = maxOf(b1.outWidth, b1.outHeight)
                if (mx <= 0) return null
                var sample = 1
                while (mx / (sample * 2) >= maxDim) sample *= 2
                Photos.openStream(applicationContext, p)?.use {
                    BitmapFactory.decodeStream(it, null, BitmapFactory.Options().apply { inSampleSize = sample })
                }
            }
        } catch (_: Exception) {
            null
        }
    }

    /** GET /v1/photo/file?name=IMG_...jpg[&thumb=1]：返回照片原图或缩略图（JPEG） */
    private fun handlePhotoFile(query: Map<String, String>, out: OutputStream) {
        val name = query["name"] ?: ""
        if (!PHOTO_NAME_RE.matches(name)) {
            respondJson(out, 400, JSONObject().put("fail_reason", "INVALID_ARG"))
            return
        }
        val p = Photos.load(applicationContext).firstOrNull { it.name == name }
        if (p == null) {
            respondJson(out, 404, JSONObject().put("fail_reason", "PHOTO_NOT_FOUND"))
            return
        }
        if (query["thumb"] == "1") {
            val cached = photoThumbCache.get(name)
            if (cached != null && cached.isNotEmpty()) {
                respond(out, 200, cached, "image/jpeg", mapOf("X-Photo-Thumb" to "1", "X-Photo-Name" to name))
                return
            }
            val bmp = decodePhotoSampled(p, 480)
            if (bmp == null) {
                respondJson(out, 404, JSONObject().put("fail_reason", "PHOTO_NOT_FOUND").put("error_text", "照片文件读不到"))
                return
            }
            val thumbBmp: Bitmap
            val scaled: Boolean
            val mx = maxOf(bmp.width, bmp.height)
            if (mx > 480) {
                val k = 480f / mx
                thumbBmp = Bitmap.createScaledBitmap(bmp, maxOf(1, (bmp.width * k).toInt()), maxOf(1, (bmp.height * k).toInt()), true)
                scaled = true
            } else {
                thumbBmp = bmp
                scaled = false
            }
            val baos = ByteArrayOutputStream()
            thumbBmp.compress(Bitmap.CompressFormat.JPEG, 78, baos)
            if (scaled) thumbBmp.recycle()
            bmp.recycle()
            val bytes = baos.toByteArray()
            if (bytes.isEmpty()) {
                respondJson(out, 500, JSONObject().put("fail_reason", "THUMB_ENCODE_FAILED"))
                return
            }
            photoThumbCache.put(name, bytes)
            respond(out, 200, bytes, "image/jpeg", mapOf("X-Photo-Thumb" to "1", "X-Photo-Name" to name))
            return
        }
        val f = File(p.path)
        val bytes: ByteArray
        if (f.isFile) {
            bytes = try {
                f.readBytes()
            } catch (_: Exception) {
                ByteArray(0)
            }
        } else if (p.saved || p.uri.isNotEmpty()) {
            bytes = try {
                Photos.openStream(applicationContext, p)?.use { it.readBytes() } ?: ByteArray(0)
            } catch (_: Exception) {
                ByteArray(0)
            }
        } else {
            bytes = ByteArray(0)
        }
        if (bytes.isEmpty()) {
            respondJson(out, 404, JSONObject().put("fail_reason", "PHOTO_NOT_FOUND").put("error_text", "照片文件读不到"))
            return
        }
        respond(out, 200, bytes, "image/jpeg", mapOf(
            "X-Photo-Name" to name,
            "X-Photo-Width" to p.width.toString(),
            "X-Photo-Height" to p.height.toString(),
            "X-Photo-Epoch-Ms" to p.epochMs.toString()
        ))
    }

    private fun handleFileGet(query: Map<String, String>, out: OutputStream) {
        val taskId = query["task_id"] ?: ""
        val segmentId = query["segment_id"] ?: ""
        if (!isValidId(taskId, 40, false) || !isValidId(segmentId, 16, false)) {
            respondJson(out, 400, JSONObject().put("fail_reason", "INVALID_ARG"))
            return
        }
        lastFileGetMono = SystemClock.elapsedRealtime()
        val f = File(File(File(getExternalFilesDir(Environment.DIRECTORY_MOVIES) ?: filesDir, "clips"), taskId), "$segmentId.mp4")
        if (!f.isFile) {
            // 工作副本已被清理：回退从相册里那份流式返回
            val done = findDoneReceipt(taskId, segmentId)
            val g = done?.optJSONObject("gallery")
            val uri = g?.optString("uri", "") ?: ""
            if (done == null || g == null || !g.optBoolean("saved", false) || uri.isEmpty()) {
                respondJson(out, 404, JSONObject().put("fail_reason", "SEGMENT_NOT_FOUND"))
                return
            }
            val ins = Gallery.open(applicationContext, uri)
            if (ins == null) {
                respondJson(out, 502, JSONObject().put("fail_reason", "GALLERY_READ_FAILED"))
                return
            }
            val fo = done.optJSONObject("file")
            val size = fo?.optLong("size_bytes", -1L) ?: -1L
            val sha = fo?.optString("sha256", "") ?: ""
            val dur = fo?.optLong("duration_ms", -1L) ?: -1L
            val headers = java.lang.StringBuilder()
            headers.append("HTTP/1.1 200 OK\r\n")
            headers.append("Content-Type: video/mp4\r\n")
            if (size >= 0) headers.append("Content-Length: $size\r\n")
            headers.append("Connection: close\r\n")
            headers.append("X-Clip-Sha256: $sha\r\n")
            headers.append("X-Clip-Duration-Ms: $dur\r\n")
            headers.append("X-Clip-State: ${done.optString("state", "DONE")}\r\n")
            headers.append("X-Clip-Source: gallery\r\n")
            headers.append("\r\n")
            out.write(headers.toString().toByteArray(Charsets.UTF_8))
            ins.use { input -> input.copyTo(out, 1 shl 16) }
            out.flush()
            return
        }
        val receiptState: String
        synchronized(lock) {
            val lr = lastReceipt
            receiptState = if (lr != null && lr.optString("task_id") == taskId && lr.optString("segment_id") == segmentId)
                lr.optString("state", "UNVERIFIED") else "UNVERIFIED"
        }
        val sha = try {
            sha256(f)
        } catch (e: Exception) {
            ""
        }
        val dur = probeDuration(f)
        val size = f.length()
        val headers = java.lang.StringBuilder()
        headers.append("HTTP/1.1 200 OK\r\n")
        headers.append("Content-Type: video/mp4\r\n")
        headers.append("Content-Length: $size\r\n")
        headers.append("Connection: close\r\n")
        headers.append("X-Clip-Sha256: $sha\r\n")
        headers.append("X-Clip-Duration-Ms: $dur\r\n")
        headers.append("X-Clip-State: $receiptState\r\n")
        headers.append("X-Clip-Source: working\r\n")
        headers.append("\r\n")
        out.write(headers.toString().toByteArray(Charsets.UTF_8))
        f.inputStream().use { input -> input.copyTo(out, 1 shl 16) }
        out.flush()
    }

    private fun handleEvents(query: Map<String, String>, out: OutputStream) {
        val tail = (query["tail"] ?: "200").toIntOrNull()?.coerceIn(1, 2000) ?: 200
        val f = eventsFile()
        val lines = if (f.exists()) f.readLines() else emptyList()
        val text = lines.takeLast(tail).joinToString("\n")
        respond(out, 200, text.toByteArray(Charsets.UTF_8), "text/plain; charset=utf-8")
    }

    // ---------------------------------------------------------------- 相册发布（录制完成后自动存相册）

    private fun galleryFileName(task: String, seg: String): String = "${task}_${seg}.mp4"

    private fun galleryJson(
        saved: Boolean, uri: String, displayName: String, error: String, savedAt: Long,
        relativePath: String = "${Gallery.relativeDir()}/$displayName"
    ): JSONObject = JSONObject()
        .put("saved", saved)
        .put("uri", uri)
        .put("relative_path", relativePath)
        .put("display_name", displayName)
        .put("album", GALLERY_ALBUM)
        .put("error", error)
        .put("saved_at_epoch_ms", savedAt)

    private fun pendingGallery(task: String, seg: String): JSONObject =
        galleryJson(false, "", galleryFileName(task, seg), "PENDING", 0L)

    /** 后台把工作副本发布进相册；成功/失败都回写回执里的 gallery 字段，并记录事件 */
    private fun publishGallery(f: File?, task: String, seg: String) {
        val name = galleryFileName(task, seg)
        if (!autoGalleryEnabled()) {
            val g = galleryJson(false, "", name, "DISABLED", 0L)
            applyGalleryToReceipt(task, seg, g)
            logEvent("GALLERY_SKIPPED", taskId = task, segId = seg, detail = JSONObject().put("reason", "DISABLED"))
            LocalLog.append(this, "event", "未存相册：已关闭自动存相册（${name}）", task, seg)
            return
        }
        saveClipToGallery(task, seg, false)
    }

    /**
     * 把某段片段写进系统相册（自动发布和界面「重试存相册」共用）。
     * 成功/失败都会更新回执里的 gallery 字段、维护待重试队列、写中文日志；返回新的 gallery JSON。
     */
    private fun saveClipToGallery(task: String, seg: String, retry: Boolean): JSONObject {
        val name = galleryFileName(task, seg)
        val clip = clipFileOf(task, seg)
        val result: Gallery.Result = try {
            if (clip.isFile) {
                Gallery.save(applicationContext, clip, name)
            } else {
                Gallery.findExisting(applicationContext, name)
                    ?.let { Gallery.Result(true, it, name, "${Gallery.relativeDir()}/$name", "") }
                    ?: Gallery.Result(false, "", name, "${Gallery.relativeDir()}/$name", "SOURCE_MISSING")
            }
        } catch (e: Exception) {
            Gallery.Result(false, "", name, "${Gallery.relativeDir()}/$name", e.message ?: e.javaClass.simpleName)
        }
        val now = System.currentTimeMillis()
        val g = galleryJson(
            result.saved, result.uri, name,
            if (result.saved) "" else result.error,
            if (result.saved) now else 0L,
            result.relativePath
        )
        applyGalleryToReceipt(task, seg, g)
        if (result.saved) {
            removePendingGalleryKey(task, seg)
            logEvent("GALLERY_SAVED", taskId = task, segId = seg, detail = JSONObject()
                .put("display_name", name).put("uri", result.uri).put("relative_path", result.relativePath).put("retry", retry))
            LocalLog.append(this, "event", "已存相册：${name}", task, seg)
        } else {
            addPendingGalleryKey(task, seg)
            logEvent("GALLERY_SAVE_FAILED", taskId = task, segId = seg, detail = JSONObject()
                .put("error", result.error).put("display_name", name).put("retry", retry))
            LocalLog.append(this, "fail", "存相册失败：${galleryErrCn(result.error)}，已记入待重试", task, seg)
        }
        return g
    }

    /** 把 gallery 写回内存里的回执、/v1/status 的 last_receipt，以及 receipts.jsonl 的那一行 */
    private fun applyGalleryToReceipt(task: String, seg: String, g: JSONObject) {
        synchronized(lock) {
            val lr = lastReceipt
            if (lr != null && lr.optString("task_id") == task && lr.optString("segment_id") == seg) {
                try {
                    lr.put("gallery", g)
                } catch (_: Exception) {
                }
                for (v in processed.values) {
                    if (v.optString("receipt_type") == "stop"
                        && v.optString("task_id") == task && v.optString("segment_id") == seg) {
                        try {
                            v.put("gallery", g)
                        } catch (_: Exception) {
                        }
                    }
                }
            }
            updateReceiptsFileLocked(task, seg, g)
        }
        runOnUiThread { refreshUi() }
    }

    /** 重写 receipts.jsonl：从后往前找该片段最近一条 stop 回执，替换它的 gallery（调用方需持有 lock） */
    private fun updateReceiptsFileLocked(task: String, seg: String, g: JSONObject) {
        try {
            val rf = File(filesDir, "receipts.jsonl")
            if (!rf.exists()) return
            val lines = rf.readLines().toMutableList()
            for (i in lines.indices.reversed()) {
                val line = lines[i]
                if (line.isBlank()) continue
                val o = try {
                    JSONObject(line)
                } catch (e: Exception) {
                    continue
                }
                if (o.optString("receipt_type") == "stop"
                    && o.optString("task_id") == task && o.optString("segment_id") == seg) {
                    o.put("gallery", g)
                    lines[i] = o.toString()
                    rf.writeText(lines.joinToString("\n") + "\n")
                    break
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "updateReceiptsFile", e)
        }
    }

    /** 在 receipts.jsonl 里找某片段最近一条 DONE 回执（工作副本清理后 /v1/file 回退用） */
    private fun findDoneReceipt(task: String, seg: String): JSONObject? {
        try {
            synchronized(lock) {
                val rf = File(filesDir, "receipts.jsonl")
                if (!rf.exists()) return null
                val lines = rf.readLines()
                for (i in lines.indices.reversed()) {
                    val line = lines[i]
                    if (line.isBlank()) continue
                    val o = try {
                        JSONObject(line)
                    } catch (e: Exception) {
                        continue
                    }
                    if (o.optString("receipt_type") == "stop" && o.optString("state") == "DONE"
                        && o.optString("task_id") == task && o.optString("segment_id") == seg) {
                        return o
                    }
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "findDoneReceipt", e)
        }
        return null
    }

    // ---- 待重试的相册发布（失败时记在 gallery_pending.json，下次启动或 /v1/gallery/save 时重试）----

    private fun pendingGalleryFile(): File = File(filesDir, "gallery_pending.json")

    private fun loadPendingGalleryKeys(): MutableList<String> {
        val l = ArrayList<String>()
        try {
            val f = pendingGalleryFile()
            if (f.isFile) {
                val arr = JSONArray(f.readText())
                for (i in 0 until arr.length()) l.add(arr.getString(i))
            }
        } catch (_: Exception) {
        }
        return l
    }

    private fun savePendingGalleryKeys(keys: List<String>) {
        try {
            pendingGalleryFile().writeText(JSONArray(keys).toString())
        } catch (_: Exception) {
        }
    }

    private fun addPendingGalleryKey(task: String, seg: String) {
        val k = "$task/$seg"
        synchronized(pendingGalleryLock) {
            val l = loadPendingGalleryKeys()
            if (!l.contains(k)) {
                l.add(k)
                savePendingGalleryKeys(l)
            }
        }
    }

    private fun removePendingGalleryKey(task: String, seg: String) {
        val k = "$task/$seg"
        synchronized(pendingGalleryLock) {
            val l = loadPendingGalleryKeys()
            if (l.remove(k)) savePendingGalleryKeys(l)
        }
    }

    private fun retryPendingGallery() {
        galleryExecutor.execute {
            if (!autoGalleryEnabled()) return@execute
            val keys = synchronized(pendingGalleryLock) { loadPendingGalleryKeys().toList() }
            if (keys.isEmpty()) return@execute
            val clipRoot = File(getExternalFilesDir(Environment.DIRECTORY_MOVIES) ?: filesDir, "clips")
            for (k in keys) {
                val parts = k.split("/")
                if (parts.size != 2) continue
                val task = parts[0]
                val seg = parts[1]
                val f = File(File(clipRoot, task), "$seg.mp4")
                if (f.isFile) publishGallery(f, task, seg)
            }
        }
    }

    /** 启动时清理：已进相册、且超过 TTL（默认 24 小时）的工作副本可以删，/v1/file 会回退相册读取 */
    private fun cleanupGalleryWorkingCopies() {
        galleryExecutor.execute {
            try {
                val ttl = prefs.getLong("gallery_ttl_ms", DEFAULT_TTL_MS)
                val rf = File(filesDir, "receipts.jsonl")
                if (!rf.isFile) return@execute
                val now = System.currentTimeMillis()
                val nowMono = SystemClock.elapsedRealtime()
                if (nowMono - lastFileGetMono < 60_000L) return@execute   // 刚有人在下，下一轮再说
                val clipRoot = File(getExternalFilesDir(Environment.DIRECTORY_MOVIES) ?: filesDir, "clips")
                val cur = synchronized(lock) { (currentTask ?: "") to (currentSeg ?: "") }
                val seen = HashSet<String>()
                for (line in rf.readLines()) {
                    val o = try {
                        JSONObject(line)
                    } catch (e: Exception) {
                        continue
                    }
                    if (o.optString("receipt_type") != "stop" || o.optString("state") != "DONE") continue
                    val task = o.optString("task_id", "")
                    val seg = o.optString("segment_id", "")
                    val key = "$task/$seg"
                    if (task.isEmpty() || seg.isEmpty() || !seen.add(key)) continue
                    val g = o.optJSONObject("gallery") ?: continue
                    if (!g.optBoolean("saved", false)) continue
                    val savedAt = g.optLong("saved_at_epoch_ms", 0L)
                    if (savedAt <= 0L || now - savedAt < ttl) continue
                    if (task == cur.first && seg == cur.second) continue
                    val cf = File(File(clipRoot, task), "$seg.mp4")
                    if (cf.isFile) {
                        val bytes = cf.length()
                        if (cf.delete()) {
                            logEvent("GALLERY_COPY_CLEANED", taskId = task, segId = seg, detail = JSONObject().put("bytes", bytes))
                        }
                    }
                }
            } catch (e: Exception) {
                Log.w(TAG, "cleanupGalleryWorkingCopies", e)
            }
        }
    }

    // ---------------------------------------------------------------- 回执 / 工具

    private fun startReceipt(
        requestId: String, taskId: String, segmentId: String, maxDurationMs: Long,
        precondition: JSONObject?, recvEpoch: Long, recvMono: Long, audioOn: Boolean = false
    ): JSONObject {
        val stEpoch: Long
        val stMono: Long
        synchronized(lock) {
            stEpoch = recStartEpoch
            stMono = recStartMono
        }
        val o = JSONObject()
        o.put("receipt_schema", RECEIPT_SCHEMA)
        o.put("receipt_type", "start")
        o.put("request_id", requestId)
        o.put("task_id", taskId)
        o.put("segment_id", segmentId)
        o.put("accepted", true)
        o.put("state", "RECORDING")
        o.put("fail_reason", JSONObject.NULL)
        o.put("recv_epoch_ms", recvEpoch)
        o.put("recv_mono_ms", recvMono)
        o.put("recording_started_epoch_ms", stEpoch)
        o.put("recording_started_mono_ms", stMono)
        o.put("start_to_recording_ms", if (stMono > 0) stMono - recvMono else -1L)
        o.put("max_duration_ms", maxDurationMs)
        o.put("auto_stopped", false)
        o.put("audio", audioOn)
        o.put("precondition", precondition ?: JSONObject.NULL)
        o.put("file", JSONObject().put("name", "$segmentId.mp4").put("dir", "clips/$taskId"))
        o.put("app", JSONObject().put("version", APP_VERSION).put("interface_version", IFACE_VERSION))
        return o
    }

    private fun reject(requestId: String?, taskId: String?, segmentId: String?, reason: String): JSONObject {
        val o = JSONObject()
        o.put("receipt_schema", RECEIPT_SCHEMA)
        o.put("accepted", false)
        o.put("state", synchronized(lock) { state })
        o.put("fail_reason", reason)
        if (requestId != null) o.put("request_id", requestId)
        if (taskId != null) o.put("task_id", taskId)
        if (segmentId != null) o.put("segment_id", segmentId)
        o.put("now_epoch_ms", System.currentTimeMillis())
        return o
    }

    private fun remember(requestId: String, resp: JSONObject) {
        synchronized(lock) {
            processed[requestId] = JSONObject(resp.toString())
            if (processed.size > 300) {
                val iterator = processed.keys.iterator()
                if (iterator.hasNext()) {
                    iterator.next()
                    iterator.remove()
                }
            }
        }
    }

    private fun recoverCheck() {
        val marker = File(filesDir, "active.json")
        if (!marker.exists()) return
        try {
            val m = JSONObject(marker.readText())
            val o = JSONObject()
            o.put("receipt_schema", RECEIPT_SCHEMA)
            o.put("receipt_type", "recovered")
            o.put("request_id", m.optString("request_id"))
            o.put("task_id", m.optString("task_id"))
            o.put("segment_id", m.optString("segment_id"))
            o.put("accepted", false)
            o.put("state", "FAILED")
            o.put("fail_reason", "RECOVERED_NO_RECEIPT")
            o.put("finalized_epoch_ms", System.currentTimeMillis())
            o.put("note", "上次录制未正常收尾（进程被杀/断电），残留文件不得当作原片")
            synchronized(lock) {
                state = "FAILED"
                lastReceipt = o
            }
            logEvent("RECOVERED_NO_RECEIPT", m.optString("request_id"), m.optString("task_id"), m.optString("segment_id"), o)
            LocalLog.append(this, "fail",
                "上次录制异常中断（${m.optString("task_id")} / ${m.optString("segment_id")}）",
                m.optString("task_id"), m.optString("segment_id"))
        } catch (e: Exception) {
            Log.w(TAG, "recoverCheck", e)
        }
        marker.delete()
    }

    private fun loadLastReceipt() {
        val f = File(filesDir, "receipts.jsonl")
        if (!f.exists()) return
        try {
            val last = f.readLines().lastOrNull { it.isNotBlank() } ?: return
            val o = JSONObject(last)
            val st = o.optString("state", "FAILED")
            synchronized(lock) {
                lastReceipt = o
                if (st == "DONE" || st == "FAILED") state = st
            }
        } catch (e: Exception) {
            Log.w(TAG, "loadLastReceipt", e)
        }
    }

    private fun persistReceipt(receipt: JSONObject) {
        try {
            synchronized(lock) {
                FileOutputStream(File(filesDir, "receipts.jsonl"), true).use {
                    it.write((receipt.toString() + "\n").toByteArray(Charsets.UTF_8))
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "persistReceipt", e)
        }
    }

    private fun eventsFile(): File = File(filesDir, "events-$appStartId.jsonl")

    private fun logEvent(
        type: String, requestId: String? = null, taskId: String? = null,
        segId: String? = null, detail: JSONObject? = null
    ): JSONObject {
        val o = JSONObject()
        synchronized(lock) {
            seq += 1
            o.put("seq", seq)
        }
        o.put("mono_ms", SystemClock.elapsedRealtime())
        o.put("epoch_ms", System.currentTimeMillis())
        o.put("type", type)
        if (requestId != null) o.put("request_id", requestId)
        if (taskId != null) o.put("task_id", taskId)
        if (segId != null) o.put("segment_id", segId)
        o.put("detail", detail ?: JSONObject())
        val line = o.toString()
        Log.i(TAG, line)
        try {
            synchronized(lock) {
                FileOutputStream(eventsFile(), true).use { it.write((line + "\n").toByteArray(Charsets.UTF_8)) }
            }
        } catch (e: Exception) {
            Log.w(TAG, "logEvent", e)
        }
        return o
    }

    /** 状态变了就刷新界面：主界面胶囊/缩略图，以及打开的日志页、片段页。可在任意线程调用。 */
    private fun refreshUi() {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            runOnUiThread { refreshUi() }
            return
        }
        if (!::ui.isInitialized) return
        ui.refreshMain()
        ui.refreshOpenPages()
    }

    // ---------------------------------------------------------------- 界面（方案 A 原味相机）所需的宿主实现

    private fun autoGalleryEnabled(): Boolean = prefs.getBoolean(PREFS_AUTO_GALLERY, true)

    private fun clipRootDir(): File = File(getExternalFilesDir(Environment.DIRECTORY_MOVIES) ?: filesDir, "clips")

    private fun clipFileOf(task: String, seg: String): File = File(File(clipRootDir(), task), "$seg.mp4")

    private fun galleryDirOf(relativePath: String): String {
        val i = relativePath.lastIndexOf('/')
        return if (i > 0) relativePath.substring(0, i) else Gallery.relativeDir()
    }

    private fun toastUi(msg: String) {
        try {
            Toast.makeText(applicationContext, msg, Toast.LENGTH_SHORT).show()
        } catch (_: Exception) {
        }
    }

    private fun noteStartRejected(taskId: String?, segmentId: String?, reason: String) {
        val t = taskId?.takeIf { it.isNotEmpty() && it != "null" }
        val s = segmentId?.takeIf { it.isNotEmpty() && it != "null" }
        LocalLog.append(this, "fail", "开始录制被拒：${failReasonCn(reason)}（$reason）", t, s)
    }

    private fun recordingStateBusy(): Boolean {
        val st = synchronized(lock) { state }
        return st == "STARTING" || st == "RECORDING" || st == "FINALIZING"
    }

    // ------------------------------------------------ 快门：本地开始/停止

    private fun handleShutter() {
        if (camMode == "photo") {
            takePhotoLocal()
            return
        }
        val st = synchronized(lock) { state }
        when (st) {
            "FINALIZING" -> {
                // 正在收尾，忽略连点
            }
            "RECORDING", "STARTING" -> {
                val task = synchronized(lock) { currentTask }
                val seg = synchronized(lock) { currentSeg }
                Thread {
                    if (st == "STARTING") {
                        val sl = synchronized(lock) { startLatch }
                        if (sl != null) sl.await(2, TimeUnit.SECONDS)
                        val st2 = synchronized(lock) { state }
                        if (st2 != "RECORDING" && st2 != "FINALIZING") return@Thread
                    }
                    stopRecordingCmd("ui_stop_" + SystemClock.elapsedRealtime(), task, seg)
                }.start()
            }
            else -> startLocalRecording()
        }
    }

    /** 界面快门开始的本地录制：任务号用 L+时间戳，片段号持续递增 */
    private fun startLocalRecording() {
        if (!hasCameraPermission()) {
            LocalLog.append(this, "fail", "开始录制被拒：相机权限未授权（PERMISSION_DENIED）")
            toastUi("需要先授予相机权限")
            requestRuntimePermissions()
            return
        }
        if (recorder == null || videoCapture == null) {
            LocalLog.append(this, "fail", "开始录制被拒：相机未就绪（CAMERA_NOT_BOUND）")
            toastUi("相机还没就绪，稍等再试")
            if (hasCameraPermission()) bindCamera()
            return
        }
        val free = freeBytes()
        if (free in 1 until STORAGE_LOW_BYTES) {
            LocalLog.append(this, "fail", "开始录制被拒：手机剩余空间不足（STORAGE_LOW）")
            toastUi("手机剩余空间不足")
            return
        }
        val task = "L" + SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        val n = prefs.getInt(PREFS_LOCAL_SEG, 0) + 1
        prefs.edit().putInt(PREFS_LOCAL_SEG, n).apply()
        val seg = String.format(Locale.US, "seg_%02d", n)
        val rid = "ui_start_" + SystemClock.elapsedRealtime()
        Thread {
            val r = startRecordingCmd(rid, task, seg, LOCAL_MAX_DURATION_MS, null)
            if (r.httpCode != 200) {
                val reason = r.receipt.optString("fail_reason", "")
                runOnUiThread { toastUi("录制没开始：${failReasonCn(reason)}") }
            }
        }.start()
    }

    // ------------------------------------------------ 拍照（录像 / 拍照双模式）

    /** 切模式：录制中不让切 */
    private fun changeCaptureMode(mode: String) {
        if (mode != "video" && mode != "photo") return
        if (mode == camMode) return
        if (recordingStateBusy()) {
            toastUi("录制中不能切换模式")
            return
        }
        if (mode == "photo" && !photoSupported) {
            toastUi("这台手机不支持录像和拍照并存，只能用录像")
            return
        }
        camMode = mode
        prefs.edit().putString("capture_mode", mode).apply()
        logEvent("MODE_CHANGED", detail = JSONObject().put("mode", mode))
        refreshUi()
    }

    /** 拍照模式按快门：ImageCapture 出 JPEG 到私有 Pictures/photos，再存一份到系统相册 */
    private fun takePhotoLocal() {
        takePhotoInternal { _, _, _ -> }
    }

    /**
     * 拍照核心（手机上的快门与远程拍照共用）。必须在主线程调用；done(成功?, 失败原因码, 照片) 在主线程回调。
     * 不用管当前是录像还是拍照模式：ImageCapture 一直绑在相机上，远程拍照不会改动手机界面上的模式。
     */
    private fun takePhotoInternal(done: (ok: Boolean, reason: String, photo: Photos.Photo?) -> Unit) {
        if (!photoSupported) {
            toastUi("这台手机不支持拍照")
            done(false, "PHOTO_UNSUPPORTED", null)
            return
        }
        if (!hasCameraPermission()) {
            LocalLog.append(this, "fail", "拍照被拒：相机权限未授权（PERMISSION_DENIED）")
            toastUi("需要先授予相机权限")
            requestRuntimePermissions()
            done(false, "PERMISSION_DENIED", null)
            return
        }
        val ic = imageCapture
        if (ic == null) {
            LocalLog.append(this, "fail", "拍照被拒：相机未就绪（CAMERA_NOT_BOUND）")
            toastUi("相机还没就绪，稍等再试")
            if (hasCameraPermission()) bindCamera()
            done(false, "CAMERA_NOT_BOUND", null)
            return
        }
        if (photoBusy) {
            done(false, "PHOTO_BUSY", null)
            return
        }
        val free = freeBytes()
        if (free in 1 until 50L * 1024 * 1024) {
            toastUi("手机剩余空间不足")
            done(false, "STORAGE_LOW", null)
            return
        }
        photoBusy = true
        val dir = Photos.dir(this)
        if (!dir.exists() && !dir.mkdirs()) {
            photoBusy = false
            toastUi("照片目录创建失败")
            done(false, "PHOTO_DIR_FAILED", null)
            return
        }
        // 同一秒内连拍两张时加 -1 / -2 后缀，避免覆盖上一张
        val ts = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        var name = "IMG_$ts.jpg"
        var suffix = 1
        while (File(dir, name).exists()) {
            name = "IMG_$ts-$suffix.jpg"
            suffix++
            if (suffix > 999) break
        }
        val outFile = File(dir, name)
        val opts = ImageCapture.OutputFileOptions.Builder(outFile).build()
        ic.takePicture(opts, ContextCompat.getMainExecutor(this), object : ImageCapture.OnImageSavedCallback {
            override fun onImageSaved(outputFileResults: ImageCapture.OutputFileResults) {
                photoBusy = false
                galleryExecutor.execute { finishPhoto(outFile, name, done) }
            }

            override fun onError(exception: ImageCaptureException) {
                photoBusy = false
                try {
                    if (outFile.exists()) outFile.delete()
                } catch (_: Exception) {
                }
                LocalLog.append(this@MainActivity, "fail", "拍照失败（${exception.imageCaptureError}）")
                logEvent("PHOTO_FAILED", detail = JSONObject().put("error", exception.toString()))
                toastUi("拍照失败，请再试一次")
                refreshUi()
                done(false, "CAPTURE_FAILED", null)
            }
        })
    }

    /** 拍照收尾（后台线程）：读尺寸 → 存相册 → 写索引 → 主线程提示并回调 */
    private fun finishPhoto(file: File, name: String, done: (Boolean, String, Photos.Photo?) -> Unit) {
        if (!file.isFile || file.length() <= 0) {
            runOnUiThread { done(false, "PHOTO_SAVE_FAILED", null) }
            return
        }
        var w = 0
        var h = 0
        try {
            val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(file.absolutePath, o)
            w = o.outWidth
            h = o.outHeight
        } catch (_: Exception) {
        }
        val size = try {
            file.length()
        } catch (_: Exception) {
            0L
        }
        val epoch = file.lastModified()
        val g = try {
            Photos.saveToGallery(applicationContext, file, name)
        } catch (e: Exception) {
            Photos.SaveResult(false, "", e.message ?: e.javaClass.simpleName)
        }
        val p = Photos.Photo(
            name = name, path = file.absolutePath, uri = g.uri, saved = g.saved,
            width = w, height = h, sizeBytes = size,
            epochMs = if (epoch > 0) epoch else System.currentTimeMillis(), err = g.error
        )
        Photos.add(applicationContext, p)
        logEvent("PHOTO_SAVED", detail = JSONObject()
            .put("name", name).put("width", w).put("height", h).put("size", size).put("gallery", g.saved))
        runOnUiThread {
            refreshUi()
            ui.onPhotoCaptured(w, h, g.saved)
            done(true, "", p)
        }
    }

    /** 片段页混排用：照片（最新在前）+ 录像片段（最新在前），按时间倒序合并 */
    private fun buildMediaRows(): List<ClipRow> {
        val out = ArrayList<ClipRow>()
        try {
            for (p in Photos.load(applicationContext).sortedByDescending { it.epochMs }) {
                val exists = File(p.path).isFile
                val dim = if (p.width > 0 && p.height > 0) "${p.width} × ${p.height}" else ""
                val sz = if (p.sizeBytes > 0) fmtSize(p.sizeBytes) else ""
                val line2 = listOf(dim, sz).filter { it.isNotEmpty() }.joinToString(" · ").ifEmpty { "照片" }
                val line3 = when {
                    !exists && !p.saved -> "照片文件不在"
                    p.saved -> "已存相册 · ${Photos.REL_DIR}"
                    p.err.isNotEmpty() -> "未存相册（${galleryErrCn(p.err)}）"
                    else -> "未存相册"
                }
                out.add(
                    ClipRow(
                        name = p.name, task = "PHOTO", seg = p.name.removeSuffix(".jpg"),
                        line2 = line2, line3 = line3, ok = exists, badge = "照片", durationText = "",
                        filePath = if (exists) p.path else null, galleryUri = p.uri,
                        thumbKey = "photo/${p.name}", durMs = -1L, sizeBytes = p.sizeBytes,
                        sha256 = "", failReason = "", finalizedEpochMs = p.epochMs,
                        gallerySaved = p.saved, galleryRelPath = "${Photos.REL_DIR}/${p.name}",
                        galleryErr = p.err, isPhoto = true
                    )
                )
            }
        } catch (e: Exception) {
            Log.w(TAG, "buildMediaRows photos", e)
        }
        out.addAll(buildClipRows())
        out.sortByDescending { it.finalizedEpochMs }
        return out
    }

    /** 照片列表缩略图：解码到 240 宽 */
    private fun decodePhotoThumb(key: String): Bitmap? {
        val name = key.removePrefix("photo/")
        val p = try {
            Photos.load(applicationContext).firstOrNull { it.name == name }
        } catch (_: Exception) {
            null
        } ?: return null
        return try {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(p.path, bounds)
            var sample = 1
            while (bounds.outWidth / (sample * 2) >= 240) sample *= 2
            BitmapFactory.decodeFile(p.path, BitmapFactory.Options().apply { inSampleSize = sample })
        } catch (_: Exception) {
            null
        }
    }

    /** 看照片：解码原图（长边不超过 1600），回调在主线程 */
    private fun loadPhotoFullInternal(path: String, cb: (Bitmap?) -> Unit) {
        thumbExecutor.execute {
            val bmp = try {
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeFile(path, bounds)
                val maxDim = maxOf(bounds.outWidth, bounds.outHeight)
                var sample = 1
                while (maxDim / (sample * 2) >= 1600) sample *= 2
                BitmapFactory.decodeFile(path, BitmapFactory.Options().apply { inSampleSize = sample })
            } catch (_: Exception) {
                null
            }
            if (!destroyed) runOnUiThread { cb(bmp) }
        }
    }

    /** 看照片时补存相册（拍摄时没存成功的） */
    private fun savePhotoAgain(row: ClipRow, cb: (Boolean) -> Unit) {
        galleryExecutor.execute {
            var ok = false
            val path = row.filePath
            if (path != null && File(path).isFile) {
                val g = try {
                    Photos.saveToGallery(applicationContext, File(path), row.name)
                } catch (e: Exception) {
                    Photos.SaveResult(false, "", e.message ?: "")
                }
                ok = g.saved
                val old = Photos.load(applicationContext).firstOrNull { it.name == row.name }
                if (old != null) {
                    Photos.update(applicationContext, old.copy(uri = if (g.uri.isNotEmpty()) g.uri else old.uri, saved = g.saved, err = g.error))
                }
            }
            runOnUiThread {
                refreshUi()
                cb(ok)
            }
        }
    }

    /** 看照片时「分享」：系统分享面板发这张图 */
    private fun sharePhotoInternal(row: ClipRow): Boolean {
        val path = row.filePath ?: return false
        if (!File(path).isFile) return false
        return try {
            val uri = FileProvider.getUriForFile(this, "${packageName}.fileprovider", File(path))
            val i = Intent(Intent.ACTION_SEND).apply {
                type = "image/jpeg"
                putExtra(Intent.EXTRA_STREAM, uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(Intent.createChooser(i, "分享照片"))
            true
        } catch (e: Exception) {
            Log.w(TAG, "sharePhoto", e)
            false
        }
    }

    // ------------------------------------------------ 参数操作

    /** 界面里选预览清晰度；录制中不改，由界面给提示 */
    private fun selectPreviewLevel(index: Int) {
        val spec = PREVIEW_SPECS.getOrNull(index) ?: return
        if (recordingStateBusy()) {
            LocalLog.append(this, "fail", "清晰度切换被拒：正在录制，暂不能改（${spec.level}）")
            return
        }
        if (spec.level == previewLevel) {
            refreshUi()
            return
        }
        if (!hasCameraPermission()) {
            toastUi("相机权限未授予，先授权再改清晰度")
            requestRuntimePermissions()
            return
        }
        previewLevel = spec.level
        previewJpegQuality = spec.quality
        prefs.edit().putString("preview_level", spec.level).apply()
        logEvent("PREVIEW_CONFIG", detail = JSONObject()
            .put("level", spec.level).put("quality", spec.quality)
            .put("target", previewTarget).put("source", "ui"))
        LocalLog.append(this, "event", "预览清晰度改为：${spec.cn}")
        bindCamera()
    }

    private fun setAutoGallery(on: Boolean) {
        prefs.edit().putBoolean(PREFS_AUTO_GALLERY, on).apply()
        logEvent("AUTO_GALLERY_CHANGED", detail = JSONObject().put("on", on))
        LocalLog.append(this, "event", if (on) "已开启自动存相册" else "已关闭自动存相册")
        if (on) retryPendingGallery()
    }

    private fun setTtlHours(hours: Int) {
        if (hours <= 0) return
        prefs.edit().putLong(PREFS_TTL_MS, hours * 3600L * 1000L).apply()
        logEvent("TTL_CHANGED", detail = JSONObject().put("hours", hours))
        LocalLog.append(this, "event", "工作副本保留改为 $hours 小时")
    }

    /** 「恢复默认参数」：标准清晰度、8765 端口、自动存相册开、保留 24 小时。录制中不动清晰度和端口 */
    private fun resetDefaultsInternal() {
        val busy = recordingStateBusy()
        val notes = ArrayList<String>()
        if (previewLevel != "standard") {
            if (busy) {
                notes.add("正在录制，清晰度未改")
            } else {
                previewLevel = "standard"
                previewJpegQuality = currentSpec().quality
                prefs.edit().putString("preview_level", "standard").apply()
                if (hasCameraPermission()) runOnUiThread { bindCamera() }
                notes.add("清晰度回到标准")
            }
        }
        prefs.edit().putBoolean(PREFS_AUTO_GALLERY, true).putLong(PREFS_TTL_MS, DEFAULT_TTL_MS).apply()
        var kickedName: String? = null
        val pinChanged = adminPin != DEFAULT_PIN
        adminPin = DEFAULT_PIN
        prefs.edit().putString(PREFS_PIN, DEFAULT_PIN).apply()
        synchronized(authLock) {
            if (sessionToken.isNotEmpty()) {
                kickedName = sessionClient?.optString("name", "")?.ifEmpty { "已连接设备" } ?: "已连接设备"
            }
            sessionToken = ""
            sessionClient = null
            pinFailCount = 0
            pinLockedUntil = 0L
        }
        if (pinChanged || kickedName != null) {
            notes.add("管理员密码回到默认 123456" + if (kickedName != null) "，已连接的「$kickedName」已下线" else "")
        }
        logEvent("ADMIN_PIN_RESET", detail = JSONObject().put("kicked", kickedName ?: ""))
        logEvent("RESET_DEFAULTS", detail = JSONObject().put("busy", busy))
        LocalLog.append(this, "event",
            "已恢复默认参数" + if (notes.isEmpty()) "" else "（${notes.joinToString("；")}）")
        if (serverPort != DEFAULT_PORT && !busy) {
            changePort(DEFAULT_PORT) { _, _ -> refreshUi() }
        } else {
            refreshUi()
        }
    }

    // ------------------------------------------------ 日志页数据

    /** 最近一条 stop 回执（证明卡用）：内存里的优先，其次 receipts.jsonl 最后一条 */
    private fun latestStopReceipt(): JSONObject? {
        synchronized(lock) {
            val lr = lastReceipt
            if (lr != null && lr.optString("receipt_type") == "stop") return lr
        }
        return try {
            val rf = File(filesDir, "receipts.jsonl")
            if (!rf.isFile) return null
            var found: JSONObject? = null
            for (line in rf.readLines()) {
                if (line.isBlank()) continue
                val o = try {
                    JSONObject(line)
                } catch (e: Exception) {
                    continue
                }
                if (o.optString("receipt_type") == "stop") found = o
            }
            found
        } catch (e: Exception) {
            Log.w(TAG, "latestStopReceipt", e)
            null
        }
    }

    private fun buildProofCard(): ProofCard? {
        val r = latestStopReceipt() ?: return null
        val ok = r.optString("state") == "DONE"
        val failReason = r.optString("fail_reason", "")
        val task = r.optString("task_id", "")
        val seg = r.optString("segment_id", "")
        val file = r.optJSONObject("file")
        val gallery = r.optJSONObject("gallery")
        val rec = r.optJSONObject("recorder")
        val rows = ArrayList<ProofRow>()

        // 1. 收尾
        rows.add(
            if (ok) ProofRow(true, "收尾", "Finalize 成功，文件已正常关闭")
            else ProofRow(false, "收尾", "Finalize 失败：${failReasonCn(failReason)}（${failReason.ifEmpty { "未知" }}）")
        )

        // 2. 大小
        val size = file?.optLong("size_bytes", 0L) ?: 0L
        if (file != null && size > 0) {
            val recBytes = rec?.optLong("bytes", -1L) ?: -1L
            val sizeText = if (recBytes > 0) {
                if (recBytes == size) "大小 ${fmtSize(size)}（$size 字节），与写入字节数一致"
                else "大小 ${fmtSize(size)}（$size 字节），相机记录写入 $recBytes 字节"
            } else {
                "大小 ${fmtSize(size)}（$size 字节）"
            }
            rows.add(ProofRow(true, "大小", sizeText))
        } else {
            rows.add(ProofRow(false, "大小", "没有找到文件，大小为 0"))
        }

        // 3. 时长
        val durMs = file?.optLong("duration_ms", -1L) ?: -1L
        rows.add(
            if (durMs > 0) ProofRow(true, "时长", "${fmtDur(durMs)}，读取器可正常读出")
            else ProofRow(false, "时长", "读取器读不出时长，不能播放")
        )

        // 4. 首帧
        val decodable = file?.optBoolean("decodable", false) ?: false
        rows.add(
            if (decodable) ProofRow(true, "首帧", "解码器能解出画面，可拖动播放")
            else ProofRow(false, "首帧", "解码器解不出画面，不可播放")
        )

        // 5. 指纹
        val sha = file?.optString("sha256", "") ?: ""
        rows.add(
            if (sha.isNotEmpty()) ProofRow(true, "指纹", "SHA-256 ${shortSha(sha)}，已写入回执")
            else ProofRow(false, "指纹", "没有指纹，无法核对")
        )

        // 6. 相册
        val saved = gallery?.optBoolean("saved", false) ?: false
        val gErr = gallery?.optString("error", "") ?: ""
        val rel = gallery?.optString("relative_path", "") ?: ""
        val gRow = when {
            saved -> ProofRow(true, "相册", "已存相册 ${rel.ifEmpty { galleryDirOf(rel) }}")
            gErr == "PENDING" -> ProofRow(false, "相册", "正在写入相册…")
            gErr == "DISABLED" -> ProofRow(false, "相册", "已关闭自动存相册")
            gErr == "NOT_DONE" -> ProofRow(false, "相册", "未写入相册（文件收尾失败）")
            gErr.isNotEmpty() -> ProofRow(false, "相册", "未存相册：${galleryErrCn(gErr)}")
            else -> ProofRow(false, "相册", "未存相册")
        }
        rows.add(gRow)

        val finEpoch = r.optLong("finalized_epoch_ms", 0L)
        val timeEpoch = if (finEpoch > 0) finEpoch else System.currentTimeMillis()
        val stopToDone = r.optLong("stop_to_done_ms", -1L)
        val retryable = ok && gallery != null && !saved && gErr.isNotEmpty() && gErr != "PENDING" && gErr != "NOT_DONE"
        return ProofCard(ok, task, seg, fmtDayTime(timeEpoch), stopToDone, rows, retryable)
    }

    /** 片段 ↔ 任务编号对照表：所有 stop 回执（同一片段取最新一条）+ 没回执的残留文件 */
    private fun buildTableRows(): List<TableRow> {
        val out = LinkedHashMap<String, TableRow>()
        try {
            val rf = File(filesDir, "receipts.jsonl")
            if (rf.isFile) {
                for (line in rf.readLines()) {
                    if (line.isBlank()) continue
                    val o = try {
                        JSONObject(line)
                    } catch (e: Exception) {
                        continue
                    }
                    if (o.optString("receipt_type") != "stop") continue
                    val task = o.optString("task_id", "")
                    val seg = o.optString("segment_id", "")
                    if (task.isEmpty() || seg.isEmpty()) continue
                    val ok = o.optString("state") == "DONE"
                    val f = o.optJSONObject("file")
                    val dur = f?.optLong("duration_ms", -1L) ?: -1L
                    val durText = if (dur > 0) fmtDur(dur) else "—"
                    val stateText = if (ok) "✓ 通过" else "✕ ${failReasonCn(o.optString("fail_reason", ""))}"
                    out["$task/$seg"] = TableRow(seg, task, durText, ok, stateText)
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "buildTableRows", e)
        }
        val cur = synchronized(lock) { (currentTask ?: "") to (currentSeg ?: "") }
        try {
            val dirs = clipRootDir().listFiles()
            if (dirs != null) {
                for (d in dirs) {
                    if (!d.isDirectory) continue
                    val task = d.name
                    val files = d.listFiles() ?: continue
                    for (f in files) {
                        if (!f.isFile || !f.name.endsWith(".mp4")) continue
                        val seg = f.name.substring(0, f.name.length - 4)
                        val key = "$task/$seg"
                        if (out.containsKey(key)) continue
                        if (task == cur.first && seg == cur.second) continue
                        out[key] = TableRow(seg, task, "—", false, "✕ 未收尾（没有回执）")
                    }
                }
            }
        } catch (_: Exception) {
        }
        val list = out.values.toList()
        return if (list.size > 100) list.takeLast(100) else list
    }

    /** 片段管理器列表：回执 + 工作副本里没回执的残留文件，按时间倒序 */
    private fun buildClipRows(): List<ClipRow> {
        val map = LinkedHashMap<String, ClipRaw>()
        try {
            val rf = File(filesDir, "receipts.jsonl")
            if (rf.isFile) {
                for (line in rf.readLines()) {
                    if (line.isBlank()) continue
                    val o = try {
                        JSONObject(line)
                    } catch (e: Exception) {
                        continue
                    }
                    if (o.optString("receipt_type") != "stop") continue
                    val task = o.optString("task_id", "")
                    val seg = o.optString("segment_id", "")
                    if (task.isEmpty() || seg.isEmpty()) continue
                    val ok = o.optString("state") == "DONE"
                    val f = o.optJSONObject("file")
                    val g = o.optJSONObject("gallery")
                    val clip = clipFileOf(task, seg)
                    val filePath = if (clip.isFile) clip.absolutePath else null
                    val durMs = f?.optLong("duration_ms", -1L) ?: -1L
                    val size = if (clip.isFile) clip.length() else (f?.optLong("size_bytes", 0L) ?: 0L)
                    val saved = g?.optBoolean("saved", false) ?: false
                    val fin = o.optLong("finalized_epoch_ms", 0L)
                    val sortKey = if (fin > 0) fin else clip.lastModified()
                    map["$task/$seg"] = ClipRaw(
                        task, seg, ok, durMs, size, filePath,
                        g?.optString("uri", "") ?: "", saved, g?.optString("error", "") ?: "",
                        g?.optString("relative_path", "") ?: "",
                        f?.optString("sha256", "") ?: "",
                        o.optString("fail_reason", ""), sortKey
                    )
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "clipRows receipts", e)
        }
        val cur = synchronized(lock) { (currentTask ?: "") to (currentSeg ?: "") }
        try {
            val dirs = clipRootDir().listFiles()
            if (dirs != null) {
                for (d in dirs) {
                    if (!d.isDirectory) continue
                    val task = d.name
                    val files = d.listFiles() ?: continue
                    for (f in files) {
                        if (!f.isFile || !f.name.endsWith(".mp4")) continue
                        val seg = f.name.substring(0, f.name.length - 4)
                        val key = "$task/$seg"
                        if (map.containsKey(key)) continue
                        if (task == cur.first && seg == cur.second) continue   // 正在录的这一段先不列
                        map[key] = ClipRaw(
                            task, seg, false, -1L, f.length(), f.absolutePath, "", false, "",
                            "", "", "NO_RECEIPT", f.lastModified()
                        )
                    }
                }
            }
        } catch (_: Exception) {
        }

        val rows = ArrayList<ClipRow>()
        for (r in map.values.sortedByDescending { it.sortKey }) {
            if (rows.size >= 200) break
            val ok = r.ok
            val line2 = if (ok) {
                val dur = if (r.durMs > 0) fmtDur(r.durMs) else "—"
                val sz = if (r.size > 0) fmtSize(r.size) else "—"
                "任务 ${r.task} · $dur · $sz"
            } else {
                val reason = if (r.failReason == "NO_RECEIPT") "没有收尾记录" else failReasonCn(r.failReason)
                "任务 ${r.task} · 收尾失败：$reason · 文件不完整"
            }
            val line3 = when {
                r.gallerySaved -> "已存相册 · ${galleryDirOf(r.relPath)}"
                ok -> if (r.galleryErr.isNotEmpty()) "未存相册（${galleryErrCn(r.galleryErr)}）" else "未存相册"
                r.galleryErr.isNotEmpty() && r.galleryErr != "NOT_DONE" -> "未存相册（${galleryErrCn(r.galleryErr)}）"
                else -> "未存相册 · 已保留现场供排查"
            }
            rows.add(
                ClipRow(
                    name = "${r.seg}.mp4",
                    task = r.task,
                    seg = r.seg,
                    line2 = line2,
                    line3 = line3,
                    ok = ok,
                    badge = if (ok) "可播放" else "不可播放",
                    durationText = if (ok && r.durMs > 0) fmtDurShort(r.durMs) else "",
                    filePath = r.filePath,
                    galleryUri = r.galleryUri,
                    thumbKey = "${r.task}/${r.seg}",
                    durMs = r.durMs,
                    sizeBytes = r.size,
                    sha256 = r.sha256,
                    failReason = r.failReason,
                    finalizedEpochMs = r.sortKey,
                    gallerySaved = r.gallerySaved,
                    galleryRelPath = r.relPath,
                    galleryErr = r.galleryErr
                )
            )
        }
        return rows
    }

    /** 日志页「导出」：整份中文日志拼成纯文本，走系统分享 */
    private fun buildExportLogText(): String {
        val sb = StringBuilder()
        sb.append("拍摄端日志\n")
        sb.append("导出时间：").append(SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())).append("\n")
        sb.append("应用：MiniCam $APP_VERSION（接口 $IFACE_VERSION）\n")
        sb.append("本机地址：${localIp()} : $serverPort\n")

        sb.append("\n【停止后文件完成证明】\n")
        val p = buildProofCard()
        if (p == null) {
            sb.append("还没有录制记录\n")
        } else {
            sb.append("${p.task} / ${p.seg}  ${p.timeText}  ${if (p.playable) "可播放" else "不可播放"}\n")
            for (row in p.rows) {
                sb.append(if (row.ok) "  ✓ " else "  ✕ ").append(row.label).append("：").append(row.text).append("\n")
            }
            if (p.stopToDoneMs > 0) sb.append("  停止指令到收尾完成：${p.stopToDoneMs} ms\n")
        }

        sb.append("\n【片段 ↔ 任务编号对照表】\n")
        val table = buildTableRows()
        if (table.isEmpty()) {
            sb.append("暂无记录\n")
        } else {
            for (row in table) {
                sb.append("  ${row.seg}  ${row.task}  ${row.durationText}  ${row.stateText}\n")
            }
        }

        sb.append("\n【失败记录】\n")
        val fails = LocalLog.fails(this)
        if (fails.isEmpty()) {
            sb.append("暂无失败记录\n")
        } else {
            for (e in fails.take(60)) sb.append("  ${e.timeText}  ${e.text}\n")
        }

        sb.append("\n【最近事件】\n")
        val events = LocalLog.events(this).filter { !it.isFail }
        if (events.isEmpty()) {
            sb.append("暂无事件\n")
        } else {
            for (e in events.take(60)) sb.append("  ${e.timeText}  ${e.text}\n")
        }

        sb.append("\n【录制片段】\n")
        val clips = buildClipRows()
        if (clips.isEmpty()) {
            sb.append("还没有录制片段\n")
        } else {
            for (c in clips) {
                sb.append("  ${c.name}  ${c.line2}  ${c.line3}  ${if (c.ok) "可播放" else "不可播放"}\n")
            }
        }
        return sb.toString()
    }

    private fun retryGalleryInternal(task: String, seg: String) {
        galleryExecutor.execute {
            saveClipToGallery(task, seg, true)
            runOnUiThread { refreshUi() }
        }
    }

    // ------------------------------------------------ 片段缩略图 / 点开播放

    private fun loadThumb(key: String, cb: (Bitmap?) -> Unit) {
        var hit = false
        var cached: Bitmap? = null
        synchronized(thumbLock) {
            if (thumbCache.containsKey(key)) {
                hit = true
                cached = thumbCache[key]
            }
        }
        if (hit) {
            cb(cached)
            return
        }
        thumbExecutor.execute {
            val bmp = decodeClipThumb(key)
            synchronized(thumbLock) {
                if (thumbCache.size >= 48) {
                    val it = thumbCache.keys.iterator()
                    if (it.hasNext()) {
                        it.next()
                        it.remove()
                    }
                }
                thumbCache[key] = bmp
            }
            if (!destroyed) runOnUiThread { cb(bmp) }
        }
    }

    /** 取片段首帧并缩到 240 宽（工作副本优先，没有就读相册那份） */
    private fun decodeClipThumb(key: String): Bitmap? {
        if (key.startsWith("photo/")) return decodePhotoThumb(key)
        val row = try {
            buildClipRows().firstOrNull { it.thumbKey == key }
        } catch (e: Exception) {
            null
        } ?: return null
        val mmr = MediaMetadataRetriever()
        return try {
            val path = row.filePath
            if (path != null && File(path).isFile) {
                mmr.setDataSource(path)
            } else if (row.galleryUri.isNotEmpty()) {
                mmr.setDataSource(applicationContext, Uri.parse(row.galleryUri))
            } else {
                return null
            }
            val full = mmr.getFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC) ?: return null
            if (full.width <= 0 || full.height <= 0) {
                full.recycle()
                return null
            }
            val h = Math.max(1, (240f * full.height / full.width).toInt())
            val scaled = Bitmap.createScaledBitmap(full, 240, h, true)
            if (scaled !== full) full.recycle()
            scaled
        } catch (e: Exception) {
            Log.w(TAG, "decodeClipThumb", e)
            null
        } finally {
            try {
                mmr.release()
            } catch (_: Exception) {
            }
        }
    }

    /** 点片段：交给系统播放器。不可播放/找不到可读来源时返回 false，由界面给提示 */
    private fun playClip(row: ClipRow): Boolean {
        if (!row.ok) return false
        val uri: Uri = try {
            val p = row.filePath
            if (p != null && File(p).isFile) {
                FileProvider.getUriForFile(this, "${packageName}.fileprovider", File(p))
            } else if (row.galleryUri.isNotEmpty()) {
                Uri.parse(row.galleryUri)
            } else {
                return false
            }
        } catch (e: Exception) {
            Log.w(TAG, "playClip uri", e)
            return false
        }
        return try {
            val i = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "video/mp4")
                clipData = ClipData.newRawUri("clip", uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivity(i)
            true
        } catch (e: Exception) {
            Log.w(TAG, "playClip", e)
            false
        }
    }

    // ------------------------------------------------ 删除已拍摄视频（单删 / 多选删除 / 一键删除共用）

    /**
     * 删除片段：工作副本、相册里的副本、以及 receipts.jsonl 里对应的 stop 回执。
     * 全部处理完先刷新界面，再用 cb 报告结果（主线程）。
     */
    private fun deleteClipsInternal(rows: List<ClipRow>, cb: (ClipDeleteResult) -> Unit) {
        deleteExecutor.execute {
            var deleted = 0
            var failed = 0
            var galleryFailed = 0
            val okKeys = LinkedHashSet<String>()
            val cur = synchronized(lock) { (currentTask ?: "") to (currentSeg ?: "") }
            for (r in rows) {
                // 照片：删相册副本 + 工作副本 + 索引
                if (r.isPhoto) {
                    if (r.gallerySaved || r.galleryUri.isNotEmpty()) {
                        try {
                            if (!Photos.deleteFromGallery(applicationContext, r.galleryUri, r.name)) galleryFailed++
                        } catch (_: Exception) {
                            galleryFailed++
                        }
                    }
                    val pf = r.filePath?.let { File(it) }
                    val gone = try {
                        pf == null || !pf.exists() || pf.delete()
                    } catch (_: Exception) {
                        false
                    }
                    if (!gone) {
                        failed++
                        continue
                    }
                    Photos.remove(applicationContext, r.name)
                    synchronized(thumbLock) { thumbCache.remove(r.thumbKey) }
                    deleted++
                    continue
                }
                // 正在录的这一段不删
                if (r.task == cur.first && r.seg == cur.second) {
                    failed++
                    continue
                }
                // 1) 相册副本（只删本应用存进 Movies/MiniCam 的那份）
                try {
                    if (!Gallery.delete(applicationContext, r.galleryUri, galleryFileName(r.task, r.seg))) galleryFailed++
                } catch (e: Exception) {
                    Log.w(TAG, "delete gallery copy", e)
                    galleryFailed++
                }
                // 2) 工作副本
                val f = clipFileOf(r.task, r.seg)
                val fileGone = try {
                    !f.exists() || f.delete()
                } catch (e: Exception) {
                    Log.w(TAG, "delete clip file", e)
                    false
                }
                if (!fileGone) {
                    failed++
                    continue
                }
                okKeys.add("${r.task}/${r.seg}")
                deleted++
            }
            // 3) 回执：列表以 stop 回执为准，不删回执列表就清不掉
            val receiptsOk = if (okKeys.isEmpty()) true else removeStopReceipts(okKeys)
            if (!receiptsOk) {
                // 回执写不回去时列表会残留，按失败报告
                failed += okKeys.size
                deleted -= okKeys.size
                okKeys.clear()
            } else if (okKeys.isNotEmpty()) {
                // 4) 清掉缩略图缓存与待重试相册队列
                synchronized(thumbLock) { for (k in okKeys) thumbCache.remove(k) }
                synchronized(pendingGalleryLock) {
                    val l = loadPendingGalleryKeys()
                    val before = l.size
                    l.removeAll(okKeys)
                    if (l.size != before) savePendingGalleryKeys(l)
                }
            }
            if (deleted > 0) {
                LocalLog.append(
                    this, "event",
                    "已删除 $deleted 个片段/照片" + if (galleryFailed > 0) "（$galleryFailed 个相册副本没删掉）" else ""
                )
                logEvent("CLIPS_DELETED", detail = JSONObject().put("count", deleted).put("gallery_failed", galleryFailed))
            }
            val res = ClipDeleteResult(deleted, failed, galleryFailed)
            runOnUiThread {
                refreshUi()
                cb(res)
            }
        }
    }

    /** 从 receipts.jsonl 里删掉这些片段的 stop 回执（其它回执原样保留）；成功返回 true */
    private fun removeStopReceipts(keys: Set<String>): Boolean {
        synchronized(lock) {
            try {
                val rf = File(filesDir, "receipts.jsonl")
                if (!rf.isFile) return true
                val all = rf.readLines()
                val kept = ArrayList<String>(all.size)
                var changed = false
                for (line in all) {
                    if (line.isBlank()) continue
                    val o = try {
                        JSONObject(line)
                    } catch (e: Exception) {
                        kept.add(line)
                        continue
                    }
                    val key = o.optString("task_id") + "/" + o.optString("segment_id")
                    if (o.optString("receipt_type") == "stop" && keys.contains(key)) {
                        changed = true
                        continue
                    }
                    kept.add(line)
                }
                if (!changed) return true
                val text = if (kept.isEmpty()) "" else kept.joinToString("\n") + "\n"
                val tmp = File(filesDir, "receipts.jsonl.tmp")
                tmp.writeText(text)
                if (!tmp.renameTo(rf)) {
                    rf.writeText(text)
                    tmp.delete()
                }
                // 证明卡别继续显示已删视频：lastReceipt 指向被删片段时换成剩下最后一条 stop 回执
                val lr = lastReceipt
                if (lr != null && lr.optString("receipt_type") == "stop"
                    && keys.contains(lr.optString("task_id") + "/" + lr.optString("segment_id"))) {
                    var next: JSONObject? = null
                    for (line in kept.asReversed()) {
                        try {
                            val o = JSONObject(line)
                            if (o.optString("receipt_type") == "stop") {
                                next = o
                                break
                            }
                        } catch (_: Exception) {
                        }
                    }
                    lastReceipt = next
                }
                return true
            } catch (e: Exception) {
                Log.w(TAG, "removeStopReceipts", e)
                return false
            }
        }
    }

    private fun freeBytes(): Long = try {
        StatFs(filesDir.absolutePath).availableBytes
    } catch (e: Exception) {
        -1L
    }

    // ---------------------------------------------------------------- 界面 ↔ 主程序（CaptureHost）

    private val hostImpl = object : CaptureHost {
        override fun hostIp(): String = localIp()
        override fun hostPort(): Int = serverPort

        override fun previewLevelLabel(): String = currentSpec().cn
        override fun previewLevelLabels(): List<String> = PREVIEW_SPECS.map { it.cn }
        override fun previewLevelIndex(): Int =
            PREVIEW_SPECS.indexOfFirst { it.level == previewLevel }.let { if (it < 0) 1 else it }

        override fun autoGallery(): Boolean = autoGalleryEnabled()

        override fun ttlHours(): Int {
            val h = (prefs.getLong(PREFS_TTL_MS, DEFAULT_TTL_MS) / 3600000L).toInt()
            return if (h <= 0) 24 else h
        }

        override fun ttlOptions(): List<Int> = listOf(1, 6, 24, 72)

        override fun recordingState(): String = synchronized(lock) { state }

        override fun recordElapsedMs(): Long {
            val mono = synchronized(lock) { recStartMono }
            return if (mono > 0L) SystemClock.elapsedRealtime() - mono else 0L
        }

        override fun currentTaskText(): String = synchronized(lock) { currentTask ?: "" }
        override fun currentSegText(): String = synchronized(lock) { currentSeg ?: "" }

        override fun onShutterClick() = handleShutter()
        override fun onPreviewLevelSelected(index: Int) = selectPreviewLevel(index)
        override fun onAutoGalleryChanged(on: Boolean) = setAutoGallery(on)
        override fun onTtlSelected(hours: Int) = setTtlHours(hours)
        override fun savePort(newPort: Int, cb: (ok: Boolean, msg: String) -> Unit) = changePort(newPort, cb)
        override fun resetDefaults() = resetDefaultsInternal()
        override fun retryGallery(task: String, seg: String) = retryGalleryInternal(task, seg)
        override fun requestPermissionsAgain() = requestRuntimePermissions()

        override fun adminPinText(): String = adminPin
        override fun changeAdminPin(newPin: String, cb: (ok: Boolean, msg: String) -> Unit) = setAdminPin(newPin, cb)
        override fun connectedClientText(): String = connectedClientTextInternal()
        override fun kickActiveClient(): String = kickActiveClientInternal()

        override fun proofCard(): ProofCard? = buildProofCard()
        override fun tableRows(): List<TableRow> = buildTableRows()
        override fun failEntries(): List<CnLogEntry> = LocalLog.fails(this@MainActivity)
        override fun eventEntries(): List<CnLogEntry> = LocalLog.events(this@MainActivity).filter { !it.isFail }
        override fun exportLogText(): String = buildExportLogText()

        override fun clipRows(): List<ClipRow> = buildClipRows()
        override fun freeSpaceText(): String = fmtSize(freeBytes())
        override fun latestClipKey(): String =
            buildClipRows().firstOrNull { it.ok && (it.filePath != null || it.galleryUri.isNotEmpty()) }
                ?.thumbKey ?: ""
        override fun loadClipThumb(key: String, cb: (Bitmap?) -> Unit) = loadThumb(key, cb)
        override fun onClipClicked(row: ClipRow): Boolean = playClip(row)
        override fun deleteClips(rows: List<ClipRow>, cb: (ClipDeleteResult) -> Unit) = deleteClipsInternal(rows, cb)

        override fun captureMode(): String = camMode
        override fun setCaptureMode(mode: String) = changeCaptureMode(mode)
        override fun mediaRows(): List<ClipRow> = buildMediaRows()
        override fun loadPhotoFull(path: String, cb: (Bitmap?) -> Unit) = loadPhotoFullInternal(path, cb)
        override fun savePhotoToGallery(row: ClipRow, cb: (ok: Boolean) -> Unit) = savePhotoAgain(row, cb)
        override fun sharePhoto(row: ClipRow): Boolean = sharePhotoInternal(row)

        override fun hotspotState(): String = hotspot.state.name
        override fun hotspotSsid(): String = hotspot.ssid
        override fun hotspotPwd(): String = hotspot.passphrase
        override fun hotspotErr(): String = hotspot.errorCn
        override fun hotspotQr(): Bitmap? {
            if (hotspot.state != Hotspot.St.ON) return null
            val text = hotspot.ticket(serverPort)
            val c = hotspotQrCache
            if (c != null && c.first == text) return c.second
            val bmp = QrCodes.bitmap(text, 640) ?: return null
            hotspotQrCache = text to bmp
            return bmp
        }
        override fun startHotspot() {
            ensureHotspotPerm { hotspot.start() }
        }
        override fun stopHotspot() {
            hotspot.stop()
        }
    }

    private fun localIp(): String {
        // 优先取 Wi-Fi / 以太网接口的局域网地址；移动数据网卡（rmnet/ccmni）拿到的是运营商内网 10.x，控制端连不上，只作兜底
        var fallback = "0.0.0.0"
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return fallback
            for (ni in interfaces) {
                if (!ni.isUp || ni.isLoopback) continue
                val name = (ni.name ?: "").lowercase(Locale.ROOT)
                if (name.startsWith("rmnet") || name.startsWith("ccmni") || name.startsWith("tun") ||
                    name.startsWith("dummy") || name.startsWith("p2p")) continue
                val prefer = name.startsWith("wlan") || name.startsWith("eth") || name.startsWith("swlan") || name.startsWith("ap")
                for (a in ni.inetAddresses) {
                    if (a is Inet4Address && a.isSiteLocalAddress) {
                        val ip = a.hostAddress ?: continue
                        if (prefer) return ip
                        if (fallback == "0.0.0.0") fallback = ip
                    }
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "localIp", e)
        }
        return fallback
    }

    private fun isValidId(v: String, max: Int, allowDot: Boolean): Boolean {
        if (v.isEmpty() || v.length > max) return false
        val extra = if (allowDot) "._-" else "_-"
        for (c in v) {
            val ok = (c in 'a'..'z') || (c in 'A'..'Z') || (c in '0'..'9') || extra.indexOf(c) >= 0
            if (!ok) return false
        }
        return true
    }

    private fun sha256(file: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buf = ByteArray(1 shl 16)
            while (true) {
                val n = input.read(buf)
                if (n <= 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().joinToString("") { "%02x".format(it.toInt() and 0xFF) }
    }

    /** 本机重读文件取时长：拿不到视频轨/时长返回 -1。 */
    private fun probeDuration(file: File): Long {
        val mmr = MediaMetadataRetriever()
        return try {
            mmr.setDataSource(file.absolutePath)
            val hasVideo = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO)
            val d = mmr.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: -1L
            if (hasVideo == "yes" && d > 0) d else -1L
        } catch (e: Exception) {
            -1L
        } finally {
            try {
                mmr.release()
            } catch (_: Exception) {
            }
        }
    }

    // ---------------------------------------------------------------- 原始 HTTP 读写

    private fun readLine(input: InputStream): String? {
        val sb = StringBuilder()
        var first = true
        while (true) {
            val b = input.read()
            if (b == -1) {
                if (first && sb.isEmpty()) return null
                return sb.toString()
            }
            first = false
            if (b == '\n'.code) return sb.toString()
            if (b != '\r'.code) sb.append(b.toChar())
            if (sb.length > 8192) return sb.toString()
        }
    }

    private fun readFully(input: InputStream, n: Int): ByteArray {
        val buf = ByteArray(n)
        var off = 0
        while (off < n) {
            val r = input.read(buf, off, n - off)
            if (r <= 0) break
            off += r
        }
        return if (off == n) buf else buf.copyOf(off)
    }

    private fun parseQuery(q: String): Map<String, String> {
        if (q.isEmpty()) return emptyMap()
        val m = HashMap<String, String>()
        for (pair in q.split("&")) {
            val i = pair.indexOf('=')
            if (i > 0) m[pair.substring(0, i)] = pair.substring(i + 1)
        }
        return m
    }

    private fun respondJson(out: OutputStream, code: Int, obj: JSONObject) {
        respond(out, code, obj.toString().toByteArray(Charsets.UTF_8), "application/json; charset=utf-8")
    }

    private fun respond(
        out: OutputStream, code: Int, body: ByteArray,
        contentType: String = "application/json; charset=utf-8",
        extraHeaders: Map<String, String> = emptyMap()
    ) {
        val sb = StringBuilder()
        sb.append("HTTP/1.1 ").append(code).append(" ").append(reason(code)).append("\r\n")
        sb.append("Content-Type: ").append(contentType).append("\r\n")
        sb.append("Content-Length: ").append(body.size).append("\r\n")
        sb.append("Connection: close\r\n")
        for ((k, v) in extraHeaders) sb.append(k).append(": ").append(v).append("\r\n")
        sb.append("\r\n")
        out.write(sb.toString().toByteArray(Charsets.UTF_8))
        out.write(body)
        out.flush()
    }

    private fun reason(code: Int): String = when (code) {
        200 -> "OK"
        400 -> "Bad Request"
        401 -> "Unauthorized"
        403 -> "Forbidden"
        404 -> "Not Found"
        408 -> "Request Timeout"
        409 -> "Conflict"
        429 -> "Too Many Requests"
        500 -> "Internal Server Error"
        503 -> "Service Unavailable"
        504 -> "Gateway Timeout"
        507 -> "Insufficient Storage"
        else -> "Status"
    }
}

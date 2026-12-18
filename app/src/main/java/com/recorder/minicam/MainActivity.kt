package com.recorder.minicam

import android.Manifest
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.media.MediaMetadataRetriever
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.StatFs
import android.os.SystemClock
import android.util.Log
import android.util.Size
import android.view.Gravity
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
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
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * MiniCam 0.2.0 —— 拍摄端最小程序：CameraX 录像 + 局域网 HTTP 控制 + 回执。
 * 契约见 01_拍摄端接口契约_v0.1.md；字段以契约 v1.0 冻结结果为准。
 * 注意：本文件是起步骨架，未在真机编译验证，首次编译报错按 04_最小拍摄端/接入与配置说明.md 排查。
 */
class MainActivity : ComponentActivity() {

    companion object {
        private const val TAG = "MiniCam"
        private const val APP_VERSION = "0.2.0"
        private const val IFACE_VERSION = "1.0"
        private const val RECEIPT_SCHEMA = "recorder-receipt/1.0"
        private const val PORT = 8765
        private const val STORAGE_LOW_BYTES = 500L * 1024 * 1024
    }

    private lateinit var previewView: PreviewView
    private lateinit var statusView: TextView

    private var cameraProvider: ProcessCameraProvider? = null
    private var recorder: Recorder? = null
    private var videoCapture: VideoCapture<Recorder>? = null
    private var recording: Recording? = null

    private val analysisExecutor = Executors.newSingleThreadExecutor()
    private val verifyExecutor = Executors.newSingleThreadExecutor()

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

    // ---- 预览帧（单写者=分析线程；nv21 最后写，作为发布标志）----
    @Volatile private var previewNv21: ByteArray? = null
    @Volatile private var previewW = 0
    @Volatile private var previewH = 0
    @Volatile private var previewTsMono = 0L
    @Volatile private var previewTsEpoch = 0L
    @Volatile private var previewSeq = 0

    // ---- 预览方向（竖拍/横拍自适应）：重力传感器判断手机姿态 ----
    @Volatile private var previewBaseRot = -1      // CameraX 基准角：手机竖拿正立时原始缓冲要顺时针转多少度
    @Volatile private var previewDeviceRot = 0     // 手机姿态带来的额外顺时针旋转（0/90/180/270）
    private var gravitySensorManager: SensorManager? = null
    private var gravityListener: SensorEventListener? = null
    private var pendingRotation = 0
    private var pendingRotationSince = 0L

    private val appStartId: String = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())

    private val permissionLauncher = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        logEvent("PERMISSION_RESULT", detail = JSONObject().put("camera", granted))
        if (granted) bindCamera()
        refreshUi()
    }

    // ---------------------------------------------------------------- 生命周期

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        previewView = PreviewView(this)
        root.addView(previewView, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
        statusView = TextView(this).apply {
            textSize = 14f
            setTextColor(Color.parseColor("#FF111111"))
            setPadding(24, 16, 24, 24)
            gravity = Gravity.START
        }
        root.addView(statusView, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT))
        setContentView(root)

        loadLastReceipt()
        recoverCheck()
        startServer()
        registerGravityListener()

        if (hasCameraPermission()) bindCamera() else permissionLauncher.launch(Manifest.permission.CAMERA)
        refreshUi()
    }

    override fun onDestroy() {
        unregisterGravityListener()
        super.onDestroy()
        analysisExecutor.shutdown()
        verifyExecutor.shutdown()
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

    private fun bindCamera() {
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
                                    Size(640, 360),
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

                provider.unbindAll()
                provider.bindToLifecycle(this, CameraSelector.DEFAULT_BACK_CAMERA, preview, vc, analysis)
                logEvent("CAMERA_BOUND", detail = JSONObject().put("camera", "back"))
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

            persistReceipt(receipt)
            synchronized(lock) {
                state = if (success) "DONE" else "FAILED"
                lastReceipt = receipt
                finalLatch?.countDown()
                startLatch?.countDown()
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
            previewW = w
            previewH = h
            previewTsMono = tsMono
            previewTsEpoch = tsEpoch
            previewSeq += 1
            // CameraX 给的基准角：竖拿正立时原始缓冲需顺时针转多少度（应用锁竖屏，绑定后基本不变）
            val rot = ((image.imageInfo.rotationDegrees % 360) + 360) % 360
            if (rot % 90 == 0) previewBaseRot = rot
            previewNv21 = nv21          // 最后写，作为发布标志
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
        Thread {
            try {
                val ss = ServerSocket(PORT)
                Log.i(TAG, "HTTP listening on $PORT")
                logEvent("HTTP_LISTEN", detail = JSONObject().put("port", PORT).put("ip", localIp()))
                while (true) {
                    val socket = ss.accept()
                    Thread { handleClient(socket) }.start()
                }
            } catch (e: Exception) {
                Log.e(TAG, "server", e)
                logEvent("HTTP_SERVER_ERROR", detail = JSONObject().put("error", e.toString()))
            }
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
                while (true) {
                    val line = readLine(input) ?: break
                    if (line.isEmpty()) break
                    val idx = line.indexOf(':')
                    if (idx > 0) {
                        val k = line.substring(0, idx).trim().lowercase(Locale.US)
                        val v = line.substring(idx + 1).trim()
                        if (k == "content-length") contentLength = v.toIntOrNull() ?: 0
                    }
                }
                val body = if (contentLength > 0) readFully(input, contentLength) else ByteArray(0)
                route(method, fullPath, body, output)
            }
        } catch (e: Exception) {
            Log.w(TAG, "handleClient", e)
        }
    }

    private fun route(method: String, fullPath: String, body: ByteArray, out: OutputStream) {
        val qIdx = fullPath.indexOf('?')
        val path = if (qIdx >= 0) fullPath.substring(0, qIdx) else fullPath
        val query = if (qIdx >= 0) parseQuery(fullPath.substring(qIdx + 1)) else emptyMap()
        logEvent("HTTP_RECV", detail = JSONObject().put("method", method).put("path", path))
        when {
            method == "GET" && path == "/v1/health" -> respondJson(out, 200, buildHealth())
            method == "GET" && path == "/v1/status" -> respondJson(out, 200, buildStatus())
            method == "GET" && path == "/v1/preview.jpg" -> handlePreview(out)
            method == "GET" && path == "/v1/file" -> handleFileGet(query, out)
            method == "GET" && path == "/v1/events" -> handleEvents(query, out)
            method == "POST" && path == "/v1/record/start" -> handleStart(body, out)
            method == "POST" && path == "/v1/record/stop" -> handleStop(body, out)
            else -> respondJson(out, 404, JSONObject().put("accepted", false).put("fail_reason", "NOT_FOUND"))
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
        o.put("camera", JSONObject()
            .put("id", "0")
            .put("facing", "back")
            .put("bound", recorder != null && videoCapture != null)
            .put("preview", "${previewW}x${previewH}")
            .put("preview_rotation", previewTotalRotation()))
        o.put("permission", JSONObject().put("camera", hasCameraPermission()).put("audio", "not_requested"))
        o.put("state", synchronized(lock) { state })
        o.put("ip", localIp())
        o.put("port", PORT)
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
        val nv = previewNv21
        if (nv == null) {
            respondJson(out, 503, JSONObject().put("fail_reason", "NO_PREVIEW").put("state", synchronized(lock) { state }))
            return
        }
        val w = previewW
        val h = previewH
        val jpeg: ByteArray
        try {
            val baos = ByteArrayOutputStream()
            val yuv = YuvImage(nv, ImageFormat.NV21, w, h, null)
            yuv.compressToJpeg(Rect(0, 0, w, h), 60, baos)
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
            "X-Frame-Mono-Ms" to previewTsMono.toString(),
            "X-Frame-Epoch-Ms" to previewTsEpoch.toString(),
            "X-Frame-Width" to w.toString(),
            "X-Frame-Height" to h.toString(),
            "X-Frame-Seq" to previewSeq.toString(),
            "X-Frame-Rotation" to previewTotalRotation().toString()
        ))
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
            respondJson(out, 400, reject(requestId.ifEmpty { null }, taskId.ifEmpty { null }, segmentId.ifEmpty { null }, "INVALID_ARG"))
            return
        }

        synchronized(cmdLock) {
            val idem = synchronized(lock) { processed[requestId] }
            if (idem != null) {
                logEvent("START_IDEMPOTENT", requestId, taskId, segmentId)
                respondJson(out, 200, idem)
                return
            }
            val st = synchronized(lock) { state }
            if (st == "STARTING" || st == "RECORDING" || st == "FINALIZING") {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "ALREADY_RECORDING"))
                respondJson(out, 409, reject(requestId, taskId, segmentId, "ALREADY_RECORDING"))
                return
            }
            if (!hasCameraPermission()) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "PERMISSION_DENIED"))
                respondJson(out, 403, reject(requestId, taskId, segmentId, "PERMISSION_DENIED"))
                return
            }
            val rec = recorder
            if (rec == null || videoCapture == null) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "CAMERA_NOT_BOUND"))
                respondJson(out, 503, reject(requestId, taskId, segmentId, "CAMERA_NOT_BOUND"))
                return
            }
            val free = freeBytes()
            if (free in 1 until STORAGE_LOW_BYTES) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "STORAGE_LOW"))
                respondJson(out, 507, reject(requestId, taskId, segmentId, "STORAGE_LOW").put("storage_free_bytes", free))
                return
            }
            val clipDir = File(File(getExternalFilesDir(Environment.DIRECTORY_MOVIES) ?: filesDir, "clips"), taskId)
            if (!clipDir.exists() && !clipDir.mkdirs()) {
                respondJson(out, 500, reject(requestId, taskId, segmentId, "INTERNAL").put("detail", "mkdir failed"))
                return
            }
            val clipFile = File(clipDir, "$segmentId.mp4")
            if (clipFile.exists()) {
                logEvent("START_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "SEGMENT_EXISTS"))
                respondJson(out, 409, reject(requestId, taskId, segmentId, "SEGMENT_EXISTS"))
                return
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

            try {
                val outputOptions = FileOutputOptions.Builder(clipFile).build()
                val pending = rec.prepareRecording(applicationContext, outputOptions)
                runOnUiThread {
                    try {
                        recording = pending.start(ContextCompat.getMainExecutor(this)) { event ->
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
                val resp = startReceipt(requestId, taskId, segmentId, maxDurationMs, precondition, recvEpoch, recvMono)
                remember(requestId, resp)
                logEvent("RESP_SENT", requestId, taskId, segmentId, JSONObject().put("type", "start").put("state", "RECORDING"))
                respondJson(out, 200, resp)
            } else if (curState == "FAILED") {
                val reason = synchronized(lock) { lastReceipt?.optString("fail_reason", "START_FAILED") } ?: "START_FAILED"
                respondJson(out, 500, reject(requestId, taskId, segmentId, reason))
            } else {
                // 没等到 Start：不回成功，让计算端查 /status 对账
                val resp = reject(requestId, taskId, segmentId, "START_TIMEOUT")
                remember(requestId, resp)
                respondJson(out, 503, resp)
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

        synchronized(cmdLock) {
            val idem = synchronized(lock) { processed[requestId] }
            if (idem != null) {
                logEvent("STOP_IDEMPOTENT", requestId, taskId, segmentId)
                respondJson(out, 200, idem)
                return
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
                    respondJson(out, 200, copy)
                } else {
                    respondJson(out, 504, reject(requestId, taskId.ifEmpty { null }, segmentId.ifEmpty { null }, "FINALIZE_TIMEOUT"))
                }
                return
            }
            if (st != "RECORDING") {
                logEvent("STOP_REJECTED", requestId, taskId, segmentId, JSONObject().put("fail_reason", "NOT_RECORDING"))
                respondJson(out, 409, reject(requestId, taskId.ifEmpty { null }, segmentId.ifEmpty { null }, "NOT_RECORDING"))
                return
            }
            val latch = CountDownLatch(1)
            val stopMono = SystemClock.elapsedRealtime()
            synchronized(lock) {
                state = "FINALIZING"
                stopRequestId = requestId
                stopRecvMono = stopMono
                finalLatch = latch
            }
            logEvent("STOP_ACCEPTED", requestId, taskId, segmentId, JSONObject().put("stop_recv_mono_ms", stopMono))
            val rec = recording
            if (rec == null) {
                synchronized(lock) {
                    state = "FAILED"
                    finalLatch?.countDown()
                }
                respondJson(out, 500, reject(requestId, taskId, segmentId, "UNKNOWN").put("detail", "recording is null"))
                return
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
                    logEvent("RESP_SENT", requestId, taskId, segmentId, JSONObject()
                        .put("type", "stop").put("state", receipt.optString("state")))
                    respondJson(out, 200, receipt)
                } else {
                    respondJson(out, 500, reject(requestId, taskId, segmentId, "UNKNOWN"))
                }
            } else {
                respondJson(out, 504, reject(requestId, taskId, segmentId, "FINALIZE_TIMEOUT"))
            }
        }
    }

    private fun handleFileGet(query: Map<String, String>, out: OutputStream) {
        val taskId = query["task_id"] ?: ""
        val segmentId = query["segment_id"] ?: ""
        if (!isValidId(taskId, 40, false) || !isValidId(segmentId, 16, false)) {
            respondJson(out, 400, JSONObject().put("fail_reason", "INVALID_ARG"))
            return
        }
        val f = File(File(File(getExternalFilesDir(Environment.DIRECTORY_MOVIES) ?: filesDir, "clips"), taskId), "$segmentId.mp4")
        if (!f.isFile) {
            respondJson(out, 404, JSONObject().put("fail_reason", "SEGMENT_NOT_FOUND"))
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

    // ---------------------------------------------------------------- 回执 / 工具

    private fun startReceipt(
        requestId: String, taskId: String, segmentId: String, maxDurationMs: Long,
        precondition: JSONObject?, recvEpoch: Long, recvMono: Long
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

    private fun refreshUi() {
        val st = synchronized(lock) { state }
        val task = synchronized(lock) { currentTask ?: "-" }
        val seg = synchronized(lock) { currentSeg ?: "-" }
        statusView.text = "MiniCam $APP_VERSION  接口 $IFACE_VERSION\n" +
            "IP:${localIp()}  端口:$PORT\n" +
            "状态:$st  相机权限:${if (hasCameraPermission()) "已授" else "未授"}\n" +
            "task:$task  segment:$seg\n" +
            "保持本页前台、屏幕常亮；启停只由计算端发起"
    }

    private fun freeBytes(): Long = try {
        StatFs(filesDir.absolutePath).availableBytes
    } catch (e: Exception) {
        -1L
    }

    private fun localIp(): String {
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return "0.0.0.0"
            for (ni in interfaces) {
                if (!ni.isUp || ni.isLoopback) continue
                for (a in ni.inetAddresses) {
                    if (a is Inet4Address && a.isSiteLocalAddress) return a.hostAddress ?: "0.0.0.0"
                }
            }
        } catch (e: Exception) {
            Log.w(TAG, "localIp", e)
        }
        return "0.0.0.0"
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
        403 -> "Forbidden"
        404 -> "Not Found"
        409 -> "Conflict"
        500 -> "Internal Server Error"
        503 -> "Service Unavailable"
        504 -> "Gateway Timeout"
        507 -> "Insufficient Storage"
        else -> "Status"
    }
}

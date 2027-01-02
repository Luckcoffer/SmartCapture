package com.recorder.minicamcontrol

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Typeface
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.MessageDigest

/** 预览清晰度档位：id 是接口标识，name 中文名，w×h 分析流目标分辨率，quality JPEG 质量 */
data class PreviewLevel(val id: String, val name: String, val w: Int, val h: Int, val quality: Int, val note: String)

val PREVIEW_LEVELS = listOf(
    PreviewLevel("smooth", "流畅", 480, 360, 50, "信号弱、距离远时用，最省流量、帧率最稳"),
    PreviewLevel("standard", "标准", 640, 360, 60, "默认，日常使用"),
    PreviewLevel("hd", "高清", 1280, 720, 72, "信号好时想看清更多细节"),
    PreviewLevel("ultra", "超清", 1920, 1080, 82, "演示、对焦时短时使用；实际分辨率以手机相机支持为准")
)

fun previewLevelById(id: String): PreviewLevel =
    PREVIEW_LEVELS.firstOrNull { it.id == id } ?: PREVIEW_LEVELS[1]

/** 一帧预览：JPEG 字节 + 手机端响应头里的元数据 */
data class Frame(
    val jpeg: ByteArray,
    val seq: Int,
    val monoMs: Long,
    val epochMs: Long,
    val w: Int,
    val h: Int,
    val rot: Int
)

/** 拍摄端 /v1/clips 返回的一段片段（只读元数据；文件本身要点「下载」才到本机） */
data class RemoteClip(
    val task: String,
    val seg: String,
    val playable: Boolean,
    val failReason: String,
    val durationMs: Long,
    val sizeBytes: Long,
    val sha256: String,
    val finalizedEpochMs: Long,
    val gallerySaved: Boolean,
    val galleryRelPath: String,
    val galleryErr: String
)

fun parseRemoteClip(o: JSONObject): RemoteClip = RemoteClip(
    task = o.s("task_id"),
    seg = o.s("segment_id"),
    playable = o.optBoolean("playable", false),
    failReason = o.s("fail_reason"),
    durationMs = o.l("duration_ms", -1L),
    sizeBytes = o.l("size_bytes", 0L),
    sha256 = o.s("sha256").lowercase(),
    finalizedEpochMs = o.l("finalized_epoch_ms", 0L),
    gallerySaved = o.optBoolean("gallery_saved", false),
    galleryRelPath = o.s("gallery_relative_path"),
    galleryErr = o.s("gallery_error")
)

/** 拍摄端 /v1/photos 返回的一张照片（远程查看用；原图/缩略图按名字再取） */
data class RemotePhoto(
    val name: String,
    val width: Int,
    val height: Int,
    val sizeBytes: Long,
    val epochMs: Long,
    val gallerySaved: Boolean,
    val galleryRelPath: String,
    val galleryErr: String,
    val exists: Boolean,
    val canRead: Boolean
)

fun parseRemotePhoto(o: JSONObject): RemotePhoto = RemotePhoto(
    name = o.s("name"),
    width = o.i("width"),
    height = o.i("height"),
    sizeBytes = o.l("size_bytes", 0L),
    epochMs = o.l("epoch_ms", 0L),
    gallerySaved = o.optBoolean("gallery_saved", false),
    galleryRelPath = o.s("gallery_relative_path"),
    galleryErr = o.s("gallery_error"),
    exists = o.optBoolean("exists", true),
    canRead = o.optBoolean("can_read", true)
)

/** 拍摄端抽象：HttpBackend 连真实手机，SimBackend 是内置演示设备 */
interface Backend {
    val label: String
    val isDemo: Boolean
    fun health(): JSONObject?
    fun status(): JSONObject?
    fun preview(): Frame?
    fun start(json: JSONObject): Pair<Int, JSONObject?>
    fun stop(json: JSONObject): Pair<Int, JSONObject?>
    fun file(task: String, seg: String): Pair<Int, ByteArray>
    fun events(tail: Int): String

    /** 读取拍摄端已录片段列表（GET /v1/clips）：返回 (HTTP 码, JSON) */
    fun clips(): Pair<Int, JSONObject?>

    /** 切换拍摄端预览清晰度档位（smooth / standard / hd / ultra） */
    fun previewConfig(level: String): Pair<Int, JSONObject?>

    /** 请拍摄端把某段录制重新发布到它自己的相册 */
    fun gallerySave(task: String, seg: String): Pair<Int, JSONObject?>

    /** 读取拍摄端拍过的照片列表（GET /v1/photos）：(HTTP 码, JSON) */
    fun photos(): Pair<Int, JSONObject?>

    /** 请拍摄端远程拍一张（POST /v1/photo/capture），等它拍完返回照片信息；超时按 20 秒算 */
    fun photoCapture(requestId: String): Pair<Int, JSONObject?>

    /** 取拍摄端某张照片的原图（thumb=false）或缩略图（thumb=true）：(HTTP 码, JPEG 字节) */
    fun photoFile(name: String, thumb: Boolean): Pair<Int, ByteArray>

    /** 最近一次网络失败的中文原因（成功时为空） */
    fun lastError(): String = ""

    /** 是否已通过验证（拿到会话令牌）；没有令牌时轮询线程不发请求 */
    val authorized: Boolean get() = true

    /** 最近一次被拒（401）的原因码：SESSION_REPLACED（被新设备接管）/ AUTH_REQUIRED（需要重新验证）/ ""（正常） */
    fun lastAuthError(): String = ""

    /** 输入拍摄端管理员密码验证：返回 (HTTP 码, JSON)；网络失败返回 0 to null（原因见 lastError） */
    fun login(password: String, device: JSONObject): Pair<Int, JSONObject?>

    /** 主动断开（只下线自己），失败忽略 */
    fun logout() {}
}

/* ---------- org.json 安全取值 ---------- */

fun JSONObject.s(k: String): String = if (isNull(k)) "" else optString(k, "")
fun JSONObject.i(k: String, d: Int = 0): Int = if (isNull(k)) d else optInt(k, d)
fun JSONObject.l(k: String, d: Long = 0): Long = if (isNull(k)) d else optLong(k, d)
fun JSONObject.o(k: String): JSONObject? = optJSONObject(k)

fun GB(bytes: Long): String = String.format(java.util.Locale.US, "%.1f GB", bytes / 1024.0 / 1024.0 / 1024.0)
fun MB(bytes: Long): String = String.format(java.util.Locale.US, "%.2f MB", bytes / 1048576.0)
fun clockMs(ms: Long): String = String.format(java.util.Locale.US, "%02d:%02d.%d", ms / 60000, (ms / 1000) % 60, (ms / 100) % 10)

fun sha256Hex(data: ByteArray): String {
    val d = MessageDigest.getInstance("SHA-256").digest(data)
    val sb = StringBuilder(d.size * 2)
    for (b in d) sb.append(String.format(java.util.Locale.US, "%02x", b))
    return sb.toString()
}

private fun readAll(ins: InputStream?): ByteArray {
    if (ins == null) return ByteArray(0)
    return ins.use { it.readBytes() }
}

/* ---------- 真实 HTTP 客户端 ---------- */

class HttpBackend(host: String, port: Int) : Backend {
    override val label: String = "$host:$port"
    override val isDemo: Boolean = false
    private val base = "http://$host:$port"

    @Volatile
    private var err = ""

    @Volatile
    private var token = ""

    @Volatile
    private var auth = ""

    override fun lastError(): String = err

    override val authorized: Boolean get() = token.isNotEmpty()

    override fun lastAuthError(): String = auth

    /** 收到 401 记下原因码（被接管 / 需要验证）；成功响应清掉 */
    private fun noteAuth(code: Int, data: ByteArray) {
        if (code == 401) {
            val fr = try {
                JSONObject(String(data, Charsets.UTF_8)).optString("fail_reason", "")
            } catch (e: Exception) {
                ""
            }
            auth = fr.ifEmpty { "AUTH_REQUIRED" }
        } else if (code in 200..299) {
            auth = ""
        }
    }

    private fun fail(e: Throwable): String {
        err = errorText(e)
        return err
    }

    private fun errorText(e: Throwable): String {
        val m = (e.message ?: "").lowercase()
        return when {
            e is java.net.SocketTimeoutException -> "连接超时（拍摄端没开、不在同一网络，或被系统拦截）"
            e is java.net.ConnectException && m.contains("refused") -> "连接被拒绝（拍摄端没启动或端口不对）"
            e is java.net.ConnectException -> "无法连接（$m）"
            e is java.net.UnknownHostException -> "地址无法解析（$m）"
            e is java.net.NoRouteToHostException -> "网络不可达（两台手机不在同一网络？）"
            e is SecurityException || m.contains("permission") || m.contains("eperm") -> "系统未允许访问局域网（需要「附近的设备」权限）"
            e is java.io.InterruptedIOException -> "连接超时"
            else -> e.javaClass.simpleName + (if (m.isNotEmpty()) "：$m" else "")
        }
    }

    private fun open(path: String, method: String, timeoutMs: Int): HttpURLConnection {
        val c = URL(base + path).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 3000
        c.readTimeout = timeoutMs
        c.instanceFollowRedirects = false
        c.useCaches = false
        val t = token
        if (t.isNotEmpty()) c.setRequestProperty("X-Session-Token", t)
        return c
    }

    private fun get(path: String, timeoutMs: Int): Triple<Int, Map<String, String>, ByteArray> {
        val c = open(path, "GET", timeoutMs)
        val code = c.responseCode
        err = ""
        val data = readAll(if (code in 200..299) c.inputStream else c.errorStream)
        noteAuth(code, data)
        val h = HashMap<String, String>()
        for (e in c.headerFields) {
            val k = e.key ?: continue
            h[k.lowercase()] = e.value.joinToString(",")
        }
        return Triple(code, h, data)
    }

    private fun postJson(path: String, body: JSONObject?, timeoutMs: Int = 8000): Pair<Int, JSONObject?> {
        val c = open(path, "POST", timeoutMs)
        c.doOutput = true
        c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
        val bytes = (body ?: JSONObject()).toString().toByteArray(Charsets.UTF_8)
        c.setFixedLengthStreamingMode(bytes.size)
        c.outputStream.use { it.write(bytes) }
        val code = c.responseCode
        err = ""
        val data = readAll(if (code in 200..299) c.inputStream else c.errorStream)
        noteAuth(code, data)
        val obj = try {
            JSONObject(String(data, Charsets.UTF_8))
        } catch (e: Exception) {
            null
        }
        return code to obj
    }

    /** 提交管理员密码：密码正确拍摄端立刻签发令牌并替换旧会话（授权确认已经在本机点过【允许】） */
    override fun login(password: String, device: JSONObject): Pair<Int, JSONObject?> {
        return try {
            val c = open("/v1/auth/login", "POST", 8000)
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val payload = JSONObject().put("password", password).put("device", device)
            val bytes = payload.toString().toByteArray(Charsets.UTF_8)
            c.setFixedLengthStreamingMode(bytes.size)
            c.outputStream.use { it.write(bytes) }
            val code = c.responseCode
            err = ""
            val data = readAll(if (code in 200..299) c.inputStream else c.errorStream)
            val obj = try {
                JSONObject(String(data, Charsets.UTF_8))
            } catch (e: Exception) {
                null
            }
            if (code == 200 && obj != null && obj.optBoolean("accepted", false)) {
                token = obj.optString("token", "")
                auth = ""
            }
            code to obj
        } catch (e: Exception) {
            fail(e)
            0 to null
        }
    }

    override fun logout() {
        val t = token
        token = ""
        auth = ""
        if (t.isEmpty()) return
        try {
            val c = URL(base + "/v1/auth/logout").openConnection() as HttpURLConnection
            c.requestMethod = "POST"
            c.connectTimeout = 2000
            c.readTimeout = 2000
            c.setRequestProperty("X-Session-Token", t)
            c.doOutput = true
            c.setFixedLengthStreamingMode(0)
            c.outputStream.use { }
            c.responseCode
        } catch (_: Exception) {
        }
    }

    override fun health(): JSONObject? = try {
        val (code, _, data) = get("/v1/health", 3000)
        if (code == 200) JSONObject(String(data, Charsets.UTF_8)) else null
    } catch (e: Exception) {
        fail(e)
        null
    }

    override fun status(): JSONObject? = try {
        val (code, _, data) = get("/v1/status", 3000)
        if (code == 200) JSONObject(String(data, Charsets.UTF_8)) else null
    } catch (e: Exception) {
        fail(e)
        null
    }

    override fun preview(): Frame? = try {
        val (code, h, data) = get("/v1/preview.jpg", 4000)
        if (code == 200 && data.isNotEmpty()) {
            Frame(
                jpeg = data,
                seq = h["x-frame-seq"]?.trim()?.toIntOrNull() ?: 0,
                monoMs = h["x-frame-mono-ms"]?.trim()?.toLongOrNull() ?: 0L,
                epochMs = h["x-frame-epoch-ms"]?.trim()?.toLongOrNull() ?: 0L,
                w = h["x-frame-width"]?.trim()?.toIntOrNull() ?: 0,
                h = h["x-frame-height"]?.trim()?.toIntOrNull() ?: 0,
                rot = (h["x-frame-rotation"]?.trim()?.toIntOrNull() ?: 0).let { ((it % 360) + 360) % 360 }
            )
        } else null
    } catch (e: Exception) {
        fail(e)
        null
    }

    override fun start(json: JSONObject): Pair<Int, JSONObject?> = try {
        postJson("/v1/record/start", json)
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun stop(json: JSONObject): Pair<Int, JSONObject?> = try {
        postJson("/v1/record/stop", json)
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun file(task: String, seg: String): Pair<Int, ByteArray> = try {
        val q = "task_id=" + URLEncoder.encode(task, "UTF-8") + "&segment_id=" + URLEncoder.encode(seg, "UTF-8")
        val (code, _, data) = get("/v1/file?$q", 90000)
        code to data
    } catch (e: Exception) {
        fail(e)
        0 to ByteArray(0)
    }

    override fun events(tail: Int): String = try {
        val (code, _, data) = get("/v1/events?tail=$tail", 5000)
        if (code == 200) String(data, Charsets.UTF_8) else ""
    } catch (e: Exception) {
        fail(e)
        ""
    }

    override fun previewConfig(level: String): Pair<Int, JSONObject?> = try {
        postJson("/v1/preview/config", JSONObject().put("level", level))
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun gallerySave(task: String, seg: String): Pair<Int, JSONObject?> = try {
        postJson("/v1/gallery/save", JSONObject().put("task_id", task).put("segment_id", seg))
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun clips(): Pair<Int, JSONObject?> = try {
        val (code, _, data) = get("/v1/clips", 6000)
        val obj = if (code == 200) {
            try {
                JSONObject(String(data, Charsets.UTF_8))
            } catch (e: Exception) {
                null
            }
        } else null
        code to obj
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun photos(): Pair<Int, JSONObject?> = try {
        val (code, _, data) = get("/v1/photos", 6000)
        val obj = if (code == 200) {
            try {
                JSONObject(String(data, Charsets.UTF_8))
            } catch (e: Exception) {
                null
            }
        } else null
        code to obj
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun photoCapture(requestId: String): Pair<Int, JSONObject?> = try {
        postJson("/v1/photo/capture", JSONObject().put("request_id", requestId), 20000)
    } catch (e: Exception) {
        fail(e)
        0 to null
    }

    override fun photoFile(name: String, thumb: Boolean): Pair<Int, ByteArray> = try {
        val q = "name=" + URLEncoder.encode(name, "UTF-8") + (if (thumb) "&thumb=1" else "")
        val (code, _, data) = get("/v1/photo/file?$q", 30000)
        code to data
    } catch (e: Exception) {
        fail(e)
        0 to ByteArray(0)
    }
}

/* ---------- 内置模拟设备（演示模式） ---------- */

private val STATE_CN = mapOf(
    "IDLE" to "空闲", "STARTING" to "启动中", "RECORDING" to "录制中",
    "FINALIZING" to "收尾中", "DONE" to "已完成", "FAILED" to "失败"
)
private val TASK_RE = Regex("^[A-Za-z0-9_-]{1,40}$")
private val SEG_RE = Regex("^[A-Za-z0-9_-]{1,16}$")

fun stateCn(s: String): String = STATE_CN[s] ?: s

class SimBackend : Backend {
    override val label: String = "模拟设备（演示）"
    override val isDemo: Boolean = true
    @Volatile private var simAuthed = false
    override val authorized: Boolean get() = simAuthed
    override fun lastAuthError(): String = ""
    private val lock = Any()
    private var state = "IDLE"
    private var curTask: String? = null
    private var curSeg: String? = null
    private var curReq: String? = null
    private var curStartMono = 0L
    private var curMaxMs = 20000
    private var curStartEpoch = 0L
    private var lastReceipt: JSONObject? = null
    private var frameSeq = 0
    private var simPreviewLevel = "standard"
    private val processed = HashMap<String, JSONObject>()
    private val files = LinkedHashMap<Pair<String, String>, Pair<ByteArray, JSONObject>>()
    private val events = ArrayList<JSONObject>()
    private var evSeq = 0
    private val storageFree = 96L * 1024 * 1024 * 1024
    private val appInfo: JSONObject get() = JSONObject().put("version", "0.3.0").put("interface_version", "1.0").put("receipt_schema", "recorder-receipt/1.0")

    private class SimPhoto(val name: String, val w: Int, val h: Int, val epochMs: Long, val jpeg: ByteArray, val thumb: ByteArray)
    private val simPhotos = ArrayList<SimPhoto>()

    init {
        // 预置两段演示片段，片段页打开就能看到「下载 → 播放」的流程
        seedClip("DEMO_1218_2030", "seg_02", 8400, 560 * 1024)
        seedClip("DEMO_1218_2030", "seg_01", 11200, 720 * 1024)
        // 预置 3 张演示照片，拍照页打开就能看到照片墙与全屏看图
        seedPhoto(epoch() - 2_700_000L, 1)
        seedPhoto(epoch() - 1_500_000L, 2)
        seedPhoto(epoch() - 420_000L, 3)
    }

    private fun seedPhoto(ms: Long, seq: Int) {
        val name = "IMG_" + java.text.SimpleDateFormat("yyyyMMdd-HHmmss", java.util.Locale.US).format(java.util.Date(ms)) + ".jpg"
        val jpeg = makeDemoPhoto(seq)
        simPhotos.add(0, SimPhoto(name, 960, 720, ms, jpeg, scaleJpegTo(jpeg, 320)))
    }

    private fun scaleJpegTo(jpeg: ByteArray, targetW: Int): ByteArray {
        return try {
            val b = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: return jpeg
            val w = minOf(targetW, b.width)
            val h = maxOf(1, (w.toFloat() * b.height / b.width).toInt())
            val s = Bitmap.createScaledBitmap(b, w, h, true)
            if (s !== b) b.recycle()
            val out = ByteArrayOutputStream()
            s.compress(Bitmap.CompressFormat.JPEG, 78, out)
            s.recycle()
            out.toByteArray()
        } catch (e: Exception) {
            jpeg
        }
    }

    /** 演示照片：渐变天空 + 太阳 + 山峦 + 水印文字（明确标注非真机拍摄） */
    private fun makeDemoPhoto(seq: Int): ByteArray {
        val w = 960
        val h = 720
        val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        val cv = Canvas(bmp)
        val p = Paint(Paint.ANTI_ALIAS_FLAG)
        val palettes = listOf(
            intArrayOf(Color.parseColor("#16264A"), Color.parseColor("#4F7DBF"), Color.parseColor("#F2C14E")),
            intArrayOf(Color.parseColor("#241A3D"), Color.parseColor("#8B5CF6"), Color.parseColor("#FB923C")),
            intArrayOf(Color.parseColor("#0E2E2A"), Color.parseColor("#14B8A6"), Color.parseColor("#FDE68A")),
            intArrayOf(Color.parseColor("#3A1A22"), Color.parseColor("#EF4444"), Color.parseColor("#FCD34D"))
        )
        val pal = palettes[(seq - 1) % palettes.size]
        p.shader = LinearGradient(0f, 0f, 0f, h.toFloat(), pal[0], pal[1], android.graphics.Shader.TileMode.CLAMP)
        cv.drawRect(0f, 0f, w.toFloat(), h.toFloat(), p)
        p.shader = null
        // 太阳
        p.color = pal[2]
        cv.drawCircle(w * 0.68f, h * 0.42f, 74f, p)
        // 远近两层山
        p.color = Color.argb(150, 8, 12, 22)
        val far = Path().apply {
            moveTo(0f, h * 0.72f)
            lineTo(w * 0.22f, h * 0.52f)
            lineTo(w * 0.42f, h * 0.7f)
            lineTo(w * 0.62f, h * 0.47f)
            lineTo(w * 0.82f, h * 0.68f)
            lineTo(w.toFloat(), h * 0.56f)
            lineTo(w.toFloat(), h.toFloat())
            lineTo(0f, h.toFloat())
            close()
        }
        cv.drawPath(far, p)
        p.color = Color.argb(210, 5, 8, 14)
        val near = Path().apply {
            moveTo(0f, h * 0.86f)
            lineTo(w * 0.28f, h * 0.68f)
            lineTo(w * 0.52f, h * 0.84f)
            lineTo(w * 0.74f, h * 0.66f)
            lineTo(w.toFloat(), h * 0.82f)
            lineTo(w.toFloat(), h.toFloat())
            lineTo(0f, h.toFloat())
            close()
        }
        cv.drawPath(near, p)
        // 文字水印
        p.color = Color.argb(235, 255, 255, 255)
        p.textSize = 44f
        p.typeface = Typeface.DEFAULT_BOLD
        cv.drawText("演示照片 #$seq", 44f, 84f, p)
        p.color = Color.argb(190, 255, 255, 255)
        p.textSize = 26f
        p.typeface = Typeface.DEFAULT
        cv.drawText("模拟设备 · 非真机拍摄", 46f, 126f, p)
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, 86, out)
        bmp.recycle()
        return out.toByteArray()
    }

    override fun login(password: String, device: JSONObject): Pair<Int, JSONObject?> {
        if (password != "123456") {
            return 401 to JSONObject().put("accepted", false).put("fail_reason", "WRONG_PASSWORD")
                .put("error_text", "管理员密码不对").put("attempts_left", 4)
        }
        simAuthed = true
        return 200 to JSONObject().put("accepted", true).put("token", "sim-demo-token")
            .put("replaced", JSONObject.NULL)
            .put("client", JSONObject().put("name", device.s("name")).put("type", device.s("type")))
            .put("device", JSONObject().put("brand", "Demo").put("model", "模拟设备"))
            .put("single_session", true)
    }

    override fun logout() {
        simAuthed = false
    }

    private fun seedClip(task: String, seg: String, durMs: Int, bytes: Int) {
        val data = makeClip(durMs, bytes)
        val fo = JSONObject().put("name", "$seg.mp4").put("dir", "clips/$task")
            .put("size_bytes", data.size).put("sha256", sha256Hex(data)).put("duration_ms", durMs.toLong())
            .put("decodable", true).put("mtime_epoch_ms", epoch())
        files[task to seg] = data to fo
    }

    private fun mono(): Long = System.nanoTime() / 1_000_000
    private fun epoch(): Long = System.currentTimeMillis()

    private fun event(type: String, rid: String? = null, task: String? = null, seg: String? = null, detail: JSONObject? = null) {
        evSeq++
        events.add(
            JSONObject().put("seq", evSeq).put("mono_ms", mono()).put("epoch_ms", epoch())
                .put("type", type).put("request_id", rid ?: JSONObject.NULL)
                .put("task_id", task ?: JSONObject.NULL).put("segment_id", seg ?: JSONObject.NULL)
                .put("detail", detail ?: JSONObject())
        )
        if (events.size > 600) events.subList(0, events.size - 600).clear()
    }

    private fun reject(code: Int, fr: String, rid: String?): Pair<Int, JSONObject> {
        event("START_REJECTED", rid, detail = JSONObject().put("fail_reason", fr))
        val j = JSONObject().put("receipt_schema", "recorder-receipt/1.0")
            .put("request_id", rid ?: JSONObject.NULL).put("accepted", false)
            .put("state", state).put("fail_reason", fr).put("now_epoch_ms", epoch())
        return code to j
    }

    override fun health(): JSONObject = synchronized(lock) {
        autoStopLocked()
        JSONObject().put("ok", true)
            .put("device", JSONObject().put("brand", "Demo").put("model", "模拟设备").put("android", "11").put("sdk", 30).put("rom", "Demo"))
            .put("app", appInfo)
            .put("camera", JSONObject().put("id", "0").put("facing", "back").put("bound", true).put("preview", "320x240")
                .put("preview_level", simPreviewLevel)
                .put("preview_quality", previewLevelById(simPreviewLevel).quality)
                .put("preview_rotation", 0))
            .put("permission", JSONObject().put("camera", true).put("audio", "not_requested"))
            .put("state", state).put("ip", "127.0.0.1").put("port", 8765)
            .put("storage_free_bytes", storageFree)
            .put("clock", JSONObject().put("epoch_ms", epoch()).put("mono_ms", mono()))
    }

    override fun status(): JSONObject = synchronized(lock) {
        autoStopLocked()
        val cur = if (curTask != null && (state == "RECORDING" || state == "STARTING" || state == "FINALIZING")) {
            JSONObject().put("task_id", curTask!!).put("segment_id", curSeg!!)
                .put("elapsed_ms", (mono() - curStartMono).coerceAtLeast(0))
                .put("max_duration_ms", curMaxMs)
        } else null
        JSONObject().put("state", state)
            .put("current", cur ?: JSONObject.NULL)
            .put("last_receipt", lastReceipt ?: JSONObject.NULL)
            .put("permission", JSONObject().put("camera", true))
            .put("storage_free_bytes", storageFree)
            .put("now_epoch_ms", epoch()).put("now_mono_ms", mono())
    }

    override fun preview(): Frame? {
        val seq: Int
        val st: String
        synchronized(lock) {
            autoStopLocked()
            frameSeq++
            seq = frameSeq
            st = state
        }
        val jpeg = drawDemoJpeg(seq, st)
        return Frame(jpeg, seq, mono(), epoch(), 320, 240, 0)
    }

    override fun start(json: JSONObject): Pair<Int, JSONObject?> = synchronized(lock) {
        autoStopLocked()
        val rid = json.s("request_id")
        val task = json.s("task_id")
        val seg = json.s("segment_id")
        if (rid.isNotEmpty() && processed.containsKey(rid)) return processed[rid]!!.let { 200 to it }
        if (rid.isEmpty() || !TASK_RE.matches(task) || !SEG_RE.matches(seg)) {
            return reject(400, "INVALID_ARG", rid)
        }
        if (state == "STARTING" || state == "RECORDING" || state == "FINALIZING") {
            return reject(409, "ALREADY_RECORDING", rid)
        }
        if (files.containsKey(task to seg)) {
            return reject(409, "SEGMENT_EXISTS", rid)
        }
        val maxMs = (json.i("max_duration_ms", 20000)).coerceIn(5000, 60000)
        val nowM = mono()
        val nowE = epoch()
        curTask = task
        curSeg = seg
        curReq = rid
        curStartMono = nowM
        curStartEpoch = nowE
        curMaxMs = maxMs
        state = "RECORDING"
        val resp = JSONObject().put("receipt_schema", "recorder-receipt/1.0").put("receipt_type", "start")
            .put("request_id", rid).put("task_id", task).put("segment_id", seg)
            .put("accepted", true).put("state", "RECORDING").put("fail_reason", JSONObject.NULL)
            .put("recv_epoch_ms", nowE).put("recv_mono_ms", nowM)
            .put("recording_started_epoch_ms", nowE).put("recording_started_mono_ms", nowM)
            .put("start_to_recording_ms", 5).put("max_duration_ms", maxMs).put("auto_stopped", false)
            .put("file", JSONObject().put("name", "$seg.mp4").put("dir", "clips/$task"))
            .put("app", appInfo)
        processed[rid] = resp
        lastReceipt = resp
        event("HTTP_RECV", rid, task, seg, JSONObject().put("path", "/v1/record/start"))
        event("START_ACCEPTED", rid, task, seg)
        event("REC_START", rid, task, seg, JSONObject().put("start_to_recording_ms", 5))
        200 to resp
    }

    override fun stop(json: JSONObject): Pair<Int, JSONObject?> = synchronized(lock) {
        autoStopLocked()
        val rid = json.s("request_id")
        if (rid.isNotEmpty() && processed.containsKey(rid)) return 200 to processed[rid]
        if (state != "RECORDING") return reject(409, "NOT_RECORDING", rid)
        event("HTTP_RECV", rid, curTask, curSeg, JSONObject().put("path", "/v1/record/stop"))
        event("STOP_ACCEPTED", rid, curTask, curSeg)
        val resp = finalizeLocked(false, rid)
        processed[rid] = resp
        200 to resp
    }

    private fun autoStopLocked() {
        if (state == "RECORDING" && curTask != null && (mono() - curStartMono) >= curMaxMs) {
            finalizeLocked(true, null)
        }
    }

    private fun finalizeLocked(auto: Boolean, stopRid: String?): JSONObject {
        val task = curTask ?: "T"
        val seg = curSeg ?: "S"
        val dur = (mono() - curStartMono).coerceIn(100, curMaxMs.toLong()).toInt()
        val data = makeClip(dur)
        val sha = sha256Hex(data)
        val doneM = mono()
        val doneE = epoch()
        val fileObj = JSONObject().put("name", "$seg.mp4").put("dir", "clips/$task")
            .put("size_bytes", data.size).put("sha256", sha).put("duration_ms", dur)
            .put("decodable", true).put("mtime_epoch_ms", doneE)
        val resp = JSONObject().put("receipt_schema", "recorder-receipt/1.0").put("receipt_type", "stop")
            .put("request_id", stopRid ?: curReq ?: "").put("task_id", task).put("segment_id", seg)
            .put("accepted", true).put("state", "DONE").put("fail_reason", JSONObject.NULL)
            .put("recv_epoch_ms", doneE).put("recv_mono_ms", doneM)
            .put("recording_started_epoch_ms", curStartEpoch).put("recording_started_mono_ms", curStartMono)
            .put("finalized_epoch_ms", doneE).put("finalized_mono_ms", doneM)
            .put("stop_to_done_ms", 30).put("auto_stopped", auto)
            .put("recorder", JSONObject().put("duration_ms", dur).put("bytes", data.size).put("finalize_error_code", 0))
            .put("file", fileObj).put("app", appInfo)
        files[task to seg] = data to fileObj
        while (files.size > 4) files.remove(files.keys.first())
        state = "DONE"
        curTask = null
        curSeg = null
        curReq = null
        lastReceipt = resp
        event("REC_FINALIZE", rid = resp.s("request_id"), task = task, seg = seg,
            detail = JSONObject().put("has_error", false).put("recorder_duration_ms", dur))
        return resp
    }

    override fun file(task: String, seg: String): Pair<Int, ByteArray> = synchronized(lock) {
        val item = files[task to seg]
        if (item == null) 404 to "{\"fail_reason\":\"SEGMENT_NOT_FOUND\"}".toByteArray(Charsets.UTF_8)
        else 200 to item.first
    }

    override fun events(tail: Int): String = synchronized(lock) {
        events.takeLast(tail.coerceIn(1, 2000)).joinToString("\n") { it.toString() }
    }

    override fun previewConfig(level: String): Pair<Int, JSONObject?> = synchronized(lock) {
        val lv = PREVIEW_LEVELS.firstOrNull { it.id == level }
            ?: return 400 to JSONObject().put("accepted", false).put("fail_reason", "INVALID_LEVEL")
        if (state == "STARTING" || state == "RECORDING" || state == "FINALIZING") {
            return 409 to JSONObject().put("accepted", false).put("fail_reason", "BUSY_RECORDING").put("state", state)
        }
        simPreviewLevel = lv.id
        event("PREVIEW_CONFIG", detail = JSONObject().put("level", lv.id).put("quality", lv.quality))
        200 to JSONObject().put("accepted", true).put("level", lv.id).put("name", lv.name)
            .put("target", "${lv.w}x${lv.h}").put("quality", lv.quality).put("effective", "${lv.w}x${lv.h}")
    }

    override fun gallerySave(task: String, seg: String): Pair<Int, JSONObject?> = synchronized(lock) {
        val item = files[task to seg]
            ?: return 404 to JSONObject().put("accepted", false).put("fail_reason", "SEGMENT_NOT_FOUND")
        val name = "${task}_${seg}.mp4"
        val now = epoch()
        val g = JSONObject().put("saved", true)
            .put("uri", "content://media/external/video/media/demo-${task}-${seg}")
            .put("relative_path", "Movies/MiniCamDemo/$name").put("display_name", name)
            .put("album", "MiniCamDemo").put("error", "").put("saved_at_epoch_ms", now)
        event("GALLERY_SAVED", task = task, seg = seg, detail = JSONObject().put("display_name", name).put("demo", true))
        200 to JSONObject().put("accepted", true).put("gallery", g)
    }

    override fun clips(): Pair<Int, JSONObject?> = synchronized(lock) {
        autoStopLocked()
        val arr = JSONArray()
        // 演示用：一段收尾失败的假片段（没有文件可下载）
        arr.put(
            JSONObject().put("task_id", "DEMO_1218_2020").put("segment_id", "seg_03").put("name", "seg_03.mp4")
                .put("playable", false).put("fail_reason", "FINALIZE_ERROR").put("state", "FAILED")
                .put("duration_ms", -1).put("size_bytes", 0).put("sha256", "")
                .put("finalized_epoch_ms", epoch() - 900_000L)
                .put("gallery_saved", false).put("gallery_relative_path", "").put("gallery_error", "NOT_DONE")
        )
        for ((k, v) in files.entries.toList()) {
            val fo = v.second
            arr.put(
                JSONObject().put("task_id", k.first).put("segment_id", k.second).put("name", "${k.second}.mp4")
                    .put("playable", true).put("fail_reason", "").put("state", "DONE")
                    .put("duration_ms", fo.l("duration_ms", 0L)).put("size_bytes", fo.l("size_bytes", 0L))
                    .put("sha256", fo.s("sha256")).put("finalized_epoch_ms", fo.l("mtime_epoch_ms", epoch()))
                    .put("gallery_saved", false).put("gallery_relative_path", "").put("gallery_error", "")
            )
        }
        200 to JSONObject().put("ok", true).put("clips", arr).put("count", arr.length())
            .put("storage_free_bytes", storageFree)
    }

    private fun simPhotoJson(p: SimPhoto): JSONObject = JSONObject()
        .put("name", p.name).put("width", p.w).put("height", p.h)
        .put("size_bytes", p.jpeg.size).put("epoch_ms", p.epochMs)
        .put("gallery_saved", true).put("gallery_relative_path", "Pictures/MiniCam/${p.name}")
        .put("gallery_error", "").put("exists", true).put("can_read", true)

    override fun photos(): Pair<Int, JSONObject?> = synchronized(lock) {
        autoStopLocked()
        val arr = JSONArray()
        for (p in simPhotos) arr.put(simPhotoJson(p))
        200 to JSONObject().put("ok", true).put("count", arr.length()).put("photos", arr)
            .put("photo_supported", true).put("photo_ready", true).put("capture_mode", "photo")
            .put("capture_busy", false).put("state", state)
            .put("storage_free_bytes", storageFree).put("now_epoch_ms", epoch())
    }

    override fun photoCapture(requestId: String): Pair<Int, JSONObject?> {
        val t0 = mono()
        try {
            Thread.sleep(420) // 模拟真实出图耗时（放在锁外，不卡演示预览）
        } catch (_: InterruptedException) {
        }
        synchronized(lock) {
            autoStopLocked()
            if (state == "STARTING" || state == "RECORDING" || state == "FINALIZING") {
                return 409 to JSONObject().put("accepted", false).put("fail_reason", "BUSY_RECORDING")
                    .put("error_text", "拍摄端正在录制，不能拍照")
            }
            val now = epoch()
            val seq = simPhotos.size + 1
            val ts = java.text.SimpleDateFormat("yyyyMMdd-HHmmss", java.util.Locale.US).format(java.util.Date(now))
            var name = "IMG_$ts.jpg"
            var suffix = 1
            while (simPhotos.any { it.name == name }) {
                name = "IMG_$ts-$suffix.jpg"
                suffix++
                if (suffix > 999) break
            }
            val jpeg = makeDemoPhoto(seq)
            val ph = SimPhoto(name, 960, 720, now, jpeg, scaleJpegTo(jpeg, 320))
            simPhotos.add(0, ph)
            while (simPhotos.size > 12) simPhotos.removeAt(simPhotos.size - 1)
            event("PHOTO_CAPTURE", detail = JSONObject().put("name", name).put("demo", true))
            return 200 to JSONObject().put("accepted", true).put("state", "DONE")
                .put("elapsed_ms", mono() - t0).put("now_epoch_ms", epoch())
                .put("photo", simPhotoJson(ph).apply { put("exists", true) })
        }
    }

    override fun photoFile(name: String, thumb: Boolean): Pair<Int, ByteArray> = synchronized(lock) {
        val p = simPhotos.firstOrNull { it.name == name }
        if (p == null) 404 to "{\"fail_reason\":\"PHOTO_NOT_FOUND\"}".toByteArray(Charsets.UTF_8)
        else 200 to (if (thumb) p.thumb else p.jpeg)
    }

    private fun box(tag: String, body: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        val head = ByteBuffer.allocate(8).order(ByteOrder.BIG_ENDIAN).putInt(8 + body.size).put(tag.toByteArray(Charsets.US_ASCII)).array()
        out.write(head)
        out.write(body)
        return out.toByteArray()
    }

    /** 造一个顶层结构合法的 MP4（ftyp + moov/mvhd + mdat），与电脑端模拟设备的做法一致 */
    private fun makeClip(durMs: Int, sizeBytes: Int = 384 * 1024): ByteArray {
        val ftypBody = ByteArrayOutputStream().apply {
            write("isom".toByteArray(Charsets.US_ASCII))
            write(ByteBuffer.allocate(4).order(ByteOrder.BIG_ENDIAN).putInt(0).array())
            write("isomiso2".toByteArray(Charsets.US_ASCII))
        }.toByteArray()
        val ftyp = box("ftyp", ftypBody)
        val body = ByteArrayOutputStream().apply {
            write(ByteArray(12))
            write(ByteBuffer.allocate(8).order(ByteOrder.BIG_ENDIAN).putInt(1000).putInt(durMs).array())
            write(ByteArray(80))
        }.toByteArray()
        val moov = box("moov", box("mvhd", body))
        val out = ByteArrayOutputStream()
        out.write(ftyp)
        out.write(moov)
        val mdatHead = ByteBuffer.allocate(8).order(ByteOrder.BIG_ENDIAN).putInt(sizeBytes).put("mdat".toByteArray(Charsets.US_ASCII)).array()
        out.write(mdatHead)
        out.write(ByteArray(sizeBytes - 8))
        return out.toByteArray()
    }

    private fun drawDemoJpeg(seq: Int, st: String): ByteArray {
        val w = 320
        val h = 240
        val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        val cv = Canvas(bmp)
        cv.drawColor(Color.parseColor("#0D1015"))
        val p = Paint(Paint.ANTI_ALIAS_FLAG)
        p.style = Paint.Style.STROKE
        p.strokeWidth = 1f
        p.color = Color.parseColor("#1B2129")
        for (x in 0 until w step 32) cv.drawLine(x.toFloat(), 0f, x.toFloat(), h.toFloat(), p)
        for (y in 0 until h step 30) cv.drawLine(0f, y.toFloat(), w.toFloat(), y.toFloat(), p)
        p.color = Color.parseColor("#4F9CF7")
        p.strokeWidth = 2f
        val m = 20f
        val l = 16f
        for (c in listOf(floatArrayOf(m, m, 1f, 1f), floatArrayOf(w - m, m, -1f, 1f), floatArrayOf(w - m, h - m, -1f, -1f), floatArrayOf(m, h - m, 1f, -1f))) {
            cv.drawLine(c[0], c[1], c[0] + c[2] * l, c[1], p)
            cv.drawLine(c[0], c[1], c[0], c[1] + c[3] * l, p)
        }
        p.color = Color.parseColor("#93A0B0")
        p.strokeWidth = 1.6f
        val cx = w / 2f
        val cy = h / 2f - 10f
        val path = Path()
        path.moveTo(cx, cy - 23)
        path.lineTo(cx + 46, cy)
        path.lineTo(cx, cy + 23)
        path.lineTo(cx - 46, cy)
        path.close()
        cv.drawPath(path, p)
        cv.drawLine(cx - 46, cy, cx - 46, cy + 57, p)
        cv.drawLine(cx + 46, cy, cx + 46, cy + 57, p)
        cv.drawLine(cx, cy + 23, cx, cy + 80, p)
        cv.drawLine(cx - 46, cy + 57, cx, cy + 80, p)
        cv.drawLine(cx, cy + 80, cx + 46, cy + 57, p)
        cv.drawRect(cx - 16, cy + 41, cx + 16, cy + 57, p)
        p.style = Paint.Style.FILL
        p.color = Color.argb(36, 79, 156, 247)
        val sx = ((seq * 7) % (w - 60)) + 30
        cv.drawRect(sx.toFloat(), 0f, sx + 10f, h.toFloat(), p)
        if (st == "RECORDING") {
            p.color = Color.argb(200, 239, 95, 95)
            cv.drawCircle(w - 20f, 28f, 5f, p)
        }
        p.color = Color.parseColor("#8D99A8")
        p.textSize = 11f
        p.typeface = Typeface.DEFAULT
        cv.drawText("演示画面 · 非真机", 10f, 18f, p)
        cv.drawText("第 $seq 帧 · 状态：${stateCn(st)}", 10f, h - 7f, p)
        val out = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, 82, out)
        bmp.recycle()
        return out.toByteArray()
    }
}

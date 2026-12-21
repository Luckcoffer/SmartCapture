package com.recorder.minicam

import android.content.Context
import android.graphics.Bitmap
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

// ---------------------------------------------------------------- 格式化工具

private val fmtClockSdf = SimpleDateFormat("HH:mm:ss", Locale.US)

/** 00:12.6 / 01:02:03.4 */
fun fmtDur(ms: Long): String {
    if (ms <= 0) return "—"
    val totalSec = ms / 1000.0
    val h = (totalSec / 3600).toInt()
    val m = ((totalSec % 3600) / 60).toInt()
    val s = totalSec % 60
    return if (h > 0) String.format(Locale.US, "%d:%02d:%04.1f", h, m, s)
    else String.format(Locale.US, "%02d:%04.1f", m, s)
}

/** 0:12（列表缩略图角标、不带小数） */
fun fmtDurShort(ms: Long): String {
    if (ms <= 0) return ""
    val sec = (ms / 1000).toInt()
    return String.format(Locale.US, "%d:%02d", sec / 60, sec % 60)
}

/** 录制计时 00:08.4 */
fun fmtElapsed(ms: Long): String {
    val t = if (ms < 0) 0 else ms
    val m = (t / 60000).toInt()
    val s = (t % 60000) / 1000.0
    return String.format(Locale.US, "%02d:%04.1f", m, s)
}

fun fmtSize(bytes: Long): String {
    if (bytes <= 0) return "—"
    if (bytes < 1024) return "$bytes B"
    val kb = bytes / 1024.0
    if (kb < 1024) return String.format(Locale.US, "%.1f KB", kb)
    val mb = kb / 1024.0
    if (mb < 1024) return String.format(Locale.US, "%.1f MB", mb)
    return String.format(Locale.US, "%.2f GB", mb / 1024.0)
}

fun fmtDayTime(epochMs: Long): String = fmtClockSdf.format(Date(epochMs))

fun shortSha(sha: String): String {
    if (sha.length <= 12) return sha.ifEmpty { "—" }
    return sha.substring(0, 4) + "…" + sha.substring(sha.length - 4)
}

/** 相册保存错误码 → 中文 */
fun galleryErrCn(code: String): String = when (code) {
    "PENDING" -> "正在保存"
    "DISABLED" -> "已关闭自动存相册"
    "NOT_DONE" -> "未写入相册"
    "NO_SPACE" -> "空间不足"
    "PERMISSION_DENIED" -> "没有存储权限"
    "SOURCE_MISSING" -> "源文件不在"
    "MEDIASTORE_INSERT_FAILED" -> "相册写入失败"
    "MKDIR_FAILED" -> "建目录失败"
    "" -> ""
    else -> code
}

/** 失败原因码 → 中文 */
fun failReasonCn(code: String?): String = when (code) {
    null, "", "null" -> "未知原因"
    "FINALIZE_ERROR" -> "相机收尾出错"
    "FILE_MISSING_OR_EMPTY" -> "文件不存在或为空"
    "NOT_DECODABLE" -> "文件读不出时长，不可播放"
    "ALREADY_RECORDING" -> "正在录制中"
    "PERMISSION_DENIED" -> "相机权限未授权"
    "CAMERA_NOT_BOUND" -> "相机未就绪"
    "STORAGE_LOW" -> "手机剩余空间不足"
    "SEGMENT_EXISTS" -> "同名片段已存在"
    "INVALID_ARG" -> "参数不合法"
    "RECOVERED_NO_RECEIPT" -> "上次录制异常中断（进程被杀或断电）"
    "FINALIZE_TIMEOUT" -> "收尾超时"
    "NOT_RECORDING" -> "当前没有在录制"
    "BUSY_RECORDING" -> "正在录制，暂不能改"
    "START_FAILED" -> "相机启动录制失败"
    "STOP_FAILED" -> "停止录制失败"
    "START_TIMEOUT" -> "等待相机启动超时"
    "INTERNAL" -> "内部错误"
    "UNKNOWN" -> "未知错误"
    "INVALID_LEVEL" -> "清晰度档位不存在"
    else -> code ?: "未知原因"
}

// ---------------------------------------------------------------- 中文日志（本地持久化）

data class CnLogEntry(val epochMs: Long, val kind: String, val text: String, val task: String, val seg: String) {
    val timeText: String get() = fmtDayTime(epochMs)
    val isFail: Boolean get() = kind == "fail"
}

/**
 * 中文日志：写在应用私有目录 logs_cn.jsonl，一行一条：
 * {"epoch_ms":..,"kind":"fail|event","text":"..","task_id":"..","segment_id":".."}
 * 只保留最近 600 条，避免无限增长。
 */
object LocalLog {
    private const val MAX_LINES = 600

    private fun file(ctx: Context): File = File(ctx.filesDir, "logs_cn.jsonl")

    @Synchronized
    fun append(ctx: Context, kind: String, text: String, task: String? = null, seg: String? = null) {
        try {
            val o = JSONObject()
                .put("epoch_ms", System.currentTimeMillis())
                .put("kind", kind)
                .put("text", text)
                .put("task_id", task ?: "")
                .put("segment_id", seg ?: "")
            val f = file(ctx)
            val old = if (f.exists()) {
                try {
                    f.readLines()
                } catch (_: Exception) {
                    emptyList()
                }
            } else emptyList()
            val lines = (old.filter { it.isNotBlank() } + o.toString()).takeLast(MAX_LINES)
            f.writeText(lines.joinToString("\n") + "\n")
        } catch (_: Exception) {
        }
    }

    private fun read(ctx: Context): List<CnLogEntry> {
        val f = file(ctx)
        if (!f.exists()) return emptyList()
        val out = ArrayList<CnLogEntry>()
        try {
            for (line in f.readLines()) {
                if (line.isBlank()) continue
                try {
                    val o = JSONObject(line)
                    out.add(
                        CnLogEntry(
                            o.optLong("epoch_ms", 0L),
                            o.optString("kind", "event"),
                            o.optString("text", ""),
                            o.optString("task_id", ""),
                            o.optString("segment_id", "")
                        )
                    )
                } catch (_: Exception) {
                }
            }
        } catch (_: Exception) {
        }
        return out
    }

    /** 失败记录，最新的在前 */
    fun fails(ctx: Context): List<CnLogEntry> = read(ctx).filter { it.isFail }.reversed()

    /** 全部记录（事件 + 失败），最新的在前 */
    fun events(ctx: Context): List<CnLogEntry> = read(ctx).reversed()
}

// ---------------------------------------------------------------- 日志页 / 片段页的数据结构

data class ProofRow(val ok: Boolean, val label: String, val text: String)

data class ProofCard(
    val playable: Boolean,
    val task: String,
    val seg: String,
    val timeText: String,
    val stopToDoneMs: Long,
    val rows: List<ProofRow>,
    val galleryRetryable: Boolean
)

data class TableRow(val seg: String, val task: String, val durationText: String, val ok: Boolean, val stateText: String)

data class ClipRow(
    val name: String,
    val task: String,
    val seg: String,
    val line2: String,
    val line3: String,
    val ok: Boolean,
    val badge: String,
    val durationText: String,
    val filePath: String?,
    val galleryUri: String,
    val thumbKey: String,
    // 下面这些是给控制端 /v1/clips 接口用的原始数值（界面层不用）
    val durMs: Long = -1L,
    val sizeBytes: Long = 0L,
    val sha256: String = "",
    val failReason: String = "",
    val finalizedEpochMs: Long = 0L,
    val gallerySaved: Boolean = false,
    val galleryRelPath: String = "",
    val galleryErr: String = "",
    /** true = 这是一张照片（拍照模式拍的 JPEG），false = 录像片段 */
    val isPhoto: Boolean = false
)

/** 片段页删除结果：deleted=已删除个数，failed=没删掉的个数，galleryFailed=相册副本没删掉的个数 */
data class ClipDeleteResult(val deleted: Int, val failed: Int, val galleryFailed: Int)

/**
 * 界面（CaptureUi）与主程序（MainActivity）之间的约定。
 * 界面只管画和后调，数据、状态、协议全在 MainActivity 里。
 */
interface CaptureHost {
    fun hostIp(): String
    fun hostPort(): Int

    // 参数
    fun previewLevelLabel(): String
    fun previewLevelLabels(): List<String>
    fun previewLevelIndex(): Int
    fun autoGallery(): Boolean
    fun ttlHours(): Int
    fun ttlOptions(): List<Int>

    // 状态
    fun recordingState(): String
    fun recordElapsedMs(): Long
    fun currentTaskText(): String
    fun currentSegText(): String

    // 操作
    fun onShutterClick()
    fun onPreviewLevelSelected(index: Int)
    fun onAutoGalleryChanged(on: Boolean)
    fun onTtlSelected(hours: Int)
    fun savePort(newPort: Int, cb: (ok: Boolean, msg: String) -> Unit)
    fun resetDefaults()
    fun retryGallery(task: String, seg: String)
    fun requestPermissionsAgain()

    // 验证与多机控制：管理员密码（在这台手机上设置）、当前连接的设备、手动断开
    fun adminPinText(): String
    fun changeAdminPin(newPin: String, cb: (ok: Boolean, msg: String) -> Unit)
    fun connectedClientText(): String
    fun kickActiveClient(): String

    // 日志页数据
    fun proofCard(): ProofCard?
    fun tableRows(): List<TableRow>
    fun failEntries(): List<CnLogEntry>
    fun eventEntries(): List<CnLogEntry>
    fun exportLogText(): String

    // 片段页数据
    fun clipRows(): List<ClipRow>
    fun freeSpaceText(): String
    fun latestClipKey(): String
    fun loadClipThumb(key: String, cb: (Bitmap?) -> Unit)
    fun onClipClicked(row: ClipRow): Boolean
    /** 删除已拍摄视频（工作副本 + 相册副本，并清理列表）；结果在主线程回调 */
    fun deleteClips(rows: List<ClipRow>, cb: (ClipDeleteResult) -> Unit)

    // 拍照（录像 / 拍照双模式）
    /** 当前模式："video" 录像 / "photo" 拍照 */
    fun captureMode(): String
    fun setCaptureMode(mode: String)
    /** 片段页（视频 + 照片混排，按时间倒序） */
    fun mediaRows(): List<ClipRow>
    /** 看照片：读原图（长边不超过 1600），回调在主线程 */
    fun loadPhotoFull(path: String, cb: (Bitmap?) -> Unit)
    /** 把照片补存进系统相册（拍摄时没存成功的重试）；回调在主线程 */
    fun savePhotoToGallery(row: ClipRow, cb: (ok: Boolean) -> Unit)
    /** 用系统分享把照片发出去 */
    fun sharePhoto(row: ClipRow): Boolean

    // 直连热点（软件里开的本地热点，给控制端直连用）
    /** "OFF" 未开启 / "STARTING" 正在开启 / "ON" 已开启 / "FAILED" 开启失败 */
    fun hotspotState(): String
    fun hotspotSsid(): String
    fun hotspotPwd(): String
    fun hotspotErr(): String
    /** 热点二维码（含热点名、密码、端口），未开启时为 null */
    fun hotspotQr(): Bitmap?
    fun startHotspot()
    fun stopHotspot()
}

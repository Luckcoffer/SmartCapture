package com.recorder.minicamcontrol

import android.Manifest
import android.app.Activity
import android.app.Dialog
import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.BlurMaskFilter
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ColorFilter
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.SweepGradient
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.location.LocationManager
import android.media.MediaMetadataRetriever
import android.net.wifi.WifiManager
import android.text.TextUtils
import androidx.core.content.FileProvider
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowInsets
import android.view.inputmethod.InputMethodManager
import android.widget.CheckBox
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private const val MP = ViewGroup.LayoutParams.MATCH_PARENT
private const val WC = ViewGroup.LayoutParams.WRAP_CONTENT

private fun nap(ms: Long) {
    try {
        Thread.sleep(ms)
    } catch (e: InterruptedException) {
    }
}

/**
 * 手机控制端（方案一）：
 * 主界面几乎全部是预览画面，底部一排 7 个文字按钮，功能都从底部抽屉卡片里弹出。
 */
class MainActivity : Activity() {

    private lateinit var prefs: SharedPreferences
    private var cfgHost = ""
    private var cfgPort = 8765
    private var cfgPrefix = "1218"
    private var cfgMaxSec = 20
    private var cfgEachSec = 12
    private var cfgRounds = 3
    private var cfgAutoSave = true
    private var cfgPreviewLevel = "standard"
    private var cfgPwd = ""
    /** 正在授权流程中（等待本机点【允许】或正在向拍摄端提交密码） */
    private var authPending = false
    /** 本机授权确认框正在显示，等用户在本机点【允许】 */
    private var authConfirming = false
    /** 本机授权确认框 */
    private var authDialog: Dialog? = null
    /** 离线时画面中央显示的说明（如：已被新设备接管，已下线） */
    private var noticeTitle = ""
    private var noticeText = ""

    @Volatile
    private var alive = true

    @Volatile
    private var backend: Backend? = null
    private var online = false
    private var health: JSONObject? = null
    private var healthRttMs = 0

    private var curState = "IDLE"
    private var curTask = ""
    private var curSeg = ""
    private var curElapsed = 0L
    private var curMax = 20000L

    private var lastReceipt: JSONObject? = null
    private var lastClipFile: File? = null
    private var lastVerify: Pair<Boolean, List<CheckItem>>? = null
    private var lastPullFor = ""

    /** 已经处理（拉片/校验/存相册）过的 task/seg，避免自动保存重复触发；最多保留最近 50 条 */
    private val handledKeys = LinkedHashSet<String>()
    private val autoAttempts = HashMap<String, Int>()
    private val autoLastTryAt = HashMap<String, Long>()
    private val inflight = HashSet<String>()
    private val galleryState = HashMap<String, Gallery.Result>()
    private var levelChangedAt = 0L
    private var pendingGalleryRetry: (() -> Unit)? = null

    private var curFrame: Frame? = null
    private var frameBitmap: Bitmap? = null
    private var lastSeq = -1
    private var lastNewSeqAt = 0L

    private lateinit var previewView: PreviewView
    private lateinit var topRow: FrameLayout
    private lateinit var liveDot: View
    private lateinit var liveText: TextView
    private lateinit var stateDot: View
    private lateinit var stateText: TextView
    private lateinit var infoChip: TextView
    private lateinit var qualityChip: TextView
    private lateinit var kicker: TextView
    private lateinit var emptyHint: TextView
    private lateinit var centerBox: LinearLayout
    private lateinit var bigConnect: FrameLayout
    private lateinit var reticle: FrameLayout
    private lateinit var topShade: View
    private lateinit var bottomShade: View
    private lateinit var rootView: FrameLayout
    private var lastTopInset = 0
    private var lastBottomInset = 0
    private lateinit var dock: LinearLayout
    private val dockHolders = LinkedHashMap<String, DockHolder>()
    private var dockActive: String? = "__init__"

    private val LOCAL_NET = "android.permission.ACCESS_LOCAL_NETWORK"
    private val REQ_LOCAL_NET = 1001
    private val REQ_STORE = 1002
    private val REQ_WIFI_CONNECT = 1003
    private val REQ_WIFI_SCAN = 1004
    private val REQ_CAMERA = 1005
    private var pendingAfterPermission: (() -> Unit)? = null
    private var lastLoggedErr = ""

    private val logs = ArrayList<String>()
    private val recordLines = ArrayList<String>()
    private var exportedPath = ""
    private var eventsTail: String? = null

    /** 「拍照」页：远程快门 + 照片墙 + 全屏看图（逻辑都在 PhotoCenter 里） */
    private val photoCenter by lazy {
        PhotoCenter(this, { backend }, { health?.l("storage_free_bytes", 0L) ?: 0L }, { log(it) }, { toast(it) })
    }

    // ---- 片段页：读取拍摄端已录片段（只读）；下载到本机后才能播放 ----
    private var remoteClips: List<RemoteClip> = emptyList()
    private var clipsLoading = false
    private var clipsError = ""
    private var clipsFetchedAt = 0L
    private var clipsSheetDlg: Dialog? = null
    private var clipsRefill: (() -> Unit)? = null
    private val clipDownloading = HashSet<String>()
    private val clipThumbs = HashMap<String, Bitmap>()

    private var runActive = false
    private var runProgress = "空闲"
    private var runSummary = ""

    private var liveSheet: (() -> Unit)? = null

    // ---- 直连拍摄端热点（LocalOnlyHotspot 直连）：扫码 / 扫描 / 连接后把地址自动填好 ----
    private val hotspotLink by lazy { HotspotLink(this) }
    private var directTicket: WifiTicket? = null
    private var directWanted = false
    private var directConnecting = false
    private var resumed = false
    private var linkDlg: LinkDlg? = null
    private var qrScanner: QrScanner? = null
    private var permAction: (() -> Unit)? = null

    private var wifiSheetDlg: Dialog? = null
    private var wifiList: List<WifiScan.Ap>? = null
    private var wifiListErr = ""
    private var wifiListRefill: (() -> Unit)? = null

    private val handler = Handler(Looper.getMainLooper())

    private val ticker = object : Runnable {
        override fun run() {
            updateMainUi()
            liveSheet?.invoke()
            if (alive) handler.postDelayed(this, 200)
        }
    }

    /* ================= 生命周期 ================= */

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences("minicam_control", Context.MODE_PRIVATE)
        loadConfig()
        loadRecords()
        buildUi()
        if (cfgHost.isNotEmpty() && cfgPwd.isNotEmpty()) {
            log("自动连接 ${cfgHost}:${cfgPort}（待本机确认授权后验证管理员密码）")
            if (ensureLocalNet()) {
                startLogin(HttpBackend(cfgHost, cfgPort), cfgPwd, auto = true)
            } else {
                pendingAfterPermission = {
                    if (cfgHost.isNotEmpty() && cfgPwd.isNotEmpty()) startLogin(HttpBackend(cfgHost, cfgPort), cfgPwd, auto = true)
                }
            }
        } else if (cfgHost.isNotEmpty()) {
            log("已记住拍摄端地址 ${cfgHost}:${cfgPort}，点底部「连接」输入管理员密码（出厂默认 123456）")
        } else {
            log("尚未连接：点画面中央的「连接拍摄端」填写手机端地址和管理员密码（出厂默认 123456），或试用演示模式")
        }
        lastNewSeqAt = SystemClock.elapsedRealtime()
        startPollers()
        handler.post(ticker)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_WIFI_CONNECT || requestCode == REQ_WIFI_SCAN || requestCode == REQ_CAMERA) {
            val act2 = permAction
            permAction = null
            val ok = grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }
            if (ok) {
                act2?.invoke()
            } else {
                log("未允许所需权限，无法进行直连热点/扫码")
                toast(
                    when (requestCode) {
                        REQ_CAMERA -> "需要相机权限才能扫二维码"
                        else -> "需要「附近的设备」和「位置信息」权限才能连接/扫描热点"
                    }
                )
            }
            return
        }
        if (requestCode == REQ_STORE) {
            val ok = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
            log(if (ok) "已允许存储权限，可继续保存到相册" else "未允许存储权限：Android 8/9 需要它才能写相册，校验过的文件仍保留在本机")
            val cb = pendingGalleryRetry
            pendingGalleryRetry = null
            if (ok) cb?.invoke() else toast("没有存储权限，无法保存到相册")
            return
        }
        if (requestCode != REQ_LOCAL_NET) return
        val granted = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        if (granted) {
            log("已允许访问局域网")
            toast("已允许访问局域网")
            val cb = pendingAfterPermission
            pendingAfterPermission = null
            cb?.invoke()
        } else {
            log("未允许访问局域网：Android 17 需要「附近的设备」权限才能连接拍摄端")
            toast("需要允许「附近的设备」权限才能连接")
            pendingAfterPermission = null
            openPermHintSheet()
        }
    }

    /* ================= 局域网权限（Android 17 / API 37） ================= */

    private fun hasLocalNetPerm(): Boolean {
        if (Build.VERSION.SDK_INT < 37) return true
        return try {
            checkSelfPermission(LOCAL_NET) == PackageManager.PERMISSION_GRANTED
        } catch (e: Exception) {
            true
        }
    }

    /** 返回 true 表示权限已具备；false 表示已发起授权，结果回来后执行 pendingAfterPermission */
    private fun ensureLocalNet(): Boolean {
        if (hasLocalNetPerm()) return true
        requestPermissions(arrayOf(LOCAL_NET), REQ_LOCAL_NET)
        return false
    }

    private fun openPermHintSheet() {
        if (isFinishing) return
        sheet("需要局域网权限", 0.5f) { card, dlg, _ ->
            add(card, Ui.tv(this, "Android 17 默认禁止应用访问局域网", 14f, Ui.TEXT, bold = true), topDp = 10)
            add(card, Ui.label(this, "这个权限在系统里叫「附近的设备」或「本地网络」。允许之后，控制端才能连上同一 Wi-Fi 下的拍摄端手机；没有这个权限，连接会一直超时。"), topDp = 8)
            add(card, Ui.primaryBtn(this, "重新申请权限") {
                dlg.dismiss()
                pendingAfterPermission = { if (cfgHost.isNotEmpty() && cfgPwd.isNotEmpty()) startLogin(HttpBackend(cfgHost, cfgPort), cfgPwd, auto = true) }
                handler.postDelayed({ requestPermissions(arrayOf(LOCAL_NET), REQ_LOCAL_NET) }, 150)
            }, topDp = 14)
            add(card, Ui.outlineBtn(this, "打开系统设置") {
                dlg.dismiss()
                try {
                    startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName")))
                } catch (e: Exception) {
                    toast("请到 设置 → 应用 → 手机控制端 → 权限 里开启「附近的设备」")
                }
            }, topDp = 8)
        }
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        if (directWanted && directTicket != null && !hotspotLink.active && !directConnecting) {
            handler.postDelayed({
                if (resumed && directWanted && directTicket != null && !hotspotLink.active && !directConnecting) reconnectDirect()
            }, 500)
        }
    }

    override fun onPause() {
        super.onPause()
        resumed = false
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (::previewView.isInitialized && ::rootView.isInitialized) {
            // 横竖屏切换不重建界面：只重算边距/底部栏宽度，并让预览按新的屏幕宽高重新自适应
            applyInsets(lastTopInset, lastBottomInset)
            previewView.invalidate()
            rootView.requestApplyInsets()
        }
    }

    override fun onDestroy() {
        alive = false
        directWanted = false
        try {
            hotspotLink.release(true)
        } catch (_: Exception) {
        }
        try {
            linkDlg?.dismiss()
        } catch (_: Exception) {
        }
        linkDlg = null
        try {
            qrScanner?.closeQuietly()
        } catch (_: Exception) {
        }
        qrScanner = null
        authDialog?.dismiss()
        authDialog = null
        handler.removeCallbacksAndMessages(null)
        previewView.bitmap = null
        frameBitmap?.recycle()
        frameBitmap = null
        super.onDestroy()
    }

    /* ================= 配置 / 记录 持久化 ================= */

    private fun loadConfig() {
        cfgHost = prefs.getString("host", "") ?: ""
        cfgPort = prefs.getInt("port", 8765)
        cfgPrefix = prefs.getString("prefix", "1218") ?: "1218"
        cfgMaxSec = prefs.getInt("max_sec", 20)
        cfgEachSec = prefs.getInt("each_sec", 12)
        cfgRounds = prefs.getInt("rounds", 3)
        cfgAutoSave = if (prefs.contains("auto_save")) prefs.getBoolean("auto_save", true) else prefs.getBoolean("auto_pull", true)
        cfgPreviewLevel = previewLevelById(prefs.getString("preview_level", "standard") ?: "standard").id
        cfgPwd = prefs.getString("admin_pwd", "") ?: ""
        handledKeys.clear()
        prefs.getString("handled_keys", "")?.split("\n")?.forEach { if (it.isNotBlank()) handledKeys.add(it) }
    }

    private fun recordsFile(): File = File(filesDir, "记录表.csv")

    private val RECORD_HEADER = "时间,任务,片段,时长ms,字节数,sha256,校验,文件,相册保存,相册文件"

    private fun loadRecords() {
        try {
            val f = recordsFile()
            if (f.isFile) {
                f.readLines(Charsets.UTF_8).drop(1).forEach { if (it.isNotBlank()) recordLines.add(it) }
            }
        } catch (e: Exception) {
        }
    }

    private fun appendRecord(rc: JSONObject, ok: Boolean, f: File, g: Gallery.Result?) {
        val fo = rc.o("file")
        val t = SimpleDateFormat("MM-dd HH:mm:ss", Locale.US).format(Date())
        val cols = listOf(
            t,
            rc.s("task_id"),
            rc.s("segment_id"),
            (fo?.l("duration_ms", 0) ?: 0).toString(),
            (fo?.l("size_bytes", 0) ?: 0).toString(),
            fo?.s("sha256") ?: "",
            if (ok) "通过" else "未通过",
            f.absolutePath,
            when {
                g == null -> "未存"
                g.saved -> "已存"
                else -> "失败(${g.error})"
            },
            g?.displayName ?: ""
        )
        val line = cols.joinToString(",")
        recordLines.add(line)
        try {
            val rf = recordsFile()
            if (!rf.exists()) {
                rf.writeText(RECORD_HEADER + "\n", Charsets.UTF_8)
            } else {
                // 旧文件表头只有 8 列时补成新表头，已有行原样保留（旧行缺的两列按空处理）
                val lines = rf.readLines(Charsets.UTF_8)
                if (lines.firstOrNull() != RECORD_HEADER) {
                    val fixed = ArrayList<String>()
                    fixed.add(RECORD_HEADER)
                    fixed.addAll(lines.drop(1))
                    rf.writeText(fixed.joinToString("\n") + "\n", Charsets.UTF_8)
                }
            }
            rf.appendText(line + "\n", Charsets.UTF_8)
        } catch (e: Exception) {
            log("记录表写入失败：${e.message}")
        }
    }

    private fun exportRecords() {
        val rf = recordsFile()
        if (!rf.exists()) {
            toast("还没有记录可导出")
            return
        }
        val dir = getExternalFilesDir(null) ?: filesDir
        val out = File(dir, "记录表.csv")
        try {
            rf.copyTo(out, overwrite = true)
            exportedPath = out.absolutePath
            log("已导出记录表：${out.absolutePath}")
            toast("记录表已导出")
        } catch (e: Exception) {
            log("导出失败：${e.message}")
            toast("导出失败")
        }
    }

    private fun openSaveDir() {
        val dir = getExternalFilesDir(null) ?: filesDir
        try {
            val i = Intent(Intent.ACTION_VIEW)
            i.setDataAndType(Uri.fromFile(dir), "resource/folder")
            startActivity(i)
        } catch (e: Exception) {
            log("保存目录：${dir.absolutePath}")
            toast("系统没有可用文件管理器，目录已写入日志")
        }
    }

    private fun formatRecLine(line: String): String {
        val p = line.split(",")
        if (p.size < 8) return line
        val dur = p[3].toLongOrNull() ?: 0L
        val size = p[4].toLongOrNull() ?: 0L
        val gal = when (p.getOrNull(8)) {
            "已存" -> "  相册✓"
            null, "", "未存" -> ""
            else -> "  相册✗"
        }
        return "${p[0]}  ${p[1]}/${p[2]}  ${clockMs(dur)}  ${MB(size)}  ${if (p[6] == "通过") "校验✓" else "校验✗"}$gal"
    }

    /* ================= 主界面 ================= */

    private fun d(v: Int): Int = Ui.dp(this, v)

    private val C_BG = Color.parseColor("#05060A")
    private val C_GLASS = Color.parseColor("#B3161822")
    private val C_GLASS_BORDER = Color.parseColor("#2EFFFFFF")
    private val C_DOCK_BG = Color.parseColor("#17FFFFFF")
    private val C_DOCK_BORDER = Color.parseColor("#2BFFFFFF")
    private val C_TEXT_DIM = Color.parseColor("#B8FFFFFF")
    private val C_TEXT_HINT = Color.parseColor("#9EFFFFFF")
    private val C_ICON_IDLE = Color.parseColor("#D9FFFFFF")
    private val C_ACTIVE = Color.parseColor("#FF9A9E")
    private val C_ACTIVE_ICON = Color.parseColor("#FF8A8F")
    private val C_RED = Color.parseColor("#FF5A5F")
    private val C_GREEN = Color.parseColor("#4ADE80")
    private val C_AMBER = Color.parseColor("#FBBF24")
    private val C_GRAY_DOT = Color.parseColor("#8A90A2")
    private val C_STATE_NEUTRAL = Color.parseColor("#A8B0C4")

    private class DockHolder(val wrap: FrameLayout, val icon: ImageView, val label: TextView)

    /** 全屏取景：保持比例铺满整块屏幕（多余部分裁掉），无画面时透明，露出背后的环境光晕 */
    private inner class PreviewView : View(this@MainActivity) {
        var bitmap: Bitmap? = null
        var rot: Int = 0
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
        private val dst = RectF()

        override fun onDraw(canvas: Canvas) {
            val b = bitmap ?: return
            val bw = b.width.toFloat()
            val bh = b.height.toFloat()
            val swap = rot == 90 || rot == 270
            val dw = if (swap) bh else bw
            val dh = if (swap) bw else bh
            if (dw <= 0f || dh <= 0f || width == 0 || height == 0) return
            // 自适应屏幕：画面方向和屏幕方向一致时铺满裁切（占满面积）；方向不一致时完整显示不裁切（留边）
            val viewPortrait = height >= width
            val framePortrait = dh >= dw
            val s = if (viewPortrait == framePortrait) maxOf(width / dw, height / dh)
            else minOf(width / dw, height / dh)
            dst.set(-bw * s / 2f, -bh * s / 2f, bw * s / 2f, bh * s / 2f)
            canvas.save()
            canvas.translate(width / 2f, height / 2f)
            canvas.rotate(rot.toFloat())
            canvas.drawBitmap(b, null, dst, paint)
            canvas.restore()
        }
    }

    /** 未连接时的底：深空黑 + 紫 / 品红柔光晕 */
    private inner class AmbientView : View(this@MainActivity) {
        private val p = Paint(Paint.ANTI_ALIAS_FLAG)

        override fun onDraw(canvas: Canvas) {
            canvas.drawColor(C_BG)
            val w = width.toFloat()
            val h = height.toFloat()
            glow(canvas, w * 0.22f, h * 0.24f, d(230).toFloat(), 0x6658FF, 0.42f)
            glow(canvas, w * 0.84f, h * 0.68f, d(240).toFloat(), 0xC23BFF, 0.26f)
            glow(canvas, w * 0.14f, h * 0.86f, d(170).toFloat(), 0x2F6BFF, 0.16f)
        }

        private fun glow(c: Canvas, cx: Float, cy: Float, r: Float, rgb: Int, a: Float) {
            val r0 = (rgb shr 16) and 0xFF
            val g0 = (rgb shr 8) and 0xFF
            val b0 = rgb and 0xFF
            val center = Color.argb((255 * a).toInt(), r0, g0, b0)
            val edge = Color.argb(0, r0, g0, b0)
            p.shader = RadialGradient(cx, cy, r, intArrayOf(center, edge), floatArrayOf(0f, 1f), Shader.TileMode.CLAMP)
            c.drawCircle(cx, cy, r, p)
        }
    }

    /** 中央大圆按钮外圈：彩色渐变光环 + 渐变描边 */
    private inner class HaloRingView : View(this@MainActivity) {
        private val halo = Paint(Paint.ANTI_ALIAS_FLAG)
        private val ring = Paint(Paint.ANTI_ALIAS_FLAG)
        private val colors = intArrayOf(
            Color.parseColor("#8B6BFF"), Color.parseColor("#4CC9F0"),
            Color.parseColor("#FF5BB0"), Color.parseColor("#FFC46B"), Color.parseColor("#8B6BFF")
        )
        private val pos = floatArrayOf(0f, 0.28f, 0.52f, 0.78f, 1f)

        init {
            setLayerType(LAYER_TYPE_SOFTWARE, null)
        }

        override fun onDraw(canvas: Canvas) {
            val cx = width / 2f
            val cy = height / 2f
            val r = width / 2f
            if (r <= 0f) return
            val mx = Matrix()
            mx.setRotate(140f, cx, cy)

            val hs = SweepGradient(cx, cy, colors, pos)
            hs.setLocalMatrix(mx)
            halo.shader = hs
            halo.alpha = 200
            halo.maskFilter = BlurMaskFilter(d(16).toFloat(), BlurMaskFilter.Blur.NORMAL)
            canvas.drawCircle(cx, cy, r - d(6).toFloat(), halo)

            val rs = SweepGradient(cx, cy, colors, pos)
            rs.setLocalMatrix(mx)
            ring.shader = rs
            ring.alpha = 255
            canvas.drawCircle(cx, cy, r - 0.5f * d(1), ring)
        }
    }

    /** 取景角标的 L 形边 */
    private inner class CornerView(private val atTop: Boolean, private val atLeft: Boolean) : View(this@MainActivity) {
        private val p = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.parseColor("#B3FFFFFF")
            style = Paint.Style.STROKE
            strokeWidth = d(2).toFloat()
            strokeCap = Paint.Cap.ROUND
        }

        override fun onDraw(canvas: Canvas) {
            val w = width.toFloat()
            val h = height.toFloat()
            val o = d(1).toFloat()
            val y = if (atTop) o else h - o
            val x = if (atLeft) o else w - o
            if (atLeft) canvas.drawLine(x, y, w - o, y, p) else canvas.drawLine(x, y, o, y, p)
            if (atTop) canvas.drawLine(x, y, x, h - o, p) else canvas.drawLine(x, y, x, o, p)
        }
    }

    private fun glassPill(): LinearLayout {
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        row.gravity = Gravity.CENTER_VERTICAL
        row.background = Ui.round(this, C_GLASS, 100f, C_GLASS_BORDER, 1f)
        row.setPadding(d(13), 0, d(13), 0)
        return row
    }

    private fun fillPill(row: LinearLayout, dot: View, label: TextView) {
        dot.layoutParams = LinearLayout.LayoutParams(d(7), d(7)).apply { rightMargin = d(7) }
        row.addView(dot)
        label.textSize = 12f
        label.setTextColor(Color.WHITE)
        label.includeFontPadding = false
        label.setTypeface(Typeface.DEFAULT, Typeface.BOLD)
        row.addView(label)
    }

    /** 底部悬浮玻璃 Dock：9 个图标 + 文字（连接 / 设备 / 录制 / 拍照 / 片段 / 回执 / 校验 / 连跑 / 日志） */
    private fun buildDock(): LinearLayout {
        val bar = LinearLayout(this)
        bar.orientation = LinearLayout.HORIZONTAL
        bar.gravity = Gravity.CENTER_VERTICAL
        bar.background = Ui.round(this, C_DOCK_BG, 34f, C_DOCK_BORDER, 1f)
        bar.elevation = d(12).toFloat()
        bar.setPadding(d(4), 0, d(4), 0)
        val items: List<Triple<String, Int, () -> Unit>> = listOf(
            Triple("连接", R.drawable.ic_link) { openConnectSheet() },
            Triple("设备", R.drawable.ic_camera) { openDeviceSheet() },
            Triple("录制", R.drawable.ic_record) { openRecordSheet() },
            Triple("拍照", R.drawable.ic_shutter) { photoCenter.open() },
            Triple("片段", R.drawable.ic_film) { openClipsSheet() },
            Triple("回执", R.drawable.ic_receipt) { openReceiptSheet() },
            Triple("校验", R.drawable.ic_check) { openVerifySheet() },
            Triple("连跑", R.drawable.ic_run) { openRunSheet() },
            Triple("日志", R.drawable.ic_list) { openLogSheet() }
        )
        for ((name, iconRes, fn) in items) {
            val col = LinearLayout(this)
            col.orientation = LinearLayout.VERTICAL
            col.gravity = Gravity.CENTER_HORIZONTAL
            col.isClickable = true
            col.setOnClickListener { fn() }

            val wrap = FrameLayout(this)
            val img = ImageView(this)
            img.setImageResource(iconRes)
            img.setColorFilter(C_ICON_IDLE)
            wrap.addView(img, FrameLayout.LayoutParams(d(21), d(21), Gravity.CENTER))
            col.addView(wrap, LinearLayout.LayoutParams(d(32), d(32)))

            val label = TextView(this)
            label.text = name
            label.textSize = 10f
            label.setTextColor(C_TEXT_DIM)
            label.includeFontPadding = false
            label.gravity = Gravity.CENTER
            label.setPadding(0, d(3), 0, 0)
            col.addView(label, LinearLayout.LayoutParams(WC, WC))

            bar.addView(col, LinearLayout.LayoutParams(0, WC, 1f))
            dockHolders[name] = DockHolder(wrap, img, label)
        }
        return bar
    }

    private fun updateDock(active: String?) {
        if (active == dockActive) return
        dockActive = active
        for ((name, h) in dockHolders) {
            if (name == active) {
                h.wrap.background = Ui.round(this, Color.parseColor("#33FF565C"), 100f)
                h.icon.setColorFilter(C_ACTIVE_ICON)
                h.label.setTextColor(C_ACTIVE)
                h.label.setTypeface(Typeface.DEFAULT, Typeface.BOLD)
            } else {
                h.wrap.background = null
                h.icon.setColorFilter(C_ICON_IDLE)
                h.label.setTextColor(C_TEXT_DIM)
                h.label.setTypeface(Typeface.DEFAULT, Typeface.NORMAL)
            }
        }
    }

    /** 未连接时画面中央的大圆按钮：彩色光环 + 深色玻璃芯，点一下直接弹出 IP 输入 */
    private fun buildBigConnectButton(): FrameLayout {
        val wrap = FrameLayout(this)
        wrap.addView(HaloRingView(), FrameLayout.LayoutParams(d(170), d(170), Gravity.CENTER))

        val core = LinearLayout(this)
        core.orientation = LinearLayout.VERTICAL
        core.gravity = Gravity.CENTER_HORIZONTAL
        core.background = object : Drawable() {
            private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
            private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                style = Paint.Style.STROKE
                strokeWidth = d(1).toFloat()
                color = Color.parseColor("#40FFFFFF")
            }

            override fun draw(canvas: Canvas) {
                val b = bounds
                val r = b.width() / 2f
                val cx = b.exactCenterX()
                val cy = b.exactCenterY()
                fill.shader = RadialGradient(
                    b.left + b.width() * 0.32f, b.top + b.height() * 0.26f, r * 1.2f,
                    intArrayOf(Color.parseColor("#6A6FA8"), Color.parseColor("#121422")),
                    floatArrayOf(0f, 0.72f), Shader.TileMode.CLAMP
                )
                canvas.drawCircle(cx, cy, r - 0.5f * d(1), fill)
                canvas.drawCircle(cx, cy, r - 0.5f * d(1), stroke)
            }

            override fun setAlpha(alpha: Int) {}
            override fun setColorFilter(colorFilter: ColorFilter?) {}
            @Deprecated("Deprecated in Java")
            override fun getOpacity(): Int = PixelFormat.TRANSLUCENT
        }
        core.elevation = d(10).toFloat()

        val icon = ImageView(this)
        icon.setImageResource(R.drawable.ic_link)
        icon.setColorFilter(Color.WHITE)
        core.addView(icon, LinearLayout.LayoutParams(d(30), d(30)))

        val title = TextView(this)
        title.text = "连接拍摄端"
        title.textSize = 16f
        title.setTextColor(Color.WHITE)
        title.typeface = Typeface.DEFAULT_BOLD
        title.includeFontPadding = false
        title.letterSpacing = 0.08f
        title.gravity = Gravity.CENTER
        val lpTitle = LinearLayout.LayoutParams(WC, WC)
        lpTitle.topMargin = d(9)
        core.addView(title, lpTitle)

        val sub = TextView(this)
        sub.text = "点这里填写 IP"
        sub.textSize = 10.5f
        sub.setTextColor(Color.parseColor("#B8FFFFFF"))
        sub.includeFontPadding = false
        sub.gravity = Gravity.CENTER
        val lpSub = LinearLayout.LayoutParams(WC, WC)
        lpSub.topMargin = d(6)
        core.addView(sub, lpSub)

        core.isClickable = true
        core.setOnClickListener { openConnectSheet(focusInput = true) }
        wrap.addView(core, FrameLayout.LayoutParams(d(160), d(160), Gravity.CENTER))
        return wrap
    }

    private fun netFailText(b: Backend): String {
        if (Build.VERSION.SDK_INT >= 37 && !hasLocalNetPerm()) {
            return "未允许「附近的设备」权限\n点下方按钮授权后再试"
        }
        val e = b.lastError()
        if (e.isNotEmpty()) return "原因：$e"
        return "请确认拍摄端已开启，且两台手机在同一 Wi-Fi"
    }

    private fun buildUi() {
        val root = FrameLayout(this)
        rootView = root
        root.setBackgroundColor(C_BG)

        // 底层：环境光晕 + 全屏取景
        root.addView(AmbientView(), FrameLayout.LayoutParams(MP, MP))
        previewView = PreviewView()
        root.addView(previewView, FrameLayout.LayoutParams(MP, MP))

        // 上下渐变压暗，保证胶囊文字可读
        topShade = View(this)
        topShade.background = GradientDrawable(
            GradientDrawable.Orientation.TOP_BOTTOM,
            intArrayOf(Color.parseColor("#9E000000"), Color.parseColor("#00000000"))
        )
        root.addView(topShade, FrameLayout.LayoutParams(MP, d(160), Gravity.TOP))
        bottomShade = View(this)
        bottomShade.background = GradientDrawable(
            GradientDrawable.Orientation.BOTTOM_TOP,
            intArrayOf(Color.parseColor("#B8000000"), Color.parseColor("#00000000"))
        )
        root.addView(bottomShade, FrameLayout.LayoutParams(MP, d(220), Gravity.BOTTOM))
        topShade.visibility = View.GONE
        bottomShade.visibility = View.GONE

        // 取景角标（居中、略高于正中）
        reticle = FrameLayout(this)
        reticle.addView(CornerView(true, true), FrameLayout.LayoutParams(d(24), d(24), Gravity.TOP or Gravity.START))
        reticle.addView(CornerView(true, false), FrameLayout.LayoutParams(d(24), d(24), Gravity.TOP or Gravity.END))
        reticle.addView(CornerView(false, true), FrameLayout.LayoutParams(d(24), d(24), Gravity.BOTTOM or Gravity.START))
        reticle.addView(CornerView(false, false), FrameLayout.LayoutParams(d(24), d(24), Gravity.BOTTOM or Gravity.END))
        root.addView(reticle, FrameLayout.LayoutParams(d(150), d(150), Gravity.CENTER))
        reticle.translationY = -d(42).toFloat()
        reticle.visibility = View.GONE

        // 顶部两枚玻璃胶囊
        topRow = FrameLayout(this)
        val livePill = glassPill()
        liveDot = View(this)
        liveText = TextView(this)
        fillPill(livePill, liveDot, liveText)
        topRow.addView(livePill, FrameLayout.LayoutParams(WC, d(32), Gravity.START))
        val statePill = glassPill()
        stateDot = View(this)
        stateText = TextView(this)
        fillPill(statePill, stateDot, stateText)
        topRow.addView(statePill, FrameLayout.LayoutParams(WC, d(32), Gravity.END))
        val lpTop = FrameLayout.LayoutParams(MP, d(32), Gravity.TOP)
        lpTop.leftMargin = d(14)
        lpTop.rightMargin = d(14)
        lpTop.topMargin = d(60)
        root.addView(topRow, lpTop)

        // 预览左下角信息胶囊
        infoChip = TextView(this)
        infoChip.textSize = 11f
        infoChip.setTextColor(Color.WHITE)
        infoChip.setTypeface(Typeface.DEFAULT, Typeface.BOLD)
        infoChip.includeFontPadding = false
        infoChip.gravity = Gravity.CENTER
        infoChip.background = Ui.round(this, C_GLASS, 100f, C_GLASS_BORDER, 1f)
        infoChip.setPadding(d(12), 0, d(12), 0)
        val lpInfo = FrameLayout.LayoutParams(WC, d(30), Gravity.BOTTOM or Gravity.START)
        lpInfo.leftMargin = d(14)
        lpInfo.bottomMargin = d(92) + d(38)   // 比清晰度胶囊高一排，两行长文字也不会重叠
        root.addView(infoChip, lpInfo)
        infoChip.visibility = View.GONE

        // 预览右下角：清晰度胶囊（点一下弹出 4 档选择）
        qualityChip = TextView(this)
        qualityChip.textSize = 11f
        qualityChip.setTextColor(Color.WHITE)
        qualityChip.setTypeface(Typeface.DEFAULT, Typeface.BOLD)
        qualityChip.includeFontPadding = false
        qualityChip.gravity = Gravity.CENTER
        qualityChip.background = Ui.round(this, C_GLASS, 100f, C_GLASS_BORDER, 1f)
        qualityChip.setPadding(d(12), 0, d(12), 0)
        qualityChip.text = "清晰度 · 标准 ›"
        qualityChip.isClickable = true
        qualityChip.setOnClickListener { openQualitySheet() }
        val lpQuality = FrameLayout.LayoutParams(WC, d(30), Gravity.BOTTOM or Gravity.END)
        lpQuality.rightMargin = d(14)
        lpQuality.bottomMargin = d(92)
        root.addView(qualityChip, lpQuality)

        // 中央：提示胶囊 + 大圆按钮 + 说明 / 失败原因
        centerBox = LinearLayout(this)
        centerBox.orientation = LinearLayout.VERTICAL
        centerBox.gravity = Gravity.CENTER_HORIZONTAL

        kicker = TextView(this)
        kicker.textSize = 12.5f
        kicker.setTextColor(Color.parseColor("#CCFFFFFF"))
        kicker.includeFontPadding = false
        kicker.gravity = Gravity.CENTER
        kicker.background = Ui.round(this, Color.parseColor("#12FFFFFF"), 100f, Color.parseColor("#1AFFFFFF"), 1f)
        kicker.setPadding(d(14), d(7), d(14), d(7))
        centerBox.addView(kicker, LinearLayout.LayoutParams(WC, WC))

        bigConnect = buildBigConnectButton()
        val lpBig = LinearLayout.LayoutParams(WC, WC)
        lpBig.topMargin = d(30)
        centerBox.addView(bigConnect, lpBig)

        emptyHint = TextView(this)
        emptyHint.textSize = 11.5f
        emptyHint.setTextColor(C_TEXT_HINT)
        emptyHint.includeFontPadding = false
        emptyHint.gravity = Gravity.CENTER
        emptyHint.setLineSpacing(d(3).toFloat(), 1f)
        emptyHint.setPadding(d(28), 0, d(28), 0)
        emptyHint.isClickable = true
        emptyHint.setOnClickListener { openConnectSheet(focusInput = false) }
        val lpHint = LinearLayout.LayoutParams(MP, WC)
        lpHint.topMargin = d(32)
        centerBox.addView(emptyHint, lpHint)

        root.addView(centerBox, FrameLayout.LayoutParams(MP, WC, Gravity.CENTER))
        centerBox.translationY = -d(22).toFloat()

        // 底部悬浮玻璃 Dock
        dock = buildDock()
        val lpDock = FrameLayout.LayoutParams(MP, d(68), Gravity.BOTTOM)
        lpDock.leftMargin = d(14)
        lpDock.rightMargin = d(14)
        lpDock.bottomMargin = d(24)
        root.addView(dock, lpDock)

        root.setOnApplyWindowInsetsListener { _, insets ->
            val top: Int
            val bottomInset: Int
            if (Build.VERSION.SDK_INT >= 30) {
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
                top = bars.top
                bottomInset = bars.bottom
            } else {
                @Suppress("DEPRECATION")
                top = insets.systemWindowInsetTop
                @Suppress("DEPRECATION")
                bottomInset = insets.systemWindowInsetBottom
            }
            lastTopInset = top
            lastBottomInset = bottomInset
            applyInsets(top, bottomInset)
            insets
        }
        setContentView(root)
        applyInsets(0, 0)
    }

    /** 让预览铺满到状态栏/导航栏后面，只把胶囊和 Dock 挪到安全区域里 */
    private fun applyInsets(top: Int, bottomInset: Int) {
        (topRow.layoutParams as? ViewGroup.MarginLayoutParams)?.let {
            it.topMargin = top + d(8)
            topRow.layoutParams = it
        }
        (dock.layoutParams as? FrameLayout.LayoutParams)?.let {
            val land = resources.configuration.orientation == Configuration.ORIENTATION_LANDSCAPE
            val screenW = resources.displayMetrics.widthPixels
            it.gravity = if (land) Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL else Gravity.BOTTOM
            it.width = if (land) minOf(d(560), (screenW - d(28)).coerceAtLeast(d(240))) else MP
            it.leftMargin = if (land) 0 else d(14)
            it.rightMargin = if (land) 0 else d(14)
            it.bottomMargin = bottomInset + d(10)
            dock.layoutParams = it
        }
        (infoChip.layoutParams as? ViewGroup.MarginLayoutParams)?.let {
            it.bottomMargin = bottomInset + d(10) + d(68) + d(14) + d(38)
            infoChip.layoutParams = it
        }
        (qualityChip.layoutParams as? ViewGroup.MarginLayoutParams)?.let {
            it.bottomMargin = bottomInset + d(10) + d(68) + d(14)
            qualityChip.layoutParams = it
        }
        (topShade.layoutParams as? FrameLayout.LayoutParams)?.let {
            it.height = top + d(160)
        }
        (bottomShade.layoutParams as? FrameLayout.LayoutParams)?.let {
            it.height = bottomInset + d(220)
        }
    }

    private fun updateMainUi() {
        val b = backend
        // 被新设备接管 / 拍摄端要求重新验证：任何一次请求收到 401 就自动下线
        if (b != null && !b.isDemo && !authPending) {
            val ae = b.lastAuthError()
            if (ae.isNotEmpty()) {
                handleAuthLost(ae)
                return
            }
        }
        if (b != null && !b.isDemo && !online && !authPending) {
            val et = if (Build.VERSION.SDK_INT >= 37 && !hasLocalNetPerm()) "未授予局域网权限（ACCESS_LOCAL_NETWORK）" else b.lastError()
            if (et.isNotEmpty() && et != lastLoggedErr) {
                lastLoggedErr = et
                log("连接失败：$et")
            }
        } else if (online) {
            lastLoggedErr = ""
        }
        val hasFrame = frameBitmap != null && curFrame != null
        if (hasFrame) {
            val f = curFrame!!
            centerBox.visibility = View.GONE
            reticle.visibility = View.VISIBLE
            infoChip.visibility = View.VISIBLE
            topShade.visibility = View.VISIBLE
            bottomShade.visibility = View.VISIBLE
            val stalled = SystemClock.elapsedRealtime() - lastNewSeqAt > 2500
            liveDot.background = Ui.round(this, if (stalled) C_AMBER else C_GREEN, 100f)
            liveText.text = if (stalled) "画面停滞" else "实时"
            liveText.setTextColor(Color.WHITE)
            val swap = f.rot == 90 || f.rot == 270
            val dw = if (swap) f.h else f.w
            val dh = if (swap) f.w else f.h
            infoChip.text = "${dw}×${dh} · ${if (swap) "竖拍" else "横拍"}"
        } else {
            centerBox.visibility = View.VISIBLE
            reticle.visibility = View.GONE
            infoChip.visibility = View.GONE
            topShade.visibility = View.GONE
            bottomShade.visibility = View.GONE
            val showBig = b == null || (!b.isDemo && !online && !authPending)
            bigConnect.visibility = if (showBig) View.VISIBLE else View.GONE
            liveDot.background = Ui.round(this, C_GRAY_DOT, 100f)
            liveText.text = "离线"
            liveText.setTextColor(Color.WHITE)
            when {
                b == null -> {
                    if (authPending && authConfirming) {
                        kicker.text = "等待本机确认授权…"
                        emptyHint.visibility = View.VISIBLE
                        emptyHint.setTextColor(C_AMBER)
                        emptyHint.text = "请在授权确认框里点【允许】，才会连接拍摄端"
                    } else if (noticeTitle.isNotEmpty()) {
                        kicker.text = noticeTitle
                        emptyHint.visibility = View.VISIBLE
                        emptyHint.setTextColor(Color.parseColor("#FCA5A5"))
                        emptyHint.text = noticeText
                    } else {
                        kicker.text = "同一 Wi-Fi · 输入拍摄端手机的 IP"
                        emptyHint.visibility = View.VISIBLE
                        emptyHint.setTextColor(C_TEXT_HINT)
                        emptyHint.text = "没有拍摄端？可在「连接」里打开演示模式"
                    }
                }
                authPending -> {
                    if (b.isDemo) {
                        kicker.text = "演示设备验证中…"
                        emptyHint.visibility = View.GONE
                    } else if (authConfirming) {
                        kicker.text = "等待本机确认授权…"
                        emptyHint.visibility = View.VISIBLE
                        emptyHint.setTextColor(C_AMBER)
                        emptyHint.text = "请在授权确认框里点【允许】，才会连接拍摄端"
                    } else {
                        kicker.text = "正在连接拍摄端…"
                        emptyHint.visibility = View.VISIBLE
                        emptyHint.setTextColor(C_AMBER)
                        emptyHint.text = "正在验证管理员密码，请稍候"
                    }
                }
                !online -> {
                    if (b.isDemo) {
                        kicker.text = "演示设备准备中…"
                        emptyHint.visibility = View.GONE
                    } else {
                        kicker.text = "连不上 ${b.label}"
                        emptyHint.visibility = View.VISIBLE
                        emptyHint.setTextColor(Color.parseColor("#FCA5A5"))
                        emptyHint.text = netFailText(b)
                    }
                }
                else -> {
                    kicker.text = "等待画面…"
                    emptyHint.visibility = View.GONE
                }
            }
        }
        // 右上角状态胶囊
        val dot: Int
        val label: String
        when {
            b == null -> {
                if (authPending && authConfirming) {
                    dot = C_AMBER
                    label = "等待授权"
                } else {
                    dot = C_GRAY_DOT
                    label = "未连接"
                }
            }
            authPending -> {
                dot = C_AMBER
                label = if (b.isDemo) "验证中" else if (authConfirming) "等待授权" else "连接中"
            }
            b.isDemo -> {
                dot = if (online) C_GREEN else C_GRAY_DOT
                label = if (online) "演示 · ${stateCn(curState)}" else "演示"
            }
            !online -> {
                dot = Color.parseColor("#FF8A8F")
                label = "连接断开"
            }
            curState == "RECORDING" -> {
                dot = C_RED
                label = "录制中 ${clockMs(curElapsed)}"
            }
            curState == "STARTING" || curState == "FINALIZING" -> {
                dot = C_AMBER
                label = stateCn(curState)
            }
            curState == "FAILED" -> {
                dot = C_RED
                label = "失败"
            }
            else -> {
                dot = C_STATE_NEUTRAL
                label = stateCn(curState)
            }
        }
        stateDot.background = Ui.round(this, dot, 100f)
        stateText.text = label
        stateText.setTextColor(Color.WHITE)
        qualityChip.text = qualityChipText()
        updateDock(if (curState == "RECORDING") "录制" else null)
    }

    /* ================= 轮询线程 ================= */

    private fun startPollers() {
        Thread { previewLoop() }.start()
        Thread { statusLoop() }.start()
    }

    private fun previewLoop() {
        while (alive) {
            val b = backend
            if (b == null || !b.authorized) {
                nap(120)
                continue
            }
            val f = try {
                b.preview()
            } catch (e: Exception) {
                null
            }
            if (f != null && f.jpeg.isNotEmpty()) {
                val bmp = try {
                    BitmapFactory.decodeByteArray(f.jpeg, 0, f.jpeg.size)
                } catch (e: Exception) {
                    null
                } catch (e: OutOfMemoryError) {
                    null
                }
                if (bmp != null) {
                    runOnUiThread {
                        if (backend === b) onFrame(f, bmp) else bmp.recycle()
                    }
                }
            }
            nap(if (b.isDemo) 100 else 45)
        }
    }

    private fun statusLoop() {
        var iter = 0
        while (alive) {
            val b = backend
            if (b == null || !b.authorized) {
                nap(150)
                continue
            }
            val st = try {
                b.status()
            } catch (e: Exception) {
                null
            }
            runOnUiThread {
                if (backend === b) onStatus(st)
            }
            if (iter % 4 == 0) {
                val t0 = SystemClock.elapsedRealtime()
                val h = try {
                    b.health()
                } catch (e: Exception) {
                    null
                }
                val rtt = (SystemClock.elapsedRealtime() - t0).toInt()
                runOnUiThread {
                    if (backend === b) {
                        health = h
                        if (h != null) {
                            online = true
                            healthRttMs = rtt
                            syncLevelFromHealth(h)
                        } else if (!b.isDemo) {
                            online = false
                        }
                    }
                }
            }
            iter++
            nap(if (b.isDemo) 150 else 500)
        }
    }

    private fun onFrame(f: Frame, bmp: Bitmap) {
        val prev = frameBitmap
        frameBitmap = bmp
        curFrame = f
        previewView.bitmap = bmp
        previewView.rot = f.rot
        previewView.invalidate()
        if (prev != null && prev !== bmp) prev.recycle()
        if (f.seq != lastSeq) {
            lastSeq = f.seq
            lastNewSeqAt = SystemClock.elapsedRealtime()
        }
        if (!online) online = true
    }

    private fun clearFrame() {
        previewView.bitmap = null
        previewView.invalidate()
        frameBitmap?.recycle()
        frameBitmap = null
        curFrame = null
        lastSeq = -1
        lastNewSeqAt = SystemClock.elapsedRealtime()
    }

    private fun onStatus(st: JSONObject?) {
        val b = backend
        if (st == null) {
            if (b != null && !b.isDemo) online = false
            return
        }
        if (!online) online = true
        val ns = st.s("state").ifEmpty { "IDLE" }
        if (ns != curState) {
            if (curState.isNotEmpty() && (ns == "DONE" || ns == "RECORDING")) {
                log("状态：${stateCn(curState)} → ${stateCn(ns)}")
            }
            curState = ns
        }
        val cur = st.o("current")
        if (cur != null && cur.length() > 0) {
            curTask = cur.s("task_id")
            curSeg = cur.s("segment_id")
            curElapsed = cur.l("elapsed_ms", 0)
            curMax = cur.l("max_duration_ms", 20000).coerceAtLeast(1000)
        } else {
            curTask = ""
            curSeg = ""
            curElapsed = 0L
        }
        val lr = st.o("last_receipt")
        if (lr != null && lr.length() > 0 && lr.s("receipt_type") == "stop") {
            lastReceipt = lr
            maybeAutoSave(lr)
        }
    }

    /* ================= 连接 ================= */

    private fun connect(b: Backend, quiet: Boolean = false) {
        backend = b
        online = false
        health = null
        lastReceipt = null
        lastClipFile = null
        lastVerify = null
        lastPullFor = ""
        curState = "IDLE"
        curTask = ""
        curSeg = ""
        curElapsed = 0L
        eventsTail = null
        lastLoggedErr = ""
        remoteClips = emptyList()
        clipsError = ""
        clipsLoading = false
        clipsFetchedAt = 0L
        synchronized(clipThumbs) { clipThumbs.clear() }
        clearFrame()
        if (!quiet) log("连接 ${b.label}")
    }

    /**
     * 发起连接：先在本机弹出授权确认框，用户在本机点【允许】后才向拍摄端提交密码；
     * 没点之前一直保持等待状态，不自动关闭、不自动断开。auto=true 表示启动时自动发起（静默）。
     */
    private fun startLogin(b: Backend, pwd: String, auto: Boolean = false) {
        if (!b.isDemo) {
            if (authConfirming) return
            authPending = true
            authConfirming = true
            noticeTitle = ""
            noticeText = ""
            lastLoggedErr = ""
            if (!auto) log("等待本机授权确认：是否允许连接 ${b.label}")
            showAuthConfirm(b, pwd, auto)
            return
        }
        beginLogin(b, pwd, auto)
    }

    /** 本机授权确认框：只有本机上的【允许】/【取消】，不点就一等等着（不自动关闭、不自动掉线） */
    private fun showAuthConfirm(b: Backend, pwd: String, auto: Boolean) {
        val dlg = Dialog(this)
        dlg.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
        val card = LinearLayout(this)
        card.orientation = LinearLayout.VERTICAL
        card.setPadding(d(20), d(18), d(20), d(18))
        card.background = Ui.round(this, Ui.CARD, 20f, Ui.LINE)
        add(card, Ui.tv(this, "授权确认", 16f, Ui.TEXT, bold = true))
        add(card, Ui.tv(this, "有设备正在连接这台设备，是否允许本机连接？", 14f, Ui.TEXT, bold = true), topDp = 12)
        val devName = deviceInfo().s("name")
        add(card, Ui.line(this, "本机", devName), topDp = 12)
        add(card, Ui.line(this, "拍摄端", b.label), topDp = 2)
        add(card, Ui.label(this, "点【允许】后才会向拍摄端验证管理员密码。同一时间只允许一台设备控制，验证通过后原来正在连接的设备会自动下线。"), topDp = 12)
        val cancelBtn = Ui.outlineBtn(this, "取消") { }
        val allowBtn = Ui.primaryBtn(this, "允许") { }
        addBtns(card, cancelBtn, allowBtn, topDp = 16)
        dlg.setContentView(card)
        dlg.setCancelable(false)
        dlg.setCanceledOnTouchOutside(false)
        val w = dlg.window!!
        w.setBackgroundDrawable(android.graphics.drawable.ColorDrawable(Color.TRANSPARENT))
        val dm = resources.displayMetrics
        w.setLayout((dm.widthPixels * 0.88f).toInt(), WC)
        allowBtn.setOnClickListener {
            dlg.dismiss()
            authDialog = null
            if (!authConfirming) return@setOnClickListener
            authConfirming = false
            log("已在本机点【允许】，开始验证管理员密码（${b.label}）")
            beginLogin(b, pwd, auto)
            updateMainUi()
        }
        cancelBtn.setOnClickListener {
            dlg.dismiss()
            authDialog = null
            if (!authConfirming) return@setOnClickListener
            authConfirming = false
            authPending = false
            log("已在本机取消连接 ${b.label}，没有向拍摄端发送验证请求")
            toast("已取消连接")
            updateMainUi()
        }
        authDialog = dlg
        dlg.show()
        updateMainUi()
    }

    /** 本机已经点过【允许】：此时才注销旧会话并把密码提交给拍摄端 */
    private fun beginLogin(b: Backend, pwd: String, auto: Boolean) {
        val old = backend
        if (old != null && old !== b && old.authorized) {
            Thread {
                try {
                    old.logout()
                } catch (e: Exception) {
                }
            }.start()
        }
        connect(b, quiet = auto)
        noticeTitle = ""
        noticeText = ""
        authPending = true
        authConfirming = false
        lastLoggedErr = ""
        if (!auto) {
            log(if (b.isDemo) "验证演示设备（默认密码 123456）…" else "验证 ${b.label}：正在提交管理员密码…")
        }
        Thread {
            val res = try {
                b.login(pwd, deviceInfo())
            } catch (e: Exception) {
                0 to null
            }
            runOnUiThread {
                if (backend === b) onLoginResult(b, res.first, res.second, pwd)
                updateMainUi()
            }
        }.start()
    }

    private fun deviceInfo(): JSONObject {
        val id = try {
            Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID) ?: ""
        } catch (e: Exception) {
            ""
        }
        val model = "${Build.MANUFACTURER} ${Build.MODEL}".trim()
        val name = "手机控制端 · " + model.ifEmpty { "安卓手机" }
        return JSONObject().put("id", id.ifEmpty { model }).put("name", name).put("type", "android_control").put("model", model)
    }

    private fun onLoginResult(b: Backend, code: Int, obj: JSONObject?, pwd: String) {
        if (backend !== b) return
        authPending = false
        if (code == 200 && obj != null && obj.optBoolean("accepted", false)) {
            cfgPwd = pwd
            prefs.edit().putString("admin_pwd", pwd).apply()
            val rep = obj.o("replaced")?.s("name") ?: ""
            log("验证通过：已连接拍摄端" + if (rep.isNotEmpty()) "，原设备「$rep」已自动下线" else "")
            toast(if (rep.isNotEmpty()) "已连接，原设备「$rep」已自动下线" else "已连接拍摄端")
            return
        }
        val fr = obj?.s("fail_reason") ?: ""
        val title: String
        val text: String
        when {
            code == 401 && fr == "WRONG_PASSWORD" -> {
                val left = obj?.i("attempts_left", -1) ?: -1
                title = "密码不对"
                text = "管理员密码不对，请点中间按钮重新填写拍摄端「参数 → 管理员密码」里的密码" +
                    (if (left in 1..5) "（再错 $left 次会暂时锁定 30 秒）" else "")
            }
            code == 429 || fr == "TOO_MANY_ATTEMPTS" -> {
                val sec = ((obj?.l("retry_after_ms", 30000L) ?: 30000L) / 1000).coerceAtLeast(1)
                title = "密码尝试过多"
                text = "密码错误次数过多，请 $sec 秒后再试。"
            }
            code == 404 -> {
                title = "拍摄端版本较旧"
                text = "拍摄端需要 0.3.0 及以上版本才支持管理员密码验证，请先把拍摄端手机版升级到新版。"
            }
            code == 0 -> {
                title = "连不上拍摄端"
                text = b.lastError().ifEmpty { "请确认拍摄端已开启，且两台手机在同一 Wi-Fi" }
                log("连接失败：$text")
                dropBackend(title, text)
                return
            }
            else -> {
                title = "连接失败"
                text = obj?.s("error_text").takeUnless { it.isNullOrEmpty() } ?: "HTTP $code"
            }
        }
        log("连接未通过：$text")
        dropBackend(title, text)
        toast(title)
    }

    private fun dropBackend(title: String, text: String) {
        backend = null
        online = false
        health = null
        clearFrame()
        curState = "IDLE"
        curTask = ""
        curSeg = ""
        curElapsed = 0L
        authPending = false
        authConfirming = false
        noticeTitle = title
        noticeText = text
    }

    /** 被新设备接管（SESSION_REPLACED）或拍摄端要求重新验证（AUTH_REQUIRED）：自动下线，不自动重连 */
    private fun handleAuthLost(code: String) {
        val title = if (code == "SESSION_REPLACED") "已被新设备接管，已下线" else "需要重新验证"
        val text = if (code == "SESSION_REPLACED")
            "有一台新设备验证通过并接管了拍摄端，本机已自动断开。要重新控制，请点中间按钮重新输入密码连接。"
        else "拍摄端修改了管理员密码、手动断开了连接或重启了服务，请输入密码重新连接。"
        log("$title：$text")
        dropBackend(title, text)
        toast(title)
    }

    private fun openConnectSheet(focusInput: Boolean = false) {
        sheet("连接", 0.72f) { card, dlg, _ ->
            val hostEdit = Ui.input(this, cfgHost, "手机端 IP，例如 192.168.100.115")
            val portEdit = Ui.input(this, cfgPort.toString(), "8765", numeric = true)
            val pwdEdit = Ui.pwdInput(this, cfgPwd, "拍摄端管理员密码（出厂默认 123456）")
            addField(card, "手机端地址", hostEdit)
            addField(card, "端口", portEdit)
            addField(card, "管理员密码", pwdEdit)
            add(card, Ui.label(this, "先填拍摄端「参数 → 管理员密码」里的密码（出厂默认 123456）。点【连接手机】后会在本机弹出授权确认框，点【允许】才会去连接拍摄端；拍摄端那边不需要任何操作。同一时间只允许一台设备控制，新设备验证通过后旧设备自动下线。"), topDp = 8)
            val remembered = prefs.getString("host", "") ?: ""
            add(card, Ui.label(this, if (remembered.isNotEmpty()) "上次连接：$remembered:${prefs.getInt("port", 8765)}" else "还没有记住的地址"), topDp = 8)
            val b = backend
            val cur = if (b == null) "当前：未连接" else "当前：${b.label}${if (online) "（在线）" else "（未连接）"}"
            add(card, Ui.tv(this, cur, 12f, Ui.TEXT), topDp = 6)

            add(card, Ui.tv(this, "没有路由器？直连拍摄端热点", 13f, Ui.TEXT, bold = true), topDp = 16)
            val directState = if (hotspotLink.active) "当前已直连热点：${hotspotLink.ssid}（${hotspotLink.host}:${hotspotLink.port}）"
            else "拍摄端打开「直连热点」会显示二维码：扫一下自动连上热点，地址和端口自动填好；全程在 App 里完成，不进系统设置"
            add(card, Ui.tv(this, directState, 11f, if (hotspotLink.active) Ui.GREEN else Ui.SUB), topDp = 4)
            add(card, Ui.primaryBtn(this, "扫码直连（扫一下自动填）") {
                val pwd = pwdEdit.text.toString().trim()
                if (pwd.isEmpty()) {
                    toast("请先在上面填拍摄端管理员密码（出厂默认 123456）")
                    return@primaryBtn
                }
                if (!isWifiOn()) {
                    toast("请先打开这台手机的 Wi-Fi 开关，再扫码直连")
                    return@primaryBtn
                }
                dlg.dismiss()
                ensureWifiPerms(REQ_WIFI_CONNECT, permWifiConnect()) { openQrScan(pwd) }
            }, topDp = 10)
            add(card, Ui.outlineBtn(this, "扫描附近热点") {
                val pwd = pwdEdit.text.toString().trim()
                if (pwd.isEmpty()) {
                    toast("请先在上面填拍摄端管理员密码（出厂默认 123456）")
                    return@outlineBtn
                }
                if (!isWifiOn()) {
                    toast("请先打开这台手机的 Wi-Fi 开关，再扫描热点")
                    return@outlineBtn
                }
                dlg.dismiss()
                ensureWifiPerms(REQ_WIFI_SCAN, permWifiScan()) { openWifiListSheet(pwd) }
            }, topDp = 8)

            val permOk = hasLocalNetPerm()
            if (!permOk) {
                add(card, Ui.tv(this, "局域网权限：未允许（Android 17 必须允许「附近的设备」才能连接）", 12f, Ui.RED, bold = true), topDp = 8)
                add(card, Ui.outlineBtn(this, "授予「附近的设备」权限") {
                    pendingAfterPermission = null
                    requestPermissions(arrayOf(LOCAL_NET), REQ_LOCAL_NET)
                }, topDp = 8)
            } else {
                add(card, Ui.label(this, "局域网权限：已允许"), topDp = 8)
            }

            add(card, Ui.primaryBtn(this, "连接手机") {
                val h = hostEdit.text.toString().trim()
                val p = portEdit.text.toString().trim().toIntOrNull() ?: 8765
                val pwd = pwdEdit.text.toString().trim()
                if (h.isEmpty()) {
                    toast("请填写手机端地址")
                    return@primaryBtn
                }
                if (p !in 1..65535) {
                    toast("端口不正确")
                    return@primaryBtn
                }
                if (pwd.isEmpty()) {
                    toast("请填写拍摄端管理员密码（出厂默认 123456）")
                    return@primaryBtn
                }
                cfgHost = h
                cfgPort = p
                cfgPwd = pwd
                prefs.edit().putString("host", h).putInt("port", p).putString("admin_pwd", pwd).apply()
                dlg.dismiss()
                handler.postDelayed({
                    if (ensureLocalNet()) {
                        startLogin(HttpBackend(h, p), pwd)
                    } else {
                        pendingAfterPermission = { startLogin(HttpBackend(h, p), pwd) }
                        log("等待「附近的设备」授权后连接 $h:$p")
                    }
                }, 150)
            }, topDp = 14)

            add(card, Ui.outlineBtn(this, "演示模式（没有手机也能操作）") {
                dlg.dismiss()
                directWanted = false
                directConnecting = false
                directTicket = null
                hotspotLink.release(true)
                // 演示设备固定用出厂密码 123456，不受这里填的拍摄端密码影响
                startLogin(SimBackend(), "123456")
            }, topDp = 8)

            add(card, Ui.outlineBtn(this, "断开连接") {
                val old = backend
                val wasHot = hotspotLink.active
                directWanted = false
                directConnecting = false
                directTicket = null
                try {
                    hotspotLink.release(true)
                } catch (_: Exception) {
                }
                backend = null
                online = false
                clearFrame()
                health = null
                curState = "IDLE"
                curTask = ""
                curSeg = ""
                curElapsed = 0L
                authPending = false
                authConfirming = false
                noticeTitle = ""
                noticeText = ""
                authDialog?.dismiss()
                authDialog = null
                if (old != null && old.authorized) {
                    Thread {
                        try {
                            old.logout()
                        } catch (e: Exception) {
                        }
                    }.start()
                }
                log(if (wasHot) "已断开，并释放了拍摄端热点连接" else "已断开")
                dlg.dismiss()
            }, topDp = 8)

            add(card, Ui.label(this, "连接成功后会自动记住地址，下次打开直接连。演示模式是内置的模拟设备，不会改动已记住的手机地址。"), topDp = 10)

            if (focusInput) {
                hostEdit.requestFocus()
                hostEdit.setSelection(hostEdit.text.length)
                hostEdit.post {
                    try {
                        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as InputMethodManager
                        imm.showSoftInput(hostEdit, InputMethodManager.SHOW_IMPLICIT)
                    } catch (e: Exception) {
                    }
                }
            }
        }
    }

    /* ================= 直连拍摄端热点（扫码 / 扫描 / WifiNetworkSpecifier） ================= */

    private fun isWifiOn(): Boolean {
        return try {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
            wm != null && wm.isWifiEnabled
        } catch (e: Exception) {
            false
        }
    }

    private fun locationEnabled(): Boolean {
        return try {
            val lm = getSystemService(Context.LOCATION_SERVICE) as LocationManager
            if (Build.VERSION.SDK_INT >= 28) lm.isLocationEnabled
            else lm.isProviderEnabled(LocationManager.GPS_PROVIDER) || lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER)
        } catch (e: Exception) {
            true
        }
    }

    /** 直连热点需要的权限：Android 13+ 是「附近的设备」；Android 11/12 是位置信息（精确与大致必须一起申请） */
    private fun permWifiConnect(): Array<String> =
        if (Build.VERSION.SDK_INT >= 33) arrayOf(Manifest.permission.NEARBY_WIFI_DEVICES)
        else arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)

    /** 扫描附近热点需要的权限：Android 13+ 还要位置信息（扫描结果可能暴露位置） */
    private fun permWifiScan(): Array<String> =
        if (Build.VERSION.SDK_INT >= 33) arrayOf(
            Manifest.permission.NEARBY_WIFI_DEVICES,
            Manifest.permission.ACCESS_FINE_LOCATION,
            Manifest.permission.ACCESS_COARSE_LOCATION
        )
        else arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)

    private fun ensureWifiPerms(code: Int, perms: Array<String>, action: () -> Unit) {
        val miss = perms.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (miss.isEmpty()) {
            action()
            return
        }
        permAction = action
        try {
            requestPermissions(miss.toTypedArray(), code)
        } catch (e: Exception) {
            permAction = null
            toast("申请权限失败：${e.message ?: "未知错误"}")
        }
    }

    private fun openQrScan(adminPwd: String) {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            permAction = { reallyOpenQrScan(adminPwd) }
            try {
                requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA)
            } catch (e: Exception) {
                permAction = null
                toast("申请相机权限失败")
            }
            return
        }
        reallyOpenQrScan(adminPwd)
    }

    private fun reallyOpenQrScan(adminPwd: String) {
        val sc = QrScanner(this)
        qrScanner = sc
        sc.scan { text ->
            qrScanner = null
            if (text == null) {
                if (!isFinishing) log("扫码已取消或相机打不开")
                return@scan
            }
            val t = WifiTickets.parse(text)
            if (t == null || t.ssid.isEmpty()) {
                toast("这不是拍摄端「直连热点」的二维码")
                return@scan
            }
            log("扫到热点二维码：${t.ssid}（端口 ${t.port}）")
            startDirect(t, adminPwd)
        }
    }

    /** 开始直连热点：弹进度框 → 系统请求连接 → 连上后自动填地址并验证管理员密码 */
    private fun startDirect(t: WifiTicket, adminPwd: String) {
        if (adminPwd.isEmpty()) {
            toast("请先填写拍摄端管理员密码（出厂默认 123456）")
            return
        }
        if (!isWifiOn()) {
            toast("请先打开这台手机的 Wi-Fi 开关，再直连热点")
            return
        }
        cfgPwd = adminPwd
        prefs.edit().putString("admin_pwd", adminPwd)
            .putString("hotspot_ssid", t.ssid).putString("hotspot_pwd", t.pwd).putInt("hotspot_port", t.port).apply()
        directTicket = t
        directWanted = true
        directConnecting = true
        try {
            linkDlg?.dismiss()
        } catch (_: Exception) {
        }
        val ld = LinkDlg(t.ssid)
        linkDlg = ld
        ld.onCancel = {
            directWanted = false
            directConnecting = false
            hotspotLink.release(true)
            log("已取消直连热点 ${t.ssid}")
        }
        ld.show()
        ld.waiting("正在连接… 如果系统弹出「连接 Wi-Fi」提示，点【连接】")
        hotspotLink.connect(t.ssid, t.pwd, t.port, object : HotspotLink.Callback {
            override fun onConnected(ssid: String, host: String, port: Int) {
                directConnecting = false
                if (linkDlg === ld) {
                    ld.dismiss()
                    linkDlg = null
                }
                cfgHost = host
                cfgPort = port
                prefs.edit().putString("host", host).putInt("port", port).apply()
                log("已直连热点 $ssid → 拍摄端地址 $host:$port")
                toast("已连上拍摄端热点，地址 $host:$port")
                if (ensureLocalNet()) startLogin(HttpBackend(host, port), cfgPwd)
                else pendingAfterPermission = { startLogin(HttpBackend(host, port), cfgPwd) }
            }

            override fun onFailed(ssid: String, reason: String) {
                directConnecting = false
                directWanted = false
                log("直连热点失败：$reason")
                if (linkDlg === ld) ld.fail(reason)
            }

            override fun onLost(ssid: String) {
                if (directWanted) {
                    log("热点连接断开了，稍后自动重连")
                    if (resumed) handler.postDelayed({ if (directWanted && resumed) reconnectDirect() }, 1200)
                }
            }
        })
    }

    /** 切到后台再回来 / 热点掉线后自动重连（用记住的热点名和密码重新请求系统连接） */
    private fun reconnectDirect() {
        val t = directTicket ?: return
        if (!resumed || directConnecting || hotspotLink.active || !isWifiOn()) return
        directConnecting = true
        hotspotLink.connect(t.ssid, t.pwd, t.port, object : HotspotLink.Callback {
            override fun onConnected(ssid: String, host: String, port: Int) {
                directConnecting = false
                log("热点已重新连上：$ssid → $host:$port")
                if (cfgHost != host || cfgPort != port) {
                    cfgHost = host
                    cfgPort = port
                    prefs.edit().putString("host", host).putInt("port", port).apply()
                }
            }

            override fun onFailed(ssid: String, reason: String) {
                directConnecting = false
                log("重连热点失败：$reason")
            }

            override fun onLost(ssid: String) {
                if (directWanted && resumed) handler.postDelayed({ if (directWanted && resumed) reconnectDirect() }, 1500)
            }
        })
    }

    /** 直连进度框：连接中转圈文字；失败时原地显示原因，不用再翻日志 */
    private inner class LinkDlg(val ssid: String) {
        val dlg = Dialog(this@MainActivity)
        val status: TextView
        val btn: TextView
        var onCancel: (() -> Unit)? = null

        init {
            dlg.requestWindowFeature(Window.FEATURE_NO_TITLE)
            val card = LinearLayout(this@MainActivity)
            card.orientation = LinearLayout.VERTICAL
            card.setPadding(d(20), d(18), d(20), d(18))
            card.background = Ui.round(this@MainActivity, Ui.CARD, 20f, Ui.LINE)
            add(card, Ui.tv(this@MainActivity, "直连拍摄端热点", 15f, Ui.TEXT, bold = true))
            add(card, Ui.tv(this@MainActivity, ssid, 14f, Ui.TEXT, bold = true), topDp = 10)
            status = Ui.label(this@MainActivity, "")
            status.setLineSpacing(0f, 1.25f)
            add(card, status, topDp = 8)
            btn = Ui.outlineBtn(this@MainActivity, "取消") { }
            add(card, btn, topDp = 14)
            dlg.setContentView(card)
            dlg.setCancelable(false)
            dlg.setCanceledOnTouchOutside(false)
            val w = dlg.window!!
            w.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
            val dm = resources.displayMetrics
            w.setLayout((dm.widthPixels * 0.86f).toInt(), WC)
        }

        fun show() {
            dlg.show()
        }

        fun waiting(msg: String) {
            status.text = msg
            status.setTextColor(Ui.SUB)
            btn.text = "取消"
            btn.setOnClickListener {
                dismiss()
                onCancel?.invoke()
            }
        }

        fun fail(msg: String) {
            status.text = msg + "\n\n可以检查：拍摄端「直连热点」是否已开启、两台手机是否离得近；也可以重新扫码再试。"
            status.setTextColor(Ui.RED)
            btn.text = "关闭"
            btn.setOnClickListener { dismiss() }
        }

        fun dismiss() {
            try {
                dlg.dismiss()
            } catch (_: Exception) {
            }
        }
    }

    private fun openWifiListSheet(adminPwd: String) {
        wifiList = null
        wifiListErr = ""
        wifiListRefill = null
        val sh = sheet("附近热点", 0.7f) { card, dlg, refill ->
            wifiListRefill = refill
            if (!locationEnabled()) {
                add(card, Ui.tv(this, "系统「定位」开关没开", 13f, Ui.TEXT, bold = true), topDp = 10)
                add(card, Ui.label(this, "安卓规定扫描附近 Wi-Fi 必须打开系统定位开关。打开后再回来扫描；也可以直接回「连接」页用「扫码直连」，不用开定位。"), topDp = 6)
                add(card, Ui.outlineBtn(this, "打开系统定位设置") {
                    try {
                        startActivity(Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS))
                    } catch (_: Exception) {
                        toast("请手动打开系统定位设置")
                    }
                }, topDp = 12)
                return@sheet
            }
            add(card, Ui.tv(this, "选拍摄端显示的热点名（一般以 AndroidShare_ 开头），再填它屏幕上显示的热点密码", 11f, Ui.SUB), topDp = 4)
            val list = wifiList
            if (list == null) {
                add(card, Ui.tv(this, "正在扫描附近 Wi-Fi…", 13f, Ui.TEXT, bold = true), topDp = 14)
                add(card, Ui.tv(this, "扫描大约需要 2–6 秒", 11f, Ui.SUB), topDp = 6)
            } else if (list.isEmpty()) {
                add(card, Ui.tv(this, wifiListErr.ifEmpty { "附近没有扫到 Wi-Fi 信号" }, 12.5f, Ui.RED), topDp = 10)
                add(card, Ui.label(this, "确认：这台手机的 Wi-Fi 开关已打开、拍摄端「直连热点」已开启。也可以直接用「扫码直连」扫拍摄端屏幕上的二维码。"), topDp = 8)
                add(card, Ui.outlineBtn(this, "重新扫描") { startWifiScan() }, topDp = 12)
            } else {
                for (ap in list) {
                    val row = LinearLayout(this)
                    row.orientation = LinearLayout.HORIZONTAL
                    row.gravity = Gravity.CENTER_VERTICAL
                    row.setPadding(d(12), d(11), d(12), d(11))
                    row.background = Ui.round(this, Ui.FIELD, 12f, Ui.LINE)
                    val col = LinearLayout(this)
                    col.orientation = LinearLayout.VERTICAL
                    col.addView(Ui.tv(this, ap.ssid, 13.5f, Ui.TEXT, bold = true))
                    val sig = when {
                        ap.level >= -55 -> "很强"
                        ap.level >= -67 -> "良好"
                        ap.level >= -78 -> "一般"
                        else -> "较弱"
                    }
                    val sub = (if (ap.likelyCam) "拍摄端热点 · " else "") + "信号$sig" + (if (ap.secured) " · 有密码" else " · 无密码")
                    col.addView(Ui.tv(this, sub, 10.5f, if (ap.likelyCam) Ui.GREEN else Ui.SUB))
                    row.addView(col, LinearLayout.LayoutParams(0, WC, 1f))
                    row.addView(Ui.tv(this, "选择 ›", 12f, if (ap.likelyCam) Ui.GREEN else Ui.SUB, bold = true))
                    row.setOnClickListener {
                        try {
                            dlg.dismiss()
                        } catch (_: Exception) {
                        }
                        askHotspotPwd(ap, adminPwd)
                    }
                    add(card, row, topDp = 8)
                }
                add(card, Ui.outlineBtn(this, "重新扫描") { startWifiScan() }, topDp = 12)
            }
            add(card, Ui.label(this, "提示：拍摄端每次重新开启热点，热点名和密码都会变，以拍摄端「直连热点」页面上显示的为准。"), topDp = 10)
        }
        wifiSheetDlg = sh
        sh.setOnDismissListener {
            liveSheet = null
            wifiSheetDlg = null
            wifiListRefill = null
        }
        startWifiScan()
    }

    private fun startWifiScan() {
        wifiList = null
        wifiListErr = ""
        try {
            wifiListRefill?.invoke()
        } catch (_: Exception) {
        }
        if (!locationEnabled()) return
        Thread {
            val res = WifiScan.scan(this)
            runOnUiThread {
                if (isFinishing) return@runOnUiThread
                wifiList = res.first
                wifiListErr = if (res.first.isEmpty()) res.second else ""
                try {
                    wifiListRefill?.invoke()
                } catch (_: Exception) {
                }
            }
        }.start()
    }

    private fun askHotspotPwd(ap: WifiScan.Ap, adminPwd: String) {
        val dlg = Dialog(this)
        dlg.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val card = LinearLayout(this)
        card.orientation = LinearLayout.VERTICAL
        card.setPadding(d(20), d(18), d(20), d(18))
        card.background = Ui.round(this, Ui.CARD, 20f, Ui.LINE)
        add(card, Ui.tv(this, "连接拍摄端热点", 15f, Ui.TEXT, bold = true))
        add(card, Ui.tv(this, ap.ssid, 14f, Ui.TEXT, bold = true), topDp = 10)
        add(card, Ui.label(this, "热点密码在拍摄端「直连热点」页面上（和热点名称一起显示）。也可以直接扫那页上的二维码，不用手输。"), topDp = 8)
        val pwdEdit = Ui.input(this, "", "热点密码")
        addField(card, "热点密码", pwdEdit)
        val portEdit = Ui.input(this, cfgPort.toString(), "8765", numeric = true)
        addField(card, "拍摄端端口", portEdit)
        add(card, Ui.primaryBtn(this, "连接这个热点") {
            val p = pwdEdit.text.toString().trim()
            val port = portEdit.text.toString().trim().toIntOrNull() ?: 8765
            if (port !in 1..65535) {
                toast("端口不正确")
                return@primaryBtn
            }
            if (ap.secured && p.isEmpty()) {
                toast("这个热点有密码，请填拍摄端屏幕上显示的热点密码")
                return@primaryBtn
            }
            dlg.dismiss()
            startDirect(WifiTicket(ap.ssid, p, port), adminPwd)
        }, topDp = 14)
        add(card, Ui.outlineBtn(this, "取消") { dlg.dismiss() }, topDp = 8)
        dlg.setContentView(card)
        dlg.setCancelable(true)
        val w = dlg.window!!
        w.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        val dm = resources.displayMetrics
        w.setLayout((dm.widthPixels * 0.88f).toInt(), WC)
        dlg.show()
    }

    /* ================= 设备 ================= */

    private fun audioCn(s: String): String = when (s) {
        "granted" -> "已授权"
        "not_requested" -> "未请求"
        "denied" -> "被拒绝"
        "" -> "—"
        else -> s
    }

    private fun openDeviceSheet() {
        sheet("设备", 0.68f) { card, _, refill ->
            val h = health
            val b = backend
            if (b == null) {
                add(card, Ui.tv(this, "还没有连接设备", 13f, Ui.SUB), topDp = 12)
                add(card, Ui.label(this, "点底部「连接」填写手机端地址，或者用演示模式先看看界面。"), topDp = 6)
            } else if (h == null) {
                add(card, Ui.tv(this, if (b.isDemo) "正在读取设备信息…" else "连不上 ${b.label}", 13f, Ui.TEXT, bold = true), topDp = 12)
                add(card, Ui.tv(this, if (b.isDemo) "演示设备准备中…" else netFailText(b), 12f, Ui.SUB), topDp = 6)
            } else {
                val dev = h.o("device")
                val app = h.o("app")
                val cam = h.o("camera")
                val perm = h.o("permission")
                val facing = when (cam?.s("facing")) {
                    "back" -> "后置"
                    "front" -> "前置"
                    else -> cam?.s("facing") ?: "—"
                }
                val camText = if (cam?.optBoolean("bound", false) == true) "已绑定（$facing）" else "未绑定"
                val permText = "相机${if (perm?.optBoolean("camera", false) == true) "已授权" else "未授权"} · 麦克风${audioCn(perm?.s("audio") ?: "")}"
                val model = ((dev?.s("brand") ?: "") + " " + (dev?.s("model") ?: "")).trim().ifEmpty { "—" }
                val prev = cam?.s("preview") ?: ""
                add(card, Ui.kvGrid(this, listOf(
                    "机型" to model,
                    "系统" to "Android ${dev?.s("android") ?: "—"}（SDK ${dev?.i("sdk", 0)}）",
                    "相机" to camText,
                    "权限" to permText,
                    "应用版本" to (app?.s("version") ?: "—"),
                    "接口版本" to (app?.s("interface_version") ?: "—"),
                    "回执格式" to (app?.s("receipt_schema") ?: "—"),
                    "预览分辨率" to prev.ifEmpty { "—" },
                    "手机地址" to "${h.s("ip")}:${h.i("port", 0)}",
                    "存储空闲" to GB(h.l("storage_free_bytes")),
                    "运行状态" to (stateCn(curState) + if (b.isDemo) "（演示）" else ""),
                    "探测耗时" to "$healthRttMs ms"
                )), topDp = 12)
                if (!b.isDemo && !online) {
                    add(card, Ui.tv(this, "当前连不上设备，上面是上次读到的信息。", 12f, Ui.RED), topDp = 8)
                }
            }
            add(card, Ui.outlineBtn(this, "刷新设备信息") {
                Thread {
                    val bb = backend
                    val t0 = SystemClock.elapsedRealtime()
                    val hh = try {
                        bb?.health()
                    } catch (e: Exception) {
                        null
                    }
                    val rtt = (SystemClock.elapsedRealtime() - t0).toInt()
                    runOnUiThread {
                        if (hh != null) {
                            health = hh
                            healthRttMs = rtt
                            online = true
                        }
                        refill()
                    }
                }.start()
            }, topDp = 14)
        }
    }

    /* ================= 录制 ================= */

    private fun sanitizePrefix(raw: String): String {
        val s = raw.trim().replace(Regex("[^A-Za-z0-9_-]"), "_").take(20)
        return s.ifEmpty { "clip" }
    }

    private fun buildTaskId(prefix: String): String =
        prefix.take(20) + "_" + SimpleDateFormat("MMdd_HHmmss", Locale.US).format(Date())

    private fun newSegmentId(): String = "seg" + (System.currentTimeMillis() / 1000 % 10000000)

    private fun doStart(prefix: String, maxSec: Int, onResult: (Boolean, JSONObject?, String) -> Unit) {
        val b = backend
        if (b == null) {
            toast("请先连接设备")
            onResult(false, null, "未连接")
            return
        }
        val task = buildTaskId(prefix)
        val seg = newSegmentId()
        val rid = "start-" + System.currentTimeMillis()
        val req = JSONObject()
            .put("request_id", rid)
            .put("task_id", task)
            .put("segment_id", seg)
            .put("max_duration_ms", (maxSec * 1000).coerceIn(5000, 60000))
        Thread {
            val (code, resp) = try {
                b.start(req)
            } catch (e: Exception) {
                0 to null
            }
            runOnUiThread {
                if (code == 200 && resp != null && resp.optBoolean("accepted", false)) {
                    log("开始录制 $task/$seg（上限 ${maxSec}s）")
                    onResult(true, resp, "")
                } else {
                    val fr = resp?.s("fail_reason")?.ifEmpty { null } ?: "HTTP $code"
                    log("开始录制被拒：$fr")
                    onResult(false, resp, fr)
                }
            }
        }.start()
    }

    private fun doStop() {
        val b = backend
        if (b == null) {
            toast("请先连接设备")
            return
        }
        if (curState != "RECORDING" && curState != "STARTING" && curState != "FINALIZING") {
            toast("当前没有在录制")
            return
        }
        val rid = "stop-" + System.currentTimeMillis()
        log("请求停止录制")
        Thread {
            val (code, resp) = try {
                b.stop(JSONObject().put("request_id", rid))
            } catch (e: Exception) {
                0 to null
            }
            runOnUiThread {
                if (code == 200 && resp != null) {
                    lastReceipt = resp
                    val fo = resp.o("file")
                    log("已停止：${fo?.s("name") ?: ""} ${MB(fo?.l("size_bytes", 0) ?: 0)}，${clockMs(resp.o("recorder")?.l("duration_ms", 0) ?: 0)}")
                    toast("录制已停止，回执已更新")
                } else {
                    val fr = resp?.s("fail_reason")?.ifEmpty { null } ?: "HTTP $code"
                    log("停止失败：$fr")
                    toast("停止失败：$fr")
                }
            }
        }.start()
    }

    private fun openRecordSheet() {
        sheet("录制", 0.72f) { card, _, _ ->
            val stateVal = Ui.tv(this, "—", 13f, Ui.TEXT, bold = true)
            val taskVal = Ui.tv(this, "—", 13f, Ui.TEXT, bold = true)
            val timeVal = Ui.tv(this, "00:00.0 / 00:00.0", 13f, Ui.TEXT, bold = true)
            addRow(card, "状态", stateVal, topDp = 6)
            addRow(card, "任务", taskVal)
            addRow(card, "计时", timeVal)
            val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal)
            bar.max = 1000
            add(card, bar, topDp = 4)

            val prefixEdit = Ui.input(this, cfgPrefix, "任务前缀，例如 1218")
            val maxEdit = Ui.input(this, cfgMaxSec.toString(), "20", numeric = true)
            addField(card, "任务前缀（字母/数字/_/-）", prefixEdit)
            addField(card, "最长录制（秒，5–60）", maxEdit)

            val startBtn = Ui.primaryBtn(this, "开始录制") {
                val pre = sanitizePrefix(prefixEdit.text.toString())
                val maxSec = (maxEdit.text.toString().toIntOrNull() ?: cfgMaxSec).coerceIn(5, 60)
                cfgPrefix = pre
                cfgMaxSec = maxSec
                prefs.edit().putString("prefix", pre).putInt("max_sec", maxSec).apply()
                doStart(pre, maxSec) { ok, _, msg ->
                    if (!ok) toast("开始失败：$msg")
                }
            }
            val stopBtn = Ui.outlineBtn(this, "停止并生成回执") { doStop() }
            addBtns(card, startBtn, stopBtn, topDp = 12)
            val saveCb = checkBox("录完自动保存到相册（拉片 → 校验 → 存相册）", cfgAutoSave)
            saveCb.setOnCheckedChangeListener { _, checked ->
                cfgAutoSave = checked
                prefs.edit().putBoolean("auto_save", checked).apply()
                log(if (checked) "已开启：录完自动保存到相册" else "已关闭自动保存，可在回执里手动保存到相册")
            }
            add(card, saveCb, topDp = 10)
            add(card, Ui.label(this, "关闭自动保存后，停止录制仍会生成回执，可在「回执」里手动拉片并存相册。"), topDp = 2)
            add(card, Ui.label(this, "到最长时长会自动停止并生成回执；也可以随时点停止。"), topDp = 8)

            liveSheet = {
                stateVal.text = stateCn(curState) + if (curState == "RECORDING") " · ${clockMs(curElapsed)}" else ""
                stateVal.setTextColor(if (curState == "RECORDING") Ui.RED else Ui.TEXT)
                taskVal.text = if (curTask.isEmpty()) "—" else "$curTask / $curSeg"
                timeVal.text = "${clockMs(curElapsed)} / ${clockMs(curMax)}"
                bar.progress = if (curMax > 0) ((curElapsed * 1000 / curMax).coerceIn(0, 1000)).toInt() else 0
            }
            liveSheet?.invoke()
        }
    }

    /* ================= 回执 / 拉片 / 校验 ================= */

    private fun markHandled(key: String) {
        handledKeys.remove(key)
        handledKeys.add(key)
        while (handledKeys.size > 50) handledKeys.remove(handledKeys.first())
        prefs.edit().putString("handled_keys", handledKeys.joinToString("\n")).apply()
    }

    private fun galleryLabel(g: Gallery.Result?): String = when {
        g == null -> "未存"
        g.saved -> "已存（${g.displayName}）"
        else -> "失败：${galleryErrCn(g.error)}"
    }

    /** 轮询到新的 DONE 回执：开着「自动保存」时自动拉片 → 校验 → 存相册（失败最多共试 3 次，间隔 ≥2 秒） */
    private fun maybeAutoSave(rc: JSONObject) {
        if (!cfgAutoSave || runActive) return
        if (rc.s("state") != "DONE") return
        val task = rc.s("task_id")
        val seg = rc.s("segment_id")
        if (task.isEmpty() || seg.isEmpty()) return
        val key = "$task/$seg"
        if (handledKeys.contains(key) || inflight.contains(key)) return
        val attempts = autoAttempts[key] ?: 0
        if (attempts >= 3) return
        val now = SystemClock.elapsedRealtime()
        if (attempts > 0 && now - (autoLastTryAt[key] ?: 0L) < 2000L) return
        autoLastTryAt[key] = now
        log("自动保存 $key：拉片 → 校验 → 存相册")
        doPull(rc, auto = true)
    }

    private fun onAutoFail(key: String) {
        val n = (autoAttempts[key] ?: 0) + 1
        autoAttempts[key] = n
        if (n >= 3) {
            markHandled(key)
            log("自动保存 $key 连续失败 $n 次，不再自动重试；可在「回执」里手动重试")
            toast("自动保存失败，可在「回执」里重试")
        } else {
            log("自动保存 $key 失败（第 $n 次），稍后自动重试")
        }
    }

    /** 把已校验的本地文件存进控制端相册；不需要重新下载 */
    private fun retryGallerySave(key: String, f: File, task: String, seg: String, onDone: () -> Unit = {}) {
        if (inflight.contains(key)) {
            toast("正在处理 $key …")
            return
        }
        inflight.add(key)
        toast("正在保存到相册…")
        val name = "${task}_${seg}.mp4"
        val demo = backend?.isDemo == true
        Thread {
            val g = if (demo) {
                // 演示模式：不往真实相册写假视频，只走一遍流程
                Gallery.Result(true, "content://media/external/video/media/demo", name, "Movies/MiniCamDemo/$name", "")
            } else {
                try {
                    Gallery.save(applicationContext, f, name)
                } catch (e: Exception) {
                    Gallery.Result(false, "", name, "${Gallery.relativeDir()}/$name", e.message ?: e.javaClass.simpleName)
                }
            }
            runOnUiThread {
                inflight.remove(key)
                galleryState[key] = g
                if (g.saved) {
                    markHandled(key)
                    log("控制端相册：已存 ${g.displayName}（${g.relativePath}）")
                    toast("已保存到相册：${Gallery.ALBUM}")
                } else {
                    log("控制端相册保存失败：${g.error}")
                    toast("存相册失败：${galleryErrCn(g.error)}")
                    if (g.error == "PERMISSION_DENIED" && Build.VERSION.SDK_INT < 29) {
                        pendingGalleryRetry = { retryGallerySave(key, f, task, seg, onDone) }
                        requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_STORE)
                    }
                }
                onDone()
            }
        }.start()
    }

    /** 拉取拍摄端文件到本机私有目录 → 9 项校验 → 通过后存进控制端相册 → 写记录表 */
    private fun doPull(r: JSONObject?, auto: Boolean = false, onDone: () -> Unit = {}) {
        val b = backend
        if (b == null) {
            if (!auto) toast("请先连接设备")
            onDone()
            return
        }
        val rc = r ?: lastReceipt
        if (rc == null) {
            if (!auto) toast("还没有回执")
            onDone()
            return
        }
        val task = rc.s("task_id")
        val seg = rc.s("segment_id")
        if (task.isEmpty() || seg.isEmpty()) {
            if (!auto) toast("回执缺少任务或片段")
            onDone()
            return
        }
        val key = "$task/$seg"
        if (inflight.contains(key)) {
            if (!auto) toast("正在处理 $key …")
            onDone()
            return
        }
        val dir = File(filesDir, "clips/$task")
        val f = File(dir, "$seg.mp4")
        if (lastPullFor == key && lastVerify != null && f.isFile) {
            val (ok, items) = ClipVerify.verify(f, rc)
            lastVerify = ok to items
            lastClipFile = f
            if (ok && galleryState[key]?.saved != true) {
                // 本地文件已校验过：只补存相册，不重新下载
                retryGallerySave(key, f, task, seg) {
                    if (auto) {
                        if (galleryState[key]?.saved == true) {
                            autoAttempts.remove(key)
                            autoLastTryAt.remove(key)
                        } else {
                            onAutoFail(key)
                        }
                    }
                    onDone()
                }
            } else {
                if (!auto) toast(if (ok) "本地文件校验通过" + (if (galleryState[key]?.saved == true) "，相册里已有" else "") else "校验未通过")
                onDone()
            }
            return
        }
        inflight.add(key)
        if (auto) {
            log("自动拉取 $key …")
        } else {
            toast("正在拉取 $key …")
            log("拉片 $key …")
        }
        Thread {
            val (code, data) = try {
                b.file(task, seg)
            } catch (e: Exception) {
                0 to ByteArray(0)
            }
            if (code != 200 || data.isEmpty()) {
                runOnUiThread {
                    inflight.remove(key)
                    log("拉片失败：$key（HTTP $code）")
                    if (auto) {
                        toast("自动保存失败：拉片 HTTP $code")
                        onAutoFail(key)
                    } else {
                        toast("拉片失败 HTTP $code")
                    }
                    onDone()
                }
                return@Thread
            }
            var err: String? = null
            try {
                dir.mkdirs()
                f.writeBytes(data)
            } catch (e: Exception) {
                err = e.message ?: "写文件失败"
            }
            if (err != null) {
                runOnUiThread {
                    inflight.remove(key)
                    log("保存失败：$err")
                    toast("保存失败")
                    if (auto) onAutoFail(key)
                    onDone()
                }
                return@Thread
            }
            val (ok, items) = ClipVerify.verify(f, rc)
            val name = "${task}_${seg}.mp4"
            val g = if (!ok) null
            else if (b.isDemo) {
                // 演示模式：不往真实相册写假视频，只走一遍流程
                Gallery.Result(true, "content://media/external/video/media/demo", name, "Movies/MiniCamDemo/$name", "")
            } else {
                try {
                    Gallery.save(applicationContext, f, name)
                } catch (e: Exception) {
                    Gallery.Result(false, "", name, "${Gallery.relativeDir()}/$name", e.message ?: e.javaClass.simpleName)
                }
            }
            runOnUiThread {
                inflight.remove(key)
                lastClipFile = f
                lastVerify = ok to items
                lastPullFor = key
                if (g != null) galleryState[key] = g
                val fullyOk = ok && g?.saved == true
                // 全部完成、或是手动操作：记为已处理，避免之后又被自动保存重复拉取；
                // 自动保存没完成时先不记，由 onAutoFail 负责限次重试
                if (fullyOk || !auto) {
                    markHandled(key)
                    autoAttempts.remove(key)
                    autoLastTryAt.remove(key)
                }
                appendRecord(rc, ok, f, g)
                log("校验 $key：${if (ok) "${items.size} 项全部通过" else "未通过 ${items.count { it.ok }}/${items.size}"}")
                if (g != null) log("控制端相册：${if (g.saved) "已存 ${g.displayName}" else "失败 ${g.error}"}")
                if (g != null && !g.saved && g.error == "PERMISSION_DENIED" && Build.VERSION.SDK_INT < 29) {
                    pendingGalleryRetry = { retryGallerySave(key, f, task, seg, onDone) }
                    requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), REQ_STORE)
                }
                val gs = when {
                    !ok -> "校验未通过，不存相册"
                    g?.saved == true -> "已存相册"
                    else -> "相册失败：${galleryErrCn(g?.error ?: "")}"
                }
                if (auto) {
                    if (ok && g?.saved == true) {
                        toast("已自动保存到相册：$key")
                    } else {
                        toast("自动保存未完成：$gs")
                        onAutoFail(key)
                    }
                } else {
                    toast(if (ok) "拉片完成，校验通过，$gs" else "拉片完成，校验有未通过项")
                }
                onDone()
            }
        }.start()
    }

    private fun openReceiptSheet() {
        sheet("回执", 0.72f) { card, dlg, refill ->
            val r = lastReceipt
            if (r == null) {
                add(card, Ui.tv(this, "还没有回执", 13f, Ui.TEXT, bold = true), topDp = 12)
                add(card, Ui.label(this, "先在「录制」里开始并停止一次录制，停止后这里会显示回执内容。"), topDp = 6)
                return@sheet
            }
            val f = r.o("file")
            val rec = r.o("recorder")
            val auto = r.optBoolean("auto_stopped", false)
            add(card, Ui.kvGrid(this, listOf(
                "状态" to stateCn(r.s("state")),
                "失败原因" to r.s("fail_reason").ifEmpty { "—" },
                "自动停止" to if (auto) "是（到达上限）" else "否（手动停止）",
                "任务" to r.s("task_id"),
                "片段" to r.s("segment_id"),
                "文件时长" to clockMs(rec?.l("duration_ms", 0) ?: 0),
                "文件大小" to MB(f?.l("size_bytes", 0) ?: 0),
                "停止到完成" to "${r.l("stop_to_done_ms", 0)} ms"
            )), topDp = 12)
            addRow(card, "文件可解码", Ui.tv(this, if (f?.optBoolean("decodable", false) == true) "是" else "否", 13f, Ui.TEXT, bold = true), topDp = 6)
            add(card, Ui.label(this, "sha256"), topDp = 10)
            add(card, Ui.monoBox(this, f?.s("sha256") ?: "—"), topDp = 4)

            val key = r.s("task_id") + "/" + r.s("segment_id")
            val v = lastVerify
            val hasV = v != null && lastPullFor == key
            val summary = if (hasV) {
                "本片段校验：" + (if (v!!.first) "全部通过（${v.second.size}/${v.second.size}）" else "未通过（${v.second.count { it.ok }}/${v.second.size}）")
            } else "还没有拉取这个片段的文件"
            add(card, Ui.tv(this, summary, 12f, if (hasV && v!!.first) Ui.GREEN else Ui.SUB, bold = true), topDp = 10)

            // 相册状态：拍摄端那份 + 控制端这份
            val cg = r.o("gallery")
            val lg = galleryState[key]
            val captureGalText = when {
                cg == null -> "未上报（拍摄端版本较旧）"
                cg.optBoolean("saved", false) -> "已存 · ${Gallery.ALBUM}/" + cg.s("display_name")
                cg.s("error") == "PENDING" -> "拍摄端正在写入相册…"
                else -> "未存：" + galleryErrCn(cg.s("error"))
            }
            val localGalText = galleryLabel(lg)
            add(card, Ui.kvGrid(this, listOf(
                "拍摄端相册" to captureGalText,
                "控制端相册" to localGalText
            )), topDp = 10)

            add(card, Ui.primaryBtn(this, if (lg?.saved == true) "重新拉片并校验" else "拉片、校验并存相册") { doPull(r) { refill() } }, topDp = 12)
            if (lg != null && !lg.saved) {
                add(card, Ui.outlineBtn(this, "重试保存到相册（不用重新下载）") {
                    val file = lastClipFile
                    val vv = lastVerify
                    if (file != null && file.isFile && vv != null && vv.first && lastPullFor == key) {
                        retryGallerySave(key, file, r.s("task_id"), r.s("segment_id")) { refill() }
                    } else {
                        toast("本机还没有校验通过的片段，请先拉片")
                    }
                }, topDp = 8)
            }
            if (cg != null && !cg.optBoolean("saved", false) && cg.s("error") != "PENDING") {
                add(card, Ui.outlineBtn(this, "重试存拍摄端相册") {
                    val b = backend
                    if (b == null) {
                        toast("请先连接设备")
                        return@outlineBtn
                    }
                    val taskId = r.s("task_id")
                    val segId = r.s("segment_id")
                    toast("正在请拍摄端重新写入相册…")
                    Thread {
                        val (code, resp) = try {
                            b.gallerySave(taskId, segId)
                        } catch (e: Exception) {
                            0 to null
                        }
                        runOnUiThread {
                            val ng = resp?.o("gallery")
                            if (code == 200 && ng != null) {
                                try {
                                    r.put("gallery", ng)
                                } catch (_: Exception) {
                                }
                                val cur = lastReceipt
                                if (cur != null && cur !== r && cur.s("task_id") == taskId && cur.s("segment_id") == segId) {
                                    try {
                                        cur.put("gallery", ng)
                                    } catch (_: Exception) {
                                    }
                                }
                                log("拍摄端相册已保存：${ng.s("display_name")}")
                                toast("拍摄端已存入相册")
                            } else {
                                val fr = resp?.s("fail_reason")?.ifEmpty { null } ?: "HTTP $code"
                                log("拍摄端存相册失败：$fr")
                                toast("拍摄端存相册失败：${galleryErrCn(fr).ifEmpty { fr }}")
                            }
                            refill()
                        }
                    }.start()
                }, topDp = 8)
            }
            add(card, Ui.outlineBtn(this, "查看校验结果") {
                dlg.dismiss()
                handler.postDelayed({ openVerifySheet() }, 80)
            }, topDp = 8)
            add(card, Ui.outlineBtn(this, "保存位置") {
                val file = lastClipFile
                val dir = file?.parentFile?.absolutePath ?: File(filesDir, "clips").absolutePath
                log("片段保存目录：$dir")
                toast("已写入日志：$dir")
                refill()
            }, topDp = 8)
            add(card, Ui.label(this, "校验规则与电脑端一致：状态、文件信息、大小、字节数、sha256、MP4 结构、时长等 9 项；校验通过后才复制进相册 ${Gallery.ALBUM}。"), topDp = 10)
        }
    }

    private fun openVerifySheet() {
        sheet("校验", 0.76f) { card, dlg, refill ->
            val v = lastVerify
            if (v == null) {
                add(card, Ui.tv(this, "还没有校验结果", 13f, Ui.TEXT, bold = true), topDp = 12)
                add(card, Ui.label(this, "在「回执」里点「拉片并校验」，片段下载到本机后会自动做 9 项检查。"), topDp = 6)
                add(card, Ui.primaryBtn(this, "去回执里拉片") {
                    dlg.dismiss()
                    handler.postDelayed({ openReceiptSheet() }, 80)
                }, topDp = 14)
                return@sheet
            }
            val ok = v.first
            val items = v.second
            val topRow = LinearLayout(this)
            topRow.orientation = LinearLayout.HORIZONTAL
            topRow.gravity = Gravity.CENTER_VERTICAL
            topRow.addView(Ui.chip(this,
                if (ok) "全部通过 ${items.size}/${items.size}" else "未通过 ${items.count { it.ok }}/${items.size}",
                if (ok) Ui.GREEN else Ui.RED,
                if (ok) Ui.GREEN_BG else Ui.RED_BG))
            topRow.addView(Ui.tv(this, "  " + (lastClipFile?.name ?: ""), 12f, Ui.SUB))
            add(card, topRow, topDp = 12)

            for (it in items) {
                val r = LinearLayout(this)
                r.orientation = LinearLayout.HORIZONTAL
                r.setPadding(0, d(7), 0, d(7))
                val mark = Ui.tv(this, if (it.ok) "✓" else "✗", 14f, if (it.ok) Ui.GREEN else Ui.RED, bold = true)
                r.addView(mark, LinearLayout.LayoutParams(d(22), WC))
                val col = LinearLayout(this)
                col.orientation = LinearLayout.VERTICAL
                col.addView(Ui.tv(this, it.name, 13f, Ui.TEXT, bold = !it.ok))
                col.addView(Ui.tv(this, it.note, 11f, Ui.SUB))
                r.addView(col, LinearLayout.LayoutParams(0, WC, 1f))
                add(card, r)
            }

            add(card, Ui.label(this, "片段文件"), topDp = 10)
            add(card, Ui.monoBox(this, lastClipFile?.absolutePath ?: "—"), topDp = 4)
            addBtns(card,
                Ui.outlineBtn(this, "重新校验") {
                    val f = lastClipFile
                    val rc = lastReceipt
                    if (f != null && f.isFile) {
                        val res = ClipVerify.verify(f, rc)
                        lastVerify = res
                        log("重新校验 ${f.name}：${if (res.first) "通过" else "未通过"}")
                        refill()
                    } else {
                        toast("还没有本地片段文件")
                    }
                },
                Ui.outlineBtn(this, "关闭") { dlg.dismiss() },
                topDp = 12)
        }
    }

    /* ================= 连跑 ================= */

    private fun startRun(rounds: Int, eachSec: Int, prefix: String, autoPull: Boolean) {
        val b = backend ?: return
        runActive = true
        runProgress = "准备开始"
        runSummary = ""
        log("连跑开始：$rounds 轮，每轮 $eachSec 秒，前缀 $prefix${if (autoPull) "，自动拉片校验并存相册" else ""}")
        Thread {
            val sb = StringBuilder()
            var okCount = 0
            var i = 1
            while (i <= rounds && runActive && alive) {
                val task = buildTaskId("${prefix}_r$i")
                val seg = "seg$i"
                val rid = "run-${System.currentTimeMillis()}-$i"
                val req = JSONObject()
                    .put("request_id", rid)
                    .put("task_id", task)
                    .put("segment_id", seg)
                    .put("max_duration_ms", (eachSec * 1000).coerceIn(5000, 60000))
                runOnUiThread {
                    runProgress = "第 $i/$rounds 轮 · 启动"
                    log("连跑 第 $i 轮：开始 $task/$seg")
                }
                val (code, resp) = try {
                    b.start(req)
                } catch (e: Exception) {
                    0 to null
                }
                if (code != 200 || resp == null || !resp.optBoolean("accepted", false)) {
                    val fr = resp?.s("fail_reason")?.ifEmpty { null } ?: "HTTP $code"
                    sb.append("第 $i 轮：开始被拒（$fr）\n")
                    runOnUiThread {
                        log("连跑 第 $i 轮失败：$fr")
                        runSummary = sb.toString().trimEnd()
                    }
                    i++
                    continue
                }
                var receipt: JSONObject? = null
                val t0 = SystemClock.elapsedRealtime()
                val limit = eachSec * 1000L + 15000L
                while (runActive && alive && SystemClock.elapsedRealtime() - t0 < limit) {
                    val st = try {
                        b.status()
                    } catch (e: Exception) {
                        null
                    }
                    if (st != null) {
                        val state = st.s("state")
                        val cur = st.o("current")
                        val el = cur?.l("elapsed_ms", 0) ?: 0L
                        runOnUiThread {
                            runProgress = "第 $i/$rounds 轮 · ${stateCn(state)} ${clockMs(el)}"
                        }
                        if (state == "DONE") {
                            val lr = st.o("last_receipt")
                            if (lr != null && lr.s("receipt_type") == "stop" && lr.s("task_id") == task && lr.s("segment_id") == seg) {
                                receipt = lr
                                break
                            }
                        }
                    }
                    nap(150)
                }
                val rc = receipt
                if (rc == null) {
                    sb.append(if (runActive) "第 $i 轮：超时未取到回执\n" else "第 $i 轮：已手动停止\n")
                    runOnUiThread {
                        log(if (runActive) "连跑 第 $i 轮：超时未取到回执" else "连跑已手动停止")
                        runSummary = sb.toString().trimEnd()
                    }
                    if (!runActive) break
                    i++
                    continue
                }
                val fo = rc.o("file")
                val durMs = fo?.l("duration_ms", 0) ?: 0
                val sizeB = fo?.l("size_bytes", 0) ?: 0
                var line = "第 $i 轮：$task/$seg  ${clockMs(durMs)}  ${MB(sizeB)}"
                if (autoPull) {
                    runOnUiThread { runProgress = "第 $i/$rounds 轮 · 拉片校验并存相册" }
                    val (code2, data) = try {
                        b.file(task, seg)
                    } catch (e: Exception) {
                        0 to ByteArray(0)
                    }
                    if (code2 == 200 && data.isNotEmpty()) {
                        val dir = File(filesDir, "clips/$task")
                        val f = File(dir, "$seg.mp4")
                        try {
                            dir.mkdirs()
                            f.writeBytes(data)
                        } catch (e: Exception) {
                        }
                        val (ok, items) = ClipVerify.verify(f, rc)
                        val gname = "${task}_${seg}.mp4"
                        val g = if (!ok) null
                        else if (b.isDemo) {
                            Gallery.Result(true, "content://media/external/video/media/demo", gname, "Movies/MiniCamDemo/$gname", "")
                        } else {
                            try {
                                Gallery.save(applicationContext, f, gname)
                            } catch (e: Exception) {
                                Gallery.Result(false, "", gname, "${Gallery.relativeDir()}/$gname", e.message ?: e.javaClass.simpleName)
                            }
                        }
                        if (ok) okCount++
                        runOnUiThread {
                            val key = "$task/$seg"
                            if (g != null) galleryState[key] = g
                            appendRecord(rc, ok, f, g)
                            markHandled(key)
                            lastClipFile = f
                            lastVerify = ok to items
                            lastPullFor = key
                            lastReceipt = rc
                        }
                        line += "  校验" + (if (ok) "通过" else "未通过(${items.count { it.ok }}/${items.size})") +
                            if (ok) (if (g?.saved == true) "  相册✓" else "  相册✗(${g?.error ?: ""})") else ""
                    } else {
                        line += "  拉片失败(HTTP $code2)"
                    }
                } else {
                    runOnUiThread { lastReceipt = rc }
                }
                sb.append(line).append("\n")
                runOnUiThread {
                    runSummary = sb.toString().trimEnd()
                    log("连跑 第 $i 轮完成")
                }
                i++
            }
            val done = if (runActive) {
                "连跑完成：共 $rounds 轮" + if (autoPull) "，校验通过 $okCount 轮" else ""
            } else {
                "连跑已停止：完成 ${i - 1} / $rounds 轮"
            }
            sb.append(done)
            val finalSummary = sb.toString().trimEnd()
            runActive = false
            runOnUiThread {
                runProgress = "空闲"
                runSummary = finalSummary
                log(done)
                liveSheet?.invoke()
            }
        }.start()
    }

    private fun openRunSheet() {
        sheet("连跑", 0.78f) { card, _, _ ->
            val roundsEdit = Ui.input(this, cfgRounds.toString(), "3", numeric = true)
            val eachEdit = Ui.input(this, cfgEachSec.toString(), "12", numeric = true)
            val prefixEdit = Ui.input(this, cfgPrefix, "1218")
            addField(card, "轮数（1–30）", roundsEdit)
            addField(card, "每轮录制（秒，5–60）", eachEdit)
            addField(card, "任务前缀", prefixEdit)
            val cb = checkBox("每轮录完自动拉片校验并保存到相册", cfgAutoSave)
            add(card, cb, topDp = 10)
            cb.setOnCheckedChangeListener { _, checked ->
                cfgAutoSave = checked
                prefs.edit().putBoolean("auto_save", checked).apply()
            }

            val progVal = Ui.tv(this, "空闲", 13f, Ui.TEXT, bold = true)
            addRow(card, "进度", progVal, topDp = 10)
            val summaryBox = Ui.monoBox(this, runSummary.ifEmpty { "还没有连跑记录" })
            add(card, summaryBox, topDp = 8)

            val startBtn = Ui.primaryBtn(this, "开始连跑") {
                if (runActive) {
                    toast("连跑进行中")
                    return@primaryBtn
                }
                if (backend == null) {
                    toast("请先连接设备")
                    return@primaryBtn
                }
                val rounds = (roundsEdit.text.toString().toIntOrNull() ?: cfgRounds).coerceIn(1, 30)
                val each = (eachEdit.text.toString().toIntOrNull() ?: cfgEachSec).coerceIn(5, 60)
                val pre = sanitizePrefix(prefixEdit.text.toString())
                cfgRounds = rounds
                cfgEachSec = each
                cfgPrefix = pre
                cfgAutoSave = cb.isChecked
                prefs.edit().putInt("rounds", rounds).putInt("each_sec", each)
                    .putString("prefix", pre).putBoolean("auto_save", cfgAutoSave).apply()
                startRun(rounds, each, pre, cfgAutoSave)
            }
            val stopBtn = Ui.outlineBtn(this, "停止连跑") {
                if (runActive) {
                    runActive = false
                    log("连跑：收到停止请求，本轮结束后停")
                    toast("会在本轮结束后停下")
                } else {
                    toast("当前没有连跑")
                }
            }
            addBtns(card, startBtn, stopBtn, topDp = 12)
            add(card, Ui.label(this, "每轮录到设定秒数会自动停止，拿到回执后再开下一轮。连跑期间请让手机端保持在前台亮屏。"), topDp = 8)

            liveSheet = {
                progVal.text = if (runActive) runProgress else "空闲"
                progVal.setTextColor(if (runActive) Ui.RED else Ui.TEXT)
                val txt = runSummary.ifEmpty { "还没有连跑记录" }
                if (summaryBox.text.toString() != txt) summaryBox.text = txt
            }
            liveSheet?.invoke()
        }
    }

    /* ================= 日志 ================= */

    private fun fetchEvents(done: () -> Unit) {
        val b = backend
        if (b == null) {
            eventsTail = "尚未连接设备"
            done()
            return
        }
        Thread {
            val txt = try {
                b.events(40)
            } catch (e: Exception) {
                ""
            }
            runOnUiThread {
                val pretty = txt.lines().filter { it.isNotBlank() }.mapNotNull { line ->
                    try {
                        val j = JSONObject(line)
                        val det = j.optJSONObject("detail")
                        val task = j.optString("task_id", "")
                        val s = StringBuilder("seq ${j.optInt("seq")} ${j.optString("type")}")
                        if (task.isNotEmpty() && task != "null") s.append(" · ").append(task)
                        if (det != null && det.length() > 0) s.append(" ").append(det.toString())
                        s.toString()
                    } catch (e: Exception) {
                        null
                    }
                }.takeLast(40).joinToString("\n")
                eventsTail = pretty.ifEmpty { "暂无事件" }
                done()
            }
        }.start()
    }

    private fun openLogSheet() {
        sheet("日志", 0.8f) { card, _, refill ->
            addBtns(card,
                Ui.primaryBtn(this, "导出记录表") {
                    exportRecords()
                    refill()
                },
                Ui.outlineBtn(this, "打开保存目录") {
                    openSaveDir()
                },
                topDp = 6)
            if (exportedPath.isNotEmpty()) {
                add(card, Ui.monoBox(this, "导出位置：$exportedPath"), topDp = 8)
            }
            add(card, Ui.label(this, "最近记录（共 ${recordLines.size} 条）"), topDp = 12)
            val recent = recordLines.takeLast(8).joinToString("\n") { formatRecLine(it) }
            add(card, Ui.monoBox(this, recent.ifEmpty { "还没有记录" }), topDp = 4)

            add(card, Ui.label(this, "手机端事件日志（最近 40 条）"), topDp = 12)
            val ev = eventsTail
            add(card, Ui.monoBox(this, ev?.ifEmpty { "暂无事件" } ?: "读取中…"), topDp = 4)
            add(card, Ui.outlineBtn(this, "刷新事件") {
                eventsTail = null
                refill()
            }, topDp = 10)

            add(card, Ui.label(this, "本机操作日志（最近 15 条）"), topDp = 12)
            add(card, Ui.monoBox(this, logs.takeLast(15).joinToString("\n").ifEmpty { "暂无" }), topDp = 4)

            if (eventsTail == null) fetchEvents { refill() }
        }
    }

    /* ================= 片段（读取拍摄端已录片段，可下载到本机后播放） ================= */

    private fun clipLocalFile(task: String, seg: String): File = File(File(filesDir, "clips/$task"), "$seg.mp4")

    private fun remoteGalErrCn(code: String): String = when (code) {
        "DISABLED" -> "拍摄端已关闭自动存相册"
        "NOT_DONE" -> "文件收尾失败，未写入相册"
        else -> galleryErrCn(code).ifEmpty { code }
    }

    private fun remoteFailCn(code: String): String = when (code) {
        "", "null" -> "未知原因"
        "NO_RECEIPT" -> "没有收尾记录"
        "FINALIZE_ERROR" -> "相机收尾出错"
        "FILE_MISSING_OR_EMPTY" -> "文件不存在或为空"
        "NOT_DECODABLE" -> "读不出时长，不可播放"
        "RECOVERED_NO_RECEIPT" -> "录制被异常中断"
        "SEGMENT_NOT_FOUND" -> "拍摄端没有这段文件"
        else -> code
    }

    private fun iconView(resId: Int, sizeDp: Int, tint: Int): ImageView {
        val v = ImageView(this)
        v.setImageResource(resId)
        v.setColorFilter(tint)
        return v
    }

    private fun refreshClips(onDone: () -> Unit) {
        val b = backend
        if (b == null) {
            clipsError = "还没有连接拍摄端，先在「连接」里填地址"
            clipsLoading = false
            onDone()
            return
        }
        if (clipsLoading) {
            onDone()
            return
        }
        clipsLoading = true
        Thread {
            val (code, obj) = try {
                b.clips()
            } catch (e: Exception) {
                0 to null
            }
            runOnUiThread {
                clipsLoading = false
                if (code == 200 && obj != null) {
                    val arr = obj.optJSONArray("clips")
                    val list = ArrayList<RemoteClip>()
                    if (arr != null) {
                        for (i in 0 until arr.length()) {
                            val o = arr.optJSONObject(i) ?: continue
                            list.add(parseRemoteClip(o))
                        }
                    }
                    remoteClips = list.sortedByDescending { it.finalizedEpochMs }
                    clipsError = ""
                    clipsFetchedAt = System.currentTimeMillis()
                } else {
                    clipsError = when {
                        code == 404 -> "拍摄端版本较旧，没有片段列表接口（/v1/clips），请把拍摄端更新到新版"
                        code == 0 && b.lastError().isNotEmpty() -> b.lastError()
                        code == 0 -> "连不上拍摄端"
                        else -> "读取失败（HTTP $code）"
                    }
                    if (remoteClips.isEmpty()) log("读取拍摄端片段列表失败：$clipsError")
                }
                onDone()
            }
        }.start()
    }

    private fun openClipsSheet() {
        clipsError = ""
        refreshClips {
            val dlg = clipsSheetDlg
            if (dlg != null && dlg.isShowing) clipsRefill?.invoke()
        }
        sheet("片段", 0.84f) { card, dlg, refill ->
            clipsSheetDlg = dlg
            clipsRefill = refill
            add(card, Ui.label(this, "读取拍摄端已经录好的片段（只读，不会改动拍摄端）。没下载的显示「未下载」，先点下载存到本机；下载后点蓝色播放键即可观看。"), topDp = 4)

            // 统计卡：片段 / 可播放 / 失败 / 剩余
            val okCount = remoteClips.count { it.playable }
            val failCount = remoteClips.size - okCount
            val free = health?.l("storage_free_bytes", 0L) ?: 0L
            val sc = LinearLayout(this)
            sc.orientation = LinearLayout.HORIZONTAL
            sc.background = Ui.round(this, Color.parseColor("#14161F"), 12f, Color.parseColor("#2A2F42"), 1f)
            sc.setPadding(0, d(9), 0, d(9))
            val stats = listOf(
                Triple(remoteClips.size.toString(), "片段", Ui.TEXT),
                Triple(okCount.toString(), "可播放", Color.parseColor("#FFD60A")),
                Triple(failCount.toString(), "失败", Ui.RED),
                Triple(if (free > 0) GB(free) else "—", "剩余", Ui.TEXT)
            )
            for ((v, l, col) in stats) {
                val colView = LinearLayout(this)
                colView.orientation = LinearLayout.VERTICAL
                colView.gravity = Gravity.CENTER
                val vt = Ui.tv(this, v, 13f, col, bold = true)
                vt.gravity = Gravity.CENTER
                colView.addView(vt)
                val lt = Ui.tv(this, l, 10f, Ui.SUB)
                lt.gravity = Gravity.CENTER
                colView.addView(lt, LinearLayout.LayoutParams(WC, WC).apply { topMargin = d(2) })
                sc.addView(colView, LinearLayout.LayoutParams(0, WC, 1f))
            }
            add(card, sc, topDp = 10)

            // 刷新行
            val infoRow = LinearLayout(this)
            infoRow.orientation = LinearLayout.HORIZONTAL
            infoRow.gravity = Gravity.CENTER_VERTICAL
            val fetched = if (clipsFetchedAt > 0) "更新于 " + SimpleDateFormat("HH:mm:ss", Locale.US).format(Date(clipsFetchedAt)) else "还没读取"
            infoRow.addView(Ui.label(this, "共 ${remoteClips.size} 段 · $fetched"), LinearLayout.LayoutParams(0, WC, 1f))
            val refreshBtn = Ui.tv(this, if (clipsLoading) "读取中…" else "刷新", 12f, Color.parseColor("#8B6BFF"), bold = true)
            refreshBtn.setPadding(d(8), d(4), d(2), d(4))
            refreshBtn.setOnClickListener {
                if (!clipsLoading) refreshClips { refill() }
            }
            infoRow.addView(refreshBtn)
            add(card, infoRow, topDp = 12)

            if (clipsError.isNotEmpty()) {
                add(card, Ui.tv(this, clipsError, 12f, Ui.RED, bold = true), topDp = 6)
            }

            if (remoteClips.isEmpty()) {
                if (clipsLoading) {
                    val loadRow = LinearLayout(this)
                    loadRow.orientation = LinearLayout.HORIZONTAL
                    loadRow.gravity = Gravity.CENTER_VERTICAL
                    loadRow.setPadding(0, d(18), 0, d(18))
                    loadRow.addView(ProgressBar(this, null, android.R.attr.progressBarStyleSmall), LinearLayout.LayoutParams(d(18), d(18)).apply { rightMargin = d(8) })
                    loadRow.addView(Ui.tv(this, "正在读取拍摄端片段列表…", 12.5f, Ui.SUB))
                    add(card, loadRow, topDp = 4)
                } else if (clipsError.isEmpty()) {
                    add(card, Ui.tv(this, "拍摄端还没有录制片段", 12.5f, Ui.SUB), topDp = 14)
                    add(card, Ui.label(this, "先在「录制」里录一段，或去拍摄端按快门录一段，回来点「刷新」就能看到。"), topDp = 4)
                } else {
                    add(card, Ui.outlineBtn(this, "重新读取") {
                        clipsError = ""
                        refreshClips { refill() }
                    }, topDp = 10)
                }
                return@sheet
            }

            // 提示条
            val hint = LinearLayout(this)
            hint.orientation = LinearLayout.HORIZONTAL
            hint.gravity = Gravity.CENTER_VERTICAL
            hint.background = Ui.round(this, Color.parseColor("#1B1E2C"), 10f, Color.parseColor("#2A2F42"), 1f)
            hint.setPadding(d(10), d(7), d(10), d(7))
            hint.addView(iconView(R.drawable.ic_film, 15, Ui.SUB), LinearLayout.LayoutParams(d(15), d(15)).apply { rightMargin = d(6) })
            hint.addView(Ui.tv(this, "未下载的片段只显示「未下载」；下载到本机后才能播放", 11f, Ui.SUB), LinearLayout.LayoutParams(0, WC, 1f))
            add(card, hint, topDp = 10)

            // 列表
            val listCard = LinearLayout(this)
            listCard.orientation = LinearLayout.VERTICAL
            listCard.background = Ui.round(this, Color.parseColor("#14161F"), 12f, Color.parseColor("#2A2F42"), 1f)
            listCard.setPadding(d(11), d(4), d(11), d(4))
            remoteClips.forEachIndexed { idx, c ->
                if (idx > 0) {
                    val div = View(this)
                    div.setBackgroundColor(Color.parseColor("#1E222E"))
                    val lp = LinearLayout.LayoutParams(MP, 1)
                    lp.leftMargin = d(68)
                    listCard.addView(div, lp)
                }
                listCard.addView(clipRowView(c, refill))
            }
            add(card, listCard, topDp = 10)
            add(card, Ui.label(this, "片段按录制时间倒序 · 失败或没有收尾记录的片段不可播放 · 下载只保存到这台控制手机的应用目录，不会改动拍摄端"), topDp = 10)
        }
    }

    /** 片段列表的一行：与拍摄端片段管理器同款结构（缩略图 + 名称/标签 + 任务·时长·大小 + 相册/本机状态 + 右侧按钮） */
    private fun clipRowView(c: RemoteClip, onChanged: () -> Unit): View {
        val key = "${c.task}/${c.seg}"
        val local = clipLocalFile(c.task, c.seg)
        val downloaded = local.isFile && local.length() > 0
        val downloading = clipDownloading.contains(key)

        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        row.gravity = Gravity.CENTER_VERTICAL
        row.setPadding(0, d(9), 0, d(9))

        // 缩略图 58×44：已下载显示首帧；未下载显示胶片图标 +「未下载」
        val th = FrameLayout(this)
        th.background = Ui.round(this, Color.parseColor("#1B1E2C"), 7f)
        val img = ImageView(this)
        img.scaleType = ImageView.ScaleType.CENTER_CROP
        img.visibility = View.GONE
        th.addView(img, FrameLayout.LayoutParams(MP, MP))
        val ph = LinearLayout(this)
        ph.orientation = LinearLayout.VERTICAL
        ph.gravity = Gravity.CENTER
        ph.addView(iconView(R.drawable.ic_film, 17, if (c.playable) Color.parseColor("#6F768B") else Color.parseColor("#8A4A50")), LinearLayout.LayoutParams(d(17), d(17)))
        val phText = TextView(this)
        phText.text = when {
            !c.playable -> "无文件"
            downloaded -> "已下载"
            else -> "未下载"
        }
        phText.textSize = 8f
        phText.setTextColor(if (c.playable) Ui.FAINT else Ui.RED)
        phText.includeFontPadding = false
        phText.gravity = Gravity.CENTER
        ph.addView(phText, LinearLayout.LayoutParams(WC, WC).apply { topMargin = d(2) })
        th.addView(ph, FrameLayout.LayoutParams(MP, MP))
        if (downloaded) {
            val cached = synchronized(clipThumbs) { clipThumbs[key] }
            if (cached != null) {
                img.setImageBitmap(cached)
                img.visibility = View.VISIBLE
                ph.visibility = View.GONE
            } else if (backend?.isDemo != true) {
                Thread {
                    val bmp = clipThumbFor(key, local)
                    if (bmp != null) runOnUiThread {
                        img.setImageBitmap(bmp)
                        img.visibility = View.VISIBLE
                        ph.visibility = View.GONE
                    }
                }.start()
            }
        }
        row.addView(th, LinearLayout.LayoutParams(d(58), d(44)))

        val info = LinearLayout(this)
        info.orientation = LinearLayout.VERTICAL
        val lpInfo = LinearLayout.LayoutParams(0, WC, 1f)
        lpInfo.leftMargin = d(9)
        row.addView(info, lpInfo)

        val line1 = LinearLayout(this)
        line1.orientation = LinearLayout.HORIZONTAL
        line1.gravity = Gravity.CENTER_VERTICAL
        line1.addView(Ui.tv(this, "${c.seg}.mp4", 12.5f, Ui.TEXT, bold = true))
        val tag = Ui.tv(this, if (c.playable) "✓ 可播放" else "✕ 不可播放", 9f, if (c.playable) Ui.GREEN else Ui.RED, bold = true)
        tag.setPadding(d(5), d(2), d(5), d(2))
        tag.background = Ui.round(this, if (c.playable) Ui.GREEN_BG else Ui.RED_BG, 5f)
        val lpTag = LinearLayout.LayoutParams(WC, WC)
        lpTag.leftMargin = d(5)
        line1.addView(tag, lpTag)
        info.addView(line1)

        val line2Text = if (c.playable) {
            val dur = if (c.durationMs > 0) clockMs(c.durationMs) else "—"
            val sz = if (c.sizeBytes > 0) MB(c.sizeBytes) else "—"
            "任务 ${c.task} · $dur · $sz"
        } else {
            "任务 ${c.task} · 收尾失败：${remoteFailCn(c.failReason)} · 文件不完整"
        }
        val l2 = Ui.tv(this, line2Text, 11f, Ui.SUB)
        l2.isSingleLine = true
        l2.ellipsize = TextUtils.TruncateAt.END
        info.addView(l2, LinearLayout.LayoutParams(MP, WC).apply { topMargin = d(3) })

        val gText = when {
            c.gallerySaved -> "拍摄端相册：已存 · ${c.galleryRelPath.ifEmpty { "Movies/MiniCam" }}"
            c.galleryErr.isNotEmpty() && c.galleryErr != "NOT_DONE" -> "拍摄端相册：未存（${remoteGalErrCn(c.galleryErr)}）"
            c.playable -> "拍摄端相册：未存"
            else -> "拍摄端相册：未存（文件收尾失败）"
        }
        val l3 = Ui.tv(this, gText, 10.5f, Ui.FAINT)
        l3.isSingleLine = true
        l3.ellipsize = TextUtils.TruncateAt.END
        info.addView(l3, LinearLayout.LayoutParams(MP, WC).apply { topMargin = d(2) })

        val localText: String
        val localColor: Int
        when {
            downloading -> {
                localText = "本机：正在下载…"
                localColor = Ui.AMBER
            }
            downloaded -> {
                localText = "本机：已下载 · 点播放键直接观看"
                localColor = Ui.GREEN
            }
            else -> {
                localText = "本机：未下载"
                localColor = Ui.FAINT
            }
        }
        info.addView(Ui.tv(this, localText, 10.5f, localColor), LinearLayout.LayoutParams(MP, WC).apply { topMargin = d(2) })

        // 右侧按钮：不可播放=红叉；下载中=转圈；已下载=蓝色播放；未下载=「下载」胶囊
        val holder = FrameLayout(this)
        val lpHolder = LinearLayout.LayoutParams(WC, d(34))
        lpHolder.leftMargin = d(6)
        row.addView(holder, lpHolder)
        when {
            !c.playable -> {
                val x = FrameLayout(this)
                x.background = Ui.round(this, Ui.RED_BG, 100f, Color.parseColor("#55FF6B70"), 1f)
                x.addView(iconView(R.drawable.ic_x, 15, Ui.RED), FrameLayout.LayoutParams(d(15), d(15), Gravity.CENTER))
                x.setOnClickListener { toast("该片段收尾失败或没有收尾记录，不可播放") }
                holder.addView(x, FrameLayout.LayoutParams(d(34), d(34), Gravity.CENTER_VERTICAL))
            }
            downloading -> {
                val pb = ProgressBar(this, null, android.R.attr.progressBarStyleSmall)
                holder.addView(pb, FrameLayout.LayoutParams(d(22), d(22), Gravity.CENTER))
            }
            downloaded -> {
                val pb2 = FrameLayout(this)
                pb2.background = Ui.round(this, Color.parseColor("#4F9CF7"), 100f)
                pb2.addView(iconView(R.drawable.ic_play, 15, Color.WHITE), FrameLayout.LayoutParams(d(15), d(15), Gravity.CENTER))
                pb2.setOnClickListener { if (!playLocalClip(local)) toast("打不开系统播放器，或本地文件已不存在") }
                holder.addView(pb2, FrameLayout.LayoutParams(d(34), d(34), Gravity.CENTER_VERTICAL))
            }
            else -> {
                val dl = Ui.tv(this, "下载", 11f, Color.WHITE, bold = true)
                dl.gravity = Gravity.CENTER
                dl.background = Ui.round(this, Color.parseColor("#4F9CF7"), 100f)
                dl.setPadding(d(10), d(5), d(10), d(5))
                dl.setOnClickListener { startClipDownload(c, onChanged) }
                holder.addView(dl, FrameLayout.LayoutParams(WC, WC, Gravity.CENTER_VERTICAL))
            }
        }

        row.setOnClickListener {
            when {
                !c.playable -> toast("该片段收尾失败或没有收尾记录，不可播放")
                downloading -> toast("正在下载 ${c.seg}.mp4 …")
                downloaded -> if (!playLocalClip(local)) toast("打不开系统播放器，或本地文件已不存在")
                else -> startClipDownload(c, onChanged)
            }
        }
        return row
    }

    /** 把拍摄端的一段片段下载到本机应用目录（校验大小与 SHA-256），完成后即可播放 */
    private fun startClipDownload(c: RemoteClip, onChanged: () -> Unit) {
        val b = backend
        if (b == null) {
            toast("请先连接设备")
            return
        }
        if (!c.playable) {
            toast("该片段收尾失败或没有收尾记录，不可播放")
            return
        }
        val key = "${c.task}/${c.seg}"
        if (clipDownloading.contains(key)) {
            toast("正在下载 ${c.seg}.mp4 …")
            return
        }
        clipDownloading.add(key)
        onChanged()
        toast("开始下载 ${c.seg}.mp4 …")
        log("下载片段 $key（${if (c.sizeBytes > 0) MB(c.sizeBytes) else "大小未知"}）…")
        Thread {
            val dir = File(filesDir, "clips/${c.task}")
            val f = File(dir, "${c.seg}.mp4")
            val (code, data) = try {
                b.file(c.task, c.seg)
            } catch (e: Exception) {
                0 to ByteArray(0)
            }
            var err = ""
            if (code != 200 || data.isEmpty()) {
                err = if (code == 200) "下载到空文件" else if (code == 0 && b.lastError().isNotEmpty()) b.lastError() else "HTTP $code"
            } else if (c.sizeBytes > 0 && data.size.toLong() != c.sizeBytes) {
                err = "大小不一致（应为 ${c.sizeBytes} 字节，实际 ${data.size} 字节）"
            } else if (c.sha256.isNotEmpty() && sha256Hex(data) != c.sha256) {
                err = "文件摘要对不上，下载可能损坏"
            } else {
                try {
                    dir.mkdirs()
                    f.writeBytes(data)
                } catch (e: Exception) {
                    err = e.message ?: "写文件失败"
                }
            }
            runOnUiThread {
                clipDownloading.remove(key)
                if (err.isEmpty()) {
                    synchronized(clipThumbs) { clipThumbs.remove(key) }
                    log("片段已下载：$key → ${f.absolutePath}")
                    toast("已下载 ${c.seg}.mp4，点播放键即可观看")
                } else {
                    log("下载片段失败：$key（$err）")
                    toast("下载失败：$err")
                }
                onChanged()
            }
        }.start()
    }

    /** 取本地片段首帧缩成 240 宽做缩略图（失败返回 null，界面保留「已下载」占位） */
    private fun clipThumbFor(key: String, f: File): Bitmap? {
        synchronized(clipThumbs) { clipThumbs[key]?.let { return it } }
        if (!f.isFile || f.length() == 0L) return null
        val mmr = MediaMetadataRetriever()
        return try {
            mmr.setDataSource(f.absolutePath)
            val full = mmr.getFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC) ?: return null
            if (full.width <= 0 || full.height <= 0) {
                full.recycle()
                return null
            }
            val h = maxOf(1, (240f * full.height / full.width).toInt())
            val scaled = Bitmap.createScaledBitmap(full, 240, h, true)
            if (scaled !== full) full.recycle()
            synchronized(clipThumbs) {
                if (clipThumbs.size > 60) clipThumbs.clear()
                clipThumbs[key] = scaled
            }
            scaled
        } catch (e: Exception) {
            null
        } finally {
            try {
                mmr.release()
            } catch (_: Exception) {
            }
        }
    }

    /** 用系统播放器播放已下载到本机的片段（FileProvider 授权读取） */
    private fun playLocalClip(f: File): Boolean {
        if (backend?.isDemo == true) {
            toast("演示模式的片段是模拟文件，不能真的播放；连上拍摄端后下载的片段可以播放")
            return true
        }
        if (!f.isFile || f.length() == 0L) return false
        return try {
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", f)
            val i = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "video/mp4")
                clipData = ClipData.newRawUri("clip", uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivity(i)
            log("播放本地片段：${f.name}")
            true
        } catch (e: Exception) {
            log("播放片段失败：${e.javaClass.simpleName} ${e.message ?: ""}")
            false
        }
    }

    /* ================= 预览清晰度 ================= */

    private fun qualityChipText(): String {
        val lv = previewLevelById(cfgPreviewLevel)
        val f = curFrame
        val res = if (f != null && f.w > 0 && f.h > 0) {
            if (f.rot == 90 || f.rot == 270) "${f.h}×${f.w}" else "${f.w}×${f.h}"
        } else ""
        return if (res.isNotEmpty()) "清晰度 · ${lv.name}（$res） ›" else "清晰度 · ${lv.name} ›"
    }

    /** 以拍摄端 /v1/health 的 camera.preview_level 为准同步当前档位（刚在本地切过 3 秒内不覆盖，避免旧值回弹） */
    private fun syncLevelFromHealth(h: JSONObject) {
        if (SystemClock.elapsedRealtime() - levelChangedAt < 3000L) return
        val lvl = h.o("camera")?.s("preview_level") ?: ""
        if (lvl.isEmpty()) return
        val id = previewLevelById(lvl).id
        if (id != cfgPreviewLevel) {
            cfgPreviewLevel = id
            prefs.edit().putString("preview_level", id).apply()
        }
    }

    private fun updateQualityChip() {
        if (::qualityChip.isInitialized) qualityChip.text = qualityChipText()
    }

    private fun openQualitySheet() {
        sheet("预览清晰度", 0.66f) { card, _, refill ->
            val cur = previewLevelById(cfgPreviewLevel)
            val busy = curState == "STARTING" || curState == "RECORDING" || curState == "FINALIZING"
            add(card, Ui.label(this, "只影响实时预览的清晰度和流畅度，不影响录到相册的视频画质。"), topDp = 8)
            if (busy) {
                add(card, Ui.tv(this, "正在录制，停止录制后才能切换清晰度", 12f, Ui.AMBER, bold = true), topDp = 8)
            }
            if (backend == null) {
                add(card, Ui.tv(this, "还没有连接拍摄端：现在选好，连接后自动生效", 12f, Ui.SUB), topDp = 6)
            }
            for (item in PREVIEW_LEVELS) {
                val selected = item.id == cur.id
                val row = LinearLayout(this)
                row.orientation = LinearLayout.HORIZONTAL
                row.gravity = Gravity.CENTER_VERTICAL
                row.setPadding(d(12), d(10), d(12), d(10))
                row.background = Ui.round(this,
                    if (selected) Color.parseColor("#2A8B6BFF") else Ui.FIELD, 16f,
                    if (selected) Color.parseColor("#8B6BFF") else Ui.LINE, 1f)
                val col = LinearLayout(this)
                col.orientation = LinearLayout.VERTICAL
                val title = item.name + "  " + item.w + "×" + item.h + (if (item.id == "standard") "  · 默认" else "")
                col.addView(Ui.tv(this, title, 13.5f, Ui.TEXT, bold = true))
                col.addView(Ui.tv(this, item.note, 11.5f, Ui.SUB))
                row.addView(col, LinearLayout.LayoutParams(0, WC, 1f))
                val mark = Ui.tv(this, if (selected) "✓ 当前" else "", 12f, Color.parseColor("#A78BFA"), bold = true)
                row.addView(mark)
                row.isClickable = true
                row.setOnClickListener {
                    if (busy) {
                        toast("录制中不能切换清晰度")
                        return@setOnClickListener
                    }
                    if (item.id == cfgPreviewLevel) {
                        refill()
                        return@setOnClickListener
                    }
                    selectPreviewLevel(item.id) { refill() }
                }
                val lp = LinearLayout.LayoutParams(MP, WC)
                lp.topMargin = d(10)
                card.addView(row, lp)
            }
            add(card, Ui.label(this, "流畅 480×360 · 标准 640×360 · 高清 1280×720 · 超清 1920×1080；拍摄端会在相机实际支持的分析尺寸里挑最接近的，实际分辨率以预览左下角显示为准，超清较吃性能。"), topDp = 12)
        }
    }

    private fun selectPreviewLevel(levelId: String, onDone: () -> Unit) {
        val old = cfgPreviewLevel
        val lv = previewLevelById(levelId)
        cfgPreviewLevel = lv.id
        levelChangedAt = SystemClock.elapsedRealtime()
        prefs.edit().putString("preview_level", lv.id).apply()
        updateQualityChip()
        val b = backend
        if (b == null) {
            toast("已选择「${lv.name}」，连接拍摄端后生效")
            log("预览清晰度预选：${lv.name}（未连接）")
            onDone()
            return
        }
        Thread {
            val (code, resp) = try {
                b.previewConfig(lv.id)
            } catch (e: Exception) {
                0 to null
            }
            runOnUiThread {
                levelChangedAt = SystemClock.elapsedRealtime()
                if (code == 200) {
                    val eff = resp?.s("effective")?.ifEmpty { null } ?: resp?.s("target") ?: "${lv.w}x${lv.h}"
                    log("预览清晰度：${lv.name}（目标 ${lv.w}×${lv.h}，实际 $eff，JPEG q${lv.quality}）")
                    toast("预览清晰度已切换：${lv.name}")
                } else {
                    val fr = resp?.s("fail_reason")?.ifEmpty { null } ?: "HTTP $code"
                    cfgPreviewLevel = old
                    prefs.edit().putString("preview_level", old).apply()
                    updateQualityChip()
                    val msg = when (fr) {
                        "BUSY_RECORDING" -> "录制中不能切换清晰度"
                        "PERMISSION_DENIED" -> "拍摄端相机权限未授予"
                        else -> if (code == 404) "拍摄端版本较旧，不支持切换清晰度" else "切换失败：$fr"
                    }
                    log("切换清晰度失败：$msg")
                    toast(msg)
                }
                onDone()
            }
        }.start()
    }

    /* ================= 通用小部件 ================= */

    private fun addRow(card: LinearLayout, labelText: String, value: TextView, topDp: Int = 5) {
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        row.gravity = Gravity.CENTER_VERTICAL
        row.addView(Ui.tv(this, labelText, 12f, Ui.SUB), LinearLayout.LayoutParams(0, WC, 1f))
        row.addView(value)
        add(card, row, topDp = topDp)
    }

    private fun add(card: LinearLayout, v: View, topDp: Int = 0, bottomDp: Int = 0) {
        val lp = LinearLayout.LayoutParams(MP, WC)
        lp.topMargin = d(topDp)
        lp.bottomMargin = d(bottomDp)
        card.addView(v, lp)
    }

    private fun addField(card: LinearLayout, labelText: String, edit: EditText) {
        add(card, Ui.label(this, labelText), topDp = 10)
        val lp = LinearLayout.LayoutParams(MP, WC)
        lp.topMargin = d(5)
        lp.bottomMargin = d(2)
        card.addView(edit, lp)
    }

    private fun addBtns(card: LinearLayout, left: View, right: View, topDp: Int = 10) {
        val row = LinearLayout(this)
        row.orientation = LinearLayout.HORIZONTAL
        val l1 = LinearLayout.LayoutParams(0, WC, 1f)
        l1.rightMargin = d(5)
        val l2 = LinearLayout.LayoutParams(0, WC, 1f)
        l2.leftMargin = d(5)
        row.addView(left, l1)
        row.addView(right, l2)
        add(card, row, topDp = topDp)
    }

    private fun checkBox(text: String, checked: Boolean): CheckBox {
        val c = CheckBox(this)
        c.text = text
        c.textSize = 13f
        c.setTextColor(Ui.TEXT)
        c.isChecked = checked
        c.setPadding(0, d(4), 0, d(4))
        c.buttonTintList = ColorStateList.valueOf(Color.parseColor("#8B6BFF"))
        return c
    }

    /** 底部抽屉卡片：带可重绘的 refill，liveSheet 供 ticker 每 200ms 刷新动态内容 */
    private fun sheet(title: String, frac: Float, body: (LinearLayout, Dialog, () -> Unit) -> Unit): Dialog {
        var refill: () -> Unit = {}
        val dlg = Ui.showSheet(this, frac) { card, d ->
            refill = {
                card.removeAllViews()
                liveSheet = null
                card.addView(Ui.handle(this))
                card.addView(Ui.header(this, title, d))
                body(card, d, refill)
            }
            refill()
        }
        dlg.setOnDismissListener { liveSheet = null }
        return dlg
    }

    /* ================= 杂项 ================= */

    private fun log(msg: String) {
        val line = SimpleDateFormat("HH:mm:ss", Locale.US).format(Date()) + "  " + msg
        logs.add(line)
        while (logs.size > 300) logs.removeAt(0)
    }

    private fun toast(s: String) {
        Toast.makeText(this, s, Toast.LENGTH_SHORT).show()
    }
}

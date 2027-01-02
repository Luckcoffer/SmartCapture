package com.recorder.minicamcontrol

import android.app.Dialog
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

private const val P_MP = ViewGroup.LayoutParams.MATCH_PARENT
private const val P_WC = ViewGroup.LayoutParams.WRAP_CONTENT

/** 拍照页的快门：白色圆环 + 白色实心圆；拍照中圆环内换成半透明圆（中间叠转圈） */
private class ShutterRingView(ctx: Context) : View(ctx) {
    var busy: Boolean = false
        set(v) {
            field = v
            invalidate()
        }

    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = Color.WHITE
        strokeWidth = Ui.dp(ctx, 3).toFloat()
    }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.WHITE
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val cx = width / 2f
        val cy = height / 2f
        val r = minOf(cx, cy) - ring.strokeWidth / 2f
        canvas.drawCircle(cx, cy, r, ring)
        if (busy) {
            fill.color = Color.argb(90, 255, 255, 255)
            canvas.drawCircle(cx, cy, r * 0.55f, fill)
        } else {
            fill.color = Color.WHITE
            canvas.drawCircle(cx, cy, r - Ui.dp(context, 9).toFloat(), fill)
        }
    }
}

/**
 * 「拍照」页：远程快门 + 拍摄端照片墙 + 全屏看图 + 存本机相册。
 * 数据来自拍摄端 /v1/photos、/v1/photo/capture、/v1/photo/file。
 */
class PhotoCenter(
    private val act: MainActivity,
    private val backendProvider: () -> Backend?,
    private val freeBytesProvider: () -> Long,
    private val logger: (String) -> Unit,
    private val toaster: (String) -> Unit
) {
    private var photos: List<RemotePhoto> = emptyList()
    private var loading = false
    private var error = ""
    private var fetchedAt = 0L
    private var captureMode = ""
    private var photoSupported = true

    private var capturing = false
    private var captureNote = ""
    private var captureNoteErr = false

    private var sheetDlg: Dialog? = null
    private var refill: (() -> Unit)? = null
    private var flash: View? = null
    private var statusView: TextView? = null
    private var shutterView: ShutterRingView? = null
    private var springView: ProgressBar? = null

    private val thumbs = HashMap<String, Bitmap>()
    private val fulls = HashMap<String, Bitmap>()
    private val thumbPool = Executors.newFixedThreadPool(2)

    private var viewerDlg: Dialog? = null
    private var saving = false

    private fun dp(v: Number): Int = Ui.dp(act, v)

    // ---------------------------------------------------------------- 打开 / 刷新

    fun open() {
        error = ""
        captureNote = ""
        captureNoteErr = false
        sheetDlg?.dismiss()
        var localRefill: () -> Unit = {}
        val dlg = Ui.showSheet(act, 0.86f) { card, d ->
            val r: () -> Unit = {
                card.removeAllViews()
                card.addView(Ui.handle(act))
                card.addView(Ui.header(act, "拍照", d))
                buildSheet(card, d)
            }
            localRefill = r
            r()
        }
        sheetDlg = dlg
        refill = localRefill
        dlg.setOnDismissListener {
            sheetDlg = null
            refill = null
            flash = null
            statusView = null
            shutterView = null
            springView = null
            viewerDlg?.dismiss()
            viewerDlg = null
        }
        val decor = dlg.window?.decorView as? ViewGroup
        if (decor != null) {
            val fl = View(act)
            fl.setBackgroundColor(Color.WHITE)
            fl.alpha = 0f
            fl.visibility = View.GONE
            decor.addView(fl, ViewGroup.LayoutParams(P_MP, P_MP))
            flash = fl
        }
        refresh()
    }

    private fun refresh() {
        val b = backendProvider()
        if (b == null) {
            error = "还没有连接拍摄端，先在「连接」里填地址"
            loading = false
            refill?.invoke()
            return
        }
        if (loading) return
        loading = true
        refill?.invoke()
        Thread {
            val (code, obj) = try {
                b.photos()
            } catch (e: Exception) {
                0 to null
            }
            act.runOnUiThread {
                loading = false
                if (code == 200 && obj != null) {
                    val arr = obj.optJSONArray("photos")
                    val list = ArrayList<RemotePhoto>()
                    if (arr != null) {
                        for (i in 0 until arr.length()) {
                            val o = arr.optJSONObject(i) ?: continue
                            val p = parseRemotePhoto(o)
                            if (p.name.isNotEmpty()) list.add(p)
                        }
                    }
                    photos = list.sortedByDescending { it.epochMs }
                    captureMode = obj.s("capture_mode")
                    photoSupported = obj.optBoolean("photo_supported", true)
                    error = ""
                    fetchedAt = System.currentTimeMillis()
                } else {
                    error = when {
                        code == 404 -> "拍摄端版本较旧，没有照片接口（/v1/photos），请把拍摄端更新到 0.5.0 及以上"
                        code == 0 && b.lastError().isNotEmpty() -> b.lastError()
                        code == 0 -> "连不上拍摄端"
                        else -> "读取照片失败（HTTP $code）"
                    }
                    if (photos.isEmpty()) logger("读取拍摄端照片列表失败：$error")
                }
                refill?.invoke()
            }
        }.start()
    }

    // ---------------------------------------------------------------- 界面

    private fun cardAdd(card: LinearLayout, v: View, topDp: Int) {
        val lp = LinearLayout.LayoutParams(P_MP, P_WC)
        lp.topMargin = dp(topDp)
        card.addView(v, lp)
    }

    private fun buildSheet(card: LinearLayout, d: Dialog) {
        card.addView(Ui.label(act, "远程控制拍摄端拍一张；拍好的照片存在拍摄端相册（Pictures/MiniCam），在这里可以直接看。"))

        if (!photoSupported) {
            val warn = Ui.tv(act, "这台拍摄端手机不支持拍照，只能看已有的照片。", 12f, Ui.AMBER, bold = true)
            cardAdd(card, warn, 8)
        }

        // ---- 快门卡片 ----
        val sc = LinearLayout(act)
        sc.orientation = LinearLayout.VERTICAL
        sc.gravity = Gravity.CENTER_HORIZONTAL
        sc.background = Ui.round(act, Color.parseColor("#14161F"), 16f, Color.parseColor("#2A2F42"), 1f)
        sc.setPadding(dp(14), dp(13), dp(14), dp(13))

        val title = Ui.tv(act, "远程快门", 13.5f, Ui.TEXT, bold = true)
        title.gravity = Gravity.CENTER
        sc.addView(title)

        val modeText = when (captureMode) {
            "photo" -> "拍摄端现在停在「拍照」模式"
            "video" -> "拍摄端现在停在「录像」模式（远程拍照不用切模式，不会影响手机界面）"
            else -> "拍照不用管拍摄端停在录像还是拍照模式"
        }
        val modeLine = Ui.tv(act, modeText, 10.5f, Ui.FAINT)
        modeLine.gravity = Gravity.CENTER
        modeLine.setPadding(dp(6), dp(4), dp(6), 0)
        sc.addView(modeLine, LinearLayout.LayoutParams(P_MP, P_WC))

        val holder = FrameLayout(act)
        val btn = ShutterRingView(act)
        btn.busy = capturing
        btn.isClickable = true
        btn.contentDescription = "远程拍照"
        btn.setOnClickListener { if (!capturing) doCapture() }
        holder.addView(btn, FrameLayout.LayoutParams(dp(72), dp(72), Gravity.CENTER))
        val pb = ProgressBar(act)
        pb.visibility = if (capturing) View.VISIBLE else View.GONE
        holder.addView(pb, FrameLayout.LayoutParams(dp(22), dp(22), Gravity.CENTER))
        shutterView = btn
        springView = pb
        sc.addView(holder, LinearLayout.LayoutParams(dp(72), dp(72)).apply { topMargin = dp(8) })

        val st = Ui.tv(act, statusLine(), 11.5f, statusColor())
        st.gravity = Gravity.CENTER
        st.setPadding(dp(6), dp(8), dp(6), 0)
        st.minHeight = dp(18)
        statusView = st
        sc.addView(st, LinearLayout.LayoutParams(P_MP, P_WC))

        cardAdd(card, sc, 10)

        // ---- 统计卡 ----
        val okCount = photos.count { it.canRead }
        val latest = photos.firstOrNull()
        val free = freeBytesProvider()
        val stc = LinearLayout(act)
        stc.orientation = LinearLayout.HORIZONTAL
        stc.background = Ui.round(act, Color.parseColor("#14161F"), 12f, Color.parseColor("#2A2F42"), 1f)
        stc.setPadding(0, dp(9), 0, dp(9))
        val stats = listOf(
            Triple(photos.size.toString(), "照片", Ui.TEXT),
            Triple(if (latest != null) hmTime(latest.epochMs) else "—", "最近一张", Ui.TEXT),
            Triple(if (free > 0) GB(free) else "—", "剩余", Ui.TEXT),
            Triple(when (captureMode) { "photo" -> "拍照"; "video" -> "录像"; else -> "—" }, "拍摄端模式", Color.parseColor("#FFD60A"))
        )
        for ((v, l, col) in stats) {
            val colView = LinearLayout(act)
            colView.orientation = LinearLayout.VERTICAL
            colView.gravity = Gravity.CENTER
            val vt = Ui.tv(act, v, 13f, col, bold = true)
            vt.gravity = Gravity.CENTER
            vt.isSingleLine = true
            colView.addView(vt)
            val lt = Ui.tv(act, l, 10f, Ui.SUB)
            lt.gravity = Gravity.CENTER
            colView.addView(lt, LinearLayout.LayoutParams(P_WC, P_WC).apply { topMargin = dp(2) })
            stc.addView(colView, LinearLayout.LayoutParams(0, P_WC, 1f))
        }
        cardAdd(card, stc, 10)

        // ---- 刷新行 ----
        val infoRow = LinearLayout(act)
        infoRow.orientation = LinearLayout.HORIZONTAL
        infoRow.gravity = Gravity.CENTER_VERTICAL
        val fetched = if (fetchedAt > 0) "更新于 " + SimpleDateFormat("HH:mm:ss", Locale.US).format(Date(fetchedAt)) else "还没读取"
        infoRow.addView(Ui.label(act, "共 ${photos.size} 张（可看 $okCount 张）· $fetched"), LinearLayout.LayoutParams(0, P_WC, 1f))
        val refreshBtn = Ui.tv(act, if (loading) "读取中…" else "刷新", 12f, Color.parseColor("#8B6BFF"), bold = true)
        refreshBtn.setPadding(dp(8), dp(4), dp(2), dp(4))
        refreshBtn.setOnClickListener {
            if (!loading) refresh()
        }
        infoRow.addView(refreshBtn)
        cardAdd(card, infoRow, 10)

        if (error.isNotEmpty()) {
            cardAdd(card, Ui.tv(act, error, 12f, Ui.RED, bold = true), 6)
        }

        if (photos.isEmpty()) {
            if (loading) {
                val loadRow = LinearLayout(act)
                loadRow.orientation = LinearLayout.HORIZONTAL
                loadRow.gravity = Gravity.CENTER_VERTICAL
                loadRow.setPadding(0, dp(18), 0, dp(18))
                loadRow.addView(ProgressBar(act, null, android.R.attr.progressBarStyleSmall), LinearLayout.LayoutParams(dp(18), dp(18)).apply { rightMargin = dp(8) })
                loadRow.addView(Ui.tv(act, "正在读取拍摄端照片…", 12.5f, Ui.SUB))
                cardAdd(card, loadRow, 4)
            } else if (error.isEmpty()) {
                cardAdd(card, Ui.tv(act, "拍摄端还没有拍过照片", 12.5f, Ui.SUB), 14)
                cardAdd(card, Ui.label(act, "点上面的白色快门拍一张；也可以在拍摄端手机上按快门拍。拍完这里点「刷新」或重新打开就能看到。"), 4)
            } else {
                cardAdd(card, Ui.outlineBtn(act, "重新读取") {
                    error = ""
                    refresh()
                }, 10)
            }
            return
        }

        // ---- 提示条 ----
        val hint = LinearLayout(act)
        hint.orientation = LinearLayout.HORIZONTAL
        hint.gravity = Gravity.CENTER_VERTICAL
        hint.background = Ui.round(act, Color.parseColor("#1B1E2C"), 10f, Color.parseColor("#2A2F42"), 1f)
        hint.setPadding(dp(10), dp(7), dp(10), dp(7))
        val hi = ImageView(act)
        hi.setImageResource(R.drawable.ic_shutter)
        hi.setColorFilter(Ui.SUB)
        hint.addView(hi, LinearLayout.LayoutParams(dp(14), dp(14)).apply { rightMargin = dp(6) })
        hint.addView(Ui.tv(act, "点缩略图全屏看大图；看完可以保存到本机相册", 11f, Ui.SUB), LinearLayout.LayoutParams(0, P_WC, 1f))
        cardAdd(card, hint, 10)

        // ---- 照片墙（3 列正方形）----
        val shown = photos.take(120)
        val gap = dp(6)
        val screenW = act.resources.displayMetrics.widthPixels
        val inner = (screenW - dp(18) * 2 - gap * 2).coerceAtLeast(dp(120))
        val cell = inner / 3
        val grid = LinearLayout(act)
        grid.orientation = LinearLayout.VERTICAL
        var i = 0
        while (i < shown.size) {
            val row = LinearLayout(act)
            row.orientation = LinearLayout.HORIZONTAL
            for (j in 0 until 3) {
                val idx = i + j
                if (idx >= shown.size) {
                    val empty = View(act)
                    row.addView(empty, LinearLayout.LayoutParams(cell, cell).apply { if (j > 0) leftMargin = gap })
                    continue
                }
                row.addView(photoCell(shown[idx], cell), LinearLayout.LayoutParams(cell, cell).apply { if (j > 0) leftMargin = gap })
            }
            grid.addView(row, LinearLayout.LayoutParams(P_WC, P_WC).apply { if (i > 0) topMargin = gap })
            i += 3
        }
        cardAdd(card, grid, 10)

        if (photos.size > shown.size) {
            cardAdd(card, Ui.label(act, "只显示最近 ${shown.size} 张，共 ${photos.size} 张"), 8)
        }
        cardAdd(card, Ui.label(act, "照片按拍摄时间倒序 · 原图存在拍摄端；保存到本机相册只存一份到这台控制手机的 Pictures/MiniCamControl"), 10)
    }

    private fun photoCell(p: RemotePhoto, sizePx: Int): View {
        val cell = FrameLayout(act)
        cell.background = Ui.round(act, Color.parseColor("#1B1E2C"), 10f, Color.parseColor("#2A2F42"), 1f)
        cell.clipToOutline = true
        cell.isClickable = true
        cell.setOnClickListener { openViewer(p) }

        val iv = ImageView(act)
        iv.scaleType = ImageView.ScaleType.CENTER_CROP
        cell.addView(iv, FrameLayout.LayoutParams(P_MP, P_MP))

        val ph = Ui.tv(act, if (p.canRead) "加载中" else "文件不在", 10f, Ui.FAINT)
        ph.gravity = Gravity.CENTER
        cell.addView(ph, FrameLayout.LayoutParams(P_MP, P_MP))

        val time = Ui.tv(act, shortTime(p.epochMs), 9f, Color.WHITE, bold = true)
        time.setPadding(dp(5), dp(2), dp(5), dp(2))
        time.background = Ui.round(act, Color.parseColor("#8C000000"), 6f)
        cell.addView(time, FrameLayout.LayoutParams(P_WC, P_WC, Gravity.BOTTOM or Gravity.START).apply {
            leftMargin = dp(5)
            bottomMargin = dp(5)
        })

        if (p.canRead) {
            val cached = synchronized(thumbs) { thumbs[p.name] }
            if (cached != null) {
                iv.setImageBitmap(cached)
                ph.visibility = View.GONE
            } else {
                loadThumb(p, iv, ph)
            }
        }
        return cell
    }

    private fun loadThumb(p: RemotePhoto, iv: ImageView, ph: TextView) {
        val b = backendProvider() ?: return
        val hit = synchronized(thumbs) { thumbs[p.name] }
        if (hit != null) {
            iv.setImageBitmap(hit)
            ph.visibility = View.GONE
            return
        }
        // 页面重绘（刷新 / 拍完照）时可能对同一张再发一次请求：不拦，交给缓存与 2 线程池兜底
        thumbPool.execute {
            val again = synchronized(thumbs) { thumbs[p.name] }
            if (again != null) {
                act.runOnUiThread {
                    iv.setImageBitmap(again)
                    ph.visibility = View.GONE
                }
                return@execute
            }
            val (code, bytes) = try {
                b.photoFile(p.name, true)
            } catch (e: Exception) {
                0 to ByteArray(0)
            }
            val bmp = if (code == 200 && bytes.isNotEmpty()) {
                try {
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                } catch (e: Exception) {
                    null
                }
            } else null
            act.runOnUiThread {
                if (bmp != null) {
                    synchronized(thumbs) {
                        if (thumbs.size > 120) thumbs.clear()
                        thumbs[p.name] = bmp
                    }
                    iv.setImageBitmap(bmp)
                    ph.visibility = View.GONE
                } else {
                    ph.text = if (code == 404) "文件不在" else "读不到"
                    ph.setTextColor(Ui.RED)
                }
            }
        }
    }

    // ---------------------------------------------------------------- 远程拍照

    private fun statusLine(): String = when {
        capturing -> "正在拍…（拍摄端出图并存入相册）"
        captureNote.isNotEmpty() -> captureNote
        else -> "点一下，让拍摄端拍一张"
    }

    private fun statusColor(): Int = when {
        capturing -> Ui.AMBER
        captureNoteErr -> Ui.RED
        captureNote.isNotEmpty() -> Ui.GREEN
        else -> Ui.SUB
    }

    private fun updateStatusUi() {
        statusView?.text = statusLine()
        statusView?.setTextColor(statusColor())
        shutterView?.busy = capturing
        springView?.visibility = if (capturing) View.VISIBLE else View.GONE
    }

    private fun doCapture() {
        val b = backendProvider()
        if (b == null) {
            toaster("请先连接拍摄端")
            return
        }
        if (capturing) return
        capturing = true
        captureNote = ""
        captureNoteErr = false
        updateStatusUi()
        logger("远程拍照：请拍摄端拍一张…")
        val rid = "p" + System.currentTimeMillis()
        Thread {
            val (code, obj) = try {
                b.photoCapture(rid)
            } catch (e: Exception) {
                0 to null
            }
            act.runOnUiThread {
                capturing = false
                if (code == 200 && obj != null && obj.optBoolean("accepted", false)) {
                    val pj = obj.optJSONObject("photo")
                    val name = pj?.s("name") ?: ""
                    val w = pj?.i("width") ?: 0
                    val h = pj?.i("height") ?: 0
                    val saved = pj?.optBoolean("gallery_saved", false) ?: false
                    val ms = obj.l("elapsed_ms", 0L)
                    val dim = if (w > 0 && h > 0) "$w × $h" else ""
                    captureNoteErr = false
                    captureNote = buildString {
                        append("已拍好")
                        if (name.isNotEmpty()) append(" · $name")
                        if (dim.isNotEmpty()) append(" · $dim")
                        append(if (saved) " · 已存拍摄端相册" else " · 未存进拍摄端相册")
                        if (ms > 0) append(" · ${ms} 毫秒")
                    }
                    logger("远程拍照成功：$name${if (dim.isNotEmpty()) "（$dim）" else ""}，用时 ${ms}ms")
                    flashOnce()
                    refresh()
                } else {
                    val fr = obj?.s("fail_reason") ?: ""
                    val txt = captureFailCn(fr, code, b)
                    captureNoteErr = true
                    captureNote = "没拍成：$txt"
                    logger("远程拍照失败：$txt")
                    updateStatusUi()
                }
            }
        }.start()
    }

    private fun captureFailCn(fr: String, code: Int, b: Backend): String = when (fr) {
        "BUSY_RECORDING" -> "拍摄端正在录制，等录完再拍"
        "PHOTO_UNSUPPORTED" -> "这台拍摄端手机不支持拍照"
        "PERMISSION_DENIED" -> "拍摄端没有相机权限"
        "CAMERA_NOT_BOUND" -> "拍摄端相机还没就绪，稍等再试"
        "PHOTO_BUSY" -> "拍摄端正在拍上一张，稍等一下"
        "STORAGE_LOW" -> "拍摄端剩余空间不足"
        "CAPTURE_TIMEOUT" -> "拍照超时，拍摄端没在 15 秒内返回"
        "CAPTURE_FAILED" -> "拍摄端相机出图失败，可以再试一次"
        "PHOTO_SAVE_FAILED" -> "拍摄端照片保存失败"
        "PHOTO_DIR_FAILED" -> "拍摄端照片目录建不了"
        "" -> when {
            code == 0 && b.lastError().isNotEmpty() -> b.lastError()
            code == 0 -> "连不上拍摄端"
            code == 401 -> "拍摄端要求重新验证，请重新连接"
            code == 404 -> "拍摄端版本较旧，没有远程拍照接口（/v1/photo/capture），请把拍摄端更新到 0.5.0"
            code == 504 -> "拍照超时，拍摄端没在 15 秒内返回"
            else -> "HTTP $code"
        }
        else -> fr
    }

    private fun flashOnce() {
        val f = flash ?: return
        f.animate().cancel()
        f.alpha = 0.45f
        f.visibility = View.VISIBLE
        f.animate().alpha(0f).setDuration(260L).withEndAction { f.visibility = View.GONE }.start()
    }

    // ---------------------------------------------------------------- 全屏看图

    private fun openViewer(p: RemotePhoto) {
        viewerDlg?.dismiss()
        saving = false
        val dlg = Dialog(act)
        dlg.requestWindowFeature(Window.FEATURE_NO_TITLE)

        val root = FrameLayout(act)
        root.setBackgroundColor(Color.parseColor("#03050A"))

        val img = ImageView(act)
        img.scaleType = ImageView.ScaleType.FIT_CENTER
        root.addView(img, FrameLayout.LayoutParams(P_MP, P_MP).apply {
            topMargin = dp(56)
            bottomMargin = dp(146)
        })

        val spin = ProgressBar(act)
        root.addView(spin, FrameLayout.LayoutParams(dp(32), dp(32), Gravity.CENTER))

        // 顶部：返回 + 文件名胶囊
        val back = FrameLayout(act)
        back.background = Ui.round(act, Color.parseColor("#66101826"), 100f, Color.parseColor("#38FFFFFF"), 1f)
        back.isClickable = true
        val backTv = Ui.tv(act, "‹", 20f, Color.WHITE, bold = true)
        backTv.gravity = Gravity.CENTER
        backTv.setPadding(0, 0, 0, dp(3))
        back.addView(backTv, FrameLayout.LayoutParams(P_WC, P_WC, Gravity.CENTER))
        back.setOnClickListener { dlg.dismiss() }
        root.addView(back, FrameLayout.LayoutParams(dp(38), dp(38), Gravity.TOP or Gravity.START).apply {
            leftMargin = dp(14)
            topMargin = dp(12)
        })

        val cap = Ui.tv(act, p.name, 11f, Color.WHITE, bold = true)
        cap.gravity = Gravity.CENTER
        cap.setPadding(dp(14), dp(8), dp(14), dp(8))
        cap.background = Ui.round(act, Color.parseColor("#66101826"), 100f, Color.parseColor("#38FFFFFF"), 1f)
        cap.isSingleLine = true
        cap.ellipsize = TextUtils.TruncateAt.MIDDLE
        root.addView(cap, FrameLayout.LayoutParams(P_WC, P_WC, Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply {
            topMargin = dp(14)
            leftMargin = dp(62)
            rightMargin = dp(62)
        })

        // 底部：元信息 + 保存按钮
        val meta = Ui.tv(act, photoMetaLine(p), 10.5f, Color.parseColor("#C7CEDD"))
        meta.gravity = Gravity.CENTER
        meta.setPadding(dp(18), 0, dp(18), 0)
        root.addView(meta, FrameLayout.LayoutParams(P_MP, P_WC, Gravity.BOTTOM).apply { bottomMargin = dp(96) })

        val save = Ui.tv(act, "保存到本机相册", 13f, Color.WHITE, bold = true)
        save.gravity = Gravity.CENTER
        val bg = GradientDrawable(
            GradientDrawable.Orientation.TL_BR,
            intArrayOf(Color.parseColor("#6366F1"), Color.parseColor("#8B5CF6"))
        )
        bg.cornerRadius = dp(14).toFloat()
        save.background = bg
        save.isClickable = true
        save.setOnClickListener { saveToLocal(p, save) }
        root.addView(save, FrameLayout.LayoutParams(P_MP, dp(46), Gravity.BOTTOM).apply {
            leftMargin = dp(28)
            rightMargin = dp(28)
            bottomMargin = dp(30)
        })

        dlg.setContentView(root)
        val w = dlg.window
        if (w != null) {
            w.setBackgroundDrawable(ColorDrawable(Color.parseColor("#03050A")))
            w.setLayout(P_MP, P_MP)
            w.setGravity(Gravity.CENTER)
        }
        dlg.setOnDismissListener {
            if (viewerDlg === dlg) viewerDlg = null
        }
        dlg.show()
        viewerDlg = dlg

        // 加载图片（优先内存缓存）
        if (!p.canRead) {
            spin.visibility = View.GONE
            meta.text = "这张照片在拍摄端已经读不到了"
            save.alpha = 0.4f
            return
        }
        val cached = synchronized(fulls) { fulls[p.name] }
        if (cached != null) {
            img.setImageBitmap(cached)
            spin.visibility = View.GONE
            return
        }
        val b = backendProvider()
        if (b == null) {
            spin.visibility = View.GONE
            meta.text = "还没有连接拍摄端"
            return
        }
        Thread {
            val (code, bytes) = try {
                b.photoFile(p.name, false)
            } catch (e: Exception) {
                0 to ByteArray(0)
            }
            val bmp = if (code == 200 && bytes.isNotEmpty()) decodeSampled(bytes, 1600) else null
            act.runOnUiThread {
                if (viewerDlg !== dlg || !dlg.isShowing) return@runOnUiThread
                spin.visibility = View.GONE
                if (bmp != null) {
                    img.setImageBitmap(bmp)
                    synchronized(fulls) {
                        if (fulls.size > 2) fulls.clear()
                        fulls[p.name] = bmp
                    }
                } else {
                    meta.text = "读取原图失败：${if (code == 0 && b.lastError().isNotEmpty()) b.lastError() else "HTTP $code"}"
                    logger("查看照片失败：${p.name}（HTTP $code）")
                }
            }
        }.start()
    }

    private fun decodeSampled(bytes: ByteArray, maxDim: Int): Bitmap? {
        return try {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
            val mx = maxOf(bounds.outWidth, bounds.outHeight)
            var sample = 1
            if (mx > 0) {
                while (mx / (sample * 2) >= maxDim) sample *= 2
            }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
        } catch (e: Exception) {
            null
        }
    }

    private fun saveToLocal(p: RemotePhoto, btn: TextView) {
        if (saving) return
        val b = backendProvider()
        if (b == null) {
            toaster("请先连接拍摄端")
            return
        }
        if (!p.canRead) {
            toaster("这张照片在拍摄端读不到了")
            return
        }
        saving = true
        btn.text = "保存中…"
        Thread {
            val (code, bytes) = try {
                b.photoFile(p.name, false)
            } catch (e: Exception) {
                0 to ByteArray(0)
            }
            if (code != 200 || bytes.isEmpty()) {
                act.runOnUiThread {
                    saving = false
                    btn.text = "保存到本机相册"
                    val why = if (code == 0 && b.lastError().isNotEmpty()) b.lastError() else "HTTP $code"
                    toaster("下载原图失败：$why")
                    logger("下载照片原图失败：${p.name}（$why）")
                }
                return@Thread
            }
            val r = PhotoSaver.save(act, p.name, bytes)
            act.runOnUiThread {
                saving = false
                if (r.ok) {
                    btn.text = if (r.already) "相册里已有" else "已存到本机相册"
                    btn.alpha = 0.55f
                } else {
                    btn.text = "保存到本机相册"
                }
                toaster(r.message)
                logger(if (r.ok) "照片已存本机：${p.name} → ${PhotoSaver.relativeDir()}" else "照片存本机失败：${p.name}（${r.message}）")
            }
        }.start()
    }

    private fun photoMetaLine(p: RemotePhoto): String {
        val parts = ArrayList<String>()
        if (p.width > 0 && p.height > 0) parts.add("${p.width} × ${p.height}")
        if (p.sizeBytes > 0) parts.add(MB(p.sizeBytes))
        if (p.epochMs > 0) parts.add(SimpleDateFormat("MM-dd HH:mm:ss", Locale.US).format(Date(p.epochMs)))
        parts.add("JPEG")
        parts.add(when {
            p.gallerySaved -> "拍摄端相册已存"
            p.galleryErr.isNotEmpty() -> "拍摄端相册未存（${galleryErrCn(p.galleryErr).ifEmpty { p.galleryErr }}）"
            else -> "拍摄端相册未存"
        })
        return parts.joinToString(" · ")
    }

    private fun shortTime(ms: Long): String =
        if (ms <= 0) "—" else SimpleDateFormat("MM-dd HH:mm", Locale.US).format(Date(ms))

    private fun hmTime(ms: Long): String =
        if (ms <= 0) "—" else SimpleDateFormat("HH:mm", Locale.US).format(Date(ms))
}

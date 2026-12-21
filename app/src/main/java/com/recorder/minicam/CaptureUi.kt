package com.recorder.minicam

import android.content.Context
import android.content.Intent
import android.graphics.drawable.GradientDrawable
import android.graphics.Typeface
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.StyleSpan
import android.text.style.TypefaceSpan
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Space
import android.widget.TextView
import android.widget.Toast
import androidx.camera.view.PreviewView
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 「原味相机」界面（方案 A）：全屏取景 + 大快门 + 左下缩略图 + 右下参数钮 + 底栏「片段 · 录制 · 日志」。
 * 参数卡片、改端口键盘、日志页、片段管理器都是叠在预览之上的层，初始 GONE。
 */
class CaptureUi(private val act: MainActivity, private val host: CaptureHost, previewView: PreviewView) {

    val root = FrameLayout(act)

    private lateinit var leftPill: LinearLayout
    private lateinit var leftDot: View
    private lateinit var leftText: TextView
    private lateinit var rightPill: LinearLayout
    private lateinit var rightText: TextView
    private lateinit var thumb: RoundThumbView
    private lateinit var shutter: ShutterButton

    /* ---- 方案 B 液态玻璃：底部玻璃托盘 + 上方玻璃分段（录像 / 拍照） ---- */
    private lateinit var segBox: LinearLayout
    private lateinit var segVideo: SegItem
    private lateinit var segPhoto: SegItem
    private lateinit var bottomScrim: View

    /* ---- 拍照反馈：整屏白闪 + 顶部玻璃提示 ---- */
    private lateinit var flashView: View
    private lateinit var toastView: TextView

    /* ---- 看照片浮层 ---- */
    private lateinit var photoViewer: FrameLayout
    private lateinit var photoImg: ImageView
    private lateinit var photoCaption: TextView
    private lateinit var photoMeta: TextView
    private lateinit var photoSaveBox: LinearLayout
    private lateinit var photoSaveLabel: TextView
    private var viewerRow: ClipRow? = null
    private var viewerToken = 0

    /* ---- 片段页筛选：0 全部 / 1 视频 / 2 照片 ---- */
    private var clipsFilter = 0
    private val clipsTabViews = ArrayList<TextView>()

    private class SegItem(val box: LinearLayout, val ic: ImageView, val label: TextView)

    private lateinit var sheetLayer: FrameLayout
    private var isPortSheet = false

    private lateinit var logPage: LinearLayout
    private lateinit var logBody: LinearLayout
    private val segTabs = ArrayList<TextView>()
    private var logFilter = 0

    private lateinit var clipsPage: LinearLayout
    private lateinit var clipsBody: LinearLayout
    private lateinit var clipsActionBar: LinearLayout
    private lateinit var clipsScroll: ScrollView
    private lateinit var confirmLayer: FrameLayout
    /** 片段页多选模式 */
    private var clipsMulti = false
    /** 多选模式下已勾选的片段（thumbKey = "task/seg"） */
    private val clipsSelected = LinkedHashSet<String>()
    /** 正在删除（防止重复提交） */
    private var clipsDeleting = false

    private lateinit var portFieldText: TextView
    private var portInput = ""

    private var thumbTag = ""

    init {
        root.setBackgroundColor(Palette.BG)
        previewView.layoutParams = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        )
        previewView.scaleType = PreviewView.ScaleType.FILL_CENTER
        root.addView(previewView)
        buildTopBar()
        buildBottomBar()
        buildSheetLayer()
        buildLogPage()
        buildClipsPage()
        buildPhotoViewer()
        buildConfirmLayer()
        buildOverlayLayer()
        refreshMain()
    }

    // ================================================================ 小工具

    private fun tv(text: String, sp: Float, color: Int, bold: Boolean = false, mono: Boolean = false): TextView =
        TextView(act).apply {
            this.text = text
            setTextSize(TypedValue.COMPLEX_UNIT_SP, sp)
            setTextColor(color)
            includeFontPadding = false
            typeface = when {
                mono -> Typeface.create(Typeface.MONOSPACE, if (bold) Typeface.BOLD else Typeface.NORMAL)
                bold -> Typeface.DEFAULT_BOLD
                else -> Typeface.DEFAULT
            }
        }

    private fun icon(resId: Int, sizeDp: Float, tint: Int): ImageView =
        ImageView(act).apply {
            setImageResource(resId)
            setColorFilter(tint)
            layoutParams = LinearLayout.LayoutParams(dp(act, sizeDp), dp(act, sizeDp))
        }

    private fun tagView(text: String, textColor: Int, bgColor: Int): TextView =
        tv(text, 8.4f, textColor, bold = true).apply {
            background = roundedBg(bgColor, 5f, act)
            setPadding(dp(act, 5f), dp(act, 2f), dp(act, 5f), dp(act, 2f))
        }

    private fun toast(msg: String) {
        try {
            Toast.makeText(act, msg, Toast.LENGTH_SHORT).show()
        } catch (_: Exception) {
        }
    }

    private fun m(views: View?) = views

    private fun mpMatch(bottom: Int = 0): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            bottomMargin = dp(act, bottom.toFloat())
        }

    private fun labelText(label: String, rest: String, restColor: Int): CharSequence {
        val sb = SpannableStringBuilder()
        sb.append(label)
        sb.setSpan(StyleSpan(Typeface.BOLD), 0, label.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        sb.setSpan(ForegroundColorSpan(Palette.TEXT), 0, label.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        sb.append(" ")
        val s = sb.length
        sb.append(rest)
        sb.setSpan(ForegroundColorSpan(restColor), s, sb.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        return sb
    }

    private fun pillRecText(elapsedMs: Long): CharSequence {
        val head = "录制中 "
        val t = fmtElapsed(elapsedMs)
        val sb = SpannableStringBuilder(head)
        sb.append(t)
        sb.setSpan(StyleSpan(Typeface.BOLD), 0, head.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        sb.setSpan(TypefaceSpan("monospace"), head.length, sb.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        sb.setSpan(StyleSpan(Typeface.BOLD), head.length, sb.length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
        return sb
    }

    private val isRecState: Boolean
        get() = host.recordingState().let { it == "STARTING" || it == "RECORDING" || it == "FINALIZING" }

    // ================================================================ 主界面：顶部胶囊 / 底部快门

    private fun pill(): LinearLayout = LinearLayout(act).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        background = roundedBg(Palette.PILL_BG, 14f, act, Palette.PILL_STROKE)
        setPadding(dp(act, 11f), 0, dp(act, 11f), 0)
        isClickable = true
    }

    private fun buildTopBar() {
        leftPill = pill().apply {
            background = roundedBg(Palette.GLASS_DARK, 15f, act, Palette.GLASS_DARK_STROKE)
            setOnClickListener { host.requestPermissionsAgain() }
        }
        leftDot = View(act)
        leftDot.layoutParams = LinearLayout.LayoutParams(dp(act, 7f), dp(act, 7f))
        leftText = tv("实时", 10.5f, Palette.TEXT, bold = true).apply { setPadding(dp(act, 6f), 0, 0, 0) }
        leftPill.addView(leftDot)
        leftPill.addView(leftText)

        // 右上角玻璃小胶囊：片段 · 日志（对齐设计稿 B 的顶部两颗圆图标）
        val icbar = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = roundedBg(Palette.GLASS_DARK_SOFT, 18f, act, Palette.GLASS_DARK_STROKE)
            setPadding(dp(act, 3f), dp(act, 3f), dp(act, 3f), dp(act, 3f))
        }
        icbar.addView(topIconBtn(R.drawable.ic_wifi, "直连热点") { showHotspotSheet() },
            LinearLayout.LayoutParams(dp(act, 30f), dp(act, 30f)))
        icbar.addView(topIconBtn(R.drawable.ic_film, "片段") { showClipsPage() },
            LinearLayout.LayoutParams(dp(act, 30f), dp(act, 30f)))
        icbar.addView(topIconBtn(R.drawable.ic_log, "日志") { showLogPage() },
            LinearLayout.LayoutParams(dp(act, 30f), dp(act, 30f)))

        val bar = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        bar.addView(leftPill, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(act, 30f)))
        bar.addView(View(act), LinearLayout.LayoutParams(0, 1, 1f))
        bar.addView(icbar, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(act, 36f)))

        root.addView(bar, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP
        ).apply {
            leftMargin = dp(act, 14f)
            rightMargin = dp(act, 14f)
            topMargin = dp(act, 8f)
        })
    }

    private fun topIconBtn(resId: Int, desc: String, onClick: () -> Unit): FrameLayout =
        FrameLayout(act).apply {
            background = ovalBg(0x00000000, act)
            contentDescription = desc
            isClickable = true
            setOnClickListener { onClick() }
            addView(icon(resId, 17f, Palette.TEXT),
                FrameLayout.LayoutParams(dp(act, 17f), dp(act, 17f), Gravity.CENTER))
        }

    private fun buildBottomBar() {
        bottomScrim = View(act).apply {
            background = GradientDrawable(
                GradientDrawable.Orientation.TOP_BOTTOM,
                intArrayOf(0x00040910, 0xC7040910.toInt())
            )
        }
        root.addView(bottomScrim, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 290f), Gravity.BOTTOM))

        val bottomBar = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
        }

        // 玻璃分段开关：录像 | 拍照（录制中自动隐藏）
        segBox = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = roundedBg(Palette.GLASS_DS, 22f, act, 0x33FFFFFF)
            setPadding(dp(act, 4f), dp(act, 4f), dp(act, 4f), dp(act, 4f))
        }
        segVideo = segItem(R.drawable.ic_video, "录像")
        segPhoto = segItem(R.drawable.ic_camera, "拍照")
        segVideo.box.setOnClickListener { host.setCaptureMode("video") }
        segPhoto.box.setOnClickListener { host.setCaptureMode("photo") }
        segBox.addView(segVideo.box)
        segBox.addView(segPhoto.box)
        bottomBar.addView(segBox, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            bottomMargin = dp(act, 10f)
        })

        // 玻璃托盘：缩略图 · 快门 · 参数
        val dock = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = roundedBg(Palette.GLASS_BG, 46f, act, Palette.GLASS_STROKE)
            setPadding(dp(act, 20f), 0, dp(act, 20f), 0)
        }

        thumb = RoundThumbView(act)
        thumb.setOnClickListener { showClipsPage() }
        dock.addView(thumb, LinearLayout.LayoutParams(dp(act, 46f), dp(act, 46f)))

        dock.addView(Space(act), LinearLayout.LayoutParams(0, 1, 1f))

        shutter = ShutterButton(act)
        shutter.setOnClickListener { host.onShutterClick() }
        dock.addView(shutter, LinearLayout.LayoutParams(dp(act, 68f), dp(act, 68f)))

        dock.addView(Space(act), LinearLayout.LayoutParams(0, 1, 1f))

        val paramBtn = FrameLayout(act).apply {
            background = ovalBg(Palette.GLASS_SOFT, act, 0x3DFFFFFF)
            isClickable = true
            contentDescription = "参数"
            setOnClickListener { showParamSheet() }
        }
        paramBtn.addView(icon(R.drawable.ic_sliders, 20f, Palette.TEXT),
            FrameLayout.LayoutParams(dp(act, 20f), dp(act, 20f), Gravity.CENTER))
        dock.addView(paramBtn, LinearLayout.LayoutParams(dp(act, 44f), dp(act, 44f)))

        bottomBar.addView(dock, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 92f)))

        root.addView(bottomBar, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM
        ).apply {
            leftMargin = dp(act, 18f)
            rightMargin = dp(act, 18f)
            bottomMargin = dp(act, 18f)
        })
    }

    private fun segItem(resId: Int, label: String): SegItem {
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(act, 16f), 0, dp(act, 16f), 0)
            isClickable = true
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, dp(act, 32f))
        }
        val iv = ImageView(act).apply { setImageResource(resId) }
        iv.layoutParams = LinearLayout.LayoutParams(dp(act, 15f), dp(act, 15f)).apply { rightMargin = dp(act, 5f) }
        iv.setColorFilter(Palette.TEXT)
        val t = tv(label, 11.5f, Palette.TEXT, bold = true)
        box.addView(iv)
        box.addView(t)
        return SegItem(box, iv, t)
    }

    /** 由主程序在状态变化后调用（主线程） */
    fun refreshMain() {
        val rec = isRecState
        val mode = host.captureMode()
        shutter.mode = mode
        shutter.recording = rec
        if (rec) {
            leftDot.background = ovalBg(Palette.RED, act)
            leftText.text = pillRecText(host.recordElapsedMs())
        } else {
            leftDot.background = ovalBg(Palette.GREEN, act)
            leftText.text = "实时"
        }
        // 分段开关：录制中隐去（对齐设计稿 B ②）；选中项白底黑字
        segBox.visibility = if (rec) View.INVISIBLE else View.VISIBLE
        applySegStyle(segVideo, mode == "video")
        applySegStyle(segPhoto, mode == "photo")
        updateThumb()
    }

    private fun applySegStyle(item: SegItem, on: Boolean) {
        if (on) {
            item.box.background = roundedBg(0xF2FFFFFF.toInt(), 16f, act)
            item.label.setTextColor(Palette.INK)
            item.ic.setColorFilter(Palette.INK)
        } else {
            item.box.background = null
            item.label.setTextColor(0xD9FFFFFF.toInt())
            item.ic.setColorFilter(0xD9FFFFFF.toInt())
        }
    }

    /** 录制计时刷新（每 100ms，由主程序驱动） */
    fun updateTimer() {
        if (isRecState) leftText.text = pillRecText(host.recordElapsedMs())
    }

    /** 拍照完成（主线程）：白闪一下 + 顶部玻璃提示，缩略图同步换成新照片 */
    fun onPhotoCaptured(w: Int, h: Int, saved: Boolean) {
        flashOnce()
        val dim = if (w > 0 && h > 0) " · $w × $h" else ""
        showGlassToast((if (saved) "照片已保存" else "照片已拍好，没存进相册") + dim)
        refreshMain()
    }

    private fun flashOnce() {
        flashView.animate().cancel()
        flashView.alpha = 0.5f
        flashView.visibility = View.VISIBLE
        flashView.animate().alpha(0f).setDuration(280L).withEndAction { flashView.visibility = View.GONE }.start()
    }

    private fun showGlassToast(msg: String) {
        toastView.animate().cancel()
        toastView.text = msg
        toastView.alpha = 1f
        toastView.visibility = View.VISIBLE
        toastView.postDelayed({
            if (toastView.visibility == View.VISIBLE) {
                toastView.animate().alpha(0f).setDuration(220L).withEndAction { toastView.visibility = View.GONE }.start()
            }
        }, 1600L)
    }

    private fun updateThumb() {
        val rows = host.mediaRows()
        thumb.count = rows.size
        val latest = rows.firstOrNull { it.ok && (it.filePath != null || it.galleryUri.isNotEmpty()) }?.thumbKey ?: ""
        if (latest != thumbTag) {
            thumbTag = latest
            if (latest.isEmpty()) {
                thumb.bitmap = null
            } else {
                host.loadClipThumb(latest) { bmp ->
                    if (thumbTag == latest) thumb.bitmap = bmp
                }
            }
        }
    }

    // ================================================================ 拍照反馈层 / 看照片浮层

    private fun buildOverlayLayer() {
        flashView = View(act).apply {
            setBackgroundColor(0xFFFFFFFF.toInt())
            visibility = View.GONE
            isClickable = false
        }
        root.addView(flashView, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))

        toastView = tv("", 11.5f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GLASS_DARK, 20f, act, 0x3DFFFFFF)
            setPadding(dp(act, 16f), dp(act, 10f), dp(act, 16f), dp(act, 10f))
            visibility = View.GONE
        }
        root.addView(toastView, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            Gravity.TOP or Gravity.CENTER_HORIZONTAL
        ).apply { topMargin = dp(act, 58f) })
    }

    private fun buildPhotoViewer() {
        photoViewer = FrameLayout(act).apply {
            setBackgroundColor(0xFF03050A.toInt())
            visibility = View.GONE
            isClickable = true
        }

        photoImg = ImageView(act).apply { scaleType = ImageView.ScaleType.FIT_CENTER }
        photoViewer.addView(photoImg, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ).apply {
            topMargin = dp(act, 52f)
            bottomMargin = dp(act, 140f)
            leftMargin = dp(act, 6f)
            rightMargin = dp(act, 6f)
        })

        val top = FrameLayout(act)
        val back = FrameLayout(act).apply {
            background = ovalBg(Palette.GLASS_DARK_SOFT, act, 0x38FFFFFF)
            isClickable = true
            contentDescription = "返回"
            setOnClickListener { closePhotoViewer() }
        }
        back.addView(tv("‹", 18f, Palette.TEXT, bold = true), FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER
        ).apply { bottomMargin = dp(act, 3f) })
        top.addView(back, FrameLayout.LayoutParams(dp(act, 36f), dp(act, 36f), Gravity.START or Gravity.CENTER_VERTICAL).apply {
            leftMargin = dp(act, 14f)
        })
        photoCaption = tv("", 10.5f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GLASS_DARK_SOFT, 16f, act, 0x38FFFFFF)
            setPadding(dp(act, 14f), dp(act, 8f), dp(act, 14f), dp(act, 8f))
        }
        top.addView(photoCaption, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER
        ))
        photoViewer.addView(top, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 48f), Gravity.TOP
        ).apply { topMargin = dp(act, 8f) })

        photoMeta = tv("", 9.4f, 0xC7FFFFFF.toInt()).apply { gravity = Gravity.CENTER }
        photoViewer.addView(photoMeta, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM
        ).apply { bottomMargin = dp(act, 110f) })

        val dock = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = roundedBg(Palette.GLASS_DARK, 36f, act, 0x38FFFFFF)
        }
        val save = viewerAction(R.drawable.ic_photos, "存相册", Palette.TEXT) { onViewerSave() }
        photoSaveBox = save.first
        photoSaveLabel = save.second
        val share = viewerAction(R.drawable.ic_share, "分享", Palette.TEXT) { onViewerShare() }
        val del = viewerAction(R.drawable.ic_trash, "删除", Palette.RED2) { onViewerDelete() }
        dock.addView(photoSaveBox, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f))
        dock.addView(share.first, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f))
        dock.addView(del.first, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 1f))
        photoViewer.addView(dock, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 72f), Gravity.BOTTOM
        ).apply {
            leftMargin = dp(act, 24f)
            rightMargin = dp(act, 24f)
            bottomMargin = dp(act, 24f)
        })

        root.addView(photoViewer, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))
    }

    private fun viewerAction(resId: Int, label: String, tint: Int, onClick: () -> Unit): Pair<LinearLayout, TextView> {
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            isClickable = true
            setOnClickListener { onClick() }
        }
        val iv = ImageView(act).apply {
            setImageResource(resId)
            setColorFilter(tint)
        }
        box.addView(iv, LinearLayout.LayoutParams(dp(act, 20f), dp(act, 20f)))
        val t = tv(label, 8.6f, tint, bold = true).apply { setPadding(0, dp(act, 3f), 0, 0) }
        box.addView(t)
        return Pair(box, t)
    }

    private fun photoDetailLine(r: ClipRow): String {
        val parts = ArrayList<String>()
        if (r.line2.isNotEmpty()) parts.add(r.line2)
        parts.add("JPEG")
        parts.add(if (r.gallerySaved) "已存相册" else "未存相册")
        return parts.joinToString(" · ")
    }

    private fun showPhotoViewer(r: ClipRow) {
        viewerRow = r
        viewerToken++
        val token = viewerToken
        val tms = if (r.finalizedEpochMs > 0) r.finalizedEpochMs else System.currentTimeMillis()
        photoCaption.text = "今天 " + SimpleDateFormat("HH:mm", Locale.US).format(Date(tms)) + " · 照片"
        photoMeta.text = photoDetailLine(r)
        photoSaveLabel.text = if (r.gallerySaved) "已存相册" else "存相册"
        photoSaveBox.alpha = if (r.gallerySaved) 0.45f else 1f
        photoImg.setImageBitmap(null)
        photoViewer.visibility = View.VISIBLE
        val path = r.filePath
        if (path != null) {
            host.loadPhotoFull(path) { bmp ->
                if (viewerToken == token && photoViewer.visibility == View.VISIBLE) {
                    photoImg.setImageBitmap(bmp)
                }
            }
        }
    }

    private fun closePhotoViewer() {
        if (::photoViewer.isInitialized) photoViewer.visibility = View.GONE
        if (::photoImg.isInitialized) photoImg.setImageBitmap(null)
        viewerRow = null
    }

    private fun onViewerSave() {
        val r = viewerRow ?: return
        if (r.gallerySaved) {
            toast("已经存进系统相册了")
            return
        }
        photoSaveLabel.text = "保存中…"
        host.savePhotoToGallery(r) { ok ->
            if (viewerRow?.name == r.name) {
                val nr = host.mediaRows().firstOrNull { it.isPhoto && it.name == r.name }
                if (nr != null) {
                    viewerRow = nr
                    photoMeta.text = photoDetailLine(nr)
                    photoSaveLabel.text = if (nr.gallerySaved) "已存相册" else "存相册"
                    photoSaveBox.alpha = if (nr.gallerySaved) 0.45f else 1f
                } else {
                    photoSaveLabel.text = "存相册"
                    photoSaveBox.alpha = 1f
                }
            }
            toast(if (ok) "已存到系统相册" else "没存进相册，请检查存储权限或剩余空间")
        }
    }

    private fun onViewerShare() {
        val r = viewerRow ?: return
        if (!host.sharePhoto(r)) toast("打不开这张照片")
    }

    private fun onViewerDelete() {
        val r = viewerRow ?: return
        showConfirm(
            "删除照片",
            "确定删除「${r.name}」吗？\n已经存进系统相册的副本也会一起删掉，删除后无法恢复。",
            "删除"
        ) { doDelete(listOf(r)) }
    }

    // ================================================================ 弹出卡片（参数 / 端口 / 选项）

    private fun buildSheetLayer() {
        sheetLayer = FrameLayout(act).apply { visibility = View.GONE }
        root.addView(sheetLayer, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
    }

    private fun dimView(onClick: () -> Unit): View = View(act).apply {
        setBackgroundColor(Palette.DIM)
        isClickable = true
        layoutParams = FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        setOnClickListener { onClick() }
    }

    private fun closeSheets() {
        sheetLayer.removeAllViews()
        sheetLayer.visibility = View.GONE
        isPortSheet = false
        hotspotSheetOpen = false
    }

    private fun sheetCard(): LinearLayout = LinearLayout(act).apply {
        orientation = LinearLayout.VERTICAL
        background = topRoundedBg(Palette.SHEET, 20f, act)
        setPadding(0, 0, 0, dp(act, 24f))
        isClickable = true
    }

    private fun sheetGrabber(card: LinearLayout, topDp: Float = 8f, bottomDp: Float = 6f) {
        val g = View(act).apply { background = roundedBg(Palette.GRAY3, 2.5f, act) }
        card.addView(g, LinearLayout.LayoutParams(dp(act, 36f), dp(act, 5f)).apply {
            gravity = Gravity.CENTER_HORIZONTAL
            topMargin = dp(act, topDp)
            bottomMargin = dp(act, bottomDp)
        })
    }

    private fun sheetTitle(card: LinearLayout, title: String, withDone: Boolean) {
        val box = FrameLayout(act)
        val t = tv(title, 15f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            setPadding(0, dp(act, 4f), 0, dp(act, 9f))
        }
        box.addView(t, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER))
        if (withDone) {
            val done = tv("完成", 13f, Palette.BLUE, bold = true).apply {
                setPadding(dp(act, 14f), dp(act, 4f), dp(act, 16f), dp(act, 9f))
                isClickable = true
                setOnClickListener { closeSheets() }
            }
            box.addView(done, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.END or Gravity.CENTER_VERTICAL))
        }
        card.addView(box, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
    }

    private fun sheetSection(card: LinearLayout, text: String) {
        val t = tv(text, 10f, Palette.GRAY).apply {
            setPadding(dp(act, 28f), 0, dp(act, 28f), dp(act, 6f))
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = dp(act, 2f)
            }
        }
        card.addView(t)
    }

    private fun addGroup(card: LinearLayout, rows: List<View>) {
        val g = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBg(Palette.GROUP, 12f, act)
        }
        rows.forEachIndexed { i, r ->
            if (i > 0) {
                val div = View(act).apply { setBackgroundColor(Palette.HAIR) }
                g.addView(div, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1).apply {
                    leftMargin = dp(act, 13f)
                })
            }
            g.addView(r, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }
        card.addView(g, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 14f)
            rightMargin = dp(act, 14f)
            bottomMargin = dp(act, 15f)
        })
    }

    private fun rowView(
        title: String,
        sub: String? = null,
        value: String? = null,
        chevron: Boolean = false,
        trailing: View? = null,
        leading: View? = null,
        onClick: (() -> Unit)? = null
    ): LinearLayout {
        val row = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(act, 45f)
            setPadding(dp(act, 13f), dp(act, 6f), dp(act, 13f), dp(act, 6f))
            if (onClick != null) {
                isClickable = true
                setOnClickListener { onClick() }
            }
        }
        if (leading != null) row.addView(leading)
        val left = LinearLayout(act).apply { orientation = LinearLayout.VERTICAL }
        left.addView(tv(title, 13f, Palette.TEXT))
        if (sub != null) {
            left.addView(tv(sub, 9f, Palette.GRAY).apply { setPadding(0, dp(act, 2f), 0, 0) })
        }
        row.addView(left, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        if (trailing != null) {
            row.addView(trailing)
        } else if (value != null) {
            val vbox = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            vbox.addView(tv(value, 12.5f, Palette.GRAY2))
            if (chevron) {
                vbox.addView(icon(R.drawable.ic_chev, 15f, Palette.GRAY3), LinearLayout.LayoutParams(dp(act, 15f), dp(act, 15f)).apply {
                    leftMargin = dp(act, 5f)
                })
            }
            row.addView(vbox)
        }
        return row
    }

    // ------------------------------------------------ 参数卡片

    private fun showParamSheet() {
        isPortSheet = false
        hotspotSheetOpen = false
        sheetLayer.removeAllViews()
        sheetLayer.visibility = View.VISIBLE
        sheetLayer.addView(dimView { closeSheets() })
        val card = buildParamCard()
        sheetLayer.addView(card, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
    }

    private fun buildParamCard(): LinearLayout {
        val card = sheetCard()
        sheetGrabber(card)
        sheetTitle(card, "参数", withDone = true)

        sheetSection(card, "连接")
        val statusTrail = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        statusTrail.addView(View(act).apply { background = ovalBg(Palette.GREEN, act) }, LinearLayout.LayoutParams(dp(act, 7f), dp(act, 7f)).apply {
            rightMargin = dp(act, 5f)
        })
        statusTrail.addView(tv("运行中", 12.5f, Palette.GRAY2))

        addGroup(card, listOf(
            rowView("直连热点", sub = "没有路由器时，让控制端直接连这台手机", value = hotspotValue(), chevron = true) { showHotspotSheet() },
            rowView("端口", sub = "默认 8765，点开可改", value = host.hostPort().toString(), chevron = true) { showPortSheet() },
            rowView("本机地址", value = host.hostIp()),
            rowView("服务状态", trailing = statusTrail),
            rowView("管理员密码", sub = "出厂默认 123456 · 4–8 位数字，点开可改", value = host.adminPinText(), chevron = true) { showPinSheet() }
        ))

        sheetSection(card, "多机控制")
        val clientText = host.connectedClientText()
        val clientRow: View = if (clientText.isEmpty()) {
            rowView("已连接设备", sub = "同一时间只允许一台设备控制；新设备验证通过后旧设备自动下线", value = "无")
        } else {
            val row = LinearLayout(act).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                minimumHeight = dp(act, 45f)
                setPadding(dp(act, 13f), dp(act, 6f), dp(act, 13f), dp(act, 6f))
            }
            val left = LinearLayout(act).apply { orientation = LinearLayout.VERTICAL }
            left.addView(tv("已连接设备", 13f, Palette.TEXT))
            left.addView(tv(clientText, 10.5f, Palette.GREEN, bold = true).apply { setPadding(0, dp(act, 3f), 0, 0) })
            row.addView(left, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply { rightMargin = dp(act, 8f) })
            val kick = tv("断开", 11.5f, Palette.RED, bold = true).apply {
                background = roundedBg(Palette.GROUP, 8f, act)
                setPadding(dp(act, 11f), dp(act, 6f), dp(act, 11f), dp(act, 6f))
                isClickable = true
                setOnClickListener {
                    val name = host.kickActiveClient()
                    closeSheets()
                    refreshMain()
                    toast(if (name.isEmpty()) "当前没有连接设备" else "已断开「$name」的连接")
                }
            }
            row.addView(kick)
            row
        }
        addGroup(card, listOf(clientRow))

        sheetSection(card, "录制与存储")
        val sw = ToggleSwitch(act).apply {
            checked = host.autoGallery()
            isClickable = true
            setOnClickListener {
                val nv = !checked
                checked = nv
                host.onAutoGalleryChanged(nv)
            }
        }
        addGroup(card, listOf(
            rowView("预览清晰度", value = host.previewLevelLabel(), chevron = true) { showLevelSheet() },
            rowView("存到系统相册", trailing = sw),
            rowView("工作副本保留", value = "${host.ttlHours()} 小时", chevron = true) { showTtlSheet() }
        ))

        val foot = tv("改端口会立刻重启本机服务，电脑端与控制端要填同一个端口；录制中不能改端口和清晰度。控制端 / 电脑端连接时要输入管理员密码验证；同一时间只允许一台设备控制，新设备验证通过后旧设备自动下线。", 9.6f, Palette.GRAY).apply {
            setLineSpacing(0f, 1.15f)
        }
        card.addView(foot, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 28f)
            rightMargin = dp(act, 28f)
            bottomMargin = dp(act, 12f)
        })

        val danger = tv("恢复默认参数", 13.5f, Palette.RED, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GROUP, 12f, act)
            setPadding(0, dp(act, 11f), 0, dp(act, 11f))
            isClickable = true
            setOnClickListener {
                host.resetDefaults()
                closeSheets()
                refreshMain()
                toast("已恢复默认参数")
            }
        }
        card.addView(danger, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 14f)
            rightMargin = dp(act, 14f)
        })
        return card
    }

    // ------------------------------------------------ 单选项卡片（清晰度 / 工作副本保留）

    private fun showChoiceSheet(title: String, labels: List<String>, selected: Int, onPick: (Int) -> Unit) {
        isPortSheet = false
        hotspotSheetOpen = false
        sheetLayer.removeAllViews()
        sheetLayer.visibility = View.VISIBLE
        sheetLayer.addView(dimView { closeSheets() })
        val card = sheetCard()
        sheetGrabber(card)
        sheetTitle(card, title, withDone = false)
        val rows = ArrayList<View>()
        labels.forEachIndexed { i, label ->
            val check: View? = if (i == selected) icon(R.drawable.ic_check, 15f, Palette.BLUE) else null
            rows.add(rowView(label, trailing = check?.let { v ->
                LinearLayout(act).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    addView(v, LinearLayout.LayoutParams(dp(act, 15f), dp(act, 15f)))
                }
            }) {
                onPick(i)
                closeSheets()
                refreshMain()
            })
        }
        addGroup(card, rows)
        sheetLayer.addView(card, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
    }

    private fun showLevelSheet() {
        showChoiceSheet("预览清晰度", host.previewLevelLabels(), host.previewLevelIndex()) { i ->
            host.onPreviewLevelSelected(i)
            if (isRecState) toast("正在录制，不能改清晰度")
            else toast("预览清晰度：${host.previewLevelLabel()}")
        }
    }

    private fun showTtlSheet() {
        val opts = host.ttlOptions()
        val labels = opts.map { "$it 小时" }
        val cur = opts.indexOf(host.ttlHours()).let { if (it < 0) opts.indexOf(24) else it }
        showChoiceSheet("工作副本保留", labels, cur) { i -> host.onTtlSelected(opts[i]) }
    }

    // ------------------------------------------------ 改端口卡片（数字键盘）

    private fun showPortSheet() {
        isPortSheet = true
        hotspotSheetOpen = false
        portInput = host.hostPort().toString()
        sheetLayer.removeAllViews()
        sheetLayer.visibility = View.VISIBLE
        sheetLayer.addView(dimView { showParamSheet() })

        val card = sheetCard()
        sheetGrabber(card, topDp = 8f, bottomDp = 6f)
        sheetTitle(card, "端口", withDone = false)
        card.addView(tv("默认 8765 · 可填 1024–65535", 9.6f, Palette.GRAY).apply { gravity = Gravity.CENTER }, mpMatch())

        // 输入框
        val fieldBox = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GROUP, 12f, act)
        }
        portFieldText = tv(portInput, 27f, Palette.TEXT, bold = true, mono = true)
        portFieldText.letterSpacing = 0.04f
        fieldBox.addView(portFieldText)
        val caret = View(act).apply { background = roundedBg(Palette.BLUE, 1f, act) }
        fieldBox.addView(caret, LinearLayout.LayoutParams(dp(act, 2f), dp(act, 28f)).apply { leftMargin = dp(act, 2f) })
        card.addView(fieldBox, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 54f)).apply {
            leftMargin = dp(act, 18f)
            rightMargin = dp(act, 18f)
            topMargin = dp(act, 13f)
            bottomMargin = dp(act, 8f)
        })

        card.addView(tv("保存后本机服务立即重启（约 1 秒），正在录制时不能修改；电脑端与控制端要填同一个端口。", 9.4f, Palette.GRAY).apply {
            gravity = Gravity.CENTER
            setLineSpacing(0f, 1.15f)
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 24f)
            rightMargin = dp(act, 24f)
            bottomMargin = dp(act, 12f)
        })

        // 取消 / 保存并重启
        val btnRow = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
        val cancel = tv("取消", 14f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GROUP, 12f, act)
            isClickable = true
            setOnClickListener { showParamSheet() }
        }
        val ok = tv("保存并重启", 14f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.BLUE, 12f, act)
            isClickable = true
            setOnClickListener { savePortFromInput() }
        }
        btnRow.addView(cancel, LinearLayout.LayoutParams(0, dp(act, 44f), 1f).apply { rightMargin = dp(act, 5f) })
        btnRow.addView(ok, LinearLayout.LayoutParams(0, dp(act, 44f), 1f).apply { leftMargin = dp(act, 5f) })
        card.addView(btnRow, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 18f)
            rightMargin = dp(act, 18f)
            bottomMargin = dp(act, 12f)
        })

        // 数字键盘
        val kb = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBg(Palette.GROUP, 0f, act)
            setPadding(dp(act, 6f), dp(act, 8f), dp(act, 6f), dp(act, 14f))
        }
        val keyRows = listOf(listOf("1", "2", "3"), listOf("4", "5", "6"), listOf("7", "8", "9"), listOf("", "0", "⌫"))
        keyRows.forEachIndexed { ri, keys ->
            val r = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
            keys.forEachIndexed { ci, k ->
                val isFn = k == "" || k == "⌫"
                val key = tv(k, if (k == "⌫") 20f else 22f, Palette.TEXT).apply {
                    gravity = Gravity.CENTER
                    if (!isFn) {
                        background = roundedBg(Palette.KEY, 8f, act)
                        isClickable = true
                        setOnClickListener { onPortKey(k) }
                    } else if (k == "⌫") {
                        isClickable = true
                        setOnClickListener { onPortKey(k) }
                    }
                }
                r.addView(key, LinearLayout.LayoutParams(0, dp(act, 46f), 1f).apply {
                    if (ci > 0) leftMargin = dp(act, 6f)
                })
            }
            kb.addView(r, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = if (ri == 0) 0 else dp(act, 6f)
            })
        }
        card.addView(kb, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))

        sheetLayer.addView(card, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
    }

    private fun onPortKey(k: String) {
        when (k) {
            "⌫" -> if (portInput.isNotEmpty()) portInput = portInput.dropLast(1)
            else -> if (portInput.length < 5) portInput += k
        }
        if (portInput.startsWith("0") && portInput.length > 1) portInput = portInput.trimStart('0')
        portFieldText.text = portInput
    }

    private fun savePortFromInput() {
        if (isRecState) {
            toast("正在录制，不能改端口")
            return
        }
        val p = portInput.toIntOrNull()
        if (p == null || p !in 1024..65535) {
            toast("端口要填 1024–65535 之间的数字")
            return
        }
        if (p == host.hostPort()) {
            closeSheets()
            return
        }
        host.savePort(p) { ok, msg ->
            if (ok) {
                closeSheets()
                refreshMain()
                toast("已保存，端口改为 $p，服务已重启")
            } else {
                toast(msg.ifEmpty { "端口 $p 启动失败（可能被占用）" })
            }
        }
    }

    // ------------------------------------------------ 直连热点卡片（二维码 / 热点名 / 密码）

    private var hotspotSheetOpen = false

    private fun hotspotValue(): String = when (host.hotspotState()) {
        "ON" -> "已开启"
        "STARTING" -> "正在开启…"
        "FAILED" -> "开启失败"
        else -> "未开启"
    }

    fun onHotspotChanged() {
        if (hotspotSheetOpen && sheetLayer.visibility == View.VISIBLE) showHotspotSheet()
        refreshMain()
    }

    private fun showHotspotSheet() {
        isPortSheet = false
        hotspotSheetOpen = true
        sheetLayer.removeAllViews()
        sheetLayer.visibility = View.VISIBLE
        sheetLayer.addView(dimView { closeSheets() })

        val card = sheetCard()
        sheetGrabber(card)
        val st = host.hotspotState()
        sheetTitle(card, if (st == "ON" || st == "STARTING") "直连热点" else "连接这台手机", withDone = true)

        if (st == "ON") {
            sheetSection(card, "让控制端直接连这台手机（不用路由器、不用 SIM 卡）")
            val qr = host.hotspotQr()
            if (qr != null) {
                val box = LinearLayout(act).apply {
                    orientation = LinearLayout.VERTICAL
                    gravity = Gravity.CENTER_HORIZONTAL
                    background = roundedBg(0xFFFFFFFF.toInt(), 14f, act)
                    setPadding(dp(act, 7f), dp(act, 7f), dp(act, 7f), dp(act, 7f))
                }
                val iv = ImageView(act).apply {
                    setImageBitmap(qr)
                    scaleType = ImageView.ScaleType.FIT_CENTER
                }
                box.addView(iv, LinearLayout.LayoutParams(dp(act, 166f), dp(act, 166f)))
                card.addView(box, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    gravity = Gravity.CENTER_HORIZONTAL
                    bottomMargin = dp(act, 8f)
                })
                val hint = tv("控制端打开「连接 → 扫码直连」，对着这张码扫一下，热点和地址会自动填好", 10.2f, Palette.GRAY).apply {
                    gravity = Gravity.CENTER
                    setLineSpacing(0f, 1.12f)
                }
                card.addView(hint, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    leftMargin = dp(act, 32f)
                    rightMargin = dp(act, 32f)
                    bottomMargin = dp(act, 12f)
                })
            }
            addGroup(card, listOf(
                rowView("热点名称", value = host.hotspotSsid()),
                rowView("热点密码", value = host.hotspotPwd().ifEmpty { "（无密码）" })
            ))
        } else if (st == "STARTING") {
            sheetSection(card, "让控制端直接连这台手机（不用路由器、不用 SIM 卡）")
            addGroup(card, listOf(rowView("热点状态", value = "正在开启…")))
        } else {
            // 没开热点：默认显示本机在 Wi-Fi 下的地址，控制端填这个 IP 就能连；没有路由器时再往下一键开热点
            val ip = host.hostIp()
            val port = host.hostPort()
            val hasIp = ip.isNotEmpty() && ip != "0.0.0.0" && ip != "127.0.0.1"
            sheetSection(card, "同一 Wi-Fi 下按本机地址直连；没有路由器时再往下开热点")
            if (hasIp) {
                val box = LinearLayout(act).apply {
                    orientation = LinearLayout.VERTICAL
                    gravity = Gravity.CENTER_HORIZONTAL
                    background = roundedBg(Palette.GROUP, 14f, act)
                    setPadding(dp(act, 16f), dp(act, 15f), dp(act, 16f), dp(act, 14f))
                }
                box.addView(tv("本机地址（这台手机连 Wi-Fi 拿到的 IP）", 10.2f, Palette.GRAY))
                box.addView(tv(ip, 24f, Palette.TEXT, bold = true, mono = true).apply {
                    setPadding(0, dp(act, 7f), 0, dp(act, 5f))
                })
                box.addView(tv("端口 $port · 管理员密码出厂默认 123456", 11.5f, Palette.GRAY2))
                card.addView(box, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    leftMargin = dp(act, 14f)
                    rightMargin = dp(act, 14f)
                    bottomMargin = dp(act, 10f)
                })
                val hint = tv("控制端和这台手机连在同一个 Wi-Fi（同一个路由器）时：打开控制端底部「连接」，地址填上面这个 IP、端口填 $port，再输管理员密码，点连接即可，不需要开热点。", 10.2f, Palette.GRAY).apply {
                    setLineSpacing(0f, 1.15f)
                }
                card.addView(hint, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    leftMargin = dp(act, 20f)
                    rightMargin = dp(act, 20f)
                    bottomMargin = dp(act, 12f)
                })
            } else {
                val warn = tv("这台手机现在没有连 Wi-Fi，也不在局域网里：可以先到系统设置连上路由器的 Wi-Fi（回来这里会显示本机 IP），或者直接点下面的「开启热点」，让控制端连过来。", 11.2f, Palette.GRAY2).apply {
                    setLineSpacing(0f, 1.15f)
                    background = roundedBg(Palette.GROUP, 12f, act)
                    setPadding(dp(act, 13f), dp(act, 12f), dp(act, 13f), dp(act, 12f))
                }
                card.addView(warn, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    leftMargin = dp(act, 14f)
                    rightMargin = dp(act, 14f)
                    bottomMargin = dp(act, 12f)
                })
            }
            if (st == "FAILED") {
                val err = host.hotspotErr().ifEmpty { "系统暂时不允许开启热点" }
                val errBox = tv(err, 12.5f, Palette.RED).apply {
                    setLineSpacing(0f, 1.15f)
                    background = roundedBg(0x1FFF453A, 12f, act)
                    setPadding(dp(act, 13f), dp(act, 11f), dp(act, 13f), dp(act, 11f))
                }
                card.addView(errBox, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    leftMargin = dp(act, 14f)
                    rightMargin = dp(act, 14f)
                    bottomMargin = dp(act, 12f)
                })
            }
            sheetSection(card, "没有路由器 / 没有 Wi-Fi？开启热点让控制端直接连过来")
        }

        val btnText = when (st) {
            "ON" -> "关闭热点"
            "STARTING" -> "正在开启热点…"
            else -> "开启热点"
        }
        val btnColor = when (st) {
            "ON" -> Palette.GROUP
            "STARTING" -> Palette.GROUP
            else -> Palette.BLUE
        }
        val btn = tv(btnText, 14f, if (st == "STARTING") Palette.GRAY else Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(btnColor, 12f, act)
            setPadding(0, dp(act, 12f), 0, dp(act, 12f))
            if (st != "STARTING") {
                isClickable = true
                setOnClickListener {
                    if (st == "ON") host.stopHotspot() else host.startHotspot()
                }
            }
        }
        card.addView(btn, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 14f)
            rightMargin = dp(act, 14f)
        })

        val footText = if (st == "ON") {
            "热点名称和密码由系统随机生成，普通应用改不了，所以每次以这里显示的为准；扫二维码会自动填好，不用手输。这个热点只给控制端连这台手机用，不能上网；拍摄端退到后台或锁屏后热点会关闭，保持本应用在前台即可。"
        } else {
            "同一 Wi-Fi 下直接按上面的本机 IP 连，不用开热点；热点名称和密码由系统随机生成，每次以开启后显示的为准，扫二维码会自动填好。热点只给控制端连这台手机用，不能上网；拍摄端退到后台或锁屏后热点会关闭，保持本应用在前台即可。"
        }
        val foot = tv(footText, 9.6f, Palette.GRAY).apply {
            setLineSpacing(0f, 1.15f)
        }
        card.addView(foot, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 26f)
            rightMargin = dp(act, 26f)
            topMargin = dp(act, 11f)
        })

        sheetLayer.addView(card, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
    }

    // ------------------------------------------------ 管理员密码卡片（数字键盘）

    private lateinit var pinFieldText: TextView
    private var pinInput = ""

    private fun showPinSheet() {
        isPortSheet = false
        hotspotSheetOpen = false
        pinInput = ""
        sheetLayer.removeAllViews()
        sheetLayer.visibility = View.VISIBLE
        sheetLayer.addView(dimView { showParamSheet() })

        val card = sheetCard()
        sheetGrabber(card, topDp = 8f, bottomDp = 6f)
        sheetTitle(card, "管理员密码", withDone = false)
        card.addView(tv("出厂默认 123456 · 4–8 位数字", 9.6f, Palette.GRAY).apply { gravity = Gravity.CENTER }, mpMatch())

        val fieldBox = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GROUP, 12f, act)
        }
        pinFieldText = tv(" ", 27f, Palette.TEXT, bold = true, mono = true)
        pinFieldText.letterSpacing = 0.14f
        fieldBox.addView(pinFieldText)
        val caret = View(act).apply { background = roundedBg(Palette.BLUE, 1f, act) }
        fieldBox.addView(caret, LinearLayout.LayoutParams(dp(act, 2f), dp(act, 28f)).apply { leftMargin = dp(act, 2f) })
        card.addView(fieldBox, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 54f)).apply {
            leftMargin = dp(act, 18f)
            rightMargin = dp(act, 18f)
            topMargin = dp(act, 13f)
            bottomMargin = dp(act, 8f)
        })

        card.addView(tv("控制端 / 电脑端连接时要输入这个密码验证（授权确认在控制端 / 电脑端本机完成，这台拍摄端不需要任何操作）。保存后当前已连接的设备会立刻下线，需要用新密码重新验证。", 9.4f, Palette.GRAY).apply {
            gravity = Gravity.CENTER
            setLineSpacing(0f, 1.15f)
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 24f)
            rightMargin = dp(act, 24f)
            bottomMargin = dp(act, 12f)
        })

        val btnRow = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
        val cancel = tv("取消", 14f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GROUP, 12f, act)
            isClickable = true
            setOnClickListener { showParamSheet() }
        }
        val ok = tv("保存密码", 14f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.BLUE, 12f, act)
            isClickable = true
            setOnClickListener { savePinFromInput() }
        }
        btnRow.addView(cancel, LinearLayout.LayoutParams(0, dp(act, 44f), 1f).apply { rightMargin = dp(act, 5f) })
        btnRow.addView(ok, LinearLayout.LayoutParams(0, dp(act, 44f), 1f).apply { leftMargin = dp(act, 5f) })
        card.addView(btnRow, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 18f)
            rightMargin = dp(act, 18f)
            bottomMargin = dp(act, 12f)
        })

        val kb = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBg(Palette.GROUP, 0f, act)
            setPadding(dp(act, 6f), dp(act, 8f), dp(act, 6f), dp(act, 14f))
        }
        val keyRows = listOf(listOf("1", "2", "3"), listOf("4", "5", "6"), listOf("7", "8", "9"), listOf("", "0", "⌫"))
        keyRows.forEachIndexed { ri, keys ->
            val r = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
            keys.forEachIndexed { ci, k ->
                val isFn = k == "" || k == "⌫"
                val key = tv(k, if (k == "⌫") 20f else 22f, Palette.TEXT).apply {
                    gravity = Gravity.CENTER
                    if (!isFn) {
                        background = roundedBg(Palette.KEY, 8f, act)
                        isClickable = true
                        setOnClickListener { onPinKey(k) }
                    } else if (k == "⌫") {
                        isClickable = true
                        setOnClickListener { onPinKey(k) }
                    }
                }
                r.addView(key, LinearLayout.LayoutParams(0, dp(act, 46f), 1f).apply {
                    if (ci > 0) leftMargin = dp(act, 6f)
                })
            }
            kb.addView(r, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = if (ri == 0) 0 else dp(act, 6f)
            })
        }
        card.addView(kb, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))

        sheetLayer.addView(card, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
    }

    private fun onPinKey(k: String) {
        when (k) {
            "⌫" -> if (pinInput.isNotEmpty()) pinInput = pinInput.dropLast(1)
            else -> if (pinInput.length < 8) pinInput += k
        }
        pinFieldText.text = if (pinInput.isEmpty()) " " else pinInput
    }

    private fun savePinFromInput() {
        if (pinInput.length !in 4..8) {
            toast("密码要填 4–8 位数字")
            return
        }
        if (pinInput == host.adminPinText()) {
            closeSheets()
            toast("密码没有变化")
            return
        }
        host.changeAdminPin(pinInput) { ok, msg ->
            if (ok) {
                closeSheets()
                refreshMain()
                toast(msg)
            } else {
                toast(msg.ifEmpty { "密码要填 4–8 位数字" })
            }
        }
    }

    // ================================================================ 日志页

    private fun navBar(title: String, right: String?, onBack: () -> Unit, onRight: (() -> Unit)?): FrameLayout {
        val box = FrameLayout(act)
        val back = tv("‹ 返回", 13f, Palette.BLUE, bold = true).apply {
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(act, 10f), 0, dp(act, 10f), 0)
            isClickable = true
            setOnClickListener { onBack() }
        }
        box.addView(back, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.MATCH_PARENT, Gravity.START or Gravity.CENTER_VERTICAL))
        box.addView(tv(title, 15f, Palette.TEXT, bold = true).apply { gravity = Gravity.CENTER }, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.MATCH_PARENT, Gravity.CENTER
        ))
        if (right != null && onRight != null) {
            val r = tv(right, 12.5f, Palette.BLUE, bold = true).apply {
                gravity = Gravity.CENTER_VERTICAL
                setPadding(dp(act, 10f), 0, dp(act, 12f), 0)
                isClickable = true
                setOnClickListener { onRight() }
            }
            box.addView(r, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.MATCH_PARENT, Gravity.END or Gravity.CENTER_VERTICAL))
        }
        box.layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(act, 40f))
        return box
    }

    private fun buildLogPage() {
        logPage = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Palette.BG)
            visibility = View.GONE
            isClickable = true
        }
        logPage.addView(navBar("日志", "导出", { logPage.visibility = View.GONE }, { exportLogs() }))

        val seg = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            background = roundedBg(Palette.SHEET, 9f, act)
            setPadding(dp(act, 2f), dp(act, 2f), dp(act, 2f), dp(act, 2f))
            isClickable = true
        }
        listOf("全部", "失败", "对照").forEachIndexed { i, t ->
            val cell = tv(t, 10.5f, 0xFFEBEBF5.toInt()).apply {
                gravity = Gravity.CENTER
                setPadding(0, dp(act, 5.5f), 0, dp(act, 5.5f))
                isClickable = true
                setOnClickListener { setLogFilter(i) }
            }
            seg.addView(cell, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                if (i > 0) leftMargin = dp(act, 2f)
            })
            segTabs.add(cell)
        }
        logPage.addView(seg, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 14f)
            rightMargin = dp(act, 14f)
            topMargin = dp(act, 2f)
            bottomMargin = dp(act, 10f)
        })

        val scroll = ScrollView(act).apply { isFillViewport = true }
        logBody = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(act, 12f), 0, dp(act, 12f), dp(act, 34f))
        }
        scroll.addView(logBody, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        logPage.addView(scroll, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        root.addView(logPage, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        applySegStyles()
    }

    private fun applySegStyles() {
        segTabs.forEachIndexed { i, cell ->
            if (i == logFilter) {
                cell.background = roundedBg(0xFF636366.toInt(), 7f, act)
                cell.setTextColor(Palette.TEXT)
                cell.setTypeface(Typeface.DEFAULT_BOLD)
            } else {
                cell.background = null
                cell.setTextColor(0xFFEBEBF5.toInt())
                cell.setTypeface(Typeface.DEFAULT)
            }
        }
    }

    private fun setLogFilter(i: Int) {
        logFilter = i
        applySegStyles()
        if (logPage.visibility == View.VISIBLE) renderLog()
    }

    private fun showLogPage() {
        logPage.visibility = View.VISIBLE
        renderLog()
    }

    private fun exportLogs() {
        val text = host.exportLogText()
        try {
            val i = Intent(Intent.ACTION_SEND).apply {
                type = "text/plain"
                putExtra(Intent.EXTRA_SUBJECT, "拍摄端日志")
                putExtra(Intent.EXTRA_TEXT, text)
            }
            act.startActivity(Intent.createChooser(i, "导出日志"))
        } catch (e: Exception) {
            toast("导出失败：${e.message}")
        }
    }

    private fun card(): LinearLayout = LinearLayout(act).apply {
        orientation = LinearLayout.VERTICAL
        background = roundedBg(Palette.SHEET, 12f, act)
        setPadding(dp(act, 11f), dp(act, 10f), dp(act, 11f), dp(act, 10f))
    }

    private fun cardHeader(card: LinearLayout, tagText: String, tagColor: Int, tagBg: Int, title: String, right: String?) {
        val h = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        h.addView(tagView(tagText, tagColor, tagBg))
        h.addView(tv(title, 10.5f, Palette.TEXT, bold = true).apply { setPadding(dp(act, 5f), 0, 0, 0) })
        if (right != null) {
            h.addView(View(act), LinearLayout.LayoutParams(0, 1, 1f))
            h.addView(tv(right, 9.2f, Palette.GRAY, mono = false))
        }
        card.addView(h, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            bottomMargin = dp(act, 5f)
        })
    }

    private fun addCardToBody(c: LinearLayout) {
        logBody.addView(c, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            bottomMargin = dp(act, 9f)
        })
    }

    private fun renderLog() {
        logBody.removeAllViews()
        when (logFilter) {
            0 -> {
                addProofCard()
                addTableCard()
                addFailCard()
                addEventCard()
            }
            1 -> addFailCard()
            2 -> addTableCard()
        }
    }

    private fun addProofCard() {
        val p = host.proofCard()
        val c = card()
        if (p == null) {
            cardHeader(c, "证明", Palette.GRAY2, 0x338E8E93, "停止后文件完成证明", null)
            c.addView(tv("还没有录制记录。录制并停止后，这里会列出文件是否写完、能否播放的逐项证明。", 9.4f, Palette.GRAY).apply { setLineSpacing(0f, 1.2f) })
            addCardToBody(c)
            return
        }
        if (p.playable) cardHeader(c, "✓ 可播放", Palette.GREEN, 0x2930D158, "停止后文件完成证明", "${p.timeText} · ${p.seg}")
        else cardHeader(c, "✕ 不可播放", Palette.RED, 0x29FF453A, "停止后文件完成证明", "${p.timeText} · ${p.seg}")

        for (r in p.rows) {
            val row = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(icon(if (r.ok) R.drawable.ic_check else R.drawable.ic_x, 11f, if (r.ok) Palette.GREEN else Palette.RED),
                LinearLayout.LayoutParams(dp(act, 11f), dp(act, 11f)).apply {
                    topMargin = dp(act, 2.5f)
                    rightMargin = dp(act, 6f)
                })
            val t = tv("", 9.4f, Palette.TEXT2).apply { setLineSpacing(0f, 1.1f) }
            t.text = labelText(r.label, r.text, Palette.TEXT2)
            row.addView(t, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            c.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = dp(act, 3f)
            })
        }
        if (p.stopToDoneMs > 0) {
            c.addView(tv("停止指令到收尾完成：${p.stopToDoneMs} ms", 8.8f, Palette.GRAY).apply {
                setPadding(0, dp(act, 5f), 0, 0)
            })
        }
        if (p.galleryRetryable) {
            val retry = tv("重试存相册", 10f, Palette.BLUE, bold = true).apply {
                setPadding(0, dp(act, 5f), 0, 0)
                isClickable = true
                setOnClickListener {
                    host.retryGallery(p.task, p.seg)
                    toast("已重新发起存相册，稍后自动刷新")
                    act.window.decorView.postDelayed({
                        if (logPage.visibility == View.VISIBLE) renderLog()
                    }, 1600)
                }
            }
            c.addView(retry)
        }
        addCardToBody(c)
    }

    private val tblWeights = floatArrayOf(0.14f, 0.33f, 0.15f, 0.38f)

    private fun addTblRow(parent: LinearLayout, cells: Array<String>, colors: IntArray?, header: Boolean) {
        val row = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        cells.forEachIndexed { i, s ->
            val t = tv(s, if (header) 8f else 8.8f, colors?.getOrNull(i) ?: if (header) Palette.GRAY else Palette.TEXT2, mono = true)
            t.isSingleLine = true
            row.addView(t, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, tblWeights[i]))
        }
        parent.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            topMargin = if (header) 0 else dp(act, 3.4f)
            bottomMargin = if (header) 0 else 0
        })
    }

    private fun addTableCard() {
        val rows = host.tableRows()
        val c = card()
        cardHeader(c, "对照", Palette.BLUE, 0x290A84FF, "片段 ↔ 任务编号对照表", "共 ${rows.size} 段")
        if (rows.isEmpty()) {
            c.addView(tv("还没有录制记录", 9.4f, Palette.GRAY))
            addCardToBody(c)
            return
        }
        addTblRow(c, arrayOf("片段", "任务编号", "时长", "状态"), null, header = true)
        val div = View(act).apply { setBackgroundColor(0x1AFFFFFF) }
        c.addView(div, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1).apply {
            topMargin = dp(act, 4f)
            bottomMargin = dp(act, 2f)
        })
        for (r in rows) {
            addTblRow(c, arrayOf(r.seg, r.task, r.durationText, r.stateText),
                intArrayOf(Palette.TEXT2, Palette.TEXT2, Palette.TEXT2, if (r.ok) Palette.GREEN else Palette.RED), header = false)
        }
        addCardToBody(c)
    }

    private fun addFailCard() {
        val fails = host.failEntries()
        val c = card()
        cardHeader(c, "失败 ${fails.size} 条", Palette.RED, 0x29FF453A, "失败记录", "全部可查")
        if (fails.isEmpty()) {
            c.addView(tv("暂无失败记录", 9.4f, Palette.GRAY))
            addCardToBody(c)
            return
        }
        for (e in fails.take(30)) {
            val row = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(tv(e.timeText, 8.6f, Palette.GRAY, mono = true), LinearLayout.LayoutParams(dp(act, 46f), ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = dp(act, 1f)
            })
            val msg = tv(e.text, 9.3f, Palette.RED2).apply { setLineSpacing(0f, 1.1f) }
            row.addView(msg, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            c.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = dp(act, 2.6f)
            })
        }
        addCardToBody(c)
    }

    private fun addEventCard() {
        val events = host.eventEntries()
        val c = card()
        cardHeader(c, "事件", Palette.GRAY2, 0x338E8E93, "最近事件", "共 ${events.size} 条")
        if (events.isEmpty()) {
            c.addView(tv("暂无记录", 9.4f, Palette.GRAY))
        } else {
            for (e in events.take(8)) {
                val row = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
                row.addView(tv(e.timeText, 8.6f, Palette.GRAY, mono = true), LinearLayout.LayoutParams(dp(act, 46f), ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    topMargin = dp(act, 1f)
                })
                val msg = tv(e.text, 9.3f, if (e.isFail) Palette.RED2 else Palette.TEXT2).apply { setLineSpacing(0f, 1.1f) }
                row.addView(msg, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                c.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    topMargin = dp(act, 2.6f)
                })
            }
        }
        addCardToBody(c)
    }

    // ================================================================ 片段管理器

    private fun buildClipsPage() {
        clipsPage = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Palette.BG)
            visibility = View.GONE
            isClickable = true
        }
        clipsPage.addView(navBar("片段", null, { closeClipsPage() }, null))

        // 筛选：全部 / 视频 / 照片（玻璃分段）
        val tabs = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            background = roundedBg(0x14FFFFFF, 18f, act, 0x26FFFFFF)
            setPadding(dp(act, 3f), dp(act, 3f), dp(act, 3f), dp(act, 3f))
        }
        val tabNames = listOf("全部", "视频", "照片")
        for (i in tabNames.indices) {
            val t = tv(tabNames[i], 11f, Palette.TEXT2, bold = true).apply {
                gravity = Gravity.CENTER
                setPadding(0, dp(act, 6f), 0, dp(act, 6f))
                isClickable = true
                setOnClickListener {
                    if (clipsFilter != i) {
                        clipsFilter = i
                        clipsMulti = false
                        clipsSelected.clear()
                        applyClipsTabStyle()
                        renderClips()
                    }
                }
            }
            clipsTabViews.add(t)
            tabs.addView(t, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        }
        clipsPage.addView(tabs, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply {
            leftMargin = dp(act, 14f)
            rightMargin = dp(act, 14f)
            bottomMargin = dp(act, 10f)
        })
        applyClipsTabStyle()

        clipsActionBar = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        clipsPage.addView(clipsActionBar, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply {
            leftMargin = dp(act, 13f)
            rightMargin = dp(act, 13f)
            bottomMargin = dp(act, 8f)
        })

        clipsScroll = ScrollView(act).apply { isFillViewport = true }
        clipsBody = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(act, 13f), 0, dp(act, 13f), dp(act, 34f))
        }
        clipsScroll.addView(clipsBody, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        clipsPage.addView(clipsScroll, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        root.addView(clipsPage, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
    }

    private fun applyClipsTabStyle() {
        for (i in clipsTabViews.indices) {
            val t = clipsTabViews[i]
            if (i == clipsFilter) {
                t.background = roundedBg(0xF2FFFFFF.toInt(), 15f, act)
                t.setTextColor(Palette.INK)
            } else {
                t.background = null
                t.setTextColor(0xD1FFFFFF.toInt())
            }
        }
    }

    private fun showClipsPage() {
        hideConfirm()
        clipsMulti = false
        clipsSelected.clear()
        clipsPage.visibility = View.VISIBLE
        if (::clipsScroll.isInitialized) clipsScroll.scrollTo(0, 0)
        renderClips()
    }

    private fun closeClipsPage() {
        hideConfirm()
        clipsMulti = false
        clipsSelected.clear()
        clipsPage.visibility = View.GONE
    }

    // ------------------------------------------------ 片段页：操作栏 / 删除确认

    private fun chipButton(text: String, textColor: Int, bgColor: Int, onClick: () -> Unit): TextView =
        tv(text, 11.5f, textColor, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(bgColor, 8f, act)
            setPadding(dp(act, 11f), dp(act, 7f), dp(act, 11f), dp(act, 7f))
            isClickable = true
            setOnClickListener { onClick() }
        }

    private fun actionChip(view: View, leftDp: Float = 6f): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, leftDp)
        }

    /** 片段页顶部操作栏：普通模式 [多选][一键删除] … [刷新]；多选模式 已选 N/M [全选/取消全选][删除(N)][完成] */
    private fun renderClipsActions(rows: List<ClipRow>) {
        clipsActionBar.removeAllViews()
        if (clipsDeleting) {
            clipsActionBar.addView(tv("正在删除…", 11.5f, Palette.GRAY, bold = true),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            return
        }
        if (rows.isEmpty()) {
            clipsMulti = false
            clipsSelected.clear()
            clipsActionBar.addView(tv("还没有可管理的内容", 10.5f, Palette.GRAY),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            clipsActionBar.addView(chipButton("刷新", Palette.BLUE, 0x1F0A84FF) { renderClips() })
            return
        }
        if (!clipsMulti) {
            clipsActionBar.addView(chipButton("多选", Palette.BLUE, 0x290A84FF) {
                clipsMulti = true
                clipsSelected.clear()
                renderClips()
            })
            clipsActionBar.addView(chipButton("一键删除", Palette.RED, 0x29FF453A) { confirmDeleteAll(rows) },
                actionChip(View(act), 8f))
            clipsActionBar.addView(View(act), LinearLayout.LayoutParams(0, 1, 1f))
            clipsActionBar.addView(chipButton("刷新", Palette.TEXT2, 0x1AFFFFFF) { renderClips() })
        } else {
            val total = rows.size
            val sel = clipsSelected.size
            clipsActionBar.addView(tv("已选 $sel / $total", 11.5f, Palette.TEXT, bold = true),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            val allSel = sel >= total
            clipsActionBar.addView(chipButton(if (allSel) "取消全选" else "全选", Palette.BLUE, 0x290A84FF) {
                if (clipsSelected.size >= rows.size) {
                    clipsSelected.clear()
                } else {
                    clipsSelected.clear()
                    rows.forEach { clipsSelected.add(it.thumbKey) }
                }
                renderClips()
            }, actionChip(View(act)))
            clipsActionBar.addView(chipButton("删除($sel)", if (sel > 0) Palette.RED else Palette.GRAY3,
                if (sel > 0) 0x29FF453A else 0x1AFFFFFF) {
                if (clipsSelected.isEmpty()) toast("请先勾选要删除的片段或照片") else confirmDeleteSelected(rows)
            }, actionChip(View(act)))
            clipsActionBar.addView(chipButton("完成", Palette.TEXT2, 0x1AFFFFFF) {
                clipsMulti = false
                clipsSelected.clear()
                renderClips()
            }, actionChip(View(act)))
        }
    }

    private fun toggleClipSelection(key: String) {
        if (clipsDeleting) return
        if (!clipsSelected.remove(key)) clipsSelected.add(key)
        renderClips()
    }

    private fun confirmDeleteAll(rows: List<ClipRow>) {
        if (clipsDeleting) return
        if (rows.isEmpty()) {
            toast("还没有可删除的内容")
            return
        }
        val n = rows.size
        showConfirm(
            "一键删除",
            "是否确定一键删除？\n将删除全部 $n 个已拍摄的视频和照片；已经存进系统相册的副本也会一起删掉，删除后无法恢复。",
            "确定删除"
        ) { doDelete(rows) }
    }

    private fun confirmDeleteOne(r: ClipRow) {
        if (clipsDeleting) return
        showConfirm(
            if (r.isPhoto) "删除照片" else "删除视频",
            "确定删除「${r.name}」吗？\n已经存进系统相册的副本也会一起删掉，删除后无法恢复。",
            "删除"
        ) { doDelete(listOf(r)) }
    }

    private fun confirmDeleteSelected(rows: List<ClipRow>) {
        if (clipsDeleting) return
        val sel = rows.filter { clipsSelected.contains(it.thumbKey) }
        if (sel.isEmpty()) {
            toast("请先勾选要删除的片段或照片")
            return
        }
        showConfirm(
            "批量删除",
            "确定删除所选 ${sel.size} 个片段/照片吗？\n已经存进系统相册的副本也会一起删掉，删除后无法恢复。",
            "删除(${sel.size})"
        ) { doDelete(sel) }
    }

    /** 确认后真正去删：交给主程序后台执行，完成后清空选中、退出多选并刷新列表 */
    private fun doDelete(targets: List<ClipRow>) {
        if (clipsDeleting || targets.isEmpty()) return
        clipsDeleting = true
        renderClips()
        val cur = viewerRow
        val deletingViewer = cur != null && targets.any { it.thumbKey == cur.thumbKey }
        host.deleteClips(targets) { res ->
            clipsDeleting = false
            clipsMulti = false
            clipsSelected.clear()
            val parts = ArrayList<String>()
            if (res.deleted > 0) parts.add("已删除 ${res.deleted} 个")
            if (res.failed > 0) parts.add("${res.failed} 个没删掉")
            if (res.galleryFailed > 0) parts.add("${res.galleryFailed} 个相册副本没删掉，请到系统相册手动删除")
            toast(if (parts.isEmpty()) "没有删除任何内容" else parts.joinToString("，"))
            if (deletingViewer) closePhotoViewer()
            if (clipsPage.visibility == View.VISIBLE) renderClips() else refreshMain()
        }
    }

    private fun buildConfirmLayer() {
        confirmLayer = FrameLayout(act).apply { visibility = View.GONE }
        root.addView(confirmLayer, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))
    }

    private fun hideConfirm() {
        if (::confirmLayer.isInitialized) {
            confirmLayer.removeAllViews()
            confirmLayer.visibility = View.GONE
        }
    }

    /** 二次确认弹窗（删视频用）：点遮罩或【取消】不执行任何删除；只有点右侧红色按钮才执行 onOk */
    private fun showConfirm(title: String, message: String, okText: String, onOk: () -> Unit) {
        confirmLayer.removeAllViews()
        confirmLayer.visibility = View.VISIBLE
        val dim = View(act).apply {
            setBackgroundColor(Palette.DIM)
            isClickable = true
            setOnClickListener { hideConfirm() }
        }
        confirmLayer.addView(dim, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT
        ))
        val card = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBg(Palette.SHEET, 18f, act)
            setPadding(dp(act, 18f), dp(act, 18f), dp(act, 18f), dp(act, 16f))
            isClickable = true
        }
        card.addView(tv(title, 16f, Palette.TEXT, bold = true).apply { gravity = Gravity.CENTER })
        card.addView(tv(message, 11.5f, Palette.TEXT2).apply {
            gravity = Gravity.CENTER
            setLineSpacing(dp(act, 3f).toFloat(), 1.1f)
            setPadding(0, dp(act, 10f), 0, dp(act, 16f))
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        val btnRow = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
        val cancel = tv("取消", 14f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.GROUP, 12f, act)
            isClickable = true
            setOnClickListener { hideConfirm() }
        }
        val ok = tv(okText, 14f, Palette.TEXT, bold = true).apply {
            gravity = Gravity.CENTER
            background = roundedBg(Palette.RED, 12f, act)
            isClickable = true
            setOnClickListener {
                hideConfirm()
                onOk()
            }
        }
        btnRow.addView(cancel, LinearLayout.LayoutParams(0, dp(act, 44f), 1f).apply { rightMargin = dp(act, 5f) })
        btnRow.addView(ok, LinearLayout.LayoutParams(0, dp(act, 44f), 1f).apply { leftMargin = dp(act, 5f) })
        card.addView(btnRow, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        confirmLayer.addView(card, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER
        ).apply {
            leftMargin = dp(act, 26f)
            rightMargin = dp(act, 26f)
        })
    }

    private fun renderClips() {
        val keepY = if (::clipsScroll.isInitialized) clipsScroll.scrollY else 0
        clipsBody.removeAllViews()
        val allRows = host.mediaRows()
        val rows = when (clipsFilter) {
            1 -> allRows.filter { !it.isPhoto }
            2 -> allRows.filter { it.isPhoto }
            else -> allRows
        }
        if (clipsMulti) {
            val valid = HashSet<String>()
            for (r in rows) valid.add(r.thumbKey)
            clipsSelected.retainAll(valid)
            if (rows.isEmpty()) {
                clipsMulti = false
                clipsSelected.clear()
            }
        }
        renderClipsActions(rows)

        // 统计卡片
        val sc = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            background = roundedBg(Palette.SHEET, 12f, act)
            setPadding(0, dp(act, 9f), 0, dp(act, 9f))
        }
        val videoCount = allRows.count { !it.isPhoto }
        val photoCount = allRows.count { it.isPhoto }
        val stats = listOf(
            Triple(rows.size.toString(), "当前", Palette.TEXT),
            Triple(videoCount.toString(), "视频", Palette.YELLOW),
            Triple(photoCount.toString(), "照片", Palette.BLUE),
            Triple(host.freeSpaceText(), "剩余", Palette.TEXT)
        )
        for ((v, l, col) in stats) {
            val colView = LinearLayout(act).apply { orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER }
            colView.addView(tv(v, 14f, col, bold = true).apply { gravity = Gravity.CENTER })
            colView.addView(tv(l, 8.6f, Palette.GRAY).apply { gravity = Gravity.CENTER })
            sc.addView(colView, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        }
        clipsBody.addView(sc, mpMatch(9))

        // 提示条
        val hint = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = roundedBg(Palette.SHEET, 9f, act)
            setPadding(dp(act, 10f), dp(act, 7f), dp(act, 10f), dp(act, 7f))
        }
        hint.addView(icon(R.drawable.ic_film, 15f, Palette.GRAY2), LinearLayout.LayoutParams(dp(act, 15f), dp(act, 15f)).apply {
            rightMargin = dp(act, 6f)
        })
        hint.addView(tv(
            if (clipsMulti) "多选模式：点按条目勾选或取消勾选（不播放、不看图）"
            else "点照片全屏看图，点视频直接播放；右侧按钮删单个，上方可「多选」或「一键删除」",
            9.2f, Palette.GRAY2
        ))
        clipsBody.addView(hint, mpMatch(9))

        // 列表
        val list = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBg(Palette.SHEET, 12f, act)
        }
        if (rows.isEmpty()) {
            val emptyText = when (clipsFilter) {
                1 -> "还没有录制片段"
                2 -> "还没有拍过照片"
                else -> "还没有片段或照片"
            }
            list.addView(tv(emptyText, 10f, Palette.GRAY).apply {
                setPadding(dp(act, 14f), dp(act, 14f), dp(act, 14f), dp(act, 14f))
            })
        } else {
            rows.forEachIndexed { i, r ->
                if (i > 0) {
                    val div = View(act).apply { setBackgroundColor(Palette.HAIR) }
                    list.addView(div, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1).apply {
                        leftMargin = dp(act, 78f)
                    })
                }
                list.addView(clipRowView(r), LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            }
        }
        clipsBody.addView(list, mpMatch(0))

        clipsBody.addView(tv("按拍摄时间倒序 · 视频失败片段不可播放 · 删除时相册副本一并删除", 8.8f, Palette.GRAY3).apply { gravity = Gravity.CENTER }, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = dp(act, 10f) })
        // 勾选 / 切换多选时保持列表滚动位置（整页重绘后恢复）
        if (keepY > 0) clipsScroll.post { clipsScroll.scrollTo(0, keepY) }
    }

    private fun clipRowView(r: ClipRow): LinearLayout {
        val multi = clipsMulti
        val checked = multi && clipsSelected.contains(r.thumbKey)
        val row = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(act, 10f), dp(act, 9f), dp(act, 10f), dp(act, 9f))
            isClickable = true
            if (checked) background = roundedBg(0x290A84FF, 8f, act)
            setOnClickListener {
                if (clipsMulti) {
                    toggleClipSelection(r.thumbKey)
                } else if (r.isPhoto) {
                    showPhotoViewer(r)
                } else {
                    val handled = host.onClipClicked(r)
                    if (!handled) {
                        toast(if (r.ok) "打不开这个片段：工作副本不在，相册里也没有" else "该片段收尾失败，文件不完整，不可播放")
                    }
                }
            }
        }

        // 多选模式：左侧勾选圆点
        if (multi) {
            val mark = FrameLayout(act).apply {
                background = if (checked) ovalBg(Palette.BLUE, act) else ovalBg(0x00000000, act, 0x66FFFFFF, 1f)
            }
            if (checked) {
                mark.addView(icon(R.drawable.ic_check, 12f, 0xFFFFFFFF.toInt()),
                    FrameLayout.LayoutParams(dp(act, 12f), dp(act, 12f), Gravity.CENTER))
            }
            row.addView(mark, LinearLayout.LayoutParams(dp(act, 22f), dp(act, 22f)).apply {
                rightMargin = dp(act, 8f)
            })
        }

        val th = ClipThumbView(act).apply {
            bad = !r.ok
            durText = r.durationText
        }
        row.addView(th, LinearLayout.LayoutParams(dp(act, 58f), dp(act, 44f)))
        if (r.thumbKey.isNotEmpty()) {
            host.loadClipThumb(r.thumbKey) { bmp -> if (bmp != null) th.bitmap = bmp }
        }

        val info = LinearLayout(act).apply { orientation = LinearLayout.VERTICAL }
        val line1 = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
        line1.addView(tv(r.name, 12f, Palette.TEXT, bold = true))
        val tg = if (r.ok) tagView("✓ ${r.badge}", Palette.GREEN, 0x2930D158) else tagView("✕ ${r.badge}", Palette.RED, 0x29FF453A)
        line1.addView(tg, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = dp(act, 5f)
        })
        info.addView(line1)
        info.addView(tv(r.line2, 9.4f, Palette.GRAY2).apply { setPadding(0, dp(act, 2f), 0, 0) })
        info.addView(tv(r.line3, 8.6f, if (r.ok) Palette.GRAY3 else Palette.RED2).apply { setPadding(0, dp(act, 1.5f), 0, 0) })
        row.addView(info, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
            leftMargin = dp(act, 10f)
            rightMargin = dp(act, 8f)
        })

        if (multi) return row

        // 单个删除按钮
        val del = FrameLayout(act).apply {
            background = ovalBg(0x24FF453A, act)
            isClickable = true
            contentDescription = if (r.isPhoto) "删除这张照片" else "删除这个视频"
            setOnClickListener { confirmDeleteOne(r) }
        }
        del.addView(icon(R.drawable.ic_trash, 14f, Palette.RED),
            FrameLayout.LayoutParams(dp(act, 14f), dp(act, 14f), Gravity.CENTER))
        row.addView(del, LinearLayout.LayoutParams(dp(act, 30f), dp(act, 30f)).apply { rightMargin = dp(act, 8f) })

        val trailRes = if (r.isPhoto) R.drawable.ic_photos else if (r.ok) R.drawable.ic_play else R.drawable.ic_x
        val play = FrameLayout(act).apply {
            background = ovalBg(if (r.ok) 0x290A84FF else 0x24FF453A, act)
        }
        play.addView(
            icon(trailRes, 13f, if (r.ok) Palette.BLUE else Palette.RED),
            FrameLayout.LayoutParams(dp(act, 13f), dp(act, 13f), Gravity.CENTER)
        )
        row.addView(play, LinearLayout.LayoutParams(dp(act, 30f), dp(act, 30f)))
        return row
    }

    // ================================================================ 对外

    /** 状态变化后刷新当前打开的页面（主线程） */
    fun refreshOpenPages() {
        if (logPage.visibility == View.VISIBLE) renderLog()
        if (clipsPage.visibility == View.VISIBLE) renderClips()
    }

    /** 返回键：先关卡片/页面，都没有时返回 false 交给系统 */
    fun handleBack(): Boolean {
        if (::confirmLayer.isInitialized && confirmLayer.visibility == View.VISIBLE) {
            hideConfirm()
            return true
        }
        if (::photoViewer.isInitialized && photoViewer.visibility == View.VISIBLE) {
            closePhotoViewer()
            return true
        }
        if (sheetLayer.visibility == View.VISIBLE) {
            if (isPortSheet) showParamSheet() else closeSheets()
            return true
        }
        if (logPage.visibility == View.VISIBLE) {
            logPage.visibility = View.GONE
            return true
        }
        if (clipsPage.visibility == View.VISIBLE) {
            if (clipsMulti) {
                clipsMulti = false
                clipsSelected.clear()
                renderClips()
            } else {
                clipsPage.visibility = View.GONE
            }
            return true
        }
        return false
    }
}

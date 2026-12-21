package com.recorder.minicam

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BlurMaskFilter
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.View
import kotlin.math.min

/** 把 dp 换算成 px */
fun dp(ctx: Context, v: Float): Int = (v * ctx.resources.displayMetrics.density + 0.5f).toInt()

/** 原味相机配色（取自设计稿 A「原味相机」） */
object Palette {
    const val BG = 0xFF000000.toInt()
    const val SHEET = 0xFF1C1C1E.toInt()
    const val GROUP = 0xFF2C2C2E.toInt()
    const val KEY = 0xFF3A3A3C.toInt()
    const val TEXT = 0xFFFFFFFF.toInt()
    const val TEXT2 = 0xFFD1D1D6.toInt()
    const val GRAY = 0xFF8E8E93.toInt()
    const val GRAY2 = 0xFF98989F.toInt()
    const val GRAY3 = 0xFF636366.toInt()
    const val BLUE = 0xFF0A84FF.toInt()
    const val RED = 0xFFFF453A.toInt()
    const val RED2 = 0xFFFF6961.toInt()
    const val GREEN = 0xFF30D158.toInt()
    const val YELLOW = 0xFFFFD60A.toInt()
    const val HAIR = 0x14FFFFFF
    const val DIM = 0x85000000.toInt()
    const val PILL_BG = 0x991C1C1E.toInt()
    const val PILL_STROKE = 0x1AFFFFFF

    /* 液态玻璃（方案 B）：半透明底 + 细白描边 */
    const val GLASS_BG = 0x1AFFFFFF
    const val GLASS_STROKE = 0x42FFFFFF
    const val GLASS_SOFT = 0x29FFFFFF
    const val GLASS_DARK = 0x75101826
    const val GLASS_DARK_SOFT = 0x66101826
    const val GLASS_DARK_STROKE = 0x30FFFFFF
    const val GLASS_DS = 0x80101A2A.toInt()
    const val INK = 0xFF05070C.toInt()
}

fun roundedBg(color: Int, radiusDp: Float, ctx: Context, strokeColor: Int? = null, strokeDp: Float = 1f): GradientDrawable =
    GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        setColor(color)
        cornerRadius = dp(ctx, radiusDp).toFloat()
        if (strokeColor != null) setStroke(dp(ctx, strokeDp).coerceAtLeast(1), strokeColor)
    }

fun topRoundedBg(color: Int, radiusDp: Float, ctx: Context): GradientDrawable {
    val r = dp(ctx, radiusDp).toFloat()
    return GradientDrawable().apply {
        shape = GradientDrawable.RECTANGLE
        setColor(color)
        cornerRadii = floatArrayOf(r, r, r, r, 0f, 0f, 0f, 0f)
    }
}

fun ovalBg(color: Int, ctx: Context, strokeColor: Int? = null, strokeDp: Float = 1f): GradientDrawable =
    GradientDrawable().apply {
        shape = GradientDrawable.OVAL
        setColor(color)
        if (strokeColor != null) setStroke(dp(ctx, strokeDp).coerceAtLeast(1), strokeColor)
    }

/** 大快门（方案 B 液态玻璃）：白圈常驻，中间随模式变 —— 拍照=白色实心，录像待机=红点，录制中=发光红方块 */
class ShutterButton(ctx: Context) : View(ctx) {
    var recording = false
        set(v) {
            if (field != v) {
                field = v
                invalidate()
            }
        }

    /** "video" 录像 / "photo" 拍照 */
    var mode: String = "video"
        set(v) {
            if (field != v) {
                field = v
                invalidate()
            }
        }

    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = Color.WHITE
        strokeWidth = dp(context, 3f).toFloat()
    }
    private val core = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = Color.WHITE
    }
    private val red = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = 0xFFFF453A.toInt()
    }
    private val glow = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.FILL
        color = 0x99FF453A.toInt()
        maskFilter = BlurMaskFilter(dp(context, 7f).toFloat(), BlurMaskFilter.Blur.NORMAL)
    }
    private val redRect = RectF()

    init {
        isClickable = true
        contentDescription = "快门"
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val s = dp(context, 68f)
        setMeasuredDimension(s, s)
    }

    override fun onDraw(canvas: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        val sw = ring.strokeWidth
        val r = min(width, height) / 2f - sw / 2f
        canvas.drawCircle(cx, cy, r, ring)
        val innerEdge = r - sw / 2f
        if (recording) {
            val half = dp(context, 12.5f).toFloat()
            redRect.set(cx - half, cy - half, cx + half, cy + half)
            canvas.drawRoundRect(redRect, dp(context, 10f).toFloat(), dp(context, 10f).toFloat(), glow)
            canvas.drawRoundRect(redRect, dp(context, 10f).toFloat(), dp(context, 9f).toFloat(), red)
        } else if (mode == "photo") {
            canvas.drawCircle(cx, cy, innerEdge - dp(context, 5f), core)
        } else {
            canvas.drawCircle(cx, cy, innerEdge - dp(context, 11f), red)
        }
    }
}

/** 左下圆形缩略图（最近片段首帧 + 数量角标），与 iOS 相机左下角缩略图同位 */
class RoundThumbView(ctx: Context) : View(ctx) {
    var bitmap: Bitmap? = null
        set(v) {
            field = v
            invalidate()
        }
    var count: Int = 0
        set(v) {
            field = v
            invalidate()
        }
    private val ringP = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = 0xE6FFFFFF.toInt()
        strokeWidth = dp(context, 1.6f).toFloat()
    }
    private val bgP = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFF222222.toInt() }
    private val badgeP = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFFFFFFFF.toInt() }
    private val badgeRing = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = 0xFF0B1220.toInt()
        strokeWidth = dp(context, 1.5f).toFloat()
    }
    private val textP = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFF05070C.toInt()
        textSize = dp(context, 9f).toFloat()
        textAlign = Paint.Align.CENTER
        typeface = Typeface.DEFAULT_BOLD
    }
    private val clipPath = Path()
    private val dst = RectF()

    init {
        isClickable = true
        contentDescription = "片段管理器"
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val s = dp(context, 46f)
        setMeasuredDimension(s, s)
    }

    override fun onDraw(canvas: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        val r = min(width, height) / 2f - ringP.strokeWidth / 2f
        canvas.drawCircle(cx, cy, r, bgP)
        val bmp = bitmap
        if (bmp != null) {
            canvas.save()
            clipPath.reset()
            clipPath.addCircle(cx, cy, r, Path.Direction.CW)
            canvas.clipPath(clipPath)
            val bw = bmp.width.toFloat()
            val bh = bmp.height.toFloat()
            val scale = maxOf(2f * r / bw, 2f * r / bh)
            val dw = bw * scale
            val dh = bh * scale
            dst.set(cx - dw / 2f, cy - dh / 2f, cx + dw / 2f, cy + dh / 2f)
            canvas.drawBitmap(bmp, null, dst, null)
            canvas.restore()
        }
        canvas.drawCircle(cx, cy, r, ringP)
        if (count > 0) {
            val br = dp(context, 9f).toFloat()
            val bx = width - br - dp(context, 1f)
            val by = height - br - dp(context, 1f)
            canvas.drawCircle(bx, by, br + badgeRing.strokeWidth / 2f, badgeRing)
            canvas.drawCircle(bx, by, br, badgeP)
            val txt = if (count > 9) "9+" else count.toString()
            canvas.drawText(txt, bx, by - (textP.descent() + textP.ascent()) / 2f, textP)
        }
    }
}

/** 片段列表里的圆角缩略图（58×44dp），可叠加时长角标和「失败」红叉 */
class ClipThumbView(ctx: Context) : View(ctx) {
    var bitmap: Bitmap? = null
        set(v) {
            field = v
            invalidate()
        }
    var durText: String = ""
        set(v) {
            field = v
            invalidate()
        }
    var bad: Boolean = false
        set(v) {
            field = v
            invalidate()
        }
    private val wDp = 58f
    private val hDp = 44f
    private val radius = dp(context, 7f).toFloat()
    private val bgP = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFF333333.toInt() }
    private val path = Path()
    private val newPath = Path()
    private val src = Rect()
    private val dst = RectF()
    private val dimP = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0x8A000000.toInt() }
    private val xP = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = 0xFFFF453A.toInt()
        strokeWidth = dp(context, 2.4f).toFloat()
        strokeCap = Paint.Cap.ROUND
    }
    private val badgeP = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xB8000000.toInt() }
    private val durPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = dp(context, 7.4f).toFloat()
        textAlign = Paint.Align.CENTER
        typeface = Typeface.MONOSPACE
    }
    private val badgeRect = RectF()

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension(dp(context, wDp), dp(context, hDp))
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        path.reset()
        path.addRoundRect(RectF(0f, 0f, w, h), radius, radius, Path.Direction.CW)
        canvas.save()
        canvas.clipPath(path)
        canvas.drawRect(0f, 0f, w, h, bgP)
        val bmp = bitmap
        if (bmp != null) {
            val bw = bmp.width.toFloat()
            val bh = bmp.height.toFloat()
            val scale = maxOf(w / bw, h / bh)
            val dw = bw * scale
            val dh = bh * scale
            val sw = (w / scale).toInt()
            val sh = (h / scale).toInt()
            val sl = ((bw.toInt() - sw) / 2).coerceAtLeast(0)
            val st = ((bh.toInt() - sh) / 2).coerceAtLeast(0)
            src.set(sl, st, sl + maxOf(1, sw), st + maxOf(1, sh))
            dst.set((w - dw) / 2f, (h - dh) / 2f, (w + dw) / 2f, (h + dh) / 2f)
            canvas.drawBitmap(bmp, src, dst, null)
        }
        if (bad) {
            canvas.drawRect(0f, 0f, w, h, dimP)
            val cx = w / 2f
            val cy = h / 2f
            val k = dp(context, 5.5f).toFloat()
            canvas.drawLine(cx - k, cy - k, cx + k, cy + k, xP)
            canvas.drawLine(cx + k, cy - k, cx - k, cy + k, xP)
        } else if (durText.isNotEmpty()) {
            val tw = durPaint.measureText(durText) + dp(context, 8f)
            val th = dp(context, 11f).toFloat()
            badgeRect.set(w - tw - dp(context, 3f), h - th - dp(context, 3f), w - dp(context, 3f), h - dp(context, 3f))
            canvas.drawRoundRect(badgeRect, dp(context, 4f).toFloat(), dp(context, 4f).toFloat(), badgeP)
            canvas.drawText(durText, badgeRect.centerX(), badgeRect.centerY() - (durPaint.descent() + durPaint.ascent()) / 2f, durPaint)
        }
        canvas.restore()
    }
}

/** 参数卡片里的 iOS 风格开关 */
class ToggleSwitch(ctx: Context) : View(ctx) {
    var checked = true
        set(v) {
            if (field != v) {
                field = v
                invalidate()
            }
        }
    private val trackOn = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFF34C759.toInt() }
    private val trackOff = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFF39393D.toInt() }
    private val knobShadow = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0x4D000000
        maskFilter = BlurMaskFilter(dp(context, 2f).toFloat(), BlurMaskFilter.Blur.NORMAL)
    }
    private val knob = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension(dp(context, 42f), dp(context, 25f))
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        val r = h / 2f
        canvas.drawRoundRect(RectF(0f, 0f, w, h), r, r, if (checked) trackOn else trackOff)
        val kr = h / 2f - dp(context, 2f)
        val kx = if (checked) w - kr - dp(context, 2f) else kr + dp(context, 2f)
        canvas.drawCircle(kx, r + dp(context, 0.6f), kr, knobShadow)
        canvas.drawCircle(kx, r, kr, knob)
    }
}

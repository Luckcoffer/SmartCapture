package com.recorder.minicamcontrol

import android.app.Dialog
import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** 界面小工具：深色玻璃风格（方案 A · 流光玻璃）的颜色、圆角背景、控件与底部抽屉卡片 */
object Ui {
    val BG = Color.parseColor("#05060A")
    val CARD = Color.parseColor("#14161F")
    val TEXT = Color.parseColor("#F3F4F8")
    val SUB = Color.parseColor("#9AA1B4")
    val FAINT = Color.parseColor("#6F768B")
    val LINE = Color.parseColor("#2A2F42")
    val MUTED = Color.parseColor("#1B1E2C")
    val GREEN = Color.parseColor("#4ADE80")
    val GREEN_BG = Color.parseColor("#1D3A2C")
    val RED = Color.parseColor("#FF6B70")
    val RED_BG = Color.parseColor("#3D2026")
    val AMBER = Color.parseColor("#FBBF24")
    val AMBER_BG = Color.parseColor("#3B2F14")
    val CHIP_TRANS = Color.parseColor("#F2FFFFFF")
    val FIELD = Color.parseColor("#1B1E2C")
    val BTN_OUTLINE = Color.parseColor("#1A1D2A")
    val HANDLE = Color.parseColor("#3E465E")
    val MONO_BG = Color.parseColor("#0E1119")
    val MONO_BORDER = Color.parseColor("#232838")
    val MONO_TEXT = Color.parseColor("#C7CEDD")

    fun dp(ctx: Context, v: Number): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), ctx.resources.displayMetrics).toInt()

    fun round(ctx: Context, color: Int, radiusDp: Float, strokeColor: Int? = null, strokeDp: Float = 1f): GradientDrawable {
        val g = GradientDrawable()
        g.setColor(color)
        g.cornerRadius = dp(ctx, radiusDp).toFloat()
        if (strokeColor != null) g.setStroke(dp(ctx, strokeDp), strokeColor)
        return g
    }

    fun roundTop(ctx: Context, color: Int, radiusDp: Float): GradientDrawable {
        val r = dp(ctx, radiusDp).toFloat()
        val g = GradientDrawable()
        g.setColor(color)
        g.cornerRadii = floatArrayOf(r, r, r, r, 0f, 0f, 0f, 0f)
        return g
    }

    fun tv(ctx: Context, text: String, sizeSp: Float = 13f, color: Int = TEXT, bold: Boolean = false): TextView {
        val t = TextView(ctx)
        t.text = text
        t.textSize = sizeSp
        t.setTextColor(color)
        if (bold) t.setTypeface(Typeface.DEFAULT, Typeface.BOLD)
        t.includeFontPadding = false
        return t
    }

    fun label(ctx: Context, text: String): TextView = tv(ctx, text, 11f, SUB)

    fun chip(ctx: Context, text: String, textColor: Int, bg: Int): TextView {
        val t = tv(ctx, text, 11f, textColor, bold = true)
        t.background = round(ctx, bg, 100f)
        t.setPadding(dp(ctx, 10), dp(ctx, 4), dp(ctx, 10), dp(ctx, 4))
        return t
    }

    fun input(ctx: Context, value: String, hint: String = "", numeric: Boolean = false): EditText {
        val e = EditText(ctx)
        e.setText(value)
        e.hint = hint
        e.textSize = 13f
        e.setTextColor(TEXT)
        e.setHintTextColor(FAINT)
        e.isSingleLine = true
        e.setPadding(dp(ctx, 12), dp(ctx, 11), dp(ctx, 12), dp(ctx, 11))
        e.background = round(ctx, FIELD, 12f, LINE)
        if (numeric) e.inputType = InputType.TYPE_CLASS_NUMBER
        return e
    }

    /** 管理员密码输入框：只允许数字、内容用圆点遮住 */
    fun pwdInput(ctx: Context, value: String, hint: String = ""): EditText {
        val e = input(ctx, value, hint, numeric = true)
        e.inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD
        e.typeface = Typeface.MONOSPACE
        return e
    }

    fun primaryBtn(ctx: Context, text: String, onClick: () -> Unit): TextView {
        val t = tv(ctx, text, 13f, Color.WHITE, bold = true)
        t.gravity = Gravity.CENTER
        t.setPadding(dp(ctx, 12), dp(ctx, 12), dp(ctx, 12), dp(ctx, 12))
        val g = GradientDrawable(
            GradientDrawable.Orientation.TL_BR,
            intArrayOf(Color.parseColor("#6366F1"), Color.parseColor("#8B5CF6"))
        )
        g.cornerRadius = dp(ctx, 14).toFloat()
        t.background = g
        t.elevation = dp(ctx, 2).toFloat()
        t.setOnClickListener { onClick() }
        return t
    }

    fun outlineBtn(ctx: Context, text: String, onClick: () -> Unit): TextView {
        val t = tv(ctx, text, 13f, TEXT, bold = true)
        t.gravity = Gravity.CENTER
        t.setPadding(dp(ctx, 12), dp(ctx, 12), dp(ctx, 12), dp(ctx, 12))
        t.background = round(ctx, BTN_OUTLINE, 14f, LINE)
        t.setOnClickListener { onClick() }
        return t
    }

    /** 标题行：标题 + 关闭 × */
    fun header(ctx: Context, title: String, dialog: Dialog): LinearLayout {
        val row = LinearLayout(ctx)
        row.orientation = LinearLayout.HORIZONTAL
        row.gravity = Gravity.CENTER_VERTICAL
        val t = tv(ctx, title, 16f, TEXT, bold = true)
        val lp = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        row.addView(t, lp)
        val x = tv(ctx, "×", 22f, SUB)
        x.setPadding(dp(ctx, 12), dp(ctx, 2), dp(ctx, 4), dp(ctx, 4))
        x.setOnClickListener { dialog.dismiss() }
        row.addView(x)
        return row
    }

    /** 两列「小标签 + 值」网格 */
    fun kvGrid(ctx: Context, items: List<Pair<String, String>>): LinearLayout {
        val col = LinearLayout(ctx)
        col.orientation = LinearLayout.VERTICAL
        var i = 0
        while (i < items.size) {
            val row = LinearLayout(ctx)
            row.orientation = LinearLayout.HORIZONTAL
            row.setPadding(0, dp(ctx, 5), 0, dp(ctx, 5))
            for (c in 0 until 2) {
                val cell = LinearLayout(ctx)
                cell.orientation = LinearLayout.VERTICAL
                val idx = i + c
                if (idx < items.size) {
                    cell.addView(label(ctx, items[idx].first))
                    val v = tv(ctx, items[idx].second, 13f, TEXT, bold = true)
                    v.setPadding(0, dp(ctx, 3), 0, 0)
                    cell.addView(v)
                }
                row.addView(cell, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            }
            col.addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            i += 2
        }
        return col
    }

    /** 单行小标签 + 值 */
    fun line(ctx: Context, left: String, right: String, rightColor: Int = TEXT): LinearLayout {
        val row = LinearLayout(ctx)
        row.orientation = LinearLayout.HORIZONTAL
        row.gravity = Gravity.CENTER_VERTICAL
        row.setPadding(0, dp(ctx, 4), 0, dp(ctx, 4))
        row.addView(tv(ctx, left, 12f, SUB), LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        val v = tv(ctx, right, 12f, rightColor, bold = true)
        row.addView(v)
        return row
    }

    fun spacer(ctx: Context, hDp: Int): View {
        val v = View(ctx)
        v.layoutParams = LinearLayout.LayoutParams(1, dp(ctx, hDp))
        return v
    }

    /** 弹出底部抽屉卡片（深色玻璃卡片，固定在屏幕下方，内容可滚动） */
    fun showSheet(ctx: Context, heightFraction: Float = 0.62f, build: (LinearLayout, Dialog) -> Unit): Dialog {
        val d = Dialog(ctx)
        d.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val scroll = ScrollView(ctx)
        scroll.background = roundTop(ctx, CARD, 28f)
        scroll.clipToOutline = true
        scroll.isVerticalScrollBarEnabled = false
        val card = LinearLayout(ctx)
        card.orientation = LinearLayout.VERTICAL
        card.setPadding(dp(ctx, 18), dp(ctx, 9), dp(ctx, 18), dp(ctx, 18))
        scroll.addView(card)
        d.setContentView(scroll)
        build(card, d)
        val w = d.window!!
        w.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        val dm = ctx.resources.displayMetrics
        w.setLayout(ViewGroup.LayoutParams.MATCH_PARENT, (dm.heightPixels * heightFraction).toInt())
        w.setGravity(Gravity.BOTTOM)
        w.addFlags(WindowManager.LayoutParams.FLAG_DIM_BEHIND)
        w.setDimAmount(0.62f)
        w.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE or WindowManager.LayoutParams.SOFT_INPUT_STATE_HIDDEN)
        d.setCanceledOnTouchOutside(true)
        d.show()
        return d
    }

    /** 抽屉顶部的小横条（提示可下滑关闭） */
    fun handle(ctx: Context): View {
        val v = View(ctx)
        val lp = LinearLayout.LayoutParams(dp(ctx, 36), dp(ctx, 4))
        lp.gravity = Gravity.CENTER_HORIZONTAL
        lp.bottomMargin = dp(ctx, 12)
        v.layoutParams = lp
        v.background = round(ctx, HANDLE, 100f)
        return v
    }

    /** monospace 代码框 */
    fun monoBox(ctx: Context, text: String): TextView {
        val t = TextView(ctx)
        t.text = text
        t.textSize = 11f
        t.typeface = Typeface.MONOSPACE
        t.setTextColor(MONO_TEXT)
        t.setLineSpacing(dp(ctx, 3).toFloat(), 1f)
        t.setPadding(dp(ctx, 11), dp(ctx, 9), dp(ctx, 11), dp(ctx, 9))
        t.background = round(ctx, MONO_BG, 12f, MONO_BORDER)
        return t
    }
}

package com.recorder.minicamcontrol

import android.app.Activity
import android.app.Dialog
import android.content.DialogInterface
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ImageFormat
import android.graphics.Paint
import android.hardware.Camera
import android.os.Handler
import android.os.Looper
import android.util.TypedValue
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.TextView
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException

/**
 * 应用内扫码：全屏相机预览 + 取景框，只识别二维码。
 * 识别成功回调二维码文本；取消/打不开相机回调 null。
 * 相机权限要调用方先申请好。
 */
class QrScanner(private val act: Activity) {

    private var dialog: Dialog? = null
    private var camera: Camera? = null
    private var previewSize: Camera.Size? = null
    private var result: ((String?) -> Unit)? = null
    @Volatile private var delivered = false
    @Volatile private var busy = false
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private val reader = MultiFormatReader().apply {
        val hints = HashMap<DecodeHintType, Any>()
        hints[DecodeHintType.POSSIBLE_FORMATS] = listOf(BarcodeFormat.QR_CODE)
        hints[DecodeHintType.TRY_HARDER] = java.lang.Boolean.TRUE
        hints[DecodeHintType.CHARACTER_SET] = "UTF-8"
        setHints(hints)
    }

    fun scan(onResult: (String?) -> Unit) {
        result = onResult
        delivered = false
        val d = Dialog(act, android.R.style.Theme_Black_NoTitleBar_Fullscreen)
        dialog = d
        val root = FrameLayout(act)
        root.setBackgroundColor(Color.BLACK)
        val surface = SurfaceView(act)
        root.addView(surface, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))

        val overlay = object : View(act) {
            private val dim = Paint().apply { color = 0x99000000.toInt() }
            private val frame = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = 0xFF9B8CFF.toInt()
                style = Paint.Style.STROKE
                strokeWidth = dp(3.5f)
                strokeCap = Paint.Cap.ROUND
                strokeJoin = Paint.Join.ROUND
            }
            private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply {
                color = Color.WHITE
                textAlign = Paint.Align.CENTER
            }

            private fun dp(v: Float): Float = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, resources.displayMetrics)

            override fun onDraw(canvas: Canvas) {
                val w = width.toFloat()
                val h = height.toFloat()
                val side = Math.min(w, h) * 0.68f
                val l = (w - side) / 2f
                val t = h * 0.24f
                val r = l + side
                val b = t + side
                // 四周遮暗，中间留空
                canvas.drawRect(0f, 0f, w, t, dim)
                canvas.drawRect(0f, b, w, h, dim)
                canvas.drawRect(0f, t, l, b, dim)
                canvas.drawRect(r, t, w, b, dim)
                // 四个角
                val c = dp(26f)
                canvas.drawLine(l, t, l + c, t, frame)
                canvas.drawLine(l, t, l, t + c, frame)
                canvas.drawLine(r - c, t, r, t, frame)
                canvas.drawLine(r, t, r, t + c, frame)
                canvas.drawLine(l, b - c, l, b, frame)
                canvas.drawLine(l, b, l + c, b, frame)
                canvas.drawLine(r, b - c, r, b, frame)
                canvas.drawLine(r - c, b, r, b, frame)
                text.textSize = dp(14f)
                canvas.drawText("把拍摄端屏幕上的二维码放进框里", w / 2f, t - dp(26f), text)
                text.textSize = dp(12f)
                text.color = 0xB3FFFFFF.toInt()
                canvas.drawText("扫码后会自动连接拍摄端热点并填好地址", w / 2f, b + dp(36f), text)
            }
        }
        root.addView(overlay, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))

        val close = TextView(act).apply {
            text = "关闭"
            textSize = 14f
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
            setPadding(dp(18), dp(9), dp(18), dp(9))
            background = Ui.round(act, 0x33000000, 100f, 0x55FFFFFF)
            setOnClickListener { finish(null) }
        }
        root.addView(close, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.END).apply {
            topMargin = dp(40)
            rightMargin = dp(16)
        })

        d.setContentView(root)
        d.setOnDismissListener(DialogInterface.OnDismissListener {
            if (!delivered) {
                delivered = true
                stopCamera()
                val r0 = result
                result = null
                r0?.invoke(null)
            }
        })
        d.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        d.show()
        d.window?.setLayout(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)

        surface.holder.addCallback(object : SurfaceHolder.Callback2 {
            override fun surfaceCreated(holder: SurfaceHolder) {
                startCamera(holder)
            }

            override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}

            override fun surfaceDestroyed(holder: SurfaceHolder) {
                stopCamera()
            }

            override fun surfaceRedrawNeeded(holder: SurfaceHolder) {}
        })
    }

    private fun dp(v: Int): Int = Ui.dp(act, v)

    /** 页面销毁时静默关闭：不回调结果 */
    fun closeQuietly() {
        delivered = true
        result = null
        stopCamera()
        try {
            dialog?.dismiss()
        } catch (_: Exception) {
        }
        dialog = null
        try {
            worker.shutdownNow()
        } catch (_: Exception) {
        }
    }

    private fun finish(text: String?) {
        if (delivered) return
        delivered = true
        stopCamera()
        val r0 = result
        result = null
        try {
            dialog?.dismiss()
        } catch (_: Exception) {
        }
        dialog = null
        try {
            worker.shutdownNow()
        } catch (_: Exception) {
        }
        r0?.invoke(text)
    }

    private fun startCamera(holder: SurfaceHolder) {
        if (delivered) return
        try {
            val cam = Camera.open()
            camera = cam
            val params = cam.parameters
            val sizes = params.supportedPreviewSizes ?: emptyList<Camera.Size>()
            var best: Camera.Size? = null
            for (s in sizes) {
                if (s.width > 1600 || s.height > 1200) continue
                if (best == null || s.width * s.height > best.width * best.height) best = s
            }
            val chosen: Camera.Size = best ?: sizes.maxByOrNull { it.width * it.height } ?: run {
                main.post { finish(null) }
                return
            }
            previewSize = chosen
            params.setPreviewSize(chosen.width, chosen.height)
            params.setPreviewFormat(ImageFormat.NV21)
            try {
                val modes = params.supportedFocusModes ?: emptyList<String>()
                if (modes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO)) {
                    params.focusMode = Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO
                } else if (modes.contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)) {
                    params.focusMode = Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE
                }
            } catch (_: Exception) {
            }
            cam.parameters = params
            try {
                cam.setDisplayOrientation(90)
            } catch (_: Exception) {
            }
            cam.setPreviewDisplay(holder)
            cam.setPreviewCallback { data, _ ->
                if (delivered || busy || data == null) return@setPreviewCallback
                val sz = previewSize ?: return@setPreviewCallback
                busy = true
                val copy = data.copyOf()
                try {
                    worker.execute {
                        var text: String? = null
                        try {
                            val w = sz.width
                            val h = sz.height
                            if (copy.size >= w * h) {
                                val source = PlanarYUVLuminanceSource(copy, w, h, 0, 0, w, h, false)
                                val bmp = BinaryBitmap(HybridBinarizer(source))
                                text = reader.decodeWithState(bmp)?.text
                            }
                        } catch (_: Throwable) {
                        } finally {
                            try {
                                reader.reset()
                            } catch (_: Exception) {
                            }
                        }
                        if (text != null) {
                            val t = text
                            main.post { finish(t) }
                        } else {
                            busy = false
                        }
                    }
                } catch (_: RejectedExecutionException) {
                    busy = false
                }
            }
            cam.startPreview()
        } catch (e: Exception) {
            main.post {
                if (!delivered) {
                    delivered = true
                    stopCamera()
                    try {
                        dialog?.dismiss()
                    } catch (_: Exception) {
                    }
                    dialog = null
                    val r0 = result
                    result = null
                    r0?.invoke(null)
                }
            }
        }
    }

    private fun stopCamera() {
        val cam = camera
        camera = null
        if (cam != null) {
            try {
                cam.setPreviewCallback(null)
            } catch (_: Exception) {
            }
            try {
                cam.stopPreview()
            } catch (_: Exception) {
            }
            try {
                cam.release()
            } catch (_: Exception) {
            }
        }
    }
}

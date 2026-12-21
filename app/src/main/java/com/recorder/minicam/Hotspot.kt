package com.recorder.minicam

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Color
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel
import java.net.URLEncoder

/**
 * 直连热点：用系统 LocalOnlyHotspot 在软件里开一个「只给控制端连接」的本地热点。
 * - 不需要 SIM 卡，也不连外网；
 * - 热点名和密码由系统随机生成（普通应用改不了），所以界面上把它显示出来，并生成二维码让控制端扫；
 * - 拍摄端退到后台/关闭时会释放；没有权限或机型不允许时给出中文原因。
 */
class Hotspot(private val ctx: Context) {

    enum class St { OFF, STARTING, ON, FAILED }

    @Volatile var state: St = St.OFF; private set
    @Volatile var ssid: String = ""; private set
    @Volatile var passphrase: String = ""; private set
    @Volatile var errorCn: String = ""; private set

    private var reservation: WifiManager.LocalOnlyHotspotReservation? = null
    private val main = Handler(Looper.getMainLooper())
    private val wifi = ctx.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager

    /** 状态变化回调（主线程） */
    var onChanged: (() -> Unit)? = null

    private fun notifyChanged() {
        main.post { onChanged?.invoke() }
    }

    fun start() {
        if (state == St.STARTING || state == St.ON) return
        val w = wifi
        if (w == null) {
            state = St.FAILED
            errorCn = "这台手机没有 Wi-Fi 模块，无法开启热点"
            notifyChanged()
            return
        }
        state = St.STARTING
        errorCn = ""
        notifyChanged()
        try {
            w.startLocalOnlyHotspot(object : WifiManager.LocalOnlyHotspotCallback() {
                override fun onStarted(res: WifiManager.LocalOnlyHotspotReservation) {
                    main.post {
                        reservation = res
                        var s = ""
                        var p = ""
                        try {
                            if (Build.VERSION.SDK_INT >= 30) {
                                val c = res.softApConfiguration
                                s = c.ssid ?: ""
                                p = c.passphrase ?: ""
                            } else {
                                @Suppress("DEPRECATION")
                                val c = res.wifiConfiguration
                                @Suppress("DEPRECATION")
                                s = c?.SSID ?: ""
                                @Suppress("DEPRECATION")
                                p = c?.preSharedKey ?: ""
                            }
                        } catch (_: Throwable) {
                        }
                        ssid = s
                        passphrase = p
                        state = if (s.isEmpty()) {
                            errorCn = "系统没有返回热点信息，请重试"
                            St.FAILED
                        } else St.ON
                        onChanged?.invoke()
                    }
                }

                override fun onStopped() {
                    main.post {
                        reservation = null
                        ssid = ""
                        passphrase = ""
                        if (state != St.FAILED) state = St.OFF
                        onChanged?.invoke()
                    }
                }

                override fun onFailed(reason: Int) {
                    main.post {
                        reservation = null
                        ssid = ""
                        passphrase = ""
                        state = St.FAILED
                        errorCn = failCn(reason)
                        onChanged?.invoke()
                    }
                }
            }, main)
        } catch (e: SecurityException) {
            state = St.FAILED
            errorCn = "没有开启热点的权限（Android 13 以上需要「附近的设备」，Android 11/12 需要位置信息）"
            notifyChanged()
        } catch (e: Exception) {
            state = St.FAILED
            errorCn = "开启热点失败：${e.message ?: "未知错误"}"
            notifyChanged()
        }
    }

    fun stop() {
        try {
            reservation?.close()
        } catch (_: Throwable) {
        }
        reservation = null
        ssid = ""
        passphrase = ""
        errorCn = ""
        state = St.OFF
        notifyChanged()
    }

    /** 二维码内容：控制端扫到后自动填热点名、密码、端口 */
    fun ticket(port: Int): String =
        "minicam://wifi?ssid=" + enc(ssid) + "&pwd=" + enc(passphrase) + "&port=" + port

    private fun enc(s: String): String = try {
        URLEncoder.encode(s, "UTF-8")
    } catch (e: Exception) {
        s
    }

    private fun failCn(reason: Int): String = when (reason) {
        WifiManager.LocalOnlyHotspotCallback.ERROR_NO_CHANNEL -> "Wi-Fi 信道暂时不可用，请稍后再试一次"
        WifiManager.LocalOnlyHotspotCallback.ERROR_INCOMPATIBLE_MODE ->
            "这台手机当前处在不兼容的 Wi-Fi 模式（比如正开着系统热点 / Wi-Fi 直连），先关掉再试"
        WifiManager.LocalOnlyHotspotCallback.ERROR_TETHERING_DISALLOWED ->
            "系统/厂商不允许应用开启热点。可以改用系统「个人热点」，或让控制端连接同一个路由器"
        else -> "系统暂时不允许开启热点，请稍后再试；仍不行就用系统个人热点或同一个路由器"
    }
}

/** 生成二维码位图（白底黑块，方便另一个手机扫） */
object QrCodes {
    fun bitmap(text: String, sizePx: Int): Bitmap? {
        try {
            val hints = HashMap<EncodeHintType, Any>()
            hints[EncodeHintType.MARGIN] = 1
            hints[EncodeHintType.ERROR_CORRECTION] = ErrorCorrectionLevel.M
            hints[EncodeHintType.CHARACTER_SET] = "UTF-8"
            val m = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, sizePx, sizePx, hints)
            val w = m.width
            val h = m.height
            val px = IntArray(w * h)
            for (y in 0 until h) {
                val off = y * w
                for (x in 0 until w) {
                    px[off + x] = if (m.get(x, y)) Color.BLACK else Color.WHITE
                }
            }
            val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
            bmp.setPixels(px, 0, w, 0, 0, w, h)
            return bmp
        } catch (_: Throwable) {
            return null
        }
    }
}

package com.recorder.minicamcontrol

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.ScanResult
import android.net.wifi.WifiManager
import android.net.wifi.WifiNetworkSpecifier
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import org.json.JSONObject
import java.net.URLDecoder

/** 拍摄端「直连热点」的二维码内容：热点名、热点密码、拍摄端端口 */
data class WifiTicket(val ssid: String, val pwd: String, val port: Int)

/** 解析二维码文本：minicam://wifi?ssid=..&pwd=..&port=..，也兼容 JSON 与标准 WIFI: 二维码 */
object WifiTickets {
    private fun dec(s: String): String = try {
        URLDecoder.decode(s, "UTF-8")
    } catch (_: Exception) {
        s
    }

    fun parse(raw: String, defaultPort: Int = 8765): WifiTicket? {
        val text = raw.trim()
        if (text.isEmpty()) return null
        // 1) 标准 Wi-Fi 二维码：WIFI:T:WPA;S:名称;P:密码;;
        if (text.startsWith("WIFI:", ignoreCase = true)) {
            var ssid = ""
            var pwd = ""
            val body = text.substring(5)
            val parts = ArrayList<String>()
            val sb = StringBuilder()
            var esc = false
            for (ch in body) {
                if (esc) {
                    sb.append(ch)
                    esc = false
                } else if (ch == '\\') {
                    esc = true
                } else if (ch == ';') {
                    parts.add(sb.toString())
                    sb.setLength(0)
                } else {
                    sb.append(ch)
                }
            }
            for (p in parts) {
                if (p.length >= 2 && p[1] == ':') {
                    when (p[0].uppercaseChar()) {
                        'S' -> ssid = p.substring(2)
                        'P' -> pwd = p.substring(2)
                    }
                }
            }
            return if (ssid.isNotEmpty()) WifiTicket(ssid, pwd, defaultPort) else null
        }
        // 2) JSON：{"ssid":"..","pwd":"..","port":8765}
        if (text.startsWith("{")) {
            try {
                val o = JSONObject(text)
                val ssid = o.optString("ssid", "")
                if (ssid.isNotEmpty()) {
                    val pwd = o.optString("pwd", o.optString("password", ""))
                    val port = o.optInt("port", defaultPort)
                    if (port in 1..65535) return WifiTicket(ssid, pwd, port)
                }
            } catch (_: Exception) {
            }
        }
        // 3) 本应用链接：minicam://wifi?ssid=..&pwd=..&port=8765（也兼容直接贴 ssid=..;pwd=..）
        if (text.contains("ssid=", ignoreCase = true)) {
            var body = text
            val q = body.indexOf('?')
            if (q >= 0) body = body.substring(q + 1)
            val hash = body.indexOf('#')
            if (hash >= 0) body = body.substring(0, hash)
            var ssid = ""
            var pwd = ""
            var port = defaultPort
            for (kv in body.split('&', ';', '\n')) {
                val i = kv.indexOf('=')
                if (i <= 0) continue
                val k = dec(kv.substring(0, i)).trim().lowercase()
                val v = dec(kv.substring(i + 1)).trim()
                when (k) {
                    "ssid", "s", "name" -> ssid = v
                    "pwd", "password", "pass", "p" -> pwd = v
                    "port" -> port = v.toIntOrNull() ?: defaultPort
                }
            }
            if (ssid.isNotEmpty() && port in 1..65535) return WifiTicket(ssid, pwd, port)
        }
        return null
    }
}

/**
 * 直连拍摄端热点：用 WifiNetworkSpecifier 请求系统在 App 内连上指定热点（不走系统设置页），
 * 连上后把整个进程的 HTTP 流量绑到这个热点网络，并取默认网关（就是拍摄端地址）。
 * Android 11+ 可用；进程退出即断开。
 */
class HotspotLink(ctx: Context) {

    interface Callback {
        fun onConnected(ssid: String, host: String, port: Int)
        fun onFailed(ssid: String, reason: String)
        fun onLost(ssid: String)
    }

    private val cm = ctx.applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    private val main = Handler(Looper.getMainLooper())
    private var cb: ConnectivityManager.NetworkCallback? = null
    @Volatile private var curNet: Network? = null
    @Volatile private var cancelled = false

    @Volatile var active = false; private set
    @Volatile var ssid = ""; private set
    @Volatile var host = ""; private set
    @Volatile var port = 8765; private set

    fun connect(ssid: String, pwd: String, port: Int, callback: Callback) {
        release(true)
        cancelled = false
        this.ssid = ssid
        this.host = ""
        this.port = port
        this.active = false
        curNet = null
        if (Build.VERSION.SDK_INT < 29) {
            main.post { callback.onFailed(ssid, "系统版本太低，直连热点需要 Android 10 及以上") }
            return
        }
        val request: NetworkRequest = try {
            val b = WifiNetworkSpecifier.Builder().setSsid(ssid)
            if (pwd.isNotEmpty()) b.setWpa2Passphrase(pwd)
            NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .setNetworkSpecifier(b.build())
                .build()
        } catch (e: Exception) {
            main.post { callback.onFailed(ssid, "热点密码格式不对（WPA 密码一般是 8–63 位），请重新扫码") }
            return
        }

        var reported = false
        val networkCb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                if (cancelled) return
                try {
                    cm.bindProcessToNetwork(network)
                } catch (_: Exception) {
                }
                curNet = network
                report(network)
            }

            override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) {
                if (cancelled) return
                report(network)
            }

            override fun onUnavailable() {
                if (cancelled) return
                active = false
                curNet = null
                main.post {
                    if (!cancelled) callback.onFailed(ssid, "没有连上热点：可能点了取消、拍摄端热点已关闭，或者热点密码不对")
                }
            }

            override fun onLost(network: Network) {
                val was = active || curNet == network
                if (curNet == network) curNet = null
                try {
                    cm.bindProcessToNetwork(null)
                } catch (_: Exception) {
                }
                active = false
                if (was && !cancelled) {
                    main.post { if (!cancelled) callback.onLost(ssid) }
                }
            }

            private fun report(network: Network) {
                if (reported || cancelled) return
                val h = gatewayOf(network)
                if (h.isEmpty()) return
                reported = true
                active = true
                host = h
                main.post { if (!cancelled) callback.onConnected(ssid, h, port) }
            }
        }
        cb = networkCb
        try {
            cm.requestNetwork(request, networkCb, 60000)
        } catch (e: SecurityException) {
            cb = null
            main.post { callback.onFailed(ssid, "没有连接 Wi-Fi 的权限，请允许「附近的设备」后重试") }
        } catch (e: Exception) {
            cb = null
            main.post { callback.onFailed(ssid, "发起连接失败：${e.message ?: "未知错误"}") }
        }
    }

    /** 释放热点请求并解除进程绑定（unbind=true 时网络恢复成手机默认网络） */
    fun release(unbind: Boolean = true) {
        cancelled = true
        val c = cb
        cb = null
        if (c != null) {
            try {
                cm.unregisterNetworkCallback(c)
            } catch (_: Exception) {
            }
        }
        if (unbind) {
            try {
                cm.bindProcessToNetwork(null)
            } catch (_: Exception) {
            }
        }
        curNet = null
        active = false
    }

    /** 默认路由的网关就是热点手机（拍摄端）的地址 */
    private fun gatewayOf(network: Network): String {
        try {
            val lp = cm.getLinkProperties(network) ?: return ""
            val routes = lp.routes ?: emptyList()
            for (r in routes) {
                if (r.isDefaultRoute) {
                    val g = r.gateway
                    val a = g?.hostAddress
                    if (!a.isNullOrEmpty()) return a
                }
            }
            if (Build.VERSION.SDK_INT >= 30) {
                val d = lp.dhcpServerAddress
                if (d != null && !d.hostAddress.isNullOrEmpty()) return d.hostAddress!!
            }
        } catch (_: Exception) {
        }
        return ""
    }
}

/** 扫描附近 Wi-Fi（给「扫描附近热点」列表用）；返回 (热点列表, 错误说明) */
object WifiScan {
    data class Ap(val ssid: String, val level: Int, val secured: Boolean, val likelyCam: Boolean)

    fun scan(ctx: Context): Pair<List<Ap>, String> {
        val wm = ctx.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
            ?: return emptyList<Ap>() to "这台手机没有 Wi-Fi 模块"
        val enabled = try {
            wm.isWifiEnabled
        } catch (_: Exception) {
            false
        }
        if (!enabled) return emptyList<Ap>() to "Wi-Fi 开关没打开：请先在系统快捷栏里打开 Wi-Fi 再扫描"
        try {
            wm.startScan()
        } catch (e: SecurityException) {
            return emptyList<Ap>() to "没有扫描 Wi-Fi 的权限：请在 设置 → 应用 → 手机控制端 → 权限 里允许「附近的设备」和「位置信息」"
        } catch (_: Exception) {
        }
        var list: List<ScanResult> = emptyList()
        val deadline = SystemClock.elapsedRealtime() + 6000
        while (SystemClock.elapsedRealtime() < deadline) {
            list = try {
                wm.scanResults ?: emptyList()
            } catch (e: SecurityException) {
                return emptyList<Ap>() to "读不到扫描结果：需要「位置信息」权限，并在系统里打开定位开关"
            } catch (_: Exception) {
                emptyList()
            }
            if (list.any { isLikelyCam(it.SSID ?: "") }) break
            if (list.isNotEmpty() && SystemClock.elapsedRealtime() + 2500 >= deadline) break
            try {
                Thread.sleep(350)
            } catch (_: InterruptedException) {
            }
        }
        val bySsid = LinkedHashMap<String, ScanResult>()
        for (r in list) {
            val s = r.SSID ?: ""
            if (s.isEmpty()) continue
            val old = bySsid[s]
            if (old == null || r.level > old.level) bySsid[s] = r
        }
        val out = bySsid.values.map { r ->
            val cap = r.capabilities ?: ""
            Ap(
                r.SSID ?: "",
                r.level,
                cap.contains("WPA") || cap.contains("WEP") || cap.contains("SAE"),
                isLikelyCam(r.SSID ?: "")
            )
        }.sortedWith(compareByDescending<Ap> { it.likelyCam }.thenByDescending { it.level })
        return out to ""
    }

    private fun isLikelyCam(ssid: String): Boolean =
        ssid.startsWith("AndroidShare_") || ssid.startsWith("DIRECT-") || ssid.contains("MiniCam", ignoreCase = true)
}

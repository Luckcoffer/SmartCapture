package com.recorder.minicamcontrol

import org.json.JSONObject
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs

/** 校验条目：名称、是否通过、说明 */
data class CheckItem(val name: String, val ok: Boolean, val note: String)

/** 片段核验：与电脑端 clipcheck.py 的 9 项规则一致 */
object ClipVerify {

    private class Box(val type: String, val pos: Int, val size: Int)

    private fun parseTopBoxes(data: ByteArray): Pair<List<Box>, String?> {
        val total = data.size
        val boxes = ArrayList<Box>()
        var pos = 0
        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
        while (pos + 8 <= total) {
            if (pos + 8 > total) return boxes to "文件头不完整"
            var size = bb.getInt(pos).toLong() and 0xFFFFFFFFL
            val typ = String(data, pos + 4, 4, Charsets.ISO_8859_1)
            var headLen = 8
            if (size == 1L) {
                if (pos + 16 > total) return boxes to "块长度字段不完整"
                size = bb.getLong(pos + 8)
                headLen = 16
            } else if (size == 0L) {
                size = (total - pos).toLong()
            }
            if (size < headLen) return boxes to "第 ${boxes.size + 1} 个块长度非法"
            if (pos + size > total) return boxes to "$typ 块被截断"
            boxes.add(Box(typ, pos, size.toInt()))
            pos += size.toInt()
        }
        return boxes to null
    }

    /** 从 moov 里找 mvhd 算时长（毫秒），读不到返回 -1 */
    private fun mvhdDurationMs(data: ByteArray, boxes: List<Box>): Double {
        val bb = ByteBuffer.wrap(data).order(ByteOrder.BIG_ENDIAN)
        for (b in boxes) {
            if (b.type != "moov") continue
            var p = b.pos + 8
            val end = b.pos + b.size
            while (p + 8 <= end) {
                val sz = bb.getInt(p)
                val t = String(data, p + 4, 4, Charsets.ISO_8859_1)
                if (sz < 8) break
                if (t == "mvhd") {
                    val bodyStart = p + 8
                    val bodyLen = sz - 8
                    if (bodyLen <= 0) return -1.0
                    val ver = data[bodyStart].toInt()
                    if (ver.toByte() == 1.toByte()) {
                        if (bodyLen < 32) return -1.0
                        val ts = bb.getInt(bodyStart + 20).toLong() and 0xFFFFFFFFL
                        val dur = bb.getLong(bodyStart + 24)
                        return if (ts != 0L) dur * 1000.0 / ts else -1.0
                    } else {
                        if (bodyLen < 20) return -1.0
                        val ts = bb.getInt(bodyStart + 12).toLong() and 0xFFFFFFFFL
                        val dur = bb.getInt(bodyStart + 16).toLong() and 0xFFFFFFFFL
                        return if (ts != 0L) dur * 1000.0 / ts else -1.0
                    }
                }
                p += sz
            }
        }
        return -1.0
    }

    fun verify(file: File, receipt: JSONObject?, tolMs: Double = 250.0): Pair<Boolean, List<CheckItem>> {
        val items = ArrayList<CheckItem>()
        fun add(name: String, ok: Boolean, note: String = "") {
            items.add(CheckItem(name, ok, note))
        }
        val rc = receipt ?: JSONObject()
        val fobj = rc.o("file")
        add("回执状态为已完成", rc.s("state") == "DONE", if (rc.s("state") != "DONE") "状态 ${rc.s("state")}" else "已完成")
        add("回执含文件信息", fobj != null && fobj.length() > 0, if (fobj != null && fobj.length() > 0) "字段齐全" else "缺少文件信息")
        val exists = file.isFile && file.length() > 0
        add("文件已保存到本机", exists, if (exists) file.absolutePath else "找不到文件")
        if (!exists) return false to items
        val size = file.length()
        add("文件大小大于零", size > 0, "$size 字节")
        val rsize = fobj?.l("size_bytes", -1) ?: -1L
        add("字节数与回执一致", rsize == size, "回执 $rsize / 实际 $size")
        val rsha = (fobj?.s("sha256") ?: "").lowercase()
        val bytes = try {
            file.readBytes()
        } catch (e: Exception) {
            ByteArray(0)
        }
        val asha = if (bytes.isNotEmpty()) sha256Hex(bytes) else ""
        add("文件摘要与回执一致", rsha.isNotEmpty() && rsha == asha, "回执 ${rsha.take(12)}… / 实际 ${asha.take(12)}…")
        val (boxes, err) = if (bytes.isNotEmpty()) parseTopBoxes(bytes) else emptyList<Box>() to "空文件"
        val names = boxes.map { it.type }
        add("视频结构完整", err == null && names.contains("ftyp") && names.contains("moov") && names.contains("mdat"),
            err ?: ("顶层块：" + names.joinToString(" ")))
        val mvhd = if (err == null && bytes.isNotEmpty()) mvhdDurationMs(bytes, boxes) else -1.0
        add("时长可读出", mvhd > 0, if (mvhd > 0) String.format(java.util.Locale.US, "%.0f 毫秒", mvhd) else "读不到时长")
        val rdur = if (fobj != null && !fobj.isNull("duration_ms")) fobj.l("duration_ms", -1L) else null
        if (mvhd > 0 && rdur != null && rdur >= 0) {
            add("时长与回执一致", abs(mvhd - rdur.toDouble()) <= tolMs,
                String.format(java.util.Locale.US, "回执 %d 毫秒 / 文件 %.0f 毫秒", rdur, mvhd))
        } else {
            add("时长与回执一致", false, "回执或文件缺少时长")
        }
        val allOk = items.all { it.ok }
        return allOk to items
    }
}

package com.recorder.minicam

import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * 拍照照片的存放与相册保存（与录像的 Gallery 对应，但走系统「图片」集合）。
 * - 工作副本：App 私有目录 Pictures/photos/<IMG_日期-时间.jpg>
 * - 相册副本：系统相册 Pictures/MiniCam（Android 10+ 用 MediaStore，无需存储权限；8/9 写公共目录后扫描）
 * - 索引：filesDir/photos.json，记录名字、路径、尺寸、大小、时间、相册 Uri、是否已存相册
 */
object Photos {
    const val ALBUM = "MiniCam"
    const val MIME = "image/jpeg"
    const val REL_DIR = "Pictures/$ALBUM"
    private const val INDEX_FILE = "photos.json"

    data class Photo(
        val name: String,
        val path: String,
        val uri: String,
        val saved: Boolean,
        val width: Int,
        val height: Int,
        val sizeBytes: Long,
        val epochMs: Long,
        val err: String
    )

    data class SaveResult(val saved: Boolean, val uri: String, val error: String)

    private val lock = Any()

    fun dir(ctx: Context): File =
        File(ctx.getExternalFilesDir(Environment.DIRECTORY_PICTURES) ?: ctx.filesDir, "photos")

    fun publicDir(): File =
        File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES), ALBUM)

    private fun hasWritePermission(ctx: Context): Boolean = Gallery.hasWritePermission(ctx)

    /** 打开照片内容：优先工作副本，其次相册副本（Android 10+ MediaStore / 8-9 公共目录）。调用方负责关闭 */
    fun openStream(ctx: Context, p: Photo): InputStream? {
        val f = File(p.path)
        if (f.isFile) {
            try {
                return f.inputStream()
            } catch (_: Exception) {
            }
        }
        val uri = p.uri.ifEmpty { findExisting(ctx, p.name) ?: "" }
        if (uri.isEmpty()) return null
        return try {
            ctx.contentResolver.openInputStream(Uri.parse(uri))
        } catch (_: Exception) {
            null
        }
    }

    // ---------------------------------------------------------------- 索引

    private fun indexFile(ctx: Context): File = File(ctx.filesDir, INDEX_FILE)

    fun load(ctx: Context): MutableList<Photo> {
        synchronized(lock) {
            val out = ArrayList<Photo>()
            try {
                val f = indexFile(ctx)
                if (f.isFile) {
                    val arr = JSONArray(f.readText())
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val name = o.optString("name", "")
                        if (name.isEmpty()) continue
                        out.add(
                            Photo(
                                name = name,
                                path = o.optString("path", ""),
                                uri = o.optString("uri", ""),
                                saved = o.optBoolean("saved", false),
                                width = o.optInt("width", 0),
                                height = o.optInt("height", 0),
                                sizeBytes = o.optLong("size", 0L),
                                epochMs = o.optLong("epoch_ms", 0L),
                                err = o.optString("err", "")
                            )
                        )
                    }
                }
            } catch (_: Exception) {
            }
            // 工作副本已经不在（又被删了相册副本）的旧记录不再保留
            return out.filter { p -> File(p.path).isFile || p.saved }.toMutableList()
        }
    }

    private fun write(ctx: Context, list: List<Photo>) {
        synchronized(lock) {
            try {
                val arr = JSONArray()
                for (p in list) {
                    arr.put(
                        JSONObject()
                            .put("name", p.name).put("path", p.path).put("uri", p.uri)
                            .put("saved", p.saved).put("width", p.width).put("height", p.height)
                            .put("size", p.sizeBytes).put("epoch_ms", p.epochMs).put("err", p.err)
                    )
                }
                val tmp = File(ctx.filesDir, "$INDEX_FILE.tmp")
                tmp.writeText(arr.toString())
                val dst = indexFile(ctx)
                if (!tmp.renameTo(dst)) {
                    dst.writeText(arr.toString())
                    tmp.delete()
                }
            } catch (_: Exception) {
            }
        }
    }

    fun add(ctx: Context, p: Photo) {
        val l = load(ctx)
        l.removeAll { it.name == p.name }
        l.add(p)
        write(ctx, l)
    }

    fun update(ctx: Context, p: Photo) {
        val l = load(ctx)
        val i = l.indexOfFirst { it.name == p.name }
        if (i >= 0) l[i] = p else l.add(p)
        write(ctx, l)
    }

    fun remove(ctx: Context, name: String) {
        val l = load(ctx)
        l.removeAll { it.name == name }
        write(ctx, l)
    }

    // ---------------------------------------------------------------- 存系统相册

    fun findExisting(ctx: Context, displayName: String): String? {
        if (Build.VERSION.SDK_INT < 29) {
            val f = File(publicDir(), displayName)
            return if (f.isFile && f.length() > 0) scanFile(ctx, f) else null
        }
        return try {
            val resolver = ctx.contentResolver
            val collection = MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            resolver.query(
                collection,
                arrayOf(MediaStore.Images.Media._ID),
                "${MediaStore.Images.Media.RELATIVE_PATH}=? AND ${MediaStore.Images.Media.DISPLAY_NAME}=?",
                arrayOf("$REL_DIR/", displayName),
                null
            )?.use { c ->
                if (c.moveToFirst()) ContentUris.withAppendedId(collection, c.getLong(0)).toString() else null
            }
        } catch (_: Exception) {
            null
        }
    }

    fun saveToGallery(ctx: Context, src: File, displayName: String): SaveResult {
        if (!src.isFile || src.length() <= 0) return SaveResult(false, "", "SOURCE_MISSING")
        if (!hasWritePermission(ctx)) return SaveResult(false, "", "PERMISSION_DENIED")
        findExisting(ctx, displayName)?.let { return SaveResult(true, it, "") }
        return if (Build.VERSION.SDK_INT >= 29) saveModern(ctx, src, displayName)
        else saveLegacy(ctx, src, displayName)
    }

    /** 删除相册里的同名副本（只动本应用存进 Pictures/MiniCam 的那份）。true = 已删除或本来就没有 */
    fun deleteFromGallery(ctx: Context, uriHint: String, displayName: String): Boolean {
        if (Build.VERSION.SDK_INT >= 29) {
            val target = uriHint.takeIf { it.isNotEmpty() } ?: findExisting(ctx, displayName) ?: return true
            return try {
                val n = ctx.contentResolver.delete(Uri.parse(target), null, null)
                n > 0 || findExisting(ctx, displayName) == null
            } catch (_: Exception) {
                try {
                    findExisting(ctx, displayName)?.let { ctx.contentResolver.delete(Uri.parse(it), null, null) }
                } catch (_: Exception) {
                }
                findExisting(ctx, displayName) == null
            }
        }
        val f = File(publicDir(), displayName)
        if (!f.exists()) return true
        if (!hasWritePermission(ctx)) return false
        return try {
            val ok = f.delete()
            try {
                if (uriHint.isNotEmpty()) ctx.contentResolver.delete(Uri.parse(uriHint), null, null)
            } catch (_: Exception) {
            }
            try {
                MediaScannerConnection.scanFile(ctx.applicationContext, arrayOf(f.absolutePath), arrayOf(MIME), null)
            } catch (_: Exception) {
            }
            ok || !f.exists()
        } catch (_: Exception) {
            false
        }
    }

    private fun saveModern(ctx: Context, src: File, displayName: String): SaveResult {
        val resolver = ctx.contentResolver
        val collection = MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, displayName)
            put(MediaStore.Images.Media.MIME_TYPE, MIME)
            put(MediaStore.Images.Media.RELATIVE_PATH, REL_DIR)
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val uri = try {
            resolver.insert(collection, values)
        } catch (_: Exception) {
            null
        } ?: return SaveResult(false, "", "MEDIASTORE_INSERT_FAILED")
        return try {
            val out = resolver.openOutputStream(uri) ?: throw IllegalStateException("OPEN_OUTPUT_FAILED")
            out.use { o -> src.inputStream().use { i -> i.copyTo(o, 1 shl 16) } }
            val done = ContentValues().apply { put(MediaStore.Images.Media.IS_PENDING, 0) }
            resolver.update(uri, done, null, null)
            SaveResult(true, uri.toString(), "")
        } catch (e: Exception) {
            try {
                resolver.delete(uri, null, null)
            } catch (_: Exception) {
            }
            SaveResult(false, "", e.message ?: e.javaClass.simpleName)
        }
    }

    private fun saveLegacy(ctx: Context, src: File, displayName: String): SaveResult {
        return try {
            val dir = publicDir()
            if (!dir.exists() && !dir.mkdirs()) return SaveResult(false, "", "MKDIR_FAILED")
            val dst = File(dir, displayName)
            src.copyTo(dst, overwrite = true)
            val uri = scanFile(ctx, dst)
            SaveResult(true, uri, "")
        } catch (e: Exception) {
            SaveResult(false, "", e.message ?: e.javaClass.simpleName)
        }
    }

    private fun scanFile(ctx: Context, f: File): String {
        val latch = CountDownLatch(1)
        var out = ""
        MediaScannerConnection.scanFile(ctx.applicationContext, arrayOf(f.absolutePath), arrayOf(MIME)) { _, uri ->
            if (uri != null) out = uri.toString()
            latch.countDown()
        }
        try {
            latch.await(3, TimeUnit.SECONDS)
        } catch (_: InterruptedException) {
        }
        return out
    }
}

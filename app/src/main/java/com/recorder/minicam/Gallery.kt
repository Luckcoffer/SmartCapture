package com.recorder.minicam

import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.provider.MediaStore
import java.io.File
import java.io.InputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * 把录制好的 mp4 发布到系统相册。
 * - Android 10+（API 29+）：MediaStore 写入 Movies/MiniCam，不需要存储权限；IS_PENDING 事务，失败删条目回滚。
 * - Android 8/9（API 24–28）：写公共 Movies/MiniCam 目录后 MediaScanner 扫描，需要 WRITE_EXTERNAL_STORAGE。
 * 只写不读别人的相册，因此不申请 READ_MEDIA_VIDEO。
 */
object Gallery {
    const val ALBUM = "MiniCam"
    const val MIME = "video/mp4"

    data class Result(
        val saved: Boolean,
        val uri: String,
        val displayName: String,
        val relativePath: String,
        val error: String
    )

    fun relativeDir(): String = "${Environment.DIRECTORY_MOVIES}/$ALBUM"

    fun hasWritePermission(ctx: Context): Boolean =
        Build.VERSION.SDK_INT >= 29 ||
            ctx.checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

    /** 相册里是否已有同名条目，返回其 content:// Uri */
    fun findExisting(ctx: Context, displayName: String): String? {
        if (Build.VERSION.SDK_INT < 29) {
            val f = File(publicDir(), displayName)
            return if (f.isFile && f.length() > 0) scanFile(ctx, f) else null
        }
        return try {
            val resolver = ctx.contentResolver
            val collection = MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            resolver.query(
                collection,
                arrayOf(MediaStore.Video.Media._ID),
                "${MediaStore.Video.Media.RELATIVE_PATH}=? AND ${MediaStore.Video.Media.DISPLAY_NAME}=?",
                arrayOf(relativeDir() + "/", displayName),
                null
            )?.use { c ->
                if (c.moveToFirst()) ContentUris.withAppendedId(collection, c.getLong(0)).toString() else null
            }
        } catch (e: Exception) {
            null
        }
    }

    fun save(ctx: Context, src: File, displayName: String): Result {
        val rel = relativeDir()
        val path = "$rel/$displayName"
        if (!src.isFile || src.length() <= 0) return Result(false, "", displayName, path, "SOURCE_MISSING")
        if (!hasWritePermission(ctx)) return Result(false, "", displayName, path, "PERMISSION_DENIED")
        // 复制前检查剩余空间：至少留 1.2 倍文件大小
        val free = try {
            StatFs(src.parentFile?.absolutePath ?: ctx.filesDir.absolutePath).availableBytes
        } catch (e: Exception) {
            -1L
        }
        if (free in 1 until (src.length() * 6 / 5)) return Result(false, "", displayName, path, "NO_SPACE")
        // 相册里已有同名文件：直接视为已保存，不产生第二份
        findExisting(ctx, displayName)?.let { uri -> return Result(true, uri, displayName, path, "") }
        return if (Build.VERSION.SDK_INT >= 29) saveModern(ctx, src, displayName, rel)
        else saveLegacy(ctx, src, displayName, rel)
    }

    /**
     * 删除相册里的同名副本（只动本应用存进 Movies/MiniCam 的那份）。
     * 返回 true = 已删除或本来就没有；false = 删不掉（例如 Android 8/9 没给存储权限、系统拒绝）。
     */
    fun delete(ctx: Context, uriHint: String, displayName: String): Boolean {
        if (Build.VERSION.SDK_INT >= 29) {
            val first = uriHint.takeIf { it.isNotEmpty() } ?: findExisting(ctx, displayName) ?: return true
            return try {
                val n = ctx.contentResolver.delete(Uri.parse(first), null, null)
                if (n > 0) true else deleteByName(ctx, displayName)
            } catch (e: Exception) {
                // uriHint 可能过期（比如工作副本清理后重建过）：按名字再找一次
                deleteByName(ctx, displayName)
            }
        }
        // Android 8/9：公共目录里的文件，删除需要 WRITE_EXTERNAL_STORAGE
        val f = File(publicDir(), displayName)
        if (!f.exists()) return true
        if (!hasWritePermission(ctx)) return false
        return try {
            val ok = f.delete()
            try {
                if (uriHint.isNotEmpty()) ctx.contentResolver.delete(Uri.parse(uriHint), null, null)
            } catch (_: Exception) {
            }
            if (ok) {
                try {
                    MediaScannerConnection.scanFile(ctx.applicationContext, arrayOf(f.absolutePath), arrayOf(MIME), null)
                } catch (_: Exception) {
                }
            }
            ok || !f.exists()
        } catch (e: Exception) {
            false
        }
    }

    private fun deleteByName(ctx: Context, displayName: String): Boolean = try {
        val uri = findExisting(ctx, displayName) ?: return true
        val n = ctx.contentResolver.delete(Uri.parse(uri), null, null)
        n > 0 || findExisting(ctx, displayName) == null
    } catch (e: Exception) {
        false
    }

    /** 工作副本被清理后，回退读相册里的那份（/v1/file 用） */
    fun open(ctx: Context, uri: String): InputStream? = try {
        ctx.contentResolver.openInputStream(Uri.parse(uri))
    } catch (e: Exception) {
        null
    }

    private fun publicDir(): File =
        File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MOVIES), ALBUM)

    private fun saveModern(ctx: Context, src: File, displayName: String, rel: String): Result {
        val resolver = ctx.contentResolver
        val collection = MediaStore.Video.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val values = ContentValues().apply {
            put(MediaStore.Video.Media.DISPLAY_NAME, displayName)
            put(MediaStore.Video.Media.MIME_TYPE, MIME)
            put(MediaStore.Video.Media.RELATIVE_PATH, rel)
            put(MediaStore.Video.Media.IS_PENDING, 1)
        }
        val uri = try {
            resolver.insert(collection, values)
        } catch (e: Exception) {
            null
        } ?: return Result(false, "", displayName, "$rel/$displayName", "MEDIASTORE_INSERT_FAILED")
        return try {
            val out = resolver.openOutputStream(uri) ?: throw IllegalStateException("OPEN_OUTPUT_FAILED")
            out.use { o -> src.inputStream().use { i -> i.copyTo(o, 1 shl 16) } }
            val done = ContentValues().apply { put(MediaStore.Video.Media.IS_PENDING, 0) }
            resolver.update(uri, done, null, null)
            Result(true, uri.toString(), displayName, "$rel/$displayName", "")
        } catch (e: Exception) {
            try {
                resolver.delete(uri, null, null)
            } catch (_: Exception) {
            }
            Result(false, "", displayName, "$rel/$displayName", e.message ?: e.javaClass.simpleName)
        }
    }

    private fun saveLegacy(ctx: Context, src: File, displayName: String, rel: String): Result {
        return try {
            val dir = publicDir()
            if (!dir.exists() && !dir.mkdirs()) return Result(false, "", displayName, "$rel/$displayName", "MKDIR_FAILED")
            val dst = File(dir, displayName)
            src.copyTo(dst, overwrite = true)
            val uri = scanFile(ctx, dst)
            Result(true, uri, displayName, "$rel/$displayName", "")
        } catch (e: Exception) {
            Result(false, "", displayName, "$rel/$displayName", e.message ?: e.javaClass.simpleName)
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

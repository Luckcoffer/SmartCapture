package com.recorder.minicamcontrol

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
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * 把控制端拉取并校验通过的 mp4 存进系统相册（专辑 Movies/MiniCamControl）。
 * - Android 10+：MediaStore 写入，不需要存储权限；IS_PENDING 事务，失败删条目回滚。
 * - Android 8/9：写公共 Movies/MiniCamControl 目录 + MediaScanner 扫描，需要 WRITE_EXTERNAL_STORAGE。
 * 只写不读，不申请 READ_MEDIA_VIDEO。
 */
object Gallery {
    const val ALBUM = "MiniCamControl"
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

    /** 把本地文件复制进相册；同名已在相册时直接返回已有的 Uri，不产生第二份 */
    fun save(ctx: Context, src: File, displayName: String): Result {
        val rel = relativeDir()
        val path = "$rel/$displayName"
        if (!src.isFile || src.length() <= 0) return Result(false, "", displayName, path, "SOURCE_MISSING")
        if (!hasWritePermission(ctx)) return Result(false, "", displayName, path, "PERMISSION_DENIED")
        val free = try {
            StatFs(src.parentFile?.absolutePath ?: ctx.filesDir.absolutePath).availableBytes
        } catch (e: Exception) {
            -1L
        }
        if (free in 1 until (src.length() * 6 / 5)) return Result(false, "", displayName, path, "NO_SPACE")
        findExisting(ctx, displayName)?.let { uri -> return Result(true, uri, displayName, path, "") }
        return if (Build.VERSION.SDK_INT >= 29) saveModern(ctx, src, displayName, rel)
        else saveLegacy(ctx, src, displayName, rel)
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

/** 相册错误码 → 中文原因 */
fun galleryErrCn(code: String): String = when (code) {
    "", "PENDING" -> ""
    "NO_SPACE" -> "存储空间不足"
    "PERMISSION_DENIED" -> "没有存储权限（Android 8/9 需在系统设置里允许存储）"
    "SOURCE_MISSING" -> "本地视频文件不存在，需要重新拉片"
    "MEDIASTORE_INSERT_FAILED" -> "系统相册拒绝写入"
    "OPEN_OUTPUT_FAILED" -> "无法写入相册文件"
    "NOT_DONE" -> "录制未成功，不会存相册"
    "MKDIR_FAILED" -> "无法创建相册目录"
    else -> code
}

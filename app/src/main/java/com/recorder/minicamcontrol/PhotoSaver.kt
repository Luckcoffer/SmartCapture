package com.recorder.minicamcontrol

import android.content.ContentUris
import android.content.ContentValues
import android.content.Context
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * 把控制端看过的拍摄端照片存一份到本机相册（Pictures/MiniCamControl）。
 * - Android 10+：MediaStore 写入，不需要存储权限；IS_PENDING 事务，失败删条目回滚。
 * - Android 8/9：写公共 Pictures/MiniCamControl 目录 + MediaScanner 扫描，需要 WRITE_EXTERNAL_STORAGE。
 * 只写不读，不申请读取图片权限。
 */
object PhotoSaver {
    const val ALBUM = "MiniCamControl"
    const val MIME = "image/jpeg"

    data class Result(val ok: Boolean, val message: String, val already: Boolean = false)

    fun relativeDir(): String = "${Environment.DIRECTORY_PICTURES}/$ALBUM"

    fun hasWritePermission(ctx: Context): Boolean =
        Build.VERSION.SDK_INT >= 29 ||
            ctx.checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

    private fun publicDir(): File =
        File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_PICTURES), ALBUM)

    fun findExisting(ctx: Context, displayName: String): String? {
        if (Build.VERSION.SDK_INT < 29) {
            val f = File(publicDir(), displayName)
            return if (f.isFile && f.length() > 0) Uri.fromFile(f).toString() else null
        }
        return try {
            val resolver = ctx.contentResolver
            val collection = MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
            resolver.query(
                collection,
                arrayOf(MediaStore.Images.Media._ID),
                "${MediaStore.Images.Media.RELATIVE_PATH}=? AND ${MediaStore.Images.Media.DISPLAY_NAME}=?",
                arrayOf("${relativeDir()}/", displayName),
                null
            )?.use { c ->
                if (c.moveToFirst()) ContentUris.withAppendedId(collection, c.getLong(0)).toString() else null
            }
        } catch (e: Exception) {
            null
        }
    }

    /** 保存 JPEG 字节到本机相册；同名照片已经存过就不再重复存第二份 */
    fun save(ctx: Context, displayName: String, jpeg: ByteArray): Result {
        if (jpeg.isEmpty()) return Result(false, "照片内容是空的")
        if (!hasWritePermission(ctx)) return Result(false, "系统需要存储权限（Android 8/9 请在系统设置里允许）")
        val name = if (displayName.lowercase().endsWith(".jpg")) displayName else "$displayName.jpg"
        if (findExisting(ctx, name) != null) return Result(true, "相册里已经有了（$name）", already = true)
        return if (Build.VERSION.SDK_INT >= 29) saveModern(ctx, name, jpeg) else saveLegacy(ctx, name, jpeg)
    }

    private fun saveModern(ctx: Context, displayName: String, jpeg: ByteArray): Result {
        val resolver = ctx.contentResolver
        val collection = MediaStore.Images.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val rel = relativeDir()
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, displayName)
            put(MediaStore.Images.Media.MIME_TYPE, MIME)
            put(MediaStore.Images.Media.RELATIVE_PATH, rel)
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val uri = try {
            resolver.insert(collection, values)
        } catch (e: Exception) {
            null
        } ?: return Result(false, "系统相册拒绝写入")
        return try {
            val out = resolver.openOutputStream(uri) ?: throw IllegalStateException("无法打开相册文件")
            out.use { it.write(jpeg) }
            val done = ContentValues().apply { put(MediaStore.Images.Media.IS_PENDING, 0) }
            resolver.update(uri, done, null, null)
            Result(true, "已存到本机相册（$rel/$displayName）")
        } catch (e: Exception) {
            try {
                resolver.delete(uri, null, null)
            } catch (_: Exception) {
            }
            Result(false, "写入相册失败：${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun saveLegacy(ctx: Context, displayName: String, jpeg: ByteArray): Result {
        return try {
            val dir = publicDir()
            if (!dir.exists() && !dir.mkdirs()) return Result(false, "无法创建相册目录")
            val dst = File(dir, displayName)
            dst.writeBytes(jpeg)
            scanFile(ctx, dst)
            Result(true, "已存到本机相册（${relativeDir()}/$displayName）")
        } catch (e: Exception) {
            Result(false, "写入相册失败：${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun scanFile(ctx: Context, f: File) {
        val latch = CountDownLatch(1)
        try {
            MediaScannerConnection.scanFile(ctx.applicationContext, arrayOf(f.absolutePath), arrayOf(MIME)) { _, _ ->
                latch.countDown()
            }
            latch.await(3, TimeUnit.SECONDS)
        } catch (_: Exception) {
        }
    }
}

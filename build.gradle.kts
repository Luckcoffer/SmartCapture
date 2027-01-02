// 根构建脚本：只声明插件版本，具体配置在 app/build.gradle.kts
plugins {
    alias(libs.plugins.android.application) apply false
}

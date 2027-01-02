plugins {
    alias(libs.plugins.android.application)
}

android {
    namespace = "com.recorder.minicamcontrol"
    compileSdk {
        version = release(37)
    }

    defaultConfig {
        applicationId = "com.recorder.minicamcontrol"
        minSdk = 24
        targetSdk = 37
        versionCode = 3
        versionName = "0.5.0"
    }

    buildTypes {
        release {
            optimization {
                enable = true
                packageScope = setOf("androidx.**", "kotlin.**", "kotlinx.**")
            }
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }
}

dependencies {
    // 控制端只用安卓框架自带 API（View / Canvas / HttpURLConnection / org.json）；
    // 仅额外引入 androidx.core 的 FileProvider，用于把下载到本机的片段安全地交给系统播放器播放
    implementation("androidx.core:core:1.13.1")
    // 扫二维码（纯 Java 解码器，不依赖网络）
    implementation("com.google.zxing:core:3.5.3")
}

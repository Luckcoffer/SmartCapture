plugins {
    alias(libs.plugins.android.application)
}

android {
    namespace = "com.recorder.minicam"
    compileSdk {
        version = release(37)
    }

    defaultConfig {
        applicationId = "com.recorder.minicam"
        minSdk = 24
        targetSdk = 37
        versionCode = 5
        versionName = "0.7.0"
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
    // 拍摄端实际用到的依赖：CameraX 1.3.4 + core-ktx + activity-ktx
    val cameraX = "1.3.4"
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.0")
    implementation("androidx.camera:camera-core:$cameraX")
    implementation("androidx.camera:camera-camera2:$cameraX")
    implementation("androidx.camera:camera-lifecycle:$cameraX")
    implementation("androidx.camera:camera-video:$cameraX")
    implementation("androidx.camera:camera-view:$cameraX")
    // 生成直连热点的二维码（纯 Java 编码器，不依赖网络）
    implementation("com.google.zxing:core:3.5.3")
}

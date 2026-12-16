# NanoTrack V2 商品跟踪与录像

从摄像头或本地视频中人工指定一个目标，跟踪器逐帧输出位置、跟踪分数和清晰度。仅支持单目标跟踪，无法判断商品类别。目标跟丢后进入 review，需重启后重新框选。

## 构建与测试

使用 C++17、CMake 3.16 或以上、OpenCV 4.9 至 4.x（包含 DNN、TrackerNano、HighGUI 和视频编解码支持）以及 OpenSSL Crypto 开发库。运行库需要在系统搜索路径内。录像和测试需要 MJPG 与 MP4V 编解码器。

在本目录执行以下命令。使用非标准 SDK 时可通过 OpenCV_DIR 和 OPENSSL_ROOT_DIR 指定依赖位置。

~~~sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --config Release
cd build
ctest -C Release --output-on-failure
./track demo --headless
./track 0
~~~

多配置生成器通常将程序放在 build/Release 下。Windows 用户如已有 SmartCaptureSDK 目录布局，可设置 SMARTCAPTURE_SDK 后执行 local.cmd build 和 local.cmd 0。脚本需要 cmake、ucrt64 和 runtime 三个子目录，包含 Ninja、MinGW、OpenCV、OpenSSL 和 Qt 运行库。

## 操作与输出

- 摄像头预览时左键拖框，松开开始跟踪。文件视频默认在首帧框选，按回车或空格确认。
- 离线处理示例为 ./track input.avi --roi 100 100 100 140 --threshold 0.6 --headless。ROI 参数依次为左上角 x、y、宽、高。
- 按 R 开始或停止双路无声录像，分别保存 raw.mp4 和 tracking.mp4。再次录制会加序号。按 S 保存跟踪中的原图，按 Q 或 Esc 结束。
- runs 下按启动时间分目录。frames.csv 从跟踪初始化开始记录。ex、ey 是相对画面宽高的归一化中心偏差，向右、向下为正。sharpness 为目标区域拉普拉斯方差，update_ms 仅计跟踪更新耗时。
- 首帧为 manual，后续候选为 candidate。跟踪失败、分数低于阈值或目标框越界后锁定 review，停止输出位置和偏差。
- 测试覆盖 50 帧横移、30 帧目标消失及双路录像分段回读。实体相机需要另外实测。

## 权重

两份 ONNX 来自 [SiamTrackers 的 NanoTrack V2](https://github.com/HonglinChu/SiamTrackers/tree/248663fde6bf7c40190cf10ee396d5662919ecd3/NanoTrack/models/nanotrackv2)。配置时验证 SHA-256，运行时校验模型内容。

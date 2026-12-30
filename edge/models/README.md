# 部署模型

运行时使用下列两份 ONNX，均由 OpenCV 加载。权重和训练数据沿用各自上游许可，分发或商用前请核对。训练与评估见 [training](../../training/README.md)。

| 文件 | 来源 | SHA-256 |
|---|---|---|
| carton.onnx | 基于 Ultralytics YOLOv8n 微调，单类 product_box，输入 224×224 | 9c7ab86c9485422ffea00d83a526435ce8a9cf346679ec35ed74d7f0d4670f3d |
| vit.onnx | SmartCapture feature/chl-qa-and-bridge，Git blob 99dd08d18b9c35082d30f6f6616d4578b1709430 | 2990f0b7cd44d92afa48cd97db6de7be113fc1d9594fddb74e2725c10478e91d |

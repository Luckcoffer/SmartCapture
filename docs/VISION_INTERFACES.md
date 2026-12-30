# SmartCapture 视觉接口对接指南 · vision.v1

适用于 K40 Pro 上的双机接收程序和 USB 电脑摄像头调试程序。视觉组维护观测，调度组校验技能和动作回执，ESP32 负责设备控制，剪辑组按原片时间轴取段。本文中阈值为联调初值，按实测标定。没有修改模型权重、MiniCam 通信协议或机械臂固件。

## 1 启动与连接

在已配对并装好 Termux、OpenCV、模型及 ~/minicam/minicam_lib.py 的 K40 Pro 上使用。由电脑在 仓库根目录运行部署命令。两种运行方式任选其一，不能同时占用 8091。

~~~powershell
python host/phone_runner.py --yolo deploy
# 电脑提供摄像头，手机推理，电脑显示。Q 退出，R 重锁并更新会话
python host/webcam_to_k40.py --seconds 60 --task-id T001 --camera-id PC --target-id BOX01
~~~

真实双机在计算手机的 Termux 运行以下命令。将示例 IP 换成拍摄手机地址。拍摄手机保持 MiniCam 前台，计算端沿用 FrameFeed 对 GET /v1/preview.jpg 返回的 JPEG 和 X-Frame-* 去重、旋转、计时。

~~~bash
bash ~/filming_robot_yolo/detect.sh 192.168.1.101 --port 8765 --task-id T001 --camera-id A --target-id BOX01
~~~

默认任务 live、相机 CAM_A、目标 BOX_01。正式验收每轮显式指定不同任务编号。标识符限 1～48 个 ASCII 字母、数字、下划线、点或连字符。两条启动命令都可追加 --esp32 192.168.1.103:9000，地址换成控制板实际私网单播地址。省略时不发送。USB 调试时也是手机向 ESP32 发包，手机与板需网络互通。

## 2 VLA / Agent 组

HTTP 根地址 http://127.0.0.1:8091 。只监听本机，电脑调试脚本会用 ADB 转发。8093 保留给旧调试窗口，响应为标注 JPEG 和 X-Result，电脑转发端口 18093。不要把调试端口直接暴露到局域网。

| 方法和路径 | 用途 |
|---|---|
| GET /result.json | 最新观测。无数据时也返回 HTTP 200，state=waiting |
| GET /frame.jpg | 最新带框预览 |
| GET /raw.jpg | 校正方向、未画框的预览 JPEG，经过重新编码，不能当录像原片 |
| GET /reference.jpg | 当前会话首张通过身份与基本质量检查的预览，尚未建立时 404 |
| GET /observation/{id} | 发布时的历史 JSON，historical=true，只用于复盘 |
| GET /observation/{id}/raw.jpg | 与观测编号绑定的无标注图 |
| GET /observation/{id}/frame.jpg | 与观测编号绑定的标注图 |
| POST /vision/reset | 换商品、重置身份模板和观测缓存 |
| POST /vision/observe | 等待请求之后的更新观测，超时 408 |

先取 JSON，再用 observation_id 取图。直接分两次请求最新接口可能跨帧。历史缓存最近 16 帧，过期或重置后返回 404，需重新观测。reference_id 是参照图的观测编号。参照图独立保留到换会话，调度组应自行归档证据。结果年龄达到 250 ms 后撤销就绪，达到 1 秒后回到 waiting。断流可提前进入 waiting。处理新 session_id 时废弃旧动作依据，重新确认目标。相机重连、画面方向或尺寸改变等可能导致会话重建。

### 观测字段

拍摄面角点、姿态角、坐标系和标定步骤见[拍摄面姿态说明](FACE_POSE.md)。HTTP 和调试日志保留原字段，并提供与 UDP v2 一致的五个测量值。UDP v1 数据包保持原格式。

| 字段 | 类型和含义 |
|---|---|
| schema_version, task_id, session_id, camera_id, target_id | 字符串。target_id 由调度指定，不能证明实物身份 |
| observation_id, reference_id | 观测编号、参照图编号，未建立时为 null |
| seq, epoch_ms, mono_ms | 源帧序号、拍摄端墙钟毫秒、拍摄端单调毫秒。不同设备单调时钟不能直接相减 |
| result_age_ms, frame_age_ms, fetch_ms, inference_ms | 估计总帧龄、接收时帧龄、取帧耗时、处理耗时，单位 ms。源帧龄缺失时总帧龄仅含本地用时 |
| width, height, rotation | 校正后宽高与已应用的顺时针角度 |
| bbox, center_px, center_norm | [x,y,w,h]、像素中心、按宽高归一化的中心，坐标原点为左上角 |
| dx_px, dy_px, dx, dy | 中心减画面中心。右正下正，dx=dx_px/width，dy=dy_px/height，即个人分工中的 ex、ey |
| Roll、Pitch、Yaw | 拍摄面到校正后相机坐标系的横滚、俯仰和偏航，单位 °。与 roll_deg、pitch_deg、yaw_deg 一一对应 |
| pose_valid、pose_reason | 姿态是否可用及无效原因。无效时三角度均为 null，位置仍可有效 |
| face_corners_px、normal_cam | 同一候选面左上、右上、右下、左下的像素坐标，以及指向盒外的相机系单位法向量 |
| area_ratio | 框面积除以画面面积，不能直接换算距离 |
| visible, clipped, in_center_60 | 有框、触边、中心落在宽高各 60% 中央区，即 abs(dx)、abs(dy) 均不超过 0.30 |
| state, tracking_state, confidence | 保留原状态及别名。分数含义随检测、跟踪或光流来源而变化，不是统一概率 |
| identity_state, identity_score | confirmed、uncertain、lost。外观分数仅在可用时提供。confirmed 是算法估计，未做商品库身份认证 |
| laplacian_var, stable_ms | 清晰度与连续通过构图质量检查的时长。间隔超过 250 ms 重新计时 |
| ready_to_record, reject_reason, action_hint | 视觉就绪、拒绝原因数组、规则提示。不能替代动作回执和录制授权 |

位置基准为整个商品检测框中心相对画面中心，角度基准为当前候选拍摄面相对相机。X 向右，Y 向下，Z 沿光轴向前。旋转顺序用矩阵表示为 `Rz(Roll) Ry(Yaw) Rx(Pitch)`。单轴变化时，顺时针横滚、下沿远离镜头、右沿靠近镜头分别对应三个正角。首帧、地面和机械臂基座都不作为角度零点。`tilt_deg` 仅用于二维预览。

未检测到商品时偏差和框为 null。外观相似度至少 0.60、置信分数至少 0.50、锁定状态可靠且已建立参照才可能确认。就绪还要求底层跟踪稳定、没有贴边、居中、清晰度至少 20、面积占比至少 1.2%、连续质量通过至少 300 ms，并满足帧龄条件。小框仍能跟踪但不一定可拍。

拒绝码包括 TARGET_LOST、IDENTITY_UNCERTAIN、NO_REFERENCE、LOW_CONFIDENCE、CLIPPED、OFF_CENTER、BLURRED、TOO_SMALL、UNSTABLE、FRAME_STALE、TIME_UNVERIFIED、CAMERA_OFFLINE。等待和请求失败都不得沿用上次偏差。

### 调用示例

POST 使用 application/json，最大 4096 字节。换商品时调用 reset，返回 202，实际重置在下一帧处理前执行。最近 128 个 task_id 与 request_id 组合幂等，同一请求更换目标返回 409。observe 为读操作，每次等待新帧，建议每次使用新请求号。

~~~python
import requests
base = "http://127.0.0.1:8091"
target = {"task_id":"T001", "target_id":"BOX02"}
r = requests.post(base+"/vision/reset", json=dict(target, request_id="R1"), timeout=2)
r.raise_for_status()
# 调度组独立核对真实 arrived 后才执行下面的重新观测
r = requests.post(base+"/vision/observe", json=dict(target, request_id="R2",
    action_id="MOVE003", viewpoint_id="P1", require_new_frame=True), timeout=2)
r.raise_for_status()
obs = r.json()
photo = requests.get(base+"/observation/"+obs["observation_id"]+"/raw.jpg",timeout=1)
photo.raise_for_status()
~~~

observe 始终要求新帧，跳过第一张可能在途的画面，再要求 seq 和 mono_ms 同时递增且估算采集时间晚于请求。等待 1.2 秒。参数错误 400，任务或会话冲突 409，无符合要求的新帧 408。action_id 和 viewpoint_id 仅回显，视觉服务不生成或认证 arrived。时间估算有误差，严格验收还需核对采集时钟或拍摄端触发凭证。HTTP 200 也可能是目标丢失，请检查身份、就绪和拒绝码。

调度建议顺序为 observe → 校验获准机位 → move_to_viewpoint → 等待真实 arrived → observe → 判断是否仍为原目标并比较偏差 → record_clip 或 capture → 校验文件并回读 → finish。accepted 只代表收到。移动超时、机位无效、身份未确认时不得继续拍摄。桌面跟拍不伪造到位回执。保存模型版本、指令、观测、建议、动作和设备回执。

## 3 ESP32 控制组

两种启动入口都支持 `--esp32 IP:端口`。默认使用 `--feedback-version 1`，只需位置的旧程序可以继续使用。开启 --esp32 后，每个处理完成的新帧最多发一个 UTF-8 JSON UDP 数据报。无握手、无重传、不保证顺序，不含关节角或电机命令。以下示例只用于测试解析。

~~~json
{"type":"vision_feedback","version":1,"task_id":"T001","session_id":"s1","target_id":"BOX01","seq":126,"observation_id":"s1-7","dx":0.03125,"dy":-0.041667,"area_ratio":0.125,"visible":true,"identity_ok":true,"confidence":0.93,"clipped":false,"valid":true,"age_ms":45}
~~~

### UDP v2 五个测量值

使用 `--esp32 192.168.1.103:9000 --feedback-version 2`，地址替换为实际接收端。相机标定和比例来源见[拍摄面姿态说明](FACE_POSE.md)。v2 包含 v1 的字段并将 version 设为 2，新增 `Roll`、`Pitch`、`Yaw`、`pose_valid`，字段名区分大小写。下列数值只用于说明格式。

~~~json
{"type":"vision_feedback","version":2,"task_id":"T001","session_id":"s1","target_id":"BOX01","seq":126,"observation_id":"s1-7","dx":0.03125,"dy":-0.041667,"Roll":-0.7,"Pitch":4.6,"Yaw":2.0,"area_ratio":0.125,"visible":true,"identity_ok":true,"confidence":0.93,"clipped":false,"valid":true,"pose_valid":true,"age_ms":45}
~~~

| valid | pose_valid | 接收端可用的测量值 |
|---|---|---|
| true | true | 五个量均可读，角度以度为单位 |
| true | false | 只使用 dx、dy。缺少标定、四角不全或姿态有歧义时，角度为 null |
| false | false | 五个量均为 null，不沿用上一帧 |

零表示测量值恰好为零。不要把 null 转成零，也不要直接把视觉角度作为目标关节角。机械臂环绕时，目标机位本身可能要求非零角度。

控制端核对来源、任务、目标和授权会话，按 seq 去重并丢弃乱序。valid 要求目标可见、身份确认、有参照、未触边、帧龄已知且小于 250 ms。无效时 dx、dy 均为 null。valid 与拍摄就绪用途不同，偏离中心时仍可有有效反馈。age_ms 估算到手机发包前，不含 Wi-Fi 和接收端排队时间。

断流时可能没有任何数据包。ESP32 必须独立设置本地接收超时，失联或无效时停止沿用旧误差。只在明确授权的视觉反馈模式下使用，先做不驱动电机的数据联调。控制组自行负责相机坐标标定、运动学、限位、急停及动作回执。当前 UDP 不含认证，使用隔离的可信网络。视觉服务不发送运动授权。

## 4 剪辑组

运行既有 produce 流程后，读取 runs/yolo/<task_id>/contract_<task_id>.json 的 edit_manifest。保留 V1.1 原字段和既有选段结果，新增每条素材的 usable_intervals 数组。父项提供 clip_id、face、source_file、selection_reason，顶层提供 task_id。片段示例为节选。

~~~json
{"clip_id":"T001_clip01_front","face":"front","source_file":"front_raw.mp4","usable_intervals":[{"start_s":1.2,"end_s":3.5,"duration_s":2.3,"center_ratio":1.0,"mean_sharpness":326.5,"mean_confidence":0.88}]}
~~~

区间按原视频帧号和 FPS 计算，左闭右开。连续至少 2 秒可见、居中、不贴边、达到 produce 的 clear_threshold，相邻归一化中心距离不超过 0.035。帧号断开或不合格则切段。空数组表示没有合格候选，不应当作验收通过。可变帧率素材需核对实际时间戳。正侧面标签沿用输入角色，商标可读性、侧面纹理及同一商品仍需复核。候选区间不自动替换旧剪辑器选段，也不改变 QA 通过标准。

## 5 联调验证

在项目根目录把队友 minicam_lib.py 所在目录加入 PYTHONPATH 后执行 python tests/test_vision_api.py 和 python tests/test_observations.py。前者检查双模式和旧显示通道，后者用本机回环检查新帧、超时、UDP v1/v2、重置、历史图像及区间分割。运行 python tests/test_face_pose.py 检查角度方向和四角点解算。还需真实设备验证旋转方向、断连停止、动作到位后新帧及原片回读。评测居中率使用人工复核的真实可见帧作分母。

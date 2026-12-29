# 跟拍通信协议 v1：UDP 9876 `servo_delta`

状态：**冻结 v1（2026-12-26）**。来源：`feature/chl-qa-and-bridge` 提交 `c5c84e5` 的
`03_filming_robot_qa_studio/specs/W2_Dual_Device_Compatibility_and_Comm_Spec.md` 第三节。

本文件只规定**通信层**：计算端控制程序 → ESP32。PWM、舵机、机械限位、标定、运动控制由驱动同学负责。

## 方向与端口

- 发送方：计算端控制程序（Termux Python / 上层控制）**单发送端**。
- 接收方：ESP32，**监听 UDP 9876**。
- 最多 30 条/秒，每帧一条单行 JSON；UDP 不重传、无认证，只用于可信局域网。
- 心跳/发现仍走 UDP 8766，HTTP 状态仍走 8080，和本协议互不替代。
- 视觉服务不直接向 ESP 发本协议；视觉只输出测量值，由控制程序换算后发 `servo_delta`。
- 视觉反馈 v2 另有独立接收口 UDP 9000（`vision_feedback`，见 ESP README）；它属于测量/姿态通道，不属于本协议，也不得替代 `servo_delta`。

## 报文

```json
{"msg_type":"servo_delta","seq":108,"ts_ms":1797571330,
 "dx_norm":-0.082,"dy_norm":0.015,
 "yaw_delta_deg":1.48,"pitch_delta_deg":0.0,
 "in_box60":true,"conf":0.93,"state":"TRACKING"}
```

| 字段 | 类型 | 含义 |
|---|---|---|
| `msg_type` | string | 固定 `"servo_delta"` |
| `seq` | int | 每包递增；接收端丢重复/乱序（3 秒内） |
| `ts_ms` | int | 计算端时间戳（ms）；不同设备时钟不可直接相减 |
| `dx_norm` | number | 目标中心相对画面中心的水平偏差，右正；归一化 |
| `dy_norm` | number | 垂直偏差，下正；归一化 |
| `yaw_delta_deg` | number | 本次控制周期左右轴小角度增量（不是绝对角） |
| `pitch_delta_deg` | number | 本次控制周期上下轴小角度增量（不是绝对角） |
| `in_box60` | bool | 目标中心是否在中央宽高各 60% 区域 |
| `conf` | number | 视觉置信度（来源不同含义不同，非统一概率） |
| `state` | string | `TRACKING` 才追；`OCCLUDED_HOLD`/`NO_TARGET`/`STALE` 等保持不动 |

## 接收端行为（ESP 当前实现）

- `state != "TRACKING"`：`holding=true`，不更新目标角；
- `state == "TRACKING"`：`yaw_delta_deg`/`pitch_delta_deg` 每包限制在 ±2°，累加到目标角，pan 夹在 ±30°、tilt ±15°（阈值在 Kconfig 可改）；这些累加/限幅目前是通信验证占位，驱动层可接管；
- 同一/旧 `seq`（3 秒内）丢弃；3 秒后允许控制端重启 seq；
- 超过 300 ms 没收到新的 `TRACKING` 包 → `holding=true`、`last_state=TIMEOUT_HOLD`；
- 查询：`GET http://<ESP-IP>:8080/api/servo`（`mode=receive_only`；PWM 不在此实现）。

## 变更规则

任何字段/端口/语义改动：先升级版本（如 `v2`），同时改视觉/控制/ESP/驱动四方并更新本文件，不能单方面加字段或改字段名。

# 双机通信机械臂 · PID 控制与核心算法技术手册

> 本手册系统梳理了本仓库全部 **闭环控制（PID / 滤波 / 迟滞死区 / 斜率限幅 / 五轴分配）**、**平滑轨迹规划与限位防撞**、**视觉检测与防误检跟踪**、**手动框选识别**、**3D 位姿与多拍测深** 算法原理、数学公式、当前实机已标定参数及现场调参指南。
>
> 配套操作与故障排查命令见同目录：[命令行操作手册.md](命令行操作手册.md)。

---

## 一、系统闭环控制架构总览

```text
┌───────────────────┐   JPEG/HTTP 8765    ┌─────────────────────────────────────────┐
│ 拍摄手机 MiniCam  │ ──────────────────▶ │  计算端 Redmi K40 Pro (edge/)           │
│ 10.220.165.26     │                     │  1. YOLOv8n + 彩色盒 + 4重防误检人      │
└───────────────────┘                     │  2. VitTrack + 双向LK光流 + 滞回滤波    │
                                          │  3. 手动框选(5s/动即消) + 3D面位姿PnP   │
                                          └──────────────────┬──────────────────────┘
                                                             │ UDP 9876 (vision_feedback v2)
                                                             │ dx, dy ∈ [-0.5, +0.5], visible, valid
┌───────────────────┐   HTTP/UDP 指挥     ┌──────────────────▼──────────────────────┐
│ 本机工作台 PC     │ ◀─────────────────▶ │  ESP32 五轴控制器 (esp32_udp_arm.py)    │
│ 127.0.0.1:8899    │  move_pose/tracking │  1. 自适应双速 EMA 低通滤波             │
│ • 原子平滑轨迹    │  read_state/limits  │  2. 施密特迟滞双死区 + 软死区去阶跃     │
│ • 居中自动录导流  │                     │  3. PD 伺服 + 过冲拦截 + 斜率限幅       │
│ • 多视角三角测深  │                     │  4. 三关节俯仰分配 + 饱和残差前馈       │
└───────────────────┘                     │  5. 2x重叠速度融合 + 原子串口批发送     │
                                          └──────────────────┬──────────────────────┘
                                                             │ UART2 115200 (#00xPxxxxTtttt!)
                                                             ▼
                                                   0~4 号总线舵机本体
```

**涉及核心源码文件：**
- 底层控制与逆运动学：`仓库/SmartCapture/esp32/esp32_udp_arm.py`
- 轨迹规划、换面、探边、居中状态机：`workbench/workbench_server.py`
- 目标检测、防误检、外观锁与滞回跟踪：`仓库/SmartCapture/edge/yolo_vit.py`
- 手动框选多目标识别与 5s/动即消：`仓库/SmartCapture/edge/roi_marked_detector.py`
- 3D 平面法向与欧拉角估计：`仓库/SmartCapture/edge/face_pose.py`
- 运动学基线 + 多视角三角测深：`仓库/SmartCapture/edge/multiview_depth.py`

---

## 二、机械臂坐标系、极性标定与正/逆运动学

### 2.1 硬件物理参数与 PWM-角度映射

总线舵机脉宽区间为 $[500, 2500]\,\mu\text{s}$，中位为 $1500\,\mu\text{s}$：
- **0～3 号及 5 号轴（270° 位置模式）**：
  $$\text{US\_PER\_DEG} = \frac{2000}{270} \approx 7.4074\,\mu\text{s}/^\circ$$
  $$\text{pwm} = \text{round}(1500 + \theta \cdot \text{US\_PER\_DEG}), \qquad \theta = \frac{\text{pwm} - 1500}{\text{US\_PER\_DEG}}$$
- **4 号滚转轴（工作台 360° 满量程映射）**：
  - 位置模式（`#004PMOD1!`）：软限位已全开至 $[500, 2500]\,\mu\text{s}$，按 $-180^\circ \sim +180^\circ$ 线性映射 $\text{pwm} = 1500 + \frac{\theta}{180}\cdot 1000$。
  - 连续滚转模式（`#004PMOD5!`）：`pwm > 1500` 持续左旋、`pwm < 1500` 持续右旋、`pwm = 1500` 停止。

### 2.2 实机照片标定的各轴方向极性与默认安全限位

| 轴号 | 名称 | PWM 增大物理动作 | 图像画面效果 | 方向常数 | 默认软限位 (us) |
|---:|---|---|---|---|---|
| **0** | 底座 Yaw | 镜头向**左**转 | 画面物体向**右**移 | `YAW_DIR = -1` | `[620, 2380]` |
| **1** | 大臂 Shoulder | 大臂向**后收/抬起** | 画面物体向**下**移 | `SHOULDER_PITCH_DIR = +1` | `[820, 2240]` |
| **2** | 小臂 Elbow | 小臂向**下压** | 画面物体向**上**移 | `ELBOW_PITCH_DIR = -1` | `[780, 2220]` |
| **3** | 腕部 Pitch | 手机向**上抬头** | 画面物体向**下**移 | `PITCH_DIR = +1` | `[720, 1850]` |
| **4** | 末端 Roll | 镜头绕光轴**逆时针滚转**（实测 $+10^\circ \to -8.1^\circ$） | 画面倾斜 | `CAM_YAW_ASSIST_RATIO = 0.0`（跟拍不乱扭） | `[500, 2500]` |
| **5** | 备用/夹爪 | 已物理拆除 | — | — | `[500, 2500]` |

> **视觉符号极性闭环校验**：
> - 目标在画面**右侧**（$d_x > 0$）→ 需镜头右转 → `yaw_d = VISION_YAW_SIGN * (+)` (`+1`) → 0 号脉宽变化 $\Delta\text{pwm}_0 = \text{YAW\_DIR} \cdot \text{yaw\_d} = (-1)\cdot(+) < 0$ → 0 号 PWM 减小 → 镜头右转 → 目标回到中心！
> - 目标在画面**下方**（$d_y > 0$）→ 需镜头低头 → `pitch_d = VISION_PITCH_SIGN * (+)` (`-1`) → 1 号 PWM 减小（前伸低头）、2 号 PWM 增大（下压）、3 号 PWM 减小（低头）→ 目标回到中心！

### 2.3 连杆几何与 4 轴解析逆运动学 (`solve_ik`)

连杆尺寸：$L_0 = 120\text{ mm}$（底座高），$L_1 = 130\text{ mm}$（大臂），$L_2 = 130\text{ mm}$（小臂），$L_3 = 200\text{ mm}$（末端至相机光心）。给定目标点 $(x, y, z)$（$y > 0$）与俯仰角 $\alpha$：
1. 底座偏航角与径向距：
   $$\theta_0 = \arctan\!\left(\frac{x}{y}\right), \qquad r = \sqrt{x^2 + y^2}$$
2. 扣除末端连杆后的腕关节等效坐标与斜距：
   $$y_{\text{eff}} = r - L_3 \cos\alpha, \qquad z_{\text{eff}} = z - L_0 - L_3 \sin\alpha, \qquad d = \sqrt{y_{\text{eff}}^2 + z_{\text{eff}}^2}$$
3. 余弦定理求解大臂角 $t_5$、小臂角 $t_4$、腕部角 $t_3$：
   $$\cos\beta = \frac{d^2 + L_1^2 - L_2^2}{2 L_1 d}, \qquad \cos\alpha_{\text{el}} = -\frac{d^2 - L_1^2 - L_2^2}{2 L_1 L_2}$$
   $$t_5 = \operatorname{sgn}(z_{\text{eff}})\arccos\!\left(\frac{y_{\text{eff}}}{d}\right) + \arccos(\cos\beta), \qquad t_4 = 180^\circ - \arccos(\cos\alpha_{\text{el}}), \qquad t_3 = \alpha - t_5 + t_4$$
4. 可达性检查：$0^\circ \le t_5 \le 180^\circ$，$-135^\circ \le t_4 \le 135^\circ$，$-90^\circ \le t_3 \le 90^\circ$。

### 2.4 正向运动学 (`forward_kinematics_cam_pose`，用于多拍测深)

由回读的真实脉宽 $\text{real\_pwm}[0..4]$ 计算各连杆仰角（$d_1=+81^\circ$ 对应大臂竖直后收，$d_3 \approx -65^\circ$ 对应镜头水平前视）：
$$\phi_{\text{sh}} = 90^\circ - \operatorname{clamp}(81^\circ - d_1, -30^\circ, 115^\circ), \qquad \phi_{\text{el}} = \phi_{\text{sh}} + (\text{ELBOW\_DIR}\cdot d_2 - 55^\circ), \qquad \phi_{\text{cam}} = d_3 + 65^\circ$$
$$r_{\text{mm}} = L_1\cos\phi_{\text{sh}} + L_2\cos\phi_{\text{el}} + L_3\cos\phi_{\text{cam}}, \qquad z_w = L_0 + L_1\sin\phi_{\text{sh}} + L_2\sin\phi_{\text{el}} + L_3\sin\phi_{\text{cam}}$$
$$x_w = -r_{\text{eff}}\sin\psi_0, \qquad y_w = r_{\text{eff}}\cos\psi_0, \qquad R_{wc} = R_z(\psi_{\text{cam}}) \cdot R_{\text{align}} \cdot R_x(\phi_{\text{cam}})$$
输出毫米级世界坐标相机光心 $t_i = [x_w, y_w, z_w]^T$ 与旋转矩阵 $R_{wc}$。

---

## 三、ESP32 视觉伺服 PID、滤波与防抖核心控制算法

> 源码位置：`仓库/SmartCapture/esp32/esp32_udp_arm.py` 中的 `on_vision()` 与 `track_step()`。

视觉端每帧发送归一化中心偏差 $d_x = \frac{c_x - W/2}{W} \in [-0.5, +0.5]$、$d_y = \frac{c_y - H/2}{H} \in [-0.5, +0.5]$。ESP32 依次执行 **6 级抗抖控制流水线**：

### 3.1 第 1 级：自适应双速 EMA 指数低通滤波

针对 YOLO/ViT 检出框存在 1~3 像素高频随机抖动的问题，采用双速指数移动平均：
$$\hat{d}_k = \hat{d}_{k-1} + \alpha(d_k)\cdot(d_k - \hat{d}_{k-1}), \qquad \alpha(d_k) = \begin{cases} \text{EMA\_ALPHA\_FAST} = 0.45, & |d_k| \ge 0.12 \\ \text{EMA\_ALPHA} = 0.25, & |d_k| < 0.12 \end{cases}$$
- **大偏差时（$|d| \ge 12\%$ 画面宽）**：快速响应，不拖尾。
- **小偏差稳态时（$|d| < 12\%$）**：强平滑滤波（等效截止频率低），把高频框抖动直接滤除在控制器之外。

### 3.2 第 2 级：施密特迟滞双死区 + 连续软死区 (`soft_db`)

若只设单一死区阈值，目标停在阈值边缘时会在“动/停”之间高频切换抖动。因此引入 **施密特触发器迟滞状态** `yaw_on / pitch_on`：
- 当前**静止**（`on == False`）：只有当 $|\hat{d}| > \text{DEADBAND\_ENTER} = 0.068$ 时才唤醒运动。
- 当前**运动中**（`on == True`）：持续平滑逼近中心，直到 $|\hat{d}| < \text{DEADBAND\_EXIT} = 0.042$ 才锁停！
- 运动期间执行**连续软死区减法**，消除跨过死区瞬间的阶跃冲击：
  $$d_{\text{eff}} = \operatorname{soft\_db}(\hat{d}, \delta_{\text{exit}}) = \begin{cases} \hat{d} - \delta_{\text{exit}}, & \hat{d} > \delta_{\text{exit}} \\ \hat{d} + \delta_{\text{exit}}, & \hat{d} < -\delta_{\text{exit}} \\ 0, & |\hat{d}| \le \delta_{\text{exit}} \end{cases}$$

### 3.3 第 3 级：视觉伺服 PD 控制律 + 反向过冲保护 + 斜率限幅

$$u_{\text{raw},y} = s_y \cdot \bigl(K_{P,\text{yaw}} \cdot d_{\text{eff},x} + K_{D,\text{yaw}} \cdot (\hat{d}_{x,k} - \hat{d}_{x,k-1})\bigr)$$
$$u_{\text{raw},p} = s_p \cdot \bigl(K_{P,\text{pitch}} \cdot d_{\text{eff},y} + K_{D,\text{pitch}} \cdot (\hat{d}_{y,k} - \hat{d}_{y,k-1})\bigr)$$

1. **反向过冲拦截**：若微分项过大导致 $u_{\text{raw}}$ 与比例项符号相反，强制置 $0$，防止反向抽搐。
2. **单步幅值限幅**：$u_{\text{clip}} = \operatorname{clamp}(u_{\text{raw}}, -\text{MAX\_VISION\_STEP}, +\text{MAX\_VISION\_STEP})$，当前 $\text{MAX\_VISION\_STEP} = 2.4^\circ$。
3. **加速度/斜率限幅（Slew-Rate Limiter）**：限制相邻两拍输出指令的最大变化量，使速度呈梯形/S 曲线平滑起停，彻底消除大手机框惯性甩动：
   $$u_k = u_{k-1} + \operatorname{clamp}(u_{\text{clip}} - u_{k-1},\; -\Delta u_{\max},\; +\Delta u_{\max})$$
   - 水平偏航斜率上限：`SLEW_YAW_MAX = 0.85°/拍`
   - 竖直俯仰斜率上限：`SLEW_PITCH_MAX = 0.75°/拍`

> **为什么当前将 $K_D$ 设为 `0.0`（纯 P + EMA + 斜率限幅 + 2×重叠插补）？**
> - 本系统相机推流 + YOLO 推理存在约 $120\text{–}160\text{ ms}$ 延迟，且边界框坐标是离散像素整数。
> - 实测发现非零 $K_D$ 会直接把 1~2 像素的检测框跳变微分放大成伺服高频抖动；而 **EMA 低通 + 斜率限幅 + 2× 重叠速度融合** 提供了无噪声的等效阻尼，实测稳态更安静、收敛无超调。
> - **为什么不使用 $I$（积分）项？** 舵机位置环本质上已经是**积分器**（每拍发增量 $\Delta\theta$ 累加到 `cur_pwm` 上），外环再用 P 控制就构成 **I 型系统**，对静止目标天然零稳态误差（死区内）；若再加外环积分器会产生双积分相位滞后，必然引起低频往复振荡！

### 3.4 第 4 级：2× 重叠速度融合节流 (`TRACK_MIN_MS` / `TRACK_MOVE_MS`)

- 发包最小节流间隔：`TRACK_MIN_MS = 110 ms`（约 9 Hz，与相机反馈延时匹配，防止在上一帧动作还没反映到画面前重复叠加指令导致极限环振荡）。
- 单次舵机插补耗时：`TRACK_MOVE_MS = 220 ms`（恰好为发包周期的 **2 倍**）。
- **物理效果**：上一条 220ms 运动才走到一半，下一条平滑更新的目标就无缝接力覆盖，总线舵机全程保持连续平滑速度曲线，**永不急刹再急启**！

### 3.5 第 5 级：三关节俯仰归一化分配与饱和残差前馈

历史抖动根因之一是 1/2/3 号俯仰权重之和为 $0.78 + 0.58 + 0.35 = 1.71$（纵向增益被暗中放大 1.71 倍！）。现已严格归一化为和等于 $1.00$，并保留限位饱和时的残差顺延机制：

| 关节 | 基础权重 | 限位饱和残差补偿 | 单拍限幅 | 设计意图 |
|---|---|---|---|---|
| **1 号大臂** | `PITCH_W_SH = 0.45` | — | $\pm 2.4^\circ$ | 承担主要大行程俯仰 |
| **2 号小臂** | `PITCH_W_EL = 0.33` | $+0.55 \cdot r_{\text{sh}}$ | $\pm 2.4^\circ$ | 协同补位，大臂触限位时自动接管 |
| **3 号腕部** | `PITCH_W_WR = 0.22` | $+0.25 \cdot (r_{\text{sh}} + r_{\text{el}})$ | `MAX_WRIST_STEP = 0.9°` | 柔和微调，防止甩动大手机框 |
| **总和** | **$1.00$** | — | — | **精准 1:1 增益，零纵向过放大** |

其中残差 $r_{\text{sh}} = \Delta\theta_{\text{sh,cmd}} - \Delta\theta_{\text{sh,actual}}$（未触限位时为 $0$）。

### 3.6 第 6 级：单次原子串口批处理 (`send_batch`) 与安全机制

- 同一拍内所有需要动作的关节指令拼成一条字符串 `#000PxxxxT0220!#001PxxxxT0220!#002PxxxxT0220!#003PxxxxT0220!` 一次性 `uart.write()` 发出，确保 0/1/2/3 号在**同一毫秒内同步起步**。
- **0ms 丢目标急停 & 550ms 看门狗**：收到 `valid=false` 或超过 `WATCHDOG_MS = 550 ms` 无有效跟拍包，立即发 `#000PDST!...#255PDST!` 急停，清空滤波器，并置 `need_resync = True`；下次恢复追踪前自动回读硬件电位器 `#00xPRAD!` 同步 `cur_pwm`，杜绝“目标位置与真实位置漂移后的猛冲”。
- **乱序防护**：同一 `session_id` 下拒绝 `seq <= last_seq`（回复 `stale_seq`）；静默超过 `SEQ_RESET_MS = 3000 ms` 或切换 `session_id` 自动重置序号。

### 3.7 当前 ESP32 控制参数总表

| 参数名 | 当前值 | 单位 | 作用 |
|---|---:|---|---|
| `EMA_ALPHA` / `EMA_ALPHA_FAST` | `0.22` / `0.36` | — | 小米 9 (240g 负载) 小/大偏差 EMA 低通平滑系数 |
| `DEADBAND_ENTER` / `DEADBAND_EXIT` | `0.076` / `0.048` | 画面比例 | 施密特迟滞进入/退出死区（防追逐手机余摆） |
| `DEADBAND_XY` | `0.042` | 画面比例 | 底层舵机硬死区保护 |
| `KP_YAW` / `KP_PITCH` | `7.8` / `7.2` | $^\circ/\text{norm}$ | 水平/竖直比例增益（适配小米 9 173g 惯量） |
| `KD_YAW` / `KD_PITCH` | `2.6` / `2.2` | $^\circ/\text{norm}$ | 微分速度阻尼（带反向过冲清零保护） |
| `REV_COOLDOWN_MS` / `REV_OVERRIDE_ERR` | `480` / `0.16` | ms / 比例 | 小米 9 反转惯性刹车冷却窗口（480ms 内禁小误差反抽） |
| `MAX_VISION_STEP` / `MAX_WRIST_STEP` | `1.8` / `0.9` | $^\circ$/拍 | 全轴/腕部单拍最大步幅 |
| `SLEW_YAW_MAX` / `SLEW_PITCH_MAX` | `0.55` / `0.50` | $^\circ$/拍 | 水平/竖直输出加速度斜率上限 |
| `TRACK_MIN_MS` / `TRACK_MOVE_MS` | `165` / `340` | ms | 指令节流周期 / 2×重叠黏性阻尼插补时长 |
| `PITCH_W_SH / EL / WR` | `0.45 / 0.33 / 0.22` | — | 1/2/3 号俯仰分配权重（和=1.0） |
| `CAM_YAW_ASSIST_RATIO` | `0.0` | — | 4 号滚转跟拍联动比（关闭防画面歪斜） |
| `WATCHDOG_MS` / `SEQ_RESET_MS` | `550` / `3000` | ms | 断链看门狗 / 序号自动复位间隔 |

---

## 三（续）、小米 9（173g）末端惯量物理建模、五阶 S 曲线与三面中心趋势算法（2026-12-30 新增）

1. **小米 9 惯量建模与五阶最小加加速度轨迹（Minimum-Jerk）**：
   - 末端质量 $m_{\text{phone}} = 173\text{ g}$ + 宽体手机夹具 $\approx 67\text{ g} \Rightarrow m_{\text{payload}} \approx 0.24\text{ kg}$，底座转动惯量 $J_0 \approx 0.0215\text{ kg}\cdot\text{m}^2$，结构微摆周期 $T_n \approx 0.48\text{ s}$。
   - 工作台轨迹插补升级为五阶多项式 $u(s) = 10s^3 - 15s^4 + 6s^5$（起止速度和加速度均为 $0$），每次正$\to$侧换面到位强制稳停 `0.65 s` 待机械余摆耗散再接管视觉追踪，配合 ESP32 的 `480 ms` 反转惯性刹车，彻底消除来回旋转振荡。
2. **正面 / 侧面 / 顶面三面几何中心追踪点与面间移动趋势向量（`edge/face_pose.py`）**：
   - `analyze_cuboid_geometry(..., primary_only=False)` 同步检出正面（青蓝）、侧面（亮橙）、顶面（金黄），使用 Shoelace 多边形面积质心公式为三个面分别布置独立追踪点 `face_centers`，并实时计算三条有向中心移动趋势向量 `face_transitions`（`正面→侧面`、`正面→顶面`、`侧面→顶面`），为手动与自动换面提供直观参考；手动框选亦全面支持 `all_faces / front_face / top_face / side_face`。
3. **视觉守卫防前冲 + 后台历史轨迹 $1{+}4$ 自动回溯**：
   - 正$\to$侧换面拆分为带视觉守卫的分段柔顺圆弧，仅记录真实到达点与 `box_visible` 标记，中途丢框立即停前冲并沿真实历史轨迹回溯；普通追踪模式下由后台守护线程监控，丢框 $\ge 1.35\text{ s}$ 自动沿历史轨迹退 $1{+}4$ 步乃至末次可见锚点 `_last_visible_pwm`，绝不原地呆停。
4. **双端强一致跟随总开关**：
   - 显式关闭跟随时立锁 `user_tracking_locked_off=True`，立即中断换面/连拍/回溯线程，K40 重试 3 次、ESP32 重试 5 次 + 补发 2 次急停，后台每 `1.6 s` 巡检防止 K40 重启后默认重开。

---

## 四、点到点平滑轨迹规划、安全换面与限位探边算法

> 源码位置：`workbench/workbench_server.py`。

### 4.1 点到点平滑轨迹：原子同步 `move_pose` + 余弦 S 曲线兜底 (`_interp_axes_to_pwm`)

用于 **「目标最终位置一键直达」(`goto_target_pose`)** 与 **「正侧面换面」(`start_face_switch`)**：

1. **全轴限位预检**：出发前逐轴校验目标 PWM 与极限禁区，越限直接拦截不动作。
2. **自适应总耗时规划**：按最大单轴位移角 $\Delta\theta_{\max}$ 与速度倍率 $s \in [0.4, 2.0]$ 计算平滑时长：
   $$T_{\text{total}} = \operatorname{clamp}\!\left(\frac{38.0 \cdot \Delta\theta_{\max} + 360.0}{s},\; 480,\; 3800\right)\,\text{ms}$$
3. **主通道 — 原子多轴同步指令 `move_pose`**：
   - 工作台一次 UDP 发送全部目标轴 `[p0, p1, p2, p3, p4, p5]` 与同一耗时 $T_{\text{total}}$。
   - ESP32 通过 `send_batch` 在**同一毫秒**内把 5 轴指令送进总线舵机，由舵机内部 1 kHz 插补器**同步起步、同步匀速、同步到达**，彻底根治旧版逐轴串行等待引起的“大臂先抬、小臂后压”上下锯齿抖动！
   - 运动期间工作台每 `100ms` 轮询急停事件，随时可 0ms 下发 `stop` 打断。
4. **兜底通道 — 余弦 S 曲线 + 零等待齐发 + 2.1× 重叠融合**（若 ESP32 暂未烧录新版固件）：
   $$u(k) = \frac{1}{2}\left(1 - \cos\!\left(\frac{\pi k}{N}\right)\right), \qquad \Delta u_k = u(k) - u(k-1), \qquad k = 1, \dots, N$$
   每步各轴零等待同时发出，且单步舵机时长设为 $T_{\text{blend}} = 2.1 \cdot \Delta t$，起止柔和加减速、中段无缝衔接。

### 4.2 防撞安全换面与两段式归零算法

- **防撞圆弧绕拍 (`_safe_move_to_pwm_pose`)**：
  1. 若 0 号底座水平转幅 $> 12^\circ$ 且 `lift_deg >= 2°`，先微抬 1 号大臂避开桌面/物体高度；
  2. 正面→侧面时先平滑旋转 0 号底座绕到目标侧方位，再 0~4 五轴同步平稳落位；
  3. 侧面→正面时**严格逆序**：先将大臂/小臂略抬起撤离物体轮廓，再回转底座，最后五轴精准回到出发前记录的 `front_anchor_pwm`（零漂移复位）。
- **挂手机平缓两段 S 曲线归零 (`gentle_home`)**：挂载大手机框时，普通单步归零惯量过大易猛冲。工作台归零改为两段慢速余弦 S 曲线（限制最大角速度 $\le 24^\circ/\text{s}$，每步 `145ms`、`2.3×` 重叠插补，总耗时约 `4~5s`）：**第 1 段先极其平缓地收大臂 (1号) 和腕部 (3号) 离桌** → 稳停 `0.22s` 消晃 → **第 2 段再平缓回正底座 (0号)、小臂 (2号) 与滚转 (4号)**；ESP32 底层 `home` 默认时长也同步拉长至 `4000ms`。

### 4.3 视觉居中锁存、丢框自动微退找回与自动停拍导流状态机

- **居中判定 (`_wait_for_box_centered`)**：每 `180ms` 读取最新视觉帧（帧龄 $< 3000\text{ ms}$），要求同时满足：
  $$\text{visible} = \text{True}, \qquad |d_x| \le 0.085, \qquad |d_y| \le 0.085$$
  并连续保持 **4 帧**（约 `0.7s` 以上）且经过最小静置时间 `0.55s` 才判定为“已稳态居中”。
- **拍摄/追踪中丢框沿原路回退找回 (`_recover_box_along_history`)**：
  1. 运动过程中自动记录五轴历史路径节点栈 `_pose_history`（每移动 $\ge 18\,\mu\text{s}$ 存一点，最多 40 点，长路径自动补齐中间节点）；
  2. 一旦识别框消失持续 $\ge 1.1\text{ s}$，先**沿原路缓慢退回上一次历史步骤（1 步）**并稳检 `0.55s`；
  3. 若仍未出现识别框，继续**沿原路逐个往前再退最多 4 个历史步骤**（历史栈用尽时自动由 1/2/3 号柔和后退补齐）；
  4. **一旦识别框重新出现，立刻停止回退**，重新开启视觉追踪并平滑调整路径逼近并居中目标！
- **正面→侧面自动连拍流水线**：
  1. `front_align`：第一步识别正面并追踪至正中央；
  2. `front_stable`：**正面连续稳定 5 秒硬门槛**（同步启动 Windows MSMF 硬件 H.264 视频流 + MiniCam 双保险录制；仅当持续识别居中时累计满 `5.0s` 才允许开始移动，期间若丢框 $\ge 1.1\text{ s}$ 自动重置计时并沿原路回退找回）；
  3. `switch_side`：正面稳定满 5 秒后正式启动安全圆弧移动至侧面（录流不断）；
  4. `align_side`：到达侧面后**继续开启视觉追踪直到盒子位于画面正中央**（丢框沿原路回退 1+4 步找回）；
  5. `export`：侧面居中稳拍 `0.6s` 定格清晰尾帧后**自动停止拍摄记录** → 导出浏览器可播 H.264 MP4 加载到网页端 `<video>` 播放器，并自动通过 ADB 复制到手机相册 `/sdcard/DCIM/SmartCapture/` 刷新媒体库！

### 4.4 自动机械卡阻探边限位算法 (`start_limit_probe`)

让单轴以小步长（$2^\circ \sim 6^\circ$，`360ms`）缓慢试探，每步回读真实电位器脉宽 `#00xPRAD!`：
- 期望脉宽变化 $\Delta p_{\text{exp}} = \text{step\_deg} \cdot \text{US\_PER\_DEG}$；
- 实际位移 $\Delta p_{\text{act}} = |p_{\text{after}} - p_{\text{prev}}|$；
- 跟踪滞后 $\text{lag} = |p_{\text{cmd}} - p_{\text{after}}|$。
- 触发 **卡阻/边界判定** 条件（三者满足其一）：
  1. 触及硬件边界：$p_{\text{after}} \le 575$（负向）或 $p_{\text{after}} \ge 2425$（正向）；
  2. 机械卡阻滞后：$\text{lag} \ge 48\,\mu\text{s}$；
  3. 连续 2 步无法前进：$\Delta p_{\text{act}} < \max(6.0,\; 0.28 \cdot \Delta p_{\text{exp}})$。
- 触发后动作：**立刻急停 → 反向安全回退 $\ge 3.5^\circ$（留 `margin_pwm = 25us` 安全余量防舵机顶死发热）→ 写入 `arm_limits.json` 并同步到 ESP32 闪存**。

---

## 五、目标检测、四重防误检人、外观锁定与滞回视觉算法

> 源码位置：`仓库/SmartCapture/edge/yolo_vit.py`。

### 5.1 多源候选检出管线
1. **主模型 YOLOv8n (`carton.onnx`)**：Letterbox 缩放至 `224×224`（灰边 `114`），默认阈值 `threshold = 0.16`，NMS 阈值 `0.50`。
2. **多尺度放大搜索 (`zoom`)**：主检无果或目标偏小（占比 `< 17%`）时，自动对画面中心/锚点裁剪 `2×` 或 `4×` 局部放大复检，提升远处小盒与侧面窄盒召回率。
3. **保守边缘轮廓精修 (`refine`)**：Canny `(42, 120)` + 闭运算 `5×5` → 寻找 `4~6` 边凸多边形，要求与原框 $\text{IoU} > 0.64$、饱满度 $> 0.65$；对**彩色印刷盒**额外检查面积比 $\in [0.72, 1.15]$，避免缩进局部图案/文字。
4. **彩色高饱和商品盒补充检测 (`salient_color_boxes`)**：针对 `carton.onnx` 偏向牛皮纸箱、对彩色印刷盒偏弱的问题，在 HSV 空间筛选 `S >= 72, V >= 52` 且剔除 YCrCb 肤色区间的前景轮廓，要求不贴边、凸包饱满度 $\ge 0.72$、`4~6` 边形、与周界 BGR 色差 $\ge 38$、边缘支持度 $\ge 0.42$。

### 5.2 四重防误检人/衣物 + 彩色盒分层门槛

| 过滤层 | 算法细节 | 阈值 | 防御对象 |
|---|---|---|---|
| **1. 人脸+躯干禁检区** | 每 4 帧跑 Haar 人脸检测，外推人脸框（`1.7×1.65`）及正下方躯干区（宽 `3.7×`，高 `4.5×`） | 中心落入或 $\text{IoU} > 0.25$ 拦截 | 人脸、脖子、肩膀、上衣 |
| **2. 核心区肤色比** | 仅检测候选框**中心 64% 核心区**（四周各缩 18%）的 YCrCb 肤色像素（`Y>45, Cr∈[133,173], Cb∈[77,127]`） | 无锚点 `> 0.30` 或高肤色 `> 0.42` 拦截 | 手掌、手臂、侧脸（同时不误杀手捏盒边） |
| **3. 贴边软块/深色衣拦截** | 计算框四边 Canny 边缘支持度 `box_border_support`（取中位两边均值） | 贴边且面积 $\ge 10\%$ 且边缘 $< 0.38$ 拦截；暗色低饱和（`V<78, sat<0.12`）要求 `prob>=0.45` 且边缘 $\ge 0.40$ | 画面边缘的深色外套、袖子、阴影 |
| **4. 彩色盒分层门槛** | `color_stats` 统计高饱和比与 12 色相区间数；满足 `colorful_ratio >= 0.16` 或 `hue_bins >= 2 & ratio >= 0.10` 判为彩色盒 | 彩色盒最低置信 `0.16`（普通单色 `0.25`） | 提升彩色印刷包装盒灵敏度，同时不降低防误检门槛 |

### 5.3 外观身份指纹、强粘性跟踪与滞回稳态滤波

- **外观指纹 (`signature`)**：裁剪框内 75% 核心区缩至 `48×48`，提取 **HSV `12×4×4` 平方根归一化直方图** $a$（低饱和像素色相归 0）、`12×12` 零均值单位化灰度纹理 $b$、宽高比 $r$。综合相似度：
  $$S = \begin{cases} 0.78 \sum a_i c_i + 0.12 \min(r/s, s/r) + 0.10 \max(0, b\cdot d), & \min(r/s, s/r) < 0.58 \text{（转侧面变窄）} \\ 0.65 \sum a_i c_i + 0.20 \max(0, b\cdot d) + 0.15 \min(r/s, s/r), & \text{常规视图} \end{cases}$$
- **强粘性锁定 + 光流兜底 + 防死锁释放**：
  - 主跟踪器：`VitTrack (vit.onnx)`，刷新周期 `refresh = 18` 帧；当置信 $\ge 0.55$ 且外观相似 $\ge 0.50$ 时允许最多 `10` 次弱支撑续命不闪丢。
  - 短时丢失兜底：`recover_flow` 用 **前后向一致 LK 光流**（返程误差 $< 1.25\text{ px}$）+ **RANSAC 相似变换**（缩放 $\in (0.80, 1.21)$）最多无缝接管 `24` 帧。
  - 自动释放旧锁：目标连续丢失 `45` 帧（约 3~4 秒）自动清空 `reference`，换新盒子时不会永久拒检。
- **视觉框滞回稳态滤波**：设中心位移 $m = \|c_{\text{raw}} - c_{\text{filt}}\|_2$、尺寸相对变化率 $\rho$：
  $$\text{gain} = \begin{cases} 0.12, & m < 2.5\text{ px 且 } \rho < 4\% \text{（静止强阻尼）} \\ \min\!\left(0.80,\; 0.20 + 0.60 \cdot \dfrac{\max(0, m - 2.0)}{\max(8.0,\; 0.07\min(w, h))}\right), & \text{目标真正移动时快速跟上} \end{cases}$$
  $$\mathbf{b}_{\text{filt}} \leftarrow \mathbf{b}_{\text{filt}} + \text{gain}\cdot(\mathbf{b}_{\text{raw}} - \mathbf{b}_{\text{filt}})$$

---

## 六、手动框选框内识别、标记比对与 5 秒/动即消算法

> 源码位置：`仓库/SmartCapture/edge/roi_marked_detector.py`。

1. **框内 4 层融合检测 (`inspect_roi_for_marked`)**：在用户拖拽框选区域（外扩 $1/12$ 防截边）内顺序运行：
   - **L1 — 框内 YOLO (`carton.onnx`, `threshold=0.14`)**：只保留中心落入手动框的候选（排序加权 `+0.30`）；
   - **L2 — 框内彩色盒 (`salient_color_boxes`)**（IoU 去重 `> 0.50`，加权 `+0.18`）；
   - **L3 — Lab 显著前景分割 (`_extract_salient_foreground_in_roi`)**：采样选框四周边框 `3px` 中位 Lab 值作局部背景，计算欧氏色差 $D(x,y)$；若 90 分位 $P_{90}(D) < 20.0$ 则判定为纯色空白墙/桌面直接拒绝；否则按自适应阈值 $\tau = \operatorname{clamp}(0.48 P_{90}, 16, 38)$ 提取非纸箱前景物体（杯子/配件等）；
   - **L4 — 已标记物体多尺度模板定位 (`locate_in_roi`)**：以 `{0.65, 0.9, 1.2, 1.6}` 四尺度 `TM_CCOEFF_NORMED` 扫描（相关度 $\ge 0.42$ 后送签名复核）。
   - 合并后按排序分降序 NMS 去重（$\text{IoU} > 0.55$），最多返回 Top-5 物体，并由 `describe_color_cn` 生成中文单色/多色描述。
2. **已标记物体外观匹配 (`_compare_signatures`)**：
   - 有足够 ORB 特征点（$\ge 6$）时：$S = 0.48\,S_{\text{HSV}} + 0.18\,S_{\text{pat}} + 0.24\,S_{\text{ORB}} + 0.10\,S_{\text{shape}}$；
   - 无足够 ORB 纹理时：$S = 0.64\,S_{\text{HSV}} + 0.22\,S_{\text{pat}} + 0.14\,S_{\text{shape}}$；
   - 若 $S_{\text{HSV}} < 0.42$，乘以惩罚因子 $S_{\text{HSV}} / 0.42$ 杜绝异色误匹配。
3. **5 秒有效时间 + 一旦运动立刻消失**：
   - `ttl_s = 5.0 s`：超过 5 秒自动清空手动框返回全局识别；
   - **开始运动即消除**（满足任一即刻撤框）：
     1. 框中心位移 $\ge 5.0\text{ px}$；
     2. 缩放图（`64×48`）全画面平均帧差 $\ge 6.5$（机械臂开始转动）；
     3. 框内平均帧差 $\ge 11.0$（框内目标开始移动）；
     4. K40 发出超出死区（$|d_x|$ 或 $|d_y| > 0.06$）的跟踪指令，或工作台下发任意点动/换面/直达运动指令。

---

## 七、3D 平面朝向估计与多视角三角测深算法

### 7.1 长方体多面识别与单目 3D 位姿估计 (`edge/face_pose.py`)
1. **长方体多面实时识别（主推「正面 + 顶面」，`detect_cuboid_faces`）**：
   - 默认 `primary_only=True`，聚焦精准识别长方体的 **「正面 (`front`)」** 与 **「顶面 (`top`)」**，彻底避免盒面印刷文字/贴纸导致的误切分；
   - 在目标框 `bbox` 内融合灰度 Sobel 与 **Lab 三通道受光色差阶跃**，在 $y \in [0.09h, 0.50h]$ 搜索水平棱线覆盖率 $\ge 0.30$ 且上下色差/亮度阶跃 $\ge 6.5$（或主正面四边形上沿留空），并沿顶行边缘拟合透视梯形得 **顶面 (`top`)** 与下方 **正面 (`front`)**；
   - 输出 `cuboid_faces[]` 与 `cuboid_face_summary`（如 `正面 + 顶面 (共2面)`），在 K40 与工作台双端用金黄（顶面）+ 青蓝（正面）半透明多边形实时标注！
2. **边缘支持四边形提取 (`detect_face`)**：在 Canny/闭运算/Otsu 三种掩膜上寻找 4 边凸多边形（四边采样边缘覆盖率均 $\ge 60\%$，最小边长 $\ge 16\text{ px}$）+ `cornerSubPix` 亚像素角点精修；若轮廓被背景打断，回退 `_broken_contour_quad`（四边霍夫线段 + Huber 鲁棒直线拟合求交点）。
3. **正面物理宽高比自学习 (`front_ratio`)** 与 **PnP 位姿求解 (`solve_face`)**：在去畸变归一化平面求单应矩阵学习真实宽高比，再用 `SOLVEPNP_IPPE` + `solvePnPRefineLM` 求解 `Roll / Pitch / Yaw`。

### 7.2 多视角运动学基线三角测深 (`edge/multiview_depth.py`)
1. **特征提取与外点剔除**：优先 `SIFT`（1200 点，回退 `ORB` 1500 点）→ KNN 匹配 + Lowe 比例测试（`< 0.76`）→ `FM_RANSAC`（3px，置信 0.99）剔除外点。
2. **绝对毫米尺度恢复 (`_triangulate_metric_pair`)**：
   - 计算两视角间机械臂正向运动学真实物理基线 $B_{ij} = \|t_j - t_i\|_2$（要求 $\ge 4\text{ mm}$）；
   - **方法 1（优先，免疫舵机回差）**：由图像匹配点求 RANSAC 本质矩阵 $E$ 并 `recoverPose` 得精确相对旋转 $R_e$ 与单位平移方向 $\hat{t}_e$，乘以机械臂真实物理基线得绝对尺度平移 $t_{\text{metric}} = \hat{t}_e \cdot B_{ij}$；
   - **方法 2（备选）**：直接用机械臂运动学外参 $R_{21} = R_2^T R_1$、$t_{21} = R_2^T(t_1 - t_2)$；
   - 两种方法分别执行 `cv2.triangulatePoints` 并按 **正深度 $Z \in (60, 6000)\text{ mm}$、双视图重投影误差 $< 6\text{ px}$、视差射线夹角 $\ge 0.8^\circ$** 过滤，优选内点多且重投影误差低者。
3. **聚合输出**：汇总全部视角对深度观测，在目标框内（或画面中心 50%）取中位数得绝对厘米距离 `target_depth_cm` 及不确定度 `std_cm`，并生成边缘保持伪彩深度热力图。

---

## 八、工程现场调参速查表（对症下药）

| 现场现象 | 优先检查/修改的文件与参数 | 调整方向与安全范围 |
|---|---|---|
| **视觉跟踪稳态仍轻微晃动** | `esp32/esp32_udp_arm.py`：`DEADBAND_ENTER/EXIT`、`KP_YAW/KP_PITCH`、`EMA_ALPHA` | 增大死区至 `0.075 / 0.048`；降低 `KP` 至 `8.0~9.0`；降低 `EMA_ALPHA` 至 `0.20` |
| **跟踪启动偏慢 / 跟不上快速移动** | `esp32/esp32_udp_arm.py`：`KP_YAW/KP_PITCH`、`SLEW_YAW_MAX`、`EMA_ALPHA_FAST` | 提高 `KP` 至 `12.0~14.0`；提高 `SLEW_YAW_MAX` 至 `1.1`；保持 `TRACK_MOVE_MS ≈ 2 × TRACK_MIN_MS` |
| **竖直方向比水平方向更容易点头抖动** | `esp32/esp32_udp_arm.py`：`KP_PITCH`、`PITCH_W_SH/EL/WR`、`MAX_WRIST_STEP` | 降低 `KP_PITCH` 至 `7.5~8.5`；保持三权重之和 $= 1.00$；减小 `MAX_WRIST_STEP` 至 `0.6~0.8` |
| **选点直达速度太快或太慢** | `workbench/workbench_server.py`：`_interp_axes_to_pwm` 的 `speed` 或网页速度倍率 | 网页端调小速度倍率（`0.6~0.8` 更柔稳，`< 1.2` 防大手机框惯性晃动） |
| **侧面换面后总是差一点没对齐中心** | `workbench/workbench_server.py`：`_wait_for_box_centered` 的 `center_tol`、`max_wait_s` | `center_tol` 默认 `0.085`（8.5% 画面宽），可放宽到 `0.10` 或延长 `max_wait_s` 至 `18.0s` |
| **彩色商品盒偶尔漏检** | `edge/yolo_vit.py`：`YoloVit(threshold=0.16)`、`color_stats` | 可略降彩色盒 `min_prob` 至 `0.14`；光线暗时打开补光灯 |
| **背景中人手/深色衣服偶尔误检** | `edge/yolo_vit.py`：`skin_ratio`、`box_border_support` | 收紧 `skin > 0.25`、提高深色物体 `edge_sup` 门槛至 `0.45` |
| **手动框消失太快/太慢** | `edge/roi_marked_detector.py` & `workbench_server.py`：`ttl_s`、`frame_diff / roi_diff` | 默认 `ttl_s = 5.0` 秒；若画面轻微噪点导致误消失，调大 `frame_diff`（如 `8.5`）和 `roi_diff`（如 `14.0`） |

> 修改 `esp32/esp32_udp_arm.py` 后，**关闭 Thonny** 并运行一键烧录立即生效：
> ```powershell
> & 'C:\Users\liweimin\AppData\Local\Programs\Thonny\python.exe' 'C:\Project\双机通信机械臂\仓库\SmartCapture\esp32\flash_esp32.py' --port COM5
> ```

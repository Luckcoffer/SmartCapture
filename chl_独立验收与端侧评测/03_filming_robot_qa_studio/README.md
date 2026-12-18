# Filming Robot QA Studio

> 具身智能拍片机器人 · 独立验收、故障注入审计、三方案对照与 5 轮换盒盲测全栈工作台（Python 零重依赖后端 + React/TypeScript Specimen Warm-Paper 前端）

- **在线前端工作台 (GitHub Pages)**：`https://charlie1552818.github.io/filming-robot-qa-studio/`
  - 总览与底线：`?view=overview`
  - W1 验收规范与团队数据契约（Schema v1.1 + 硬件拓扑基线）：`?view=spec`
  - W2 单轮自动评测（轨迹/清晰度/探针/溯源/误报拦截/时延遥测）：`?view=evaluator`
  - W2 10 类故障注入矩阵与 Agent 状态机交互审计（含 `FLT-09` 误报完成 & `FLT-10` 串口/UDP 超时）：`?view=faults`
  - W3 多维对照实验（策略对照 / 手机摄影 vs 工业摄像头 / 实机与仿真严格隔离）：`?view=compare`
  - W3 微软分层规划 Fork 改造 & 源码/Diff 实时阅读器（直连 GitHub 最新提交 + 编译状态机一键审计）：`?view=planner`
  - W4 换盒盲测控制台 & 5× 反重放演练（含误报完成率与 P50/P95/P99 时延报告导出）：`?view=blindtest`

---

## 核心能力

### 1. Python 评测后端 (`backend/`)
仅依赖 Python 3.10+ 标准库 + `numpy` + `Pillow` + `ffmpeg/ffprobe`（无需重型 Web 框架）：
- **真实视频解码与质量指标 (`video_metrics.py`)**：调用 `ffprobe` 校验 MP4 可解码性、时长（10–20s）、分辨率与编码，调用 `ffmpeg` 抽帧并用 NumPy 计算中央 ROI 二维离散拉普拉斯方差清晰度，以及文件级 `SHA-256` 与视觉帧指纹。
- **构图与可读性验收 (`framing_eval.py`)**：计算可见帧中目标中心落入中央 `60% × 60%` 区域（`x ∈ [0.20W, 0.80W], y ∈ [0.20H, 0.80H]`）的命中率（合格线 `≥ 80%`），自动提取正面商标（`front_logo`）与右侧纹理（`right_texture`）的最长连续可读段（合格线各 `≥ 2.0s`），统计 RMS 抖动、遮挡次数与 `track_id` 跳变。
- **Agent 状态机与故障审计 (`state_machine_audit.py`)**：硬性审计桌面版 `composition_ready`（禁止伪造底盘 `arrived`）、移动版 `accepted → arrived → record_clip`（仅 `accepted` 不得开录）、移动/串口/UDP 超时（`timeout` / `serial_timeout`）进 `pending_confirm` 阻断录制、机位无效拒绝、拍摄端权限拒绝/断连阻断伪成功，以及独立结果核验（`verify_outcome`）与**误报完成（False-Positive Completion）**拦截。
- **剪辑清单原片溯源 (`manifest_audit.py`)**：校验 `task_id`、`source_task_id` 匹配（拦截历史旧片补位）、原片可解码性及先正面后右侧顺序。
- **5 轮换盒盲测与反重放 (`evaluator.py`)**：严格维护原始分母，人工干预/补拍自动判废，跨轮检测重复目录、重复 `task_id`、相同 `SHA-256` 与视觉帧指纹（直接拦截“同片播 5 遍冒充 5 次独立成功”），并统计**误报完成率、失败恢复率、端到端时延 P50/P95/P99**。
- **多维对照引擎 (`comparison.py`)**：严格分离真实硬件（`real_device`）与虚拟仿真（`simulation`），支持同口径对比策略方案（`fixed_script` / `visual_tracking` / `candidate_planning` / `hierarchical_vlm_agent` / `local_policy`）以及**手机摄影 (`smartphone_camera`) vs 工业摄像头 (`industrial_camera`)**。
- **内置 REST API & 静态前端托管 (`server.py` / `cli.py`)**：提供 `/api/health`、`/api/specs`、`/api/runs`、`/api/evaluate/run`、`/api/evaluate/faults`、`/api/evaluate/blind`、`/api/compare`、`/api/demo/generate`。

### 2. Specimen Warm-Paper 前端工作台 (`frontend/`)
- 延续 `phys-exam-studio / cn-exam-studio / ds-exam-studio / ae-exam-studio` 的暖纸墨色视觉体系（`#ECE4D2 / #FAF6EC / #1B1A17` + 0px 直角微阴影 + 亮暗双主题 + `?view=` 路由）。
- **双模运行**：
  - 检测到本地 `http://127.0.0.1:8788` 时自动升级为 **Live API**（释放 `:8765` 端口专供拍摄手机 `MiniCam`），可直接评测本地磁盘上的真实 MP4 运行目录并直连 `MiniCam` 七端点；
  - 在 GitHub Pages 上无后端时自动切换 **Static IO**，内置完整同构状态机审计器、5× 反重放演练、本地样本台账与 Markdown 独立验收报告导出。

---

## 快速开始

```bash
# 1. 运行自动化单元测试（含真实 FFmpeg 合成评测与 5x 反重放作弊拦截）
python -m unittest discover -s tests -v

# 2. 生成真实合成 MP4 演示目录并输出评测汇总
python -m backend.cli gen-demo

# 3. 命令行评测单个实机运行目录
python -m backend.cli eval-run sample_runs/blind_test_rounds/20261228_B_BLIND001

# 4. 启动后端 REST API（默认 8788 端口；拍摄手机 MiniCam 占用 8765 端口）
python -m backend.cli serve --port 8788

# 5. 运行 W2 故障注入复核套件（F00-F06 每次新建独立目录，SIM 与 REAL 严格分表输出）
python w2_fault_harness.py --mode sim
# 连上拍摄手机热点后直跑真机模式：
python w2_fault_harness.py --mode real --minicam http://<拍摄手机IP>:8765
```

### 前端开发与构建

```bash
cd frontend
npm install
npm run dev      # 开发预览 (http://localhost:5185，自动代理 /api -> 127.0.0.1:8788)
npm run build    # TypeScript 类型检查 + 生产构建 (输出至 frontend/dist)
```

---

## 目录结构

```text
filming-robot-qa-studio/
├── backend/       # Python 评测引擎、状态机审计、FFmpeg 指标、REST API 与 CLI
├── specs/         # W1 验收规范文档、团队 JSON 数据契约、W2 8 类故障用例
├── tests/         # unittest 自动化测试套件
├── sample_runs/   # 合成演示样例与预计算汇总 JSON
└── frontend/      # React 19 + Vite 6 + TypeScript 暖纸墨色交互工作台
```

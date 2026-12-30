# 给周明昊：识别分支接新版 minicam_lib.py（支持 0.7.0 鉴权）

## 已验证的信息

- 双机通信分支提交：`a375450a4327c0eeda35fc7bd0ca7dc28ced3e4c`（`feature/lwm_termux-dual-phone-link`）
- 文件：`minicam_lib.py`（在我们分支**根目录**，不是 `termux/` 下面）
- blob SHA1：`3c08a83e973234067d145d45cdbf94b4f1c88cf3`
- 新版同时兼容：
  - 0.2.0：无鉴权，和以前一样；
  - 0.7.0+：自动 `POST /v1/auth/login`，后续请求带 `X-Session-Token`；
  - `SESSION_REPLACED` 不自动重新登录（避免两个控制端互相顶掉）。
- 0.7.0 的 `health.app.version` 仍报 `0.6.0`，`interface_version` 仍为 `1.0`；这是拍摄端的版本号问题，不影响鉴权。

可用下面命令复核（应输出上面的 blob SHA1）：

```powershell
git rev-parse "a375450a4327c0eeda35fc7bd0ca7dc28ced3e4c:minicam_lib.py"
```

## 1. 更新 `tools/prepare_minicam.py` 的固定版本

只改这两行（同时把 README 里的固定提交链接更新成 `a375450`）：

```diff
-commit = "37b8ec26cb0395eb547bdfeb42109bd20b175ab9"
-expected = "561509bd9abfe75f0d5a78ea171137260bf5f430"
+commit = "a375450a4327c0eeda35fc7bd0ca7dc28ced3e4c"
+expected = "3c08a83e973234067d145d45cdbf94b4f1c88cf3"
```

然后验证：

```powershell
python tools/prepare_minicam.py
$env:PYTHONPATH = (Resolve-Path tmp/minicam).Path
python tests/test_vision_api.py
python tests/test_observations.py
```

测试里的假 Cam 不要求鉴权，新版客户端兼容 0.2.0，所以不用改测试、应原样通过。

## 2. 手机覆盖 `~/minicam/minicam_lib.py`

注意：README 原来的 `cp -n` 会**保留旧文件**，更新时不要带 `-n`。

电脑：

```powershell
adb push tmp/minicam/minicam_lib.py /sdcard/Download/minicam_lib.py
```

手机 Termux：

```sh
cp /sdcard/Download/minicam_lib.py ~/minicam/minicam_lib.py
python -c "import sys,inspect; sys.path.insert(0,'$HOME/minicam'); import minicam_lib; print(inspect.signature(minicam_lib.MiniCamClient.__init__))"
```

应能看到 `password`、`token`、`auto_auth` 参数。

## 3. 接 0.7.0 拍摄端运行

`dual_phone.py` 不改也能用：新版客户端会自动读取环境变量 `MINICAM_PASSWORD`。

```sh
export MINICAM_PASSWORD=123456      # 拍摄端当前管理员密码（0.7.0 出厂默认 123456，建议已改掉）
bash ~/filming_robot_yolo/detect.sh <拍摄端IP> --port 8765 \
  --task-id T001 --camera-id A --target-id BOX01
```

首帧收到 `401 AUTH_REQUIRED` 后会自动登录并带 `X-Session-Token` 重放。

如果想用命令行参数传密码（可选）：

```diff
     parser.add_argument("--port",type=int,default=8765)
+    parser.add_argument("--password",default=None)
...
-            receive(MiniCamClient(host,args.port),model)
+            receive(MiniCamClient(host,args.port,password=args.password),model)
```

（`dual_debug.py` 里的 `MiniCamClient(args.host,args.port)` 也会自动读环境变量，可不改。）

## 4. 单会话注意事项

0.7.0 是单会话：`dual_phone.py` 登录后会占用唯一控制会话。此时：

- 不要再另开 `minicam.py live` / `minicam.py record` / 电脑控制台登录，否则识别服务会被顶下线（`SESSION_REPLACED`），预览停更，且不会自动抢回；
- 识别服务被顶掉后会持续收不到预览（事件 `preview_unavailable`），需要等对方退出或重启识别服务；
- 要“识别 + 录制”同时跑，后续需要让一个进程持有 token 统一调度（或本地代理），不要让多个进程各自登录。

## 5. 建议的真机验证顺序

1. 0.2.0 手机：`detect.sh` 仍能正常出框（回归验证兼容）；
2. 0.7.0 手机：`export MINICAM_PASSWORD=...` 后 `detect.sh` 首次自动登录成功，`/result.json` 有新帧；
3. 另开一个客户端登录，确认识别服务收到 `SESSION_REPLACED` 且不自动抢回；
4. 输错密码，确认报 `WRONG_PASSWORD`；连错 5 次为 `429 TOO_MANY_ATTEMPTS`。

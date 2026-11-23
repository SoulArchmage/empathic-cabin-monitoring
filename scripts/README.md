# 启动说明

整个仓库只有一个启动脚本：根目录的 **`start.bat`**（双击即可，只弹一个窗口）。

```bat
start.bat          :: 启动：后端 + 前端 + 桥接（同一个窗口里跑，日志合并显示）
start.bat stop     :: 停止：后端 + 前端 + 桥接
```

## 单窗口是怎么做到的

`start.bat` 调用 `scripts/run_all.py`，由它把三个进程拉起来：

| 进程 | 命令 | 日志 |
|---|---|---|
| 后端 API | `.venv\Scripts\python.exe -m uvicorn app.main:app` (8000) | `runtime\logs\backend.log` |
| 前端 | `npm.cmd run dev` (5173) | `runtime\logs\frontend.log` |
| 感知桥 | `.venv\Scripts\python.exe scripts\emotion_bridge.py` | `runtime\logs\bridge.log` |

三个子进程自己不开窗口，输出被重定向到日志文件，再由托管进程加前缀
（`[BACKEND]` / `[FRONTEND]` / `[BRIDGE]`）打印到**同一个控制台**，所以你只看到 1 个窗口。

- 服务就绪后会自动帮你打开 `http://localhost:5173`（首次约 10~15 秒）。
- 停止：在窗口里按 **Ctrl+C**，或者直接关掉窗口 —— 三个进程会一起结束。
- 如果上次异常退出留下残留，`start.bat` 启动前会自动清理 8000/5173 的旧进程，不用手动处理。

## 「实时情绪状态识别系统」不在本脚本里

它是独立程序（`realtime_dashboard_package`，摄像头 + 情绪模型），由你自己启动，
`start.bat` 不会碰它，`start.bat stop` 也不会关它。

它监听 **8899 或 8900** 都可以，`scripts/emotion_bridge.py` 会自动识别其中一个，
把 `/api/state` 抓成 `runtime/state.json` 供后端使用（后端 `SOURCE_MODE=file`）。

所以正常顺序：

```
1. 自己启动 实时情绪状态识别系统
2. 双击 start.bat
3. 浏览器 http://localhost:5173
```

没启动情绪识别系统也能进大屏，只是没有新的情绪数据（曲线不动，`frame_rate` 为 0）。

## 数据源配置

在 `backend\.env`：

| `SOURCE_MODE` | 含义 | 需要什么 |
|---|---|---|
| `file`（当前） | 轮询 `runtime/state.json` | 感知桥 + 情绪识别系统 |
| `external` | 直连感知服务 WebSocket | 情绪识别系统 |
| `simulator` | 内置模拟器 | 什么都不需要，点大屏「模拟演示」按钮 |

改完 `backend\.env` 要 `start.bat stop` 再 `start.bat` 才生效。

## 注意

- **前端必须用 `http://localhost:5173`**：Vite 只监听 IPv6 的 `::1`，写 `127.0.0.1:5173` 打不开。
- `start.bat` 用的是 **GBK 编码**（cmd 默认代码页 936），用 VS Code 打开请选 GBK，否则中文会显示成乱码。
- 不要点情绪识别系统目录里的 `setup_windows_gpu.bat` —— 那是重建 conda 环境的脚本，
  会把它自己的 `emotion_realtime` 环境清空（之前就是这样把 torch/cv2 弄坏的）。
- `scripts/emotion_bridge.py` 只用标准库，任何 Python 3.10+ 都能跑；`start.bat` 用的是仓库自己的 `.venv`。
- `runtime/` 整个目录（含 logs 和 state.json）都是运行时产物，已被 `.gitignore` 忽略。

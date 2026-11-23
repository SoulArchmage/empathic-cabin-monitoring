"""单窗口托管：在同一个控制台里跑 后端 + 前端 + 桥接。

为什么不直接 start 三个窗口：那样一点开就弹三个黑框，不好看也不好关。
这里把三个子进程的输出重定向到 runtime/logs/*.log，再由本进程统一前缀输出，
所以只弹一个窗口；Ctrl+C 或关窗口时一起收尾。

用法（由仓库根目录的 start.bat 调用，不需要手敲）：
    .venv\\Scripts\\python.exe scripts\\run_all.py
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
LOGDIR = os.path.join(ROOT, "runtime", "logs")
PIDFILE = os.path.join(ROOT, "runtime", "pids.json")
NODE_DIR = r"C:\Program Files\nodejs"

BACKEND_URL = "http://127.0.0.1:8000/api/health"
FRONT_URL = "http://localhost:5173/"

# 子进程统一 UTF-8 输出，便于本进程解码后转发
CHILD_ENV = dict(os.environ)
CHILD_ENV["PYTHONIOENCODING"] = "utf-8"
CHILD_ENV["PYTHONUTF8"] = "1"
CHILD_ENV["PATH"] = NODE_DIR + os.pathsep + CHILD_ENV.get("PATH", "")

KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _JobLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobExtended(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def make_kill_on_close_job():
    """建一个"句柄关闭即杀子进程"的 Job 对象。

    这样直接点窗口右上角 X 关掉，三个子进程也会跟着结束，不会残留。
    任何一步失败都只是退化成"需要在 start.bat stop 里清理"，不影响启动。
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JobExtended()
        info.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            return None
        return job
    except Exception:  # noqa: BLE001
        return None


def assign_to_job(job, pid: int) -> None:
    if not job:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1F0FFF, False, pid)  # PROCESS_ALL_ACCESS
        if not handle:
            return
        kernel32.AssignProcessToJobObject(job, handle)
        kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        pass



def spawn(name: str, cmd: list[str], cwd: str):
    os.makedirs(LOGDIR, exist_ok=True)
    logpath = os.path.join(LOGDIR, f"{name.lower()}.log")
    logf = open(logpath, "wb", buffering=0)
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=logf,
        stderr=subprocess.STDOUT,
        env=CHILD_ENV,
        creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
    )
    return {"name": name, "proc": proc, "log": logpath, "file": logf}


def decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def tail_forever(children: list[dict], stop: threading.Event) -> None:
    handles = {}
    for c in children:
        try:
            handles[c["name"]] = open(c["log"], "rb")
            handles[c["name"]].seek(0, os.SEEK_END)
        except OSError:
            pass

    lock = threading.Lock()
    while not stop.is_set():
        wrote = False
        for name, fh in list(handles.items()):
            try:
                chunk = fh.read()
            except OSError:
                continue
            if not chunk:
                continue
            for line in decode(chunk).splitlines():
                with lock:
                    print(f"[{name:^7}] {line}", flush=True)
                wrote = True
        if not wrote:
            time.sleep(0.25)


def reachable(url: str, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    if not os.path.exists(PY):
        print(f"[错误] 找不到虚拟环境解释器: {PY}")
        return 1

    os.makedirs(os.path.join(ROOT, "runtime"), exist_ok=True)
    children = [
        spawn(
            "BACKEND",
            [PY, "-u", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
            os.path.join(ROOT, "backend"),
        ),
        spawn(
            "FRONTEND",
            ["cmd", "/c", "npm.cmd", "run", "dev"],
            os.path.join(ROOT, "frontend"),
        ),
        spawn(
            "BRIDGE",
            [
                PY,
                "-u",
                os.path.join("scripts", "emotion_bridge.py"),
                "--url",
                "auto",
                "--out",
                os.path.join("runtime", "state.json"),
                "--stride",
                "0",
            ],
            ROOT,
        ),
    ]

    job = make_kill_on_close_job()
    for c in children:
        assign_to_job(job, c["proc"].pid)

    with open(PIDFILE, "w", encoding="utf-8") as fh:
        json.dump({c["name"]: c["proc"].pid for c in children}, fh)

    print("=" * 66)
    print("  智能疏导仓  ——  一个窗口跑三个进程")
    print()
    print("  后端 API   http://127.0.0.1:8000   /docs")
    print("  前端大屏   http://localhost:5173")
    print("  感知桥     runtime\\state.json")
    print()
    print("  说明：「实时情绪状态识别系统」请自行启动（8899 或 8900），")
    print("        桥接会自动识别；没开也能启动，只是没有新情绪数据。")
    print()
    print("  停止：在这里按 Ctrl+C（或直接关掉本窗口）")
    print("=" * 66)
    print()

    stop = threading.Event()
    threading.Thread(target=tail_forever, args=(children, stop), daemon=True).start()

    opened = False
    start_ts = time.time()
    try:
        while True:
            time.sleep(1.0)
            alive = [c for c in children if c["proc"].poll() is None]
            if not alive:
                print("\n[托管] 三个进程都已退出。")
                break

            if not opened and reachable(BACKEND_URL) and reachable(FRONT_URL):
                opened = True
                print("\n[托管] 服务已就绪，正在打开浏览器："
                      "http://localhost:5173\n")
                try:
                    webbrowser.open(FRONT_URL)
                except Exception:  # noqa: BLE001
                    pass

            if time.time() - start_ts > 40 and not opened:
                missing = []
                if not reachable(BACKEND_URL):
                    missing.append("后端 8000")
                if not reachable(FRONT_URL):
                    missing.append("前端 5173")
                if missing:
                    print(f"[托管] 等待中：{', '.join(missing)} 还没起来，继续等…")
    except KeyboardInterrupt:
        print("\n[托管] 收到 Ctrl+C，正在停止…")
    finally:
        stop.set()
        for c in children:
            proc = c["proc"]
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
        deadline = time.time() + 8
        for c in children:
            proc = c["proc"]
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.2)
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        for c in children:
            try:
                c["file"].close()
            except Exception:  # noqa: BLE001
                pass
        try:
            os.remove(PIDFILE)
        except OSError:
            pass
        print("[托管] 已全部停止。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

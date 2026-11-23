"""感知桥：轮询感知服务的 /api/state，把情绪三标签写成疏导仓可读的 state.json。

为什么需要它：真实感知服务（realtime_dashboard_package）只提供 HTTP `/api/state`
快照，而疏导仓的 file 模式正是"轮询 state.json + 按 window 去重"，所以桥只需要
做"取最新窗口 → 原子落盘"这一件事。它本身不产生任何数据，也不做判断。

用法（一般由 scripts/start_bridge.bat 调用，不需要手动跑）：

    python scripts/emotion_bridge.py                      # 默认输出到 runtime/state.json
    python scripts/emotion_bridge.py --url http://127.0.0.1:8899/api/state
    python scripts/emotion_bridge.py --stride 2           # 只转发 2s 整数倍窗口（对齐 0.5Hz 契约）
    python scripts/emotion_bridge.py --stride 0           # 不过滤，原始 ~1Hz

--url 默认 auto：依次尝试 8899（本项目 scripts/start_perception.bat）与
8900（感知包自带 start_windows.bat），哪个有响应就用哪个。
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request

# 仓库根目录 = 本文件所在目录(scripts)的上一级
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(REPO_ROOT, "runtime", "state.json")

SKIP_EMOTIONS = {"", None, "Waiting", "unknown"}
# 算法侧诊断字段：疏导仓会忽略，但一并落盘以便举证"数据来自真实算法"
DIAG_KEYS = ("latency_ms", "camera_ok", "audio_ok", "device", "gpu_name", "precision", "logs")


def fetch_state(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def window_start(window: str) -> float | None:
    try:
        return float(window.split("-")[0].strip().rstrip("s"))
    except (AttributeError, ValueError):
        return None


def write_atomic(path: str, payload: dict, attempts: int = 30) -> str:
    """原子落盘。

    下游疏导仓每 0.3s 打开 state.json 读一次；Windows 上目标文件正被打开时
    os.replace 会报 WinError 5，因此重试，最后再退回直接覆盖写
    （疏导仓对"读到半截文件"有容错，会静默跳过）。
    """
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())

    for i in range(attempts):
        try:
            os.replace(tmp, path)
            return "atomic"
        except PermissionError:
            time.sleep(0.01 + 0.01 * i)

    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    return "overwrite"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--url",
        default="auto",
        help="感知服务地址；auto = 依次尝试 8899 与 8900",
    )
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出的 state.json 路径")
    ap.add_argument("--interval", type=float, default=0.3, help="轮询间隔（秒）")
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument(
        "--stride",
        type=float,
        default=0.0,
        help="只转发窗口起点为 stride 整数倍的窗口；0 表示不过滤",
    )
    args = ap.parse_args()

    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)

    candidates = (
        ["http://127.0.0.1:8899/api/state", "http://127.0.0.1:8900/api/state"]
        if args.url == "auto"
        else [args.url]
    )
    resolved = candidates[0]

    last_window: str | None = None
    forwarded = 0
    print(f"[bridge] {args.url} -> {args.out} (stride={args.stride})", flush=True)

    while True:
        state = None
        last_exc: Exception | None = None
        for url in candidates:
            try:
                state = fetch_state(url, args.timeout)
                if url != resolved:
                    print(f"[bridge] 改用 {url}", flush=True)
                resolved = url
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        if state is None:
            print(f"[bridge] 轮询失败：{last_exc}", flush=True)
            time.sleep(1.0)
            continue

        emotion = state.get("emotion")
        window = str(state.get("window") or "")

        if emotion in SKIP_EMOTIONS or not window:
            time.sleep(args.interval)
            continue
        if window == last_window:
            time.sleep(args.interval)
            continue
        if args.stride > 0:
            start = window_start(window)
            if start is None or abs(start / args.stride - round(start / args.stride)) > 1e-6:
                time.sleep(args.interval)
                continue

        last_window = window
        payload = {
            "emotion": emotion,
            "confidence": float(state.get("confidence") or 0.0),
            "window": window,
        }
        for key in DIAG_KEYS:
            payload[key] = state.get(key)
        payload["source_url"] = resolved
        try:
            mode = write_atomic(args.out, payload)
        except Exception as exc:  # noqa: BLE001 - 单次落盘失败不该终止桥接
            print(f"[bridge] 落盘失败（跳过本窗口）：{exc}", flush=True)
            time.sleep(args.interval)
            continue
        forwarded += 1
        print(
            f"[bridge] #{forwarded} {window} {emotion} {payload['confidence']:.3f} [{mode}]",
            flush=True,
        )
        time.sleep(args.interval)


if __name__ == "__main__":
    main()

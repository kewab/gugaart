#!/usr/bin/env python3
import argparse
import functools
import os
import signal
import socket
import subprocess
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
PID_FILE = Path("/tmp/gugaart-serve-dist-temp.pid")


def kill_pid(pid):
    if pid <= 0 or pid == os.getpid():
        return
    try:
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], text=True, capture_output=True).stdout
    except OSError:
        return
    if not cmd.strip():
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    for _ in range(20):
        r = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], text=True, capture_output=True)
        if r.returncode != 0 or r.stdout.strip().startswith("Z"):
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def stop_existing(port):
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
        except ValueError:
            old_pid = 0
        if old_pid:
            kill_pid(old_pid)
    r = subprocess.run(["lsof", "-tiTCP:" + str(port), "-sTCP:LISTEN"], text=True, capture_output=True)
    for token in r.stdout.split():
        if token.isdigit():
            kill_pid(int(token))


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    parser = argparse.ArgumentParser(description="临时共享 dist/ 目录：默认 20 分钟自动退出，重复启动只保留最新实例")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--minutes", type=float, default=20.0, help="自动退出分钟数，默认 20")
    args = parser.parse_args()

    DIST.mkdir(exist_ok=True)
    stop_existing(args.port)

    PID_FILE.write_text(str(os.getpid()))
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(DIST))
    server = ThreadingHTTPServer(("0.0.0.0", args.port), handler)
    server.daemon_threads = True
    server.timeout = 1.0

    deadline = time.monotonic() + args.minutes * 60
    print(f"SERVING dist/ at http://{lan_ip()}:{args.port}/ (pid={os.getpid()}, 将于 {int(args.minutes)} 分钟后自动退出)", flush=True)
    try:
        while time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
        if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
            PID_FILE.unlink()
        print("临时下载服务已到期退出", flush=True)


if __name__ == "__main__":
    main()

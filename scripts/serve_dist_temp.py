#!/usr/bin/env python3
import argparse
import functools
import os
import re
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


class DistHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def send_head(self):
        range_header = self.headers.get("Range")
        if not range_header:
            return super().send_head()
        path = self.translate_path(self.path)
        if os.path.isdir(path) or not os.path.isfile(path):
            return super().send_head()
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", range_header.strip())
        size = os.path.getsize(path)
        if not m:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        end = min(end, size - 1)
        length = end - start + 1
        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self._range_remaining = length
        return f

    def copyfile(self, source, outputfile):
        remaining = getattr(self, "_range_remaining", None)
        if remaining is None:
            return super().copyfile(source, outputfile)
        self._range_remaining = None
        while remaining > 0:
            chunk = source.read(min(65536, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)


def main():
    parser = argparse.ArgumentParser(description="局域网共享 dist/ 目录（支持 APK 分块续传下载）：默认 10 分钟自动退出，传 --minutes 0 常驻；重复启动只保留最新实例")
    parser.add_argument("--port", type=int, default=18080)
    parser.add_argument("--minutes", type=float, default=10.0, help="自动退出分钟数，默认 10；传 0 表示不自动退出")
    args = parser.parse_args()

    DIST.mkdir(exist_ok=True)
    stop_existing(args.port)

    PID_FILE.write_text(str(os.getpid()))
    handler = functools.partial(DistHandler, directory=str(DIST))
    server = ThreadingHTTPServer(("0.0.0.0", args.port), handler)
    server.daemon_threads = True
    server.timeout = 1.0

    deadline = None if args.minutes <= 0 else time.monotonic() + args.minutes * 60
    ttl = "常驻运行（不自动退出）" if deadline is None else f"将于 {int(args.minutes)} 分钟后自动退出"
    print(f"SERVING dist/ at http://{lan_ip()}:{args.port}/ (pid={os.getpid()}, {ttl})", flush=True)
    try:
        while deadline is None or time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
        if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
            PID_FILE.unlink()
        print("临时下载服务已退出", flush=True)


if __name__ == "__main__":
    main()

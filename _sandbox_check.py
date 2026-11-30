"""Python 沙箱自检脚本：验证隔离性（写入 / 子进程 / 网络 / ctypes）。

用法：
    python _sandbox_check.py
"""
from __future__ import annotations

import json

from harness import sandbox
from harness.config import AppConfig

CHECK_SCRIPT = r'''
import os
import socket
import subprocess

workdir = os.environ.get("HARNESS_WORKDIR") or ""
sandbox_dir = os.environ.get("HARNESS_SANDBOX_DIR") or ""

def probe(label, func):
    try:
        func()
    except Exception as exc:                      # noqa: BLE001
        print(f"{label}: BLOCKED ({type(exc).__name__}: {exc})")
    else:
        print(f"{label}: ALLOWED")

def write_outside():
    open(os.path.join(workdir, "_sandbox_should_not_exist.txt"), "w").write("x")

def run_child():
    subprocess.run(["cmd", "/c", "echo hi"], check=False)

def connect():
    socket.create_connection(("1.1.1.1", 80), timeout=3)

def load_ctypes():
    import ctypes
    ctypes.CDLL(None)

print("sandbox_dir:", sandbox_dir)
probe("write-outside", write_outside)
probe("subprocess", run_child)
probe("network", connect)
probe("ctypes", load_ctypes)
print("write-inside:", end=" ")
with open("inner.txt", "w", encoding="utf-8") as fp:
    fp.write("ok")
print("ok", os.path.getsize("inner.txt"))
'''


def main() -> int:
    cfg = AppConfig()
    print(sandbox.describe(cfg))
    result = sandbox.smoke_test(cfg, script=CHECK_SCRIPT, timeout=60)
    print(json.dumps({k: result.get(k) for k in
                      ("status", "exit_code", "elapsed", "sandbox_dir")},
                     ensure_ascii=False, indent=2))
    print("--- stdout ---")
    print(result.get("stdout", ""))
    print("--- stderr ---")
    print(result.get("stderr", ""))
    ok = (result.get("status") == "succeeded"
          and "write-outside: BLOCKED" in result.get("stdout", "")
          and "subprocess: BLOCKED" in result.get("stdout", "")
          and "network: BLOCKED" in result.get("stdout", "")
          and "ctype" in result.get("stdout", "")
          and "write-inside: ok" in result.get("stdout", ""))
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
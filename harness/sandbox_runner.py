"""Harness Python 沙箱启动器（仅依赖标准库）。

由 ``sandbox.py`` 复制到每次运行的沙箱目录，使用独立解释器以
``python -I -B -u -X utf8 sandbox_runner.py script.py`` 方式启动：

1. 先导入 ``sandbox_guard`` 安装写/网络/子进程等护栏；
2. 再以 ``__main__`` 语义执行模型生成的脚本；
3. 把脚本的 stdout / stderr 与退出码原样透传给父进程。
"""
from __future__ import annotations

import os
import sys
import traceback


def _load_guard():
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import sandbox_guard
        return sandbox_guard
    except Exception as exc:                     # noqa: BLE001 - 护栏失败不阻塞脚本
        print(f"[sandbox] 护栏加载失败，脚本将在无护栏模式下运行: {exc}",
              file=sys.stderr)
        return None


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: sandbox_runner.py <script.py> [args...]", file=sys.stderr)
        return 2

    script = os.path.abspath(sys.argv[1])
    script_dir = os.path.dirname(script)
    sys.argv = [script] + sys.argv[2:]

    guard = _load_guard()
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    print(f"[sandbox] Python {sys.version.split()[0]} | cwd={os.getcwd()}")
    if guard is not None:
        print(guard.describe())

    try:
        with open(script, "r", encoding="utf-8") as fp:
            source = fp.read()
    except OSError as exc:
        print(f"[sandbox] 无法读取脚本: {exc}", file=sys.stderr)
        return 2

    try:
        code = compile(source, script, "exec")
    except SyntaxError:
        traceback.print_exc()
        return 1

    namespace = {
        "__name__": "__main__",
        "__file__": script,
        "__package__": None,
        "__spec__": None,
        "__builtins__": __builtins__,
        "__doc__": None,
    }
    try:
        exec(code, namespace)                   # noqa: S102 - 沙箱的唯一目的
    except SystemExit as exc:
        status = exc.code
        if status is None:
            return 0
        if isinstance(status, int):
            return status
        print(status, file=sys.stderr)
        return 1
    except BaseException:                       # noqa: BLE001 - 完整反馈给父进程
        traceback.print_exc()
        return 1
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:                       # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
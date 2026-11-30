"""临时校验：命令行解析器对 python 脚本的支持。"""
from harness.command_parser import build_report, parse_commands

TEXT = """说明如下：
```harness
{"language": "python", "script": "print(1+1)", "reason": "算加法", "timeout": 30}
```
```python
print(2 + 2)
```
```powershell
Get-Date
```
"""


def main() -> int:
    specs = parse_commands(TEXT)
    for spec in specs:
        print(f"kind={spec.kind!r} lang={spec.language!r} "
              f"hint={spec.shell_hint!r} src={spec.source!r} cmd={spec.command!r}")
    assert len(specs) == 3, specs
    assert specs[0].kind == "python" and specs[0].timeout == 30
    assert specs[0].command == "print(1+1)"
    assert specs[1].kind == "python" and specs[1].source == "fenced"
    assert specs[2].kind == "shell" and specs[2].shell_hint == "powershell"
    report = build_report(specs[0], {
        "status": "succeeded", "exit_code": 0, "elapsed": 0.1,
        "stdout": "2", "stderr": "", "cwd": "C:/tmp",
        "sandbox_dir": "C:/tmp/run1", "program": "python.exe",
        "interpreter_source": "PATH 中的 Python",
    })
    assert "sandbox_dir: C:/tmp/run1" in report
    assert "language: python" in report
    no_python = parse_commands("```python\nprint(1)\n```", extract_python=False)
    assert not no_python, no_python
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
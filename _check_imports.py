import ast
from pathlib import Path

for f in ["harness/ui/main_window.py", "harness/ui/theme.py",
          "harness/ui/chat_bubble.py"]:
    src = Path(f).read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                names[a.asname or a.name.split(".")[0]] = n.lineno
        elif isinstance(n, ast.ImportFrom):
            for a in n.names:
                names[a.asname or a.name] = n.lineno
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    used |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    unused = [(k, v) for k, v in names.items()
              if k not in used and k != "annotations"]
    print(f, unused)
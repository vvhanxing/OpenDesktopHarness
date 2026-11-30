import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import sys, time, traceback

from PySide6.QtWidgets import QApplication
from harness.config import APP_NAME, ORG_NAME

QApplication.setOrganizationName(ORG_NAME)
QApplication.setApplicationName(APP_NAME)
app = QApplication(sys.argv)


def spin(seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


try:
    from harness.ui.main_window import MainWindow
    w = MainWindow()
    w.show()
    print("api_key configured:", bool(w.cfg.api_key), "user:", w.cfg.user)
    spin(6)  # 等待远程 conversations 返回
    print("[1] cache entries:")
    for cid, e in w._conversation_cache.items():
        print("   ", cid[:12], "| server:", e["server"], "| title:", e["title"][:40],
              "| local msgs:", len(w.history.messages(cid)))
    print("    conv_list rows:", w.conv_list.count())

    real = [cid for cid, e in w._conversation_cache.items() if e["server"]]
    if real:
        cid = real[0]
        w.open_conversation(cid)
        spin(6)
        bubbles = [w.chat_layout.itemAt(i).widget() for i in range(w.chat_layout.count())]
        bubbles = [b for b in bubbles if b is not None and b is not w.empty_state]
        print("[2] opened", cid[:12], "loaded:", w.loaded_conversation_id == cid,
              "bubbles:", len(bubbles))
        for b in bubbles[:12]:
            print("     -", b.role, "|", b.text()[:60].replace("\n", " "))
    else:
        print("[2] 无远程会话可点击")
    print("LIVE TEST DONE")
except Exception:
    traceback.print_exc()
    print("LIVE TEST FAILED")

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import sys, time, traceback

from PySide6.QtCore import QCoreApplication, QThread
from PySide6.QtWidgets import QApplication
from harness.config import APP_NAME, ORG_NAME

QApplication.setOrganizationName(ORG_NAME)
QApplication.setApplicationName(APP_NAME)
app = QApplication(sys.argv)
main_thread = app.thread()


def spin(seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


try:
    from harness.ui.main_window import MainWindow

    # 监视关键回调所在线程
    w = MainWindow()
    results = []

    orig_loaded = w._on_conversations_loaded
    def spy_loaded(data):
        results.append(("conv_loaded", QThread.currentThread() is main_thread))
        return orig_loaded(data)
    w._on_conversations_loaded = spy_loaded

    orig_render = w._render_conversation_list
    def spy_render():
        results.append(("render_list", QThread.currentThread() is main_thread))
        return orig_render()
    w._render_conversation_list = spy_render

    orig_msgs = w._on_messages_loaded
    def spy_msgs(cid, data):
        results.append(("msgs_loaded", QThread.currentThread() is main_thread))
        return orig_msgs(cid, data)
    w._on_messages_loaded = spy_msgs

    w.show()
    spin(8)
    print("[threads]", results)

    real = [cid for cid, e in w._conversation_cache.items()]
    print("[cache]", [(c[:10], e["title"][:30], e["server"]) for c, e in w._conversation_cache.items()])
    print("[rows]", w.conv_list.count())

    # 点击一个真实会话
    target = None
    for cid, e in w._conversation_cache.items():
        if e["server"]:
            target = cid
            break
    target = target or (real[0] if real else None)
    if target:
        results.clear()
        w.open_conversation(target)
        spin(8)
        print("[click threads]", results)
        bubbles = []
        for i in range(w.chat_layout.count()):
            wd = w.chat_layout.itemAt(i).widget()
            if wd is not None and wd is not w.empty_state:
                bubbles.append(wd)
        print("[bubbles]", len(bubbles), [b.role for b in bubbles][:20])
    print("THREAD TEST DONE")
except Exception:
    traceback.print_exc()
    print("THREAD TEST FAILED")

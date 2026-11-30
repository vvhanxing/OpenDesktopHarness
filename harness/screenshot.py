"""桌面截屏：让模型通过 harness 协议自主检查界面 / 任务的实时执行状态。

- 使用 Qt 的 ``QScreen.grabWindow`` 截取整屏（多屏时为主屏，region=crop 可截取指定区域），
  不引入 Pillow 等额外依赖；
- 截图保存到「配置目录/screenshots」，文件名带时间戳；
- 图片路径会放进执行结果（``result["screenshot_path"]``），由主窗口在本轮 harness
  闭环中按 OpenAI 多模态内容回传给模型，实现「AI 自己截图检查执行情况」。
"""
from __future__ import annotations

import os
import time
import uuid
from typing import Optional, Tuple

from .config import AppConfig

MAX_SCREENSHOT_WIDTH = 1280          # 截图宽度上限，避免超大图吃掉太多 token


def screenshots_dir(cfg: AppConfig) -> str:
    path = os.path.join(os.path.dirname(cfg.config_path), "screenshots")
    os.makedirs(path, exist_ok=True)
    return path


def _parse_region(region: str) -> Optional[Tuple[int, int, int, int]]:
    """把 region 文本解析为 (x, y, w, h)；'full' / 无法解析时返回 None。"""
    region = (region or "").strip()
    if not region or region.lower() in ("full", "screen", "desktop", "all", "主屏", "全部"):
        return None
    parts = [p.strip() for p in str(region).replace("+", ",").split(",")]
    if len(parts) != 4:
        return None
    try:
        x, y, w, h = (int(p) for p in parts)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return x, y, w, h


def capture_screenshot(cfg: AppConfig, region: str = "full",
                       filename: str = "", delay: int = 0) -> str:
    """截取屏幕并保存为 PNG，返回图片绝对路径。

    region 支持 'full'（整屏）或 'x,y,w,h'（区域裁剪）。失败时抛 RuntimeError。
    """
    if delay > 0:
        time.sleep(min(delay, 600))
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    screen = QGuiApplication.primaryScreen()
    if screen is None:
        raise RuntimeError("当前会话没有可用的屏幕，无法截屏")
    rect = _parse_region(region)
    if rect is not None:
        pixmap = screen.grabWindow(0, *rect)
    else:
        pixmap = screen.grabWindow(0)
    if pixmap.isNull():
        raise RuntimeError("截屏失败：QScreen.grabWindow 返回了空图像")
    if pixmap.width() > MAX_SCREENSHOT_WIDTH:
        pixmap = pixmap.scaledToWidth(
            MAX_SCREENSHOT_WIDTH, Qt.TransformationMode.SmoothTransformation)

    name = (filename or "").strip()
    if not name:
        name = f"screenshot_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    if not name.lower().endswith(".png"):
        name += ".png"
    path = os.path.join(screenshots_dir(cfg), name)
    if not pixmap.save(path, "PNG"):
        raise RuntimeError(f"截图保存失败: {path}")
    return path
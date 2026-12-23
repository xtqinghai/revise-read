"""Build a local .app on the target Mac, including the offline OCR models."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> None:
    if sys.platform != "darwin":
        raise SystemExit("请在目标 Mac 上构建应用。")

    import PyInstaller.__main__
    import qtawesome as qta
    from PIL import Image
    from PySide6.QtWidgets import QApplication

    root = Path(__file__).resolve().parents[1]
    build = root / "build" / "macos"
    build.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    icon = build / "reading_notes.icns"
    png = build / "reading_notes.png"
    reader = qta.icon("fa5s.book-reader", color="#0b65d8")
    if not reader.pixmap(1024, 1024).save(str(png)):
        raise RuntimeError("应用图标生成失败")
    with Image.open(png) as picture:
        picture.save(icon)
    app.quit()
    PyInstaller.__main__.run([
        "--windowed", "--onedir", "--name", "读书笔记",
        "--osx-bundle-identifier", "com.readingnotes.desktop",
        "--icon", str(icon), "--specpath", str(build),
        "--workpath", str(build / "work"), "--distpath", str(root / "dist"),
        "--paths", str(root / "src"),
        "--collect-data", "qtawesome",
        "--collect-all", "rapidocr_onnxruntime",
        "--collect-binaries", "onnxruntime",
        "--hidden-import", "AppKit", "--hidden-import", "Quartz",
        "--hidden-import", "Foundation", "--hidden-import", "CoreFoundation",
        str(root / "src" / "reading_notes" / "__main__.py"),
    ])
    print(f"构建完成，请打开 {root / 'dist' / '读书笔记.app'}")


if __name__ == "__main__":
    main()

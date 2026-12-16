"""The Microsoft Store package's logos, drawn from assets/brand/logo.svg.

    python packaging/msix_assets.py <folder>

Every copy of the logo is that drawing at a size (tests/test_brand_logo.py);
these are too, with no tile behind the 44 px ones so the taskbar and Start
menu show the mark itself.
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MASTER = os.path.join(ROOT, "assets", "brand", "logo.svg")
SIZES = {"StoreLogo": 50, "Square44x44Logo": 44, "Square150x150Logo": 150}
SIZES.update({"Square44x44Logo.targetsize-%d_altform-unplated" % s: s
              for s in (16, 24, 32, 48, 256)})


def write(folder):
    """Draws each logo into folder; returns the files written."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    renderer = QSvgRenderer(MASTER)
    if not renderer.isValid():
        raise RuntimeError("assets/brand/logo.svg does not parse")
    os.makedirs(folder, exist_ok=True)
    written = []
    for name, size in SIZES.items():
        img = QImage(size, size, QImage.Format_RGBA8888_Premultiplied)
        img.fill(Qt.transparent)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.Antialiasing, True)
        renderer.render(painter)
        painter.end()
        path = os.path.join(folder, name + ".png")
        if not img.save(path):
            raise RuntimeError("could not write " + path)
        written.append(path)
    return written


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python packaging/msix_assets.py <folder>")
    for p in write(sys.argv[1]):
        print(p)

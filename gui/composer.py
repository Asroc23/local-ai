from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPlainTextEdit


class Composer(QPlainTextEdit):
    returnPressed = Signal()
    pdfDropped = Signal(object)

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(46)
        self.setMaximumHeight(150)
        self.textChanged.connect(self._resize)
        self._resize()

    def text(self):
        return self.toPlainText()

    def setText(self, text):
        self.setPlainText(text)

    def _resize(self):
        height = int(self.document().size().height() + 22)
        self.setFixedHeight(max(46, min(150, height)))

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.returnPressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if urls and all(url.isLocalFile() and url.toLocalFile().lower().endswith('.pdf') for url in urls):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls and all(url.isLocalFile() and url.toLocalFile().lower().endswith('.pdf') for url in urls):
            self.pdfDropped.emit([url.toLocalFile() for url in urls])
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

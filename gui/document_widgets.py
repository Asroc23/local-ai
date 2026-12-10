"""Componentes compactos para documentos y fuentes recuperadas."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QLabel, QHBoxLayout, QVBoxLayout, QSizePolicy
from PySide6.QtSvgWidgets import QSvgWidget
from gui.theme import ASSETS


class NombreElidido(QLabel):
    def __init__(self, texto):
        super().__init__()
        self.completo = str(texto)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(self.completo)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._actualizar()

    def _actualizar(self):
        self.setText(self.fontMetrics().elidedText(self.completo, Qt.TextElideMode.ElideRight, max(0, self.width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._actualizar()


def icono_pdf():
    icono = QSvgWidget(str(ASSETS / 'icons' / 'pdf.svg'))
    icono.setFixedSize(24, 24)
    return icono


class DocumentoIncorporado(QWidget):
    def __init__(self, nombre):
        super().__init__()
        self.setObjectName('documento_incorporado_fila')
        exterior = QHBoxLayout(self)
        exterior.setContentsMargins(24, 3, 24, 3)
        exterior.addStretch(1)
        tarjeta = QWidget()
        tarjeta.setObjectName('documento_incorporado')
        tarjeta.setMaximumWidth(420)
        tarjeta.setMinimumWidth(120)
        tarjeta.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        fila = QHBoxLayout(tarjeta)
        fila.setContentsMargins(10, 6, 10, 6)
        fila.setSpacing(8)
        fila.addWidget(icono_pdf())
        textos = QVBoxLayout()
        textos.setSpacing(0)
        self.nombre = NombreElidido(nombre)
        self.nombre.setObjectName('documento_nombre')
        textos.addWidget(self.nombre)
        subtitulo = QLabel('PDF · Incorporado')
        subtitulo.setObjectName('documento_secundario')
        textos.addWidget(subtitulo)
        fila.addLayout(textos, 1)
        deseado = min(420, max(150, self.nombre.fontMetrics().horizontalAdvance(nombre) + 60))
        tarjeta.setMaximumWidth(deseado)
        exterior.addWidget(tarjeta, 0, Qt.AlignmentFlag.AlignRight)
        self.tarjeta = tarjeta


class FuentesDocumentales(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName('fuentes_documentales')
        self.layout_fuentes = QVBoxLayout(self)
        self.layout_fuentes.setContentsMargins(10, 8, 10, 8)
        self.layout_fuentes.setSpacing(4)
        self.hide()

    def establecer(self, fuentes):
        while self.layout_fuentes.count():
            item = self.layout_fuentes.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not fuentes:
            self.hide()
            return
        encabezado = QLabel(f'Fuentes documentales · {len(fuentes)} fragmentos')
        encabezado.setObjectName('fuentes_titulo')
        self.layout_fuentes.addWidget(encabezado)
        for fuente in fuentes:
            fila = QWidget()
            h = QHBoxLayout(fila)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(7)
            ico = icono_pdf()
            ico.setFixedSize(18, 18)
            h.addWidget(ico)
            nombre = NombreElidido(fuente['nombre'])
            h.addWidget(nombre, 1)
            detalle = QLabel(f"[{fuente['id']}] · página {fuente['pagina']} · " + ('Citada' if fuente['citada'] else 'Recuperada'))
            detalle.setObjectName('fuentes_detalle')
            detalle.setTextFormat(Qt.TextFormat.PlainText)
            h.addWidget(detalle)
            self.layout_fuentes.addWidget(fila)
        nota = QLabel('Identificadores comprobados. Respaldo semántico no verificado.')
        nota.setObjectName('fuentes_nota')
        nota.setWordWrap(True)
        self.layout_fuentes.addWidget(nota)
        self.show()

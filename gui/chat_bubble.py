from gui.theme import ASSETS
from gui.highlighter import CodeHighlighter

# ==========================================
# BURBUJA DE CHAT
# ==========================================

import re
import math
import markdown
import html as html_lib
from html.parser import HTMLParser
from gui import performance

from PySide6.QtCore import Qt, QTimer, QMimeData
from PySide6.QtGui import QPixmap, QTextDocument, QTextCursor, QTextLength, QTextOption, QTextTable, QFontMetricsF
from PySide6.QtWidgets import (
    QWidget,
    QLabel,
    QTextBrowser,
    QHBoxLayout,
    QVBoxLayout,
    QSizePolicy,
    QTextEdit,
    QPlainTextEdit,
    QFrame,
    QPushButton,
    QApplication,
)


def identificar_bloques_codigo(texto):
    """Devuelve las posiciones de bloques completos y del último abierto.

    Las posiciones apuntan al texto original para conservar sus saltos de línea.
    """
    lineas = texto.splitlines(keepends=True)
    posicion = 0
    apertura = None

    for linea in lineas:
        cuerpo = linea.rstrip("\r\n")
        if apertura is None:
            coincidencia = re.fullmatch(r" {0,3}(`{3,})([^`]*)", cuerpo)
            if coincidencia and len(linea) > len(cuerpo):
                apertura = (posicion, posicion + len(linea),
                            len(coincidencia.group(1)),
                            coincidencia.group(2).strip())
        else:
            cierre = re.fullmatch(r" {0,3}(`{3,})[ \t]*", cuerpo)
            if cierre and len(cierre.group(1)) >= apertura[2]:
                yield (*apertura, posicion, posicion + len(linea))
                apertura = None
        posicion += len(linea)

    if apertura is not None:
        yield (*apertura, None, len(texto))


def normalizar_tablas_markdown(texto):
    """Normaliza tablas sin modificar el contenido de bloques literales."""
    partes = []
    posicion = 0
    for inicio, inicio_codigo, _, etiqueta, fin_codigo, fin in identificar_bloques_codigo(texto):
        partes.append(_normalizar_tablas_texto(texto[posicion:inicio]))
        bloque = texto[inicio:fin]
        if fin_codigo is not None and etiqueta.lower() in ("", "markdown", "md", "text"):
            codigo = texto[inicio_codigo:fin_codigo]
            normalizado = _normalizar_tablas_texto(codigo)
            if re.search(r"(?m)^\| .+ \|\r?$", normalizado) and re.search(
                r"(?m)^\|\s*:?-{3,}:?\s*\|", normalizado
            ):
                bloque = normalizado
                if fin < len(texto) and not bloque.endswith("\n"):
                    bloque += "\n"
        partes.append(bloque)
        posicion = fin
    partes.append(_normalizar_tablas_texto(texto[posicion:]))
    return "".join(partes)


def _separar_celdas_tabla(linea):
    """Divide únicamente en barras que no están escapadas ni dentro de código."""
    texto = linea.strip()
    celdas = []
    inicio = 0
    i = 0
    codigo = 0
    separadores = []
    while i < len(texto):
        if texto[i] == "\\":
            i += 2
            continue
        if texto[i] == "`":
            fin = i
            while fin < len(texto) and texto[fin] == "`":
                fin += 1
            longitud = fin - i
            if codigo == 0:
                # Una apertura sin cierre se conserva como texto literal.
                cierre = re.search(r"(?<!`)`{" + str(longitud) + r"}(?!`)", texto[fin:])
                if cierre:
                    codigo = longitud
            elif codigo == longitud:
                codigo = 0
            i = fin
            continue
        if texto[i] == "|" and not codigo:
            separadores.append(i)
        i += 1

    if not separadores:
        return None
    for posicion in separadores:
        celdas.append(texto[inicio:posicion].strip())
        inicio = posicion + 1
    celdas.append(texto[inicio:].strip())
    if separadores[0] == 0:
        celdas.pop(0)
    if separadores[-1] == len(texto) - 1:
        celdas.pop()
    return celdas


def _normalizar_tablas_texto(texto):
    lineas = texto.splitlines()
    resultado = []
    i = 0

    while i < len(lineas):
        separador = (_separar_celdas_tabla(lineas[i + 1])
                     if i + 1 < len(lineas) else None)
        es_separador = (separador is not None and len(separador) >= 2
                        and all(re.fullmatch(r":?-{3,}:?", c) for c in separador))
        if not es_separador:
            resultado.append(lineas[i])
            i += 1
            continue

        encabezado_original = lineas[i]
        prefijo = ""
        # Un prefijo con dos puntos y una barra inicial separa de forma clara
        # la introducción del encabezado, incluso dentro de un elemento de lista.
        coincidencia = re.match(r"^(.*?:\*{0,2})\s+(\|.*)$", encabezado_original)
        if coincidencia:
            prefijo, encabezado_original = coincidencia.groups()
        encabezado = _separar_celdas_tabla(encabezado_original)
        if not encabezado or len(encabezado) < 2:
            resultado.append(lineas[i])
            i += 1
            continue

        filas = []
        j = i + 2
        while j < len(lineas) and lineas[j].strip():
            fila = _separar_celdas_tabla(lineas[j])
            if fila is None:
                break
            # No incorporar el encabezado de otra tabla contigua.
            siguiente = (_separar_celdas_tabla(lineas[j + 1])
                         if j + 1 < len(lineas) else None)
            if siguiente and all(re.fullmatch(r":?-{3,}:?", c) for c in siguiente):
                break
            filas.append(fila)
            j += 1

        columnas = len(encabezado)
        # Una fila sobrante no puede truncarse: preservar la tabla íntegra
        # como texto preformateado. También se preservan separadores cuyo
        # exceso de alineaciones diferentes no pueda atribuirse con certeza.
        ambiguo = any(len(fila) > columnas for fila in filas)
        if len(separador) > columnas and len(set(separador)) > 1:
            ambiguo = True
        if ambiguo:
            literal = "\n".join(lineas[i:j])
            resultado.append("<pre>" + html_lib.escape(literal).replace("\n", "&#10;") + "</pre>")
            i = j
            continue

        if prefijo:
            resultado.extend((prefijo, ""))
        separador = separador[:columnas] + ["---"] * max(0, columnas - len(separador))
        resultado.append("| " + " | ".join(encabezado) + " |")
        resultado.append("| " + " | ".join(separador) + " |")
        for fila in filas:
            fila = fila + [""] * (columnas - len(fila))
            resultado.append("| " + " | ".join(fila) + " |")
        if j < len(lineas) and lineas[j].strip():
            resultado.append("")
        i = j

    resultado = "\n".join(resultado)
    if texto.endswith("\n") and not resultado.endswith("\n"):
        resultado += "\n"
    return resultado

def normalizar_listas_inequivocas(texto):
    """Separa listas consecutivas de un párrafo anterior para el renderizador."""
    lineas = texto.splitlines(keepends=True)
    patron = re.compile(r'^ {0,3}[-*+]\s+\S')
    resultado = []
    dentro_de_codigo = False
    for indice, linea in enumerate(lineas):
        if re.match(r'^ {0,3}`{3,}', linea):
            dentro_de_codigo = not dentro_de_codigo
        if (not dentro_de_codigo and indice and indice + 1 < len(lineas) and patron.match(linea)
                and patron.match(lineas[indice + 1]) and lineas[indice - 1].strip()
                and not patron.match(lineas[indice - 1])
                and not re.match(r'^ {0,3}#{1,6}\s', lineas[indice - 1])):
            resultado.append('\n')
        resultado.append(linea)
    return ''.join(resultado)


def html_tipografico(html):
    """Evita el escalado predeterminado de h1–h6 de QTextDocument."""
    tamanos = {'1': 22, '2': 19, '3': 17, '4': 15, '5': 15, '6': 15}
    html = re.sub(r'<h([1-6])(?:\s[^>]*)?>',
                  lambda m: f'<p style="font-size:{tamanos[m.group(1)]}px; font-weight:600; margin-top:8px; margin-bottom:4px;">', html)
    return re.sub(r'</h[1-6]>', '</p>', html)


def configurar_documento(navegador):
    from PySide6.QtGui import QFontDatabase
    fuente = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
    fuente.setPixelSize(14)
    navegador.document().setDefaultFont(fuente)
    navegador.document().setDefaultStyleSheet(
        'p {font-size:14px; font-weight:400; margin-top:4px; margin-bottom:6px; line-height:125%;}'
        'li {font-size:14px; line-height:125%;} strong, b {font-weight:600;}'
        'th {font-size:14px; font-weight:600;} td {font-size:14px; font-weight:400;}')


class BloqueCodigo(QFrame):

    def __init__(self, codigo, lenguaje="Código", parent=None):
        super().__init__(parent)

        self.codigo = codigo
        self.lenguaje = lenguaje.upper()

        self.setObjectName("bloqueCodigo")
        self.setStyleSheet('')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.setSpacing(4)

        encabezado = QHBoxLayout()

        etiqueta = QLabel(self.lenguaje)

        self.boton_copiar = QPushButton("Copiar código")
        self.boton_copiar.setCursor(
            Qt.CursorShape.PointingHandCursor
        )
        self.boton_copiar.clicked.connect(
            self.copiar_codigo
        )
        self.temporizador_copia = QTimer(self)
        self.temporizador_copia.setSingleShot(True)
        self.temporizador_copia.timeout.connect(self.restaurar_boton)

        encabezado.addWidget(etiqueta)
        encabezado.addStretch()
        encabezado.addWidget(self.boton_copiar)

        layout.addLayout(encabezado)

        self.editor = QPlainTextEdit()
        from PySide6.QtGui import QFontDatabase
        fuente_codigo = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        fuente_codigo.setPixelSize(13)
        self.editor.setFont(fuente_codigo)
        self.editor.setReadOnly(True)
        self.editor.setPlainText(self.codigo)
        self.highlighter = CodeHighlighter(self.editor.document(), lenguaje)
        self.editor.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.NoWrap
        )
        self.editor.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.editor.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        layout.addWidget(self.editor)
        self.temporizador_ajuste = QTimer(self)
        self.temporizador_ajuste.setSingleShot(True)
        self.temporizador_ajuste.timeout.connect(self.ajustar_altura)
        self.editor.horizontalScrollBar().rangeChanged.connect(self._programar_ajuste)
        self.ajustar_altura()
        self.temporizador_ajuste.start(0)

    def _programar_ajuste(self, *args):
        self.temporizador_ajuste.start(0)

    def ajustar_altura(self):
        editor = self.editor
        lineas = max(1, editor.document().blockCount())
        margen = editor.document().documentMargin()
        barra = editor.horizontalScrollBar()
        altura_barra = barra.sizeHint().height() if barra.maximum() > 0 else 0
        altura_linea = math.ceil(QFontMetricsF(editor.font()).lineSpacing())
        altura = (lineas * altura_linea + 2 * margen
                  + 2 * editor.frameWidth() + altura_barra + 8)
        altura = max(48, min(int(altura), 420))
        if editor.minimumHeight() != altura or editor.maximumHeight() != altura:
            editor.setFixedHeight(altura)


    def copiar_codigo(self):
        QApplication.clipboard().setText(self.codigo)

        self.boton_copiar.setText("✓ Copiado")

        self.temporizador_copia.start(1800)

    def restaurar_boton(self):
        self.boton_copiar.setText("Copiar código")



class _LectorCeldasTabla(HTMLParser):
    """Extrae el texto de filas y celdas sin perder entidades ni celdas vacías."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.filas = []
        self.fila = None
        self.celda = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.fila = []
            self.filas.append(self.fila)
        elif tag in ("td", "th") and self.fila is not None:
            self.celda = []
            self.fila.append(self.celda)
        elif tag == "br" and self.celda is not None:
            self.celda.append("\n")

    def handle_data(self, texto):
        if self.celda is not None:
            self.celda.append(texto)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.celda = None
        elif tag == "tr":
            self.fila = None

    def texto_tabulado(self):
        return "\n".join("\t".join("".join(celda) for celda in fila)
                         for fila in self.filas)


class BloqueTabla(QFrame):
    """Tabla autónoma con sus formatos de copia y temporizador propios."""

    def __init__(self, tabla_html, parent=None):
        super().__init__(parent)
        self.tabla_html = tabla_html
        lector = _LectorCeldasTabla()
        lector.feed(tabla_html)
        self.texto_plano = lector.texto_tabulado()
        self.filas = [["".join(celda) for celda in fila] for fila in lector.filas]
        self._pesos_tabla = None
        self._clave_pesos = None
        self.setObjectName("bloqueTabla")
        self.setStyleSheet('QTextBrowser { background: palette(base); }')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        encabezado = QHBoxLayout()
        encabezado.addWidget(QLabel("TABLA"))
        encabezado.addStretch()
        self.boton_copiar = QPushButton("Copiar tabla")
        self.boton_copiar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.boton_copiar.clicked.connect(self.copiar_tabla)
        encabezado.addWidget(self.boton_copiar)
        layout.addLayout(encabezado)
        self.navegador = QTextBrowser(self)
        configurar_documento(self.navegador)
        self.navegador.setReadOnly(True)
        self.navegador.setOpenExternalLinks(False)
        self.navegador.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.navegador.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.navegador.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.aplicar_tema()
        opcion = self.navegador.document().defaultTextOption()
        opcion.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.navegador.document().setDefaultTextOption(opcion)
        layout.addWidget(self.navegador)
        self.temporizador_copia = QTimer(self)
        self.temporizador_copia.setSingleShot(True)
        self.temporizador_copia.timeout.connect(self.restaurar_boton)
        self.temporizador_ajuste = QTimer(self)
        self.temporizador_ajuste.setSingleShot(True)
        self.temporizador_ajuste.timeout.connect(self.ajustar_altura)
        self.navegador.horizontalScrollBar().rangeChanged.connect(
            lambda *_: self.temporizador_ajuste.start(0))
        self.temporizador_ajuste.start(0)

    def aplicar_tema(self):
        from gui.theme import PALETTES
        app = QApplication.instance()
        tema = app.property('local_ai_theme') if app else None
        p = PALETTES.get(tema, PALETTES['claro'])
        html = self.tabla_html.replace('<th style="', f'<th bgcolor="{p["selected"]}" style="color:{p["text"]}; ')
        html = html.replace('<td style="', f'<td bgcolor="{p["bg"]}" style="color:{p["text"]}; ')
        self.navegador.setHtml(html)
        if hasattr(self, 'temporizador_ajuste'):
            self.temporizador_ajuste.start(0)

    def copiar_tabla(self):
        datos = QMimeData()
        datos.setHtml(self.tabla_html)
        datos.setText(self.texto_plano)
        QApplication.clipboard().setMimeData(datos)
        self.boton_copiar.setText("✓ Copiada")
        self.temporizador_copia.start(1800)

    def restaurar_boton(self):
        self.boton_copiar.setText("Copiar tabla")

    def ajustar_altura(self):
        documento = self.navegador.document()
        tablas = [f for f in documento.rootFrame().childFrames() if isinstance(f, QTextTable)]
        if not tablas:
            return
        tabla = tablas[0]
        columnas = tabla.columns()
        if not columnas:
            return
        disponible = max(1, self.navegador.viewport().width() - 2)
        # Las tablas con muchas columnas mantienen un ancho mínimo por columna.
        ancho = max(disponible, columnas * 110)
        clave = (columnas, self.navegador.font().toString())
        if self._clave_pesos != clave:
            metricas = self.navegador.fontMetrics()
            self._pesos_tabla = [
                max(110, min(320, max(
                    (metricas.horizontalAdvance(fila[columna])
                     for fila in self.filas if columna < len(fila)), default=0
                ) + 24))
                for columna in range(columnas)
            ]
            self._clave_pesos = clave
        pesos = self._pesos_tabla
        extra = max(0, ancho - columnas * 110)
        suma = sum(pesos)
        porcentajes = [(110 + extra * peso / suma) * 100 / ancho for peso in pesos]
        formato = tabla.format()
        from gui.theme import PALETTES
        from PySide6.QtGui import QColor
        tema = QApplication.instance().property('local_ai_theme')
        formato.setBorderBrush(QColor(PALETTES.get(tema, PALETTES['claro'])['border']))
        formato.setColumnWidthConstraints([
            QTextLength(QTextLength.Type.PercentageLength, porcentaje)
            for porcentaje in porcentajes
        ])
        tabla.setFormat(formato)
        documento.setTextWidth(ancho)
        altura = min(420, max(60, int(documento.size().height()) + 20))
        if self.navegador.minimumHeight() != altura or self.navegador.maximumHeight() != altura:
            self.navegador.setFixedHeight(altura)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.temporizador_ajuste.start(0)

class MensajeMarkdown(QWidget):

    ALTURA_MINIMA = 42
    ALTURA_MAXIMA = 10000

    def __init__(self, parent=None):
        super().__init__(parent)

        self.html_renderizado = ""
        self._perf_generacion = None
        self.bloques_codigo = []
        self.bloques_tabla = []
        self.temporizador_ajuste = QTimer(self)
        self.temporizador_ajuste.setSingleShot(True)
        self.temporizador_ajuste.timeout.connect(self.ajustar_todos_fragmentos)

        self.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Preferred
        )

        self.layout_contenido = QVBoxLayout(self)
        self.layout_contenido.setContentsMargins(0, 0, 0, 0)
        self.layout_contenido.setSpacing(8)
        self.streaming_browser = None
        self._stream_pendiente = ""
        self._stream_provisional = None

    def limpiar_contenido(self):
        while self.layout_contenido.count():
            elemento = self.layout_contenido.takeAt(0)
            widget = elemento.widget()

            if widget is not None:
                widget.deleteLater()

        self.bloques_codigo.clear()
        self.bloques_tabla.clear()
        self.streaming_browser = None
        self._stream_pendiente = ""
        self._stream_provisional = None

    def agregar_texto_streaming(self, texto):
        """Añade al documento provisional estable; el formato se aplica al terminar."""
        if not texto:
            return
        if self.streaming_browser is None:
            self.limpiar_contenido()
            navegador = QTextBrowser(self)
            navegador.setReadOnly(True)
            navegador.setOpenExternalLinks(False)
            navegador.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            navegador.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            navegador.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            navegador.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            navegador.document().setDocumentMargin(4)
            self.streaming_browser = navegador
            self.layout_contenido.addWidget(navegador)
        cursor = QTextCursor(self.streaming_browser.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(texto)
        self.ajustar_fragmento(self.streaming_browser)

    def formatear_tablas(self, html):

        def formatear_tabla(match):
            tabla = match.group(0)

            tabla = re.sub(
                r"<table\b[^>]*>",
                '<table border="1" cellspacing="0" cellpadding="4" '
                'width="100%" '
                'style="width:100%; border-collapse:collapse; '
                'table-layout:fixed;">',
                tabla,
                count=1,
                flags=re.IGNORECASE,
            )

            def formatear_celda(match):
                etiqueta = match.group(1).lower()
                alineacion = re.search(
                    r"text-align\s*:\s*(left|center|right)",
                    match.group(0), re.IGNORECASE
                )
                alineacion_css = (
                    f"text-align:{alineacion.group(1).lower()}; "
                    if alineacion else ""
                )
                if etiqueta == "th":
                    return f'<th style="font-weight:bold; {alineacion_css}padding:4px;">'
                return f'<td style="{alineacion_css}padding:4px;">'

            tabla = re.sub(
                r"<(th|td)\b[^>]*>", formatear_celda, tabla,
                flags=re.IGNORECASE,
            )

            return tabla

        return re.sub(
            r"<table\b[^>]*>.*?</table>",
            formatear_tabla,
            html,
            flags=re.IGNORECASE | re.DOTALL,
        )

    def crear_fragmento_texto(self, contenido):

        if not contenido.strip():
            return ""

        with performance.medir(self._perf_generacion, "markdown_html_ms"):
            html = markdown.markdown(
                normalizar_listas_inequivocas(contenido),
                extensions=[
                    "tables",
                    "fenced_code",
                    "nl2br",
                ],
            )
            html = self.formatear_tablas(html)

        # Separar las tablas una vez convertido Markdown, sin duplicar HTML.
        posicion = 0
        for coincidencia in re.finditer(
            r"<table\b[^>]*>.*?</table>", html, flags=re.IGNORECASE | re.DOTALL
        ):
            self._crear_navegador_html(html[posicion:coincidencia.start()])
            with performance.medir(self._perf_generacion, "widgets_tabla_ms"):
                bloque = BloqueTabla(coincidencia.group(0), self)
                self.bloques_tabla.append(bloque)
                self.layout_contenido.addWidget(bloque)
            posicion = coincidencia.end()
        self._crear_navegador_html(html[posicion:])
        self.temporizador_ajuste.start(0)

        return html

    def _crear_navegador_html(self, html):
        if not html.strip():
            return
        with performance.medir(self._perf_generacion, "widgets_texto_ms"):
            self._crear_navegador_html_medido(html)

    def _crear_navegador_html_medido(self, html):
        navegador = QTextBrowser(self)
        navegador.setReadOnly(True)
        navegador.setOpenExternalLinks(False)
        navegador.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        navegador.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        navegador.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        navegador.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        navegador.document().setDocumentMargin(4)
        configurar_documento(navegador)
        navegador.setHtml(html_tipografico(html))
        self.layout_contenido.addWidget(navegador)

    def ajustar_fragmento(self, navegador):

        if navegador is None:
            return

        ancho = navegador.viewport().width()

        if ancho <= 0:
            return

        documento = navegador.document()
        documento.setTextWidth(ancho)

        altura = int(documento.size().height()) + 24

        altura = max(
            self.ALTURA_MINIMA,
            altura
        )

        if navegador.minimumHeight() != altura or navegador.maximumHeight() != altura:
            navegador.setFixedHeight(altura)

    def resizeEvent(self, event):
        super().resizeEvent(event)

        self.temporizador_ajuste.start(0)

    def ajustar_todos_fragmentos(self):
        generacion_id = self._perf_generacion
        with performance.medir(generacion_id, "primer_ajuste_ms"):
            for indice in range(self.layout_contenido.count()):
                elemento = self.layout_contenido.itemAt(indice)
                widget = elemento.widget()

                if isinstance(widget, QTextBrowser):
                    self.ajustar_fragmento(widget)
        if generacion_id is not None:
            performance.marca(generacion_id, "primer_ajuste")
            self._perf_generacion = None

    def establecer_markdown(self, contenido):

        generacion_id = self._perf_generacion
        with performance.medir(generacion_id, "normalizacion_tablas_ms"):
            contenido = normalizar_tablas_markdown(contenido)

        self.limpiar_contenido()

        fragmentos_html = []
        posicion = 0

        with performance.medir(generacion_id, "separacion_codigo_ms"):
            bloques = list(identificar_bloques_codigo(contenido))
        for inicio, inicio_codigo, _, etiqueta, fin_codigo, fin in bloques:
            if fin_codigo is None:
                break

            texto_anterior = contenido[
                posicion:inicio
            ]

            html_texto = self.crear_fragmento_texto(
                texto_anterior
            )

            if html_texto:
                fragmentos_html.append(html_texto)

            lenguaje = (
                etiqueta
                or "Código"
            )

            codigo = contenido[inicio_codigo:fin_codigo]

            # Crear un widget independiente para este bloque.
            with performance.medir(generacion_id, "widgets_codigo_ms"):
                bloque = BloqueCodigo(
                    codigo=codigo,
                    lenguaje=lenguaje,
                    parent=self
                )
                self.bloques_codigo.append(bloque)
                self.layout_contenido.addWidget(bloque)

            # Mantener una representación HTML para que las
            # funciones existentes puedan detectar el código.
            lenguaje_html = html_lib.escape(lenguaje)

            codigo_html = html_lib.escape(codigo)

            fragmentos_html.append(
                '<pre><code class="language-'
                + lenguaje_html
                + '">'
                + codigo_html
                + '</code></pre>'
            )

            posicion = fin

        # Procesar el texto que aparece después del último bloque.
        texto_final = contenido[posicion:]

        html_final = self.crear_fragmento_texto(
            texto_final
        )

        if html_final:
            fragmentos_html.append(html_final)

        self.html_renderizado = "\n".join(
            fragmentos_html
        )
        performance.valor(generacion_id, "bloques_codigo", len(self.bloques_codigo))
        performance.valor(generacion_id, "tablas", len(self.bloques_tabla))

        self.temporizador_ajuste.start(0)


from backend.lmstudio_errors import MENSAJES_TIMEOUT


class ChatBubble(QWidget):

    def establecer_estado_generacion(self, estado, categoria=None):
        textos = {'cancelada': 'Generación detenida', 'interrumpida': 'Generación interrumpida',
                  'error': 'Error de recepción', 'error_guardado': 'No se pudo guardar la respuesta'}
        mensajes_error = {**MENSAJES_TIMEOUT, 'protocolo_sse': 'Error en el protocolo de transmisión.'}
        self.indicador_estado.setText(mensajes_error.get(categoria, textos.get(estado, '')) if estado == 'error' else textos.get(estado, ''))
        self.indicador_estado.setVisible(estado in textos)

    def establecer_aviso_generacion(self, texto):
        self.aviso_generacion.setText(texto)
        self.aviso_generacion.setVisible(bool(texto))

    def __init__(self, content, role):
        super().__init__()

        self.content = str(content)
        self.role = role

        self.crear_interfaz()

    # ==========================================
    # ACTUALIZAR CONTENIDO
    # ==========================================


    def actualizar_contenido(self, contenido):

        self.content = str(contenido)

        self.mensaje.establecer_markdown(
            self.content
        )

    # ==========================================
    # CREAR INTERFAZ
    # ==========================================

    def crear_interfaz(self):

        layout_principal = QHBoxLayout(self)

        layout_principal.setContentsMargins(
            24, 8, 24, 8
        )

        contenedor = QVBoxLayout()

        contenedor.setContentsMargins(
            0, 0, 0, 0
        )

        contenedor.setSpacing(3)
        self.indicador_estado = QLabel()
        self.indicador_estado.setStyleSheet('')
        self.indicador_estado.hide()
        self.aviso_generacion = QLabel()
        self.aviso_generacion.setWordWrap(True)
        self.aviso_generacion.setStyleSheet('')
        self.aviso_generacion.hide()

        # ==========================================
        # NOMBRE E ICONO
        # ==========================================

        nombre = QLabel(
            "Tú" if self.role == "user" else "Local AI"
        )

        icono = QLabel()

        pixmap = QPixmap(str(ASSETS / "local_ai.png"))

        if not pixmap.isNull():
            icono.setPixmap(
                pixmap.scaled(
                    28,
                    28,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

        # ==========================================
        # CONTENIDO
        # ==========================================

        self.mensaje = MensajeMarkdown()

        self.mensaje.setObjectName("mensaje")

        self.mensaje.setMinimumWidth(0)

        if self.role == "user":
            self.mensaje.setObjectName("mensajeUsuario")
            self.mensaje.setMaximumWidth(750)
            self.mensaje.setSizePolicy(
                QSizePolicy.Policy.Preferred,
                QSizePolicy.Policy.Preferred
            )
        else:
            # No permitir que el ancho natural de una tabla o código obligue
            # al contenedor de conversación a crecer fuera del viewport.
            self.mensaje.setSizePolicy(
                QSizePolicy.Policy.Ignored,
                QSizePolicy.Policy.Preferred
            )

        # ==========================================
        # MENSAJE DEL USUARIO
        # ==========================================

        if self.role == "user":

            nombre.setAlignment(
                Qt.AlignmentFlag.AlignRight
            )

            nombre.setStyleSheet('')

            self.mensaje.setStyleSheet('')

            contenedor.addWidget(nombre)
            contenedor.addWidget(self.mensaje)
            contenedor.addWidget(self.indicador_estado)
            contenedor.addWidget(self.aviso_generacion)

            layout_principal.addStretch()
            layout_principal.addLayout(contenedor)

        # ==========================================
        # MENSAJE DEL ASISTENTE
        # ==========================================

        else:

            nombre.setStyleSheet('')

            self.mensaje.setStyleSheet('QTextBrowser { background: transparent; border: none; }')

            # Encabezado del asistente.
            encabezado = QWidget()

            encabezado_layout = QHBoxLayout(encabezado)

            encabezado_layout.setContentsMargins(
                0, 0, 0, 0
            )

            encabezado_layout.setSpacing(6)

            encabezado_layout.addWidget(icono)
            encabezado_layout.addWidget(nombre)
            encabezado_layout.addStretch()


            contenedor.addWidget(encabezado)
            contenedor.addWidget(self.mensaje)
            contenedor.addWidget(self.indicador_estado)
            contenedor.addWidget(self.aviso_generacion)
            self.boton_copiar_respuesta = QPushButton('Copiar respuesta')
            self.boton_copiar_respuesta.setToolTip('Copiar texto original de la respuesta')
            self.boton_copiar_respuesta.clicked.connect(
                lambda: QApplication.clipboard().setText(self.content))
            contenedor.addWidget(self.boton_copiar_respuesta, 0, Qt.AlignmentFlag.AlignLeft)

            layout_principal.addLayout(contenedor, 1)

        # Cargar el contenido inicial.
        self.actualizar_contenido(self.content)

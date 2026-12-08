"""Regresiones de tablas con datos sintéticos, sin SQLite ni servicios externos."""
import os
import unittest
from html.parser import HTMLParser

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QTextBrowser
from gui.chat_bubble import ChatBubble, normalizar_tablas_markdown

APP = QApplication.instance() or QApplication([])


class LectorTablas(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tablas = []
        self.tabla = None
        self.fila = None
        self.celda = False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tabla = []
            self.tablas.append(self.tabla)
        elif tag == "tr" and self.tabla is not None:
            self.fila = []
            self.tabla.append(self.fila)
        elif tag in ("th", "td") and self.fila is not None:
            self.fila.append("")
            self.celda = True

    def handle_endtag(self, tag):
        if tag in ("th", "td"):
            self.celda = False
        elif tag == "tr":
            self.fila = None
        elif tag == "table":
            self.tabla = None

    def handle_data(self, data):
        if self.celda and self.fila:
            self.fila[-1] += data


def tablas(html):
    lector = LectorTablas()
    lector.feed(html)
    return lector.tablas


class RegresionTablas(unittest.TestCase):
    def setUp(self):
        self.widgets = []
        APP.clipboard().clear()

    def tearDown(self):
        APP.clipboard().clear()
        for widget in self.widgets:
            widget.close()
            widget.deleteLater()
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()

    def burbuja(self, texto):
        b = ChatBubble(texto, "assistant")
        self.widgets.append(b)
        APP.processEvents()
        return b

    def test_tabla_extensa_y_copia_con_todas_las_filas(self):
        filas = [f"| nombre{i} | valor{i} |" for i in range(40)]
        texto = "| A | B |\n| --- | --- |\n" + "\n".join(filas)
        b = self.burbuja(texto)
        self.assertEqual(len(tablas(b.mensaje.html_renderizado)[0]), 41)
        b.mensaje.bloques_tabla[0].copiar_tabla()
        mime = APP.clipboard().mimeData()
        self.assertEqual(len(tablas(mime.html())[0]), 41)
        self.assertIn("valor39", mime.text())
        navegadores = b.mensaje.findChildren(QTextBrowser)
        self.assertIn("valor39", navegadores[0].toPlainText())

    def test_tablas_antes_y_despues_de_codigo(self):
        t1 = "| A | B |\n| --- | --- |\n| uno | dos |"
        t2 = "| C | D |\n| --- | --- |\n| tres | cuatro |"
        b = self.burbuja(t1 + "\n\n```js\nx()\n```\n\n" + t2)
        self.assertEqual(len(tablas(b.mensaje.html_renderizado)), 2)
        self.assertEqual(len(b.mensaje.bloques_codigo), 1)
        self.assertEqual([len(t) for t in tablas(b.mensaje.html_renderizado)], [2, 2])

    def test_copia_independiente_primera_y_segunda_tabla(self):
        texto = "| A | B |\n| --- | --- |\n| primero | uno |\n\n| C | D |\n| --- | --- |\n| segundo | dos |"
        b = self.burbuja(texto)
        self.assertEqual(len(tablas(b.mensaje.html_renderizado)), 2)
        b.mensaje.bloques_tabla[0].copiar_tabla()
        self.assertIn("primero", APP.clipboard().text())
        self.assertNotIn("segundo", APP.clipboard().text())
        self.assertEqual(len(tablas(APP.clipboard().mimeData().html())), 1)
        b.mensaje.bloques_tabla[1].copiar_tabla()
        self.assertIn("segundo", APP.clipboard().text())
        self.assertNotIn("primero", APP.clipboard().text())

    def test_celdas_vacias(self):
        b = self.burbuja("| A | B |\n| --- | --- |\n| | x |\n| y | |")
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0], [["A", "B"], ["", "x"], ["y", ""]])

    def test_tabla_con_codigo_inline_sin_barras(self):
        b = self.burbuja("| A | B |\n| --- | --- |\n| `valor()` | dato |")
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0][1], ["valor()", "dato"])

    def test_tabla_cercada_como_markdown(self):
        b = self.burbuja("```markdown\n| A | B |\n| --- | --- |\n| uno | dos |\n```")
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0][1], ["uno", "dos"])
        self.assertEqual(len(b.mensaje.bloques_codigo), 0)

    def test_sintaxis_incompleta_sin_separador_no_es_tabla(self):
        b = self.burbuja("| A | B |\n| uno | dos |")
        self.assertEqual(tablas(b.mensaje.html_renderizado), [])
        self.assertIn("uno", b.mensaje.findChildren(QTextBrowser)[0].toPlainText())

    def test_respuesta_extensa_con_listas_titulos_tablas_y_codigo(self):
        partes = ["# Guía", "- Introducción"]
        for i in range(15):
            partes.append(f"## Tema {i}\n\n| Clave | Valor |\n| --- | --- |\n| k{i} | v{i} |\n\n```js\nvalor{i}()\n```")
        b = self.burbuja("\n\n".join(partes))
        self.assertEqual(len(tablas(b.mensaje.html_renderizado)), 15)
        self.assertEqual(len(b.mensaje.bloques_codigo), 15)
        self.assertTrue(all(len(t) == 2 for t in tablas(b.mensaje.html_renderizado)))

    def test_regresion_lista_antes_de_encabezado_no_separa_filas(self):
        texto = "* **Tabla:** | A | B |\n| --- | --- | --- |\n| uno | dos |\n| tres | cuatro |"
        b = self.burbuja(texto)
        t = tablas(b.mensaje.html_renderizado)[0]
        self.assertEqual(t, [["A", "B"], ["uno", "dos"], ["tres", "cuatro"]])

    def test_regresion_portapapeles_contiene_filas_de_tabla_en_lista(self):
        texto = "* **Tabla:** | A | B |\n| --- | --- | --- |\n| uno | dos |\n| tres | cuatro |"
        b = self.burbuja(texto)
        b.mensaje.bloques_tabla[0].copiar_tabla()
        self.assertIn("tres", APP.clipboard().text())
        self.assertEqual(len(tablas(APP.clipboard().mimeData().html())[0]), 3)

    def test_regresion_barra_escapada_conserva_fila(self):
        texto = "| A | B |\n| --- | --- |\n| a \\| b | c |"
        b = self.burbuja(texto)
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0][1], ["a | b", "c"])

    def test_regresion_barra_en_codigo_inline_conserva_fila(self):
        texto = "| A | B |\n| --- | --- |\n| `a | b` | c |"
        b = self.burbuja(texto)
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0][1], ["a | b", "c"])

    def test_regresion_filas_con_columnas_desiguales(self):
        # La expectativa anterior descartaba «extra». Se conserva todo como
        # texto preformateado porque no existe una asignación inequívoca.
        texto = "| A | B |\n| --- | --- |\n| uno |\n| dos | tres | extra |"
        b = self.burbuja(texto)
        self.assertEqual(tablas(b.mensaje.html_renderizado), [])
        visible = b.mensaje.findChildren(QTextBrowser)[0].toPlainText()
        for linea in texto.splitlines():
            self.assertIn(linea, visible)

    def test_regresion_normalizador_no_introduce_salto_entre_filas(self):
        texto = "| A | B |\n| --- | --- |\n| a \\| b | c |\n| d | e |"
        self.assertNotIn("\n\n", normalizar_tablas_markdown(texto))

    def test_fila_con_celdas_adicionales_se_conserva_como_texto(self):
        texto = "| A | B |\n| --- | --- |\n| uno |\n| dos | tres | extra |"
        b = self.burbuja(texto)
        visible = b.mensaje.findChildren(QTextBrowser)[0].toPlainText()
        self.assertIn("| dos | tres | extra |", visible)
        self.assertIn("| uno |", visible)
        self.assertEqual(tablas(b.mensaje.html_renderizado), [])

    def test_menos_celdas_completa_sin_perder_datos(self):
        b = self.burbuja("| A | B |\n| --- | --- |\n| uno |\n| dos | tres |")
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0],
                         [["A", "B"], ["uno", ""], ["dos", "tres"]])

    def test_acento_multiple_y_barras_escapadas(self):
        texto = "| A | B |\n| --- | --- |\n| ``x ` | y`` | a \\| b |"
        b = self.burbuja(texto)
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0][1], ["x ` | y", "a | b"])

    def test_alineacion_en_html_y_separador_incompleto(self):
        texto = "| A | B | C |\n| :--- | ---: |\n| uno | dos | tres |"
        normalizado = normalizar_tablas_markdown(texto)
        self.assertIn("| :--- | ---: | --- |", normalizado)
        b = self.burbuja(texto)
        self.assertIn("text-align:left", b.mensaje.html_renderizado)
        self.assertIn("text-align:right", b.mensaje.html_renderizado)
        self.assertEqual(tablas(b.mensaje.html_renderizado)[0][1], ["uno", "dos", "tres"])

    def test_alineacion_ambigua_preserva_tabla_literal(self):
        texto = "| A | B |\n| :--- | ---: | :---: |\n| uno | dos |"
        b = self.burbuja(texto)
        visible = b.mensaje.findChildren(QTextBrowser)[0].toPlainText()
        self.assertIn("| :--- | ---: | :---: |", visible)
        self.assertIn("| uno | dos |", visible)

    def test_idempotencia_con_tablas_codigo_y_caso_ambiguo(self):
        textos = [
            "* **Tabla:** | A | B |\n| --- | --- | --- |\n| uno | dos |",
            "| A | B |\n| --- | --- |\n| a \\| b | `x | y` |",
            "| A | B |\n| --- | --- |\n| uno | dos | extra |",
            "```python\n| a | b |\n| --- | --- |\n```\n\n| A | B |\n| --- | --- |\n| x | y |",
            "```markdown\n| A | B |\n| --- | --- |\n| x | y |\n```",
        ]
        for texto in textos:
            with self.subTest(texto=texto):
                una = normalizar_tablas_markdown(texto)
                self.assertEqual(normalizar_tablas_markdown(una), una)

    def test_codigo_literal_con_tabla_y_barras_no_se_modifica(self):
        codigo = "| A | B |\n| --- | --- |\n| `x | y` | z |\n"
        b = self.burbuja("```python\n" + codigo + "```")
        self.assertEqual(b.mensaje.bloques_codigo[0].codigo, codigo)


if __name__ == "__main__":
    unittest.main()

"""Pruebas locales del renderizador Qt, sin backend ni conexión de red.

Ejecutar: QT_QPA_PLATFORM=offscreen venv/bin/python -B -m unittest discover -s tests -v
Las aserciones expresan el comportamiento deseado; los fallos revelan límites
actuales y no se marcan como esperados para mantenerlos visibles.
"""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTextBrowser

from gui.chat_bubble import BloqueCodigo, ChatBubble, MensajeMarkdown


APP = QApplication.instance() or QApplication([])
TABLA = "| Nombre | Valor |\n| --- | --- |\n| Uno | Dos |"


class PruebasRenderizado(unittest.TestCase):
    def setUp(self):
        self.widgets = []
        APP.clipboard().clear()

    def tearDown(self):
        for widget in self.widgets:
            widget.close()
            widget.deleteLater()
        # Procesar también la destrucción diferida de fragmentos reemplazados.
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()

    def mensaje(self, contenido=""):
        widget = MensajeMarkdown()
        self.widgets.append(widget)
        widget.establecer_markdown(contenido)
        return widget

    def burbuja(self, contenido, role="assistant"):
        widget = ChatBubble(contenido, role)
        self.widgets.append(widget)
        return widget

    def bloque(self, codigo, lenguaje="python"):
        widget = BloqueCodigo(codigo, lenguaje)
        self.widgets.append(widget)
        return widget

    def test_01_texto_simple(self):
        mensaje = self.mensaje("Hola mundo")
        self.assertIn("Hola mundo", mensaje.html_renderizado)
        self.assertEqual(mensaje.layout_contenido.count(), 1)
        self.assertEqual(mensaje.bloques_codigo, [])

    def test_02_formato_markdown(self):
        mensaje = self.mensaje("# Título\n\n**negrita** y *cursiva*")
        self.assertIn("<h1>Título</h1>", mensaje.html_renderizado)
        self.assertIn("<strong>negrita</strong>", mensaje.html_renderizado)
        self.assertIn("<em>cursiva</em>", mensaje.html_renderizado)

    def test_03_un_bloque_codigo(self):
        mensaje = self.mensaje("Antes\n\n```python\nprint(1)\n```\n\nDespués")
        self.assertEqual(len(mensaje.bloques_codigo), 1)
        self.assertEqual(mensaje.bloques_codigo[0].codigo, "print(1)\n")
        self.assertEqual(mensaje.bloques_codigo[0].lenguaje, "PYTHON")
        self.assertEqual(mensaje.layout_contenido.count(), 3)

    def test_04_multiples_bloques(self):
        mensaje = self.mensaje("```python\na\n```\n\n```css\nb\n```")
        self.assertEqual([b.codigo for b in mensaje.bloques_codigo], ["a\n", "b\n"])
        self.assertIsNot(mensaje.bloques_codigo[0], mensaje.bloques_codigo[1])

    def test_05_lenguajes(self):
        for lenguaje in ("html", "css", "javascript", "php", "python"):
            with self.subTest(lenguaje=lenguaje):
                mensaje = self.mensaje(f"```{lenguaje}\nejemplo\n```")
                self.assertEqual(len(mensaje.bloques_codigo), 1)
                self.assertEqual(mensaje.bloques_codigo[0].lenguaje, lenguaje.upper())

    def test_06_sin_lenguaje(self):
        mensaje = self.mensaje("```\ncódigo\n```")
        self.assertEqual(mensaje.bloques_codigo[0].lenguaje, "CÓDIGO")

    def test_07_copia_independiente(self):
        mensaje = self.mensaje("```python\nuno\n```\n\n```python\ndos\n```")
        primero, segundo = mensaje.bloques_codigo
        QTest.mouseClick(primero.boton_copiar, Qt.MouseButton.LeftButton)
        self.assertEqual(APP.clipboard().text(), "uno\n")
        QTest.mouseClick(segundo.boton_copiar, Qt.MouseButton.LeftButton)
        self.assertEqual(APP.clipboard().text(), "dos\n")
        self.assertEqual(primero.boton_copiar.text(), "¡Copiado!")

    def test_08_conserva_espacios_y_saltos(self):
        codigo = "  def f():\n\treturn 'x'  \n\n"
        mensaje = self.mensaje("```python\n" + codigo + "```")
        self.assertEqual(mensaje.bloques_codigo[0].codigo, codigo)
        mensaje.bloques_codigo[0].copiar_codigo()
        self.assertEqual(APP.clipboard().text(), codigo)

    def test_09_codigo_extenso(self):
        codigo = "".join(f"línea {n}\n" for n in range(200))
        bloque = self.bloque(codigo)
        self.assertEqual(bloque.editor.toPlainText(), codigo)
        self.assertLessEqual(bloque.editor.maximumHeight(), 420)
        self.assertEqual(bloque.editor.lineWrapMode(), bloque.editor.LineWrapMode.NoWrap)
        bloque.copiar_codigo()
        self.assertEqual(APP.clipboard().text(), codigo)

    def test_10_tabla_markdown(self):
        burbuja = self.burbuja(TABLA)
        self.assertIn("<table", burbuja.mensaje.html_renderizado)
        self.assertEqual(len(burbuja.mensaje.bloques_tabla), 1)
        self.assertFalse(burbuja.mensaje.bloques_tabla[0].boton_copiar.isHidden())
        self.assertEqual(burbuja.mensaje.bloques_codigo, [])

    def test_11_tabla_encerrada_en_markdown(self):
        for etiqueta in ("", "markdown", "md", "text"):
            with self.subTest(etiqueta=etiqueta):
                mensaje = self.mensaje(f"```{etiqueta}\n{TABLA}\n```")
                self.assertIn("<table", mensaje.html_renderizado)
                self.assertEqual(mensaje.bloques_codigo, [])

    def test_12_copia_tabla(self):
        burbuja = self.burbuja(TABLA)
        QTest.mouseClick(burbuja.mensaje.bloques_tabla[0].boton_copiar, Qt.MouseButton.LeftButton)
        datos = APP.clipboard().mimeData()
        self.assertTrue(datos.hasHtml())
        self.assertIn("<table", datos.html())
        self.assertIn("Nombre", datos.text())
        self.assertIn("Dos", datos.text())

    def test_13_texto_tabla_y_bloques(self):
        contenido = "Introducción\n\n" + TABLA + "\n\n```html\n<p>hola</p>\n```\n\nTexto final\n\n```css\np {color: red;}\n```"
        mensaje = self.mensaje(contenido)
        self.assertIn("<table", mensaje.html_renderizado)
        self.assertIn("Introducción", mensaje.html_renderizado)
        self.assertIn("Texto final", mensaje.html_renderizado)
        self.assertEqual([b.lenguaje for b in mensaje.bloques_codigo], ["HTML", "CSS"])

    def test_14_bloque_incompleto_se_conserva(self):
        contenido = "```python\nprint('incompleto')\n"
        mensaje = self.mensaje(contenido)
        self.assertEqual(mensaje.bloques_codigo, [])
        navegador = mensaje.layout_contenido.itemAt(0).widget()
        self.assertIn("print('incompleto')", navegador.toPlainText())

    def test_15_acentos_graves_dentro_del_codigo(self):
        codigo = 'valor = "```"\nprint(valor)\n'
        mensaje = self.mensaje("```python\n" + codigo + "```")
        self.assertEqual(len(mensaje.bloques_codigo), 1)
        self.assertEqual(mensaje.bloques_codigo[0].codigo, codigo)

    def test_16_cercas_de_cuatro_acentos(self):
        codigo = 'print("``` dentro")\n'
        mensaje = self.mensaje("````python\n" + codigo + "````")
        self.assertEqual(len(mensaje.bloques_codigo), 1)
        self.assertEqual(mensaje.bloques_codigo[0].codigo, codigo)

    def test_17_recepcion_streaming(self):
        mensaje = self.mensaje()
        for fragmento in ("Hola ", "**mundo", "**\n", "```python\n", "x = 1\n"):
            mensaje.agregar_texto_streaming(fragmento)
        self.assertEqual(mensaje.streaming_browser.toPlainText(), "Hola **mundo**\n```python\nx = 1\n")
        self.assertEqual(mensaje.layout_contenido.count(), 1)

    def test_18_transicion_streaming_a_renderizado_final(self):
        burbuja = self.burbuja("")
        contenido = "Texto\n\n```python\nx = 1\n```"
        for fragmento in (contenido[:8], contenido[8:18], contenido[18:]):
            burbuja.mensaje.agregar_texto_streaming(fragmento)
        anterior = burbuja.mensaje.streaming_browser
        burbuja.actualizar_contenido(contenido)
        self.assertIsNone(burbuja.mensaje.streaming_browser)
        self.assertEqual(len(burbuja.mensaje.bloques_codigo), 1)
        self.assertEqual(burbuja.mensaje.bloques_codigo[0].codigo, "x = 1\n")
        self.assertNotIn(anterior, [burbuja.mensaje.layout_contenido.itemAt(i).widget() for i in range(burbuja.mensaje.layout_contenido.count())])

    def test_19_redimensionamiento(self):
        mensaje = self.mensaje("Palabra " * 100)
        mensaje.resize(500, 300)
        mensaje.show()
        APP.processEvents()
        mensaje.ajustar_todos_fragmentos()
        navegador = mensaje.layout_contenido.itemAt(0).widget()
        self.assertIsInstance(navegador, QTextBrowser)
        altura_ancha = navegador.minimumHeight()
        mensaje.resize(220, 300)
        APP.processEvents()
        mensaje.ajustar_todos_fragmentos()
        self.assertGreaterEqual(navegador.minimumHeight(), altura_ancha)
        self.assertEqual(navegador.minimumHeight(), navegador.maximumHeight())

    def test_21_cierre_corto_y_cierre_mas_largo(self):
        codigo = "inicio\n```\n````\nfinal\n"
        mensaje = self.mensaje("`````python\n" + codigo + "``````   \n")
        self.assertEqual(len(mensaje.bloques_codigo), 1)
        self.assertEqual(mensaje.bloques_codigo[0].codigo, codigo)
        mensaje.bloques_codigo[0].copiar_codigo()
        self.assertEqual(APP.clipboard().text(), codigo)

    def test_22_lineas_parecidas_a_cierre_son_codigo(self):
        codigo = "``` texto\n    ```\nvalor = '```'\n"
        mensaje = self.mensaje("```python\n" + codigo + "```")
        self.assertEqual(mensaje.bloques_codigo[0].codigo, codigo)

    def test_23_tabla_dentro_de_codigo_literal_se_preserva(self):
        codigo = "  | A | B |  \n  | --- | --- |\n  | x | y |  \n"
        mensaje = self.mensaje("```python\n" + codigo + "```")
        bloque = mensaje.bloques_codigo[0]
        self.assertEqual(bloque.codigo, codigo)
        bloque.copiar_codigo()
        self.assertEqual(APP.clipboard().text(), codigo)
        self.assertNotIn("<table", mensaje.html_renderizado)

    def test_24_saltos_crlf_en_codigo_y_portapapeles(self):
        codigo = "  línea uno\r\n\tlínea dos  \r\n\r\n"
        mensaje = self.mensaje("```python\r\n" + codigo + "```\r\n")
        self.assertEqual(mensaje.bloques_codigo[0].codigo, codigo)
        mensaje.bloques_codigo[0].copiar_codigo()
        self.assertEqual(APP.clipboard().text(), codigo)

    def test_25_tabla_cercada_larga_y_bloque_posterior(self):
        contenido = "````markdown\n" + TABLA + "\n````\n\n```python\nx\n```"
        mensaje = self.mensaje(contenido)
        self.assertIn("<table", mensaje.html_renderizado)
        self.assertEqual([b.codigo for b in mensaje.bloques_codigo], ["x\n"])

    def test_26_bloque_incompleto_no_normaliza_su_tabla(self):
        contenido = "```python\n  | A | B |\n  | --- | --- |\n  | x | y |"
        mensaje = self.mensaje(contenido)
        self.assertEqual(mensaje.bloques_codigo, [])
        self.assertIn("| A | B |", mensaje.layout_contenido.itemAt(0).widget().toPlainText())
        self.assertNotIn("<table", mensaje.html_renderizado)

    def test_27_cercas_inline_no_crean_bloques(self):
        mensaje = self.mensaje("Texto ```python\nvalor\n```\n")
        self.assertEqual(mensaje.bloques_codigo, [])

    def test_28_orden_de_fragmentos_y_bloques(self):
        mensaje = self.mensaje("Primero\n\n```python\na\n```\n\nEn medio\n\n````css\nb\n````\n\nÚltimo")
        elementos = [mensaje.layout_contenido.itemAt(i).widget() for i in range(mensaje.layout_contenido.count())]
        self.assertEqual(len(elementos), 5)
        self.assertIn("Primero", elementos[0].toPlainText())
        self.assertEqual(elementos[1].codigo, "a\n")
        self.assertIn("En medio", elementos[2].toPlainText())
        self.assertEqual(elementos[3].codigo, "b\n")
        self.assertIn("Último", elementos[4].toPlainText())

    def test_20_actualizacion_sin_duplicados(self):
        burbuja = self.burbuja("inicial")
        contenido = "Texto\n\n```python\nx\n```"
        for _ in range(5):
            burbuja.actualizar_contenido(contenido)
        self.assertEqual(len(burbuja.mensaje.bloques_codigo), 1)
        self.assertEqual(burbuja.mensaje.layout_contenido.count(), 2)
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual(len(burbuja.mensaje.findChildren(BloqueCodigo)), 1)


if __name__ == "__main__":
    unittest.main()

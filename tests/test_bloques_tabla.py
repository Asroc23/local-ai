"""Pruebas de tablas individuales con contenido ficticio y Qt offscreen."""
import os
import unittest
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTextBrowser
from gui.chat_bubble import BloqueCodigo, BloqueTabla, ChatBubble

APP = QApplication.instance() or QApplication([])


class BloquesTablaTests(unittest.TestCase):
    def setUp(self):
        self.widgets = []
        APP.clipboard().clear()

    def tearDown(self):
        APP.clipboard().clear()
        for w in self.widgets:
            w.close()
            w.deleteLater()
        APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()

    def burbuja(self, texto, role="assistant"):
        b = ChatBubble(texto, role)
        self.widgets.append(b)
        return b

    def test_copia_tres_tablas_html_y_tsv_independientes(self):
        texto = "\n\n".join(f"| Enc {i} | Valor |\n| --- | --- |\n| fila {i} | dato {i} |" for i in range(3))
        b = self.burbuja(texto)
        bloques = b.mensaje.bloques_tabla
        self.assertEqual(len(bloques), 3)
        for i in (0, 1, 2):
            QTest.mouseClick(bloques[i].boton_copiar, Qt.MouseButton.LeftButton)
            mime = APP.clipboard().mimeData()
            self.assertEqual(mime.text(), f"Enc {i}\tValor\nfila {i}\tdato {i}")
            self.assertIn(f"dato {i}", mime.html())
            for otro in set(range(3)) - {i}:
                self.assertNotIn(f"dato {otro}", mime.html())
            self.assertEqual(bloques[i].boton_copiar.text(), "¡Copiado!")
        bloques[0].restaurar_boton()
        self.assertEqual(bloques[0].boton_copiar.text(), "Copiar tabla")

    def test_copia_unicode_vacios_barras_codigo_y_caracteres(self):
        texto = "| Nombre | Expresión | Vacío |\n| --- | --- | --- |\n| niño & café | `a | b` | |\n| α \\| β | &lt;x&gt; | fin |"
        b = self.burbuja(texto)
        bloque = b.mensaje.bloques_tabla[0]
        bloque.copiar_tabla()
        mime = APP.clipboard().mimeData()
        self.assertEqual(mime.text(), "Nombre\tExpresión\tVacío\nniño & café\ta | b\t\nα | β\t<x>\tfin")
        self.assertIn("<code>", mime.html())
        self.assertIn("<table", mime.html())

    def test_orden_tablas_codigo_y_texto_sin_duplicados(self):
        tabla = lambda palabra: f"| A | B |\n| --- | --- |\n| {palabra} | dato |"
        texto = "Inicio\n\n" + tabla("una") + "\n\n```python\n1\n```\n\n" + tabla("dos") + "\n\n```css\nx\n```\n\n" + tabla("tres") + "\n\nFin"
        b = self.burbuja(texto)
        layout = b.mensaje.layout_contenido
        widgets = [layout.itemAt(i).widget() for i in range(layout.count())]
        tipos = [type(x) for x in widgets]
        self.assertEqual(tipos, [QTextBrowser, BloqueTabla, BloqueCodigo, BloqueTabla,
                                 BloqueCodigo, BloqueTabla, QTextBrowser])
        self.assertEqual(len(b.mensaje.bloques_tabla), 3)
        self.assertEqual(len(b.mensaje.bloques_codigo), 2)
        for w in widgets:
            if isinstance(w, QTextBrowser):
                self.assertNotIn("<table", w.toHtml().lower())
        self.assertIn("Inicio", widgets[0].toPlainText())
        self.assertIn("Fin", widgets[-1].toPlainText())

    def test_tabla_usuario_y_tabla_recuperada(self):
        texto = "* **Tabla:** | A | B |\n| --- | --- | --- |\n| uno | dos |"
        for rol in ("user", "assistant"):
            with self.subTest(rol=rol):
                b = self.burbuja(texto, rol)
                self.assertEqual(len(b.mensaje.bloques_tabla), 1)
                self.assertEqual(b.mensaje.bloques_tabla[0].texto_plano, "A\tB\nuno\tdos")

    def test_larga_ancha_redimensionamiento(self):
        columnas = [f"columna{i}" for i in range(10)]
        encabezado = "| " + " | ".join(columnas) + " |"
        separador = "| " + " | ".join(["---"] * len(columnas)) + " |"
        fila = "| " + " | ".join(["palabra_muy_larga_" * 4] * len(columnas)) + " |"
        b = self.burbuja("\n".join([encabezado, separador] + [fila] * 50))
        b.resize(320, 600)
        b.show()
        QTest.qWait(30)
        bloque = b.mensaje.bloques_tabla[0]
        bloque.ajustar_altura()
        APP.processEvents()
        self.assertLessEqual(bloque.navegador.height(), 420)
        self.assertGreater(bloque.navegador.horizontalScrollBar().maximum(), 0)
        self.assertGreater(bloque.navegador.verticalScrollBar().maximum(), 0)
        self.assertEqual(len(bloque.texto_plano.splitlines()), 51)
        b.resize(600, 600)
        APP.processEvents()
        bloque.ajustar_altura()
        self.assertLessEqual(bloque.navegador.height(), 420)

    def test_streaming_y_reconstruccion_de_conversacion(self):
        texto = "Texto\n\n| A | B |\n| --- | --- |\n| uno | dos |\n\n```js\nx()\n```"
        b = self.burbuja("")
        for parte in (texto[:8], texto[8:30], texto[30:]):
            b.mensaje.agregar_texto_streaming(parte)
        self.assertEqual(b.mensaje.bloques_tabla, [])
        b.actualizar_contenido(texto)
        reconstruida = self.burbuja(texto)
        self.assertEqual(b.mensaje.bloques_tabla[0].texto_plano,
                         reconstruida.mensaje.bloques_tabla[0].texto_plano)
        self.assertEqual(b.mensaje.bloques_codigo[0].codigo,
                         reconstruida.mensaje.bloques_codigo[0].codigo)

    def test_actualizacion_y_temporizadores_no_conservan_widgets(self):
        texto = "| A | B |\n| --- | --- |\n| uno | dos |\n\n```python\nx\n```"
        b = self.burbuja(texto)
        for _ in range(5):
            b.mensaje.bloques_tabla[0].copiar_tabla()
            b.mensaje.bloques_codigo[0].copiar_codigo()
            b.actualizar_contenido(texto)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        APP.processEvents()
        self.assertEqual(len(b.mensaje.findChildren(BloqueTabla)), 1)
        self.assertEqual(len(b.mensaje.findChildren(BloqueCodigo)), 1)
        self.assertEqual(len(b.mensaje.bloques_tabla), 1)
        self.assertEqual(len(b.mensaje.bloques_codigo), 1)
        QTest.qWait(10)


if __name__ == "__main__":
    unittest.main()

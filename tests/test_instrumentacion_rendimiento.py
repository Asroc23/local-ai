"""Instrumentación y referencias sintéticas; sin red ni base de datos."""
import asyncio
import os
import platform
import re
import sys
import unittest
from threading import RLock
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import __version__ as pyside_version
from PySide6.QtCore import qVersion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from gui import performance
from gui.controller import GUIController
from gui.main_window import MainWindow

APP = QApplication.instance() or QApplication([])


def controlador_simulado(respuesta, fallo=False, resumen=False):
    c = GUIController.__new__(GUIController)
    c._bloqueo_generacion = RLock()
    c._generacion_activa = None
    c.conversation_id = 123
    c.system_message = {"role": "system", "content": "sistema"}
    c.messages = [c.system_message.copy()]
    guardados = []
    c.conversation = SimpleNamespace(
        guardar_mensaje=lambda *args: guardados.append(args),
        cambiar_titulo=lambda *args: None,
        listar=lambda: [(123, "conversación")],
    )
    c.document_service = SimpleNamespace(tiene_documento=lambda: False)
    c.memory_service = SimpleNamespace(
        limitar_memoria=lambda mensajes, max_messages: mensajes,
        obtener_contexto_memoria=lambda prompt, limite: "",
        guardar_memoria_automatica=lambda resultado: None,
        contar_mensajes_conversacion=lambda identificador: 20 if resumen else 2,
    )
    async def extraer(prompt):
        await asyncio.sleep(0.01)
        return {"guardar": False}
    async def resumir(identificador, mensajes):
        await asyncio.sleep(0.01)
        return mensajes
    async def transmitir(mensajes):
        paso = max(1, len(respuesta) // 4)
        for indice in range(0, len(respuesta), paso):
            yield respuesta[indice:indice + paso]
            await asyncio.sleep(0)
        if fallo:
            raise RuntimeError("error simulado con texto privado")
    c.memory_extractor = SimpleNamespace(analizar=extraer)
    c.summary_service = SimpleNamespace(obtener_ultimo_resumen=lambda identificador: 0,
                                        generar_resumen=resumir)
    c.llm_service = SimpleNamespace(chat_stream=transmitir)
    return c, guardados


def ejemplo_tabla(filas=2, columnas=2):
    encabezado = "| " + " | ".join(f"col{i}" for i in range(columnas)) + " |"
    separador = "| " + " | ".join(["---"] * columnas) + " |"
    datos = ["| " + " | ".join(f"v{n}_{i}" for i in range(columnas)) + " |" for n in range(filas)]
    return "\n".join([encabezado, separador, *datos])


def casos_sinteticos():
    codigo = "\n\n".join(f"```python\nprint({i})\n```" for i in range(5))
    tablas = "\n\n".join(ejemplo_tabla() for _ in range(5))
    return {
        "texto_corto": "Respuesta breve.",
        "texto_extenso": ("Palabra sintética y explicación. " * 1000),
        "cinco_codigos": codigo,
        "cinco_tablas": tablas,
        "tablas_y_codigo": tablas + "\n\n" + codigo,
        "tabla_40_filas": ejemplo_tabla(40, 3),
        "tabla_8_columnas": ejemplo_tabla(4, 8),
    }


class InstrumentacionTests(unittest.TestCase):
    def setUp(self):
        self.entorno = patch.dict(os.environ, {"LOCAL_AI_PERF": "1"})
        self.entorno.start()
        self.lineas = []
        self.registro = patch.object(performance._LOG, "warning",
                                     side_effect=lambda formato, *args: self.lineas.append(formato % args))
        self.registro.start()
        self.ventanas = []

    def tearDown(self):
        for ventana in self.ventanas:
            ventana.close()
            ventana.deleteLater()
        APP.processEvents()
        self.registro.stop()
        self.entorno.stop()
        with performance._LOCK:
            performance._SESIONES.clear()

    def ejecutar_generacion(self, respuesta, fallo=False, resumen=False):
        controlador, guardados = controlador_simulado(respuesta, fallo, resumen)
        with patch("gui.main_window.GUIController", return_value=controlador):
            ventana = MainWindow()
        self.ventanas.append(ventana)
        ventana.entrada.setText("PROMPT_PRIVADO_NO_REGISTRAR")
        ventana.enviar_mensaje()
        identidad = ventana._generacion_activa[0]
        cantidad_inicial = len(self.lineas)
        for _ in range(500):
            if ventana._generacion_activa is None and len(self.lineas) > cantidad_inicial:
                break
            QTest.qWait(5)
        self.assertIsNone(ventana._generacion_activa)
        self.assertGreater(len(self.lineas), cantidad_inicial)
        return identidad, self.lineas[-1], guardados

    def test_generacion_identidad_privacidad_y_etapas(self):
        identidad, linea, guardados = self.ejecutar_generacion("RESPUESTA_PRIVADA_NO_REGISTRAR", resumen=True)
        self.assertIn(f"generacion={identidad}", linea)
        for campo in ("primer_fragmento_desde_envio_ms", "ultimo_fragmento_desde_envio_ms",
                      "recepcion_ms", "persistencia_respuesta_ms", "memoria_ms", "resumen_ms",
                      "normalizacion_tablas_ms", "separacion_codigo_ms", "markdown_html_ms",
                      "widgets_texto_ms", "render_final_ms", "worker_ms", "primer_ajuste_ms",
                      "primer_ajuste_desde_envio_ms", "caracteres=30", "bloques_codigo=0", "tablas=0"):
            self.assertIn(campo, linea)
        self.assertNotIn("PRIVADO", linea)
        self.assertTrue(any(x[1] == "assistant" for x in guardados))

    def test_dos_generaciones_con_metricas_aisladas(self):
        primero, linea_primera, _ = self.ejecutar_generacion("uno")
        segundo, linea_segunda, _ = self.ejecutar_generacion("dos dos")
        self.assertNotEqual(primero, segundo)
        self.assertIn("caracteres=3", linea_primera)
        self.assertIn("caracteres=7", linea_segunda)
        self.assertNotIn(primero, linea_segunda)
        self.assertNotIn(segundo, linea_primera)

    def test_desactivacion_sin_registros(self):
        with patch.dict(os.environ, {"LOCAL_AI_PERF": "0"}):
            performance.iniciar("desactivado")
            performance.marca("desactivado", "primer_fragmento")
            performance.emitir("desactivado", "ok")
            controlador, guardados = controlador_simulado("respuesta")
            with patch("gui.main_window.GUIController", return_value=controlador):
                ventana = MainWindow()
            self.ventanas.append(ventana)
            ventana.entrada.setText("mensaje")
            ventana.enviar_mensaje()
            for _ in range(200):
                if ventana._generacion_activa is None:
                    break
                QTest.qWait(5)
            QTest.qWait(120)
            self.assertIsNone(ventana._generacion_activa)
            self.assertEqual(guardados[-1][2], "respuesta")
        self.assertEqual(self.lineas, [])
        self.assertNotIn("desactivado", performance._SESIONES)

    def test_error_instrumentacion_no_interrumpe_persistencia(self):
        # Fallos del reloj y del receptor de logging no deben escapar.
        with patch.object(performance.time, "perf_counter", side_effect=RuntimeError("reloj")):
            performance.iniciar("fallo")
            performance.fragmento("fallo", 1)
            with performance.medir("fallo", "etapa_ms"):
                pass
            performance.emitir("fallo", "error")
        with patch.object(performance._LOG, "warning", side_effect=RuntimeError("log")):
            performance.iniciar("log")
            performance.emitir("log", "ok")
        identidad, linea, guardados = self.ejecutar_generacion("texto de prueba")
        self.assertIn(f"generacion={identidad}", linea)
        self.assertEqual(guardados[-1][2], "texto de prueba")

    def test_error_reloj_durante_generacion_completa(self):
        controlador, guardados = controlador_simulado("respuesta")
        with patch("gui.main_window.GUIController", return_value=controlador):
            ventana = MainWindow()
        self.ventanas.append(ventana)
        with patch.object(performance.time, "perf_counter", side_effect=RuntimeError("reloj")):
            ventana.entrada.setText("mensaje")
            ventana.enviar_mensaje()
            for _ in range(200):
                if ventana._generacion_activa is None:
                    break
                QTest.qWait(5)
        self.assertIsNone(ventana._generacion_activa)
        self.assertEqual(guardados[-1][2], "respuesta")
        self.assertEqual(ventana.burbuja_ia.content, "respuesta")

    def test_error_de_generacion_tiene_resumen_sin_mensaje_privado(self):
        identidad, linea, guardados = self.ejecutar_generacion("RESPUESTA_PRIVADA", fallo=True)
        self.assertIn(f"generacion={identidad}", linea)
        self.assertIn("estado=error", linea)
        self.assertIn("fin_recepcion_desde_envio_ms", linea)
        self.assertNotIn("PRIVADA", linea)
        self.assertNotIn("error simulado", linea)
        self.assertFalse(any(x[1] == "assistant" for x in guardados))
        print("\nREFERENCIA caso=error " + linea)

    def test_referencias_sinteticas(self):
        print("\nREFERENCIAS_SINTETICAS entorno=" + platform.platform() +
              f" python={sys.version.split()[0]} pyside={pyside_version} qt={qVersion()} plataforma=offscreen")
        for nombre, respuesta in casos_sinteticos().items():
            with self.subTest(caso=nombre):
                identidad, linea, _ = self.ejecutar_generacion(respuesta, resumen=True)
                self.assertIn(f"generacion={identidad}", linea)
                self.assertIn(f"caracteres={len(respuesta)}", linea)
                print("REFERENCIA caso=" + nombre + " " + linea)


if __name__ == "__main__":
    unittest.main()

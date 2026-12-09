"""Pruebas deterministas del estado de la cola serial, sin red ni GUI."""
import unittest
import threading

from backend.secondary_coordinator import Coordinador, Trabajo
from backend.generation_control import ControlRecepcion


class CoordinadorTests(unittest.TestCase):
    def test_aviso_persistencia_una_vez_y_fuera_del_bloqueo(self):
        avisos = []
        control = None
        def al_persistir(gid, cid):
            avisos.append((gid, cid, control.persistida))
        control = ControlRecepcion('g', 7, al_persistir=al_persistir)
        control.confirmar_recepcion()
        self.assertEqual(avisos, [])
        control.marcar_persistida()
        control.marcar_persistida()
        self.assertEqual(avisos, [('g', 7, True)])

    def test_solo_un_consumidor_obtiene_operacion(self):
        cola = Coordinador()
        cola.agregar(Trabajo('principal', 'g1', 1))
        cola.agregar(Trabajo('principal', 'g2', 2))
        barrera = threading.Barrier(3)
        resultados = []
        def intentar():
            barrera.wait()
            resultados.append(cola.siguiente())
        hilos = [threading.Thread(target=intentar) for _ in range(2)]
        for hilo in hilos:
            hilo.start()
        barrera.wait()
        for hilo in hilos:
            hilo.join(2)
            self.assertFalse(hilo.is_alive())
        self.assertEqual(sum(resultado is not None for resultado in resultados), 1)

    def test_prioridad_y_exclusion_de_operaciones_simultaneas(self):
        cola = Coordinador()
        activa = Trabajo('memoria', 'g1', 1)
        resumen = Trabajo('resumen', 'g1', 1)
        principal = Trabajo('principal', 'g2', 2)
        self.assertTrue(cola.agregar(activa))
        self.assertIs(cola.siguiente(), activa)
        self.assertTrue(cola.agregar(resumen))
        self.assertTrue(cola.agregar(principal))
        self.assertFalse(cola.agregar(principal))
        self.assertIsNone(cola.siguiente())
        self.assertTrue(cola.terminar(activa))
        self.assertIs(cola.siguiente(), principal)
        self.assertTrue(cola.terminar(principal))
        self.assertIs(cola.siguiente(), resumen)
        self.assertTrue(cola.terminar(resumen))
        self.assertIsNone(cola.siguiente())

    def test_cancelacion_y_cierre_explicito(self):
        cola = Coordinador(max_secundarias=1)
        activa = Trabajo('memoria', 'g1', 1)
        pendiente = Trabajo('principal', 'g2', 1)
        secundaria = Trabajo('resumen', 'g1', 1)
        self.assertTrue(cola.agregar(activa))
        self.assertIs(cola.siguiente(), activa)
        self.assertTrue(cola.agregar(pendiente))
        self.assertIsNone(cola.cancelar_pendiente('g2', 99))
        self.assertIs(cola.cancelar_pendiente('g2', 1), pendiente)
        self.assertTrue(cola.agregar(secundaria))
        self.assertFalse(cola.agregar(Trabajo('memoria', 'g3', 3)))
        descartados, en_curso = cola.cerrar()
        self.assertEqual(descartados, (secundaria,))
        self.assertIs(en_curso, activa)
        self.assertFalse(cola.agregar(pendiente))
        self.assertIsNone(cola.siguiente())
        self.assertTrue(cola.terminar(activa))

    def test_eliminar_conversacion_devuelve_trabajo_descartado(self):
        cola = Coordinador()
        tareas = (Trabajo('principal', 'g1', 1), Trabajo('memoria', 'g2', 1),
                  Trabajo('resumen', 'g3', 2))
        for tarea in tareas:
            self.assertTrue(cola.agregar(tarea))
        self.assertEqual(cola.descartar_conversacion(1), tareas[:2])
        self.assertIs(cola.siguiente(), tareas[2])

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from backend.secondary_coordinator import Trabajo
from gui.controller import GUIController


class EstadoSecundarioTest(unittest.IsolatedAsyncioTestCase):
    async def test_resumen_usa_captura_independiente(self):
        controlador = GUIController.__new__(GUIController)
        controlador.messages = [{'role': 'user', 'content': 'visible'}]
        captura = [mensaje.copy() for mensaje in controlador.messages]
        controlador.memory_service = SimpleNamespace(contar_mensajes_conversacion=Mock(return_value=20))
        async def resumir(conversation_id, mensajes):
            mensajes[0]['content'] = 'modificado'
            return mensajes
        controlador.summary_service = SimpleNamespace(obtener_ultimo_resumen=Mock(return_value=0), generar_resumen=resumir)
        resultado = await controlador._actualizar_resumen(Trabajo('resumen', 'g', 7, captura))
        self.assertEqual(controlador.messages[0]['content'], 'visible')
        self.assertEqual(resultado[0]['content'], 'modificado')

    async def test_memoria_usa_prompt_del_trabajo(self):
        controlador = GUIController.__new__(GUIController)
        controlador.messages = [{'role': 'user', 'content': 'visible'}]
        controlador.conversation = SimpleNamespace(db=None)
        controlador.memory_extractor = SimpleNamespace(analizar=AsyncMock(return_value={'guardar': False}))
        controlador.memory_service = SimpleNamespace(guardar_memoria_automatica=Mock())
        await controlador._extraer_memoria(Trabajo('memoria', 'g', 7, 'capturado'), False)
        controlador.memory_extractor.analizar.assert_awaited_once_with('capturado')
        self.assertEqual(controlador.messages[0]['content'], 'visible')

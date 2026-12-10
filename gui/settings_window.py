"""Diálogo de preferencias con consultas de modelos independientes de la GUI."""
import asyncio
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QTabWidget,
    QWidget, QFormLayout, QLineEdit, QComboBox, QPushButton, QLabel, QDialogButtonBox, QCheckBox, QSpinBox, QScrollArea)
from backend.lmstudio import LMStudioClient
from gui.config_service import validar, validar_limites, LIMITES_DOCUMENTOS


class ModelQuery(QThread):
    resultado = Signal(int, object, object)

    def __init__(self, token, conexion, parent=None):
        super().__init__(parent)
        self.token, self.conexion = token, conexion

    def run(self):
        try:
            cliente = LMStudioClient()
            cliente.base_url = self.conexion.url
            datos = asyncio.run(cliente.get_models())
            if not isinstance(datos, dict) or not isinstance(datos.get('data'), list):
                raise ValueError('La respuesta de modelos no tiene el formato esperado.')
            modelos = []
            for entrada in datos['data']:
                if not isinstance(entrada, dict) or not isinstance(entrada.get('id'), str) or not entrada['id'].strip():
                    raise ValueError('La respuesta contiene un identificador de modelo inválido.')
                ident = entrada['id']
                # Solo el campo explícito indica la capacidad; el nombre no basta.
                tipo = entrada.get('type')
                modelos.append((ident, tipo == 'embedding'))
            self.resultado.emit(self.token, modelos, None)
        except Exception as exc:
            self.resultado.emit(self.token, None, f'{type(exc).__name__}: {exc}')


class EmbeddingQuery(QThread):
    resultado = Signal(int, object)

    def __init__(self, token, conexion, modelo, parent=None):
        super().__init__(parent)
        self.token, self.conexion, self.modelo = token, conexion, modelo

    def run(self):
        from backend.document_embeddings import embeddings
        try:
            vectores = asyncio.run(embeddings(self.conexion.url, self.modelo, ['Prueba de conexión'], tipo='consulta'))
            if len(vectores) != 1 or len(vectores[0]) != 768:
                raise ValueError('La dimensión recibida no es 768.')
            self.resultado.emit(self.token, None)
        except Exception as exc:
            self.resultado.emit(self.token, f'{type(exc).__name__}: {exc}')


class SettingsWindow(QDialog):
    def __init__(self, ventana):
        super().__init__(ventana)
        self.ventana = ventana
        self.service = ventana.config_service
        self.config_inicial = self.service.cargar()
        self.token = 0
        self.setWindowTitle('Configuración — Local AI')
        self.resize(560, 430)
        layout = QVBoxLayout(self)
        titulo = QLabel('Configuración')
        titulo.setStyleSheet('font-size: 20px; font-weight: 600;')
        layout.addWidget(titulo)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        conexion = QWidget()
        form = QFormLayout(conexion)
        self.host = QLineEdit(self.config_inicial.host)
        self.puerto = QLineEdit(str(self.config_inicial.puerto))
        self.url = QLabel()
        self.url.setWordWrap(True)
        form.addRow('Servidor', self.host)
        form.addRow('Puerto', self.puerto)
        form.addRow('URL efectiva', self.url)
        self.probar = QPushButton('Probar conexión')
        form.addRow(self.probar)
        self.estado = QLabel('Sin comprobar')
        self.estado.setWordWrap(True)
        form.addRow('Estado', self.estado)
        self.tabs.addTab(conexion, 'Conexión')
        modelos = QWidget()
        mform = QFormLayout(modelos)
        self.modelo = QComboBox()
        self.modelo.setEditable(True)
        self.modelo.addItem(self.config_inicial.modelo)
        self.actualizar = QPushButton('Actualizar modelos')
        self.tipo_modelo = QLabel('Capacidades no indicadas por el servidor')
        self.tipo_modelo.setWordWrap(True)
        mform.addRow('Modelo', self.modelo)
        mform.addRow('Tipo', self.tipo_modelo)
        mform.addRow(self.actualizar)
        self.modelo.currentIndexChanged.connect(self.actualizar_tipo)
        self.modelo.editTextChanged.connect(self.actualizar_tipo)
        nota = QLabel('Se muestran los identificadores exactos devueltos por el servidor.')
        nota.setWordWrap(True)
        mform.addRow(nota)
        self.tabs.addTab(modelos, 'Modelo')
        documentos = QWidget()
        dform = QFormLayout(documentos)
        activo, modelo_documental = self.service.cargar_documentos()
        self.rag_activo = QCheckBox('Activar recuperación documental')
        self.rag_activo.setChecked(activo)
        self.modelo_embeddings = QLineEdit(modelo_documental)
        self.probar_embeddings = QPushButton('Probar embeddings')
        self.estado_embeddings = QLabel('Sin comprobar')
        self.estado_embeddings.setWordWrap(True)
        dform.addRow(self.rag_activo)
        dform.addRow('Modelo de embeddings', self.modelo_embeddings)
        self.limites_documentos = {}
        valores_limites = self.service.cargar_limites_documentos()
        for clave, etiqueta, minimo, maximo in (
            ('max_documentos', 'Máximo de documentos', 1, 100), ('max_mb', 'Máximo por PDF (MB)', 1, 512),
            ('fragmento', 'Fragmento (tokens aproximados)', 32, 4096), ('solapamiento', 'Solapamiento', 0, 4095),
            ('candidatos', 'Fragmentos candidatos', 1, 64), ('presupuesto', 'Presupuesto documental', 1, 1000000),
            ('contexto', 'Contexto manual', 256, 1000000), ('reserva', 'Reserva para respuesta', 1, 999999)):
            control = QSpinBox()
            control.setRange(minimo, maximo)
            control.setValue(valores_limites[clave])
            self.limites_documentos[clave] = control
            dform.addRow(etiqueta, control)
        nota_documentos = QLabel('Las estimaciones son conservadoras y no garantizan la tokenización exacta del modelo.')
        nota_documentos.setWordWrap(True)
        dform.addRow(nota_documentos)
        dform.addRow(self.probar_embeddings)
        dform.addRow('Estado', self.estado_embeddings)
        area_documentos = QScrollArea()
        area_documentos.setWidgetResizable(True)
        area_documentos.setWidget(documentos)
        self.tabs.addTab(area_documentos, 'Documentos')
        self.probar_embeddings.clicked.connect(self.consultar_embeddings)
        self.modelo_embeddings.textChanged.connect(self.cambio_servidor)
        apariencia = QWidget()
        aform = QFormLayout(apariencia)
        self.tema = QComboBox()
        self.tema.addItem('Claro', 'claro')
        self.tema.addItem('Oscuro', 'oscuro')
        self.tema.setCurrentIndex(1 if ventana.tema == 'oscuro' else 0)
        aform.addRow('Tema', self.tema)
        self.tabs.addTab(apariencia, 'Apariencia')
        acerca = QWidget()
        about = QVBoxLayout(acerca)
        about.addWidget(QLabel('Local AI'))
        about.addWidget(QLabel('Asistente local · interfaz PySide6'))
        about.addStretch()
        self.tabs.addTab(acerca, 'Acerca de')
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        botones = QDialogButtonBox()
        self.reset = botones.addButton('Restablecer', QDialogButtonBox.ButtonRole.ResetRole)
        self.cancelar = botones.addButton('Cancelar', QDialogButtonBox.ButtonRole.RejectRole)
        self.guardar = botones.addButton('Guardar', QDialogButtonBox.ButtonRole.AcceptRole)
        layout.addWidget(botones)
        self.cancelar.clicked.connect(self.reject)
        self.guardar.clicked.connect(self.aplicar)
        self.reset.clicked.connect(self.restablecer)
        self.probar.clicked.connect(self.consultar)
        self.actualizar.clicked.connect(self.consultar)
        self.host.textChanged.connect(self.cambio_servidor)
        self.puerto.textChanged.connect(self.cambio_servidor)
        self.actualizar_url()

    def valores(self):
        return validar(self.host.text(), self.puerto.text(), self.modelo.currentText())

    def actualizar_url(self):
        try:
            self.url.setText(self.valores().url)
        except ValueError:
            self.url.setText('Servidor o puerto inválido')

    def cambio_servidor(self):
        self.token += 1
        self.estado.setText('Sin comprobar')
        self.estado_embeddings.setText('Sin comprobar')
        self.actualizar_url()

    def consultar_embeddings(self):
        try:
            conexion = self.valores()
            modelo = self.modelo_embeddings.text().strip()
            if not modelo:
                raise ValueError('Introduce un modelo de embeddings válido.')
        except ValueError as exc:
            self.estado_embeddings.setText(str(exc))
            return
        self.token += 1
        self.estado_embeddings.setText('Probando embeddings…')
        worker = EmbeddingQuery(self.token, conexion, modelo, self.ventana)
        self.ventana._consultas_modelos.add(worker)
        worker.resultado.connect(self.recibir_embeddings)
        def terminado():
            self.ventana._consultas_modelos.discard(worker)
            self.ventana._completar_cierre_si_seguro()
        worker.finished.connect(terminado)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def recibir_embeddings(self, token, error):
        if token == self.token and self.isVisible():
            self.estado_embeddings.setText('Error: ' + error if error else 'Conectado · dimensión 768')

    def consultar(self):
        try:
            cfg = self.valores()
        except ValueError as exc:
            self.estado.setText(str(exc))
            return
        self.token += 1
        token = self.token
        self.estado.setText('Consultando modelos…')
        worker = ModelQuery(token, cfg, self.ventana)
        self.ventana._consultas_modelos.add(worker)
        worker.resultado.connect(self.recibir)
        def terminado():
            self.ventana._consultas_modelos.discard(worker)
            self.ventana._completar_cierre_si_seguro()
        worker.finished.connect(terminado)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def recibir(self, token, modelos, error):
        if token != self.token or not self.isVisible():
            return
        if error:
            self.estado.setText('Error de conexión: ' + error)
            return
        anterior = self.modelo.currentText()
        self.modelo.blockSignals(True)
        self.modelo.clear()
        for identificador, embedding in modelos:
            self.modelo.addItem(identificador, {'embedding': embedding})
            if embedding:
                from PySide6.QtCore import Qt
                self.modelo.setItemData(self.modelo.count() - 1, 'Modelo de embeddings', Qt.ItemDataRole.ToolTipRole)
        self.modelo.setEditText(anterior)
        self.modelo.blockSignals(False)
        self.actualizar_tipo()
        self.estado.setText(f'Conectado · {len(modelos)} modelos disponibles')

    def actualizar_tipo(self, *_):
        indice = self.modelo.findText(self.modelo.currentText())
        datos = self.modelo.itemData(indice) if indice >= 0 else None
        self.tipo_modelo.setText('Embeddings (indicado por el servidor)' if isinstance(datos, dict) and datos.get('embedding')
                                 else 'Capacidades no indicadas por el servidor')

    def restablecer(self):
        from backend.document_embeddings import NOMIC
        cfg = self.service.defaults
        self.host.setText(cfg.host)
        self.puerto.setText(str(cfg.puerto))
        self.modelo.setCurrentText(cfg.modelo)
        self.tema.setCurrentIndex(0)
        self.rag_activo.setChecked(True)
        self.modelo_embeddings.setText(NOMIC)
        for clave, control in self.limites_documentos.items():
            control.setValue(LIMITES_DOCUMENTOS[clave])

    def aplicar(self):
        try:
            cfg = self.valores()
            actual = self.service.cargar()
            documentos = (self.rag_activo.isChecked(), self.modelo_embeddings.text().strip())
            limites = validar_limites({k: campo.value() for k, campo in self.limites_documentos.items()})
            if (cfg != actual or documentos != self.service.cargar_documentos() or limites != self.service.cargar_limites_documentos()) and self.ventana.operaciones_pendientes():
                raise RuntimeError('Hay operaciones activas o pendientes. Espera a que terminen antes de cambiar la conexión o el modelo.')
            if not documentos[1] or any(ord(c) < 32 for c in documentos[1]):
                raise ValueError('Introduce un modelo de embeddings válido.')
            self.service.guardar(cfg)
            self.service.guardar_documentos(self.rag_activo.isChecked(), self.modelo_embeddings.text())
            self.service.guardar_limites_documentos(limites)
            controlador = getattr(self.ventana, 'controller', None)
            if controlador is not None:
                controlador.rag_habilitado = self.rag_activo.isChecked()
                controlador.modelo_embeddings = self.modelo_embeddings.text().strip()
                servicio = getattr(controlador, 'document_service', None)
                if servicio is not None and hasattr(servicio, 'limites'):
                    servicio.limites = limites
            if cfg != actual:
                self.service.aplicar(cfg)
            self.ventana.modelo_chat.setText(cfg.modelo)
            self.ventana.tema = self.tema.currentData()
            self.ventana.aplicar_tema()
            self.accept()
        except (ValueError, RuntimeError) as exc:
            self.error.setText(str(exc))

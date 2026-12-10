# ==========================================
# DIÁLOGO PERSONALIZADO
# ==========================================

from PySide6.QtCore import Qt

from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QSpinBox,
)


# ==========================================
# DIÁLOGO DE CONFIRMACIÓN
# ==========================================

class ConfirmDialog(QDialog):

    def __init__(
        self,
        titulo,
        mensaje,
        detalle="",
        texto_confirmar="Confirmar",
        texto_cancelar="Cancelar",
        peligro=False
    ):

        super().__init__()

        self.resultado = False

        self.setWindowTitle(
            titulo
        )

        self.setModal(
            True
        )

        self.setFixedWidth(
            420
        )

        self.crear_interfaz(
            titulo,
            mensaje,
            detalle,
            texto_confirmar,
            texto_cancelar,
            peligro
        )

    # ==========================================
    # CREAR INTERFAZ
    # ==========================================

    def crear_interfaz(
        self,
        titulo,
        mensaje,
        detalle,
        texto_confirmar,
        texto_cancelar,
        peligro
    ):

        layout = QVBoxLayout(
            self
        )

        layout.setContentsMargins(
            24,
            22,
            24,
            20
        )

        layout.setSpacing(
            10
        )

        # ==========================================
        # TITULO
        # ==========================================

        etiqueta_titulo = QLabel(
            titulo
        )

        etiqueta_titulo.setStyleSheet('')

        # ==========================================
        # MENSAJE
        # ==========================================

        etiqueta_mensaje = QLabel(
            mensaje
        )

        etiqueta_mensaje.setWordWrap(
            True
        )

        etiqueta_mensaje.setStyleSheet('')

        # ==========================================
        # DETALLE
        # ==========================================

        etiqueta_detalle = QLabel(
            detalle
        )

        etiqueta_detalle.setWordWrap(
            True
        )

        etiqueta_detalle.setStyleSheet('')

        layout.addWidget(
            etiqueta_titulo
        )

        layout.addWidget(
            etiqueta_mensaje
        )

        if detalle:

            layout.addWidget(
                etiqueta_detalle
            )

        # ==========================================
        # BOTONES
        # ==========================================

        panel_botones = QHBoxLayout()

        panel_botones.setSpacing(
            8
        )

        panel_botones.addStretch()

        boton_cancelar = QPushButton(
            texto_cancelar
        )

        boton_cancelar.setFixedHeight(
            38
        )

        boton_cancelar.setStyleSheet('')

        boton_confirmar = QPushButton(
            texto_confirmar
        )

        boton_confirmar.setFixedHeight(
            38
        )

        if peligro:

            boton_confirmar.setStyleSheet('')

        else:

            boton_confirmar.setStyleSheet('')

        panel_botones.addWidget(
            boton_cancelar
        )

        panel_botones.addWidget(
            boton_confirmar
        )

        layout.addLayout(
            panel_botones
        )

        boton_cancelar.clicked.connect(
            self.reject
        )

        boton_confirmar.clicked.connect(
            self.confirmar
        )

    # ==========================================
    # CONFIRMAR
    # ==========================================

    def confirmar(self):

        self.resultado = True

        self.accept()

# ==========================================
# DIÁLOGO PARA RENOMBRAR
# ==========================================

from PySide6.QtWidgets import QLineEdit


class RenameDialog(QDialog):

    def __init__(
        self,
        nombre_actual
    ):

        super().__init__()

        self.nombre = ""

        self.setWindowTitle(
            "Renombrar conversación"
        )

        self.setModal(
            True
        )

        self.setFixedWidth(
            420
        )

        self.crear_interfaz(
            nombre_actual
        )

    # ==========================================
    # CREAR INTERFAZ
    # ==========================================

    def crear_interfaz(
        self,
        nombre_actual
    ):

        layout = QVBoxLayout(
            self
        )

        layout.setContentsMargins(
            24,
            22,
            24,
            20
        )

        layout.setSpacing(
            10
        )

        # ==========================================
        # TITULO
        # ==========================================

        titulo = QLabel(
            "Renombrar conversación"
        )

        titulo.setStyleSheet('')

        # ==========================================
        # DESCRIPCIÓN
        # ==========================================

        descripcion = QLabel(
            "Cambia el nombre de esta conversación."
        )

        descripcion.setStyleSheet('')

        # ==========================================
        # CAMPO DE TEXTO
        # ==========================================

        self.entrada = QLineEdit()

        self.entrada.setText(
            nombre_actual
        )

        self.entrada.selectAll()

        self.entrada.setFixedHeight(
            40
        )

        self.entrada.setStyleSheet('')

        # ==========================================
        # BOTONES
        # ==========================================

        panel_botones = QHBoxLayout()

        panel_botones.setSpacing(
            8
        )

        panel_botones.addStretch()

        boton_cancelar = QPushButton(
            "Cancelar"
        )

        boton_cancelar.setFixedHeight(
            38
        )

        boton_cancelar.setStyleSheet('')

        boton_guardar = QPushButton(
            "Guardar"
        )

        boton_guardar.setFixedHeight(
            38
        )

        boton_guardar.setStyleSheet('')

        panel_botones.addWidget(
            boton_cancelar
        )

        panel_botones.addWidget(
            boton_guardar
        )

        # ==========================================
        # AGREGAR ELEMENTOS
        # ==========================================

        layout.addWidget(
            titulo
        )

        layout.addWidget(
            descripcion
        )

        layout.addWidget(
            self.entrada
        )

        layout.addSpacing(
            8
        )

        layout.addLayout(
            panel_botones
        )

        # ==========================================
        # EVENTOS
        # ==========================================

        boton_cancelar.clicked.connect(
            self.reject
        )

        boton_guardar.clicked.connect(
            self.guardar
        )

        self.entrada.returnPressed.connect(
            self.guardar
        )

    # ==========================================
    # GUARDAR
    # ==========================================

    def guardar(self):

        nombre = self.entrada.text().strip()

        if not nombre:

            return

        self.nombre = nombre

        self.accept()

# ==========================================
# DIÁLOGO PARA EDITAR MEMORIA
# ==========================================

class MemoryEditDialog(QDialog):

    def __init__(
        self,
        category,
        key,
        value,
        importance
    ):

        super().__init__()

        self.categoria = ""
        self.clave = ""
        self.valor = ""
        self.importancia = importance

        self.setWindowTitle(
            "Editar memoria"
        )

        self.setModal(True)

        self.setFixedWidth(
            460
        )

        self.crear_interfaz(
            category,
            key,
            value,
            importance
        )

    # ==========================================
    # CREAR INTERFAZ
    # ==========================================

    def crear_interfaz(
        self,
        category,
        key,
        value,
        importance
    ):

        layout = QVBoxLayout(
            self
        )

        layout.setContentsMargins(
            24,
            22,
            24,
            20
        )

        layout.setSpacing(
            10
        )

        titulo = QLabel(
            "Editar memoria"
        )

        titulo.setStyleSheet('')

        descripcion = QLabel(
            "Modifica la información que Local AI recuerda."
        )

        descripcion.setStyleSheet('')

        # ==========================================
        # CATEGORÍA
        # ==========================================

        etiqueta_categoria = QLabel(
            "Categoría"
        )

        self.campo_categoria = QLineEdit(
            category
        )

        # ==========================================
        # CLAVE
        # ==========================================

        etiqueta_clave = QLabel(
            "Clave"
        )

        self.campo_clave = QLineEdit(
            key
        )

        # ==========================================
        # VALOR
        # ==========================================

        etiqueta_valor = QLabel(
            "Valor"
        )

        self.campo_valor = QLineEdit(
            value
        )

        # ==========================================
        # IMPORTANCIA
        # ==========================================

        etiqueta_importancia = QLabel(
            "Importancia"
        )

        self.campo_importancia = QSpinBox()

        self.campo_importancia.setRange(
            1,
            5
        )

        self.campo_importancia.setValue(
            importance
        )

        # ==========================================
        # ESTILO CAMPOS
        # ==========================================

        estilo_campo = """
            QLineEdit {
                background-color: #f5f5f5;
                border: 1px solid #dddddd;
                border-radius: 8px;
                padding: 8px 10px;
                font-size: 14px;
                color: #333333;
            }

            QLineEdit:focus {
                background-color: #ffffff;
                border: 1px solid #2b7cff;
            }

            QSpinBox {
                background-color: #f5f5f5;
                border: 1px solid #dddddd;
                border-radius: 8px;
                padding: 6px 8px;
                font-size: 14px;
                color: #333333;
            }

            QSpinBox:focus {
                background-color: #ffffff;
                border: 1px solid #2b7cff;
            }

            QSpinBox::up-button,
            QSpinBox::down-button {
                width: 22px;
                border-left: 1px solid #dddddd;
                background-color: #eeeeef;
            }

            QSpinBox::up-button:hover,
            QSpinBox::down-button:hover {
                background-color: #e0e0e2;
            }
        """

        self.campo_categoria.setStyleSheet('')

        self.campo_clave.setStyleSheet('')

        self.campo_valor.setStyleSheet('')

        self.campo_importancia.setStyleSheet('')

        # ==========================================
        # BOTONES
        # ==========================================

        botones = QHBoxLayout()

        botones.addStretch()

        boton_cancelar = QPushButton(
            "Cancelar"
        )

        boton_guardar = QPushButton(
            "Guardar"
        )

        boton_cancelar.setFixedHeight(
            38
        )

        boton_guardar.setFixedHeight(
            38
        )

        boton_cancelar.setStyleSheet('')

        boton_guardar.setStyleSheet('')

        botones.addWidget(
            boton_cancelar
        )

        botones.addWidget(
            boton_guardar
        )

        # ==========================================
        # AGREGAR ELEMENTOS
        # ==========================================

        layout.addWidget(
            titulo
        )

        layout.addWidget(
            descripcion
        )

        layout.addSpacing(
            6
        )

        layout.addWidget(
            etiqueta_categoria
        )

        layout.addWidget(
            self.campo_categoria
        )

        layout.addWidget(
            etiqueta_clave
        )

        layout.addWidget(
            self.campo_clave
        )

        layout.addWidget(
            etiqueta_valor
        )

        layout.addWidget(
            self.campo_valor
        )

        layout.addWidget(
            etiqueta_importancia
        )

        layout.addWidget(
            self.campo_importancia
        )

        layout.addSpacing(
            8
        )

        layout.addLayout(
            botones
        )

        boton_cancelar.clicked.connect(
            self.reject
        )

        boton_guardar.clicked.connect(
            self.guardar
        )

    # ==========================================
    # GUARDAR
    # ==========================================

    def guardar(self):

        categoria = self.campo_categoria.text().strip()
        clave = self.campo_clave.text().strip()
        valor = self.campo_valor.text().strip()

        if not categoria or not clave or not valor:
            return

        self.categoria = categoria
        self.clave = clave
        self.valor = valor
        self.importancia = (
            self.campo_importancia.value()
        )

        self.accept()
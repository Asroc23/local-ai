# Arquitectura del proyecto Local AI

## Resumen

Local AI ofrece una interfaz gráfica con PySide6 y una CLI en Python para conversar con LM Studio mediante su API compatible con OpenAI. Guarda conversaciones, mensajes, resúmenes y recuerdos permanentes en SQLite. La GUI se inicia con `python -m gui.main_window` y la CLI con `python main.py`.

## Diagrama de componentes de la CLI

```mermaid
flowchart LR
    Usuario[Usuario en terminal] --> Main[main.py\nCLI y orquestación]
    Main --> Mem[backend/memory.py\ncontexto, resumen y recuerdos]
    Main --> Extractor[backend/memory_extractor.py\nextrae recuerdos del mensaje]
    Main --> DB[backend/database.py\nacceso SQLite]
    Mem --> DB
    Extractor --> Client[backend/lmstudio.py\ncliente HTTP asíncrono]
    Main --> Client
    Client <-->|HTTP /v1/chat/completions| LMStudio[Servidor local LM Studio]
    DB <-->|SQL| SQLite[(data/conversations.db)]
```

## Flujo de un mensaje

```mermaid
sequenceDiagram
    actor U as Usuario
    participant CLI as main.py
    participant M as Memory
    participant DB as Database / SQLite
    participant L as LMStudioClient
    participant E as MemoryExtractor

    U->>CLI: Escribe mensaje
    CLI->>DB: Guarda mensaje del usuario
    CLI->>M: Limita historial RAM a 20 mensajes
    M->>DB: Busca hasta 5 recuerdos relevantes
    CLI->>L: Envía system + memoria relevante + historial
    L-->>CLI: Respuesta en streaming
    CLI->>DB: Guarda respuesta del asistente
    CLI->>E: Analiza el mensaje del usuario
    E->>L: Solicita JSON en streaming
    L-->>E: Resultado de extracción
    E-->>CLI: Recuerdo candidato validado
    CLI->>M: Crea o actualiza recuerdo
    M->>DB: Persiste el recuerdo
    opt Hay 20 mensajes nuevos desde el último resumen
        CLI->>M: Genera resumen
        M->>L: Envía resumen anterior e historial antiguo
        L-->>M: Resumen actualizado
        M->>DB: Guarda resumen y contador
    end
    CLI-->>U: Muestra respuesta y estadísticas
```

## Responsabilidades por archivo

| Archivo | Responsabilidad |
| --- | --- |
| `main.py` | Punto de entrada. Mantiene el bucle de consola, procesa comandos, coordina SQLite, memoria y LM Studio, y muestra respuestas/estadísticas. |
| `backend/lmstudio.py` | Cliente asíncrono `httpx` para listar modelos, hacer chat normal y recibir streaming SSE. Configura host, puerto y modelo desde `.env` y conserva el uso reportado por la última llamada. |
| `backend/database.py` | Crea/migra el esquema y encapsula operaciones SQLite para conversaciones, mensajes, resúmenes y recuerdos permanentes. |
| `backend/memory.py` | Construye el contexto de conversación, limita y valida el historial, genera resúmenes, administra recuerdos y busca recuerdos relevantes por coincidencia de palabras. |
| `backend/memory_extractor.py` | Pide al modelo que clasifique un mensaje de usuario y devuelva un recuerdo en JSON; limpia bloques Markdown y valida los campos básicos. |
| `test_resumen.py` | Prueba manual de la lógica de resumen y de que una corrección reciente (Shippo en lugar de Alfa) prevalezca. No usa un framework de pruebas. |
| `requirements.txt` | Dependencias Python declaradas. |

## Datos persistentes

La base predeterminada es `data/conversations.db` (se crea al iniciar `Database`).

| Tabla | Datos principales |
| --- | --- |
| `conversations` | `id`, `title`, `summary`, `summary_message_count`, `summary_last_message_id`, `created_at`. |
| `messages` | `id`, `conversation_id`, `role`, `content`, `created_at`. Roles usados por la app: `user` y `assistant`. |
| `memory` | `id`, `category`, `key`, `value`, `importance`, `created_at`, `updated_at`. |
| `generations` | Identificadores de generación, conversación y mensajes; estado, fechas y `error_type`. El esquema de generaciones es versión 1. |

El archivo `.env` y `data/` están excluidos por `.gitignore`; no incluir secretos ni una base de datos real al compartir el proyecto. Hay archivos `.backup` y `*-backup` en el workspace, pero no participan en la ejecución normal descrita aquí.

## Contexto y memoria

- En una conversación abierta, `Memory.cargar_memoria` agrega el resumen persistido al mensaje `system` y conserva en orden los mensajes pendientes, incluidos roles consecutivos e historiales que empiezan con `assistant`.
- Durante el intercambio, `Memory.limitar_memoria` conserva el mensaje de sistema y los mensajes de contexto solicitados; no descarta automáticamente el historial pendiente al llegar a 20.
- Después de una respuesta correcta, `MemoryExtractor.analizar` procesa el mensaje escrito por el usuario. Las categorías que el prompt propone son `preferencias`, `proyectos`, `configuracion`, `objetivos`, `aprendizaje` e `informacion_personal`; importancia de 1 a 5.
- La extracción solo comprueba estructura/campos e importancia. La categoría no se valida contra una lista permitida en Python.
- `Memory.guardar_memoria_automatica` inserta o actualiza según coincidencia exacta de categoría y clave.
- `Memory.buscar_memorias_relevantes` puntúa coincidencias simples de palabras en categoría, clave y valor, añade importancia y devuelve hasta cinco. No usa embeddings ni búsqueda semántica del modelo.
- Se intenta resumir cuando hay al menos 20 mensajes reales y han entrado 20 desde el contador del último resumen. Se resume el historial anterior a los últimos 20; el nuevo resumen sustituye al anterior.

## Comandos de consola

- `/nueva`: crea una conversación nueva.
- `/listar`: lista conversaciones.
- `/abrir ID`: carga conversación, resumen e historial.
- `/borrar ID`: elimina mensajes y conversación; si era la activa, crea otra.
- `/titulo TEXTO`: cambia el título de la conversación activa.
- `/limpiar`: reinicia solo el contexto en RAM; no borra mensajes guardados.
- `/memorias`: lista recuerdos permanentes.
- `/memoria ID`: muestra un recuerdo.
- `/memoria editar ID`: edita categoría, clave, valor e importancia.
- `/memoria borrar ID`: elimina un recuerdo.
- `/salir`: termina el proceso.

## Configuración y ejecución

Variables leídas por `backend/lmstudio.py`:

| Variable | Predeterminado | Uso |
| --- | --- | --- |
| `LM_STUDIO_HOST` | `127.0.0.1` | Host del servidor LM Studio. |
| `LM_STUDIO_PORT` | `1234` | Puerto del servidor. |
| `LM_STUDIO_MODEL` | `google/gemma-3-4b` | Identificador del modelo. |

LM Studio debe estar ejecutándose y tener un modelo disponible. Para iniciar la app, con el entorno virtual y dependencias instaladas, ejecutar `python3 main.py` desde la raíz del proyecto. Para la prueba manual del resumen: `python3 test_resumen.py` (crea una conversación de prueba en la base predeterminada).

## Recepción, cancelación y estados

La GUI permite detener cooperativamente la recepción cuando la base dispone del esquema de generaciones. La CLI acepta `Ctrl+C`, informa de la interrupción y termina con código 130. Si existe un parcial, solo confirma que se guardó después de comprobarlo. El cierre de la conexión local no confirma que LM Studio haya detenido la inferencia remota.

El prompt y el estado de generación se registran al iniciar. La finalización guarda atómicamente el parcial o la respuesta y el estado terminal; no crea una respuesta vacía y es idempotente. Las generaciones pendientes se marcan como interrumpidas al recuperar una base compatible. Los prompts sin respuesta se excluyen del contexto activo, mientras que los parciales guardados se incluyen. Las bases históricas sin el esquema conservan su ruta de compatibilidad; en CLI un parcial interrumpido se muestra, pero no se persiste para el contexto posterior.

Los estados de cancelación, interrupción y error se reconstruyen desde los metadatos al reabrir una conversación en GUI o CLI. Los indicadores se muestran separados del contenido y no se envían al modelo. Los errores secundarios de memoria o resumen se comunican por separado y no sustituyen una respuesta principal completa.

## Plazos e instrumentación

Los valores configurables y sus valores predeterminados se documentan en `.env.example`. El cliente clasifica `timeout_connect`, `timeout_write`, `timeout_pool`, `timeout_read`, `timeout_first_content`, `timeout_idle`, `timeout_finish` y `timeout_total`; este último también se utiliza para los límites de memoria, resumen y consulta de modelos. Los eventos SSE inválidos o un EOF prematuro se clasifican estructuralmente como `protocolo_sse`; los errores HTTP, de conexión y los eventos válidos de error del servidor conservan la categoría de recepción cuando corresponde.

`LOCAL_AI_PERF=1` activa la instrumentación opcional de GUI: registra contadores, etapas, categorías y tiempos, sin registrar prompts ni respuestas. No dispone de una medición independiente fiable del cierre. La limpieza es cooperativa y no tiene un plazo independiente garantizado; un cierre que falla no puede considerarse exitoso.

## Validación de UI.5.5

La suite final pasó 252 pruebas automatizadas. La validación TCP controlada registró 44 de 45 escenarios aprobados; el intento de `WriteTimeout` no se reprodujo. `ConnectTimeout` tampoco se reprodujo por TCP real y `PoolTimeout` se observó con un cliente HTTPX independiente, no integrado en Local AI. La validación funcional real fue aceptada en 62 de 62 comprobaciones, incluidas las correcciones de CLI; la GUI offscreen no sustituye una evaluación visual de escritorio.

El timeout de resumen tiene cobertura controlada, pero no se probó con LM Studio real. No hay confirmación de que la inferencia remota termine tras cancelar la recepción. Las pruebas controladas y su procedimiento están en `tests/validation/`.

## Límites y puntos útiles para mejoras

### Integridad de resúmenes y preparación de UI.6

`summary_message_count` conserva su significado histórico: cantidad total de mensajes de usuario y asistente persistidos al capturar el historial de la última actualización, incluidos prompts excluidos del contexto. `summary_last_message_id` identifica la última fila efectivamente resumida. Las bases nuevas incorporan la columna nullable; las bases existentes sin ella conservan lectura y requieren llamar explícitamente a `Database.migrar_frontera_resumen()` para actualizar resúmenes. El resumen, el contador y la frontera se guardan juntos mediante una actualización condicional, sin mantener abierta una transacción durante la inferencia. Las capturas obsoletas, o de conversaciones eliminadas, se descartan. Si llegan mensajes durante la inferencia, permanecen en SQLite y se incluyen en el contexto devuelto por esa actualización.

Los resúmenes históricos no tienen una frontera fiable y mantienen la nueva columna en NULL: se conserva todo el historial válido aunque pueda repetirse información, hasta una actualización confirmada. Las nuevas compactaciones no atraviesan turnos incompletos y mantienen al menos 20 mensajes pendientes. La reconstrucción de GUI y CLI incluye los mensajes pendientes sin recortarlos a 20; la capacidad efectiva de contexto depende del modelo y no se conoce universalmente. Una frontera histórica explícita puede dejar una respuesta de asistente al inicio: se conserva su rol, aunque no se ha comprobado que todas las plantillas de modelos acepten esa secuencia.

Los mensajes consecutivos con el mismo rol se conservan por separado y en orden; algunas plantillas de modelos podrían rechazarlos. La compactación se detiene ante una secuencia de roles irregular en vez de saltar mensajes, por lo que el historial pendiente podría crecer.

La GUI usa un coordinador serial: después de persistir la respuesta principal restaura escritura y navegación, mientras memoria y resumen se ejecutan en trabajos independientes. Una solicitud principal pendiente tiene prioridad sobre secundarias no iniciadas; el contexto se construye al empezar. Solo hay una inferencia local gestionada a la vez. La disponibilidad de escritura no implica que otra inferencia ya haya comenzado.

El cierre es diferido: descarta y comunica los trabajos pendientes, solicita cancelación cooperativa y conserva los workers y el bloqueo SQLite hasta su finalización efectiva. No hay terminación forzada ni plazo máximo; cancelar la recepción local tampoco confirma que LM Studio haya detenido la inferencia remota.

### Validación de UI.6

La suite anterior a UI.6.3 tenía 289 pruebas correctas; la suite final de UI.6.3.C.1 pasó 292 pruebas. La validación funcional UI.6.3.B fue aprobada por el usuario con 19/19 comprobaciones en el entorno temporal y LM Studio real con `nvidia-nemotron-3.5-bolt-e4b`. Las tres muestras de persistencia a escritura fueron 38.142, 30.489 y 37.162 ms, promedio 35.264 ms; en las tres se cumplió el objetivo orientativo de 200 ms. Son muestras de un entorno concreto, no un límite garantizado ni una medición del inicio de la siguiente inferencia. Los intervalos breves de un trabajo de resumen no prueban por sí mismos que haya ocurrido una inferencia de resumen.

Durante la validación de UI.6 se observaron advertencias de Wayland y QPixmap. En UI.7 se corrigieron las rutas relativas de imágenes; la validación específica en Wayland permanece pendiente.

### UI.7: interfaz y validación

La GUI usa PySide6 con recursos SVG locales, temas claro y oscuro persistidos mediante QSettings y un compositor multilínea. El historial ofrece búsqueda, selección y acciones por conversación. El texto del streaming se agrega por lotes a un documento provisional estable; el Markdown enriquecido, los bloques de código y las tablas se aplican al finalizar. La copia de la respuesta conserva el texto original; los bloques de código y tablas tienen sus propias acciones de copia. La navegación y el seguimiento del final siguen las políticas de UI.6.

La prueba aislada `venv/bin/python tools/validar_ui_aislada.py` crea datos y configuración temporales y utiliza un cliente simulado. Con `--lm-studio --host 172.16.0.40 --port 1234` usa el modelo `nvidia-nemotron-3.5-bolt-e4b`. La validación funcional real fue aprobada por el usuario en siete comprobaciones; también se verificaron respuesta, persistencia y disponibilidad de escritura en una base temporal. La suite de consolidación pasó 307 pruebas automatizadas.

Limitaciones: el Markdown enriquecido se aplica al finalizar la generación; Wayland sigue pendiente de validación específica; y el ajuste tipográfico final, pese a las comprobaciones automáticas de tamaños y pesos de Qt y a las capturas aisladas de ambos temas, queda pendiente de comprobación visual por el usuario. No se ha iniciado UI.8.

### UI.7.1: copia enriquecida

El control dividido de las respuestas copia por defecto HTML independiente del tema, texto legible y el Markdown original en `text/markdown`. El menú permite copiar texto plano o Markdown. Código y tablas conservan sus copias independientes; todos los controles confirman la operación durante dos segundos sin bloquear la interfaz. La conversión se ejecuta únicamente al solicitar una copia, no durante el streaming ni al completar la respuesta, y no realiza solicitudes al modelo.

La validación funcional de UI.7.1 fue aprobada por el usuario en 8/8 comprobaciones. Una prueba aislada de LibreOffice Writer confirmó mediante su API que el pegado conservó un encabezado y una tabla reales; no se hizo una revisión visual manual de Writer. La suite de consolidación pasó 312 pruebas. `QT_QPA_PLATFORM=offscreen venv/bin/python tools/benchmark_ui71.py` compara el renderizado anterior y actual sin red ni base de datos: en una ejecución local, la mediana de 15 muestras para 1.963 caracteres y 50 fragmentos fue de 27,10 ms antes y 27,49 ms después. Es una muestra sintética que excluye la creación de widgets, la copia y la inferencia, y no garantiza rendimiento en otros entornos.

### UI.8: configuración de la GUI

El engranaje abre las secciones Conexión, Modelo, Apariencia y Acerca de. La GUI guarda host, puerto y modelo en QSettings de la organización y aplicación `Local AI`, bajo `conexion/host`, `conexion/puerto` y `conexion/modelo`; el tema conserva la clave `tema`. La ubicación concreta depende de Qt y del sistema; en Linux con configuración habitual es `~/.config/Local AI/Local AI.conf` o la ruta equivalente bajo `XDG_CONFIG_HOME`.

La prioridad en la GUI es: configuración explícita del lanzador cuando `LOCAL_AI_CONFIG_OVERRIDE=1`; preferencias persistidas; variables de entorno, incluidas las cargadas desde `.env` por python-dotenv sin reemplazar variables existentes; y valores predeterminados del cliente. Un lanzador aislado utiliza directorios temporales y activa esa prioridad explícita. Sus cambios guardados se aplican durante la sesión, pero una nueva ejecución vuelve a priorizar los valores explícitos. La CLI no consulta QSettings y mantiene la prioridad de variables de entorno, `.env` y valores predeterminados. La GUI nunca escribe `.env`.

Probar conexión y actualizar modelos realizan únicamente GET `/v1/models` mediante un worker independiente. Cada consulta lleva un identificador; los resultados antiguos se descartan al cambiar host, puerto o iniciar otra consulta. Los identificadores se muestran sin modificar. La GUI señala embeddings solo si la API declara explícitamente `type: embedding`; no infiere capacidades a partir del nombre. Los cambios de conexión y modelo se guardan y aplican al cliente compartido solo si el coordinador no tiene trabajos activos ni pendientes; la apariencia puede cambiarse sin afectar inferencias.

La validación manual de UI.8 fue aprobada por el usuario en 20/20 comprobaciones. El endpoint real `/v1/models` devolvió 13 identificadores y no declaró capacidades de embeddings; no se realizaron inferencias reales adicionales para la consolidación. La suite final pasó 327 pruebas automatizadas.

Durante la espera de una solicitud principal, la burbuja del asistente muestra un indicador animado con el estado de turno, generación o detención. Desaparece al llegar el primer contenido visible o al finalizar; su temporizador se detiene al ocultarse y no interviene en memoria ni resumen. El control de copia permanece oculto hasta disponer de una respuesta terminada o un parcial conservado. Las capturas aisladas de los temas claro y oscuro se encuentran en `artifacts/ui8/`; el indicador queda pendiente de una última comprobación visual del usuario.

### Auditoría funcional temporal

Con la CLI cerrada se adquirió el bloqueo exclusivo y se inspeccionó la base funcional temporal en modo de solo lectura, sin construir `Database`. La integridad y claves foráneas fueron correctas; se validaron las columnas y referencias de las tablas principales, el esquema de generaciones y la columna de frontera. Se encontraron 4 conversaciones, 8 mensajes, 3 memorias y 3 generaciones completas; no había generaciones pendientes, respuestas parciales, adjuntos ni inconsistencias de asociación. No había resúmenes no vacíos ni fronteras no nulas, por lo que esta auditoría no demuestra la coherencia de una frontera poblada en ese entorno. Las pruebas sintéticas separadas cubren la migración, la recuperación de pendientes y las verificaciones de integridad.

### Migración definitiva de UI.6

La migración autorizada se aplicó a la base habitual el 9 de diciembre de 2026 después de un respaldo SQLite, copia de adjuntos y ensayo idempotente. El respaldo privado es `/home/oscar/local-ai-backups/migracion-ui6-3f444d1a2981/`. La verificación posterior confirmó 3 conversaciones, 57 mensajes, 110 memorias, una generación histórica en estado `error` conservada sin cambios y ninguna generación pendiente. La columna `summary_last_message_id` y el esquema de generaciones están disponibles; `integrity_check` y `foreign_key_check` fueron correctos. Se conservaron 19 archivos físicos con hashes verificados y no se reconstruyeron registros de adjuntos. La reapertura de una copia migrada pasó sin cambios y el bloqueo se liberó.

Los identificadores de las tres mediciones funcionales aparecen como generaciones completas en la base temporal auditada. Sigue existiendo una diferencia entre sus recuentos auditados —sin respuestas parciales, resúmenes no vacíos ni fronteras pobladas— y algunas comprobaciones manuales reportadas; no se ha establecido su causa y no se atribuye una explicación. La validación manual reportada y la auditoría de datos miden evidencias distintas.

### Migración y recuperación

La apertura con `Database` puede crear tablas, añadir columnas históricas y recuperar generaciones abandonadas. Antes de abrir una base real, detener GUI y CLI y verificar que no existan otros escritores. El bloqueo es cooperativo: no protege frente a programas que no lo respeten.

`tools/migrar_base_segura.py` exige rutas explícitas de una base existente, el directorio que contiene todos sus adjuntos y un directorio de respaldo nuevo. Sin `--aplicar` adquiere el bloqueo, inventaría sin `Database`, crea un respaldo mediante SQLite Backup, copia y verifica los adjuntos con SHA256, y ensaya la migración dos veces sobre una copia. El manifiesto conserva la identidad del inode, las rutas, recuentos y hashes. El ejecutor rechaza adjuntos referenciados ausentes o fuera del directorio de respaldo, enlaces simbólicos en los adjuntos, referencias foráneas inválidas y asociaciones de generaciones inválidas.

Con autorización expresa posterior, añadir `--aplicar` hace el mismo respaldo y ensayo antes de modificar la base. Se añade explícitamente `summary_last_message_id`; si ya existe el esquema validado de generaciones, se conserva y se recuperan explícitamente las pendientes porque `Database` reutiliza el bloqueo adquirido por el ejecutor. Se comparan los registros y las columnas originales, permitiendo únicamente el cambio de las generaciones abandonadas a `interrumpida`. El esquema de generaciones ausente no se instala automáticamente. Las copias y el manifiesto pueden contener datos privados y deben protegerse.

Si la aplicación falla durante la migración, se restaura mediante SQLite Backup sobre el mismo inode bloqueado y se compara el inventario. Para una interrupción del proceso que impida esa recuperación, con todos los escritores cerrados puede ejecutarse el mismo programa con `--restaurar` y las mismas rutas; verifica hashes, adjuntos e identidad antes de restaurar. Si los adjuntos originales cambiaron o el inode ya no coincide, se detiene y requiere recuperación manual. El respaldo de adjuntos no se restaura automáticamente. La comparación cubre las tablas de la aplicación y no sustituye una revisión de tablas de terceros o de archivos externos. Cualquier migración posterior de una base real requiere autorización expresa.

### Comprobación pendiente de compatibilidad de roles

La validación ordinaria no prueba secuencias históricas irregulares. En una sesión futura autorizada, enviar al mismo modelo dos solicitudes sintéticas independientes con los siguientes arreglos `messages`, sin normalizar ni fusionar roles:

1. `system: Responde solo OK`, `user: dato A`, `user: dato B`, `assistant: OK`, `user: Responde solo OK`.
2. `system: Responde solo OK`, `assistant: respuesta histórica anterior`, `user: Responde solo OK`.

Comprobar que cada solicitud es aceptada y responde sin error de plantilla; registrar también cualquier rechazo. Esto verifica la aceptación de la forma de los mensajes, no garantiza la comprensión de historiales largos. No se ha hecho una inferencia para esta comprobación.

- Mejora de usabilidad pendiente: la CLI trata comandos desconocidos como texto para el modelo; por ejemplo, `/abiri 11` no se reconoce como `/abrir 11`.
- Las mediciones históricas de memoria y resumen anteriores al desacoplamiento son observaciones puntuales y no garantizan rendimiento.
- La interfaz actual es síncrona para entrada de consola, aunque las llamadas al modelo son asíncronas.
- El extractor hace una segunda llamada al modelo tras cada respuesta correcta, lo que añade latencia.
- `client.last_usage` se actualiza en cada llamada, incluida la extracción; las estadísticas impresas después de extraer memoria pueden corresponder a esa última llamada y no solo a la respuesta visible.
- El prompt se conserva en SQLite si falla la recepción; sin respuesta asociada se excluye del contexto activo.
- La búsqueda de recuerdos es léxica y la deduplicación depende de coincidencia exacta de clave/categoría.
- La validación automatizada y TCP controlada no sustituye las comprobaciones con el modelo y el escritorio reales.
- Aunque `requirements.txt` declara FastAPI y Uvicorn, no se encontraron rutas o una aplicación web en los archivos Python revisados.

## Contexto para pedir ayuda a otra IA

Puedes pegar este bloque junto con el diagrama y los archivos relevantes:

> Estoy trabajando en Local AI, un asistente local de consola en Python. `main.py` coordina la aplicación; `backend/lmstudio.py` se comunica por HTTP asíncrono y streaming con LM Studio; `backend/database.py` persiste conversaciones, mensajes, resúmenes y recuerdos en SQLite (`data/conversations.db`); `backend/memory.py` reconstruye contexto, limita el historial a 20 mensajes, genera resúmenes al acumular 20 mensajes nuevos y busca hasta cinco recuerdos por coincidencias de palabras; `backend/memory_extractor.py` extrae recuerdos estructurados del mensaje del usuario mediante el modelo. La configuración de LM Studio usa `LM_STUDIO_HOST`, `LM_STUDIO_PORT` y `LM_STUDIO_MODEL`. La aplicación ofrece GUI y CLI. Antes de proponer cambios, identifica el archivo/flujo responsable, preserva los datos de SQLite y propone una validación enfocada. Mi mejora concreta es: [describir aquí].

## Recuperación documental y referencias

La GUI incorpora PDF por conversación y la generación recupera fragmentos del índice persistente correspondiente. El índice distingue el modelo y los parámetros de fragmentación; modificar tamaño o solapamiento crea una identidad nueva sin borrar índices históricos. La respuesta registra las fuentes recuperadas por identificador, nombre y página física, y marca las citas cuyos identificadores aparecen en ella. Esta coincidencia no verifica que la fuente respalde semánticamente la afirmación. Las fuentes se guardan asociadas al mensaje y se incluyen al copiar la respuesta.

La configuración documental define un contexto manual y reserva para la respuesta. El presupuesto disponible se reduce según el tamaño en bytes del sistema, historial, resumen y memorias presentes en los mensajes, con margen adicional para instrucciones y formato. Se trata de una estimación conservadora, no de una garantía de tokenización exacta ni de la capacidad real del modelo; se debe ajustar al contexto efectivo configurado en el servidor.

La respuesta, sus referencias y el estado terminal de la generación se persisten en una única transacción SQLite; un fallo revierte los tres. En bases sin el esquema de generaciones se guarda la respuesta con sus referencias en una sola transacción. Los parciales conservan el comportamiento existente y no reciben referencias no finalizadas. La coincidencia de identificadores no prueba respaldo semántico.

La migración segura también instala las tablas de índices y referencias documentales. Se ensayó sobre una copia temporal de la base existente, incluidos los 19 archivos históricos sin registro, sin aplicar cambios a la base habitual. El ensayo y la aplicación repetida comprueban integridad, claves foráneas, inventario y hashes; ante un fallo inducido se restaura el respaldo temporal. El presupuesto de contexto sigue siendo aproximado y debe configurarse según el modelo real.

En la GUI, los PDF incorporados se presentan como tarjetas compactas con icono SVG; los nombres largos se abrevian visualmente y conservan el nombre completo en el tooltip. Las fuentes se muestran al finalizar o al cargar una respuesta, distinguiendo citas y fragmentos recuperados. La presentación no modifica la persistencia ni las opciones de copia.

### Consolidación UI.9 y migración autorizada

La migración documental se aplicó a la base habitual el 10 de diciembre de 2026 mediante `tools/migrar_base_segura.py`, después de verificar el inventario y realizar un ensayo idempotente con respaldo. El respaldo nuevo, externo al repositorio, está en `/home/oscar/local-ai-backups/ui9-consolidacion-20261210-7f21c9/`. Antes y después se conservaron 3 conversaciones, 50 mensajes, 110 memorias, 3 generaciones completas y 0 adjuntos registrados; no había generaciones pendientes. Los 19 archivos físicos históricos sin referencias conservaron sus hashes. `integrity_check`, `foreign_key_check`, la comprobación del esquema documental y la adquisición posterior del bloqueo exclusivo fueron correctos.

La auditoría de UI.6 registró 57 mensajes y una generación histórica en estado de error; la observación actual registra 50 mensajes y tres generaciones completas. La evidencia disponible no explica esas diferencias y no permite atribuirlas por sí solas a pérdida de datos. El usuario confirmó la validación manual de UI.9 con LM Studio real como 10/10. El lanzador aislado usa un servidor de embeddings simulado; la evidencia disponible de la validación manual no permite confirmar si la consulta real utilizó embeddings o la alternativa léxica. No se realizó una nueva inferencia para esta consolidación. La suite final de `unittest` pasó 353 pruebas.

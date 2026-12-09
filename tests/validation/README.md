# Validación local TCP/SSE

Estos archivos son recursos de validación, no forman parte del arranque de Local AI. El controlador inicia un servidor HTTP exclusivamente en `127.0.0.1`, con puerto asignado por el sistema, y procesos hijos con entorno explícito sin proxies ni carga dotenv. Usa únicamente texto sintético. No contacta LM Studio ni servicios externos.

Desde la raíz del repositorio, con el entorno virtual existente:

```bash
venv/bin/python -B tests/validation/run_validation.py
```

Algunos sandboxes impiden crear sockets loopback o despertar bucles entre hilos. Si ocurre, la ejecución debe realizarse mediante el mecanismo autorizado del entorno, sin modificar producción. El controlador informa `DIRECTORIO_VALIDACION` y conserva sus archivos, incluido `evidencia.json`; no elimina ese directorio. Cada escenario utiliza su propia subcarpeta privada, y las pruebas de continuidad comparten una base únicamente de manera secuencial. No ejecutar otro cliente sobre esas bases al mismo tiempo.

`isolated_environment.py` crea las rutas bajo un directorio temporal privado, comprueba que los datos no sean enlaces, copia únicamente el icono, define HOME y directorios XDG temporales, fija `PYTHON_DOTENV_DISABLED=1` y construye el entorno permitido. Cambiar el directorio de trabajo no impide que un selector de archivos lea otras rutas: en pruebas adicionales solo deben seleccionarse documentos sintéticos dentro del directorio de validación. No apuntar a bases, adjuntos o respaldos reales.

`controlled_server.py` acepta solo `POST /v1/chat/completions` y `GET /v1/models`, con comportamientos seleccionados por una secuencia preconfigurada. La memoria utiliza streaming igual que la generación principal; por eso se identifica por su posición en la secuencia. No se registran cuerpos ni contenidos. Las sondas separadas ejecutan `LMStudioClient`, GUI real en Qt offscreen y CLI real contra el servidor. `cli_entrypoint.py` verifica el directorio y las rutas antes de ejecutar, sin modificarlo, el punto de entrada CLI real. Qt offscreen no acredita la experiencia visual de escritorio.

Los plazos iniciales de los procesos de aplicación son connect=2, write=8, pool=8, read=8, primer contenido=6, inactividad=4, finalización=1 y totales de memoria, resumen y modelos=2 segundos. Las pruebas de `timeout_read` usan read=1 y total de la operación=5. La evidencia registra el perfil efectivo y tiempos monotónicos; los límites del controlador son solo protección del ensayo, no una garantía de limpieza de producción.

La prueba HTTPX independiente de pool usa una sola conexión compartida y se identifica como evidencia de HTTPX, no de la arquitectura de Local AI, que crea clientes independientes. La prueba de escritura independiente limita la carga a 1 MiB y comunica el resultado observado; un timeout de lectura no demuestra un timeout de escritura. Una conexión rechazada tampoco demuestra `ConnectTimeout`. No se modifican rutas de red ni firewall.

El controlador espera a los procesos creados y cierra sus servidores. Si una sonda sobrepasa el plazo de protección, termina únicamente ese proceso y registra fallo. Un cierre que lanza excepción no demuestra cierre exitoso. La cancelación local tampoco demuestra que un servidor de inferencia real deje de generar. Revisar el archivo de evidencia y los procesos creados antes de cualquier limpieza. El directorio temporal solo debe eliminarse tras autorización.

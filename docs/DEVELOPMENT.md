# Desarrollo

## Entorno

Python ≥ 3.11. Probado en Windows con Python 3.14, PySide6 6.11 y python-snap7 3.2; `requirements-lock.txt` fija las dependencias principales probadas.

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev,s7,modbus,opcua,serial]"
.venv\Scripts\python -m pytest -q
```

Extras: `s7` (python-snap7), `modbus` (pyModbusTCP), `opcua` (asyncua), `serial` (pyserial, para Modbus RTU y Serie/TCP en bruto). ADS no necesita dependencias.

## Pruebas

`python -m pytest -q` cubre el dominio, los protocolos contra servidores TCP reales en localhost (los serie, contra equipos simulados por TCP y `loop://`), alarmas y archivo, scripts, seguridad, idiomas, librerías, la interfaz de Studio y Runtime (Qt offscreen) y los ejemplos. Las pruebas S7 se omiten si falta python-snap7.

Una prueba que escriba dentro del repositorio falla: carga el ejemplo y cambia `project.root` a `tmp_path`, o copia su carpeta allí.

CI (`.github/workflows/tests.yml`) ejecuta Windows y Linux con Python 3.11 y 3.14, además de `pip-audit`. macOS no está en la matriz.

```powershell
.venv\Scripts\python tools/i18n_check.py                       # traducciones de la interfaz
.venv\Scripts\python -m abscada examples/brewery --validate    # validar un proyecto
```

## Arquitectura

Monolito modular. El dominio y las comunicaciones no importan Qt; los adaptadores no conocen pantallas.

| Módulos | Responsabilidad |
| --- | --- |
| `project`, `variable_links`, `structures` | Modelo del proyecto, enlaces y tipos |
| `project_documents`, `project_storage`, `versioning` | Inventario de documentos, lectura y guardado como una transacción, versiones Git |
| `git_repository` | Órdenes de Git sobre un repositorio cuya configuración no es de fiar. Ningún otro módulo ejecuta Git |
| `locked_json` | Archivos con credenciales (`users.json`, `secrets.json`) que cambian varios programas: leer, modificar y escribir con el bloqueo tomado |
| `image_limits` | Coste de una imagen antes de dibujarla |
| `project_validation`, `screen_validation`, `operational_config`, `validation` | Reglas del proyecto por dominios y nombres de archivo |
| `connectors`, `protocol_definition`, `block_reads`, `modbus`, `modbus_rtu`, `serial_link`, `serial_ascii`, `ads`, `opcua` | Transporte y esquemas de conexión y enlace (S7 está en `connectors`; `serial_link` es el puerto serie o TCP en bruto común y decide qué respuestas se pueden creer (`Turns`); `block_reads` planifica y divide los bloques de S7 y Modbus) |
| `runtime` | Punto de entrada: variables, órdenes, arranque y parada de los servicios |
| `values` | Límites de los valores y su única conversión |
| `tag_store` | Muestras y secuencia única de cambios; suscripciones |
| `acquisition` | Un trabajador por conexión: sesiones, órdenes, ciclos y métricas |
| `operations`, `alarms` | Motor de alarmas en memoria y escritor de alarmas y auditoría |
| `recorder`, `recording`, `storage` | Registro cíclico, ficheros diarios, esquema SQLite y consultas |
| `security`, `pki`, `opcua_server`, `opcua_service` | Usuarios y roles, certificados y servidor OPC UA (`opcua_service` separa lo que se publica de las órdenes de los clientes) |
| `scripting`, `script_runner` | Cola de eventos y proceso Python por ejecución |
| `ui`, `studio_shell`, `graphics`, `graphic_properties`, `*_editor` | Studio |
| `table_text`, `variable_table`, `variable_import_dialog` | Tabla de variables: texto de hojas de cálculo, comprobación celda a celda y exportación (ambos sin Qt), y diálogo |
| `tag_picker`, `engineering` | Selector único de variables; listas y formularios de alarmas, registros y visores |
| `element_properties`, `inspector`, `element_commands` | Propiedades de cada control: su definición única, el panel que se construye con ella y los editores que abre |
| `history`, `drafts`, `project_index`, `variable_tree`, `geometry` | Base de Studio: deshacer, texto sin confirmar, datos derivados de las variables, lista de variables y límites de tamaño |
| `checked_variables` | Qué variables ya se han comprobado y con qué contenido, para revisar solo la que cambia |
| `theme`, `icons/`, `flexible_bar`, `column_widths` | Aspecto común (estilo Fusion, colores, iconos de los controles), barras que ceden sitio y anchos de columna |
| `start_dialog`, `first_steps`, `first_users` | Ventana de inicio, guía de un proyecto vacío y primeras cuentas |
| `runtime_window`, `screen_container`, `operation_windows`, `communications_window` | Ventanas de Runtime |
| `viewers`, `alarm_viewer`, `trend_viewer`, `trend_plot`, `viewer_tools` | Controles de alarmas y tendencias, en operación y dibujados en Studio (`viewers.picture`) |
| `paint_objects` | Colores, plumas, fuentes y rectángulos compartidos para pintar |
| `project_languages`, `i18n`, `locales/` | Textos del proyecto y de la interfaz |
| `faceplate_libraries`, `system_library`, `standard_library/` | Librerías publicadas y estándar |

- Cada muestra tiene valor, calidad (good, uncertain, bad), hora de recepción y error.
- **Una secuencia.** Todo cambio pasa por `TagStore.set_many`, que en una sola sección crítica lo numera, le pone hora, lo guarda y se lo entrega a sus observadores. Lo que corre ahí dentro no puede bloquear ni usar el almacén; si falla, queda en el log y los demás reciben el cambio.
- **Una entrada de valores.** Todo valor pasa por `values.coerce`: conectores, órdenes, scripts, clientes OPC UA y valores iniciales. Acota los enteros a 64 bits (de −2^63 a 2^64−1, para que quepan LINT y ULINT) y los textos a 65.536 caracteres Unicode válidos. Los textos de auditoría y mensajes pasan por `values.clean_text`. No escribas en el almacén nada que no venga de ahí.
- **Alarmas.** `AlarmEngine` evalúa cada transición dentro de esa sección, en memoria. Antes de aplicarla resuelve los retardos vencidos hasta su reloj monotónico, con la hora en que vencieron. Solo sus eventos esperan al disco.
- **Tres caminos.** Eventos de alarma, auditoría y registro no comparten cola ni capacidad. `Recorder` no recibe cambios: al vencer cada fichero lee las muestras actuales y las escribe en una transacción.
- **Inserciones agrupadas.** `sqlite3` suelta el bloqueo del intérprete en cada fila, también con `executemany`; con hilos de adquisición ocupados recuperarlo cuesta milisegundos. Usa `storage.insert_rows` para más de unas pocas filas.
- **Huecos del registro.** `Repository.cover` alarga en `recording_spans` el tramo en curso en cada ciclo; un ciclo que no sigue al anterior empieza otro. `follows` une los tramos de dos días. `ProjectSampleReader` marca con `lost` la primera muestra tras cada hueco, **después** de reducir. Quien escriba en un `DailyArchive` pasa la hora del ciclo anterior solo si no falta nada entre medias. Para archivos sin tramos, `ArchiveReader._guess` los deduce.
- **Datos antiguos.** Lo que deja de leerse pasa a `uncertain` en el almacén, con un solo cambio como cualquier otro; ningún consumidor comprueba antigüedades. Lo hace `acquisition.AgeWatch`, un hilo para todas las conexiones, porque el de la conexión puede ser el bloqueado. Duerme hasta la primera lectura que podría vencer y mira por grupo, no por variable. Decide y publica bajo `store.lock`, en bloques de `AGE_BLOCK`. `Runtime.reading(nombre)["cause"]` distingue `stale` de la duda del propio equipo (`uncertain`).
- **Equipo mudo.** `ConnectionWorker.silent` dice que el hilo lleva demasiado dentro de una llamada. Entonces no se admiten órdenes, y al volver se descartan las pedidas antes, como al cambiar de sesión. `Runtime.release` está exento.
- **Pintar.** PySide6 suelta el bloqueo del intérprete al *crear* cada valor de Qt (`QColor`, `QPen`, `QFont`, `QPointF`, `QRectF`), y con hilos de adquisición ocupados recuperarlo cuesta milisegundos. En lo que se pinta en operación usa `paint_objects` y las variantes con números (`moveTo(x, y)`), y graba lo que no cambia en un `QPicture`, como `gauges`.
- **Valores de las pantallas.** La ventana principal pide los cambios una vez por refresco (`Runtime.updates`) y todas las ventanas comparten `samples`. Un control que necesite todas las transiciones usa `Runtime.subscribe` y la cierra en `Viewer.release`.
- **Órdenes.** `Runtime.write` lanza `OrderRejected` si no se admite; `Runtime.refusal(nombre)` da el motivo sin ordenar nada. La orden lleva el número de sesión de su conexión y se comprueba otra vez antes de enviarla. Se admite si el equipo ha respondido con un dato de esa variable en la sesión y su última lectura no falló, **aunque el valor no sirva**: escribir es lo que lo arregla. Si la orden se calcula a partir del valor actual, comprueba además que `Runtime.value_problem(nombre)` esté vacío. `Runtime.release` solo exige conexión y es para soltar pulsadores.
- **Bloqueo del proyecto.** `Runtime.stop` lo suelta cuando no queda ningún hilo de comunicaciones o archivo; si alguno no termina a tiempo, lo suelta un supervisor cuando acaba.
- Las acciones de la interfaz pasan por `Runtime.write`; nunca llaman a una conexión desde un evento Qt.
- `Operations` es el único escritor de alarmas y auditoría, y `Recorder` el de los registros. Un bloqueo de archivo impide dos Runtime sobre el mismo proyecto.
- Studio y Prueba visual usan el mismo renderizador que Runtime, sin adquisición.
- Los simuladores de `tools/plc_simulators/` corren siempre en otro proceso; Runtime no los importa. Viajan dentro del `.exe` (`abscada --simulador <id>`).

### Cambiar el proyecto desde Studio

- **Todo cambio pasa por `Window.change`** (o `mutate`, que muestra el error). Ejecuta la función sobre el modelo vivo, compara con el último estado registrado, valida y anota un paso; si algo falla, el proyecto vuelve a como estaba. Un cambio hecho fuera acabaría dentro del paso siguiente: en las pruebas `Window.unrecorded_edit` lo detecta y la prueba falla. La que edite el modelo a mano llama después a `window.history.reset(window.project)`. Arrastrar y escribir código editan en vivo y se registran al terminar (`end_interaction`, `record_live_edit`).
- `history.History` guarda diferencias en bytes, sin objetos compartidos con el modelo. Al deshacer se sustituyen las colecciones afectadas: no guardes referencias a documentos entre cambios. `Changes.fields` dice qué vistas refrescar.
- `project_index.ProjectIndex` (`studio.index`) calcula una vez por estado `tags()` y los demás datos derivados. En Studio úsalo en lugar de `project.tags()`, sin modificar lo que devuelve.
- **Un campo de texto nuevo se adscribe a un `drafts.Draft`** con `watch`, y su función `apply` lanza una excepción si no puede aplicarlo. No conectes `editingFinished` ni aplaces el alta con un temporizador. Las órdenes de menú se envuelven en `Window.guarded`. Los diálogos modales confirman al aceptar (`EditorDialog.accept`).
- **Un error que impide usar el proyecto se muestra con `Window.show_problem`**, que después abre el sitio donde se corrige. Lo decide `problem_places` con `exc.document`, `exc.item` y `exc.part` (la fila de una lista, como `("curves", id)`), que pone `validation.located`; un documento nuevo del proyecto se añade ahí.
- **Las propiedades de un control se declaran solo en `element_properties.definition()`**: controles o acciones que la tienen, límites, valor por defecto y tipo de campo. De ahí salen el inspector, las propiedades comunes de una selección, **Copiar formato** y lo que se retira al cambiar la acción de un botón. Al aplicar se escribe únicamente lo que el usuario ha cambiado. El valor por defecto debe ser el que usa el renderizador: compártelo con él, como `drawing.stroke_width` o `graphics.border_color`.

### Consumir cambios

| Necesidad | API de `Runtime` |
| --- | --- |
| Valor actual de una variable, o de todas | `sample(nombre)`, `snapshot()` |
| Qué variables han cambiado desde la última vez | `changes(revisión)` → `(revisión, nombres o None)` |
| Lo mismo con sus muestras, del mismo instante | `updates(revisión)` → `(revisión, {nombre: Sample}, completo)` |
| **Todas** las transiciones de unas variables, sin fundir ninguna | `subscribe(nombres, capacity=50000)` → `Subscription` |
| Antigüedad de una lectura y último cambio | `reading(nombre)` |
| Variables enlazadas sin dato válido, por conexión; su causa la da `reading(nombre)` | `invalid_names()` → `{conexión: [nombres]}`, y las internas marcadas como no válidas bajo `""` |

`Subscription.read()` devuelve y retira lo acumulado: `items` (cada uno con `sequence`, `name` y `sample`, por orden), `lost` y `gap`. La primera lectura empieza con la muestra actual de cada variable. Si se llena, conserva lo ya guardado, cuenta en `lost` lo que no cupo y termina con la muestra actual de las variables afectadas, desde el índice `gap`: entre `items[gap-1]` e `items[gap]` falta algo. Llama a `close()` al dejar de usarla.

### Persistencia del proyecto

`project_documents.DOCUMENTS` y `FOLDERS` son el único inventario de lo que es un proyecto. De él salen la carga, el guardado, la recuperación, la detección de cambios externos y las bajas en Git. Para añadir un documento basta con declararlo ahí (y con `omit` si solo se escribe cuando difiere de su valor por defecto) y añadir su atributo a `Project`.

- Un guardado prepara las copias y publica un diario en `.abscada-save-<revisión>/`; desde ese momento está decidido. El nombre del diario es la fase: `commit.json` (completar) o `rollback.json` (deshacer). El detalle está en `project_storage.py`.
- Quien escribe tiene el bloqueo del sistema operativo. Quien lee no bloquea: comprueba que nada cambió mientras leía.
- `Project.disk` guarda los bytes leídos o escritos por última vez. Lo comparten todas las copias del proyecto (deshacer, borradores), porque describe la carpeta y no el modelo.
- `tests/crash_driver.py` mata un proceso antes y después de cada operación de disco de un guardado, y otra vez en cada paso de su recuperación. Pásalo si cambias algo de esto.

Las reglas nuevas van en el módulo de su dominio, dentro de `with located("documento.json"):`, que asocia el error a su archivo y convierte un dato con otra forma en un mensaje. `Project.tags()` recorre el modelo en cada llamada: el modelo son diccionarios que Studio modifica directamente, así que no hay un momento fiable para invalidar una caché. Quien lo necesite varias veces, que lo llame una y pase el resultado.

## Añadir un protocolo

1. Crea un módulo con un adaptador que implemente `connect()`, `read(address, kind)`, `write(address, kind, value)` y `close()` (idempotente). Importa la biblioteca de red dentro de `connect()`, no al abrir Studio.
2. Opcional, `prepare_reads(requests)` para agrupar lecturas: recibe `[(address, kind), ...]` tras conectar y devuelve una lista fija de funciones sin argumentos; cada una devuelve `{índice: valor}` (contrato completo en `read_groups`, `connectors.py`). Las órdenes entran entre función y función: que ninguna haga muchas peticiones.
   - Si el protocolo lee rangos de direcciones, usa `BlockReader` de `block_reads.py`: planifica, aísla las direcciones rechazadas y las reintenta. Solo hay que darle cómo leer un rango y cómo decodificar un valor.
   - Errores (`protocol_definition`): `AddressError` si el equipo rechaza la dirección, `DeviceError` si no puede atender, `ValueRangeError` si el valor de una orden no cabe (usa `pack`). Cualquier otro es un fallo de la conexión. Un grupo entero que falla sin caer la conexión lanza `GroupError(índices, mensaje)`.
   - `plan_reads(config, requests)`, método de clase: las mismas peticiones calculadas sin conectar, para `connectors.read_plan`.
   - `transport_requests`: entero creciente con las peticiones enviadas al equipo desde que se creó el adaptador. Un adaptador nuevo (cada reconexión) empieza en 0.
3. Publica `Factory.definition` como `ProtocolDefinition`: campos de conexión y de enlace con tipos, límites y etiquetas, normalización, validación, resumen y versión del enlace. Studio genera los formularios a partir de ella.
   - Para la tabla de variables (`variable_table.py`), la definición admite, todo opcional: `notation` (`AddressNotation`: cómo se escribe una dirección en una sola celda y cómo se lee), `extent(address, kind)` (`Extent`: qué ocupa, para avisar de solapes), `place(address, kind, position)` (la dirección que sigue a una posición ocupada, para numerar) y `synonyms` (otras formas de escribir el valor de un campo, como `CDAB`). Sin ellos cada campo va en su columna, sin solapes ni numeración.
4. Regístralo con `register("protocol_id", Factory)` y añade la dependencia como extra opcional.
5. Prueba contra un servidor TCP real, incluidos fallos de conexión.

No añadas condiciones por protocolo en la validación del proyecto ni en el editor: todo pasa por la definición. Si cambia el formato de enlace, sube su versión y añade una migración probada. No hay descubrimiento automático de plugins.

### Aspecto y tamaño

- `theme.prepare_application()` fija el estilo, la paleta y la letra antes de crear ninguna ventana. En cuanto una hoja de estilos toca un control, Qt dibuja con el estilo antiguo de Windows las partes que no define (flechas, botones, barras): todas están en `theme.CONTROLS`. Un icono nuevo va en `icons/`.
- Studio debe caber en 911 × 434 (1366 × 768 al 150 %, sin la barra del sistema). Una fila de órdenes es un `FlexibleBar`; lo que oculta tiene que estar también en un menú. La parte larga de un diálogo va dentro de `dialogs.Scrolling`, con los botones fuera. `tests/test_look_and_sizes.py` lo comprueba: añade ahí un diálogo nuevo.
- `tests/test_inspector_look.py` mide las propiedades de todos los controles y acciones en los dos idiomas. Una propiedad con textos largos se declara con `above=True`.

## Añadir un elemento gráfico

Añade el tipo a `KINDS`, a la validación del proyecto, a las herramientas de dibujo (`graphics.TOOL_NAMES`), al renderizador, a las propiedades que le correspondan en `element_properties` y a las pruebas (`tests/test_inspector.py` falla si falta un tipo). La representación es siempre datos JSON.

## Textos e idiomas

La interfaz se escribe en español y cada texto visible pasa por `tr()` de `abscada/i18n.py`. Las traducciones están en `src/abscada/locales/<idioma>.json`.

- Con datos: `tr("¿Eliminar la cuenta {name}?", name=name)`. Nunca una f-string dentro de `tr()`.
- Para un texto en un idioma distinto del activo, márcalo con `N_("…")` y tradúcelo con `i18n.load_catalog(código)`.
- No traduzcas claves, tipos, identificadores ni datos guardados en el proyecto.
- `script_runner.py` corre en otro proceso y no puede importar `tr`.

```powershell
.venv\Scripts\python tools/i18n_check.py               # textos sin traducir o sin uso
.venv\Scripts\python tools/i18n_check.py --leftovers   # literales en español fuera de tr()
.venv\Scripts\python tools/i18n_check.py --export en   # añade a en.json los textos nuevos, vacíos
.venv\Scripts\python tools/i18n_wrap.py <módulo.py>    # envuelve en tr() los textos de un módulo
```

`tests/test_i18n.py` falla si falta una traducción o no coinciden los marcadores `{…}`. Para añadir un idioma: `--export <código>`, traduce el archivo y añade el código a `LANGUAGES`. `ABSCADA_LANG=en` fuerza un idioma para probar.

## Cambiar el formato

Decide si es compatible con v1. Si no lo es, sube la versión e implementa una migración explícita con copia de seguridad, con un fixture del formato anterior y su prueba. Nunca conviertas en silencio un archivo desconocido ni deserialices código.

## Ejemplos y capturas

Los ejemplos se generan con `tools/build_hydro.py`, `build_brewery.py`, `build_beckhoff.py` y `build_showcase.py` (sus README se escriben a mano y se conservan). `src/abscada/example_translations.json` contiene sus textos en inglés. `examples/demo` es un proyecto mínimo para las pruebas.

`tools/capture_docs.py` regenera las capturas de `docs/img/` sobre copias temporales de los ejemplos y sus simuladores. Revísalas cuando cambie el renderizador; no sustituyen a las pruebas.

## Publicar una versión

Anota cada cambio visible en `CHANGELOG.md`, bajo `## [Sin publicar]` (*Añadido*, *Cambiado*, *Corregido*, *Seguridad*). Para publicar, con todo en commit en `main`:

```powershell
.\publicar-version.ps1 --beta --dry-run   # comprobar sin tocar nada
.\publicar-version.ps1 --beta             # 0.5.0b1 -> 0.5.0b2
.\publicar-version.ps1 --patch            # beta -> 0.5.0
.\publicar-version.ps1 0.6.0rc1 --watch   # versión explícita y seguir la compilación
```

`tools/release.py` comprueba que estás en `main`, sin cambios, al día y con notas; ejecuta las pruebas; cambia la versión en `__init__.py` y `pyproject.toml`; fecha el CHANGELOG; y, tras confirmar, hace commit, etiqueta `v…` y sube.

Después, `release.yml` comprueba que la etiqueta coincide con la versión, prueba, compila y prueba el `.exe`, genera SBOM, sumas SHA-256 y atestación, y publica la release con las notas del CHANGELOG (`a`, `b` y `rc` como pre-versión). Si falla, corrige y publica la siguiente versión: no reutilices etiquetas.

Para compilar el ejecutable en local:

```powershell
.venv\Scripts\python -m pip install -e ".[s7,modbus,opcua,serial]" pyinstaller
.venv\Scripts\python packaging/build_exe.py   # dist/abSCADA/abscada.exe y un ZIP
```

## Convenciones

Nombres de API en inglés; interfaz y documentación en español. Evita dependencias nuevas si Python o Qt ya lo resuelven. No prometas capacidades ni compatibilidad con CPU sin pruebas que lo respalden.

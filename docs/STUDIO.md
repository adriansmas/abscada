# Guía de Studio

Studio edita el proyecto; Runtime lo opera en otra ventana sobre una copia tomada al arrancar. Puedes seguir diseñando mientras Runtime funciona, pero los cambios se aplican al reiniciarlo. El lienzo de Studio muestra marcadores neutros, nunca valores de proceso.

## Crear y organizar

Sin argumentos, abSCADA muestra proyectos recientes y ejemplos. **Archivo → Nuevo proyecto…** crea una carpeta con un manifiesto `.abscada` y sus documentos JSON.

Al crearlo, Studio ofrece dar de alta al **administrador** y, si quieres, a un **operador**. Sin usuarios, cualquiera que abra Runtime puede mandar, cambiar consignas y reconocer alarmas; con ellos, Runtime arranca solo para mirar y cada orden queda a nombre de quien la da. **Seguir sin usuarios** (o Esc) lo deja para después: está en **Primeros pasos → Crear usuarios…** y en **Proyecto → Usuarios y roles…**, donde también se cambian los roles y la política de contraseñas.

Studio se puede usar desde 1366 × 768 con los textos de Windows al 150 %. Cuando falta sitio, la barra superior acorta sus textos (el completo queda en la ayuda del botón), las listas se desplazan en horizontal y los paneles y diálogos largos, en vertical.

Un proyecto vacío muestra **Primeros pasos** sobre el lienzo: conectar, crear una variable, dibujar y probar. Se marcan solos y la guía desaparece al terminarlos o al cerrarla.

- **+ Pantalla**, encima del árbol, crea una pantalla.
- Clic derecho en **Proyecto → Pantallas**: nueva pantalla o carpeta, renombrar, duplicar, eliminar y **Usar como pantalla de inicio**. Arrastra pantallas entre carpetas.
- **Librerías → Proyecto**: objetos reutilizables, con el mismo menú.
- **Elementos**: objetos de la pantalla abierta, del fondo al frente. Sirve para seleccionar objetos solapados, bloquearlos, ocultarlos solo en diseño, describirlos y agruparlos.

**Proyecto → Ajustes del proyecto…** reúne nombre, pantalla inicial, idiomas, tamaño propuesto para pantallas nuevas, escalado de las existentes, monitores y retención.

## Texto sin confirmar

Lo que escribes en un campo de Studio pasa al proyecto al pulsar **Intro** o al salir del campo; **Esc** lo descarta. Si no es válido (un nombre repetido, un color mal escrito) se queda en su campo y no se pierde.

Mientras quede texto sin confirmar, un aviso en la barra superior dice dónde está y, si se ha rechazado, por qué. Púlsalo para ir al campo. Guardar, abrir Runtime, deshacer, cambiar de sección o de pantalla y las órdenes de los menús confirman antes ese texto. Si no es válido, la acción no se hace y Studio explica el motivo. Al cerrar, abrir otro proyecto o recargar, puedes guardar, descartar o cancelar. Descartar no borra nada hasta que el otro proyecto se abre o la ventana se cierra: si cancelas la elección de archivo, todo sigue como estaba.

Cuando un error impide guardar o abrir Runtime, o lo encuentra **Proyecto → Revisar el proyecto**, Studio explica el motivo y abre después el sitio donde se corrige: el elemento seleccionado en su pantalla, la variable, la conexión, la alarma, el fichero de registro, la línea del script o los ajustes. Si el error es de una gráfica o de un visor de alarmas, abre su configuración en la curva, el eje o el campo que falla.

La pestaña **Forzado** es distinta porque escribe en el proceso en marcha: solo envía el valor al pulsar **Intro** en su celda. Lo que no se ha enviado se conserva marcado «Sin enviar».

## Dibujar

Inserta con clic o arrastra una herramienta al lienzo. El inspector muestra las propiedades de la pantalla o de la selección.

| Gesto | Resultado |
| --- | --- |
| Clic en un objeto | Seleccionar sin mover |
| Arrastrar un objeto seleccionado | Mover |
| Ctrl+clic o rectángulo | Selección múltiple |
| Tiradores | Redimensionar |
| Flechas / Shift+flechas | Mover 1 px / un paso de cuadrícula |
| Ctrl+rueda / botón central | Zoom / desplazar |
| Esc o clic en el fondo | Volver a las propiedades de pantalla |

**Ver → Ampliar el lienzo** (F11) pliega los paneles laterales; cada uno se puede mostrar u ocultar también por separado y Studio recuerda la elección. Las gráficas y los visores de alarmas miden como mínimo 400 × 280, tanto con los tiradores como en el inspector.

Líneas: clic en origen y destino. Polilíneas y tuberías: clic por vértice; Enter, doble clic o botón derecho termina, Retroceso quita el último punto y Shift restringe a horizontal/vertical. Las tuberías conservan tramos ortogonales y no crean enlaces de proceso.

**Orden**, **Alinear**, **Duplicar**, copiar/pegar y deshacer/rehacer actúan sobre la selección. Con selección múltiple, el inspector muestra las propiedades comunes; un campo vacío no sobrescribe nada hasta que lo editas. Se pueden deshacer los últimos 100 cambios (menos si son muy grandes); deshacer hasta el estado guardado quita el aviso de cambios. **Orden → Copiar formato / Pegar formato** repite un estilo sin tocar variables ni acciones.

Cambiar una propiedad no toca las demás: las que no has escrito siguen con su valor por defecto. Vaciar un color, la ayuda o un umbral lo quita. Al cambiar la acción de un botón desaparecen los datos de la anterior, y si eliges una variable de otro tipo, el valor que se escribe se convierte o pasa al valor inicial de ese tipo.

Los colores son explícitos en cada objeto y estado: `#RRGGBB` o `#AARRGGBB`. No hay paleta compartida; los proyectos antiguos con paleta se convierten a HEX al abrirlos.

## Variables y conexiones

**Variables** y su pestaña **Tipos de datos** definen primitivas (`bool`, `int`, `float`, `string`), estructuras anidadas y arrays. Un array se escribe en el campo Tipo como `float[8]` o `Motor[4]`, tanto en un campo de un tipo como en una variable; sus elementos aparecen como `Motores[2].marcha`. Un tipo se renombra desde su editor o con clic derecho → **Renombrar…**: cambia en las variables, en otros tipos y en los parámetros de los objetos. Cada hoja tiene valor inicial, acceso, enlace y registro propios. **Enlace…** elige conexión y dirección con un formulario propio de cada protocolo. **Duplicar** crea la copia sin enlaces para que asignes sus direcciones.

Para crear variables, escribe el nombre en la última fila de la lista y pulsa Intro; puedes encadenar varias. **Insertar variable encima** o **debajo**, en el menú contextual, abre esa fila entre otras dos.

Las variables se ordenan en **carpetas** (clic derecho → Nueva carpeta, Mover a carpeta, Renombrar, Mover o Eliminar carpeta). Son solo organización: el nombre de una variable no cambia y debe ser único en todo el proyecto. Eliminar una carpeta sube su contenido a la carpeta superior.

### Renombrar y buscar usos

Clic derecho sobre una variable → **Renombrar…**, o sobre un campo de una estructura → **Renombrar campo…** (también cambiando su nombre en la tabla de **Tipos de datos**). Antes de aplicar, abSCADA muestra cuántos usos se actualizarán y dónde. Cambian a la vez:

- pantallas y objetos de librería: variables de los elementos, condiciones, estados, giro y nivel, pasos de botones y enlaces de instancias y ventanas emergentes;
- alarmas, ficheros de registro y curvas de tendencia;
- los enlaces PLC de los campos (las direcciones no cambian);
- al renombrar un campo, todas las variables de ese tipo, sus valores iniciales y los `$motor.campo` de los objetos cuyos parámetros son de ese tipo.

El historial ya grabado se sigue mostrando con el nombre nuevo. Los scripts no se reescriben solos: el diálogo lista los que citan el nombre entre comillas y ofrece sustituirlo en ellos; revísalos si construyen nombres por partes. Si el servidor OPC UA está activo, avisa de que los clientes externos verán el nombre nuevo. Se deshace con Ctrl+Z.

**¿Dónde se usa?** lista los usos de una variable o de una parte de ella. **Eliminar** se niega mientras la variable se use en algún sitio.

### Importar y exportar una tabla de variables

**Importar tabla…** crea o actualiza muchas variables de una vez desde Excel, LibreOffice o un texto. Copia las celdas, con su fila de títulos, y pégalas (Ctrl+V), o abre un CSV. Por ejemplo, con una conexión Modbus `plc`, un registro `proceso` y un tipo `Motor` con los campos `marcha` y `velocidad`:

<!-- tabla de ejemplo -->
```text
Nombre	Tipo	Inicial	Conexión	Dirección	Área	Codificación	Orden de bytes	Escritura	Registro	Descripción
Nivel	float	1,5	plc	100	holding_registers	float32	CDAB		proceso	Nivel del depósito
Motor1.marcha	bool		plc	10	coils					
Motor1.velocidad	float		plc	102	holding_registers	float32		Sí		
Motor1	Motor									
```

- **Títulos**: se reconocen en español y en inglés, en cualquier orden; el resto se asigna a mano en el desplegable de cada columna. Sin títulos, la primera columna se toma como nombre. El separador y la coma decimal se detectan y se pueden cambiar.
- **Nombre**: el de la variable, o la ruta de un campo (`Motor1.velocidad`, `Niveles[2]`), que hereda el tipo de su estructura. La carpeta va en su columna.
- **Dirección**: como se escribe en cada protocolo (`DB5.DBD10`, `100`, `GVL.nivel`, `ns=2;s=Nivel`) o en columnas sueltas. **Numerar direcciones** da a las filas elegidas direcciones seguidas a partir de la primera, según lo que ocupa cada dato, en los protocolos con direcciones numéricas.
- **Vista previa**: cada fila dice si es nueva, si actualiza una variable (con el valor anterior y el nuevo) o si queda igual, y cada error o aviso se marca en su celda: nombre inválido o repetido, tipo, conexión inexistente, dirección mal formada o que se solapa con otra. **Solo con problemas** filtra la lista. Las celdas se corrigen ahí mismo, se copian y se pegan, y **Poner en las elegidas** escribe un valor (conexión, orden de bytes, escritura, registro…) en todas las filas seleccionadas.
- Una columna que no está en la tabla no cambia nada en las variables existentes.
- Se importa todo o nada y se deshace con un solo Ctrl+Z. Si cierras el diálogo, la tabla pegada sigue ahí al volver a abrirlo, hasta que cierres Studio.

**Más → Exportar variables a CSV…** y **Copiar variables como tabla** escriben esa misma tabla, que al importarla deja las variables exactamente igual. El CSV es UTF-8 con BOM. Las celdas que una hoja de cálculo tomaría por una fórmula (`=`, `+`, `-`, `@`) llevan un apóstrofo delante, que se quita al importar.

### Importar un DB de TIA Portal

**Más → Importar DB de TIA Portal…** (o clic derecho sobre una carpeta) crea un DB completo de una vez:

1. En TIA Portal, clic derecho sobre el DB → **Generar fuente a partir de bloques** → **Incluir todos los bloques dependientes**. El archivo contiene los UDT (`TYPE`) y el DB (`DATA_BLOCK`).
2. Pega su texto en el diálogo (o ábrelo con **Abrir archivo de fuente…**), elige la conexión S7, el número de DB y la carpeta.
3. Revisa la vista previa (variable, tipo PLC, tipo, dirección y valor inicial) y los avisos, y acepta.

El DB se crea como **una variable estructurada con su nombre**, así las rutas son las de TIA: `DB_Valvulas.V101.Abierta`, `DB_Valvulas.Niveles[1]`. Cada UDT y cada `Struct` anónimo pasan a ser tipos de datos (un `Struct` se llama `<Padre>_<campo>`), los `Array[a..b]` conservan sus índices y los valores iniciales salen de las declaraciones y de la sección `BEGIN`. Las direcciones se calculan con la disposición de un DB **no optimizado**: bools bit a bit, bytes en el byte siguiente y lo demás, cada estructura y cada array en byte par.

- Un DB con acceso optimizado no tiene direcciones absolutas: se importa la estructura sin enlaces. Desactiva «Acceso optimizado al bloque» en TIA Portal o enlázalo por OPC UA.
- `Bool`, `Byte`, `USInt`, `Int`, `Word`, `UInt`, `DInt`, `DWord`, `UDInt`, `Time` (milisegundos) y `Real` se importan. `Word`, `UInt`, `DWord` y `UDInt` se leen con signo. El resto (`LReal`, `String`, `Date_And_Time`…) se omite con aviso, pero su espacio se respeta para que los campos siguientes tengan su dirección correcta.
- **Sustituir** actualiza una variable o un tipo que ya existan con el mismo nombre (por ejemplo tras cambiar el DB en TIA). Sin marcarlo, la importación se niega a sobrescribir.
- No se importan instancias de FB ni bloques de código.

En **Conexiones**, **Probar conexión** abre una conexión de solo lectura con el borrador y **Leer variable** muestra valor, calidad y hora de una dirección. Ninguna de las dos envía órdenes. Direcciones y límites: [PROTOCOLS.md](PROTOCOLS.md).

La columna **Peticiones por ciclo** dice cuántas lecturas enviará cada conexión en cada ciclo, calculadas sin conectar. Al seleccionar una conexión se ve debajo qué lee cada petición y por qué no va junto con la anterior: otra zona de memoria, un hueco demasiado grande o el tamaño máximo. Compruébalo antes de desplegar: juntar los datos en el PLC o ampliar los huecos reduce las peticiones.

## Propiedades dinámicas

**Propiedades dinámicas** cambia visibilidad, habilitación y apariencia según variables, sin scripts. Cada condición tiene variable, operador, valor y comportamiento sin calidad válida. **+ Y además…** añade otra condición que también se tiene que cumplir (hasta 16).

La apariencia se aplica en este orden: propiedades del objeto, Normal, primer estado que se cumple, Sin comunicación y Deshabilitado. Un estado marcado **Parpadear** alterna su apariencia con la normal una vez por segundo. Los objetos invisibles no reciben clics; los deshabilitados pueden mostrar un motivo.

En textos, entradas e indicadores, **Unidad y decimales desde variables** toma la unidad de una variable de texto y los decimales de una entera; sin un valor válido se usan los del elemento.

La pestaña **Movimiento y nivel** añade:

- **Girar según una variable**: el ángulo sigue al valor entre un mínimo y un máximo (una válvula de mariposa, una aguja).
- **Girar continuamente**: una vuelta cada N segundos mientras se cumple una condición (un ventilador o un agitador en marcha).
- **Nivel de llenado** (imágenes, rectángulos y elipses): pinta el nivel sobre la propia figura; en una imagen SVG o PNG solo se colorea el dibujo, no el fondo transparente.
- **Desplazar según una variable**: en el mínimo está donde lo dibujas y en el máximo, desplazado los píxeles indicados (una compuerta, un carro).
- **Escalar según una variable**: de una escala a otra, en ancho, alto o ambos, con un punto fijo (centro o un borde).

Desplazar y escalar no se aplican a botones ni entradas, porque cambiaría dónde se hace clic.

**Herramientas → Prueba visual…** permite introducir valores y calidad a mano para revisar el resultado. No conecta PLC, no ejecuta scripts ni escribe históricos.

Ejemplo, dos botones superpuestos MARCHA/PARO sobre la misma variable bool: MARCHA escribe `true` y es visible cuando la variable es falsa; PARO escribe `false` y es visible cuando es verdadera.

**Lista de textos → Configurar textos…** relaciona valores exactos con rótulos. Con lectura válida sin coincidencia muestra el texto por defecto; con calidad mala, `—`.

## Botones

Cada botón tiene una acción: escribir un valor, alternar, pulsador momentáneo, pulsar/soltar, abrir pantalla, abrir emergente o faceplate emergente, cerrar emergente, ejecutar script, cambiar idioma o **Lista de acciones**.

**Lista de acciones** hace varias cosas con un clic. **Editar acciones…** permite añadir, quitar y reordenar. Abrir o cerrar pantallas solo puede ser la última acción y los pulsadores momentáneos no admiten lista. Orden de envío y fallos: [PROJECT_FORMAT.md](PROJECT_FORMAT.md#botones-y-acciones).

**Abrir faceplate emergente** abre un objeto de librería en su propia ventana, una por equipo. Dentro de una plantilla, el botón puede reenviar sus parámetros `$nombre`, así cada símbolo abre la ventana de su equipo.

## Layouts, ventanas y monitores

Un layout es una pantalla normal con contenedores:

1. Crea pantallas de cabecera, menú y contenido.
2. En la pantalla de composición, inserta **Contenedor de pantalla** y asigna a cada zona ID, tamaño y pantalla inicial.
3. En los botones de navegación, elige **Abrir pantalla** y **Abrir en**: un contenedor, Zona actual o Ventana completa.
4. Marca la composición como pantalla de inicio.

Hay un solo nivel: una pantalla alojada no puede tener contenedores. Todas las zonas y ventanas comparten adquisición, alarmas y registros.

**Proyecto → Ajustes del proyecto… → Operación** configura monitor, modo, escalado y ventanas que se abren al arrancar. En **Pantalla completa** la pantalla ocupa todo el monitor: la barra de estado se oculta y sus mensajes aparecen superpuestos abajo; solo se mantiene si el proyecto tiene usuarios, porque lleva el botón de sesión. Las emergentes también admiten monitor y «siempre encima». Runtime recuerda posiciones por proyecto y puesto.

**Abrir runtime** arranca en la pantalla seleccionada; `--runtime` usa la de inicio. **Reiniciar con cambios** aplica lo guardado, interrumpiendo la sesión.

## Alarmas

- **Alarmas → Categorías**: ID, nombre y color. Los visores filtran por categoría.
- **Alarmas → Alarmas**: ID, mensaje, variable, categoría, condición, umbral, histéresis, prioridad (1000 es la más alta), retardos de entrada y salida, ACK obligatorio y habilitación. Mensaje, variable y categoría son obligatorios: el formulario indica los que faltan y, si algo no es válido, marca el campo. **Nueva…**, junto a la categoría, crea una sin salir de la alarma.

Un proyecto nuevo empieza con la categoría «General». Las columnas de la lista se ajustan arrastrando sus bordes y conservan su ancho; el mensaje ocupa el espacio que sobra.

### Elegir variables

Toda la aplicación usa el mismo selector: alarmas, registros, curvas, propiedades de un elemento, acciones, condiciones y enlaces de un objeto. En un campo, lo abre el icono de lista (o Alt+Abajo) y solo ofrece lo que encaja, incluidas las estructuras completas y los parámetros `$` del objeto de librería que se edita. Busca por ruta, tipo, conexión o dirección, y filtra por conexión, tipo y registro. Al elegir varias, marcar una carpeta, una estructura o un array marca todo lo que se ve de él; Espacio marca las filas seleccionadas. El resumen dice cuántas hay elegidas y si el filtro oculta alguna. Donde se elige una sola, también se puede escribir la ruta, que se completa al teclear.

En un **Indicador**, **Aviso según** y **Alarma según** dan a cada límite un valor propio o el umbral de una alarma «Mayor o igual» de su variable; vinculado, la banda sigue al umbral. Si borras esa alarma o le cambias la variable o la condición, Studio no lo acepta: dice en qué pantalla está el indicador y ofrece ir a él.

El comportamiento en operación está en [OPERATIONS.md](OPERATIONS.md#alarmas). No reutilices el ID de una alarma para otro proceso: su histórico se mezclaría.

## Registros, tendencias y visores de alarmas

**Registros** crea ficheros con ID, nombre, intervalo en milisegundos y variables. En **Variables**, el desplegable **Registro** de cada hoja asigna un fichero o Ninguno; una variable solo puede estar en un fichero. Si en un registro eliges variables que están en otro, el selector lo avisa y al aceptar pasan a este. La retención se configura en días.

Los controles **Tendencia** y **Alarmas** se insertan desde las herramientas de dibujo. Cada uno recibe su configuración al insertarlo; **Configurar…** o doble clic la edita, y el selector permite reutilizar otra. En una tendencia, **+ Añadir** de **Curvas** permite elegir varias variables a la vez, cada una con un color distinto; **Editar…** cambia variable, eje, color y grosor. Hay de 1 a 64 ejes. La columna **Histórico** dice en qué registro está cada curva y cada cuánto se guarda, o «Solo tiempo real». En un visor de alarmas, título, modo inicial, categorías, prioridad mínima, columnas y si permite ACK.

Mostrar una variable en una tendencia no la registra: para ver su pasado tiene que estar en un registro.

## Librerías

El árbol reúne **Proyecto** (editable), **Estándar** (símbolos SVG y objetos animados incluidos en la aplicación, de solo lectura) y librerías externas vinculadas. Arrastra un objeto al lienzo o usa el selector; **Copiar al proyecto** crea una variante editable.

Los objetos propios viven en `faceplates/`. Sus parámetros (**Ajustes de pantalla / plantilla**) son primitivos, tipos de datos o arrays; sus elementos los referencian como `$nombre` o, por partes, `$motor.marcha` y `$motor.temps[0]`. Cada instancia los asigna a variables compatibles: un parámetro `Bomba` se enlaza de una vez con `Bomba1`, o con `Bombas[2]`, en lugar de campo a campo. Vale cualquier variable con los mismos campos y tipos, aunque tenga campos de más.

En un botón «Abrir objeto en ventana», **Alternativas según condiciones…** abre otro objeto cuando se cumple una condición (por ejemplo, el panel manual de una válvula en modo manual). Se usa la primera alternativa que se cumpla; si ninguna, el objeto del botón.

En cualquier campo de variable o de enlace se puede escribir una ruta con **índice variable**, como `Juegos[Seleccion].Temp`: muestra y escribe el elemento del array que indica la variable entera `Seleccion`, y cambia en cuanto cambia el índice, también dentro de una ventana emergente ya abierta. Sirve, por ejemplo, para una ventana de juegos de parámetros con un selector de juego.

Un objeto puede contener otros objetos de librería: arrástralos a su lienzo y enlaza sus parámetros con los del objeto que los contiene (`$motor`, `$motor.marcha`). No admiten ciclos, visores ni contenedores.

- **Proyecto → Importar librería externa… → Publicar biblioteca…** genera un paquete `.abscada-library.json` nuevo con plantillas, imágenes, traducciones y los tipos de datos de sus parámetros; añade solos los objetos anidados o abiertos en ventana que usan. Exige que las plantillas no dependan de variables, scripts ni pantallas del proyecto. No sobrescribe versiones publicadas. Los tipos vinculados aparecen como `alias__Tipo`, de solo lectura, y las variables del proyecto pueden usarlos.
- **Vincular…** fija una copia del paquete con alias y huella SHA-256; funciona sin el archivo original.
- **Actualizar desde…** comprueba la compatibilidad con todas las instancias antes de aplicar.
- **Desvincular** exige resolver antes las instancias que lo usan.

La huella verifica integridad, no autoría. Formato del paquete: [PROJECT_FORMAT.md](PROJECT_FORMAT.md#librerías).

## Idiomas

El idioma de Studio, el de edición y el de Runtime son independientes.

- **Ayuda → Idioma / Language** cambia Studio al volver a abrirlo.
- **Proyecto → Ajustes del proyecto…** declara los idiomas del proyecto, el de por defecto y de dónde sale el inicial (proyecto, puesto o usuario).
- El selector de idioma de la barra superior cambia el idioma en que se ven y editan los textos.

Cada traducción vive junto a su texto; si falta, se usa el idioma por defecto. **Proyecto → Textos del proyecto…** muestra todos los textos con una columna por idioma y un filtro **Sin traducir**, y exporta e importa CSV UTF-8 con BOM (compatible con Excel). Los textos de librerías vinculadas y estándar son de solo lectura. Identificadores, unidades y datos del PLC no se traducen.

## Guardar y versionar

**Ctrl+S** guarda todo el proyecto, incluidos scripts y traducciones. El asterisco del título indica cambios sin guardar.

El guardado valida todo el proyecto y lo escribe como una sola revisión: si algo falla a mitad (un archivo en uso, el disco lleno, un corte de luz, un cierre forzado), el proyecto vuelve a estar entero, con la versión anterior o con la nueva, nunca con una mezcla. Si otro proceso abre el proyecto mientras se guarda, espera a la revisión completa. Dos guardados simultáneos no se mezclan: el segundo espera y, si no puede, lo dice.

Antes de escribir se compara el contenido de los archivos con el que se abrió. Si otro programa los ha cambiado, añadido o borrado, Studio dice cuáles y no guarda. Revisa tus cambios y usa **Archivo → Recargar desde disco**; no hay fusión automática.

### Recuperar un guardado interrumpido

Normalmente no hay que hacer nada: al abrir el proyecto (en Studio, en Runtime o con `--validate`), o al volver a guardar, se termina solo. En una carpeta de solo lectura también se abre completo, sin escribir nada.

Solo si faltan copias, o si alguien ha modificado después uno de los archivos afectados, el proyecto **no se abre** y el mensaje indica la carpeta `.abscada-save-…`. Contiene `old/` (los archivos como estaban), `new/` (los que se estaban guardando) y la lista de cambios, `commit.json` o `rollback.json`: en cada documento, `before` o `after` en `null` significa que antes no existía o que se borraba. Para resolverlo:

1. Cierra abSCADA y haz una copia de toda la carpeta del proyecto.
2. Elige una versión y complétala a mano en la carpeta del proyecto. Para la nueva, copia el contenido de `new/` y borra los documentos con `after` en `null`. Para la anterior, copia el de `old/` y borra los que tengan `before` en `null`.
3. Saca la carpeta `.abscada-save-…` del proyecto y ábrelo.

Las carpetas `.abscada-save-*` y `.abscada-recovery-*` de versiones 0.5.0b5 y anteriores contienen los archivos previos en `backup/`. Si se reconoce un guardado de aquella versión que quedó a medias y nadie ha tocado el proyecto desde entonces, se termina al abrir; en otro caso no se tocan y puedes borrarlas cuando no las necesites.

### Versiones Git

**Archivo → Versiones del proyecto… → Activar Git** (requiere Git 2.25 o posterior en PATH) crea un commit por cada guardado con cambios, con el contenido exacto de ese guardado, incluidos los documentos que desaparecen. Se crean en segundo plano y en orden; el resultado de cada una queda en el registro de mensajes. Lo que tengas preparado (`git add`) de otros archivos se conserva como estaba. No configura remoto ni hace push.

Las versiones de abSCADA contienen los bytes exactos del guardado y no dependen de la configuración del repositorio, que puede venir de otra persona: **no ejecutan sus hooks ni los tuyos, no se firman y no aplican filtros ni cambios de fin de línea** (tampoco Git LFS). Sí respetan tu `.gitignore`.

Al activar Git, y en el siguiente guardado si el repositorio ya existía, abSCADA añade a `.gitattributes` líneas `-text` para los archivos del proyecto. Sin ellas, el Git de Windows (que trae `core.autocrlf=true`) cambiaría los finales de línea al clonar o recuperar una versión y mostraría todo el proyecto como modificado. Si ya tienes ese archivo, se conserva: las líneas se ponen al principio y tus reglas prevalecen. Una regla tuya como `* text=auto` vuelve a activar la conversión, también para el proyecto. Al recuperar versiones anteriores a este cambio, Git puede convertir aún los finales de línea; abSCADA las abre igual.

 Los commits que hagas tú con Git siguen usando tu configuración. Si necesitas comprobar o firmar lo que publicas, hazlo en ese paso: con un hook `pre-push`, en el servidor o con un commit o una etiqueta firmados por ti.

Si una versión falla (por ejemplo, hay una fusión a medias en el repositorio), Studio lo avisa, el proyecto queda guardado igualmente y la versión se reintenta, antes que las siguientes, en el próximo guardado y al cerrar. Al cerrar se espera a las pendientes; **No esperar** cierra la ventana y las termina en segundo plano. Las que sigan fallando al cerrar no se conservan: el siguiente guardado con Git disponible recoge el estado de ese momento.

Si otro programa de Git tiene bloqueado el repositorio (`.git/index.lock`), la versión se crea igualmente y el registro de mensajes avisa de que `git status` mostrará diferencias hasta la próxima. Si el bloqueo quedó de un programa que ya no está en marcha, borra ese archivo.

Se versionan los documentos del proyecto, las imágenes, las cuentas y los certificados de confianza. No se versionan `runtime/`, las contraseñas de conexión (`secrets.json`) ni las claves privadas. **Protege la carpeta y el repositorio** ([HARDENING.md](HARDENING.md)).

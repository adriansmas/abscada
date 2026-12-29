# Guía de operación

Cómo se comporta Runtime: mandos, alarmas, registro, tendencias y almacenamiento. Cómo se configura todo esto está en [STUDIO.md](STUDIO.md) y los scripts en [SCRIPTS.md](SCRIPTS.md).

## Ventanas y sesión

La ventana principal, sus contenedores y las emergentes comparten comunicaciones, idioma, sesión, alarmas y registros. Runtime solo añade controles comunes de sesión, idioma y diagnóstico; la navegación de proceso la hacen los botones de las pantallas.

La barra inferior de la ventana principal muestra siempre tres cosas, en rojo si piden atención:

- **Alarmas**: activas y sin reconocer.
- **Comunicaciones: N de M**: conexiones que están dando datos. Una conexión establecida que lleva más de 5 s sin un solo dato válido no cuenta, y además se avisa: «Conectada, pero sin ningún dato válido».
- **N señales sin dato válido**: variables cuyo valor no se puede usar ahora mismo.

Las dos últimas son botones: se pulsan con el ratón o con el tabulador y la barra espaciadora. **F9** abre lo mismo desde cualquier ventana, también a pantalla completa, y Escape lo cierra.

Lo que exige atención mientras dura (el archivo no puede escribir o pierde datos, un registro se salta periodos, el servidor OPC UA falla, una conexión no da ningún dato) aparece en rojo en la barra de todas las ventanas y sigue ahí hasta que se resuelve; los mensajes puntuales no lo tapan. A pantalla completa flota sobre la pantalla.

### Diagnóstico de comunicaciones

**Señales sin dato válido** lista cada variable con su equipo, dirección, causa, detalle, último dato bueno y antigüedad. Se busca por texto, se filtra por causa, se ordena por cualquier columna y se exporta a CSV lo que se ve. Se actualiza cada 2 s; con miles de señales, más despacio.

| Causa | Qué significa | Qué mirar |
| --- | --- | --- |
| Sin conexión con el equipo | La conexión entera está caída | Alimentación, red, IP y puerto |
| El equipo rechaza la dirección | Contesta, pero no tiene ese dato | La dirección y los permisos de acceso del equipo |
| Falló su última lectura | No contestó o estaba ocupado | El esclavo, el bus, la carga del equipo |
| Todavía sin leer | Acaba de conectar | Esperar a la primera lectura |
| Valor no válido | Contestó algo que no es un valor de su tipo (NaN, un BOOL que vale 2) | El programa del equipo o el tipo de la variable |
| El equipo lo da por incierto | Calidad incierta del propio equipo, o de un script | El sensor o el módulo |
| Dato antiguo | El último valor era bueno, pero no se ha vuelto a leer | Un equipo colgado que mantiene la conexión |

**Conexiones** dice de cada una si va bien o qué conviene revisar, y debajo los datos: desde cuándo está sin datos, la lectura más antigua, cada cuánto lee de verdad frente a lo configurado, lo que tarda, las peticiones que hace, lo que tardan en salir las órdenes y las reconexiones. Los valores habituales y máximos son de los últimos 240 ciclos u órdenes. Un resumen aparece también en Studio, pestaña Conexiones, mientras Runtime está abierto, y cada cinco minutos en el registro del programa.

Debajo de las conexiones se ve también el **servidor OPC UA de abSCADA**, si el proyecto lo tiene activado: si funciona o por qué se ha parado, y cuántas veces ha vuelto a arrancar. Si falla en marcha o no puede arrancar al abrir Runtime (por ejemplo, con el puerto ocupado), el resto de Runtime funciona y el servidor se reintenta solo a los 2, 4, 8… segundos y después cada minuto. La auditoría guarda cada fallo (`opcua_server_failed`) y cada arranque (`opcua_server_start`).

**Un dato antiguo no se trata como bueno.** Pasados 5 s sin lecturas nuevas, la variable pasa a calidad incierta para toda la aplicación y conserva su último valor. El plazo es mayor si tres periodos de la conexión, o tres de sus ciclos reales, duran más: un equipo lento no es un equipo mudo. Los controles la muestran con su marca «!» y «calidad Incierta» en la ayuda; las órdenes que parten del valor presente y los pulsadores se rechazan diciendo el motivo, y un pulsador que estaba apretado se suelta; la tendencia corta la curva y el registro lo guarda como `uncertain`. La alarma **Sin datos válidos** salta, contando su retardo desde ese momento, y las de valor se quedan como estaban y anulan los retardos en curso. En los scripts `ctx.read()` falla, y los clientes OPC UA reciben el último valor con `UncertainLastUsableValue`. La siguiente lectura buena lo devuelve todo a la normalidad, aunque el valor sea el mismo.

**Órdenes a un equipo mudo.** Mientras el equipo no contesta a nada, las órdenes se rechazan. Las que ya esperaban tampoco se envían cuando despierta: nadie espera que un motor arranque por una pulsación de hace diez minutos. Solo se envía entonces la que suelta un pulsador. Si lo antiguo es una variable suelta y el equipo sigue contestando, sus órdenes sí se admiten, salvo las que se calculan a partir del valor presente.

### Refresco y sesión

Las pantallas se redibujan solo donde cambia algo: un valor que no cambia no consume procesador. El periodo de refresco (100 ms por defecto) se ajusta en **Ajustes del proyecto → Operación → Refresco de pantalla**; en puestos lentos, 250 ms.

Con usuarios y roles activados, hay que iniciar sesión para dar órdenes, cambiar consignas, ejecutar scripts de botón y reconocer alarmas, y cada acción queda a nombre del usuario. La sesión se cierra por inactividad y también si alguien borra o desactiva la cuenta o le cambia la contraseña; un cambio de rol se aplica al momento. Sin seguridad, el nombre de operador es texto libre y no acredita identidad.

## Órdenes

Una escritura comprueba tipo y permiso, y entra en la cola de su conexión. Se rechaza en el acto, con el motivo, si la conexión no está establecida, si el equipo todavía no ha respondido con esa variable desde que se conectó, si la rechaza (dirección con error), si su última lectura falló (esclavo mudo, equipo ocupado) o si la cola está llena. La regla es la misma para pantallas, scripts, clientes OPC UA y el forzado de Studio. Las órdenes se atienden entre una petición de lectura y la siguiente, y lo escrito se vuelve a leer enseguida, sin esperar al ciclo completo. Que se envíe no confirma el estado físico: el valor se actualiza con esa lectura. Cada orden pertenece a la sesión de comunicación en la que se dio, y se comprueba otra vez justo antes de enviarla: si la conexión cae entre medias se descarta, y **nunca se envía al reconectar una orden dada antes**. Lo descartado queda en la auditoría como `write_rejected`.

**Corregir un valor que no es válido.** Si el equipo responde pero el valor no sirve (NaN, un REAL sin inicializar, un BOOL que vale 2) o llega con calidad incierta, la orden sí se admite: escribir es lo que lo arregla. Un campo de entrada se abre con el motivo en rojo al lado, vacío si no hay valor válido; el forzado de Studio muestra el motivo en «Estado» y deja escribir; un botón de valor fijo, un script y un cliente OPC UA también pueden hacerlo. Lo que parte del valor actual sigue exigiendo calidad buena: el botón que alterna, los pulsadores momentáneos y press/release, y `ctx.read()` en un script.

**Errores de una variable.** Un valor imposible (NaN, un REAL sin inicializar, un BOOL que vale 2) o una dirección que el equipo rechaza (excepción Modbus, símbolo ADS inexistente, nodo OPC UA con calidad mala, DB S7 que no existe) marca **solo esa variable** con calidad mala y el motivo; el resto de la conexión sigue leyéndose. Una dirección S7 o Modbus rechazada se vuelve a probar a los 5, 10, 20, 40 y luego cada 60 s. Los valores OPC UA `Uncertain` se muestran con su valor y calidad incierta. Una conexión que cae se reintenta a los 2, 4, 8, 16 y luego cada 30 s, y un esclavo Modbus RTU que no responde se deja de preguntar durante 1, 2… 30 s para no retrasar al resto del bus.

Los pulsadores momentáneos y press/release envían la liberación al soltar, perder el foco, navegar, cerrar o deshabilitarse el control, y la mala calidad cancela el gesto. La liberación no necesita permiso, hueco en la cola ni lectura válida, para que quien pudo pulsar siempre pueda soltar, pero sí la conexión: si está caída no se envía ni se guarda para después, y se avisa de que la orden puede seguir activa en el equipo. Al cerrar se esperan hasta 2 s las liberaciones pendientes. Una caída de red o de alimentación puede impedir la liberación: **el PLC debe implementar el tiempo máximo y los permisos de esas órdenes**.

## Alarmas

Cada activación crea una **ocurrencia** y cada transición un **evento**. Si una alarma vuelve a entrar tras retornar, crea otra ocurrencia aunque la anterior siga pendiente de ACK.

| Estado | Condición | Reconocimiento |
| --- | --- | --- |
| Activa · pendiente ACK | Activa | Pendiente |
| Activa · reconocida | Activa | Reconocida |
| Activa | Activa | Sin ACK |
| Retornada · pendiente ACK | Inactiva | Pendiente |
| Cerrada | Inactiva | Reconocida o sin ACK |

**Condiciones.** Digitales: true/false. Numéricas: high (≥), low (≤), igual y distinto. High retorna por debajo de umbral − histéresis y low por encima de umbral + histéresis; igual y distinto no usan histéresis, así que para flotantes conviene high/low. **Sin datos válidos** (`bad_quality`), para cualquier variable simple, incluida string: salta mientras la calidad no es `good` (equipo sin comunicación, o un script que la marca con `ctx.set_quality`) y retorna con el primer dato bueno. No usa umbral ni histéresis; el retardo de entrada evita avisar por cortes breves.

**Retardos.** La condición debe mantenerse el tiempo configurado; si se cumple justo ese tiempo, la alarma salta. Se miden con la hora de cada lectura, en el orden en que llegaron, así que el resultado no depende de la carga del equipo ni del disco, y la entrada o el retorno retardados llevan la hora en que venció el retardo. En las demás condiciones, una lectura bad o uncertain cancela los retardos pendientes y **conserva** el estado de las alarmas activas: perder la comunicación no es un retorno del proceso. Para avisar de esa pérdida, añade una alarma *Sin datos válidos* sobre la misma variable.

**ACK.** Guarda fecha, operador y comentario. No escribe al PLC ni cambia la condición. Se puede reconocer una, varias o todas las visibles, y repetir un ACK no añade eventos.

**Reinicio.** Los estados activos y los ACK se recuperan de SQLite; los retardos pendientes no. Eliminar o deshabilitar una alarma no borra sus ocurrencias: las activas se pueden seguir reconociendo y no se inventa su retorno: se anota el evento `disabled` con la hora del arranque.

**Visor.** Cuatro vistas: Pendientes, Activas, Histórico y Eventos.

- **Periodo.** El histórico filtra por la fecha de entrada y los eventos por la del evento. «Última hora», «Últimas 24 horas» y similares terminan siempre ahora y avanzan solas. Al elegir **Entre fechas…**, o tocar una fecha, el periodo se queda fijo hasta que se elija otro.
- **Eventos** muestra la hora del evento, qué pasó (entrada, salida, reconocimiento), quién y con qué comentario, y la hora de entrada de su alarma. Va de lo más reciente a lo más antiguo; pulsa una cabecera para ordenar por otra columna.
- **Reconocer.** Los botones dicen a cuántas alarmas afectan y se desactivan si no hay ninguna. «Reconocer todas» son las pendientes que se ven, con los filtros puestos. Tras un ACK correcto el comentario se vacía; si falla, se conserva.
- **Marcas.** Lo que falta por reconocer va en negrita y con «●»; lo reconocido, con «✓» y en letra normal.
- **Límite.** Cada consulta devuelve como máximo 2000 filas, y si hay más lo avisa: acota las fechas o los filtros.
- **CSV.** Exporta las filas que se ven, en su orden. Las horas se muestran en hora local y se exportan en ISO 8601 UTC. La columna Calidad es la calidad actual de la variable, no la de la ocurrencia.

![Visor de alarmas](img/alarms.png)

## Registro

El ciclo de la conexión decide cada cuánto se lee el PLC. El intervalo del registro decide cada cuánto se guarda la última lectura disponible. Registrar cada 100 ms una variable que se lee cada 1000 ms repite el mismo valor con su hora de adquisición original; no genera lecturas nuevas.

Cada fichero de registro tiene su propio ciclo y guarda en cada uno todas sus variables con valor, calidad, hora de registro y hora de recepción (la del Runtime, no la del PLC). No interpola ni depende de que haya una tendencia abierta, y no garantiza capturar cambios más breves que su intervalo.

Los periodos siguen una rejilla fija desde el arranque, sin deriva. Si un periodo no se puede guardar (el anterior aún no ha terminado o el fichero no se puede escribir) se pierde ese periodo, no se rellena: se cuenta, se avisa mientras ocurre y al terminar queda en la auditoría como `recording_gap`, con el número de periodos, el intervalo y el error. Además cada fichero anota los tramos que ha registrado sin faltar ninguno, en la misma transacción que las muestras: también tras un corte de luz se sabe hasta cuándo registró, y las tendencias enseñan el hueco. El registro toma las muestras cuando le toca, así que no le afecta cuántas variables cambien ni a qué ritmo.

Como orientación, en un i7-4700MQ con SSD y 10.000 variables cambiando a 250 ms se guardaron sin perder periodos las 10.000 cada 500 ms (20.000 filas por segundo), y cada 250 ms ya se perdían. El límite de cada instalación se ve en los periodos perdidos.

## Cuánto aguanta

Medido el 29 de diciembre de 2026 en un i7-4700MQ (portátil de 2013) con SSD y Linux: una conexión S7 y otra Modbus TCP con la mitad de las variables cada una, todas cambiando diez veces por segundo, una pantalla con 100 textos y 30 s por medida.

| Variables | Lectura cada | Registradas cada segundo | CPU (100 % = un núcleo) | Periodo real, percentil 95 | Lecturas fuera de plazo | Periodos de registro perdidos |
|---|---|---|---|---|---|---|
| 1.000 | 1 s | 1.000 | 10 % | 1003 ms | 0 | 0 |
| 1.000 | 100 ms | 1.000 | 49 % | 108 ms | 0 | 0 |
| **10.000** | **1 s** | **1.000** | **20 %** | **1004 ms** | **0** | **0** |
| 10.000 | 250 ms | 1.000 | 73 % | 255 ms | 0 | 0 |
| 10.000 | 250 ms | 10.000 | 76 % | 260 ms | 0 | 0 |
| 10.000 | 100 ms | 1.000 | 105 % | 260 ms | 238 | 0 |

- El objetivo de diseño es la fila en negrita. **10.000 variables cada 100 ms no caben**: se leen cada 100-260 ms, y lo avisa la ventana de comunicaciones (F9).
- En ninguna medida apareció un valor de otra variable.
- En 10 minutos de la fila en negrita la memoria se mantuvo en 127-128 MB.
- Guardar 1.000 variables cuesta unos 60 ms, igual con un archivo de 1 millón de filas que con uno de 25 millones (7 horas).
- **Calcula el disco**: cada millón de filas ocupa unos 100 MB. 1.000 variables cada segundo son 86 millones de filas y unos 9 GB al día. Registra cada una con el intervalo que necesite y ajusta la retención.
- Con 10.000 variables a 250 ms la ventana puede tardar unos 100 ms en atender un clic; a 1 s, unos 20 ms.
- Son simuladores en el mismo equipo: no cuentan la red de planta ni lo que tarda un PLC real, que suele ser lo que limita. Repítelo en tu equipo con `python tools/load_test.py`.

## Tendencias

- **Tiempo real** recibe todos los cambios de valor y calidad, también los que ocurren entre dos refrescos de pantalla (hasta 50000 por variable), y se redibuja como mucho dos veces por segundo. Cada valor se mantiene hasta el siguiente, así que la curva es escalonada. Empieza al abrir la pantalla y se pierde al cambiar de pantalla.
- **Histórico** consulta los SQLite de los días elegidos y une las muestras con rectas; las variables bool son escalonadas.

**Seguir** desplaza la ventana de tiempo; desactivado, aparecen el inicio y el fin para elegirlos. Arrastra sobre la gráfica para ampliar una zona, y **Quitar zoom** o el botón derecho para volver. Al pasar el puntero se leen el valor y la calidad de cada curva. **Curvas** muestra u oculta la lista de curvas, que se pliega sola en un visor pequeño, y **Ejes** elige los ejes.

**Qué se dibuja.** Solo los datos válidos forman la curva y ajustan la escala. Donde no los hay, la curva se corta y una banda tramada del color de la curva lo marca al pie. Si el ordenador no pudo atender todos los cambios, el hueco se ve como una franja tramada de arriba abajo («Faltan cambios») y el pie dice cuántos se perdieron. Si un equipo se queda mudo sin cerrar la conexión, la curva termina cuando el dato pasa a ser antiguo (5 s después de la última lectura, normalmente) y sigue la banda hasta que vuelva a contestar.

**Sin registro.** En histórico, la misma franja de arriba abajo marca el tiempo que no se registró: Runtime parado o cortado, periodos sin guardar, la variable fuera del registro o un cambio de hora del ordenador. Nunca se unen los dos lados. Ahí, y antes de la primera o después de la última muestra, el puntero dice «sin registro».

Los archivos de versiones anteriores no llevan esa anotación. En ellos se toma como hueco toda separación de más de 2,5 veces la habitual de las muestras de alrededor, así que un solo periodo perdido no se distingue de uno que se guardó tarde, y una muestra aislada se dibuja como un punto. Los datos no se modifican.

Las consultas grandes se reducen a unos 5000 puntos por curva conservando de cada intervalo los extremos de los datos válidos, el primer y el último dato y los huecos de calidad. El CSV contiene las curvas visibles en el periodo mostrado, hasta 100000 registros: en histórico, los datos originales, y la columna `not_recorded_before` marca los que van después de un tiempo sin registro; en tiempo real, los cambios recibidos, con `changes_lost_before` en los que van después de una pérdida y calidad `stale` donde el dato pasó a ser antiguo.

![Tendencias](img/trends.png)

## Almacenamiento

```text
runtime/
  scada.sqlite3                # alarmas, eventos y auditoría
  records/<registro>/
    2026-10-01.sqlite3         # un archivo por registro y día UTC
```

- Solo se crean archivos para días con muestras; cada ciclo entra completo en el del día UTC en que se guarda. Las consultas recorren los días necesarios e incluyen los registros retirados: quitar una variable de un registro no borra su pasado.
- SQLite en modo WAL con `synchronous NORMAL`: protege el archivo frente a la corrupción; un corte de alimentación puede perder los últimos lotes (se confirman cada 200 ms). El ACK se confirma antes de responder al operador.
- Un único escritor por proyecto: un bloqueo de archivo impide arrancar dos Runtime sobre la misma carpeta. Si al cerrar una comunicación o el archivo tardan más de 5 s, el bloqueo se mantiene hasta que terminan y se suelta solo.
- Alarmas, auditoría y registro van por caminos separados: ninguno puede retrasar ni desplazar a otro. Las alarmas se evalúan en memoria al llegar cada lectura; el disco solo recibe sus entradas y retornos.
- Si el archivo no puede escribir (disco lleno, base bloqueada), se avisa, lo pendiente se conserva y se reintenta cada segundo; al recuperarse se guarda con sus horas originales, sin reiniciar Runtime. Caben 50.000 ocurrencias de alarma y 20.000 líneas de auditoría. Si aun así se agota, **las órdenes siguen adelante** (impedir una parada sería peor que no anotarla), lo perdido se cuenta por separado y queda en la auditoría como `archive_overflow` con su intervalo. De las alarmas solo se pierden las que entraron y salieron sin sitio; las que siguen activas se guardan después con su hora real. Lo pendiente se pierde si se cierra Runtime antes de recuperar el disco.
- Un ACK que falla devuelve el error al operador y no se aplica.
- La retención se aplica al arrancar y cada hora: borra los días caducados, también de los registros retirados, y las ocurrencias cerradas antiguas, nunca las activas o pendientes de ACK. Borrar datos no reduce el tamaño del archivo; no ejecutes VACUUM durante la adquisición.
- La auditoría se conserva los mismos días que las alarmas, con un máximo de un millón de líneas de cada acción: algo que se repite sin fin (un script que ordena en bucle, intentos de acceso fallidos) solo desplaza sus propias líneas antiguas. Las órdenes de los scripts se cuentan aparte y nunca desplazan las de las personas. El resultado de cada orden (enviada o fallida) indica también quién la dio, su origen y su valor. Si se llega al máximo queda anotado como `audit_trimmed`. Los textos muy largos se recortan y dicen cuántos caracteres faltan.
- Si el archivo no puede guardar un valor concreto, guarda el resto del ciclo, marca el hueco de esa variable con calidad mala, la nombra en el aviso y lo anota como `recording_rejected`.
- Usa almacenamiento local. Para copiar en caliente, usa **Herramientas → Copia de seguridad de los registros**: copiar solo el `.sqlite3` puede perder lo que aún está en el WAL.

### Base de datos dañada

Runtime arranca y sigue registrando aunque encuentre dañado `scada.sqlite3` o el fichero de un día. No borra nada: aparta el archivo, con sus `-wal` y `-shm`, como `<nombre>.damaged-<fecha UTC>` en la misma carpeta, empieza uno nuevo, lo avisa en pantalla durante 24 horas y lo anota como `archive_damaged`. Si el daño aparece en marcha, las alarmas abiertas pasan al nuevo con su número, sus horas y su ACK. Si se descubre al arrancar, las que siguen cumpliéndose vuelven a entrar con la hora del arranque.

Un archivo bloqueado, sin permiso, de solo lectura o con el disco lleno **no** está dañado y no se aparta: se reintenta, o Runtime no arranca y dice por qué.

El historial anterior deja de verse en los visores, pero suele poder recuperarse en gran parte. Con la herramienta `sqlite3` de sqlite.org, sobre una **copia** de los tres archivos en otra carpeta y sin cambiar sus nombres entre sí:

```text
sqlite3 scada.sqlite3.damaged-20261229T031500Z "PRAGMA integrity_check"
sqlite3 scada.sqlite3.damaged-20261229T031500Z ".recover" | sqlite3 recuperado.sqlite3
```

- Un fichero diario recuperado se puede devolver a su carpeta con su nombre original (`2026-12-29.sqlite3`) si ese día no tiene ya uno nuevo; hazlo con Runtime parado.
- `scada.sqlite3` recuperado se consulta aparte: no lo mezcles con el nuevo, porque sus números de alarma se repetirían.
- Los archivos apartados no caducan. Bórralos tú cuando ya no los necesites, y revisa el disco: un daño rara vez viene solo.

### Hora del equipo

Los retardos y la duración de las alarmas no dependen de la hora del equipo. Un cambio de 10 s o más en marcha, o una hora anterior a la última guardada al arrancar, queda en la auditoría como `clock_jump` (también aparece al volver de una suspensión). Si la hora se atrasa durante una alarma, su retorno se calcula con lo que duró: nunca es anterior a la entrada.

Si la hora avanza de golpe más de 30 días, o más de la mitad de la retención más corta si es menos (mínimo un día), Runtime no borra datos caducados durante 3 días y avisa: compruébala. Si era correcta, por ejemplo tras una parada larga, no hay que hacer nada.

## Auditoría

Se registran el arranque y la parada de Runtime, inicios y cierres de sesión, intentos fallidos, cada orden con su usuario y su origen (HMI, OPC UA o script), las denegadas (`write_denied`), y si se enviaron, fallaron o se descartaron. Cada línea lleva la hora de la acción, aunque se guarde después. La auditoría todavía no es inmutable ni está firmada.

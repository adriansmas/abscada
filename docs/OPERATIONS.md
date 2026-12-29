# Guía de operación

Cómo se comporta Runtime: mandos, alarmas, registro, tendencias y almacenamiento. Cómo se configura todo esto está en [STUDIO.md](STUDIO.md) y los scripts en [SCRIPTS.md](SCRIPTS.md).

## Ventanas y sesión

La ventana principal, sus contenedores y las emergentes comparten comunicaciones, idioma, sesión, alarmas y registros. Runtime solo añade controles comunes de sesión, idioma y diagnóstico; la navegación de proceso la hacen los botones de las pantallas.

La barra inferior de la ventana principal muestra siempre las alarmas activas y sin reconocer (en rojo si hay alguna sin reconocer) y cuántas conexiones están comunicando; su ayuda emergente da el estado de cada conexión con su ciclo real frente al configurado, las peticiones por ciclo, las variables con error y las reconexiones. Lo mismo aparece en Studio, pestaña Conexiones, mientras Runtime está abierto, y cada cinco minutos en el registro del programa.

Lo que exige atención mientras dura (el archivo no puede escribir o pierde datos, un registro se salta periodos, el servidor OPC UA falla) aparece en rojo en la barra de todas las ventanas y sigue ahí hasta que se resuelve; los mensajes puntuales no lo tapan. A pantalla completa flota sobre la pantalla.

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
| Activa | Activa | Reconocida o sin ACK |
| Retornada · pendiente ACK | Inactiva | Pendiente |
| Cerrada | Inactiva | Reconocida o sin ACK |

**Condiciones.** Digitales: true/false. Numéricas: high (≥), low (≤), igual y distinto. High retorna por debajo de umbral − histéresis y low por encima de umbral + histéresis; igual y distinto no usan histéresis, así que para flotantes conviene high/low. **Sin datos válidos** (`bad_quality`), para cualquier variable simple, incluida string: salta mientras la calidad no es `good` (equipo sin comunicación, o un script que la marca con `ctx.set_quality`) y retorna con el primer dato bueno. No usa umbral ni histéresis; el retardo de entrada evita avisar por cortes breves.

**Retardos.** La condición debe mantenerse el tiempo configurado; si se cumple justo ese tiempo, la alarma salta. Se miden con la hora de cada lectura, en el orden en que llegaron, así que el resultado no depende de la carga del equipo ni del disco, y la entrada o el retorno retardados llevan la hora en que venció el retardo. En las demás condiciones, una lectura bad o uncertain cancela los retardos pendientes y **conserva** el estado de las alarmas activas: perder la comunicación no es un retorno del proceso. Para avisar de esa pérdida, añade una alarma *Sin datos válidos* sobre la misma variable.

**ACK.** Guarda fecha, operador y comentario. No escribe al PLC ni cambia la condición. Se puede reconocer una, varias o todas las visibles, y repetir un ACK no añade eventos.

**Reinicio.** Los estados activos y los ACK se recuperan de SQLite; los retardos pendientes no. Eliminar o deshabilitar una alarma no borra sus ocurrencias: las activas se pueden seguir reconociendo y no se inventa su retorno: se anota el evento `disabled` con la hora del arranque.

**Visor.** Pestañas Pendientes, Activas, Histórico y Eventos. El histórico filtra por fecha de entrada y los eventos por fecha del evento. Las horas se muestran en hora local y se exportan en ISO 8601 UTC. Cada consulta devuelve como máximo 2000 filas. La columna Calidad es la calidad actual de la variable, no la de la ocurrencia.

![Visor de alarmas](img/alarms.png)

## Registro

El ciclo de la conexión decide cada cuánto se lee el PLC. El intervalo del registro decide cada cuánto se guarda la última lectura disponible. Registrar cada 100 ms una variable que se lee cada 1000 ms repite el mismo valor con su hora de adquisición original; no genera lecturas nuevas.

Cada fichero de registro tiene su propio ciclo y guarda en cada uno todas sus variables con valor, calidad, hora de registro y hora de recepción (la del Runtime, no la del PLC). No interpola ni depende de que haya una tendencia abierta, y no garantiza capturar cambios más breves que su intervalo.

Los periodos siguen una rejilla fija desde el arranque, sin deriva. Si un periodo no se puede guardar (el anterior aún no ha terminado o el fichero no se puede escribir) se pierde ese periodo, no se rellena: se cuenta, se avisa mientras ocurre y al terminar queda en la auditoría como `recording_gap`, con el número de periodos, el intervalo y el error. El registro toma las muestras cuando le toca, así que no le afecta cuántas variables cambien ni a qué ritmo.

Como orientación, en un i7-4700MQ con SSD y 10.000 variables cambiando a 250 ms se guardaron sin perder periodos las 10.000 cada 500 ms (20.000 filas por segundo), y cada 250 ms ya se perdían. El límite de cada instalación se ve en los periodos perdidos.

## Tendencias

- **Tiempo real** guarda en memoria un punto por cada cambio de valor o calidad (hasta 50000 por variable) y se redibuja como mucho dos veces por segundo. Ese búfer se pierde al cambiar de pantalla.
- **Histórico** consulta los SQLite de los días elegidos.

**Seguir** desplaza la ventana de tiempo; desactivado, permite elegir inicio y fin. El cursor muestra la muestra más cercana de cada curva con su calidad. La calidad mala corta la curva y las variables bool se dibujan escalonadas.

Las consultas grandes se reducen a unos 5000 puntos por curva conservando de cada intervalo los extremos de los datos válidos, el primer y el último dato y los huecos de calidad. El CSV del histórico exporta los datos originales, hasta 100000 registros; en tiempo real exporta el búfer.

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
- Un ACK que falla devuelve el error al operador y no se aplica. Un archivo dañado detiene la escritura de alarmas y auditoría, aunque las alarmas se siguen evaluando y contando en la barra: corrige la causa y reinicia Runtime.
- La retención se aplica al arrancar y cada hora: borra los días caducados, también de los registros retirados, y las ocurrencias cerradas antiguas, nunca las activas o pendientes de ACK. Borrar datos no reduce el tamaño del archivo; no ejecutes VACUUM durante la adquisición.
- Usa almacenamiento local. Para copiar en caliente, usa **Herramientas → Copia de seguridad de los registros**: copiar solo el `.sqlite3` puede perder lo que aún está en el WAL.

## Auditoría

Se registran el arranque y la parada de Runtime, inicios y cierres de sesión, intentos fallidos, cada orden con su usuario y su origen (HMI, OPC UA o script), las denegadas (`write_denied`), y si se enviaron, fallaron o se descartaron. Cada línea lleva la hora de la acción, aunque se guarde después. La auditoría todavía no es inmutable ni está firmada.

# Protocolos

Una **variable** es un dato del proyecto (nombre, tipo, valor inicial, acceso). Una **conexión** identifica un equipo y sus opciones de sesión. Un **enlace** une una variable a un dato de esa conexión. Las pantallas solo usan nombres de variable: cambiar de PLC o de protocolo no obliga a tocarlas.

| Protocolo | Conexión | Enlace |
| --- | --- | --- |
| Siemens S7 | Host, puerto, rack, slot, ciclo | DB, byte, bit para BOOL, codificación |
| Modbus TCP | Host, puerto, Unit ID, timeout, ciclo | Área, offset base 0, codificación, orden de bytes y registros |
| Modbus RTU | Puerto serie (o TCP a un conversor), baudios, paridad, timeout, ciclo | Esclavo, y lo mismo que Modbus TCP |
| Serie / TCP en bruto | Puerto serie o TCP, fin de trama, codificación, textos al conectar y desconectar | Función (última trama, contador, petición, envío) y comando |
| TwinCAT ADS | IP, puerto TCP 48898, AMS Net ID remoto y local, puerto ADS, timeout | Símbolo o grupo:offset, tipo PLC, longitud de STRING |
| OPC UA | Endpoint, política de seguridad, usuario, timeout | NodeId |

El tipo de la variable (`int`, `float`…) es distinto de la codificación en el equipo (INT16, REAL…), que decide el enlace. Los campos de una estructura pueden enlazarse a equipos o protocolos distintos. Formato JSON de cada enlace: [PROJECT_FORMAT.md](PROJECT_FORMAT.md#conexiones-y-enlaces).

## Adquisición

Cada conexión tiene su propio hilo, cliente y cola de escritura, de modo que un equipo lento o caído no afecta a los demás. `poll_ms` (50–60000) es un intervalo objetivo, no tiempo real: si una lectura tarda más, el siguiente ciclo empieza al terminar, sin solaparse.

Qué pasa cuando algo falla depende de quién falla:

| Fallo | Efecto |
| --- | --- |
| El enlace (sin respuesta, conexión cortada, respuesta incompleta) | **Toda la conexión** pasa a *bad*, conserva los últimos valores y reconecta a los 2, 4, 8, 16 y luego cada 30 s |
| El equipo rechaza una dirección (no existe, sin acceso, DB más corto) | Solo **esa variable** pasa a *bad* |
| El equipo no puede atender (ocupado, función no admitida, esclavo de un bus que no responde) | Las variables de esa petición pasan a *bad*; la conexión sigue abierta |

Las escrituras pendientes de una conexión caída se descartan y no se repiten al reconectar. Una orden cuyo valor no cabe en el tipo del equipo (40000 en un INT, un texto más largo que el STRING) falla con ese motivo y no se envía.

### Lecturas agrupadas

| Protocolo | Una petición lee | Huecos que se leen de más |
| --- | --- | --- |
| Siemens S7 | Un tramo de un DB, hasta el PDU negociado menos 18 bytes (222 o 462 bytes) | Hasta 32 bytes, configurable de 0 a 200 |
| Modbus TCP y RTU | Un tramo de un área de un esclavo, hasta 125 registros o 2000 bits | Ninguno por defecto, configurable hasta 100 registros o bits |
| TwinCAT ADS | Hasta 500 variables, estén donde estén (*sum read*) | No aplica |
| OPC UA | Hasta 500 nodos, o los que publique el servidor en `OperationLimits`; si rechaza ese tamaño sin haberlo anunciado, se reduce a la mitad hasta que lo acepte y se recuerda | No aplica |
| Serie / TCP en bruto | Cada variable «Petición y respuesta» es una petición; el resto no envía nada | No aplica |

Para reducir peticiones en S7 y Modbus, coloca juntos en la memoria del PLC los datos que se leen juntos. Studio muestra en **Conexiones** cuántas peticiones por ciclo salen y por qué se parten (otra zona, hueco o límite de tamaño), calculadas sin conectar; en código, `connectors.read_plan(conexión, variables)`.

**Direcciones rechazadas en S7 y Modbus.** Un bloque se lee entero o se rechaza entero. Ante un rechazo por dirección, abSCADA busca la causa por mitades, deja en *bad* solo las variables rechazadas y recuerda los tramos que funcionan:

- Buscar cuesta como máximo **16 peticiones más por ciclo** en toda la conexión. Una dirección errónea en un bloque de 125 registros se aísla en el mismo ciclo; con muchas, se tarda varios, y las variables que aún no se han podido releer quedan con calidad *uncertain* y su último valor.
- Después, cada dirección rechazada en medio de un bloque cuesta una petición más por ciclo. Lo mismo un hueco que el equipo no deja leer.
- Lo rechazado se vuelve a probar a los 5, 10, 20, 40 y luego cada 60 s: si amplías el DB, se recupera solo.
- Un fallo de enlace, un equipo ocupado o un esclavo que no responde nunca dividen un bloque.
- La excepción Modbus 4 (fallo del equipo) es ambigua: algunos equipos la devuelven ante un registro que no existe. Se busca igual, con el mismo límite de 16 peticiones. Si algún tramo se lee, la culpa es de la dirección. Mientras no se lea ninguno, el bloque está en *bad* entero, se le hace una sola petición por ciclo y la búsqueda sigue cada 5 s donde se quedó, así que acaba encontrando las variables válidas por muchas que falten (un bloque de 125, en minuto y medio como mucho). Si falla hasta la última por separado, es el equipo: la búsqueda no se repite hasta 5, 10… 60 s después. Si el equipo se recupera, se nota en el ciclo siguiente.

ADS y OPC UA no lo necesitan: su respuesta trae un resultado por variable. Un símbolo ADS que no existe se vuelve a buscar cada 10 s.

La capacidad en número de equipos y variables todavía no se ha medido con equipos reales.

## Siemens S7

Usa `python-snap7` (extra `s7`): comunicación S7 clásica, **sin cifrado ni autenticación**.

| Dirección | Tipo | Formato |
| --- | --- | --- |
| `%DB1.DBX0.0` | bool | Bit 0 del byte 0 |
| `%DB1.DBB1` | int | Byte sin signo |
| `%DB1.DBW2` | int | Entero de 16 bits con signo |
| `%DB1.DBD4` | int | Entero de 32 bits con signo (DINT) |
| `%DB1.DBD8` | float | REAL de 32 bits |

Todo en big endian. En DBD, el tipo de la variable decide entre DINT y REAL. El `%` es opcional y no distingue mayúsculas; también se aceptan las formas antiguas `DB1.X0.0`, `DB1.W2`, `DB1.D4` y `DB1.R8`. No hay strings, arrays, áreas M/I/Q, acceso simbólico ni DB optimizados.

Escribir un bit envía solo ese bit: los demás bits del byte no se tocan, aunque el PLC los cambie a la vez.

**Lecturas agrupadas.** Al conectar, las variables de cada DB se agrupan en bloques, leyendo también los huecos de hasta 32 bytes entre ellas (**Leer huecos de hasta**, en la conexión). Véase [Lecturas agrupadas](#lecturas-agrupadas).

**Timeout.** Se aplica a cada petición con la conexión ya abierta. Al conectar, `python-snap7` espera siempre 5 s como máximo.

**PLC real.** Edita IP, rack, slot y puerto en **Conexiones**. En S7-1200/1500 hay que habilitar PUT/GET y usar DB no optimizados; con DB optimizados, usa el servidor OPC UA de la CPU.

**Simulador.** `abscada --simulador s7 --port 1102` sirve `examples/demo`:

| Dirección | Significado |
| --- | --- |
| `%DB1.DBX0.0` / `%DB1.DBX16.0` | Marcha bomba 1 / 2 |
| `%DB1.DBD4` / `%DB1.DBD20` | Caudal bomba 1 / 2 (la consigna si está en marcha) |
| `%DB1.DBD8` / `%DB1.DBD24` | Consigna bomba 1 / 2 |
| `%DB1.DBD12` | Nivel del depósito, onda simulada |

No es una CPU Siemens: sirve para probar el adaptador de punta a punta.

## Modbus TCP

Usa `pyModbusTCP` (extra `modbus`). Coils y discrete inputs son bits; holding e input registers, registros de 16 bits. Codificaciones uint16, int16, uint32, int32, float32 y float64, con orden de bytes y de registros configurable. Los offsets son **base 0**: el holding register documentado como 40001 es el offset 0. Las áreas de entrada no admiten escritura. No hay cadenas, arrays ni bits dentro de registros.

Las lecturas se agrupan (funciones 1 a 4). Los coils se escriben con la función 5 y los registros con la 16. Las excepciones 2 (dirección) y 3 (valor) afectan solo a la variable; la 4 se trata como explica [Lecturas agrupadas](#lecturas-agrupadas); las demás, como 6 (ocupado) u 11 (el equipo detrás de la pasarela no responde), a las variables de esa petición.

**Equipos que cierran la conexión por inactividad.** Si el equipo cerró la conexión entre dos ciclos lentos, abSCADA la reabre y repite la lectura una vez, sin marcar datos malos ni contar una reconexión. Una **orden nunca se repite**: si la conexión se corta al enviarla, falla y no se sabe si el equipo la aplicó; compruébalo en la lectura. Para evitarlo, con un equipo que ya ha cerrado conexiones inactivas se abre una nueva antes de enviar. Modbus RTU por conversor TCP también reabre, antes de enviar la petición.

## Puerto serie

Modbus RTU y Serie/TCP en bruto usan `pyserial` (extra `serial`, incluido en el `.exe`). No necesita drivers propios, solo el del adaptador USB-RS232/485 si lo hay. El **medio** puede ser:

- **Puerto serie**: `COM3` en Windows o `/dev/ttyUSB0` en Linux, con baudios, bits de datos, paridad y bits de parada. También admite URL de pyserial (`loop://`, `rfc2217://host:puerto`).
- **TCP**: un conversor serie-Ethernet (Moxa, USR…) en modo *TCP server* transparente. IP y puerto TCP.

Un puerto serie solo lo puede abrir un programa: si está ocupado, la conexión queda en *bad* con el error del sistema.

### Modbus RTU

Maestro Modbus RTU con las mismas áreas, offsets base 0 y codificaciones que Modbus TCP. El **esclavo** (1-247) va en cada variable, porque un puerto atiende todo el bus RS-485.

- **Lecturas**: funciones 1-4, agrupando datos contiguos del mismo esclavo y área (hasta 125 registros o 2000 bits).
- **Escrituras**: función 5 para coils y 16 para registros. Con la opción «FC06» de la conexión, un dato de un solo registro se escribe con la 6.
- **Tramas**: respeta el silencio de 3,5 caracteres entre tramas y comprueba el CRC, el esclavo, la función y, en las escrituras, que la confirmación sea de esa dirección. *Pausa entre peticiones* añade más tiempo para equipos lentos.
- Sin broadcast (esclavo 0).

Un esclavo que no responde no se vuelve a preguntar en 1, 2, 4… hasta 30 s, para no retrasar al resto del bus. Aunque haya muchos apagados, no se llevan más de la mitad del tiempo de la línea: los que responden se siguen leyendo entre uno y otro. A cambio, con muchos apagados se tarda más en notar que uno ha vuelto (con 20 y un *timeout* de 1 s, un minuto o dos). Si un equipo va a estar apagado mucho tiempo, quita sus variables o ponlas en otra conexión.

### Respuestas atrasadas

Ni Modbus RTU ni un equipo de texto dicen en su respuesta a qué petición contestan. Tomar una respuesta atrasada por la siguiente cambiaría los valores de sitio con calidad buena. Por eso, en Modbus RTU y en «Petición y respuesta»:

- Tras un *timeout*, un CRC incorrecto o una respuesta que no corresponde, no se envía nada hasta que la línea calla durante otro *timeout*. Si la respuesta llega en ese plazo, se descarta y todo sigue: solo queda en *bad* esa variable, con lo que tardó. **Si ves «respondió en 330 ms, más que el timeout de 300 ms», sube el timeout.** Una orden que se confirma en ese plazo sí cuenta como hecha.
- Si no llega, ese equipo queda en duda. También lo están **todos al abrir la línea**: al arrancar, al reconectar y cuando el conversor cierra la conexión por inactividad. Un conversor puede guardar respuestas de la conexión anterior, de un Runtime que se cerró de golpe o de otro programa, y entregarlas al siguiente que se conecte.
- Un equipo en duda no da ningún valor por bueno hasta comprobar que no queda nada atrasado. Los demás esclavos no esperan.
- Una orden se envía una sola vez aunque haya duda, pero si su confirmación puede ser la de otra anterior se da por **no confirmada**: comprueba el valor leído.

**La comprobación en Modbus RTU** son cinco lecturas seguidas: la que se quería, tres cuyas respuestas no se parecen a ella ni entre sí, y otra vez la primera. Añade cuatro peticiones por esclavo cada vez que se abre la línea o se pierde una respuesta. Las tres del medio son trozos de la misma lectura o, si es corta, un dato con cada una de las otras funciones de lectura; da igual que el esclavo conteste que no las admite. Puede verlo en su contador de errores.

Si una clase de comprobación no sale bien, se prueba la otra. Si no sirve ninguna (el esclavo no contesta a esas lecturas o contesta otra cosa), y **siempre en «Petición y respuesta»**, donde el texto no permite distinguir nada, se comprueba escuchando: la primera respuesta se descarta y no se pregunta más hasta que el equipo calla durante 5 *timeouts*. Con el *timeout* de 1 s, los primeros valores tardan unos 5 s en aparecer.

Lo que no se puede detectar:

- En Modbus RTU, que queden pendientes cuatro respuestas o más con las mismas funciones y longitudes que la comprobación y en su mismo orden, que cambia al azar cada vez.
- Al escuchar, una respuesta que llega más de 5 *timeouts* después de la anterior. Pon un *timeout* mayor que lo que tarda normalmente el equipo.
- Otro maestro que pregunta **a la vez** por la misma línea o el mismo conversor. Si se oyen respuestas que nadie ha pedido, se vuelve a comprobar, pero no hay garantía: cada bus serie, un solo maestro. Incluye el botón de prueba de Studio con Runtime en marcha.

Modbus TCP, ADS y S7 no lo necesitan: cada respuesta lleva el número de su petición. Una pasarela Modbus TCP a RTU hace este trabajo ella misma; abSCADA no puede ver si se equivoca.

### Serie / TCP en bruto

Para equipos que hablan por texto o tramas propias: básculas, lectores de códigos, medidores, displays. El conector **no interpreta nada**: corta tramas, entrega el texto y envía lo que se le pide. Entender la trama es trabajo del proyecto, normalmente un script.

**Conexión**:

- **Fin de trama**:
  - *Terminador*: `\r\n`, `\r`, `\x03`…
  - *Inicio y fin*: por ejemplo `\x02`…`\x03`.
  - *Longitud fija*.
  - *Silencio en la línea*: la trama termina cuando no llegan bytes durante X ms.

  Los delimitadores no forman parte de la trama y las tramas vacías se descartan.
- **Codificación**: ASCII, Latin-1, UTF-8 o *Hexadecimal*. En hexadecimal cada trama se muestra como `01 03 02 00 0A`, y lo que se envía se escribe en ese mismo formato.
- **Añadir a cada envío**: sufijo para todo lo que se envía, típicamente `\r\n`.
- **Enviar al conectar / al desconectar**: por ejemplo, la orden de transmisión continua y la de pararla. El texto de conexión se repite al reconectar.
- **Error si no llegan tramas en**: con un valor distinto de 0, si el equipo deja de emitir, la conexión pasa a *bad* y reconecta, con lo que reenvía el texto de conexión.

Los textos admiten escapes `\r`, `\n`, `\t` y `\xNN`.

**Funciones de enlace**:

| Función | Tipo | Valor |
| --- | --- | --- |
| Última trama recibida | string | La última trama completa, llegue cuando llegue |
| Tramas recibidas | int | Contador desde la conexión; cambia aunque la trama se repita |
| Petición y respuesta | string | En cada ciclo envía el comando y guarda la primera trama que llega antes del *timeout*. Ver [Respuestas atrasadas](#respuestas-atrasadas) |
| Enviar texto | string, escritura | Escribir la variable envía el texto (más el sufijo); leerla devuelve lo último enviado |

«Petición y respuesta» espera **una trama por comando**. No la mezcles con transmisión continua ni con comandos que contestan varias tramas: no hay forma de saber cuál es la respuesta. Un comando sin respuesta se repite a los 1, 2, 4… 30 s y cada intento retrasa a los demás; si el equipo no lo contesta nunca, envíalo con *Enviar texto*. Después de *Enviar texto* o del texto de conexión, la siguiente petición espera hasta dos *timeouts* por si el equipo contesta, para no tomar ese acuse como valor; si no llega, podría estar atrasado y el equipo queda en duda, con unos 5 *timeouts* sin valores. Si sabes que el equipo no contesta a esos textos, elige *Respuesta a los textos enviados → El equipo nunca contesta* en la conexión y no se espera nada. **Elígelo solo si estás seguro**: si contesta, sus acuses se tomarían por valores. *Enviar texto* admite **un acuse de una trama**; un equipo que contesta con dos (por ejemplo, eco y después `OK`) no sirve para «Petición y respuesta» en la misma conexión: desactiva el eco en el equipo.

**Ejemplo: báscula KERN PNS** (1200 8N1, trama `+0075.55 G S`).

- **Conexión**: *Añadir a cada envío* `\r\n`, *Enviar al conectar* `O1` (transmisión continua) y *Enviar al desconectar* `O0`.
- **Variables**: `BasculaTrama` (Última trama recibida), `BasculaOrden` (Enviar texto, para `T` de tara) y dos internas, `Peso` y `Estable`.
- **Script**: sin límite de tiempo y en los eventos de inicio; rellena `Peso` y `Estable`:

```python
import re
while ctx.sleep(0.2):
    if ctx.quality('BasculaTrama') != 'good':
        continue
    m = re.match(r'\s*([+-])\s*([\d./]+)\s*(\w*)\s*([SUE])?', ctx.read('BasculaTrama'))
    if m and m.group(4) != 'E':
        valor = float(m.group(2).replace('/', ''))
        ctx.write('Peso', -valor if m.group(1) == '-' else valor)
        ctx.write('Estable', m.group(4) == 'S')
```

Para una báscula de consulta, enlaza `BasculaTrama` con *Petición y respuesta* y comando `O8`, y no envíes nada al conectar.

## TwinCAT ADS

`ads.py` implementa AMS/TCP directamente: no necesita `pyads`, `TcAdsDll.dll` ni TwinCAT en el puesto SCADA. El PLC debe tener una ruta estática hacia el AMS Net ID del SCADA (por defecto, su IP + `.1.1`) y estar en RUN. Paso a paso: [ejemplo Beckhoff](../examples/beckhoff/README.md#conectar-un-plc-real).

- **Por símbolo**: `MAIN.rVelocidad`, `GVL.aMotores[2].bMarcha`. No distingue mayúsculas. Los handles se guardan en caché, se piden de nuevo si el PLC cambia de programa y se devuelven al cerrar (durante 1 s como máximo).
- **Por dirección**: `grupo:offset`, por ejemplo `0x4020:0` (%MB0), `0xF020:4` (%IB4) o `0xF030:4` (%QB4).
- **Tipos**: BOOL, SINT, USINT, BYTE, INT, UINT, WORD, DINT, UDINT, DWORD, LINT, ULINT, REAL, LREAL y STRING(n) (80 por defecto), en little endian y cp1252. Un texto más largo que n o con caracteres fuera de cp1252 se rechaza, no se recorta. Las estructuras del PLC se enlazan campo a campo.
- **Puerto ADS**: 851 en TwinCAT 3 y 801 en TwinCAT 2.

**Lecturas.** Al conectar se comprueba si el PLC admite lecturas agrupadas (*sum read*, `0xF080`). Si las admite, el primer ciclo resuelve los símbolos (una petición por símbolo) y desde entonces cada ciclo hace una petición por cada 500 variables. Si no, cada variable es una petición. Los símbolos y las lecturas individuales van en tandas de 25 y las órdenes entran entre tanda y tanda.

Sin notificaciones ADS, WSTRING, arrays completos ni tipos de fecha. ADS no tiene autenticación ni cifrado. El simulador (`abscada --simulador ads`) tiene tabla de símbolos, handles, lectura agrupada, áreas %M/%I/%Q y estado del PLC, pero no es un runtime TwinCAT.

## OPC UA

**Cliente** (extra `opcua`, `asyncua`). Lee y escribe el atributo Value por NodeId: `ns=3;s="DB_Motor"."Velocidad"`, `ns=2;i=1001` o `nsu=<URI>;s=Nivel`. La forma `nsu=` resuelve el namespace al conectar y sigue funcionando aunque el servidor reordene su tabla. Las escrituras usan el tipo del nodo y no envían marca de tiempo, porque muchos servidores, entre ellos la S7-1500, la rechazan.

- **Seguridad**: Basic256Sha256 con firma y cifrado por defecto. Aes256-Sha256-RsaPss, Aes128-Sha256-RsaOaep y «solo firma» son opcionales; «Sin seguridad», solo para pruebas.
- **Certificados**: cada proyecto crea el suyo en `pki/own` con el URI `urn:abscada:<carpeta>:client`. El certificado del servidor solo se acepta si está en `pki/trusted`: el primer intento lo deja en `pki/rejected` y falla mostrando su huella. Se acepta en **Proyecto → Certificados OPC UA**. Renombrar la carpeta del proyecto cambia el URI y genera un certificado nuevo que el PLC tendrá que aceptar otra vez.
- **Caducidad**: los certificados del proyecto duran 5 años y **no se renuevan solos**, porque los demás equipos dejarían de confiar en el proyecto. Desde 90 días antes se avisa una vez al día en el registro de la aplicación y, para el del servidor, también en la auditoría (`opcua_certificate_expiring`). **Proyecto → Certificados OPC UA** muestra la fecha de cada uno y permite renovarlo. Procedimiento en [HARDENING.md](HARDENING.md#renovar-un-certificado-opc-ua).
- **Credenciales**: el usuario va en la conexión y la contraseña en `secrets.json` del proyecto, codificada pero **no cifrada** (botón **Contraseña…**).

Cada conexión lee por polling: aún no hay suscripciones ni explorador de nodos. La sesión se mantiene viva entre ciclos con una lectura pequeña, porque muchos servidores la cierran tras 30 s sin actividad. El **servidor OPC UA** propio de abSCADA se describe en [PROJECT_FORMAT.md](PROJECT_FORMAT.md#servidor-opc-ua).

## Validación

Las pruebas usan servidores TCP reales en localhost: `test_s7_integration.py` y `test_s7_reads.py` (S7), `test_modbus.py`, `test_ads.py`, `test_opcua.py` y `test_opcua_orders.py`; direcciones rechazadas en `test_block_reads.py` y equipos lentos, mudos o con respuestas corruptas en `test_connector_limits.py`; los conectores serie, `test_serial.py`, contra equipos simulados por TCP y el puerto `loop://` de pyserial. **No se ha probado ningún PLC físico** ni el rendimiento con miles de variables.

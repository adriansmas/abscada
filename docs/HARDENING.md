# Guía de bastionado de una instalación

Para el integrador o el responsable de la planta. Aplica la defensa en profundidad de la IEC 62443-3-3: aislar zonas, limitar conductos, usuarios con lo mínimo y registro de lo que pasa.

## 1. Red

- **Zona de control separada** de la red de oficina (VLAN o red física) con un cortafuegos entre ambas.
- Entre oficina y control, solo los conductos necesarios. Lo habitual es **OPC UA (TCP 4840) desde los equipos de oficina autorizados hacia el puesto abSCADA**, nunca al revés.
- **S7 clásico (TCP 102), Modbus TCP (502) y ADS (48898) no tienen autenticación ni cifrado.** Deben quedarse dentro de la zona de control, sin salida a la red de oficina ni a internet.
- **Modbus RTU y la conexión serie en bruto tampoco.** Si se usan a través de un conversor serie-Ethernet, el conversor queda en la zona de control como un PLC más, con su puerto TCP solo accesible desde el puesto abSCADA y su configuración web protegida con contraseña.
- Sin acceso remoto directo al puesto. Si hace falta, VPN con doble factor hasta una máquina de salto, no hasta el SCADA.

## 2. Puesto Windows

- Windows con soporte y actualizaciones aplicadas tras probarlas en el puesto de ingeniería.
- Cuenta de Windows de operación **sin permisos de administrador**, con inicio de sesión automático solo si el puesto está en una sala controlada.
- Antivirus o EDR activos, con la carpeta del archivo SQLite (`<proyecto>\runtime`) excluida del análisis en tiempo real si afecta al rendimiento.
- BitLocker activado: protege cuentas, secretos y claves privadas si roban el disco.
- Cortafuegos de Windows: entrada solo al puerto OPC UA configurado y solo desde las IP autorizadas.
- Desactivar USB de almacenamiento si la política de la planta lo permite.

## 3. abSCADA

1. **Usuarios y roles** (Proyecto → Usuarios y roles): activa *Exigir inicio de sesión*.
   - Una cuenta por persona; nunca cuentas compartidas.
   - Rol «Observador» para quien solo mira; «Operador» para mandos y ACK; «Supervisor» con *Gestionar usuarios* para muy pocas personas.
   - Contraseña de al menos 12 caracteres, cierre por inactividad entre 10 y 15 minutos y bloqueo tras 5 fallos.
   - Desactivar o borrar una cuenta, cambiarle la contraseña o el rol en Studio afecta también a la sesión abierta en Runtime: pierde los permisos al momento y, salvo si solo cambia el rol, se cierra.
   - Controles críticos (por ejemplo, el panel del instructor o los rearmes) con un permiso específico en la propiedad `permission` del botón.
2. **Servidor OPC UA** (Proyecto → Servidor OPC UA): actívalo solo si un sistema externo lo necesita.
   - Solo políticas con **firma y cifrado**. «Sin seguridad», nunca en planta.
   - Lectura anónima desactivada.
   - Una cuenta abSCADA por sistema cliente, con un rol que tenga *Acceso por OPC UA* y, solo si debe escribir, *Mandos y consignas*.
   - Una sesión OPC UA **no caduca por inactividad**: su cliente es una máquina, y uno que solo escucha suscripciones está trabajando. El cierre por inactividad es para las personas de la pantalla. OPC UA cierra por su cuenta la sesión de un cliente que desaparece: entre 5 s y 10 min, según pida el cliente.
   - Para cortar el acceso a un sistema, desactiva o borra su cuenta, cámbiale la contraseña o quítale el rol, también con Runtime en marcha: sus órdenes se rechazan desde ese momento y su sesión se cierra (`opcua_session_revoked` en la auditoría).
   - Acepta los certificados de cliente en Proyecto → Certificados OPC UA **después de comprobar la huella** con el administrador del otro sistema.
3. **Conexiones OPC UA a PLC**: política con firma y cifrado y usuario del PLC. La contraseña se guarda en `secrets.json` del proyecto, codificada en base64 y sin cifrar; no entra en las versiones Git del proyecto (`.gitignore`). Protege la carpeta como información confidencial. Acepta el certificado del PLC comprobando su huella en TIA Portal.
4. **Scripts**: revísalos como código. Quien puede editar el proyecto puede ejecutar código en el puesto.
5. **Auditoría**: haz copia del archivo con Herramientas → Copia de seguridad de los registros y revisa los inicios de sesión fallidos y las órdenes denegadas.

## 4. Archivos sensibles del puesto

| Ruta | Contenido | Protección |
| --- | --- | --- |
| `<proyecto>\users.json` | Cuentas (hash scrypt, roles) | Va con el proyecto y sus versiones Git (se añade al guardar). Permisos NTFS: solo la cuenta de operación y los administradores |
| `<proyecto>\secrets.json` | Contraseñas de las conexiones, codificadas en base64 (no cifradas) | Va con la carpeta del proyecto, nunca con sus versiones Git: protégelo como las credenciales que contiene |
| `<proyecto>\pki\own\*.pem` | Clave privada del certificado OPC UA del proyecto | Va con la carpeta del proyecto, no con sus versiones Git; permisos restringidos |
| `<proyecto>\pki\trusted\` | Certificados de PLC y clientes aceptados | Se versiona con el proyecto; revisa sus cambios en Git: añadir uno aquí equivale a confiar en ese equipo |
| `<proyecto>\runtime\*.sqlite3` | Histórico, alarmas y auditoría | Copias de seguridad periódicas |

Todo lo que define el proyecto viaja con él, como en TIA Portal: cuentas, contraseñas de conexión, certificado OPC UA y listas de confianza. Al copiar el proyecto a otro puesto, los PLC siguen confiando en él y no hay que volver a escribir contraseñas. A cambio, hay que proteger las dos copias, que no contienen lo mismo:

- **Quien tenga la carpeta del proyecto lo tiene todo**: las huellas de las cuentas, las contraseñas de los PLC, la clave privada OPC UA y el histórico.
- **Quien tenga solo el repositorio Git** (un clon, un remoto) tiene las huellas de las cuentas, los certificados de confianza y el diseño completo de la instalación, pero no las contraseñas de los PLC ni la clave privada: `secrets.json`, `pki\own\`, `pki\rejected\` y `runtime\` están en el `.gitignore` que mantiene abSCADA. Un proyecto recuperado de Git necesita que se vuelvan a escribir las contraseñas y que los equipos acepten su certificado nuevo.

Si alguien añadió esos archivos a mano (`git add -f`, o `git add .` con la versión 0.5.0b5 o anterior), siguen en el historial: cambia esas contraseñas y renueva el certificado. Trata la carpeta y el repositorio como información confidencial, exige contraseñas largas (`password_min_length`) y no publiques proyectos reales.

### Proyectos recibidos de terceros

Abrir, editar y guardar un proyecto no ejecuta nada de lo que trae: ni sus scripts, ni los programas que nombre su carpeta `.git` (hooks, filtros, firmas, alias). **Iniciar Runtime sí ejecuta sus scripts**, con los permisos de tu cuenta, y se conecta a los equipos que indique: revísalos antes. Usar `git` por tu cuenta en esa carpeta también obedece a su configuración; si no te fías de quien la envía, borra `.git` y activa las versiones de nuevo.

### Renovar un certificado OPC UA

Los certificados del proyecto (`pki\own\client.der` y `server.der`) duran 5 años; abSCADA avisa desde 90 días antes. Al renovar uno, **los equipos que confiaban en el anterior rechazan la conexión hasta que acepten el nuevo**: hazlo en una parada planificada y de uno en uno.

1. Detén Runtime: con él en marcha no se puede renovar.
2. En **Proyecto → Certificados OPC UA**, selecciona el certificado propio: *Cliente* para las conexiones a PLC o *Servidor* para el servidor OPC UA de abSCADA. Pulsa **Renovar el seleccionado…** y confirma. El nuevo conserva el URI de aplicación y el anterior queda en `pki\own\previous\`.
3. Abre Runtime para que el nuevo llegue a los otros equipos.
4. Acéptalo en ellos después de comprobar la huella, que es la que muestra esa misma ventana: en el PLC (TIA Portal, clientes de confianza) para el de cliente; en cada cliente externo para el de servidor.
5. Comprueba que las conexiones vuelven a calidad buena y quita el certificado viejo de esas listas de confianza. Si algo falla, detén Runtime y repón en `pki\own\` los dos archivos (`.der` y `.pem`) de `previous\`: el anterior vale hasta su fecha.

## 5. Desmantelamiento

Al retirar un puesto, borra la carpeta del proyecto (después de guardar las copias del archivo `runtime\` que deban conservarse). Si el proyecto deja de usarse, quita su certificado de las listas de confianza de los servidores y PLC con los que hablaba y revoca las cuentas de OPC UA que usaban otros sistemas. Si sigue en uso en otros puestos y crees que la copia retirada pudo filtrarse, cambia las contraseñas de los PLC y regenera el certificado borrando `pki\own\`.

## 6. Lo que abSCADA no hace (todavía)

- No firma el ejecutable con Authenticode: comprueba `SHA256SUMS.txt` y la atestación de la versión ([SECURITY_DEVELOPMENT.md](SECURITY_DEVELOPMENT.md)).
- No integra cuentas de Windows ni del directorio activo.
- No permite configurar el número de sesiones OPC UA simultáneas. El límite es fijo: 1000 conexiones, contando las que aún no han iniciado sesión (se cierran a los 30 s), y 1000 suscripciones. Limita en el cortafuegos qué equipos pueden conectarse.

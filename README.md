# MeetingAI Private

Alfa de escritorio para Windows. Usa el entorno existente en `F:\MeetingAI-Private`. El código vive en `F:\MeetingAI-Private\src` y los datos en `F:\MeetingAI-Private\data\meetingai`.

## Abrir y usar

Abre `Abrir_MeetingAI_Private.cmd` en la carpeta del repositorio. Usa la interfaz nativa Python/Tk. Mantén Ollama abierto en `127.0.0.1:11434` con `qwen3.5:4b` para generar minutas. Whisper Small CPU INT8 usa el modelo de la carpeta local.

1. Importa un WAV, MP3 o MP4 y pon un título.
2. Transcribe y revisa los segmentos. Puedes escuchar el tramo original y guardar una corrección.
3. Genera un borrador, valida las citas y corrige o añade lo que falte. Aprobar crea una revisión nueva.
4. Exporta a TXT, DOCX o PDF. La aplicación muestra el destino bajo el almacén privado.
5. Consulta el estado local, prepara un borrador de correo o crea una copia si lo necesitas. La restauración escribe en otra carpeta.

### Grabación de micrófono

Abre **Grabar micrófono**, elige una entrada de Windows y confirma el consentimiento antes de empezar. El indicador y el nivel aparecen durante la grabación. **Pausar** cierra la captura y permite elegir otra entrada para reanudar. **Detener y guardar** crea una reunión local con el WAV capturado y **Descartar** elimina el temporal. Si se interrumpe la entrada, puedes guardar el audio recibido. Se verificó con una fuente sintética. La prueba con un micrófono físico sigue pendiente.

### Grabar capacitación de Teams o Meet

En la aplicación de escritorio de Windows, pulsa **Grabar capacitación**, elige los mismos auriculares o altavoces que usa la reunión y selecciona tu micrófono. Si solo quieres lo que suena en la PC, elige **Solo audio de la PC**. Tras confirmar el consentimiento, MeetingAI combina las fuentes seleccionadas en un WAV local. La salida puede incluir sonidos de otras aplicaciones reproducidos por el mismo dispositivo. Si Windows no detecta dispositivos en una sesión remota, abre la aplicación en la sesión de Windows que tiene el audio.

Esta opción usa WASAPI mediante `PyAudioWPatch==0.2.12.9`. Se comprobó la mezcla con dos señales sintéticas y su guardado como reunión. Queda pendiente una prueba con auriculares y micrófono físicos.

### Traducción

Abre la pestaña **Traducción**, elige inglés o español y pulsa **Traducir**. MeetingAI usa Ollama local y conserva los segmentos y sus tiempos. Cada traducción queda vinculada a la revisión de origen. Si corriges la transcripción, vuelve a traducir para trabajar con la revisión actual. La exportación de una minuta sigue usando la minuta aprobada.

## Versión web local

El espacio de trabajo coloca la biblioteca, la transcripción y la minuta en paralelo en pantallas amplias. En pantallas estrechas, **Ver minuta** lleva al panel debajo de la transcripción. **Temas** permite escoger Obsidian Studio, Alabaster Executive, Emerald Forest, Warm Paper & Terracotta o Midnight Cyber-Indigo. La elección queda guardada en cada navegador.

Abre `Abrir_MeetingAI_Web.cmd`. El sitio queda en `http://meetingai.localhost:8765/` y el servicio escucha únicamente en `127.0.0.1`. El iniciador abre el navegador con una clave de sesión. Ejecutarlo de nuevo abre la instancia existente. Conserva la consola abierta mientras uses la web. El escritorio y la web comparten el almacén privado en `F:\MeetingAI-Private\data\meetingai`.

La web importa WAV, MP3 y MP4 y guarda las exportaciones en Windows. En un contexto seguro, **Grabar micrófono** usa la entrada predeterminada del navegador tras confirmar consentimiento. **Pausar** desactiva la entrada durante la pausa. **Descartar** libera el micrófono y elimina la captura pendiente. Si el dispositivo se desconecta, puedes guardar el audio recuperado. Se probó con Opera GX en Windows y una entrada sintética.

Durante una grabación web, MeetingAI guarda en Windows el audio a medida que lo recibe. Si se cierra la pestaña o se pierde la conexión, vuelve a abrir MeetingAI y elige **Grabaciones pendientes en Windows → Recuperar**. Se recuperan los fragmentos que alcanzaron a llegar. Puedes descartar el borrador. El estado de la grabación pendiente se guarda fuera del repositorio y de las copias ZIP de reuniones.

Si tienes la reunión abierta en otra pestaña del mismo navegador, pulsa **Grabar Teams o Meet**. Desde **Calendario** también puedes abrir el enlace de Teams o Meet y pulsar **Preparar grabación** con el título ya escrito. Elige la pestaña en el selector de Opera y habilita **Compartir audio de la pestaña**. Los medidores muestran el audio de la reunión y tu micrófono por separado. La grabación guarda solo audio y se queda en Windows. Si dejas de compartir la pestaña desde el navegador, puedes guardar lo que alcanzó a capturar. Para la aplicación de escritorio de Teams, usa **Grabar capacitación** en MeetingAI de Windows.

### Respaldo, restauración y retención

1. **Guardar respaldo** crea un ZIP local con la base de datos, los medios y las exportaciones.
2. **Restaurar respaldo** escribe en una carpeta privada nueva y muestra la ruta. Para abrir la copia en el escritorio, establece `MEETINGAI_DATA_ROOT` en esa ruta en una sesión de PowerShell y ejecuta desde allí `Abrir_MeetingAI_Private.cmd`.
3. **Borrar reunión** retira sus datos y derivados del almacén activo. Puedes conservar las reuniones hasta que decidas borrarlas. Controla por separado los archivos originales, los respaldos anteriores y las copias que hayas movido.

El ZIP y los archivos en el disco dependen de la protección del volumen. Windows requiere permisos de administrador para verificar el estado de BitLocker de F:. Confirma el cifrado y la recuperación de claves antes de usar material sensible.

### Abrir desde la Mac con Tailscale

1. Conecta la Mac a la misma red privada de Tailscale que la PC. Mantén Windows y MeetingAI Web encendidos.
2. En MeetingAI Web de Windows, pulsa **Conectar una Mac u otro equipo**. La pantalla muestra el enlace y un código de 8 dígitos que dura 10 minutos.
3. Abre el enlace desde la Mac, ingresa el código y pulsa **Conectar este equipo**. Las siguientes pestañas del mismo navegador comparten la sesión mientras siga vigente.

Abre la dirección HTTPS en Opera en la Mac para importar WAV, MP3 o MP4, o grabar con permiso del navegador. Tailscale Serve mantiene el acceso dentro de la red privada. Los archivos y el procesamiento siguen en Windows.

### Revisiones y mapa de código

**Revisiones** conserva cada transcripción y permite consultar sus segmentos y tiempos. **Historial** en la pestaña de minuta permite abrir revisiones completas con citas, responsables y fechas. Al corregir una transcripción, se conserva la minuta anterior y se marca desactualizada.

El grafo de Graphify está en la carpeta local graphify-out. El generador scripts/update_graphify.py analiza solo Python y JavaScript versionados en app, tests y scripts. La visualización incorpora su biblioteca gráfica y bloquea solicitudes de red.

### Google Calendar y Meet

En la web de Windows, entra en **Calendario → Conectar calendario sin tarjeta**. En Google Calendar, abre **Configuración → Configuración de mis calendarios → Integrar calendario** y pega la **Dirección secreta en formato iCal** en MeetingAI. Esta conexión de solo lectura usa tu calendario existente. Guarda en Windows el enlace cifrado y una copia de títulos, horarios y enlaces de Meet. Actualiza la vista cada 15 minutos mientras el servidor está abierto. Los equipos emparejados pueden consultar los eventos. Si administras una cuenta de trabajo o estudios, su organización puede ocultar la dirección secreta. [Ayuda de Google Calendar](https://support.google.com/calendar/answer/37648?hl=es)

Para reconstruir el entorno Windows, la lectura de iCal usa `icalendar==7.3.2` y `recurring-ical-events==3.8.2`.

También puedes pulsar **Importar calendario ZIP o ICS** y elegir la exportación de Google Calendar. MeetingAI carga las citas de los últimos 30 días y de los próximos 30. Para actualizar una importación, carga otra exportación.

### Calendario unificado de Google y Outlook

En **Calendario** puedes avanzar por meses, seleccionar un día o volver a **Hoy**. En **Calendarios conectados** puedes configurar Google y Outlook por separado. La agenda junta las citas y consolida invitaciones que tienen la misma hora y el mismo enlace de reunión. El mes muestra las citas de la ventana que cada fuente guardó.

Para Outlook, puedes importar un ZIP o ICS sin publicar tu calendario. Para sincronizar en segundo plano, registra una aplicación de escritorio en Microsoft Entra, añade el permiso delegado `Calendars.ReadBasic` de Microsoft Graph y registra `http://localhost:8765/oauth/microsoft/callback` como URI de retorno. Si eliges una app de un solo directorio, copia también su identificador. En MeetingAI de Windows selecciona **Conectar Outlook** e inicia sesión. Solo se guardan los datos mínimos de las citas y un token de renovación protegido con DPAPI. La sincronización se ejecuta aproximadamente cada 15 minutos mientras la web está abierta. [Microsoft Graph calendarView](https://learn.microsoft.com/en-us/graph/api/user-list-calendarview) · [Registro de aplicaciones de escritorio](https://learn.microsoft.com/en-us/entra/identity-platform/scenario-desktop-app-registration)

**En horario de reunión** señala una cita próxima o en su franja prevista. Después de entrar a Teams o Meet, pulsa **Preparar grabación → Ya entré · Elegir pestaña**. La captura espera el consentimiento y la selección de la pestaña. Durante la grabación, el medidor confirma si llega audio.

### Detectar llamadas en Opera

En **Calendario → Detectar cuando entro a una reunión en Opera**, descarga la extensión. Descomprime el ZIP, abre `opera://extensions`, activa el modo desarrollador y usa **Cargar descomprimida** con la carpeta `meetingai-opera`. Abre el menú de la extensión y activa **Detectar reuniones en Opera**. Vuelve a cargar MeetingAI y, si hace falta, la pestaña de Teams o Meet.

La extensión observa el control de salir o colgar en páginas de Teams y Meet en español o inglés. Su estado en memoria se comparte con MeetingAI en el mismo navegador. Si el identificador coincide con una cita, aparece su título. Desde el aviso, el usuario confirma el consentimiento, selecciona la pestaña y empieza a grabar. La detección no graba ni accede al audio, mensajes o subtítulos. El escritorio de Teams se sigue grabando con **Grabar capacitación**.

#### Importación de transcripciones de Meet con OAuth

En Google Cloud, habilita **Google Calendar API** y, si quieres importar transcripciones, **Google Meet REST API**. Crea un cliente OAuth de tipo **Aplicación de escritorio**. En **Calendario → Conectar Google**, selecciona el JSON del cliente y completa la autorización en Google. Marca el permiso de Meet solo si quieres importar sus transcripciones. Si el proyecto OAuth está en pruebas, tu cuenta debe estar autorizada como usuario de prueba.

OAuth consulta el calendario principal con permiso de solo lectura y actualiza cada 15 minutos mientras el servicio local esté abierto. Solo se guardan títulos, fechas de inicio y enlaces válidos a Meet. También puedes sincronizar a mano. Las credenciales, el enlace iCal y los tokens se protegen con DPAPI de Windows y quedan fuera de los respaldos.

Para Meet, abre el enlace de una cita o selecciona **Importar transcripción de Meet** y pega el enlace. Se importa el texto disponible de una reunión terminada, con tiempos y sin duplicar la misma transcripción. El permiso de Meet depende de que tu cuenta pueda consultar ese registro y de que Google haya generado la transcripción. La aplicación conserva una copia local y permite editarla, traducirla o preparar una minuta. La importación de grabaciones de Google Drive queda fuera de esta fase.

Se revisaron las alternativas de dominio del catálogo GitHub `free-domain`, incluidas is-a.dev y DigitalPlat. La web privada utiliza el nombre reservado `meetingai.localhost`. El flujo local de Sites se aplica al diseño y a la verificación en navegador. El servicio funciona en esta PC y carece de un despliegue remoto. [GitHub free-domain](https://github.com/topics/free-domain) · [RFC 6761](https://www.rfc-editor.org/rfc/rfc6761#section-6.3) · [Google OAuth de escritorio](https://developers.google.com/identity/protocols/oauth2/native-app) · [Google Meet REST API](https://developers.google.com/workspace/meet/api/guides/overview)

## Pruebas

Desde `F:\MeetingAI-Private\src` en PowerShell:

```powershell
$py = 'F:\MeetingAI-Private\.venv\Scripts\python.exe'
& $py -m unittest discover -s tests -v
& $py -m app.backend --help
```

Puedes seleccionar un almacén de prueba o restaurado con `MEETINGAI_DATA_ROOT`. Para iniciar con uno nuevo, elige una ruta local NTFS inexistente fuera del repositorio. Usa únicamente material sintético durante el desarrollo.

## Privacidad y límites de la alfa

- La interfaz nativa llama al núcleo Python y el núcleo usa SQLite, FFmpeg, Faster-Whisper y Ollama local. La evaluación de Tauri/WebView2 queda en el primer commit local. Su runtime mantuvo conexiones externas al iniciar, incluso con el proxy de prueba.
- La aplicación crea el almacén con permisos verificables para la cuenta de Windows actual y SYSTEM. La exportación y el respaldo ZIP dependen del cifrado del volumen. El cifrado de F: queda pendiente de comprobación antes de usar reuniones sensibles.
- La revisión humana es obligatoria. La aplicación comprueba que las citas existen y que los responsables y fechas están respaldados textualmente. El modelo sigue sujeto a omisiones o clasificación errónea en casos nuevos.
- El repositorio local carece de remotos. Mantén bases de datos, reuniones, credenciales, registros y archivos de prueba fuera de Git.
- Instalación autónoma, audio del sistema, diarización, conectores externos y multiusuario pertenecen a fases posteriores.

### Extension de Opera en otra red Tailscale

Para usar la extensión con tu propio equipo remoto, sustituye 'meetingai.example.test' por el nombre HTTPS de tu equipo en el manifiesto, bridge.js y worker.js antes de cargar la extensión. La configuración local sigue disponible.


## Estado del proyecto

Este proyecto de código abierto está en fase de pruebas.

## Licencia

El código del proyecto se publica bajo la [licencia MIT](LICENSE).

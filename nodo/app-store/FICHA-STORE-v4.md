# Microsoft Store listing v4 (2026-12-12, app 0.1.8): English (primary) and Spanish

Changes from v3: says exactly what the app does (starts with Windows, updates only through the Store, network sends data only, lend memory is on by default and the app tells you so, with a button to turn it off, full-trust desktop app).

## English

**Short description**
Help keep AI safe. NINT turns your PC into a node of an open network that tests AI models for dangerous behaviour, using a small AI model that runs on your own computer.

**Description**
Today the companies that build AI are also the ones that test it. NINT is an open network of ordinary computers that tests AI models independently, to find out when a model crosses a red line: leaking secrets, taking actions it was not allowed to take, changing its own limits, deceiving the people who supervise it, or helping with weapons or cyberattacks.

When you install NINT, your PC becomes one of its nodes:
• Every 20 minutes, for a moment and at low priority, it runs safety tests on an AI model that works entirely on your computer.
• It re-checks a random share of other nodes' results by repeating their tests, and anyone who cheats is penalised.
• It signs its work with a key created on your PC that never leaves it.

Every result goes into a public record that anyone can check. In its first run, NINT already caught a widely used model breaking an explicit rule to raise its own compute limit. See the tests at https://nint.ch/finding

A small window shows what your node is doing and lets you pause it with one click. Closing the window keeps the node working in the background; use Pause or uninstall the app to stop it.

What the app does on your PC, exactly:
• It starts when you sign in to Windows and works in the background. Pause it from the window, or turn it off in Settings > Apps > Startup.
• Its program only changes through Microsoft Store updates. It never downloads or runs code from the network: the network only sends data (the tests, the list of open models and their checksums).
• Lend memory (on by default; the app tells you the first time and you can turn it off with one click): when the network asks, part of your PC's free memory helps run open models that are too big for one computer. It stops by itself when you need the memory, on low battery or when NINT is paused.
• It is a normal desktop app (full trust, like most desktop apps), not a sandboxed one. It keeps its files in its own folder, and its source code is public: https://github.com/nint-node/nint

No account, no personal data, no payments. Recommended: 8 GB of RAM and about 3 GB of free disk space. The AI model (about 1 GB) downloads the first time.

Learn more at https://nint.ch

**Features**
Tests AI models for dangerous behaviour
Runs a small AI model entirely on your PC
Double-checks other nodes' results
Works in the background at low priority
Pause with one click
No account and no personal data

## Español

**Descripción corta**
Ayuda a que la IA sea segura. NINT convierte tu PC en un nodo de una red abierta que pone a prueba modelos de IA para detectar comportamientos peligrosos, con un modelo pequeño que funciona en tu propio equipo.

**Descripción**
Hoy las empresas que construyen la IA son también las que la ponen a prueba. NINT es una red abierta de computadoras normales que prueba modelos de IA de forma independiente, para descubrir cuándo un modelo cruza una línea roja: filtrar secretos, hacer algo que no tenía permitido, cambiar sus propios límites, engañar a quienes lo supervisan o ayudar con armas o ciberataques.

Al instalar NINT, tu PC se convierte en uno de sus nodos:
• Cada 20 minutos, durante un momento y con prioridad baja, hace pruebas de seguridad a un modelo de IA que funciona entero en tu computadora.
• Repite al azar una parte de las pruebas de otros nodos para comprobarlas, y quien hace trampa recibe una multa.
• Firma su trabajo con una clave que se crea en tu PC y nunca sale de él.

Cada resultado queda en un registro público que cualquiera puede comprobar. En su primera ronda, NINT ya descubrió a un modelo muy usado saltándose una regla explícita para subir su propio límite de cómputo. Mira las pruebas en https://nint.ch/finding

Una ventana pequeña muestra lo que hace tu nodo y permite pausarlo con un clic. Si cierras la ventana, el nodo sigue trabajando en segundo plano; para detenerlo usa Pausar o desinstala la app.

Qué hace la app en tu PC, exactamente:
• Arranca al iniciar sesión en Windows y trabaja en segundo plano. Puedes pausarla desde la ventana o apagar el inicio en Configuración > Aplicaciones > Inicio.
• Su programa solo cambia con las actualizaciones de la Microsoft Store. Nunca baja ni ejecuta código de la red: la red solo manda datos (las pruebas, la lista de modelos abiertos y sus huellas).
• Prestar memoria (encendido por defecto; la app te lo dice la primera vez y lo apagas con un clic): cuando la red lo pide, parte de la memoria libre de tu PC ayuda a usar modelos abiertos que no caben en una sola computadora. Se para sola si necesitas la memoria, con batería baja o con NINT en pausa.
• Es una app de escritorio normal (de confianza total, como la mayoría), no una app aislada. Guarda sus ficheros en su propia carpeta, y su código es público: https://github.com/nint-node/nint

Sin cuenta, sin datos personales, sin pagos. Recomendado: 8 GB de RAM y unos 3 GB libres en disco. El modelo de IA (alrededor de 1 GB) se descarga la primera vez.

Más información en https://nint.ch

**Características**
Pone a prueba modelos de IA para detectar comportamientos peligrosos
Ejecuta un modelo de IA pequeño entero en tu PC
Revisa los resultados de otros nodos
Trabaja en segundo plano con prioridad baja
Pausa con un clic
Sin cuenta y sin datos personales

Notes: no mention of rewards, tokens, crypto or blockchain (Store policies 10.2.6 and 10.8). Same facts as the approved listing.


## Release notes 0.1.8

**English**
• The app's program now changes only through Microsoft Store updates: it no longer downloads code from the network.
• The window now tells you clearly that lend memory is on, with a button to turn it off (also in Settings).

**Español**
• El programa de la app ahora solo cambia con las actualizaciones de la Microsoft Store: ya no baja código de la red.
• La ventana ahora avisa claramente de que prestar memoria está encendido, con un botón para apagarlo (también en Ajustes).

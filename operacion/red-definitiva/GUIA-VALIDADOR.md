# Ser validador de NINT (unos 10 minutos, sin Terminal)

Un validador es un pequeño servidor en internet que guarda una copia del registro público de NINT y lo confirma junto con los otros validadores. Cuesta unos 5 € al mes. Nadie más tiene acceso a tu servidor: sus llaves se crean dentro de él y no salen nunca de ahí.

## Pasos

1. Crea una cuenta en **Hetzner Cloud** (hetzner.com/cloud) y añade una forma de pago.
2. Pulsa **«Add Server»** y elige:
   - **Location:** cualquiera de Europa.
   - **Image:** Ubuntu 24.04.
   - **Type:** CX22 (2 procesadores, 4 GB), unos 5 € al mes.
   - **SSH keys:** no hace falta ninguna. Hetzner te enviará una contraseña por correo; guárdala y no la compartas con nadie.
3. Baja hasta **«Cloud config»** y pega entero el texto del archivo `nint-validador.yaml` que te pasamos.
4. Ponle un nombre, por ejemplo `nint-validador`, y pulsa **«Create & Buy now»**.
5. Cuando el servidor esté en verde, copia su **IP** (cuatro números, como `65.21.10.4`) y envíanosla. No hace falta nada más.

## Qué pasa después

- Con tu IP leemos la parte pública de tu validador y la añadimos a la red.
- El día del arranque tu servidor empieza a trabajar solo. Si se reinicia, vuelve a arrancar solo.
- Mantenlo encendido. Si quieres dejarlo, avísanos antes, para que la red no se quede corta de validadores.

# Normalizador de impresoras — documentación del proyecto

Opine Co vende tóner, polvo tóner y repuestos de impresoras. Este proyecto deja **normalizados los nombres
de las impresoras compatibles** de cada SKU para que, en la futura página web, un cliente busque su
impresora (por ejemplo "rodillo HP 10 10") y vea todos los productos que le sirven.

Este documento explica dónde está cada cosa, cómo funciona y por qué se tomó cada decisión.
El manual de uso corto está en `README.md` y las reglas del flujo antiguo con agentes, en `CLAUDE.md`.

---

## 1. Objetivo final

Una sola tabla de compatibilidad en FileMaker, **COMPATIBILITY**, con tres datos por fila:

| SKU (`InventoryItem`) | Impresora como venía (`Printer`) | Impresora normalizada (`ImpresoraNormalizada`) |
|---|---|---|
| A-HPRODILLO-1 | hp 10 10 | LaserJet 1010 |
| A-HPRODILLO-2 | LJ1010 | LaserJet 1010 |

La web buscará en **las dos columnas** (Printer e ImpresoraNormalizada), por si alguna quedó mal
escrita, y mostrará todos los SKU de esa impresora.

---

## 2. Dónde está todo

### Código (GitHub)

- Repositorio: `sebastianpd1/opineco-notification`. Rama: `claude/loving-ramanujan-mz9zg6`.
- Carpeta del proyecto: `normalizador/`.

| Archivo | Para qué sirve |
|---|---|
| `web.py` | El normalizador web: servidor local, base de trabajo, carga y escritura en FileMaker, Unir tablas. |
| `filemaker.py` | Conexión con FileMaker por XML: leer, buscar, editar, crear y revisar el estado del servidor. |
| `web/app.js`, `web/index.html` | La pantalla (React + htm, sin compilar). |
| `web/vendor/` | React y htm copiados al proyecto, para no depender de internet (el CDN estaba bloqueado). |
| `norma.py` | Flujo antiguo por lotes con agentes. Hoy web.py solo lo usa para buscar en Google. |
| `Normalizador.command` | Ícono de escritorio: actualiza el programa y lo abre. |
| `filemaker.env.ejemplo` | Plantilla de la configuración de FileMaker. |
| `README.md` | Manual de uso corto. |
| `CLAUDE.md`, `.claude/agents/verificador.md`, `.claude/commands/lote.md` | Instrucciones del flujo antiguo con agentes (`/lote`). |
| `excepciones-sufijo.txt` | Modelos donde el sufijo (W, N, D…) sí importa. Solo lo usa el flujo antiguo. |
| `requirements.txt` | Playwright, para abrir Chrome y buscar en Google. |

### En el Mac de Sebastián

| Ruta | Qué hay | ¿Va a GitHub? |
|---|---|---|
| `~/opineco-notification/normalizador/` | Copia del repositorio. Está fuera de iCloud porque iCloud Documents causaba timeouts. | Sí |
| `~/Desktop/Normalizador.command` | El ícono, una copia de `Normalizador.command`. | — |
| `normalizador/.venv/` | Entorno de Python con Playwright (Homebrew no deja instalar paquetes fuera de un venv). | No |
| `normalizador/datos/filemaker.env` | Servidor, usuario y **clave** de FileMaker. **Nunca se pega en el chat.** | No |
| `normalizador/datos/web.db` | **Todo el trabajo**: cada registro con su texto original, su nombre normalizado y lo enviado a FileMaker. | No |
| `normalizador/datos/respaldos/` | Copias de `web.db`, una cada vez que se abre, se recarga o se une; guarda las últimas 20. | No |
| `normalizador/datos/unir.log` | Bitácora de Unir tablas, con hora de cada corte y reintento. | No |
| `normalizador/datos/unir-errores.csv` | Registros que FileMaker rechazó al unir, con su número de error. Solo existe si hubo rechazos. | No |
| `normalizador/datos/salida/normalizados_web.csv` | Lo que deja el botón **Exportar CSV**. | No |
| `normalizador/datos/normalizador.db` | Base del flujo antiguo y caché de búsquedas de Google (nunca repite una búsqueda). | No |
| `normalizador/datos/perfil-chrome/` | Perfil de Chrome que usa Playwright, con las cookies de Google aceptadas. | No |
| `normalizador/datos/agente/` | Carpeta vacía donde corre `claude -p`, para que el agente no lea otras instrucciones. | No |

La carpeta `datos/` está en `.gitignore`. Por eso actualizar el programa con `git pull` **nunca toca el
avance**.

---

## 3. FileMaker

### Configuración (`datos/filemaker.env`)

| Variable | Valor por defecto | Qué es |
|---|---|---|
| `FM_HOST` | — | Dirección del servidor (https://…). |
| `FM_DB` | `MultiData` | Archivo de FileMaker. |
| `FM_USER`, `FM_PASS` | — | Cuenta con privilegio XML Web Publishing (`fmxml`). |
| `FM_LAYOUT_INVENTARIO` | `INVENTARIO` | Campos `Item` (SKU) y `Marca`. |
| `FM_LAYOUT_NORMALIZADA` | `COMPATIBILIDADNORMALIZADA` | Campos `SKU`, `Marca` e `Impresora`. |
| `FM_LAYOUT_COMPATIBILITY` | `COMPATIBILITY` | Campos `ID`, `InventoryItem`, `Brand` y `Printer`. |
| `FM_CAMPO_COMPATIBILITY_DESTINO` | `ImpresoraNormalizada` | Campo donde se escribe lo normalizado. |
| `FM_CAMPO_NORMALIZADA_DESTINO` | `ImpresoraNormalizada` | Este campo **no existe** en esa tabla, por decisión (ver §9). |
| `FM_TIMEOUT` | `15` | Segundos de espera por respuesta. |
| `FM_POR_PAGINA` | `1000` | Registros por página al leer. |
| `FM_ENVIOS_A_LA_VEZ` | `4` | Envíos simultáneos en Unir tablas. |

Los nombres de los campos se pueden cambiar con `FM_CAMPO_…`; las claves completas están en
`filemaker.env.ejemplo`.

### Protocolo XML (FileMaker 16)

- URL: `/fmi/xml/fmresultset.xml?-db=…&-lay=…&Campo=valor&-find|-findall|-findany|-edit|-new`, con
  autenticación Basic.
- Cada valor se codifica por separado: espacios, `&`, comillas o tildes rompen la URL si no.
- Los textos se leen decodificando las entidades HTML (`&#13;` es un salto de línea).
- `-recid` es el identificador interno del registro y sirve para editar exactamente esa fila.
- Para leer tablas grandes se usa `-findall` con `-max` y `-skip`, de a 1.000 registros.
- Antes de leer o escribir, el programa confirma que los campos existen en el layout. FileMaker ignora en
  silencio un campo que no está, así que sin esta revisión se perderían datos sin aviso. Los nombres de
  campo se comparan sin distinguir mayúsculas.
- Error `401` significa "0 registros"; no es una falla.

### Indicador ● FileMaker

Es el mismo criterio que usa el hub de notificaciones:

- **OK** solo si FileMaker responde HTTP 200, **con contenido**, que ese contenido sea XML de FileMaker y
  que traiga error 0 o 401.
- **Caído** si no responde, si responde con otro código HTTP o si responde **200 vacío**. FileMaker a
  veces hace esto último.
- Se revisa cada 60 segundos, o cada 20 si está caído.

---

## 4. Cómo funciona el normalizador web

### Abrirlo

Se abre con doble clic en el ícono **Normalizador**. El ícono hace esto:

1. `git fetch` y `git pull --ff-only` de la rama: baja la última versión sin pisar nada local.
2. Cierra una ventana anterior que haya quedado abierta.
3. Abre `python3 web.py`.

Al arrancar, `web.py` hace lo siguiente:

1. Evita que el Mac se duerma (`caffeinate -w`, que termina solo al cerrar el programa).
2. Guarda un respaldo de `web.db`.
3. Carga las listas desde FileMaker en segundo plano si la base está vacía, si no tiene record-ids, si
   se pasó `--reimportar` o si cambió la versión del algoritmo. **El avance siempre se conserva** (ver
   §4.6).
4. Corre el loop automático (ver §4.3).
5. Abre `http://127.0.0.1:8765`. Si ese puerto está ocupado por otra app, usa el siguiente libre hasta
   el 8784. Usa `127.0.0.1` y no `localhost` para no caer nunca en otra aplicación.

Opciones de línea de comandos:
- `python3 web.py --sin-navegador`: no abre el navegador.
- `python3 web.py --reimportar`: vuelve a cargar todo. Pide escribir `SI` si ya hay trabajo hecho.

### 4.1 Qué registros se trabajan

- Regla del negocio: **si un SKU tiene filas en COMPATIBILIDADNORMALIZADA, se usan esas; si no, se usan
  las de COMPATIBILITY.**
- La normalizada la hizo una IA hace un año. Casi siempre está bien, pero a veces alucinó.
- Después de **Unir tablas** se trabaja solo con COMPATIBILITY (ver §6).

### 4.2 Agrupar: el algoritmo literal ("sin huevadas")

Es exactamente el algoritmo que pidió Sebastián, sin adivinar nada:

- **Limpieza:** solo se quitan espacios y saltos de línea sobrantes. No se cambian mayúsculas, no se
  separa un texto en varios y no se quitan sufijos.
- **Grupo:** marca del SKU según **INVENTARIO** + **todos los dígitos** del texto. Por ejemplo, `P1102`
  de un SKU HP queda en el grupo `HP|1102`.
  - La marca **no** se deduce del texto. Hubo un error así: ImageCenter, que es Brother, terminó agrupado
    como CANON.
- **Variación:** dos textos son la misma variación solo si son idénticos después de limpiar espacios.

### 4.3 Completados automáticos

- **Al cargar o al abrir:** si todo lo pendiente de un grupo es una sola variación, se completa tal cual
  (`como = auto`).
- **Al normalizar con → o con Normalizar como este:** si en el grupo queda una sola variación, se
  completa en la misma acción. La burbuja lo avisa y Deshacer revierte las dos cosas.
- **Excepciones**, que quedan para revisar a mano:
  - Lo que tú **reabriste** (`como = reabierto`).
  - Con **Editar grupo** solo se toca esa línea.
  - Si el grupo ya trae nombres normalizados desde FileMaker (`como = filemaker`) y lo que queda está
    escrito distinto.

### 4.4 La pantalla

- **Lista izquierda:** SKU e impresora pendientes, ordenados por SKU. **Verificar** (botón azul) abre su
  grupo.
- **Panel derecho:** las variaciones del grupo, con su cantidad (`+N`), los SKU y el origen.
  - La ★ marca la que elegiste.
  - Cada variación trae casilla, **Solo esta**, **Editar grupo** y **Normalizar como este**.
- **Campo de arriba:** para escribir el nombre a mano. Abajo aparecen los **nombres ya usados** en el
  grupo, para reutilizarlos con un toque.
- **Buscar y verificar en Google:** la búsqueda se arma como `MARCA números impresora` (por ejemplo
  `HP 730 impresora`).
  - Chrome con Playwright trae los resultados reales.
  - Un agente (`claude -p`) propone nombres separados por coma.
  - ✓ significa que el nombre aparece en los resultados; ⚠ significa que hay que revisarlo.
- **Teclado:**
  - ↑ y ↓ eligen la variación.
  - **→** la completa tal cual y pasa a la **fila siguiente de la lista**. Si la fila en la que estabas
    sigue pendiente, te quedas en ella.
  - Una pulsación es una acción: la repetición de tecla y los dobles toques se ignoran (pausa de 600 ms).
  - Las teclas no actúan mientras escribes en un campo.
- **Burbuja:** dice exactamente qué se hizo y trae **Deshacer** durante unos segundos. Deshace **esa**
  acción, por su número.
- **Completados:** primero lo último que hiciste y al final los automáticos. **Reabrir**, en la primera
  columna, devuelve solo esa impresora a pendientes.
- **Arriba:**
  - Pendientes, Completados y Grupos.
  - Indicador ● FileMaker, **Recargar desde FileMaker**, **Por enviar N** y **⚠ N con error ·
    Reintentar**.
  - **Unir tablas…**, **Deshacer** (la última acción) y **Exportar CSV**.

### 4.5 Escritura en FileMaker (Sincronizador)

Un proceso en segundo plano escribe por record-id, de a 25 por ciclo.

| Campo en FileMaker | Qué se escribe |
|---|---|
| `ImpresoraNormalizada` | El nombre normalizado de todo lo completado: manual, Google, automático o "ya en FileMaker". Si se reabre o se deshace, se deja vacío. |
| `Impresora` / `Printer` | **Siempre el texto original.** Solo se reescribe si una versión anterior del programa le había escrito encima, y entonces se le devuelve el original sin espacios dobles. |

- Si a un layout le falta el campo `ImpresoraNormalizada`, **ese layout no se toca** y arriba aparece
  ⚠ en rojo. Hoy pasa con COMPATIBILIDADNORMALIZADA, y es lo esperado.
- Si FileMaker está caído, lo pendiente queda en **Por enviar** y se manda solo cuando vuelve.
- Lo que FileMaker rechaza queda marcado con ⚠ error. El botón **Reintentar** lo vuelve a enviar.

### 4.6 Recargar sin perder avance

- Las filas se reconocen por **origen + record-id**: lo ya conocido queda igual, con su texto original,
  su estado y lo enviado.
- Lo normalizado en la época de los CSV se traspasa por SKU + origen + texto.
- En modo de una sola tabla, una fila que ya trae `ImpresoraNormalizada` llega como completada ("ya en
  FileMaker").
- Antes de recargar se guarda un respaldo.

---

## 5. Base de trabajo local (`datos/web.db`, SQLite)

Tabla **`filas`**, una fila por registro de FileMaker:

| Columna | Qué es |
|---|---|
| `sku`, `origen` | SKU y tabla de origen (`NORMALIZADA` o `COMPATIBILITY`). |
| `fm_recid`, `fm_id` | Record-id de FileMaker y campo `ID`. |
| `marca_item`, `marca` | Marca de la tabla y marca usada para agrupar (la de INVENTARIO). |
| `texto` | Impresora como venía, sin espacios sobrantes: **el original**. |
| `clave` | Grupo `MARCA|dígitos`. |
| `estado` | `PENDIENTE` o `COMPLETADO`. |
| `nombre` | Nombre normalizado elegido. |
| `como` | `auto`, `manual`, `google`, `filemaker` o `reabierto`. |
| `accion` | Número de la acción que lo completó, para Deshacer. |
| `fm_valor` | Último valor que el programa escribió en Impresora/Printer. |
| `fm_norm` | Último valor que el programa escribió en ImpresoraNormalizada. |
| `fm_error` | Error de FileMaker al escribir. |

Otras tablas:
- `acciones`: historial para Deshacer.
- `meta`: versión del algoritmo (`literal-2`) y `una_tabla = 1` después de unir.

---

## 6. Unir tablas (merge a COMPATIBILITY)

**Para qué:** dejar una sola tabla. Así los productos nuevos se cargan solo en COMPATIBILITY y la web lee
una sola tabla.

**Regla del merge**, pedida por Sebastián: por cada registro de COMPATIBILIDADNORMALIZADA, con su texto
original y su nombre normalizado:

- **Si en COMPATIBILITY ya existe ese SKU con esa impresora** (mismo texto o el nombre normalizado, sin
  contar espacios): no se crea nada. Si su `ImpresoraNormalizada` está vacía, se completa.
- **Si no existe:** se crea en COMPATIBILITY con `InventoryItem` = SKU, `Brand` = marca (la de la
  normalizada o, si está vacía, la de INVENTARIO), `Printer` = texto original e `ImpresoraNormalizada` =
  nombre.
- **Lo que nunca hace:**
  - Borrar registros.
  - Tocar COMPATIBILIDADNORMALIZADA, que queda de respaldo.
  - Llenar el `ID` de los registros nuevos. Sebastián dijo que no interesa.

**Cómo se usa:**
1. **Unir tablas…** lee COMPATIBILITY completa y muestra un cuadro amarillo con cuántos registros va a
   crear y cuántos va a completar. En este paso no escribe nada.
2. **Confirmar y unir** escribe en FileMaker.

Cuadro que salió con los datos reales:

| | Registros |
|---|---|
| Registros de la normalizada | 41.490 |
| Se crean | 23.591 |
| Se completan (ya existían) | 7.721 |
| Ya estaban | 2.333 |
| Repetidas dentro de la normalizada (se crean una sola vez) | 7.845 |

**Robustez**, agregada después de que en 3 días solo avanzara 638 registros: cada corte detenía todo.

- Manda 4 registros a la vez.
- Si FileMaker no responde o responde vacío, reintenta el mismo registro a los 2, 5, 10 y 20 segundos, y
  sigue intentando hasta 6 horas.
- Antes de reintentar una **creación**, busca si FileMaker alcanzó a crearla, para no duplicar.
- Lo que FileMaker rechaza con un número de error se anota en `datos/unir-errores.csv` y se sigue con el
  resto.
- Todo queda en `datos/unir.log`.
- Si se corta, se vuelve a apretar: relee COMPATIBILITY y salta lo ya hecho.

**Después de unir:**
- Se guarda `una_tabla = 1`.
- Se recarga solo desde COMPATIBILITY.
- El botón Unir tablas desaparece.

---

## 7. API local (la usa la pantalla)

Todo corre en `http://127.0.0.1:<puerto>` y solo se puede usar desde el mismo Mac.

| Método y ruta | Qué hace |
|---|---|
| `GET /api/resumen` | Totales: pendientes, completados, grupos y si se puede deshacer. |
| `GET /api/filas?estado=&q=&offset=&limite=` | Lista paginada y con búsqueda. |
| `GET /api/grupo?clave=` | Variaciones de un grupo y nombres ya usados. |
| `GET /api/fm` | Estado de FileMaker, carga, Por enviar, errores, aviso de campo faltante y estado de Unir. |
| `POST /api/normalizar` | `{clave, llaves, nombre, como, solo_esta}`. |
| `POST /api/deshacer` | `{accion}` deshace esa acción; sin `accion`, la última. |
| `POST /api/reabrir` | `{clave, texto}` reabre solo esa impresora. |
| `POST /api/google` | `{clave, consulta}` busca en Google y consulta al agente. |
| `POST /api/fm/recargar` | Recarga desde FileMaker conservando el avance. |
| `POST /api/fm/reintentar` | Limpia los errores y vuelve a enviar. |
| `POST /api/unir/revisar` | Arma el plan de Unir tablas y no escribe nada. |
| `POST /api/unir/confirmar` | Ejecuta el plan. |
| `POST /api/unir/cancelar` | Descarta el plan. |
| `POST /api/exportar` | Escribe `datos/salida/normalizados_web.csv`. |

---

## 8. Claude sin API (con la cuenta Pro)

El botón de Google no usa la API de Claude. Ejecuta **Claude Code instalado en el Mac**, en modo sin
conversación:

```
claude -p "<instrucciones + resultados reales de Google>" --model sonnet --output-format text
```

- Usa la sesión iniciada con la cuenta Pro de Sebastián y se descuenta del límite del plan, no se cobra
  por uso.
- **No debe existir** la variable `ANTHROPIC_API_KEY` en el Mac. Si existe, Claude Code usaría la API y
  cobraría aparte.
- Sirve para herramientas internas. La página web pública, que atiende clientes las 24 horas, debe usar
  la API.

---

## 9. Decisiones y por qué

| Decisión | Por qué |
|---|---|
| Página web local en vez de agentes automáticos por lotes (`norma.py`) | Sebastián quiso decidir él cada grupo, con ayuda de Google, y no confiar a ciegas en la IA. |
| Algoritmo literal: marca de INVENTARIO + todos los dígitos, solo limpiar espacios, sin adivinar | Las "adivinanzas" agrupaban mal (ImageCenter como CANON). Así lo pidió: "tal cual el algoritmo, sin huevadas". |
| Los grupos idénticos se completan solos y van a Completados | Eran miles de casos sin nada que decidir. |
| Lo que queda solo en un grupo también se completa (salvo reabierto o Editar grupo) | Lo pidió Sebastián; antes quedaban pendientes casos obvios como la imageRUNNER ADVANCE C2230. |
| Editar grupo toca solo esa línea | Al editar una línea, la otra se completaba sola y el grupo desaparecía sin querer. |
| → pasa a la fila siguiente de la lista y no a la siguiente variación del grupo | Se esperaba avanzar en la lista. Quedarse en el grupo provocó completar MFC-J4620 sin querer. |
| Una pulsación = una acción; Deshacer por número de acción; Reabrir por impresora | La tecla repetida completó dos cosas y Deshacer revirtió la equivocada (caso J4510). |
| Leer y escribir directo en FileMaker por XML, por record-id | Así se edita la tabla madre sin exportar ni importar, y no hace falta crear un serial. |
| El indicador ● FileMaker considera caído un 200 vacío | FileMaker a veces responde 200 sin nada. Es el mismo criterio del hub de notificaciones. |
| **Opción 1**: original en Impresora/Printer y normalizado en `ImpresoraNormalizada` | Así se ve lado a lado lo que decía y lo que quedó. Antes se escribía encima y se perdía el original. |
| Un layout sin el campo `ImpresoraNormalizada` no se toca | Para no modificar COMPATIBILIDADNORMALIZADA, que se va a dejar de usar. |
| **Una sola tabla** (COMPATIBILITY), por merge sin borrar | Sebastián no quiere cargar cada producto nuevo en dos tablas. El merge no duplica ni borra. |
| Unir por XML desde el normalizador y no exportando e importando a mano | Los nombres normalizados están completos solo en `web.db`, y es automático. Demora horas, pero no requiere pasos manuales. |
| Reintentos, envío de 4 a la vez y no dormir el Mac | Un solo corte detenía Unir tablas, y el Mac dormido cortaba la conexión. |
| `datos/` fuera de git y respaldos automáticos | Para que una actualización nunca borre el avance. |
| Proyecto fuera de iCloud, con venv propio y el ícono `.command` | iCloud daba timeouts, Homebrew no deja instalar paquetes sueltos y había que evitar correr comandos desde la carpeta equivocada. |
| React copiado al proyecto y puerto libre automático en 127.0.0.1 | El CDN estaba bloqueado, y el puerto 8765 lo usaba otra app del Mac. |
| Claude con la cuenta Pro (`claude -p`) en vez de la API | No se paga aparte por una herramienta interna. |

---

## 10. Problemas conocidos y cómo resolverlos

| Síntoma | Causa y solución |
|---|---|
| ⚠ Falta el campo ImpresoraNormalizada en el layout COMPATIBILIDADNORMALIZADA | Es esperado: ese layout no se toca. Lo suyo pasa a COMPATIBILITY con Unir tablas. |
| Unir tablas no avanza o se cortó | Revisa `datos/unir.log`. Vuelve a apretar Unir tablas: no duplica. |
| Terminó con N rechazados | `datos/unir-errores.csv` trae el número de error de FileMaker (por ejemplo 509 = validación de un campo). |
| ● FileMaker sin respuesta | Revisa el servidor. Lo pendiente queda en Por enviar y se manda solo cuando vuelve. |
| La pantalla no muestra un cambio nuevo | Cierra la Terminal y abre de nuevo el ícono. Si la actualización falla, la Terminal lo dice en las primeras líneas. |
| Se abre otra app en el navegador | Usa la dirección que dice la Terminal (`127.0.0.1:87xx`). |
| Google pide captcha | Resuélvelo en la ventana de Chrome que abrió el programa; la búsqueda sigue sola. |

---

## 11. Pendientes

1. **Confirmar que Unir tablas terminó.**
   - La versión con reintentos se subió el 8 de noviembre y falta ver el resultado en el Mac.
   - Si salió bien, COMPATIBILITY debería tener 43.385 + 23.591 = **66.976** registros.
   - Después hay que revisar los pendientes que aparezcan (filas crudas escritas distinto).
2. **Espejo en Supabase** (todavía no se hace).
   - Proyecto `kojtfaxzeyfmgqnpckdo`, compartido con otros sistemas: no tocar nada fuera de las tablas
     nuevas del proyecto.
   - Correría en el Mac, leyendo COMPATIBILITY por XML.
   - El connection string va en `datos/supabase.env` y **nunca** se pega en el chat.
3. **Rotar las claves de Supabase**, la del DB y la secret key, que quedaron escritas en una
   conversación anterior.
4. **Página web:** búsqueda por impresora en Printer e ImpresoraNormalizada, con la API de Claude si se
   usa IA para atender clientes.
5. Más adelante, opcional: borrar COMPATIBILIDADNORMALIZADA cuando ya no se necesite de respaldo, y
   llenar el `ID` de los registros creados si algún día hace falta.

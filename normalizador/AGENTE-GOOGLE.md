# Agente de Google del normalizador: cómo funciona, con su código

## Servicio remoto Skynet Search

El normalizador configurado con Skynet envía las consultas públicas al núcleo de Personal Digital en Railway. El puente de Ubuntu del Mac Pro recoge el trabajo por polling. Chromium se ejecuta sin ventana en esa VM. Si Google pide CAPTCHA, el modo personal de impresoras usa Claude WebSearch, muestra sus fuentes y deja `en_google` en falso. El campo `en_fuentes` indica una coincidencia textual en el proveedor indicado. Siempre corresponde revisar y aprobar el modelo manualmente.

La configuración local del MacBook se detecta por el archivo privado `~/Documents/ChatGPT/Filemaker Detatchment/search-scada/.private/normalizador`. Para otros clientes, asignar una clave propia de búsqueda por aplicación. Configurar `SKYNET_SEARCH_URL=https://nucleo-api-production-f83e1458.up.railway.app/search` y `SKYNET_SEARCH_TOKEN` en el proceso servidor. Guardar en Railway solo la huella SHA-256 de cada clave dentro de `SEARCH_APP_TOKENS`. Nunca incluir secretos en el frontend. El modo personal es para un solo operador.

- **API** — Enviar `POST /search/v1/jobs` con autorización Bearer y cuerpo `{"tipo":"impresora","marca":"Brother","variaciones":["HL-1212W"]}`. Consultar `GET /search/v1/jobs/{id}` cada tres segundos hasta `done` o `failed`. Los resultados están disponibles hasta 24 horas. Para Google estricto usar `{"tipo":"google","consulta":"Brother HL-1212W"}`, que puede devolver `captcha`.
- **MCP** — [Adaptador stdio](https://github.com/sebastianpd1/personal-digital/blob/main/modulos/01-nucleo/search/mcp_search.py) con `mcp==1.30.0` y las mismas variables. Herramientas `buscar_google`, `verificar_impresora` y `consultar_busqueda`. Las respuestas pueden venir como JSON en contenido de texto.
- **Operación** — [Configuración del puente y cola](https://github.com/sebastianpd1/personal-digital/tree/main/modulos/01-nucleo/search). El botón usa el flujo local descrito abajo si se inicia sin archivo privado ni variables de servicio.

## Flujo local original

Es el botón **Buscar y verificar en Google** del normalizador web. Hace cuatro cosas:

1. Abre **Chrome** (con Playwright, no Safari).
2. Busca en Google y saca los resultados reales.
3. Le pasa esos resultados a **Claude Code con la cuenta Pro** (`claude -p`, sin API).
4. Muestra los nombres que propone como fichas ("chips"), marcando con ✓ los que de verdad aparecen en
   Google y con ⚠ los que no.

```
[Pantalla]  --POST /api/google-->  [web.py]
                                      │ 1. buscar_google(consulta)
                                      │      └─ python3 norma.py google "<consulta>"
                                      │           └─ Playwright abre Chrome → google.com/search
                                      │              → lee títulos y textos → JSON (con caché)
                                      │ 2. preguntar_agente(marca, variaciones, resultados)
                                      │      └─ claude -p "<instrucciones + resultados>"  (cuenta Pro)
                                      │           → {"candidatos": [...], "explicacion": "..."}
                                      │ 3. verificar_en_google: ¿cada candidato aparece en los resultados?
                                      ▼
[Pantalla]  <-- {candidatos: [{nombre, en_google}], explicacion, resultados}
            → fichas ✓ / ⚠ ; al tocar una, el nombre pasa al campo para aprobarlo
```

Archivos: `norma.py` (paso 1), `web.py` (pasos 2 y 3, y la ruta `/api/google`), `web/app.js` (fichas).

---

## Paso 1 — Buscar en Google con Chrome (`norma.py`)

### Abrir Chrome como una persona

Usa el Chrome instalado (`channel="chrome"`) con un **perfil propio y persistente** en
`datos/perfil-chrome`. Ahí quedan las cookies de Google aceptadas y, si quieres, tu sesión iniciada.
Esto hace que Google pida menos captchas.

```python
PERFIL_CHROME = DATOS / "perfil-chrome"

def abrir_chrome(p):
    global PlaywrightError
    from playwright.sync_api import Error as PlaywrightError
    PERFIL_CHROME.mkdir(parents=True, exist_ok=True)
    ctx = p.chromium.launch_persistent_context(
        str(PERFIL_CHROME), channel="chrome", headless=False,
        # Chrome normal, sin el aviso "controlado por software de prueba".
        ignore_default_args=["--enable-automation"],
        args=["--disable-blink-features=AutomationControlled"])
    return ctx, (ctx.pages[0] if ctx.pages else ctx.new_page())
```

Para preparar el perfil una sola vez: `python3 norma.py chrome`. Abre Chrome, aceptas las cookies o
inicias sesión, y presionas Enter.

### Sacar los resultados de la página

Este JavaScript corre dentro de la página de Google y devuelve hasta 10 resultados, cada uno con título,
URL y texto:

```python
JS_RESULTADOS = """() => {
  const out = [], vistos = new Set();
  for (const h3 of document.querySelectorAll('#search h3, #rso h3')) {
    const a = h3.closest('a');
    if (!a || !a.href || vistos.has(a.href)) continue;
    vistos.add(a.href);
    let bloque = a;
    for (let i = 0; i < 6 && bloque.parentElement; i++) {
      bloque = bloque.parentElement;
      if ((bloque.innerText || '').length > h3.innerText.length + 80) break;
    }
    out.push({titulo: h3.innerText.trim(), url: a.href,
              texto: (bloque.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 400)});
    if (out.length >= 10) break;
  }
  return out;
}"""
```

### Captcha, pausas y caché

- **Captcha:** si Google pide verificación, el programa espera hasta 10 minutos a que la resuelvas en la
  ventana de Chrome, y después sigue solo.
- **Pausas:** entre una búsqueda y otra espera entre 12 y 25 segundos al azar, para no parecer un robot.
- **Caché:** cada búsqueda queda guardada en `datos/normalizador.db`. La misma búsqueda nunca se repite.

```python
PAUSA_MIN, PAUSA_MAX = 12, 25

def hay_captcha(page):
    try:
        if "/sorry/" in page.url:
            return True
        if page.query_selector("#captcha-form, iframe[src*='recaptcha']"):
            return True
        cuerpo = plano(page.inner_text("body")[:3000]) if page.query_selector("body") else ""
        return "unusual traffic" in cuerpo or "trafico inusual" in cuerpo
    except PlaywrightError:
        return True  # la página está cambiando (por ejemplo, justo al resolver el captcha)

def esperar_captcha(page):
    if not hay_captcha(page):
        return
    print("Google pide verificación: resuélvela en la ventana de Chrome (espero hasta 10 minutos)...",
          file=sys.stderr)
    fin = time.time() + 600
    while time.time() < fin:
        page.wait_for_timeout(3000)
        if not hay_captcha(page) and hay_resultados(page):
            page.wait_for_load_state("domcontentloaded")
            return
    sys.exit("Captcha sin resolver: vuelve a intentar más tarde.")

def cmd_google(a):
    consulta = a.consulta.strip()
    c = conectar()
    guardada = c.execute("select resultados from busquedas where consulta=?", (consulta,)).fetchone()
    if guardada:                                   # caché: nunca se repite una búsqueda
        salir_json({"consulta": consulta, "desde_cache": True, "resultados": json.loads(guardada[0])})
        return
    from playwright.sync_api import sync_playwright
    esperar_turno(c)                               # pausa 12–25 s desde la búsqueda anterior
    with sync_playwright() as p:
        ctx, page = abrir_chrome(p)
        page.goto("https://www.google.com/search?hl=es&num=10&q=" + quote_plus(consulta),
                  wait_until="domcontentloaded")
        esperar_captcha(page)
        page.wait_for_timeout(1500)
        try:
            resultados = page.evaluate(JS_RESULTADOS)
        except PlaywrightError:                    # Google redirigió justo en ese momento
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(2000)
            resultados = page.evaluate(JS_RESULTADOS)
        ctx.close()
    c.execute("insert or replace into busquedas values(?,?,?)",
              (consulta, json.dumps(resultados, ensure_ascii=False), time.time()))
    c.execute("insert or replace into meta values('ultima_busqueda', ?)", (str(time.time()),))
    c.commit()
    salir_json({"consulta": consulta, "desde_cache": False, "resultados": resultados})
```

Se puede probar solo desde la Terminal:
`python3 norma.py google "HP 1010 impresora"`. Imprime el JSON con los resultados.

---

## Paso 2 — Preguntarle a Claude con la cuenta Pro (`web.py`)

No usa la API: ejecuta el programa `claude` (Claude Code) instalado en el Mac, que ya tiene la sesión
de la cuenta Pro. Con `-p` responde una vez y se cierra. Corre en una carpeta vacía
(`datos/agente`) para que no lea otras instrucciones del proyecto.

```python
def ruta_claude():
    return shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")

def buscar_google(consulta):
    """Usa la búsqueda de norma.py (Chrome con Playwright, pausas, caché y espera de captcha)."""
    r = subprocess.run([sys.executable, str(BASE / "norma.py"), "google", consulta],
                       capture_output=True, text=True, timeout=900, cwd=BASE)
    if r.returncode != 0:
        raise RuntimeError("La búsqueda en Google falló: " + (r.stderr or r.stdout)[-500:])
    return json.loads(r.stdout)["resultados"]

def preguntar_agente(marca, variaciones, resultados):
    lineas = "\n".join(f"- {r['titulo']} | {r['texto'][:250]}" for r in resultados) or "(sin resultados)"
    textos = ", ".join(f'"{v}"' for v in variaciones)
    prompt = f"""Eres un vendedor experto en impresoras, tóner y repuestos (Opine Co, Chile).
Estas son formas en que está escrita una impresora marca {marca} en nuestro sistema: {textos}.

Resultados reales de Google:
{lineas}

Tarea: di qué modelo(s) de impresora real corresponden, mirando SOLO estos resultados.
- Escribe cada nombre como lo escribe el fabricante, SIN la marca (ej: "LaserJet Pro P1102", "DCP-J100").
- Si hay más de un modelo posible, da todos.
- No inventes: cada nombre debe aparecer en los resultados de arriba.
Responde SOLO con JSON, sin texto antes ni después:
{{"candidatos": ["nombre 1", "nombre 2"], "explicacion": "una frase corta"}}"""
    carpeta = DATOS / "agente"   # carpeta neutra: así el agente no lee las instrucciones de norma.py
    carpeta.mkdir(exist_ok=True)
    r = subprocess.run([ruta_claude(), "-p", prompt, "--model", "sonnet", "--output-format", "text"],
                       capture_output=True, text=True, timeout=300, cwd=carpeta)
    if r.returncode != 0:
        raise RuntimeError("El agente (claude -p) falló: " + (r.stderr or r.stdout)[-500:])
    texto = r.stdout.strip()
    inicio, fin = texto.find("{"), texto.rfind("}")
    datos = json.loads(texto[inicio:fin + 1])
    return datos.get("candidatos") or [], datos.get("explicacion", "")
```

---

## Paso 3 — Anti-alucinación: verificar contra Google (`web.py`)

El código, no la IA, revisa que cada nombre propuesto aparezca en los resultados reales. Para comparar
quita espacios, guiones y mayúsculas: `"LaserJet-1010"` y `"laserjet 1010"` cuentan como iguales.

```python
def compacto(texto):                      # en norma.py
    return re.sub(r"[^A-Z0-9]", "", (texto or "").upper())

def verificar_en_google(g, consulta=None):
    clave = g["clave"]
    variaciones = [v["texto"] for v in g["variaciones"]]
    consulta = consulta or f"{g['marca']} {variaciones[0] if variaciones else clave.split('|')[1]} impresora"
    resultados = buscar_google(consulta)
    candidatos, explicacion = preguntar_agente(g["marca"], variaciones, resultados)
    todo = norma.compacto(" ".join(r["titulo"] + " " + r["texto"] for r in resultados))
    revisados = [{"nombre": sin_espacios_sobrantes(n), "en_google": norma.compacto(n) in todo}
                 for n in candidatos if sin_espacios_sobrantes(n)]
    return {"consulta": consulta, "candidatos": revisados, "explicacion": explicacion,
            "resultados": [{"titulo": r["titulo"], "texto": r["texto"][:200]} for r in resultados]}
```

La ruta de la página es `POST /api/google` con `{clave, consulta}`. Corre fuera del candado de la
base, porque tarda entre 30 y 90 segundos.

---

## Paso 4 — Las fichas en pantalla (`web/app.js`)

```js
const buscarGoogle = async () => {
  setBuscando(true); setError(""); setGoogle(null);
  try {
    const r = await api("/api/google", { clave, consulta });
    setGoogle(r);
    setNombre(r.candidatos.map((c) => c.nombre).join(", "));
  } catch (e) { setError(e.message); }
  setBuscando(false);
};

// fichas: ✓ aparece en Google · ⚠ revísalo. Al tocar una, el nombre pasa al campo para aprobarlo.
${google.candidatos.map((c) => html`
  <span class=${"chip " + (c.en_google ? "ok" : "dudoso")} onClick=${() => setNombre(c.nombre)}>
    ${c.en_google ? "✓ " : "⚠ "}${c.nombre}</span>`)}
<details><summary>Resultados de Google (${google.resultados.length})</summary>
  <ol>${google.resultados.map((r) => html`<li><b>${r.titulo}</b> — ${r.texto}</li>`)}</ol></details>
```

---

## Requisitos para que funcione

- Mac con **Google Chrome**, **Claude Code** con sesión iniciada (`claude`) y Python con Playwright en
  `.venv` (ver `README.md`, "Instalación").
- **Sin** la variable `ANTHROPIC_API_KEY`. Si existe, `claude` usa la API y cobra aparte.
- Una búsqueda a la vez, con pausas de 12 a 25 segundos entre búsquedas.

---

## Usarlo para las vendedoras y para la página web

Esta versión sirve para **una persona en su Mac**. Para vendedoras o clientes hay que cambiar tres
piezas:

| Pieza | Hoy (uso interno, una persona) | Vendedoras / página web |
|---|---|---|
| IA | `claude -p` con la cuenta Pro de Sebastián | **API de Claude** con una API key de la empresa. La suscripción es personal: no está pensada para que la usen otras personas ni clientes, y además se corta con su límite. |
| Búsqueda | Chrome abierto en el Mac leyendo la página de Google | Un **servicio de búsqueda con API**, o la herramienta de búsqueda web de la API de Claude. Leer Google con un navegador automatizado no aguanta muchas búsquedas: pide captchas, se bloquea y va contra sus condiciones de uso. |
| Dónde corre | Mac de Sebastián, `127.0.0.1` | Un servidor, por ejemplo el de `opineco-server` o Supabase Edge Functions, con la API key guardada como secreto y nunca en el código. |

Lo que sí se puede reutilizar tal cual:
- La idea de **"solo lo que aparece en los resultados reales"**.
- La verificación `compacto(...) in todo`.
- El prompt que pide JSON.
- Las fichas ✓ / ⚠.

Para la web, la búsqueda por impresora (por ejemplo "rodillo HP 10 10") **no necesita IA ni Google en
cada visita**. Basta con buscar en la tabla COMPATIBILITY, en las columnas `Printer` e
`ImpresoraNormalizada`. La IA queda para lo que no se encuentra.

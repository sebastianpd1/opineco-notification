#!/usr/bin/env python3
"""Normalizador web — página para normalizar impresoras a mano, grupo por grupo.

Uso:  python3 web.py            → abre http://127.0.0.1:8765 (o el siguiente puerto libre)
      python3 web.py --reimportar   → vuelve a cargar los CSV de datos/ (borra lo normalizado en la web)

Fuente de las listas: FileMaker por XML si existe datos/filemaker.env (cada fila con su record-id, y lo que
normalizas se escribe en la tabla madre); si no, los CSV datos/inventario.csv, normalizada.csv y
compatibility.csv.
Regla: los SKU con filas en la normalizada usan esas; los SKU sin normalizada usan COMPATIBILITY.
Grupos: marca del SKU según INVENTARIO + todos los números del texto. Cada registro es una fila tal cual;
lo único que se limpia son espacios y saltos de línea sobrantes. No se adivina nada.
"""
import csv
import json
import re
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import filemaker
import norma  # reutiliza lectura de CSV y la búsqueda en Google

BASE = Path(__file__).resolve().parent
DATOS = BASE / "datos"
DB = DATOS / "web.db"
PAGINA = BASE / "web"
PUERTO = 8765
ALGORITMO = "literal-2"  # si cambia y no hay nada normalizado, los CSV se recargan solos al abrir
LOCK = threading.Lock()

ESQUEMA = """
create table if not exists filas(
  id integer primary key,
  sku text, origen text, fm_id text, marca_item text,
  marca text,                         -- marca del SKU según INVENTARIO (la de la tabla si no está)
  texto text,                         -- impresora tal como venía, sin espacios/saltos sobrantes
  clave text,                         -- MARCA|números: la búsqueda "solo números + marca"
  estado text default 'PENDIENTE',    -- PENDIENTE o COMPLETADO
  nombre text,                        -- nombre normalizado elegido
  como text,                          -- auto (todas iguales) / manual / google
  accion integer);                    -- acción que lo completó (para deshacer)
create index if not exists ix_sku on filas(estado, sku, texto);
create index if not exists ix_clave on filas(clave, estado);
create table if not exists acciones(id integer primary key, fecha real, tipo text, detalle text);
"""


def conectar():
    DATOS.mkdir(exist_ok=True)
    c = sqlite3.connect(DB, check_same_thread=False, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(ESQUEMA)
    existentes = {r[1] for r in c.execute("pragma table_info(filas)")}
    # FileMaker: record-id, último valor escrito en Impresora/Printer, error, último valor escrito en ImpresoraNormalizada
    for col in ("fm_recid", "fm_valor", "fm_error", "fm_norm"):
        if col not in existentes:
            c.execute(f"alter table filas add column {col} text")
    c.commit()
    return c


# Estado compartido con la página: FileMaker (salud) y la carga en curso.
ESTADO = {"fm": {"ok": None, "detalle": "Revisando…", "fecha": None},
          "carga": {"activa": False, "mensaje": "", "error": None},
          "unir": {}}

# Qué debe tener FileMaker en cada fila:
# - Impresora / Printer: siempre el texto original. Solo se reescribe si antes el programa le puso otra cosa.
# - ImpresoraNormalizada: el nombre normalizado si está completado (manual, Google o automático); vacío si se
#   reabrió/deshizo después de haberlo escrito.
DESEADO_NORM = "(case when estado='COMPLETADO' then nombre when fm_norm is not null then '' end)"
FALTA_ORIGINAL = "(fm_valor is not null and fm_valor is not texto)"
FALTA_NORM = f"({DESEADO_NORM} is not null and fm_norm is not {DESEADO_NORM})"
POR_ENVIAR = f"fm_recid is not null and fm_error is null and ({FALTA_ORIGINAL} or {FALTA_NORM})"


# ------------------------------------------------------------------ reglas (literales, sin adivinar)

def sin_espacios_sobrantes(texto):
    """Lo ÚNICO que se limpia: espacios y saltos de línea repetidos o en los bordes."""
    return re.sub(r"\s+", " ", texto or "").strip()


def clave(marca, texto):
    """Búsqueda = marca del SKU en el INVENTARIO + todos los números del texto (P1102 → HP|1102)."""
    return f"{marca}|{re.sub(r'[^0-9]', '', texto)}"


# ------------------------------------------------------------------ carga de los CSV

def importar(c):
    archivos = {k: DATOS / f"{k}.csv" for k in ("inventario", "normalizada", "compatibility")}
    faltan = [str(p) for p in archivos.values() if not p.exists()]
    if faltan:
        sys.exit("Faltan archivos: " + ", ".join(faltan))
    inventario = {norma.celda(f, 0): norma.celda(f, 2) for f in norma.leer_csv(archivos["inventario"])}

    filas_norm = norma.leer_csv(archivos["normalizada"])
    col = norma.detectar_columnas_normalizada(filas_norm)
    normalizada = [f for f in filas_norm if norma.celda(f, col["sku"]) and norma.celda(f, col["impresora"])]
    con_normalizada = {norma.celda(f, col["sku"]) for f in normalizada}

    def agregar(sku, origen, fm_id, marca_tabla, texto):
        # Cada registro es una fila, tal cual (solo sin espacios/saltos sobrantes).
        # Marca = la del INVENTARIO para ese SKU; si el SKU no está en el inventario, la de la tabla.
        texto = sin_espacios_sobrantes(texto)
        if not texto:
            return
        marca = (inventario.get(sku) or marca_tabla or "SIN MARCA").strip().upper()
        c.execute("insert into filas(sku, origen, fm_id, marca_item, marca, texto, clave) values(?,?,?,?,?,?,?)",
                  (sku, origen, fm_id, marca_tabla, marca, texto, clave(marca, texto)))

    c.execute("delete from filas")
    c.execute("delete from acciones")
    for f in normalizada:
        agregar(norma.celda(f, col["sku"]), "NORMALIZADA", "", norma.celda(f, col["marca"]),
                f[col["impresora"]])
    for f in norma.leer_csv(archivos["compatibility"]):
        sku = norma.celda(f, 1)
        if not sku or sku in con_normalizada:
            continue
        agregar(sku, "COMPATIBILITY", norma.celda(f, 0), norma.celda(f, 2), f[3] if len(f) > 3 else "")
    c.commit()
    total = c.execute("select count(*) from filas").fetchone()[0]
    print(f"Cargados {total} registros ({len(con_normalizada)} SKU desde la normalizada; el resto desde COMPATIBILITY).")
    r = loop_automatico(c)
    print(f"Completados solos (todas iguales): {r['grupos_completados']} grupos, {r['registros_completados']} registros.")


# ------------------------------------------------------------------ lógica

def igual(texto):
    """Dos textos son la misma variación solo si son idénticos después de limpiar espacios/saltos."""
    return sin_espacios_sobrantes(texto)


def nueva_accion(c, tipo, detalle):
    return c.execute("insert into acciones(fecha, tipo, detalle) values(?,?,?)",
                     (time.time(), tipo, json.dumps(detalle, ensure_ascii=False))).lastrowid


def completar_si_queda_una(c, clave, accion=None):
    """Si lo pendiente del grupo es una sola variación (todas idénticas salvo espacios/saltos), la completa
    tal cual ("auto"). No toca lo que reabriste a mano. Devuelve (registros, texto)."""
    textos = [r[0] for r in c.execute("select texto from filas where clave=? and estado='PENDIENTE'", (clave,))]
    if not textos or len({igual(t) for t in textos}) != 1:
        return 0, None
    if c.execute("select 1 from filas where clave=? and estado='PENDIENTE' and como='reabierto' limit 1",
                 (clave,)).fetchone():
        return 0, None
    nombre = max(set(textos), key=textos.count)
    # si el grupo ya trae nombres normalizados desde FileMaker y este está escrito distinto, lo revisas tú
    ya = {r[0] for r in c.execute("select distinct nombre from filas where clave=? and estado='COMPLETADO'"
                                  " and como='filemaker'", (clave,))}
    if ya and nombre not in ya:
        return 0, None
    n = c.execute("update filas set estado='COMPLETADO', nombre=?, como='auto', accion=?"
                  " where clave=? and estado='PENDIENTE'", (nombre, accion, clave)).rowcount
    return n, nombre


def loop_automatico(c):
    """Corre al cargar los datos y al abrir. Recorre los grupos (marca + números): si lo pendiente del grupo
    es una sola variación (solo cambian espacios/saltos de línea), la completa con ese nombre ("auto") y
    pasa a la pestaña Completados. No es una acción para Deshacer; se corrige con Reabrir (y lo
    reabierto no se vuelve a completar solo)."""
    grupos = completados = filas = 0
    for (clave,) in c.execute("select distinct clave from filas where estado='PENDIENTE'").fetchall():
        grupos += 1
        n, _ = completar_si_queda_una(c, clave)
        if n:
            filas += n
            completados += 1
    c.commit()
    return {"grupos_revisados": grupos, "grupos_completados": completados, "registros_completados": filas}


def resumen(c):
    est = {r[0]: r[1] for r in c.execute("select estado, count(*) from filas group by estado")}
    grupos = c.execute("select count(distinct clave) from filas where estado='PENDIENTE'").fetchone()[0]
    return {"pendientes": est.get("PENDIENTE", 0), "completados": est.get("COMPLETADO", 0),
            "grupos_pendientes": grupos,
            "puede_deshacer": c.execute("select count(*) from acciones").fetchone()[0] > 0}


def lista(c, q, offset, limite, estado="PENDIENTE"):
    sql, args = "from filas where estado=?", [estado]
    if q:
        sql += " and (sku like ? or texto like ? or nombre like ?)"
        args += [f"%{q}%", f"%{q}%", f"%{q}%"]
    total = c.execute("select count(*) " + sql, args).fetchone()[0]
    filas = [dict(r) for r in c.execute(
        "select id, sku, texto, marca, clave, origen, nombre, como, fm_recid, fm_valor, fm_error, fm_norm " + sql +
        # completados: lo último que hiciste arriba (por acción, la más nueva primero); los automáticos al final
        (" order by accion is null, accion desc, sku, texto" if estado == "COMPLETADO" else " order by sku, texto") +
        " limit ? offset ?",
        args + [limite, offset])]
    return {"total": total, "filas": filas}


def grupo(c, clave):
    variaciones = {}
    for r in c.execute("select texto, sku, origen from filas where clave=? and estado='PENDIENTE'", (clave,)):
        v = variaciones.setdefault(igual(r["texto"]), {"textos": {}, "skus": set(), "origenes": set()})
        v["textos"][r["texto"]] = v["textos"].get(r["texto"], 0) + 1
        v["skus"].add(r["sku"])
        v["origenes"].add(r["origen"])
    salida = []
    for llave, v in variaciones.items():
        n = sum(v["textos"].values())
        salida.append({"llave": llave, "texto": max(v["textos"], key=v["textos"].get), "cantidad": n,
                       "skus": sorted(v["skus"])[:8], "total_skus": len(v["skus"]), "origenes": sorted(v["origenes"])})
    salida.sort(key=lambda x: -x["cantidad"])
    ya = [r[0] for r in c.execute("select distinct nombre from filas where clave=? and estado='COMPLETADO'", (clave,))]
    marca = clave.split("|", 1)[0]
    return {"clave": clave, "marca": marca, "variaciones": salida, "ya_normalizados": ya}


def normalizar(c, clave, llaves, nombre, como, completar_resto=True):
    nombre = sin_espacios_sobrantes(nombre)
    if not nombre:
        raise ValueError("El nombre está vacío.")
    if "," in nombre:
        raise ValueError("Deja un solo nombre (sin comas) antes de normalizar.")
    accion = nueva_accion(c, "normalizar", {"clave": clave, "nombre": nombre})
    n, textos = 0, set()
    for r in c.execute("select id, texto from filas where clave=? and estado='PENDIENTE'", (clave,)).fetchall():
        if igual(r["texto"]) in llaves:
            n += c.execute("update filas set estado='COMPLETADO', nombre=?, como=?, accion=? where id=?",
                           (nombre, como, accion, r["id"])).rowcount
            textos.add(r["texto"])
    # si en el grupo queda una sola variación idéntica, se completa sola en la misma acción (Deshacer revierte ambas)
    # (no con "Editar grupo": ahí solo se toca esa línea)
    extra, extra_texto = completar_si_queda_una(c, clave, accion) if completar_resto else (0, None)
    c.execute("update acciones set detalle=? where id=?",
              (json.dumps({"clave": clave, "nombre": nombre, "registros": n}, ensure_ascii=False), accion))
    c.commit()
    # tal_cual: se completó con su mismo texto (no se cambió el nombre)
    return {"registros": n, "nombre": nombre, "accion": accion, "tal_cual": textos == {nombre},
            "textos": sorted(textos), "extra": extra, "extra_texto": extra_texto}


def reabrir(c, clave, texto=None):
    """Devuelve a pendientes lo completado de esa impresora (clave + texto); sin texto, todo el grupo."""
    # como='reabierto': el loop automático no lo vuelve a completar solo
    sql, args = "update filas set estado='PENDIENTE', nombre=null, como='reabierto', accion=null" \
                " where clave=? and estado='COMPLETADO'", [clave]
    if texto is not None:
        sql += " and texto=?"
        args.append(texto)
    n = c.execute(sql, args).rowcount
    c.commit()
    return {"mensaje": f"{n} registros vuelven a pendientes", "registros": n}


def deshacer(c, accion=None):
    """Deshace una acción concreta (la de la burbuja) o, sin indicarla, la última."""
    if accion:
        ultima = c.execute("select id, tipo, detalle from acciones where id=?", (accion,)).fetchone()
        if not ultima:
            return {"mensaje": "Esa acción ya se había deshecho."}
    else:
        ultima = c.execute("select id, tipo, detalle from acciones order by id desc limit 1").fetchone()
    if not ultima:
        return {"mensaje": "No hay nada que deshacer."}
    n = c.execute("update filas set estado='PENDIENTE', nombre=null, como=null, accion=null where accion=?",
                  (ultima["id"],)).rowcount
    c.execute("delete from acciones where id=?", (ultima["id"],))
    c.commit()
    return {"mensaje": f"Deshecho ({ultima['tipo']}): {n} registros vuelven a pendientes."}


def exportar(c):
    salida = DATOS / "salida"
    salida.mkdir(exist_ok=True)
    ruta = salida / "normalizados_web.csv"
    import csv
    cur = c.execute("select sku, origen, fm_id, texto, marca, nombre, como from filas"
                    " where estado='COMPLETADO' order by sku, texto")
    filas = cur.fetchall()
    with open(ruta, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([d[0] for d in cur.description])
        w.writerows(filas)
    return {"archivo": str(ruta), "registros": len(filas)}


# ------------------------------------------------------------------ FileMaker: carga y envío

def una_tabla(c):
    fila = c.execute("select v from meta where k='una_tabla'").fetchone()
    return bool(fila and fila[0] == "1")


def cargar_desde_filemaker(c):
    """Trae las 3 tablas por XML (cada fila con su record-id) y reemplaza la lista CONSERVANDO el avance:
    - filas que ya venían de FileMaker: se reconocen por record-id y quedan igual (estado, nombre, texto);
    - lo normalizado a mano cuando la lista venía de CSV se traspasa por SKU + origen + texto.
    Antes de tocar nada guarda un respaldo."""
    cfg = filemaker.config()
    carga = ESTADO["carga"]
    carga.update(activa=True, error=None, mensaje="Conectando con FileMaker…")
    try:
        def progreso(layout, n, total):
            carga["mensaje"] = f"Leyendo {layout}: {n:,} de {total:,}".replace(",", ".")
        inv = filemaker.traer_todo(cfg["FM_LAYOUT_INVENTARIO"],
                                   [cfg["FM_CAMPO_INVENTARIO_ITEM"], cfg["FM_CAMPO_INVENTARIO_MARCA"]], progreso)
        sola = una_tabla(c)  # después de "Unir tablas" todo vive en COMPATIBILITY
        norm = [] if sola else filemaker.traer_todo(
            cfg["FM_LAYOUT_NORMALIZADA"], [cfg["FM_CAMPO_NORMALIZADA_SKU"], cfg["FM_CAMPO_NORMALIZADA_MARCA"],
                                           cfg["FM_CAMPO_NORMALIZADA_IMPRESORA"]], progreso)
        campo_norm = cfg["FM_CAMPO_COMPATIBILITY_DESTINO"]
        comp = filemaker.traer_todo(cfg["FM_LAYOUT_COMPATIBILITY"],
                                    [cfg["FM_CAMPO_COMPATIBILITY_ID"], cfg["FM_CAMPO_COMPATIBILITY_SKU"],
                                     cfg["FM_CAMPO_COMPATIBILITY_MARCA"], cfg["FM_CAMPO_COMPATIBILITY_IMPRESORA"]]
                                    + ([campo_norm] if sola else []), progreso)
        inventario = {r.get(cfg["FM_CAMPO_INVENTARIO_ITEM"], "").strip(): r.get(cfg["FM_CAMPO_INVENTARIO_MARCA"], "")
                      for r in inv}
        nuevas = []

        def agregar(r, origen, campo_sku, campo_marca, campo_imp, fm_id=""):
            sku = r.get(campo_sku, "").strip()
            texto = sin_espacios_sobrantes(r.get(campo_imp, ""))
            if not sku or not texto:
                return
            marca_tabla = r.get(campo_marca, "").strip()
            marca = (inventario.get(sku) or marca_tabla or "SIN MARCA").strip().upper()
            nuevas.append({"sku": sku, "origen": origen, "fm_id": fm_id, "marca_item": marca_tabla, "marca": marca,
                           "texto": texto, "fm_recid": r["_recid"],
                           "ya_normalizada": sin_espacios_sobrantes(r.get(campo_norm, "")) if sola else ""})

        for r in norm:
            agregar(r, "NORMALIZADA", cfg["FM_CAMPO_NORMALIZADA_SKU"], cfg["FM_CAMPO_NORMALIZADA_MARCA"],
                    cfg["FM_CAMPO_NORMALIZADA_IMPRESORA"])
        con_normalizada = {n["sku"] for n in nuevas}
        for r in comp:
            if r.get(cfg["FM_CAMPO_COMPATIBILITY_SKU"], "").strip() in con_normalizada:
                continue
            agregar(r, "COMPATIBILITY", cfg["FM_CAMPO_COMPATIBILITY_SKU"], cfg["FM_CAMPO_COMPATIBILITY_MARCA"],
                    cfg["FM_CAMPO_COMPATIBILITY_IMPRESORA"], r.get(cfg["FM_CAMPO_COMPATIBILITY_ID"], ""))

        carga["mensaje"] = "Guardando y conservando el avance…"
        with LOCK:
            respaldar("antes-de-cargar-filemaker")
            viejas = [dict(v) for v in c.execute("select * from filas")]
            por_recid = {(v["origen"], v["fm_recid"]): v for v in viejas if v["fm_recid"]}
            sin_recid = {}
            for v in viejas:
                if not v["fm_recid"] and v["estado"] == "COMPLETADO" and v["como"] in ("manual", "google"):
                    sin_recid.setdefault((v["sku"], v["origen"], v["texto"]), []).append(v)
            c.execute("delete from filas")
            for n in nuevas:
                v = por_recid.get((n["origen"], n["fm_recid"]))
                if v:  # ya conocido: se mantiene tal cual (su texto original, estado y lo enviado)
                    datos = {k: v[k] for k in ("texto", "estado", "nombre", "como", "accion", "fm_valor", "fm_error", "fm_norm")}
                else:
                    datos = {"texto": n["texto"], "estado": "PENDIENTE", "nombre": None, "como": None,
                             "accion": None, "fm_valor": None, "fm_error": None, "fm_norm": None}
                    previos = sin_recid.get((n["sku"], n["origen"], n["texto"]))
                    if n["ya_normalizada"]:  # ya viene normalizada desde FileMaker (p. ej. creada al unir tablas)
                        datos.update(estado="COMPLETADO", nombre=n["ya_normalizada"], como="filemaker",
                                     fm_norm=n["ya_normalizada"])
                    elif previos:  # normalizado a mano cuando la lista venía de CSV
                        p = previos.pop()
                        datos.update(estado="COMPLETADO", nombre=p["nombre"], como=p["como"], accion=p["accion"])
                c.execute("insert into filas(sku, origen, fm_id, marca_item, marca, texto, clave, estado, nombre, como,"
                          " accion, fm_recid, fm_valor, fm_error, fm_norm) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (n["sku"], n["origen"], n["fm_id"], n["marca_item"], n["marca"], datos["texto"],
                           clave(n["marca"], datos["texto"]), datos["estado"], datos["nombre"], datos["como"],
                           datos["accion"], n["fm_recid"], datos["fm_valor"], datos["fm_error"], datos["fm_norm"]))
            c.commit()
            r = loop_automatico(c)
        carga["mensaje"] = (f"Cargados {len(nuevas):,} registros desde FileMaker; "
                            f"{r['grupos_completados']:,} grupos idénticos completados solos.").replace(",", ".")
    except Exception as e:
        carga["error"] = str(e)
        carga["mensaje"] = "No se pudo cargar desde FileMaker (la lista anterior sigue igual)."
    finally:
        carga["activa"] = False
        SINCRONIZADOR.forzar = True  # vuelve a revisar los campos de FileMaker con la lista nueva


# ------------------------------------------------------------------ Unir tablas
# Merge de COMPATIBILIDADNORMALIZADA dentro de COMPATIBILITY, para quedar con una sola tabla.
# Por cada registro de la normalizada (con su texto original y su nombre normalizado):
# - si en COMPATIBILITY ya existe ese SKU con esa impresora (mismo texto original o el nombre normalizado,
#   sin contar espacios/saltos de línea): no se crea nada; si su ImpresoraNormalizada está vacía, se completa;
# - si no existe: se crea en COMPATIBILITY (SKU, marca, impresora original, ImpresoraNormalizada).
# No se borra nada. Repetirlo no duplica: vuelve a leer COMPATIBILITY y lo ya creado cuenta como existente.

def revisar_union(c):
    unir = ESTADO["unir"]
    unir.clear()
    unir.update(estado="revisando", mensaje="Leyendo COMPATIBILITY en FileMaker…")
    try:
        cfg = filemaker.config()
        lay = cfg["FM_LAYOUT_COMPATIBILITY"]
        c_sku, c_marca, c_imp, c_norm = (cfg["FM_CAMPO_COMPATIBILITY_SKU"], cfg["FM_CAMPO_COMPATIBILITY_MARCA"],
                                         cfg["FM_CAMPO_COMPATIBILITY_IMPRESORA"], cfg["FM_CAMPO_COMPATIBILITY_DESTINO"])

        def progreso(layout, n, total):
            unir["mensaje"] = f"Leyendo {layout}: {n:,} de {total:,}".replace(",", ".")
        comp = filemaker.traer_todo(lay, [c_sku, c_marca, c_imp, c_norm], progreso)
        existentes = {}
        for r in comp:
            llave = (r.get(c_sku, "").strip(), igual(r.get(c_imp, "")))
            existentes.setdefault(llave, r)
        with LOCK:
            norm = [dict(f) for f in c.execute("select sku, marca_item, marca, texto, estado, nombre from filas"
                                               " where origen='NORMALIZADA' order by sku, texto")]
        if not norm:
            raise ValueError("No hay registros de COMPATIBILIDADNORMALIZADA en el normalizador.")
        crear, completar, ya, repetidas, sin_nombre = [], {}, 0, 0, 0
        creadas = set()
        for f in norm:
            nombre = f["nombre"] if f["estado"] == "COMPLETADO" else ""
            sin_nombre += not nombre
            llaves = [(f["sku"], igual(f["texto"]))] + ([(f["sku"], igual(nombre))] if nombre else [])
            r = next((existentes[k] for k in llaves if k in existentes), None)
            if r:
                if nombre and not r.get(c_norm, "").strip() and r["_recid"] not in completar:
                    completar[r["_recid"]] = nombre
                else:
                    ya += 1
            elif llaves[0] in creadas:
                repetidas += 1  # la normalizada traía dos veces el mismo SKU con la misma impresora
            else:
                creadas.add(llaves[0])
                crear.append({c_sku: f["sku"], c_marca: f["marca_item"] or f["marca"], c_imp: f["texto"],
                              c_norm: nombre})
        unir.update(estado="listo", mensaje="", crear=len(crear), completar=len(completar), ya=ya,
                    repetidas=repetidas, sin_nombre=sin_nombre, total=len(norm),
                    plan={"layout": lay, "campo_norm": c_norm, "campo_sku": c_sku, "campo_imp": c_imp,
                          "crear": crear, "completar": completar})
    except Exception as e:
        unir.update(estado="error", mensaje=str(e))


def ejecutar_union(c):
    """Escribe el plan en FileMaker con varios envíos a la vez. Si FileMaker no responde (corte de red,
    Mac dormido, 200 vacío) espera y reintenta el mismo registro: no se rinde por un corte. Un registro
    que FileMaker rechaza (con número de error) se anota y se sigue con el resto.
    Todo queda en datos/unir.log para poder revisar qué pasó."""
    unir = ESTADO["unir"]
    plan = unir.get("plan")
    if not plan:
        return
    unir.update(estado="uniendo", ejecutando=True)
    lay, c_norm = plan["layout"], plan["campo_norm"]
    tareas = ([("completar", recid, {c_norm: nombre}) for recid, nombre in plan["completar"].items()]
              + [("crear", None, campos) for campos in plan["crear"]])
    total = len(tareas)
    cuenta = {"hechos": 0, "errores": []}
    candado = threading.Lock()
    archivo_log = DATOS / "unir.log"

    def log(texto):
        linea = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {texto}"
        print(linea, flush=True)
        with candado, open(archivo_log, "a", encoding="utf-8") as f:
            f.write(linea + "\n")

    c_sku, c_imp = plan["campo_sku"], plan["campo_imp"]

    def ya_creado(campos):
        """Tras un corte al crear: ¿FileMaker alcanzó a crearlo? (así el reintento no duplica)."""
        for r in filemaker.buscar(lay, c_sku, campos[c_sku]):
            if r.get(c_sku, "").strip() == campos[c_sku] and igual(r.get(c_imp, "")) == igual(campos[c_imp]):
                return True
        return False

    def una(tarea):
        tipo, recid, campos = tarea
        cayo_desde, intentos = None, 0
        while True:
            try:
                if tipo == "crear" and intentos and ya_creado(campos):
                    break
                if tipo == "completar":
                    filemaker.editar(lay, recid, campos)
                else:
                    filemaker.crear(lay, campos)
                break
            except filemaker.FMCaido as e:
                cayo_desde = cayo_desde or time.time()
                if time.time() - cayo_desde > 6 * 3600:
                    raise
                espera = (2, 5, 10, 20)[min(intentos, 3)]
                intentos += 1
                unir["mensaje"] = (f"FileMaker no responde ({e}); reintentando sola… "
                                   f"Van {cuenta['hechos']:,} de {total:,}").replace(",", ".")
                log(f"sin respuesta: {e}; reintento en {espera} s")
                time.sleep(espera)
            except Exception as e:  # FileMaker rechazó este registro: se anota y se sigue
                with candado:
                    cuenta["errores"].append((tipo, recid, campos, str(e)))
                log(f"rechazado ({tipo} {recid or campos}): {e}")
                break
        with candado:
            cuenta["hechos"] += 1
            n = cuenta["hechos"]
        unir["mensaje"] = f"Uniendo tablas: {n:,} de {total:,}".replace(",", ".")
        if n % 500 == 0:
            log(f"van {n} de {total}")

    try:
        respaldar("antes-de-unir-tablas")
        log(f"empieza: {len(plan['completar'])} por completar, {len(plan['crear'])} por crear")
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=int(filemaker.config().get("FM_ENVIOS_A_LA_VEZ", "4"))) as grupo_hilos:
            list(grupo_hilos.map(una, tareas))
        errores = cuenta["errores"]
        unir.pop("plan", None)
        if errores:
            with open(DATOS / "unir-errores.csv", "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["tipo", "record_id", "campos", "error"])
                for tipo, recid, campos, err in errores:
                    w.writerow([tipo, recid or "", json.dumps(campos, ensure_ascii=False), err])
            unir.update(estado="error", ejecutando=False,
                        mensaje=(f"Terminó: {total - len(errores):,} escritos, {len(errores):,} rechazados por "
                                 f"FileMaker ({errores[0][3]}). Detalle en datos/unir-errores.csv").replace(",", "."))
            log(unir["mensaje"])
            return
        with LOCK:
            c.execute("insert or replace into meta values('una_tabla', '1')")
            c.commit()
        unir.update(estado="hecho", ejecutando=False,
                    mensaje=f"Listo: {total:,} registros escritos en COMPATIBILITY. Ahora se recarga solo desde ahí."
                    .replace(",", "."))
        log(unir["mensaje"])
        ESTADO["carga"]["activa"] = True
        cargar_desde_filemaker(c)
    except Exception as e:
        unir.update(estado="error", ejecutando=False,
                    mensaje=(f"Se cortó después de {cuenta['hechos']:,} de {total:,} ({e}). Vuelve a apretar "
                             "Unir tablas: lo ya hecho no se repite.").replace(",", "."))
        log(unir["mensaje"])
        unir.pop("plan", None)


def lanzar_carga(c):
    if not ESTADO["carga"]["activa"]:
        ESTADO["carga"]["activa"] = True
        threading.Thread(target=cargar_desde_filemaker, args=(c,), daemon=True).start()


class Sincronizador(threading.Thread):
    """En segundo plano: revisa la salud de FileMaker y escribe lo normalizado en la tabla madre,
    directo por record-id. Si FileMaker está caído, lo pendiente espera y se envía cuando vuelve."""
    def __init__(self):
        super().__init__(daemon=True)
        self.forzar = True

    def campos(self, cfg, c):
        """Por origen: (layout, campo original, campo destino o None si falta en el layout).
        Si falta en un layout, ese layout no recibe lo normalizado (el otro sí) y la página lo avisa."""
        salida, faltan = {}, []
        origenes = [("COMPATIBILITY", "FM_LAYOUT_COMPATIBILITY", "FM_CAMPO_COMPATIBILITY_IMPRESORA",
                     "FM_CAMPO_COMPATIBILITY_DESTINO")]
        with LOCK:
            hay_norm = c.execute("select 1 from filas where origen='NORMALIZADA' limit 1").fetchone()
        if hay_norm:
            origenes.insert(0, ("NORMALIZADA", "FM_LAYOUT_NORMALIZADA", "FM_CAMPO_NORMALIZADA_IMPRESORA",
                                "FM_CAMPO_NORMALIZADA_DESTINO"))
        for origen, lay, orig, dest in origenes:
            existentes = filemaker.campos_del_layout(cfg[lay])
            if cfg[dest].lower() not in existentes:
                faltan.append(f"{cfg[dest]} en el layout {cfg[lay]}")
            salida[origen] = (cfg[lay], cfg[orig], existentes.get(cfg[dest].lower()))
        ESTADO["destino"] = ("Falta el campo " + " y ".join(faltan) +
                             " (ese layout no se toca; usa Unir tablas)") if faltan else None
        # qué filas se pueden enviar: un layout sin el campo destino no se toca para nada
        # (COMPATIBILIDADNORMALIZADA queda como está; lo suyo pasa a COMPATIBILITY con Unir tablas)
        partes = [f"origen='{o}'" for o, d in salida.items() if d[2]]
        ESTADO["envio"] = (f"fm_recid is not null and fm_error is null and ({' or '.join(partes)})"
                           f" and ({FALTA_ORIGINAL} or {FALTA_NORM})") if partes else "0"
        return salida

    def run(self):
        c = conectar()
        ultimo = 0
        cfg = filemaker.config()
        destino = None
        while True:
            espera = 60 if ESTADO["fm"].get("ok") else 20
            if self.forzar or time.time() - ultimo > espera:
                ESTADO["fm"] = filemaker.estado()
                ultimo, self.forzar = time.time(), False
                if ESTADO["fm"].get("ok"):
                    try:
                        destino = self.campos(cfg, c)
                    except filemaker.FMCaido as e:
                        ESTADO["fm"] = {"ok": False, "detalle": str(e), "fecha": time.time()}
            trabajo = False
            if destino and ESTADO["fm"].get("ok") and not ESTADO["carga"]["activa"] and not ESTADO["unir"].get("ejecutando"):
                with LOCK:
                    filas = c.execute(f"select id, origen, fm_recid, texto, {FALTA_ORIGINAL} as falta_original,"
                                      f" {FALTA_NORM} as falta_norm, {DESEADO_NORM} as norm"
                                      f" from filas where {ESTADO['envio']} limit 25").fetchall()
                for f in filas:
                    trabajo = True
                    if f["origen"] not in destino:
                        continue
                    layout, campo_original, campo_norm = destino[f["origen"]]
                    if not campo_norm:
                        continue
                    campos = {}
                    if f["falta_original"]:
                        campos[campo_original] = f["texto"]  # devuelve el texto original
                    if f["falta_norm"]:
                        campos[campo_norm] = f["norm"]
                    try:
                        filemaker.editar(layout, f["fm_recid"], campos)
                        with LOCK:
                            if f["falta_original"]:
                                c.execute("update filas set fm_valor=texto where id=?", (f["id"],))
                            if f["falta_norm"]:
                                c.execute("update filas set fm_norm=? where id=?", (f["norm"], f["id"]))
                            c.execute("update filas set fm_error=null where id=?", (f["id"],))
                            c.commit()
                    except filemaker.FMCaido as e:
                        ESTADO["fm"] = {"ok": False, "detalle": str(e), "fecha": time.time()}
                        ultimo = time.time()
                        break
                    except Exception as e:
                        with LOCK:
                            c.execute("update filas set fm_error=? where id=?", (str(e), f["id"]))
                            c.commit()
            time.sleep(0.3 if trabajo else 3)


SINCRONIZADOR = Sincronizador()


def estado_filemaker(c):
    por_enviar = c.execute(f"select count(*) from filas where {ESTADO.get('envio') or POR_ENVIAR}").fetchone()[0]
    errores = c.execute("select count(*) from filas where fm_error is not null").fetchone()[0]
    sin_fm = c.execute("select count(*) from filas where fm_recid is null and estado='COMPLETADO'").fetchone()[0]
    return {**ESTADO["fm"], "configurado": filemaker.configurado(), "carga": ESTADO["carga"],
            "por_enviar": por_enviar, "errores": errores, "sin_filemaker": sin_fm, "destino": ESTADO.get("destino"),
            "una_tabla": una_tabla(c), "unir": {k: v for k, v in ESTADO["unir"].items() if k != "plan"}}


# ------------------------------------------------------------------ Google + agente

def ruta_claude():
    return shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude")


def buscar_google(consulta):
    """Usa la misma búsqueda de norma.py (Chrome con Playwright, pausas, caché y espera de captcha)."""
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
    carpeta = DATOS / "agente"  # carpeta neutra: así el agente no lee las instrucciones de norma.py
    carpeta.mkdir(exist_ok=True)
    r = subprocess.run([ruta_claude(), "-p", prompt, "--model", "sonnet", "--output-format", "text"],
                       capture_output=True, text=True, timeout=300, cwd=carpeta)
    if r.returncode != 0:
        raise RuntimeError("El agente (claude -p) falló: " + (r.stderr or r.stdout)[-500:])
    texto = r.stdout.strip()
    inicio, fin = texto.find("{"), texto.rfind("}")
    try:
        datos = json.loads(texto[inicio:fin + 1])
    except ValueError:
        raise RuntimeError("El agente no respondió en el formato esperado: " + texto[:300])
    return datos.get("candidatos") or [], datos.get("explicacion", "")


captcha_hasta = 0.0


def verificar_en_google(g, consulta=None):
    """g = grupo(...) ya leído; esto corre fuera del candado porque tarda (Google + agente)."""
    clave = g["clave"]
    variaciones = [v["texto"] for v in g["variaciones"]]
    consulta = consulta or f"{g['marca']} {variaciones[0] if variaciones else clave.split('|')[1]} impresora"
    credencial = Path.home() / "Documents/ChatGPT/Filemaker Detatchment/search-scada/.private/normalizador"
    base = os.getenv("SKYNET_SEARCH_URL")
    if base or credencial.is_file():
        if base:
            token = os.environ["SKYNET_SEARCH_TOKEN"]
        else:
            base = "https://nucleo-api-production-f83e1458.up.railway.app/search"
            token = credencial.read_text().strip()
        from urllib.request import Request, urlopen
        url = base.rstrip("/") + "/v1/jobs"
        if not url.startswith("https://"):
            raise RuntimeError("Skynet Search requiere HTTPS")
        headers = {"Authorization": "Bearer " + token,
                   "Content-Type": "application/json"}
        payload = {"tipo": "impresora", "marca": g["marca"], "consulta": consulta,
                   "variaciones": variaciones or [clave.split("|")[1]]}
        with urlopen(Request(url, json.dumps(payload).encode(), headers), timeout=15) as response:
            job = json.load(response)
        global captcha_hasta
        deadline = time.monotonic() + 1250
        while job["state"] in ("queued", "running") and time.monotonic() < deadline:
            if job.get("action_required") == "captcha":
                captcha_hasta = time.monotonic() + 6
            time.sleep(3)
            with urlopen(Request(url + "/" + job["id"], headers=headers), timeout=15) as response:
                job = json.load(response)
        if job["state"] != "done":
            raise RuntimeError("Skynet Search: " + (job.get("error") or "tiempo de espera agotado"))
        return job["result"]
    resultados = buscar_google(consulta)
    candidatos, explicacion = preguntar_agente(g["marca"], variaciones, resultados)
    # Anti-alucinación: cada candidato debe aparecer (sin espacios ni guiones) en los resultados reales.
    todo = norma.compacto(" ".join(r["titulo"] + " " + r["texto"] for r in resultados))
    revisados = [{"nombre": sin_espacios_sobrantes(n), "en_google": norma.compacto(n) in todo}
                 for n in candidatos if sin_espacios_sobrantes(n)]
    return {"consulta": consulta, "candidatos": revisados, "explicacion": explicacion,
            "resultados": [{"titulo": r["titulo"], "texto": r["texto"][:200]} for r in resultados]}


# ------------------------------------------------------------------ servidor HTTP

class Manejador(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def responder(self, datos, estado=200, tipo="application/json"):
        cuerpo = datos if isinstance(datos, bytes) else json.dumps(datos, ensure_ascii=False).encode()
        self.send_response(estado)
        self.send_header("Content-Type", tipo + ("; charset=utf-8" if "json" in tipo or "html" in tipo
                                                 or "javascript" in tipo else ""))
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        u = urlparse(self.path)
        p = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/api/google/espera":
                return self.responder({"captcha": time.monotonic() < captcha_hasta})
            if u.path == "/favicon.ico":
                return self.responder(b"", 204, "image/x-icon")
            if u.path in ("/", "/index.html"):
                return self.responder((PAGINA / "index.html").read_bytes(), tipo="text/html")
            if u.path == "/app.js" or (u.path.startswith("/vendor/") and u.path.endswith(".js")
                                         and "/" not in u.path[len("/vendor/"):]):
                return self.responder((PAGINA / u.path.lstrip("/")).read_bytes(), tipo="text/javascript")
            with LOCK:
                c = self.server.c
                if u.path == "/api/resumen":
                    return self.responder(resumen(c))
                if u.path == "/api/filas":
                    estado = "COMPLETADO" if p.get("estado") == "COMPLETADO" else "PENDIENTE"
                    return self.responder(lista(c, p.get("q", ""), int(p.get("offset", 0)),
                                                int(p.get("limite", 100)), estado))
                if u.path == "/api/grupo":
                    return self.responder(grupo(c, p["clave"]))
                if u.path == "/api/fm":
                    return self.responder(estado_filemaker(c))
            self.responder({"error": "no encontrado"}, 404)
        except Exception as e:  # el error se muestra en la página
            self.responder({"error": str(e)}, 500)

    def do_POST(self):
        largo = int(self.headers.get("Content-Length") or 0)
        d = json.loads(self.rfile.read(largo) or b"{}")
        try:
            c = self.server.c
            if self.path == "/api/google":  # lento: la base no queda bloqueada mientras busca
                with LOCK:
                    g = grupo(c, d["clave"])
                return self.responder(verificar_en_google(g, d.get("consulta")))
            if self.path == "/api/fm/recargar":
                if not filemaker.configurado():
                    raise ValueError("Primero configura datos/filemaker.env.")
                lanzar_carga(c)
                return self.responder({"mensaje": "Cargando desde FileMaker…"})
            if self.path in ("/api/unir/revisar", "/api/unir/confirmar"):
                if not filemaker.configurado():
                    raise ValueError("Primero configura datos/filemaker.env.")
                if ESTADO["carga"]["activa"] or ESTADO["unir"].get("estado") in ("revisando", "uniendo"):
                    raise ValueError("Espera a que termine lo que está en curso.")
                if self.path == "/api/unir/confirmar" and ESTADO["unir"].get("estado") != "listo":
                    raise ValueError("Primero revisa la unión.")
                hilo = revisar_union if self.path == "/api/unir/revisar" else ejecutar_union
                threading.Thread(target=hilo, args=(c,), daemon=True).start()
                return self.responder({"mensaje": "Revisando…" if hilo is revisar_union else "Uniendo tablas…"})
            if self.path == "/api/unir/cancelar":
                if ESTADO["unir"].get("estado") != "uniendo":
                    ESTADO["unir"].clear()
                return self.responder({"mensaje": "Cancelado"})
            with LOCK:
                if self.path == "/api/fm/reintentar":
                    n = c.execute("update filas set fm_error=null where fm_error is not null").rowcount
                    c.commit()
                    SINCRONIZADOR.forzar = True
                    return self.responder({"mensaje": f"Reintentando {n} envíos a FileMaker"})
                if self.path == "/api/reabrir":
                    return self.responder(reabrir(c, d["clave"], d.get("texto")))
                if self.path == "/api/normalizar":
                    return self.responder(normalizar(c, d["clave"], set(d["llaves"]), d["nombre"],
                                                     d.get("como", "manual"), not d.get("solo_esta")))
                if self.path == "/api/deshacer":
                    return self.responder(deshacer(c, d.get("accion")))
                if self.path == "/api/exportar":
                    return self.responder(exportar(c))
            self.responder({"error": "no encontrado"}, 404)
        except ValueError as e:
            self.responder({"error": str(e)}, 400)
        except Exception as e:
            self.responder({"error": str(e)}, 500)


class Servidor(ThreadingHTTPServer):
    allow_reuse_address = False  # en Mac, reusar la dirección deja "compartir" el puerto con otra app


def puerto_ocupado(puerto):
    """True si ya hay algo escuchando en ese puerto (IPv4 o IPv6), aunque sea otra aplicación."""
    import socket
    for familia, direccion in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(familia, socket.SOCK_STREAM) as s:
                s.settimeout(0.3)
                if s.connect_ex((direccion, puerto)) == 0:
                    return True
        except OSError:
            pass
    return False


def respaldar(motivo):
    """Copia datos/web.db a datos/respaldos/ (se guardan los últimos 20). El avance nunca se pierde."""
    if not DB.exists():
        return None
    carpeta = DATOS / "respaldos"
    carpeta.mkdir(exist_ok=True)
    destino = carpeta / f"web-{time.strftime('%Y%m%d-%H%M%S')}-{motivo}.db"
    origen = sqlite3.connect(DB)
    with sqlite3.connect(destino) as copia:
        origen.backup(copia)  # copia consistente aunque la base esté en uso
    origen.close()
    for viejo in sorted(carpeta.glob("web-*.db"))[:-20]:
        viejo.unlink()
    return destino


def no_dormir():
    """En el Mac: que no se duerma mientras el normalizador está abierto (si se duerme se corta FileMaker).
    caffeinate -w termina solo cuando se cierra este programa."""
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])


def main():
    no_dormir()
    respaldar("al-abrir")
    c = conectar()
    c.execute("create table if not exists meta(k text primary key, v text)")
    version = c.execute("select v from meta where k='algoritmo'").fetchone()
    hechos = c.execute("select count(*) from filas where estado='COMPLETADO'").fetchone()[0]
    vacio = not c.execute("select count(*) from filas").fetchone()[0]
    if "--reimportar" in sys.argv and hechos:
        r = input(f"Hay {hechos} registros normalizados. Recargar los CSV los BORRA de la web "
                  f"(queda un respaldo en datos/respaldos/). Escribe SI para continuar: ")
        if r.strip().upper() != "SI":
            sys.exit("Cancelado: no se recargó nada.")
        print("Respaldo:", respaldar("antes-de-reimportar"))
    desde_fm = filemaker.configurado()
    sin_recid = not c.execute("select count(*) from filas where fm_recid is not null").fetchone()[0]
    if desde_fm and (vacio or sin_recid or "--reimportar" in sys.argv
                     or version is None or version[0] != ALGORITMO):
        print("Las listas se cargan desde FileMaker (en segundo plano; el avance se conserva).")
        lanzar_carga(c)  # al terminar corre el loop automático
    elif not desde_fm and ("--reimportar" in sys.argv or vacio
                           or (version is None or version[0] != ALGORITMO) and hechos == 0):
        importar(c)
    elif not desde_fm and (version is None or version[0] != ALGORITMO):
        print("Aviso: cambió el algoritmo, pero ya hay registros normalizados; no recargo para no perderlos.")
    if not ESTADO["carga"].get("activa"):
        r = loop_automatico(c)
        if r["registros_completados"]:
            print(f"Completados solos (queda una sola variación): {r['grupos_completados']} grupos, "
                  f"{r['registros_completados']} registros.")
    c.execute("insert or replace into meta values('algoritmo', ?)", (ALGORITMO,))
    c.commit()
    servidor = None
    for puerto in range(PUERTO, PUERTO + 20):  # si el puerto está ocupado (otra app), usa el siguiente libre
        if puerto_ocupado(puerto):
            continue
        try:
            servidor = Servidor(("127.0.0.1", puerto), Manejador)
            break
        except OSError:
            continue
    if not servidor:
        sys.exit(f"No hay puertos libres entre {PUERTO} y {PUERTO + 19}.")
    servidor.c = c
    SINCRONIZADOR.start()
    url = f"http://127.0.0.1:{puerto}"  # 127.0.0.1 y no "localhost": así nunca cae en otra app
    print(f"Normalizador web en {url}  (Control+C para cerrar)")
    if "--sin-navegador" not in sys.argv:
        threading.Timer(1, lambda: webbrowser.open(url)).start()
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrado.")


if __name__ == "__main__":
    main()

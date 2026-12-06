import datetime
import hashlib
import html
import json

import pandas as pd
import streamlit as st

from database import get_conn
from geo_lotes import (
    area_ha,
    centroide,
    leer_archivo_geografico,
    limites,
    normalizar_geometria,
    parsear_coordenadas,
)

# El mapa usa folium. Si todavía no está instalado, la pantalla no se rompe:
# avisa qué falta y muestra una versión simple.
try:
    import folium
    from folium.plugins import Draw
    from streamlit_folium import st_folium

    FOLIUM_OK = True
except Exception:
    FOLIUM_OK = False


# ==========================================================
# CONFIGURACIÓN
# ==========================================================

# Color de cada estado (el mismo en el mapa, en las fichas y en la lista).
ESTADOS = {
    "Barbecho": "#8D6E63",
    "Siembra": "#F9A825",
    "En desarrollo": "#2E7D32",
    "Cosecha": "#E65100",
    "Cosechado": "#78909C",
    "Sin actividad": "#9E9E9E",
}

PROCESOS = [
    "Sin proceso",
    "Preparación del suelo",
    "Siembra",
    "Fertilización",
    "Pulverización",
    "Riego",
    "Cosecha",
    "Otro",
]

CULTIVOS = [
    "Sin cultivo",
    "Soja",
    "Maíz",
    "Trigo",
    "Girasol",
    "Sorgo",
    "Cebada",
    "Alfalfa / Pastura",
    "Otro",
]

SATELITE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)

CENTRO_DEFECTO = (-33.0, -62.0)
ZOOM_DEFECTO = 6


# ==========================================================
# AYUDAS DE FORMATO
# ==========================================================

def _clave(nombre):
    return str(nombre or "").strip().lower()


def _ha(valor):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return "-"
    texto = f"{v:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return texto


def _fecha(valor):
    if valor is None or (not isinstance(valor, str) and pd.isna(valor)):
        return "—"
    try:
        return pd.to_datetime(valor).strftime("%d/%m/%Y")
    except Exception:
        return "—"


def _campana_actual():
    hoy = datetime.date.today()
    if hoy.month >= 7:
        return f"{hoy.year}/{(hoy.year + 1) % 100:02d}"
    return f"{hoy.year - 1}/{hoy.year % 100:02d}"


def _proceso_texto(seleccion, detalle):
    detalle = (detalle or "").strip()

    if seleccion == "Sin proceso":
        return detalle

    if seleccion == "Otro":
        return detalle or "Otro"

    return f"{seleccion}: {detalle}" if detalle else seleccion


def _separar_proceso(actual):
    """Inversa de _proceso_texto: devuelve (índice en PROCESOS, detalle)."""

    actual = (actual or "").strip()

    if not actual:
        return 0, ""

    base, _, detalle = actual.partition(":")

    if base.strip() in PROCESOS and base.strip() != "Sin proceso":
        return PROCESOS.index(base.strip()), detalle.strip()

    return PROCESOS.index("Otro"), actual


def _chip(texto, color):
    return (
        f'<span style="background:{color};color:#FFFFFF;padding:3px 12px;'
        f'border-radius:14px;font-weight:700;font-size:0.85rem;'
        f'white-space:nowrap;">{html.escape(str(texto))}</span>'
    )


def _flash(mensaje, tipo="success"):
    st.session_state["_lotes_flash"] = (tipo, mensaje)


def _mostrar_flash():
    f = st.session_state.pop("_lotes_flash", None)
    if f:
        getattr(st, f[0])(f[1])


# ==========================================================
# BASE DE DATOS
# ==========================================================

def _consultar(sql, params=()):
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        columnas = [d[0] for d in cur.description]
        filas = cur.fetchall()
        cur.close()
        return pd.DataFrame(filas, columns=columnas)
    finally:
        conn.close()


def _asegurar_tablas():

    if st.session_state.get("_lotes_tablas_ok"):
        return

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS lotes (
                id BIGSERIAL PRIMARY KEY,
                nombre TEXT NOT NULL,
                campo TEXT NOT NULL DEFAULT '',
                hectareas NUMERIC(14,2) NOT NULL DEFAULT 0,
                cultivo TEXT NOT NULL DEFAULT '',
                campana TEXT NOT NULL DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'Sin actividad',
                proceso_actual TEXT NOT NULL DEFAULT '',
                notas TEXT NOT NULL DEFAULT '',
                geojson TEXT NOT NULL DEFAULT '',
                lat DOUBLE PRECISION,
                lon DOUBLE PRECISION,
                activo BOOLEAN NOT NULL DEFAULT TRUE,
                creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS lotes_nombre_unico
            ON lotes (LOWER(TRIM(nombre)))
            WHERE activo
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS lotes_historial (
                id BIGSERIAL PRIMARY KEY,
                lote_id BIGINT NOT NULL REFERENCES lotes(id) ON DELETE CASCADE,
                fecha DATE NOT NULL DEFAULT CURRENT_DATE,
                estado TEXT NOT NULL DEFAULT '',
                proceso TEXT NOT NULL DEFAULT '',
                nota TEXT NOT NULL DEFAULT '',
                usuario TEXT NOT NULL DEFAULT '',
                creado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()

    st.session_state["_lotes_tablas_ok"] = True


def listar_lotes():

    df = _consultar("""
        SELECT id, nombre, campo, hectareas, cultivo, campana, estado,
               proceso_actual, notas, geojson, lat, lon, actualizado_en
        FROM lotes
        WHERE activo
        ORDER BY nombre
    """)

    df["hectareas"] = pd.to_numeric(df["hectareas"], errors="coerce").fillna(0.0)

    return df


def ultimas_labores():
    """Fecha del último parte diario por lote (se une por nombre)."""

    try:
        df = _consultar("""
            SELECT LOWER(TRIM(lote)) AS clave, MAX(fecha) AS ultima
            FROM labores_lotes_registros
            GROUP BY LOWER(TRIM(lote))
        """)
        return dict(zip(df["clave"], df["ultima"]))
    except Exception:
        return {}


def trabajos_del_lote(nombre, limite=5):

    try:
        return _consultar("""
            SELECT fecha, maquinaria, has_trabajadas, eficiencia_l_ha
            FROM labores_lotes_registros
            WHERE LOWER(TRIM(lote)) = LOWER(TRIM(%s))
            ORDER BY fecha DESC, id DESC
            LIMIT %s
        """, (nombre, limite))
    except Exception:
        return pd.DataFrame(
            columns=["fecha", "maquinaria", "has_trabajadas", "eficiencia_l_ha"]
        )


def historial_lote(lote_id, limite=10):

    return _consultar("""
        SELECT fecha, estado, proceso, nota, usuario
        FROM lotes_historial
        WHERE lote_id = %s
        ORDER BY id DESC
        LIMIT %s
    """, (int(lote_id), limite))


def guardar_lote(
    nombre, campo, hectareas, cultivo, campana,
    estado, proceso, notas, geom, usuario,
):
    nombre = nombre.strip()

    geojson = json.dumps(geom) if geom else ""
    lat = lon = None

    if geom:
        lat, lon = centroide(geom)
        if not hectareas:
            hectareas = area_ha(geom)

    hectareas = round(float(hectareas or 0.0), 2)

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            INSERT INTO lotes
            (nombre, campo, hectareas, cultivo, campana, estado,
             proceso_actual, notas, geojson, lat, lon)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
        """, (
            nombre, campo.strip(), hectareas, cultivo, campana.strip(),
            estado, proceso, notas.strip(), geojson, lat, lon,
        ))

        lote_id = cur.fetchone()[0]

        cur.execute("""
            INSERT INTO lotes_historial
            (lote_id, estado, proceso, nota, usuario)
            VALUES (%s,%s,%s,%s,%s)
        """, (lote_id, estado, proceso, "Lote creado", usuario))

        conn.commit()
        cur.close()

        return lote_id

    except Exception as e:
        conn.rollback()
        texto = str(e).lower()
        if "unique" in texto or "duplicate" in texto:
            raise ValueError(f"Ya existe un lote llamado «{nombre}».")
        raise

    finally:
        conn.close()


def actualizar_ubicacion_lote(lote_id, geom):

    lat, lon = centroide(geom)
    ha = round(area_ha(geom), 2)

    conn = get_conn()

    try:
        cur = conn.cursor()

        if ha > 0:
            cur.execute("""
                UPDATE lotes
                SET geojson = %s, lat = %s, lon = %s, hectareas = %s,
                    actualizado_en = NOW()
                WHERE id = %s
            """, (json.dumps(geom), lat, lon, ha, int(lote_id)))
        else:
            cur.execute("""
                UPDATE lotes
                SET geojson = %s, lat = %s, lon = %s, actualizado_en = NOW()
                WHERE id = %s
            """, (json.dumps(geom), lat, lon, int(lote_id)))

        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def actualizar_estado_lote(lote_id, estado, proceso, nota, usuario):

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            UPDATE lotes
            SET estado = %s, proceso_actual = %s, actualizado_en = NOW()
            WHERE id = %s
        """, (estado, proceso, int(lote_id)))

        cur.execute("""
            INSERT INTO lotes_historial
            (lote_id, estado, proceso, nota, usuario)
            VALUES (%s,%s,%s,%s,%s)
        """, (int(lote_id), estado, proceso, (nota or "").strip(), usuario))

        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def editar_lote(lote_id, nombre, campo, hectareas, cultivo, campana, notas):

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            UPDATE lotes
            SET nombre = %s, campo = %s, hectareas = %s, cultivo = %s,
                campana = %s, notas = %s, actualizado_en = NOW()
            WHERE id = %s
        """, (
            nombre.strip(), campo.strip(), round(float(hectareas or 0), 2),
            cultivo, campana.strip(), notas.strip(), int(lote_id),
        ))

        conn.commit()
        cur.close()

    except Exception as e:
        conn.rollback()
        texto = str(e).lower()
        if "unique" in texto or "duplicate" in texto:
            raise ValueError(f"Ya existe otro lote llamado «{nombre.strip()}».")
        raise

    finally:
        conn.close()


def actualizar_lote_completo(
    lote_id, nombre, campo, hectareas, cultivo, campana,
    estado, proceso, notas, usuario, nota_historial="",
):
    """
    Guarda todos los datos del lote de una vez. Si cambió el estado o el
    proceso, queda anotado en el historial.
    """

    nombre = nombre.strip()

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute(
            "SELECT estado, proceso_actual FROM lotes WHERE id = %s",
            (int(lote_id),)
        )
        antes = cur.fetchone()

        if antes is None:
            raise ValueError("El lote ya no existe.")

        cur.execute("""
            UPDATE lotes
            SET nombre = %s, campo = %s, hectareas = %s, cultivo = %s,
                campana = %s, estado = %s, proceso_actual = %s, notas = %s,
                actualizado_en = NOW()
            WHERE id = %s
        """, (
            nombre, (campo or "").strip(), round(float(hectareas or 0), 2),
            cultivo or "", (campana or "").strip(), estado, proceso or "",
            (notas or "").strip(), int(lote_id),
        ))

        if (antes[0], antes[1]) != (estado, proceso or ""):
            cur.execute("""
                INSERT INTO lotes_historial
                (lote_id, estado, proceso, nota, usuario)
                VALUES (%s,%s,%s,%s,%s)
            """, (
                int(lote_id), estado, proceso or "",
                nota_historial or "Editado", usuario,
            ))

        conn.commit()
        cur.close()

    except ValueError:
        conn.rollback()
        raise

    except Exception as e:
        conn.rollback()
        texto = str(e).lower()
        if "unique" in texto or "duplicate" in texto:
            raise ValueError(f"Ya existe otro lote llamado «{nombre}».")
        raise

    finally:
        conn.close()


def guardar_cambios_tabla(cambios, usuario):
    """Devuelve (cantidad guardada, [(nombre, motivo del error), ...])."""

    guardados, errores = 0, []

    for c in cambios:
        try:
            actualizar_lote_completo(
                c["id"], c["nombre"], c["campo"], c["hectareas"],
                c["cultivo"], c["campana"], c["estado"], c["proceso"],
                c["notas"], usuario, "Editado en la tabla",
            )
            guardados += 1
        except Exception as e:
            errores.append((c["nombre"], str(e)))

    return guardados, errores


def deshacer_ultimo_estado(lote_id):
    """
    Borra el último cambio del historial y deja el lote como estaba antes.
    Devuelve (estado, proceso) del lote restaurado, o None si no hay nada
    para deshacer.
    """

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            SELECT id, estado, proceso
            FROM lotes_historial
            WHERE lote_id = %s
            ORDER BY id DESC
            LIMIT 2
        """, (int(lote_id),))

        filas = cur.fetchall()

        if len(filas) < 2:
            return None

        ultimo, anterior = filas[0], filas[1]

        cur.execute(
            "DELETE FROM lotes_historial WHERE id = %s", (ultimo[0],)
        )

        cur.execute("""
            UPDATE lotes
            SET estado = %s, proceso_actual = %s, actualizado_en = NOW()
            WHERE id = %s
        """, (anterior[1], anterior[2], int(lote_id)))

        conn.commit()
        cur.close()

        return anterior[1], anterior[2]

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def eliminar_lote(lote_id):
    """Lo saca del mapa pero conserva su historial."""

    conn = get_conn()

    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE lotes SET activo = FALSE, actualizado_en = NOW() WHERE id = %s",
            (int(lote_id),)
        )
        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


# ==========================================================
# GEOMETRÍA DE CADA LOTE
# ==========================================================

def _geometria_fila(fila):

    gj = fila.get("geojson") or ""

    if gj:
        try:
            return normalizar_geometria(json.loads(gj))
        except Exception:
            pass

    lat, lon = fila.get("lat"), fila.get("lon")

    if lat is not None and lon is not None and pd.notna(lat) and pd.notna(lon):
        return {"type": "Point", "coordinates": [float(lon), float(lat)]}

    return None


# ==========================================================
# MAPAS
# ==========================================================

def _base_mapa(centro=CENTRO_DEFECTO, zoom=ZOOM_DEFECTO):

    m = folium.Map(
        location=list(centro),
        zoom_start=zoom,
        tiles=None,
        control_scale=True,
    )

    folium.TileLayer(
        tiles=SATELITE_URL,
        attr="Imágenes © Esri, Maxar, Earthstar Geographics",
        name="🛰️ Satélite",
        max_zoom=19,
    ).add_to(m)

    folium.TileLayer("OpenStreetMap", name="🗺️ Calles").add_to(m)

    return m


def _ajustar_vista(m, geoms):

    lim = limites(geoms)

    if lim:
        sur, oeste, norte, este = lim
        m.fit_bounds([[sur, oeste], [norte, este]], padding=(25, 25), max_zoom=17)


def _popup_html(fila, ultimas):

    color = ESTADOS.get(fila["estado"], "#9E9E9E")
    ultimo = _fecha(ultimas.get(_clave(fila["nombre"])))

    proceso = html.escape(fila["proceso_actual"] or "Sin proceso")
    cultivo = html.escape(fila["cultivo"] or "-")
    campo = html.escape(fila["campo"] or "")

    return (
        f'<div style="min-width:190px;font-family:sans-serif;font-size:13px;">'
        f'<div style="font-size:15px;font-weight:700;">'
        f'{html.escape(fila["nombre"])}</div>'
        f'<div style="color:#555;">{campo}</div>'
        f'<div style="margin:6px 0;">{_chip(fila["estado"], color)}</div>'
        f'<b>Proceso:</b> {proceso}<br>'
        f'<b>Cultivo:</b> {cultivo}<br>'
        f'<b>Superficie:</b> {_ha(fila["hectareas"])} ha<br>'
        f'<b>Último trabajo:</b> {ultimo}'
        f'</div>'
    )


def _construir_mapa(df, seleccion_id, ultimas, mostrar_nombres):
    """Devuelve (mapa, cantidad de lotes ubicados)."""

    items = []

    for _, fila in df.iterrows():
        geom = _geometria_fila(fila)
        if geom:
            items.append((fila, geom))

    if not items:
        return None, 0

    m = _base_mapa()

    geoms_vista = []

    for fila, geom in items:

        color = ESTADOS.get(fila["estado"], "#9E9E9E")

        seleccionado = (
            seleccion_id is not None and int(fila["id"]) == int(seleccion_id)
        )

        if seleccionado:
            geoms_vista.append(geom)

        etiqueta = (
            f"<b>{html.escape(fila['nombre'])}</b><br>"
            f"{html.escape(fila['estado'])}"
        )

        tooltip = folium.Tooltip(
            etiqueta,
            permanent=bool(mostrar_nombres),
            sticky=not mostrar_nombres,
        )

        popup = folium.Popup(_popup_html(fila, ultimas), max_width=280)

        if geom["type"] == "Point":

            lon, lat = geom["coordinates"]

            folium.CircleMarker(
                location=[lat, lon],
                radius=12 if seleccionado else 8,
                color="#FFFFFF",
                weight=3 if seleccionado else 2,
                fill=True,
                fill_color=color,
                fill_opacity=0.95,
                tooltip=tooltip,
                popup=popup,
            ).add_to(m)

        else:

            folium.GeoJson(
                {"type": "Feature", "properties": {}, "geometry": geom},
                style_function=lambda _f, c=color, s=seleccionado: {
                    "color": "#FFFFFF" if s else c,
                    "weight": 4 if s else 2.5,
                    "fillColor": c,
                    "fillOpacity": 0.55 if s else 0.35,
                },
                tooltip=tooltip,
                popup=popup,
            ).add_to(m)

    _ajustar_vista(m, geoms_vista or [g for _, g in items])

    folium.LayerControl(collapsed=True).add_to(m)

    return m, len(items)


def _mapa_dibujo(df, foco=None):

    geoms = [
        g for g in (_geometria_fila(f) for _, f in df.iterrows()) if g
    ]

    m = _base_mapa()

    for g in geoms:
        folium.GeoJson(
            {"type": "Feature", "properties": {}, "geometry": g},
            style_function=lambda _f: {
                "color": "#FFEB3B",
                "weight": 2,
                "fillOpacity": 0.05,
            },
        ).add_to(m)

    _ajustar_vista(m, [foco] if foco else geoms)

    Draw(
        export=False,
        draw_options={
            "polyline": False,
            "polygon": True,
            "rectangle": True,
            "circle": False,
            "circlemarker": False,
            "marker": True,
        },
        edit_options={"edit": True, "remove": True},
    ).add_to(m)

    # Buscador de lugares y botón "ir a mi ubicación" (si la versión los trae).
    try:
        from folium.plugins import Geocoder, LocateControl

        Geocoder(collapsed=True, add_marker=False).add_to(m)
        LocateControl(auto_start=False, position="bottomright").add_to(m)
    except Exception:
        pass

    folium.LayerControl(collapsed=True).add_to(m)

    return m


def _mostrar_mapa(m, key, devolver, alto=450):

    try:
        return st_folium(
            m,
            height=alto,
            use_container_width=True,
            returned_objects=devolver,
            key=key,
        )
    except TypeError:
        return st_folium(
            m,
            height=alto,
            width=700,
            returned_objects=devolver,
            key=key,
        )


# ==========================================================
# VISTA: MAPA Y ESTADO
# ==========================================================

def _resumen_estados(df):

    bloques = []

    for estado, color in ESTADOS.items():

        sub = df[df["estado"] == estado]

        if sub.empty:
            continue

        bloques.append(
            f'<div style="border:2px solid {color};border-radius:10px;'
            f'padding:6px 12px;margin:3px;display:inline-block;">'
            f'<span style="color:{color};font-weight:800;">● '
            f'{html.escape(estado)}</span><br>'
            f'<span style="font-size:0.85rem;">{len(sub)} lote(s) · '
            f'{_ha(sub["hectareas"].sum())} ha</span></div>'
        )

    if bloques:
        st.markdown("".join(bloques), unsafe_allow_html=True)

    st.caption(
        f"{len(df)} lote(s) · {_ha(df['hectareas'].sum())} ha en total"
    )


def _tabla_lotes(df):

    tabla = pd.DataFrame({
        "Lote": df["nombre"],
        "Campo": df["campo"],
        "Hectáreas": df["hectareas"],
        "Cultivo": df["cultivo"].replace("", "—"),
        "Estado": df["estado"],
        "Proceso actual": df["proceso_actual"].replace("", "—"),
        "Último trabajo": df["ultimo_trabajo"].map(_fecha),
    })

    def pintar(col):
        return [
            f"background-color:{ESTADOS.get(v, '#9E9E9E')};"
            f"color:#FFFFFF;font-weight:700"
            for v in col
        ]

    st.dataframe(
        tabla.style.format({"Hectáreas": _ha}).apply(pintar, subset=["Estado"]),
        use_container_width=True,
        hide_index=True,
    )


DOT = {
    "Barbecho": "🟤",
    "Siembra": "🟡",
    "En desarrollo": "🟢",
    "Cosecha": "🟠",
    "Cosechado": "⚪",
    "Sin actividad": "⚫",
}


def _version(fila):
    """Cambia cada vez que el lote se modifica: renueva los campos del formulario."""
    return hashlib.md5(str(fila.get("actualizado_en")).encode()).hexdigest()[:6]


def _opciones_cultivo(actual):
    cultivos = list(CULTIVOS)
    if actual and actual not in cultivos:
        cultivos.append(actual)
    return cultivos


def _estado_rapido(fila, v):

    estados = list(ESTADOS)
    actual = fila["estado"] if fila["estado"] in estados else None
    etiqueta = "Estado: tocá uno para cambiarlo"

    def formato(e):
        return f"{DOT.get(e, '⚪')} {e}"

    clave = f"pills_estado_{int(fila['id'])}_{v}"

    try:
        return st.pills(
            etiqueta, estados, selection_mode="single",
            default=actual, format_func=formato, key=clave,
        )
    except AttributeError:
        return st.radio(
            etiqueta, estados,
            index=estados.index(actual) if actual else 0,
            format_func=formato, horizontal=True, key=clave,
        )


def _ficha_lote(fila, puede_editar, df):

    lid = int(fila["id"])
    v = _version(fila)
    usuario = st.session_state.get("nombre_usuario", "")
    color = ESTADOS.get(fila["estado"], "#9E9E9E")

    st.markdown(
        f'<div style="border-left:8px solid {color};padding:6px 14px;'
        f'margin:8px 0;">'
        f'<span style="font-size:1.4rem;font-weight:800;">'
        f'{html.escape(fila["nombre"])}</span> &nbsp; '
        f'{_chip(fila["estado"], color)}<br>'
        f'<span style="opacity:0.75;">{html.escape(fila["campo"] or "")}</span>'
        f'</div>',
        unsafe_allow_html=True
    )

    # ---- Cambio rápido de estado: un toque ----

    if puede_editar:

        nuevo = _estado_rapido(fila, v)

        if nuevo and nuevo != fila["estado"]:
            try:
                actualizar_estado_lote(
                    lid, nuevo, fila["proceso_actual"], "Cambio rápido",
                    usuario,
                )
                _flash(
                    f"✅ «{fila['nombre']}» pasó a {nuevo}. Si te equivocaste, "
                    "abrí el historial y tocá Deshacer."
                )
                st.rerun()
            except Exception as e:
                st.error(f"No se pudo cambiar el estado: {e}")

    c1, c2, c3 = st.columns(3)
    c1.metric("Hectáreas", _ha(fila["hectareas"]))
    c2.metric("Cultivo", fila["cultivo"] or "—")
    c3.metric("Campaña", fila["campana"] or "—")

    st.markdown(f"**⚙️ Proceso actual:** {fila['proceso_actual'] or 'Sin proceso'}")

    if fila["notas"]:
        st.caption(f"📝 {fila['notas']}")

    # ---- Editar toda la información ----

    if puede_editar:

        with st.expander(
            "✏️ Editar este lote (nombre, hectáreas, cultivo, proceso, notas…)"
        ):

            idx_proceso, detalle_actual = _separar_proceso(
                fila["proceso_actual"]
            )

            estados = list(ESTADOS)
            cultivos = _opciones_cultivo(fila["cultivo"])

            with st.form(f"form_lote_{lid}_{v}"):

                e1, e2 = st.columns(2)

                with e1:
                    nombre_e = st.text_input(
                        "Nombre", value=fila["nombre"],
                        key=f"ed_nombre_{lid}_{v}"
                    )
                    campo_e = st.text_input(
                        "Campo / establecimiento",
                        value=fila["campo"] or "", key=f"ed_campo_{lid}_{v}"
                    )
                    ha_e = st.number_input(
                        "Hectáreas", min_value=0.0,
                        value=float(fila["hectareas"]), step=1.0,
                        key=f"ed_ha_{lid}_{v}"
                    )

                with e2:
                    cultivo_e = st.selectbox(
                        "Cultivo", cultivos,
                        index=cultivos.index(fila["cultivo"])
                        if fila["cultivo"] in cultivos else 0,
                        key=f"ed_cultivo_{lid}_{v}"
                    )
                    campana_e = st.text_input(
                        "Campaña", value=fila["campana"] or "",
                        key=f"ed_campana_{lid}_{v}"
                    )
                    estado_e = st.selectbox(
                        "Estado", estados,
                        index=estados.index(fila["estado"])
                        if fila["estado"] in estados else 0,
                        key=f"ed_estado_{lid}_{v}"
                    )

                proceso_e = st.selectbox(
                    "Proceso en marcha", PROCESOS,
                    index=idx_proceso, key=f"ed_proceso_{lid}_{v}"
                )

                detalle_e = st.text_input(
                    "Detalle del proceso (opcional)",
                    value=detalle_actual,
                    placeholder="Ej: glifosato + 2,4D",
                    key=f"ed_detalle_{lid}_{v}",
                )

                notas_e = st.text_area(
                    "Notas", value=fila["notas"] or "",
                    key=f"ed_notas_{lid}_{v}"
                )

                if st.form_submit_button("💾 Guardar cambios"):

                    if not nombre_e.strip():
                        st.warning("El lote necesita un nombre.")
                    else:
                        try:
                            actualizar_lote_completo(
                                lid, nombre_e, campo_e, ha_e,
                                "" if cultivo_e == "Sin cultivo" else cultivo_e,
                                campana_e, estado_e,
                                _proceso_texto(proceso_e, detalle_e),
                                notas_e, usuario,
                            )
                            st.session_state["_lotes_sel_pendiente"] = (
                                nombre_e.strip()
                            )
                            _flash("✅ Lote actualizado.")
                            st.rerun()
                        except ValueError as e:
                            st.error(str(e))
                        except Exception as e:
                            st.error(f"No se pudo guardar: {e}")

    # ---- Últimos trabajos (salen solos de los partes diarios) ----

    trabajos = trabajos_del_lote(fila["nombre"])

    st.markdown("**🚜 Últimos trabajos registrados**")

    if trabajos.empty:
        st.caption(
            "Todavía no hay partes diarios con este nombre de lote. Cuando "
            "cargues un parte en «Labores y lotes» con el mismo nombre, "
            "aparece acá solo."
        )
    else:
        t = pd.DataFrame({
            "Fecha": trabajos["fecha"].map(_fecha),
            "Máquina": trabajos["maquinaria"],
            "Hectáreas": pd.to_numeric(
                trabajos["has_trabajadas"], errors="coerce"
            ).map(_ha),
            "Gasoil (l/ha)": pd.to_numeric(
                trabajos["eficiencia_l_ha"], errors="coerce"
            ).map(lambda x: _ha(x)),
        })
        st.dataframe(t, use_container_width=True, hide_index=True)

    # ---- Redibujar el contorno ----

    if puede_editar and FOLIUM_OK:

        n_c = st.session_state.get("lotes_contorno_n", 0)

        if st.checkbox(
            "🗺️ Quiero redibujar el contorno o mover este lote en el mapa",
            key=f"chk_contorno_{lid}",
        ):

            st.caption(
                "Dibujá la figura nueva (polígono, rectángulo o pin). El "
                "contorno amarillo es el actual. Al guardar, las hectáreas "
                "se recalculan solas."
            )

            mapa = _mapa_dibujo(df, foco=_geometria_fila(fila))

            salida = _mostrar_mapa(
                mapa, key=f"mapa_contorno_{lid}_{n_c}",
                devolver=["all_drawings"], alto=420,
            )

            dibujos = (salida or {}).get("all_drawings") or []

            geom = None

            if dibujos:
                try:
                    geom = normalizar_geometria(dibujos[-1].get("geometry"))
                except ValueError as e:
                    st.warning(str(e))

            if geom is None:
                st.info("Dibujá la figura nueva en el mapa.")
            elif geom["type"] == "Point":
                st.success("📍 Punto marcado.")
            else:
                st.success(
                    f"✅ Contorno dibujado: {_ha(area_ha(geom))} hectáreas."
                )

            if st.button(
                "💾 Reemplazar el contorno",
                disabled=geom is None,
                key=f"btn_contorno_{lid}",
            ):
                try:
                    actualizar_ubicacion_lote(lid, geom)
                    st.session_state["lotes_contorno_n"] = n_c + 1
                    _flash("✅ Contorno actualizado.")
                    st.rerun()
                except Exception as e:
                    st.error(f"No se pudo guardar el contorno: {e}")

    # ---- Historial y deshacer ----

    with st.expander("🕘 Historial del lote"):

        h = historial_lote(lid)

        if h.empty:
            st.caption("Sin movimientos todavía.")
        else:
            st.dataframe(
                pd.DataFrame({
                    "Fecha": h["fecha"].map(_fecha),
                    "Estado": h["estado"],
                    "Proceso": h["proceso"].replace("", "—"),
                    "Nota": h["nota"].replace("", "—"),
                    "Quién": h["usuario"].replace("", "—"),
                }),
                use_container_width=True,
                hide_index=True,
            )

        if puede_editar and len(h) >= 2:

            if st.button(
                "↩️ Deshacer el último cambio de estado",
                key=f"btn_deshacer_{lid}",
            ):
                try:
                    r = deshacer_ultimo_estado(lid)
                    if r:
                        _flash(f"↩️ Volvió a «{r[0]}».", "info")
                    st.rerun()
                except Exception as e:
                    st.error(f"No se pudo deshacer: {e}")

    # ---- Eliminar ----

    if puede_editar:

        with st.expander("🗑️ Eliminar el lote"):

            st.caption(
                "Se saca del mapa y de las listas. El historial se conserva."
            )

            confirma = st.checkbox(
                f"Quiero eliminar «{fila['nombre']}» del mapa",
                key=f"ed_confirma_{lid}"
            )

            if st.button(
                "🗑️ Eliminar lote",
                disabled=not confirma,
                key=f"ed_eliminar_{lid}"
            ):
                try:
                    eliminar_lote(lid)
                    _flash("🗑️ Lote eliminado del mapa.", "info")
                    st.rerun()
                except Exception as e:
                    st.error(f"No se pudo eliminar: {e}")


def _vista_mapa(puede_editar):

    df = listar_lotes()

    if df.empty:
        st.info(
            "Todavía no cargaste lotes. "
            + ("Andá a «Agregar lotes» para dibujar el primero."
               if puede_editar else
               "Pedile a un administrador que los cargue.")
        )
        return

    ultimas = ultimas_labores()
    df["ultimo_trabajo"] = df["nombre"].map(lambda n: ultimas.get(_clave(n)))

    _resumen_estados(df)

    opciones = ["Todos los lotes"] + df["nombre"].tolist()

    # Se aplica ANTES de crear el selector (después Streamlit no lo permite).
    pendiente = st.session_state.pop("_lotes_sel_pendiente", None)

    if pendiente in opciones:
        st.session_state["lotes_sel"] = pendiente

    if st.session_state.get("lotes_sel") not in opciones:
        st.session_state["lotes_sel"] = "Todos los lotes"

    seleccion = st.selectbox("🔎 Ver lote", opciones, key="lotes_sel")

    mostrar_nombres = st.checkbox(
        "Mostrar nombres en el mapa", value=True, key="lotes_nombres"
    )

    fila_sel = None

    if seleccion != "Todos los lotes":
        fila_sel = df[df["nombre"] == seleccion].iloc[0]

    sin_ubicacion = [
        fila["nombre"] for _, fila in df.iterrows()
        if _geometria_fila(fila) is None
    ]

    if FOLIUM_OK:

        mapa, ubicados = _construir_mapa(
            df,
            None if fila_sel is None else fila_sel["id"],
            ultimas,
            mostrar_nombres,
        )

        if mapa is None:
            st.info("Ningún lote tiene ubicación todavía.")
        else:
            _mostrar_mapa(
                mapa,
                key=f"mapa_lotes_{seleccion}_{mostrar_nombres}",
                devolver=[],
            )
            st.caption(
                "Tocá un lote para ver su detalle. El botón de arriba a la "
                "derecha cambia entre satélite y calles."
            )

    else:

        st.warning(
            "Para ver el mapa con satélite hace falta instalar dos "
            "librerías. Agregá estas dos líneas al archivo "
            "`requirements.txt`, guardá y reiniciá la app:\n\n"
            "`folium`\n\n`streamlit-folium`"
        )

        puntos = []

        for _, fila in df.iterrows():
            g = _geometria_fila(fila)
            if g:
                lat, lon = centroide(g)
                puntos.append({
                    "lat": lat, "lon": lon,
                    "color": ESTADOS.get(fila["estado"], "#9E9E9E"),
                })

        if puntos:
            st.map(
                pd.DataFrame(puntos),
                latitude="lat", longitude="lon", color="color", size=60,
            )

    if sin_ubicacion:
        st.caption(
            "Sin ubicación en el mapa: " + ", ".join(sin_ubicacion) + "."
        )

    st.divider()

    if fila_sel is None:
        st.subheader("📋 Lista de lotes")
        _tabla_lotes(df)
    else:
        _ficha_lote(fila_sel, puede_editar, df)


# ==========================================================
# VISTA: AGREGAR LOTES
# ==========================================================

def _form_datos(pref, pedir_nombre=True):
    """Campos comunes. Devuelve un diccionario con lo cargado."""

    c1, c2 = st.columns(2)

    with c1:
        nombre = (
            st.text_input("Nombre del lote *", key=f"{pref}_nombre")
            if pedir_nombre else ""
        )
        campo = st.text_input("Campo / establecimiento", key=f"{pref}_campo")
        ha_manual = st.number_input(
            "Hectáreas (en 0 se calculan del dibujo)",
            min_value=0.0, step=1.0, key=f"{pref}_ha",
        )

    with c2:
        cultivo = st.selectbox("Cultivo", CULTIVOS, key=f"{pref}_cultivo")
        campana = st.text_input(
            "Campaña", value=_campana_actual(), key=f"{pref}_campana"
        )
        estados = list(ESTADOS)
        estado = st.selectbox(
            "Estado", estados,
            index=estados.index("Sin actividad"), key=f"{pref}_estado",
        )

    proceso_sel = st.selectbox(
        "Proceso en marcha", PROCESOS, key=f"{pref}_proceso"
    )
    detalle = st.text_input(
        "Detalle del proceso (opcional)", key=f"{pref}_detalle"
    )
    notas = st.text_area("Notas (opcional)", key=f"{pref}_notas")

    return {
        "nombre": nombre,
        "campo": campo,
        "ha": ha_manual,
        "cultivo": "" if cultivo == "Sin cultivo" else cultivo,
        "campana": campana,
        "estado": estado,
        "proceso": _proceso_texto(proceso_sel, detalle),
        "notas": notas,
    }


def _guardar_desde_form(datos, geom):

    if not datos["nombre"].strip():
        st.warning("Ponele un nombre al lote.")
        return False

    if geom is None:
        st.warning("Falta ubicar el lote en el mapa.")
        return False

    try:
        guardar_lote(
            datos["nombre"], datos["campo"], datos["ha"], datos["cultivo"],
            datos["campana"], datos["estado"], datos["proceso"],
            datos["notas"], geom, st.session_state.get("nombre_usuario", ""),
        )
    except ValueError as e:
        st.error(str(e))
        return False
    except Exception as e:
        st.error(f"No se pudo guardar el lote: {e}")
        return False

    st.session_state["lotes_alta_n"] = st.session_state.get("lotes_alta_n", 0) + 1
    _flash(f"✅ Lote «{datos['nombre'].strip()}» guardado.")
    st.rerun()
    return True


def _alta_dibujar(df, n):

    if not FOLIUM_OK:
        st.error(
            "Para dibujar el lote hace falta instalar `folium` y "
            "`streamlit-folium` (agregalos a `requirements.txt`). "
            "Mientras tanto podés subir un archivo o poner coordenadas."
        )
        return

    st.caption(
        "Usá las herramientas de arriba a la izquierda: el polígono o el "
        "rectángulo para el contorno, o el pin para marcar un punto. La "
        "lupa busca un lugar y el botón de abajo a la derecha te lleva a tu "
        "ubicación. Si dibujás más de una figura se usa la última."
    )

    mapa = _mapa_dibujo(df)

    salida = _mostrar_mapa(
        mapa, key=f"mapa_dibujo_{n}", devolver=["all_drawings"], alto=480
    )

    dibujos = (salida or {}).get("all_drawings") or []

    geom = None

    if dibujos:
        try:
            geom = normalizar_geometria(dibujos[-1].get("geometry"))
        except ValueError as e:
            st.warning(str(e))

    if geom is None:
        st.info("Dibujá el lote en el mapa y después completá los datos.")
    elif geom["type"] == "Point":
        st.success("📍 Punto marcado.")
    else:
        st.success(f"✅ Contorno dibujado: {_ha(area_ha(geom))} hectáreas.")

    with st.form(f"form_alta_dibujo_{n}"):
        datos = _form_datos(f"alta{n}")
        enviar = st.form_submit_button("💾 Guardar lote")

    if enviar:
        _guardar_desde_form(datos, geom)


def _alta_archivo(df, n):

    st.caption(
        "Subí el archivo con los contornos (por ejemplo, el KML que sale de "
        "Google Earth o de Google My Maps). Se cargan todos los lotes de "
        "una vez, con el nombre que tengan en el archivo."
    )

    archivo = st.file_uploader(
        "Archivo de lotes",
        type=["kml", "kmz", "geojson", "json"],
        key=f"lotes_archivo_{n}",
    )

    if archivo is None:
        return

    try:
        items = leer_archivo_geografico(archivo.name, archivo.getvalue())
    except ValueError as e:
        st.error(str(e))
        return

    existentes = {
        _clave(nombre): int(i) for nombre, i in zip(df["nombre"], df["id"])
    }

    filas = []

    for it in items:
        g = it["geometry"]
        filas.append({
            "Lote": it["nombre"],
            "Figura": {
                "Polygon": "Contorno",
                "MultiPolygon": "Varios contornos",
                "Point": "Punto",
            }.get(g["type"], g["type"]),
            "Hectáreas": area_ha(g) if g["type"] != "Point" else 0.0,
            "¿Ya existe?": "Sí" if _clave(it["nombre"]) in existentes else "No",
        })

    st.write(f"Encontré **{len(items)}** lote(s) en el archivo:")

    st.dataframe(
        pd.DataFrame(filas).style.format({"Hectáreas": _ha}),
        use_container_width=True,
        hide_index=True,
    )

    campo = st.text_input(
        "Campo / establecimiento (opcional, para todos)",
        key=f"lotes_arch_campo_{n}",
    )

    actualizar = st.checkbox(
        "Si el lote ya existe, actualizar su ubicación y superficie",
        value=False,
        key=f"lotes_arch_actualizar_{n}",
    )

    if st.button(f"📥 Importar {len(items)} lote(s)", key=f"lotes_arch_btn_{n}"):

        creados = actualizados = omitidos = 0
        usuario = st.session_state.get("nombre_usuario", "")

        for it in items:

            clave = _clave(it["nombre"])

            try:
                if clave in existentes:
                    if actualizar:
                        actualizar_ubicacion_lote(existentes[clave], it["geometry"])
                        actualizados += 1
                    else:
                        omitidos += 1
                else:
                    nuevo_id = guardar_lote(
                        it["nombre"], campo, 0.0, "", _campana_actual(),
                        "Sin actividad", "", "", it["geometry"], usuario,
                    )
                    existentes[clave] = nuevo_id
                    creados += 1
            except Exception:
                omitidos += 1

        st.session_state["lotes_alta_n"] = n + 1

        _flash(
            f"✅ Importación lista: {creados} nuevo(s), "
            f"{actualizados} actualizado(s), {omitidos} omitido(s).",
        )
        st.rerun()


def _alta_coordenadas(n):

    st.caption(
        "En Google Maps mantené apretado el punto del lote y copiá los "
        "números que aparecen arriba. Pegalos acá."
    )

    texto = st.text_input(
        "Coordenadas",
        placeholder="-33.123456, -62.654321",
        key=f"lotes_coord_{n}",
    )

    geom = None

    if texto.strip():
        try:
            lat, lon = parsear_coordenadas(texto)
            geom = {"type": "Point", "coordinates": [lon, lat]}
            st.success(f"📍 Punto: {lat:.6f}, {lon:.6f}")
        except ValueError as e:
            st.warning(str(e))

    with st.form(f"form_alta_coord_{n}"):
        datos = _form_datos(f"coord{n}")
        enviar = st.form_submit_button("💾 Guardar lote")

    if enviar:
        _guardar_desde_form(datos, geom)


def _vista_alta():

    df = listar_lotes()
    n = st.session_state.get("lotes_alta_n", 0)

    modo = st.radio(
        "¿Cómo querés ubicar el lote?",
        [
            "✏️ Dibujarlo en el mapa",
            "📁 Subir archivo (KML, KMZ, GeoJSON)",
            "📍 Poner coordenadas",
        ],
        key="lotes_modo_alta",
    )

    if modo.startswith("✏️"):
        _alta_dibujar(df, n)
    elif modo.startswith("📁"):
        _alta_archivo(df, n)
    else:
        _alta_coordenadas(n)


# ==========================================================
# VISTA: EDITAR EN TABLA
# ==========================================================

def _txt(valor):
    if valor is None or (not isinstance(valor, str) and pd.isna(valor)):
        return ""
    return str(valor).strip()


def _num(valor):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if pd.isna(v) else v


def _igual(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(_num(a) - _num(b)) < 0.005
    return _txt(a) == _txt(b)


def _vista_tabla():

    df = listar_lotes()

    if df.empty:
        st.info("Todavía no hay lotes para editar. Agregalos en «Agregar lotes».")
        return

    n = st.session_state.get("lotes_tabla_n", 0)
    usuario = st.session_state.get("nombre_usuario", "")

    st.caption(
        "Tocá una celda para cambiarla, como en una planilla. Podés tocar "
        "varios lotes y varias cosas a la vez: no se guarda nada hasta que "
        "apretes «Guardar cambios». Los colores del mapa siguen al Estado."
    )

    base = pd.DataFrame({
        "Lote": df["nombre"].values,
        "Campo": df["campo"].values,
        "Hectáreas": df["hectareas"].astype(float).values,
        "Cultivo": df["cultivo"].replace("", "Sin cultivo").values,
        "Campaña": df["campana"].values,
        "Estado": df["estado"].values,
        "Proceso actual": df["proceso_actual"].values,
        "Notas": df["notas"].values,
    }, index=df["id"].astype(int).values)

    cultivos = list(CULTIVOS) + sorted(
        c for c in base["Cultivo"].unique() if c not in CULTIVOS
    )
    estados = list(ESTADOS) + sorted(
        e for e in base["Estado"].unique() if e not in ESTADOS
    )

    editado = st.data_editor(
        base,
        key=f"lotes_tabla_{n}",
        hide_index=True,
        use_container_width=True,
        num_rows="fixed",
        column_config={
            "Lote": st.column_config.TextColumn("Lote", required=True),
            "Campo": st.column_config.TextColumn("Campo"),
            "Hectáreas": st.column_config.NumberColumn(
                "Hectáreas", min_value=0.0, step=0.1, format="%.1f"
            ),
            "Cultivo": st.column_config.SelectboxColumn(
                "Cultivo", options=cultivos, required=True
            ),
            "Campaña": st.column_config.TextColumn("Campaña"),
            "Estado": st.column_config.SelectboxColumn(
                "Estado", options=estados, required=True
            ),
            "Proceso actual": st.column_config.TextColumn(
                "Proceso actual", help="Ej: Pulverización: glifosato"
            ),
            "Notas": st.column_config.TextColumn("Notas"),
        },
    )

    cambios, sin_nombre = [], 0

    for lote_id in base.index:

        antes, ahora = base.loc[lote_id], editado.loc[lote_id]

        if all(_igual(antes[c], ahora[c]) for c in base.columns):
            continue

        if not _txt(ahora["Lote"]):
            sin_nombre += 1
            continue

        cultivo = _txt(ahora["Cultivo"])

        cambios.append({
            "id": int(lote_id),
            "nombre": _txt(ahora["Lote"]),
            "campo": _txt(ahora["Campo"]),
            "hectareas": _num(ahora["Hectáreas"]),
            "cultivo": "" if cultivo == "Sin cultivo" else cultivo,
            "campana": _txt(ahora["Campaña"]),
            "estado": _txt(ahora["Estado"]),
            "proceso": _txt(ahora["Proceso actual"]),
            "notas": _txt(ahora["Notas"]),
        })

    if sin_nombre:
        st.warning(
            "Hay lotes sin nombre: no se guardan hasta que les pongas uno."
        )

    if cambios:
        st.info(f"Cambiaste {len(cambios)} lote(s). Todavía no se guardó.")
    else:
        st.caption("Sin cambios por guardar.")

    b1, b2 = st.columns(2)

    with b1:
        guardar = st.button(
            "💾 Guardar cambios", type="primary",
            disabled=not cambios, key=f"lotes_tabla_guardar_{n}",
        )

    with b2:
        descartar = st.button(
            "↩️ Descartar cambios",
            disabled=not cambios, key=f"lotes_tabla_descartar_{n}",
        )

    if descartar:
        st.session_state["lotes_tabla_n"] = n + 1
        st.rerun()

    if guardar:

        ok, errores = guardar_cambios_tabla(cambios, usuario)

        st.session_state["lotes_tabla_n"] = n + 1

        if errores:
            _flash(
                f"Se guardaron {ok} lote(s). No se pudieron guardar: "
                + "; ".join(f"{nombre} ({motivo})" for nombre, motivo in errores),
                "warning",
            )
        else:
            _flash(f"✅ Se guardaron los cambios de {ok} lote(s).")

        st.rerun()


# ==========================================================
# PANTALLA PRINCIPAL
# ==========================================================

def pantalla_lotes(puede_editar=False):

    st.header("🗺️ Mapa de lotes")

    try:
        _asegurar_tablas()
    except Exception as e:
        st.error(f"No se pudo preparar la base de datos de lotes: {e}")
        return

    _mostrar_flash()

    if puede_editar:
        vista = st.radio(
            "Vista",
            ["🗺️ Mapa y estado", "✏️ Editar en tabla", "➕ Agregar lotes"],
            horizontal=True,
            label_visibility="collapsed",
            key="lotes_vista",
        )
    else:
        vista = "🗺️ Mapa y estado"

    if vista.startswith("🗺️"):
        _vista_mapa(puede_editar)
    elif vista.startswith("✏️"):
        _vista_tabla()
    else:
        _vista_alta()

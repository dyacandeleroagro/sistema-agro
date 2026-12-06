import hashlib
import html
import json

import pandas as pd
import streamlit as st

from database import get_conn
from rendimiento_pdf import (
    campana_de,
    leer_informe_capa,
    productividad,
    zona_baja,
)

try:
    import folium
    from streamlit_folium import st_folium

    FOLIUM_OK = True
except Exception:
    FOLIUM_OK = False

C_VERDE = "#2E7D32"
C_AMARILLO = "#F9A825"
C_ROJO = "#C62828"
C_OSCURO = "#1E4620"

SATELITE_URL = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)


# ==========================================================
# FORMATO
# ==========================================================

def _n(valor, dec=2):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return "-"
    if pd.isna(v):
        return "-"
    return f"{v:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fecha(valor):
    try:
        return pd.to_datetime(valor).strftime("%d/%m/%Y")
    except Exception:
        return "-"


def _flash(msg, tipo="success"):
    st.session_state["_rend_flash"] = (tipo, msg)


def _mostrar_flash():
    f = st.session_state.pop("_rend_flash", None)
    if f:
        getattr(st, f[0])(f[1])


def _banner(titulo, ayuda, color):
    st.markdown(
        f"""
        <div style="background:{color};color:#FFFFFF;padding:10px 16px;
                    border-radius:8px;margin:22px 0 4px 0;
                    font-size:1.1rem;font-weight:800;">{titulo}</div>
        <div style="opacity:0.75;font-size:0.9rem;margin-bottom:10px;">
            {ayuda}</div>
        """,
        unsafe_allow_html=True
    )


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

    if st.session_state.get("_rend_tablas_ok"):
        return

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS rendimientos (
                id BIGSERIAL PRIMARY KEY,
                huella TEXT NOT NULL UNIQUE,
                capa TEXT NOT NULL DEFAULT '',
                cliente TEXT NOT NULL DEFAULT '',
                campo TEXT NOT NULL DEFAULT '',
                lote TEXT NOT NULL DEFAULT '',
                actividad TEXT NOT NULL DEFAULT '',
                cultivo TEXT NOT NULL DEFAULT '',
                variedad TEXT NOT NULL DEFAULT '',
                fecha_inicio TIMESTAMP,
                fecha_fin TIMESTAMP,
                area_ha NUMERIC(14,3) NOT NULL DEFAULT 0,
                media NUMERIC(14,3),
                total NUMERIC(14,3),
                unidad TEXT NOT NULL DEFAULT '',
                equipo TEXT NOT NULL DEFAULT '',
                operario TEXT NOT NULL DEFAULT '',
                duracion_h NUMERIC(10,2),
                lat DOUBLE PRECISION,
                lon DOUBLE PRECISION,
                leyenda TEXT NOT NULL DEFAULT '[]',
                imagen BYTEA,
                notas TEXT NOT NULL DEFAULT '',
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

    st.session_state["_rend_tablas_ok"] = True


def _iso(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


def guardar_informe(d, usuario=""):
    """Devuelve el id nuevo, o None si ese informe ya estaba cargado."""

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            INSERT INTO rendimientos
            (huella, capa, cliente, campo, lote, actividad, cultivo, variedad,
             fecha_inicio, fecha_fin, area_ha, media, total, unidad, equipo,
             operario, duracion_h, lat, lon, leyenda, imagen, usuario)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (huella) DO NOTHING
            RETURNING id
        """, (
            d["huella"], d["capa"], d["cliente"], d["campo"], d["lote"],
            d["actividad"], d["cultivo"], d["variedad"],
            _iso(d["inicio"]), _iso(d["fin"]),
            d["area_ha"] or 0, d["media"], d["total"], d["unidad"],
            d["equipo"], d["operario"], d["duracion_h"], d["lat"], d["lon"],
            json.dumps(d["leyenda"]), d["imagen"], usuario,
        ))

        fila = cur.fetchone()

        conn.commit()
        cur.close()

        return fila[0] if fila else None

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def huellas_guardadas():
    df = _consultar("SELECT huella FROM rendimientos")
    return set(df["huella"].tolist())


def listar_informes():

    df = _consultar("""
        SELECT id, capa, cliente, campo, lote, actividad, cultivo, variedad,
               fecha_inicio, fecha_fin, area_ha, media, total, unidad, equipo,
               operario, duracion_h, lat, lon, notas
        FROM rendimientos
        ORDER BY fecha_inicio DESC, id DESC
    """)

    for col in ("area_ha", "media", "total", "duracion_h", "lat", "lon"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df["fecha_inicio"] = pd.to_datetime(df["fecha_inicio"], errors="coerce")
    df["campana"] = df["fecha_inicio"].map(
        lambda f: campana_de(f) if pd.notna(f) else ""
    )

    return df


def cargar_informe(informe_id):

    df = _consultar(
        "SELECT leyenda, imagen FROM rendimientos WHERE id = %s",
        (int(informe_id),)
    )

    if df.empty:
        return [], None

    leyenda = json.loads(df.iloc[0]["leyenda"] or "[]")
    imagen = df.iloc[0]["imagen"]

    return leyenda, (bytes(imagen) if imagen is not None else None)


def guardar_notas(informe_id, notas):

    conn = get_conn()

    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE rendimientos SET notas = %s WHERE id = %s",
            (notas.strip(), int(informe_id))
        )
        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def actualizar_informe(
    informe_id, cliente, campo, lote, cultivo, variedad, notas
):

    conn = get_conn()

    try:
        cur = conn.cursor()
        cur.execute("""
            UPDATE rendimientos
            SET cliente = %s, campo = %s, lote = %s, cultivo = %s,
                variedad = %s, notas = %s
            WHERE id = %s
        """, (
            cliente.strip(), campo.strip(), lote.strip(), cultivo.strip(),
            variedad.strip(), notas.strip(), int(informe_id),
        ))
        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def eliminar_informe(informe_id):

    conn = get_conn()

    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM rendimientos WHERE id = %s", (int(informe_id),))
        conn.commit()
        cur.close()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


# ==========================================================
# CÁLCULOS PARA MOSTRAR
# ==========================================================

def _con_rendimiento(df):
    return df[df["total"].notna() & (df["area_ha"] > 0)]


def _agrupar(df, por):

    base = _con_rendimiento(df)

    if base.empty:
        return pd.DataFrame()

    g = base.groupby(por).agg(
        informes=("id", "count"),
        ha=("area_ha", "sum"),
        t=("total", "sum"),
        horas=("duracion_h", "sum"),
    )

    g["media"] = g["t"] / g["ha"]
    g["ha_h"] = (g["ha"] / g["horas"]).where(g["horas"] > 0)

    return g.reset_index()


def _color_vs_promedio(media, promedio):

    if not promedio or pd.isna(media):
        return C_AMARILLO

    if media >= promedio * 1.08:
        return C_VERDE

    if media <= promedio * 0.92:
        return C_ROJO

    return C_AMARILLO


def _etiqueta(fila):
    return (
        f"{_fecha(fila['fecha_inicio'])} · "
        f"{fila['cliente'] or 'Sin cliente'} · "
        f"{fila['campo']} / {fila['lote']} · {fila['cultivo']} · "
        f"{_n(fila['media'])} {fila['unidad']}"
    )


# ==========================================================
# MAPA GENERAL
# ==========================================================

def _mostrar_mapa(m, key, alto=420):
    try:
        return st_folium(
            m, height=alto, use_container_width=True,
            returned_objects=[], key=key,
        )
    except TypeError:
        return st_folium(
            m, height=alto, width=700, returned_objects=[], key=key,
        )


def _mapa_general(df):

    base = df[df["lat"].notna() & df["lon"].notna()]

    if base.empty:
        return

    promedios = {}
    for cultivo, sub in _con_rendimiento(base).groupby("cultivo"):
        promedios[cultivo] = sub["total"].sum() / sub["area_ha"].sum()

    if not FOLIUM_OK:
        pts = pd.DataFrame({
            "lat": base["lat"], "lon": base["lon"],
            "color": [
                _color_vs_promedio(r["media"], promedios.get(r["cultivo"]))
                for _, r in base.iterrows()
            ],
        })
        st.map(pts, latitude="lat", longitude="lon", color="color", size=80)
        return

    m = folium.Map(
        location=[base["lat"].mean(), base["lon"].mean()],
        zoom_start=10, tiles=None, control_scale=True,
    )

    folium.TileLayer(
        tiles=SATELITE_URL,
        attr="Imágenes © Esri, Maxar, Earthstar Geographics",
        name="🛰️ Satélite", max_zoom=19,
    ).add_to(m)

    folium.TileLayer("OpenStreetMap", name="🗺️ Calles").add_to(m)

    for _, r in base.iterrows():

        color = _color_vs_promedio(r["media"], promedios.get(r["cultivo"]))

        texto = (
            f"<b>{html.escape(str(r['lote']))}</b><br>"
            f"{html.escape(str(r['cliente'] or ''))}<br>"
            f"{html.escape(str(r['cultivo']))}: "
            f"<b>{_n(r['media'])} {html.escape(str(r['unidad']))}</b><br>"
            f"{_n(r['area_ha'], 1)} ha · {_fecha(r['fecha_inicio'])}"
        )

        folium.CircleMarker(
            location=[r["lat"], r["lon"]],
            radius=11, color="#FFFFFF", weight=2,
            fill=True, fill_color=color, fill_opacity=0.95,
            tooltip=folium.Tooltip(
                f"{html.escape(str(r['lote']))}: {_n(r['media'])}",
                permanent=True,
            ),
            popup=folium.Popup(texto, max_width=260),
        ).add_to(m)

    lim = [[base["lat"].min(), base["lon"].min()],
           [base["lat"].max(), base["lon"].max()]]
    m.fit_bounds(lim, padding=(30, 30), max_zoom=14)

    folium.LayerControl(collapsed=True).add_to(m)

    _mostrar_mapa(m, key=f"mapa_rend_{len(base)}_{int(base['id'].sum())}")


# ==========================================================
# GRÁFICOS
# ==========================================================

def _grafico_comparacion(df, promedio):

    datos = pd.DataFrame({
        "Informe": [
            f"{r['lote']} · {r['cliente'] or 'Sin cliente'} · "
            f"{_fecha(r['fecha_inicio'])}" for _, r in df.iterrows()
        ],
        "Media": df["media"].values,
        "Color": [
            _color_vs_promedio(m, promedio) for m in df["media"].values
        ],
        "Detalle": [
            f"{_n(m)} t/ha · {_n(h, 1)} ha"
            for m, h in zip(df["media"], df["area_ha"])
        ],
    })

    orden = datos.sort_values("Media", ascending=False)["Informe"].tolist()

    spec = {
        "height": {"step": 30},
        "layer": [
            {
                "mark": {"type": "bar", "cornerRadiusEnd": 3},
                "encoding": {
                    "y": {
                        "field": "Informe", "type": "nominal",
                        "sort": orden,
                        "axis": {"title": None, "labelLimit": 190},
                    },
                    "x": {
                        "field": "Media", "type": "quantitative",
                        "axis": {"title": "Rendimiento medio (t/ha)"},
                    },
                    "color": {
                        "field": "Color", "type": "nominal",
                        "scale": None, "legend": None,
                    },
                    "tooltip": [
                        {"field": "Informe", "type": "nominal"},
                        {"field": "Detalle", "type": "nominal",
                         "title": "Rendimiento"},
                    ],
                },
            },
            {
                "mark": {"type": "rule", "color": "#888888",
                         "strokeDash": [5, 4], "strokeWidth": 2},
                "encoding": {"x": {"datum": float(promedio)}},
            },
        ],
    }

    st.vega_lite_chart(datos, spec, use_container_width=True)


def _grafico_leyenda(leyenda):

    clases = sorted(leyenda, key=lambda c: c["desde"], reverse=True)
    total = sum(c["ha"] for c in clases) or 1.0

    datos = pd.DataFrame({
        "Clase": [f"{_n(c['desde'])} a {_n(c['hasta'])}" for c in clases],
        "Hectáreas": [c["ha"] for c in clases],
        "Color": [c.get("color", "#888888") for c in clases],
        "Detalle": [
            f"{_n(c['ha'])} ha ({_n(c['ha'] / total * 100, 1)} %)"
            for c in clases
        ],
    })

    spec = {
        "height": {"step": 24},
        "mark": {"type": "bar", "cornerRadiusEnd": 3,
                 "stroke": "#777777", "strokeWidth": 0.5},
        "encoding": {
            "y": {
                "field": "Clase", "type": "nominal",
                "sort": datos["Clase"].tolist(),
                "axis": {"title": "Rendimiento (t/ha)"},
            },
            "x": {
                "field": "Hectáreas", "type": "quantitative",
                "axis": {"title": "Hectáreas en cada rango"},
            },
            "color": {
                "field": "Color", "type": "nominal",
                "scale": None, "legend": None,
            },
            "tooltip": [
                {"field": "Clase", "type": "nominal", "title": "t/ha"},
                {"field": "Detalle", "type": "nominal", "title": "Superficie"},
            ],
        },
    }

    st.vega_lite_chart(datos, spec, use_container_width=True)


# ==========================================================
# VISTA: INFORMES CARGADOS
# ==========================================================

def _detalle(fila, puede_editar):

    iid = int(fila["id"])

    leyenda, imagen = cargar_informe(iid)

    st.markdown(
        f'<div style="border-left:8px solid {C_OSCURO};padding:4px 14px;">'
        f'<span style="font-size:1.35rem;font-weight:800;">'
        f'{html.escape(str(fila["lote"]))}</span><br>'
        f'<span style="opacity:0.8;">{html.escape(str(fila["cliente"] or "Sin cliente"))}'
        f' · {html.escape(str(fila["campo"]))}</span><br>'
        f'<span style="font-size:0.9rem;">{html.escape(str(fila["cultivo"]))}'
        f' {html.escape(str(fila["variedad"] or ""))} · campaña '
        f'{html.escape(str(fila["campana"]))} · {_fecha(fila["fecha_inicio"])}'
        f'</span></div>',
        unsafe_allow_html=True
    )

    if imagen:
        st.image(imagen, caption="Mapa de rendimiento del informe")
        st.download_button(
            "⬇️ Descargar el mapa (imagen)",
            data=imagen,
            file_name=f"mapa_{fila['lote']}_{_fecha(fila['fecha_inicio']).replace('/', '-')}.jpg",
            mime="image/jpeg",
            key=f"dl_mapa_{iid}",
        )
    else:
        st.info("Este informe no trae imagen del mapa.")

    c1, c2 = st.columns(2)
    c1.metric("Superficie", f"{_n(fila['area_ha'], 1)} ha")
    c2.metric(f"Rendimiento medio ({fila['unidad']})", _n(fila["media"]))

    c3, c4 = st.columns(2)
    c3.metric("Producción total", f"{_n(fila['total'], 1)} t")
    c4.metric("Duración", f"{_n(fila['duracion_h'], 1)} h")

    ha_h, t_h = productividad(
        fila["area_ha"], fila["total"], fila["duracion_h"]
    )

    if ha_h:
        st.caption(
            f"Productividad de la cosechadora: {_n(ha_h)} ha por hora"
            + (f" · {_n(t_h)} t por hora." if t_h else ".")
        )

    if leyenda:

        _banner(
            "📊 CÓMO SE REPARTE EL RENDIMIENTO",
            "Cuántas hectáreas del lote cayeron en cada rango. Los colores "
            "son los mismos del mapa.",
            C_OSCURO
        )

        _grafico_leyenda(leyenda)

        ha_baja, pct_baja = zona_baja(leyenda, fila["media"])

        if ha_baja > 0:
            st.markdown(
                f'<div style="border:2px solid {C_ROJO};background:#FFEBEE;'
                f'color:#7a1515;border-radius:10px;padding:8px 12px;">'
                f'<b>Zona de bajo rendimiento:</b> {_n(ha_baja, 1)} ha '
                f'({_n(pct_baja, 1)} % del lote) rindió menos del 75 % de '
                f'la media. Conviene revisarla.</div>',
                unsafe_allow_html=True
            )

    st.caption(
        f"Equipo: {fila['equipo'] or '-'} · {fila['operario'] or '-'} · "
        f"Actividad: {fila['actividad'] or '-'}"
    )

    if puede_editar:

        with st.expander("✏️ Editar los datos de este informe"):

            st.caption(
                "Corregí el nombre del cliente, el campo o el lote si el PDF "
                "los trajo mal. La superficie y el rendimiento salen del "
                "monitor y no se cambian."
            )

            ver = f"{iid}_" + hashlib.md5(
                repr((fila['cliente'], fila['campo'], fila['lote'], fila['cultivo'],
                      fila['variedad'], fila['notas'])).encode()
            ).hexdigest()[:6]

            with st.form(f"rend_form_{ver}"):

                e1, e2 = st.columns(2)

                with e1:
                    cliente_e = st.text_input(
                        "Cliente", value=fila["cliente"] or "",
                        key=f"rend_ed_cliente_{ver}")
                    campo_e = st.text_input(
                        "Campo", value=fila["campo"] or "",
                        key=f"rend_ed_campo_{ver}")
                    lote_e = st.text_input(
                        "Lote", value=fila["lote"] or "",
                        key=f"rend_ed_lote_{ver}")

                with e2:
                    cultivo_e = st.text_input(
                        "Cultivo", value=fila["cultivo"] or "",
                        key=f"rend_ed_cultivo_{ver}")
                    variedad_e = st.text_input(
                        "Variedad", value=fila["variedad"] or "",
                        key=f"rend_ed_variedad_{ver}")

                notas_e = st.text_area(
                    "Notas", value=fila["notas"] or "",
                    key=f"rend_ed_notas_{ver}")

                if st.form_submit_button("💾 Guardar cambios"):

                    if not lote_e.strip():
                        st.warning("El informe necesita un lote.")
                    else:
                        try:
                            actualizar_informe(
                                iid, cliente_e, campo_e, lote_e,
                                cultivo_e, variedad_e, notas_e,
                            )
                            _flash("✅ Informe actualizado.")
                            st.rerun()
                        except Exception as e:
                            st.error(f"No se pudo guardar: {e}")

        with st.expander("🗑️ Eliminar el informe"):

            ok = st.checkbox(
                "Quiero eliminar este informe", key=f"rend_del_chk_{iid}"
            )

            if st.button("🗑️ Eliminar informe", disabled=not ok,
                         key=f"rend_del_btn_{iid}"):
                try:
                    eliminar_informe(iid)
                    _flash("🗑️ Informe eliminado.", "info")
                    st.rerun()
                except Exception as e:
                    st.error(f"No se pudo eliminar: {e}")

def _vista_informes(puede_editar):

    df = listar_informes()

    if df.empty:
        st.info(
            "Todavía no cargaste informes. Subí el PDF «Informe de la capa» "
            "que te da el monitor de la cosechadora."
            + (" Andá a «Subir informes»." if puede_editar else "")
        )
        return

    op_cultivo = ["Todos"] + sorted(df["cultivo"].unique().tolist())
    op_cliente = ["Todos"] + sorted(
        df["cliente"].replace("", "Sin cliente").unique().tolist()
    )
    op_campana = ["Todas"] + sorted(
        df["campana"].unique().tolist(), reverse=True
    )

    # Si borraste el último informe de algo que estaba elegido, se limpia
    # antes de crear el selector (después Streamlit no lo permite).
    for clave, opciones in (
        ("rend_f_cultivo", op_cultivo),
        ("rend_f_cliente", op_cliente),
        ("rend_f_campana", op_campana),
    ):
        if st.session_state.get(clave) not in (None, *opciones):
            st.session_state.pop(clave, None)

    f1, f2, f3 = st.columns(3)

    with f1:
        cultivo = st.selectbox("Cultivo", op_cultivo, key="rend_f_cultivo")
    with f2:
        cliente = st.selectbox("Cliente", op_cliente, key="rend_f_cliente")
    with f3:
        campana = st.selectbox("Campaña", op_campana, key="rend_f_campana")

    v = df.copy()
    v["cliente"] = v["cliente"].replace("", "Sin cliente")

    if cultivo != "Todos":
        v = v[v["cultivo"] == cultivo]
    if cliente != "Todos":
        v = v[v["cliente"] == cliente]
    if campana != "Todas":
        v = v[v["campana"] == campana]

    if v.empty:
        st.warning("No hay informes con esos filtros.")
        return

    # ---- Resumen ----

    base = _con_rendimiento(v)

    _banner("📌 RESUMEN", "Con los filtros elegidos.", C_OSCURO)

    r1, r2, r3 = st.columns(3)
    r1.metric("Informes", len(v))
    r2.metric("Hectáreas", _n(base["area_ha"].sum(), 1))
    r3.metric("Toneladas", _n(base["total"].sum(), 1))

    por_cultivo = _agrupar(v, "cultivo")

    if not por_cultivo.empty:

        tabla = pd.DataFrame({
            "Cultivo": por_cultivo["cultivo"],
            "Informes": por_cultivo["informes"],
            "Hectáreas": por_cultivo["ha"],
            "Toneladas": por_cultivo["t"],
            "Rend. medio (t/ha)": por_cultivo["media"],
            "ha por hora": por_cultivo["ha_h"],
        })

        st.dataframe(
            tabla.style.format({
                "Hectáreas": lambda x: _n(x, 1),
                "Toneladas": lambda x: _n(x, 1),
                "Rend. medio (t/ha)": _n,
                "ha por hora": _n,
            }, na_rep="-"),
            use_container_width=True, hide_index=True,
        )

        with st.expander("Ver por cliente"):

            por_cli = _agrupar(v, "cliente")

            if not por_cli.empty:
                t2 = pd.DataFrame({
                    "Cliente": por_cli["cliente"],
                    "Informes": por_cli["informes"],
                    "Hectáreas": por_cli["ha"],
                    "Toneladas": por_cli["t"],
                })
                st.dataframe(
                    t2.style.format({
                        "Hectáreas": lambda x: _n(x, 1),
                        "Toneladas": lambda x: _n(x, 1),
                    }),
                    use_container_width=True, hide_index=True,
                )

    # ---- Mapa general ----

    _banner(
        "🗺️ DÓNDE SE COSECHÓ",
        "Cada punto es un lote. 🟢 rinde más que el promedio de su cultivo, "
        "🟡 parecido, 🔴 menos.",
        C_VERDE
    )

    _mapa_general(v)

    # ---- Comparación ----

    cultivos_v = v["cultivo"].unique().tolist()

    if len(cultivos_v) == 1 and len(base) >= 2:

        promedio = base["total"].sum() / base["area_ha"].sum()

        _banner(
            "📊 COMPARACIÓN ENTRE LOTES",
            f"Rendimiento medio de cada informe de {cultivos_v[0]}. La "
            f"línea punteada es el promedio ponderado "
            f"({_n(promedio)} t/ha).",
            C_OSCURO
        )

        _grafico_comparacion(base, promedio)

    elif len(cultivos_v) > 1:
        st.caption("Elegí un cultivo para ver la comparación entre lotes.")

    # ---- Detalle ----

    _banner("🔎 ABRIR UN INFORME", "Mapa, leyenda y datos completos.", C_OSCURO)

    etiquetas = {int(r["id"]): _etiqueta(r) for _, r in v.iterrows()}

    if st.session_state.get("rend_sel") not in (None, *etiquetas):
        st.session_state.pop("rend_sel", None)

    elegido = st.selectbox(
        "Informe", list(etiquetas),
        format_func=lambda i: etiquetas[i],
        key="rend_sel",
    )

    _detalle(v[v["id"] == elegido].iloc[0], puede_editar)


# ==========================================================
# VISTA: SUBIR INFORMES
# ==========================================================

def _leer_pdf(contenido):
    return leer_informe_capa(contenido)


try:
    _leer_pdf = st.cache_data(show_spinner=False)(_leer_pdf)
except Exception:
    pass


def _vista_subir():

    n = st.session_state.get("rend_subida_n", 0)

    st.caption(
        "Subí el PDF «Informe de la capa» del monitor de rendimiento "
        "(New Holland). Podés subir varios juntos. La app lee el lote, el "
        "cliente, la superficie, el rendimiento, la leyenda y el mapa."
    )

    archivos = st.file_uploader(
        "Informes en PDF", type=["pdf"], accept_multiple_files=True,
        key=f"rend_archivos_{n}",
    )

    if not archivos:
        return

    existentes = huellas_guardadas()

    listos, nuevos = [], 0

    for a in archivos:

        try:
            d = _leer_pdf(a.getvalue())
        except ValueError as e:
            st.error(f"**{a.name}**: {e}")
            continue

        ya = d["huella"] in existentes

        listos.append(d)
        nuevos += 0 if ya else 1

        with st.expander(
            f"{'⚠️ Ya cargado · ' if ya else '✅ '}"
            f"{d['cliente'] or 'Sin cliente'} · {d['campo']} / {d['lote']} "
            f"· {d['cultivo']} · {_n(d['media'])} {d['unidad']}",
            expanded=len(archivos) == 1,
        ):
            if d["imagen"]:
                st.image(d["imagen"], width=260)

            st.markdown(
                f"**Capa:** {d['capa']}  \n"
                f"**Fecha:** {_fecha(d['inicio'])} · campaña "
                f"{campana_de(d['inicio'])}  \n"
                f"**Superficie:** {_n(d['area_ha'], 1)} ha  \n"
                f"**Rendimiento medio:** {_n(d['media'])} {d['unidad']}  \n"
                f"**Producción total:** {_n(d['total'], 1)} t  \n"
                f"**Equipo:** {d['equipo'] or '-'} · "
                f"**Duración:** {_n(d['duracion_h'], 1)} h  \n"
                f"**Clases en la leyenda:** {len(d['leyenda'])}"
            )

            if ya:
                st.caption("Este informe ya está guardado: no se vuelve a cargar.")

    if not listos:
        return

    if nuevos == 0:
        st.info("Todos esos informes ya estaban cargados.")
        return

    if st.button(f"💾 Guardar {nuevos} informe(s)", key=f"rend_guardar_{n}"):

        guardados = 0
        usuario = st.session_state.get("nombre_usuario", "")

        for d in listos:
            try:
                if guardar_informe(d, usuario):
                    guardados += 1
            except Exception as e:
                st.error(f"No se pudo guardar {d['lote']}: {e}")

        st.session_state["rend_subida_n"] = n + 1
        _flash(f"✅ {guardados} informe(s) guardado(s).")
        st.rerun()


# ==========================================================
# PANTALLA PRINCIPAL
# ==========================================================

def pantalla_rendimientos(puede_editar=False):

    st.header("🌾 Mapas de rendimiento")

    try:
        _asegurar_tablas()
    except Exception as e:
        st.error(f"No se pudo preparar la base de datos: {e}")
        return

    _mostrar_flash()

    if puede_editar:
        vista = st.radio(
            "Vista",
            ["📚 Informes cargados", "➕ Subir informes"],
            horizontal=True,
            label_visibility="collapsed",
            key="rend_vista",
        )
    else:
        vista = "📚 Informes cargados"

    if vista.startswith("📚"):
        _vista_informes(puede_editar)
    else:
        _vista_subir()

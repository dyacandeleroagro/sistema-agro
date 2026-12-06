import hashlib
import io
import zipfile

import pandas as pd
import streamlit as st

from database import get_conn
from comprobante_oficial import (
    EXTENSIONES,
    generar_comprobante_oficial,
    nombre_archivo,
    sugerir_destinatario,
    vista_previa_png,
)

# Estas dos son lentas: se calculan una sola vez por archivo.
try:
    _generar = st.cache_data(show_spinner=False)(generar_comprobante_oficial)
    _vista = st.cache_data(show_spinner=False)(vista_previa_png)
except Exception:
    _generar = generar_comprobante_oficial
    _vista = vista_previa_png


# ==========================================================
# BASE DE DATOS (historial de lo que se descargó)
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

    if st.session_state.get("_comp_tablas_ok"):
        return

    conn = get_conn()

    try:
        cur = conn.cursor()

        cur.execute("""
            CREATE TABLE IF NOT EXISTS comprobantes_oficiales (
                id BIGSERIAL PRIMARY KEY,
                huella TEXT NOT NULL UNIQUE,
                nombre TEXT NOT NULL DEFAULT '',
                destinatario TEXT NOT NULL DEFAULT '',
                pdf BYTEA NOT NULL,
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

    st.session_state["_comp_tablas_ok"] = True


def registrar_descarga(nombre, destinatario, pdf, usuario=""):
    """
    Guarda una copia en el historial. Si ese mismo PDF ya estaba, no lo
    duplica. Nunca interrumpe la descarga: si falla, sigue de largo.
    """

    try:
        huella = hashlib.sha1(pdf).hexdigest()

        conn = get_conn()

        try:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO comprobantes_oficiales
                (huella, nombre, destinatario, pdf, usuario)
                VALUES (%s,%s,%s,%s,%s)
                ON CONFLICT (huella) DO NOTHING
            """, (huella, nombre, (destinatario or "").strip(), pdf, usuario))
            conn.commit()
            cur.close()

        except Exception:
            conn.rollback()
            raise

        finally:
            conn.close()

    except Exception:
        pass


def registrar_varios(items, usuario=""):
    for nombre, destinatario, pdf in items:
        registrar_descarga(nombre, destinatario, pdf, usuario)


def listar_historial(limite=60):

    df = _consultar("""
        SELECT id, nombre, destinatario, usuario, creado_en
        FROM comprobantes_oficiales
        ORDER BY id DESC
        LIMIT %s
    """, (limite,))

    df["creado_en"] = pd.to_datetime(df["creado_en"], errors="coerce")

    return df


def cargar_pdf(comprobante_id):

    df = _consultar(
        "SELECT pdf FROM comprobantes_oficiales WHERE id = %s",
        (int(comprobante_id),)
    )

    return bytes(df.iloc[0]["pdf"]) if not df.empty else None


# ==========================================================
# PANTALLA
# ==========================================================

def _vista_crear():

    n = st.session_state.get("comp_n", 0)
    usuario = st.session_state.get("nombre_usuario", "")

    st.caption(
        "Subí el comprobante de pago tal como te lo dio el banco (captura de "
        "pantalla, foto o PDF). Se coloca en la hoja oficial de la empresa, "
        "con los datos y el logo, y lo descargás listo para mandar. "
        "El comprobante original queda exactamente igual, sin cambios."
    )

    archivos = st.file_uploader(
        "Comprobantes de pago",
        type=list(EXTENSIONES),
        accept_multiple_files=True,
        key=f"comp_archivos_{n}",
    )

    if not archivos:
        return

    listos = []

    for a in archivos:

        contenido = a.getvalue()
        clave = hashlib.sha1(contenido).hexdigest()[:10]

        try:
            pdf = _generar(contenido, a.name)
        except ValueError as e:
            st.error(f"**{a.name}**: {e}")
            continue

        with st.expander(f"📄 {a.name}", expanded=len(archivos) == 1):

            destinatario = st.text_input(
                "Destinatario o referencia (opcional)",
                value=sugerir_destinatario(contenido, a.name),
                placeholder="Ej: Servicios del Este",
                help="Se agrega al nombre del archivo para encontrarlo fácil.",
                key=f"comp_dest_{clave}",
            )

            nombre = nombre_archivo(destinatario)

            st.image(_vista(pdf), width=340, caption="Así queda el documento")

            st.download_button(
                "⬇️ DESCARGAR PDF OFICIAL",
                data=pdf,
                file_name=nombre,
                mime="application/pdf",
                type="primary",
                key=f"comp_dl_{clave}",
                on_click=registrar_descarga,
                args=(nombre, destinatario, pdf, usuario),
            )

            st.caption(f"Se guarda como: {nombre}")

        listos.append((nombre, destinatario, pdf))

    if len(listos) > 1:

        buffer = io.BytesIO()
        usados = {}

        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            for nombre, _, pdf in listos:
                usados[nombre] = usados.get(nombre, 0) + 1
                destino = (
                    nombre if usados[nombre] == 1
                    else nombre.replace(".pdf", f"_{usados[nombre]}.pdf")
                )
                z.writestr(destino, pdf)

        st.download_button(
            f"⬇️ Descargar los {len(listos)} en un ZIP",
            data=buffer.getvalue(),
            file_name="Comprobantes_oficiales.zip",
            mime="application/zip",
            key=f"comp_zip_{n}",
            on_click=registrar_varios,
            args=(listos, usuario),
        )


def _vista_historial():

    df = listar_historial()

    if df.empty:
        st.info(
            "Todavía no hay comprobantes en el historial. Aparecen acá "
            "cuando los descargás."
        )
        return

    st.dataframe(
        pd.DataFrame({
            "Fecha": df["creado_en"].dt.strftime("%d/%m/%Y %H:%M"),
            "Archivo": df["nombre"],
            "Destinatario": df["destinatario"].replace("", "-"),
            "Quién": df["usuario"].replace("", "-"),
        }),
        use_container_width=True,
        hide_index=True,
    )

    etiquetas = {
        int(r["id"]): f"{r['creado_en']:%d/%m/%Y %H:%M} · {r['nombre']}"
        for _, r in df.iterrows()
    }

    if st.session_state.get("comp_hist_sel") not in (None, *etiquetas):
        st.session_state.pop("comp_hist_sel", None)

    elegido = st.selectbox(
        "Volver a descargar uno",
        list(etiquetas),
        format_func=lambda i: etiquetas[i],
        key="comp_hist_sel",
    )

    pdf = cargar_pdf(elegido)

    if pdf is None:
        st.warning("No se encontró ese comprobante.")
        return

    st.image(_vista(pdf), width=340)

    st.download_button(
        "⬇️ Descargar de nuevo",
        data=pdf,
        file_name=df[df["id"] == elegido].iloc[0]["nombre"],
        mime="application/pdf",
        key=f"comp_hist_dl_{elegido}",
    )


def pantalla_comprobantes():

    st.header("🧾 Comprobantes oficiales")

    try:
        _asegurar_tablas()
    except Exception as e:
        st.error(f"No se pudo preparar la base de datos: {e}")
        return

    vista = st.radio(
        "Vista",
        ["📄 Crear comprobante oficial", "🕘 Historial"],
        horizontal=True,
        label_visibility="collapsed",
        key="comp_vista",
    )

    if vista.startswith("📄"):
        _vista_crear()
    else:
        _vista_historial()

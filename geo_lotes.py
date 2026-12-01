"""
Utilidades geográficas para el mapa de lotes (Python puro, sin Streamlit).

Una "geometría" es un diccionario GeoJSON:
  {"type": "Polygon",      "coordinates": [[[lon, lat], ...], <huecos>...]}
  {"type": "MultiPolygon", "coordinates": [[[[lon, lat], ...]], ...]}
  {"type": "Point",        "coordinates": [lon, lat]}
"""

import io
import json
import math
import re
import zipfile
import xml.etree.ElementTree as ET

RADIO_TIERRA_M = 6371008.8
MAX_BYTES_ARCHIVO = 20 * 1024 * 1024

CLAVES_NOMBRE = ("name", "nombre", "Name", "NOMBRE", "Nombre", "lote", "Lote", "LOTE")


# ----------------------------------------------------------
# Validación y normalización
# ----------------------------------------------------------

def _limpiar_punto(c):
    if not isinstance(c, (list, tuple)) or len(c) < 2:
        raise ValueError("Hay un punto sin latitud o longitud.")

    lon, lat = float(c[0]), float(c[1])

    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        raise ValueError(
            "Hay coordenadas fuera de rango. ¿Latitud y longitud al revés?"
        )

    return [lon, lat]


def _limpiar_anillo(coords):
    anillo = [_limpiar_punto(c) for c in coords]

    if len(anillo) < 3:
        raise ValueError("Un contorno necesita al menos 3 puntos.")

    if anillo[0] != anillo[-1]:
        anillo.append(list(anillo[0]))

    if len(anillo) < 4:
        raise ValueError("Un contorno necesita al menos 3 puntos distintos.")

    return anillo


def normalizar_geometria(geom):
    """
    Devuelve la geometría en 2D (sin altura) y con los anillos cerrados.
    Acepta Polygon, MultiPolygon y Point. Lanza ValueError si no sirve.
    """

    if not isinstance(geom, dict):
        raise ValueError("La geometría no es válida.")

    tipo = geom.get("type")
    coords = geom.get("coordinates")

    if tipo == "Point":
        return {"type": "Point", "coordinates": _limpiar_punto(coords)}

    if tipo == "Polygon":
        if not coords:
            raise ValueError("El polígono está vacío.")
        return {
            "type": "Polygon",
            "coordinates": [_limpiar_anillo(a) for a in coords],
        }

    if tipo == "MultiPolygon":
        if not coords:
            raise ValueError("El multipolígono está vacío.")
        return {
            "type": "MultiPolygon",
            "coordinates": [
                [_limpiar_anillo(a) for a in poligono]
                for poligono in coords
            ],
        }

    raise ValueError(
        f"Tipo de figura no soportado: {tipo}. Usá polígonos o puntos."
    )


# ----------------------------------------------------------
# Superficie y centro
# ----------------------------------------------------------

def _proyectar(anillo, lat0):
    k = math.cos(math.radians(lat0))
    return [
        (
            math.radians(lon) * RADIO_TIERRA_M * k,
            math.radians(lat) * RADIO_TIERRA_M,
        )
        for lon, lat in anillo
    ]


def _area_anillo_m2(anillo, lat0):
    pts = _proyectar(anillo, lat0)
    suma = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        suma += x1 * y2 - x2 * y1
    return abs(suma) / 2.0


def _poligonos(geom):
    if geom["type"] == "Polygon":
        return [geom["coordinates"]]
    if geom["type"] == "MultiPolygon":
        return geom["coordinates"]
    return []


def area_ha(geom):
    """Superficie en hectáreas (error menor al 0,1 % en tamaños de lote)."""

    total_m2 = 0.0

    for poligono in _poligonos(geom):
        exterior = poligono[0]
        lat0 = sum(p[1] for p in exterior) / len(exterior)

        m2 = _area_anillo_m2(exterior, lat0)

        for hueco in poligono[1:]:
            m2 -= _area_anillo_m2(hueco, lat0)

        total_m2 += max(m2, 0.0)

    return total_m2 / 10_000.0


def centroide(geom):
    """Devuelve (lat, lon) del centro de la figura."""

    if geom["type"] == "Point":
        lon, lat = geom["coordinates"]
        return lat, lon

    sx = sy = sa = 0.0
    puntos = []

    for poligono in _poligonos(geom):
        exterior = poligono[0]
        puntos.extend(exterior)

        lat0 = sum(p[1] for p in exterior) / len(exterior)
        k = math.cos(math.radians(lat0))
        pts = _proyectar(exterior, lat0)

        a = 0.0
        cx = cy = 0.0
        for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
            cruz = x1 * y2 - x2 * y1
            a += cruz
            cx += (x1 + x2) * cruz
            cy += (y1 + y2) * cruz

        a /= 2.0

        if abs(a) > 1e-9:
            cx /= 6.0 * a
            cy /= 6.0 * a
            lat = math.degrees(cy / RADIO_TIERRA_M)
            lon = math.degrees(cx / (RADIO_TIERRA_M * k))
            peso = abs(a)
            sx += lon * peso
            sy += lat * peso
            sa += peso

    if sa > 0:
        return sy / sa, sx / sa

    lon = sum(p[0] for p in puntos) / len(puntos)
    lat = sum(p[1] for p in puntos) / len(puntos)
    return lat, lon


def limites(geometrias):
    """(sur, oeste, norte, este) de una lista de geometrías, o None."""

    lats, lons = [], []

    def recorrer(c):
        if isinstance(c, (list, tuple)):
            if len(c) >= 2 and isinstance(c[0], (int, float)):
                lons.append(c[0])
                lats.append(c[1])
            else:
                for x in c:
                    recorrer(x)

    for g in geometrias:
        if g:
            recorrer(g["coordinates"])

    if not lats:
        return None

    return min(lats), min(lons), max(lats), max(lons)


# ----------------------------------------------------------
# Coordenadas pegadas (por ejemplo desde Google Maps)
# ----------------------------------------------------------

def parsear_coordenadas(texto):
    """
    '-33.123456, -62.654321' -> (lat, lon). Lanza ValueError si no se entiende.
    """

    limpio = str(texto or "").replace("−", "-").replace("\u2212", "-")

    numeros = re.findall(r"-?\d+(?:\.\d+)?", limpio)

    if len(numeros) != 2:
        raise ValueError(
            "No pude leer las coordenadas. Pegá algo como: -33.123456, -62.654321"
        )

    lat, lon = float(numeros[0]), float(numeros[1])

    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Las coordenadas están fuera de rango.")

    return lat, lon


# ----------------------------------------------------------
# Lectura de archivos: KML, KMZ y GeoJSON
# ----------------------------------------------------------

def _sin_ns(tag):
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _coords_kml(texto):
    puntos = []
    for tramo in (texto or "").split():
        partes = tramo.split(",")
        if len(partes) >= 2:
            puntos.append([float(partes[0]), float(partes[1])])
    return puntos


def _hijo(elem, nombre):
    for h in elem:
        if _sin_ns(h.tag) == nombre:
            return h
    return None


def _poligono_kml(poly):
    anillos = []

    exterior = _hijo(poly, "outerBoundaryIs")
    if exterior is None:
        return None

    for e in exterior.iter():
        if _sin_ns(e.tag) == "coordinates":
            anillos.append(_coords_kml(e.text))
            break

    for interior in poly:
        if _sin_ns(interior.tag) == "innerBoundaryIs":
            for e in interior.iter():
                if _sin_ns(e.tag) == "coordinates":
                    anillos.append(_coords_kml(e.text))
                    break

    return anillos if anillos and anillos[0] else None


def _parsear_kml(contenido):

    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", contenido, re.IGNORECASE):
        raise ValueError("El archivo KML contiene definiciones no permitidas.")

    try:
        raiz = ET.fromstring(contenido)
    except ET.ParseError as e:
        raise ValueError(f"No se pudo leer el KML: {e}")

    resultado = []

    for pm in raiz.iter():
        if _sin_ns(pm.tag) != "Placemark":
            continue

        nombre = None
        h = _hijo(pm, "name")
        if h is not None and h.text:
            nombre = h.text.strip()

        poligonos = []
        punto = None

        for e in pm.iter():
            etiqueta = _sin_ns(e.tag)

            if etiqueta == "Polygon":
                anillos = _poligono_kml(e)
                if anillos:
                    poligonos.append(anillos)

            elif etiqueta == "Point" and punto is None:
                for c in e.iter():
                    if _sin_ns(c.tag) == "coordinates":
                        pts = _coords_kml(c.text)
                        if pts:
                            punto = pts[0]
                        break

        if len(poligonos) == 1:
            geom = {"type": "Polygon", "coordinates": poligonos[0]}
        elif len(poligonos) > 1:
            geom = {"type": "MultiPolygon", "coordinates": poligonos}
        elif punto is not None:
            geom = {"type": "Point", "coordinates": punto}
        else:
            continue

        resultado.append({"nombre": nombre, "geometry": geom})

    return resultado


def _nombre_geojson(props):
    if isinstance(props, dict):
        for clave in CLAVES_NOMBRE:
            valor = props.get(clave)
            if valor not in (None, ""):
                return str(valor).strip()
    return None


def _parsear_geojson(contenido):

    try:
        datos = json.loads(contenido.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"No se pudo leer el GeoJSON: {e}")

    if not isinstance(datos, dict):
        raise ValueError("El GeoJSON no tiene el formato esperado.")

    tipo = datos.get("type")

    if tipo == "FeatureCollection":
        features = datos.get("features") or []
    elif tipo == "Feature":
        features = [datos]
    else:
        features = [{"type": "Feature", "properties": {}, "geometry": datos}]

    resultado = []

    for f in features:
        geom = (f or {}).get("geometry")
        if not geom:
            continue

        if geom.get("type") == "GeometryCollection":
            partes = geom.get("geometries") or []
        else:
            partes = [geom]

        for g in partes:
            if g.get("type") in ("Polygon", "MultiPolygon", "Point"):
                resultado.append({
                    "nombre": _nombre_geojson((f or {}).get("properties")),
                    "geometry": g,
                })

    return resultado


def leer_archivo_geografico(nombre_archivo, contenido):
    """
    Lee un archivo .kml, .kmz, .geojson o .json y devuelve:
      [{"nombre": str, "geometry": dict}, ...]
    Los lotes sin nombre quedan como "Lote 1", "Lote 2", ...
    Lanza ValueError con un mensaje claro si algo no sirve.
    """

    if len(contenido) > MAX_BYTES_ARCHIVO:
        raise ValueError("El archivo es demasiado grande (máximo 20 MB).")

    ext = str(nombre_archivo).lower().rsplit(".", 1)[-1]

    if ext == "kmz":
        try:
            with zipfile.ZipFile(io.BytesIO(contenido)) as zf:
                kmls = [n for n in zf.namelist() if n.lower().endswith(".kml")]
                if not kmls:
                    raise ValueError("El KMZ no contiene ningún archivo KML.")
                with zf.open(kmls[0]) as f:
                    datos = f.read(MAX_BYTES_ARCHIVO + 1)
                if len(datos) > MAX_BYTES_ARCHIVO:
                    raise ValueError("El contenido del KMZ es demasiado grande.")
        except zipfile.BadZipFile:
            raise ValueError("El archivo KMZ está dañado o no es un KMZ.")
        crudos = _parsear_kml(datos)

    elif ext == "kml":
        crudos = _parsear_kml(contenido)

    elif ext in ("geojson", "json"):
        crudos = _parsear_geojson(contenido)

    else:
        raise ValueError("Formato no soportado. Subí un KML, KMZ o GeoJSON.")

    resultado = []

    for i, item in enumerate(crudos, start=1):
        try:
            geom = normalizar_geometria(item["geometry"])
        except ValueError:
            continue

        resultado.append({
            "nombre": item["nombre"] or f"Lote {i}",
            "geometry": geom,
        })

    if not resultado:
        raise ValueError(
            "No encontré lotes en el archivo. Tienen que ser polígonos o puntos."
        )

    return resultado

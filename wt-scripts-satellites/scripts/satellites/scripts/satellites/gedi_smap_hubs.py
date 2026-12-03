#!/usr/bin/env python3
"""
World Twin - cache satellites GEDI L4A et SMAP L4 pour les 7 hubs pilotes.

Sortie : 02-prototypage/world-twin/cache-satellite/gedi-hubs.json et smap-hubs.json
Donnees 100 pour cent publiques (NASA), aucune donnee proprietaire.

Jeton : variable d'environnement EARTHDATA_TOKEN (secret GitHub EARTHDATA_TOKEN).
Le jeton Earthdata expire 60 jours apres sa creation : en cas d'erreur 401,
regenerer un jeton sur https://urs.earthdata.nasa.gov (profil, Generate Token)
puis mettre a jour le secret GitHub.

Prerequis licences : accepter une fois la licence de GEDI04_A (GEDI L4A AGB
Density V3) et de SPL4SMGP (SMAP L4) dans https://search.earthdata.nasa.gov.
"""

import datetime as dt
import glob
import json
import os
import shutil

import earthaccess
import h5py
import numpy as np

OUT_DIR = "02-prototypage/world-twin/cache-satellite"
RAYON_KM = 25.0
GEDI_MAX_GRANULES = 4          # orbites les plus recents par hub
GEDI_SENS_MIN = 0.95           # sensibilite recommandee par le LPDAAC/L4A
SMAP_N_JOURS = 3              # fenetre de recherche du granule global le plus recent

HUBS = [
    {"id": "fr-rhone", "lon": 4.81, "lat": 44.23},
    {"id": "ch-leman", "lon": 6.73, "lat": 46.50},
    {"id": "it-puglia", "lon": 15.54, "lat": 41.48},
    {"id": "es-extremadura", "lon": -6.97, "lat": 38.89},
    {"id": "ar-cuyo", "lon": -68.90, "lat": -32.95},
    {"id": "ar-misiones", "lon": -55.83, "lat": -27.45},
    {"id": "ma-atlas", "lon": -5.55, "lat": 33.89},
]

NOW = dt.datetime.now(dt.timezone.utc)


def haversine_km(lon1, lat1, lon2, lat2):
    r = 6371.0088
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp = p2 - p1
    dl = np.radians(lon2 - lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def distance_km(lon, lat, h):
    return haversine_km(np.full_like(np.asarray(lon, dtype=float), h["lon"]), np.asarray(lat, dtype=float), np.asarray(lon, dtype=float), h["lat"])


def gedi():
    out = {
        "produit": "GEDI L4A AGB Density V3 (GEDI04_A, NASA GEDI - ORNL DAAC)",
        "genere": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rayon_km": RAYON_KM,
        "sensibilite_min": GEDI_SENS_MIN,
        "unite_agbd": "Mg/ha (tonnes de biomasse aeriennes par hectare)",
        "hubs": [],
    }
    tmp = "gedi_tmp"
    os.makedirs(tmp, exist_ok=True)
    debut = (NOW - dt.timedelta(days=540)).strftime("%Y-%m-%d")
    fin = NOW.strftime("%Y-%m-%d")
    for h in HUBS:
        entry = {"id": h["id"], "lon": h["lon"], "lat": h["lat"]}
        try:
            granules = earthaccess.search_data(
                short_name="GEDI_L4A_AGB_Density_V3_2508",
                point=(h["lon"], h["lat"]),
                temporal=(debut, fin),
                max_results=8,
            )
            if not granules:
                entry["statut"] = "aucun granule sur la fenetre de 540 jours"
                out["hubs"].append(entry)
                continue
            granules = granules[:GEDI_MAX_GRANULES]
            fichiers = earthaccess.download(granules, tmp)
            empreintes = []
            for g, chemin in zip(granules, fichiers):
                try:
                    with h5py.File(chemin) as f:
                        for beam in f.keys():
                            if not beam.startswith("BEAM"):
                                continue
                            lat = f[beam]["lat_lowestmode"][:]
                            lon = f[beam]["lon_lowestmode"][:]
                            agbd = f[beam]["agbd"][:]
                            sens = f[beam]["sensitivity"][:]
                            qf = f[beam]["l4_quality_flag"][:]
                            deg = f[beam]["degrade_flag"][:]
                            masque = (
                                (qf == 1)
                                & (sens >= GEDI_SENS_MIN)
                                & (deg == 0)
                                & (agbd > -9998)
                                & (distance_km(lon, lat, h) <= RAYON_KM)
                            )
                            if not masque.any():
                                continue
                            for la, lo, ag in zip(lat[masque], lon[masque], agbd[masque]):
                                empreintes.append({
                                    "date": g["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"][:10],
                                    "lat": round(float(la), 5),
                                    "lon": round(float(lo), 5),
                                    "agbd": round(float(ag), 2),
                                })
                finally:
                    if os.path.exists(chemin):
                        os.remove(chemin)
            empreintes.sort(key=lambda e: e["date"], reverse=True)
            empreintes = empreintes[:60]
            if empreintes:
                vals = np.array([e["agbd"] for e in empreintes])
                entry["statut"] = "ok"
                entry["n_empreintes"] = len(empreintes)
                entry["agbd_moyen"] = round(float(vals.mean()), 2)
                entry["agbd_median"] = round(float(np.median(vals)), 2)
                entry["agbd_max"] = round(float(vals.max()), 2)
                entry["dates"] = [empreintes[-1]["date"], empreintes[0]["date"]]
                entry["empreintes"] = empreintes
            else:
                entry["statut"] = "aucune empreinte de qualite dans le rayon"
        except Exception as exc:  # noqa: BLE001
            entry["statut"] = "erreur"
            entry["erreur"] = str(exc)[:300]
        out["hubs"].append(entry)
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def _index_ease_2d(f, h):
    """Repli : recherche de la cellule la plus proche dans les grilles latitude/longitude."""
    candidats = [
        ("Geolocation/cell_lat", "Geolocation/cell_lon"),
        ("Geolocation/latitude", "Geolocation/longitude"),
    ]
    for klat, klon in candidats:
        if klat in f and klon in f:
            lat = f[klat][:]
            lon = f[klon][:]
            if lat.ndim == 1 and lon.ndim == 1:
                iy = int(np.abs(lat - h["lat"]).argmin())
                ix = int(np.abs(lon - h["lon"]).argmin())
                return iy, ix
            d2 = (lat - h["lat"]) ** 2 + (lon - h["lon"]) ** 2
            iy, ix = np.unravel_index(np.argmin(d2), d2.shape)
            return int(iy), int(ix)
    raise KeyError("grilles de geolocalisation SMAP introuvables")


def smap():
    out = {
        "produit": "SMAP L4 Global 3-hourly 9 km (SPL4SMGP, NASA SMAP - NSIDC)",
        "genere": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "unite": "m3/m3 (volume d'eau par volume de sol)",
        "hubs": [],
    }
    tmp = "smap_tmp"
    os.makedirs(tmp, exist_ok=True)
    debut = (NOW - dt.timedelta(days=SMAP_N_JOURS)).strftime("%Y-%m-%d")
    fin = NOW.strftime("%Y-%m-%d")
    try:
        granules = earthaccess.search_data(
            short_name="SPL4SMGP",
            temporal=(debut, fin),
            max_results=8,
        )
        if not granules:
            raise RuntimeError("aucun granule SMAP recent")
        granule = granules[-1]
        fichiers = earthaccess.download([granule], tmp)
        with h5py.File(fichiers[0]) as f:
            geo_x, geo_y = None, None
            if "Geolocation/x" in f and "Geolocation/y" in f:
                geo_x = f["Geolocation/x"][:]
                geo_y = f["Geolocation/y"][:]
            rayon_sphere = 6371228.0
            sm_surface = f["Geophysical_Data/sm_surface"]
            sm_rootzone = f["Geophysical_Data/sm_rootzone"]
            date_granule = granule["umm"]["TemporalExtent"]["RangeDateTime"]["BeginningDateTime"]
            for h in HUBS:
                entry = {"id": h["id"], "lon": h["lon"], "lat": h["lat"]}
                try:
                    if geo_x is not None and geo_y is not None:
                        x = rayon_sphere * np.radians(h["lon"])
                        y = rayon_sphere * np.sin(np.radians(h["lat"]))
                        ix = int(np.abs(geo_x - x).argmin())
                        iy = int(np.abs(geo_y - y).argmin())
                    else:
                        iy, ix = _index_ease_2d(f, h)
                    surf = float(sm_surface[iy, ix])
                    root = float(sm_rootzone[iy, ix])
                    if surf <= -100 or surf > 1.0:
                        entry["statut"] = "valeur manquante sur la cellule"
                    else:
                        entry["statut"] = "ok"
                        entry["date"] = date_granule[:16]
                        entry["sm_surface"] = round(surf, 4)
                        entry["sm_rootzone"] = round(root, 4)
                except Exception as exc:  # noqa: BLE001
                    entry["statut"] = "erreur"
                    entry["erreur"] = str(exc)[:300]
                out["hubs"].append(entry)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def main():
    jeton = os.environ.get("EARTHDATA_TOKEN", "").strip()
    if not jeton:
        raise SystemExit("EARTHDATA_TOKEN absent : creer le secret GitHub EARTHDATA_TOKEN")
    earthaccess.login(token=jeton)
    os.makedirs(OUT_DIR, exist_ok=True)
    for nom, donnees in (("gedi-hubs.json", gedi()), ("smap-hubs.json", smap())):
        chemin = os.path.join(OUT_DIR, nom)
        with open(chemin, "w", encoding="utf-8") as fd:
            json.dump(donnees, fd, ensure_ascii=False, indent=1)
        print(f"ecrit : {chemin}")


if __name__ == "__main__":
    main()

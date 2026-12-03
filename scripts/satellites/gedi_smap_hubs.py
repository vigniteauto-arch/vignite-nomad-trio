#!/usr/bin/env python3
"""
World Twin - cache satellites GEDI L4A et SMAP L4 pour les 7 hubs pilotes.

Sans earthaccess : recherche via CMR (Common Metadata Repository) puis
telechargement direct avec le jeton Earthdata en en-tete Authorization Bearer.

Sortie : 02-prototypage/world-twin/cache-satellite/gedi-hubs.json et smap-hubs.json
Donnees 100 pour cent publiques (NASA), aucune donnee proprietaire.

Jeton : variable d'environnement EARTHDATA_TOKEN (secret GitHub EARTHDATA_TOKEN).
Le jeton Earthdata expire 60 jours apres sa creation : en cas d'erreur 401,
regenerer un jeton sur https://urs.earthdata.nasa.gov (profil, Generate Token)
puis mettre a jour le secret GitHub.

Prerequis licences : accepter une fois la licence de GEDI L4A AGB Density V3
et de SPL4SMGP (SMAP L4) dans https://search.earthdata.nasa.gov.
"""

import datetime as dt
import json
import os
import shutil

import h5py
import numpy as np
import requests

OUT_DIR = "02-prototypage/world-twin/cache-satellite"
RAYON_KM = 25.0
GEDI_SENS_MIN = 0.95
GEDI_MAX_GRANULES = 3
GEDI_N_JOURS = 540
SMAP_N_JOURS = 3
CMR_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"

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


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp = p2 - p1
    dl = np.radians(lon2 - lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def distance_km(lon, lat, h):
    lon = np.asarray(lon, dtype=float)
    lat = np.asarray(lat, dtype=float)
    return haversine_km(np.full_like(lat, h["lat"]), np.full_like(lat, h["lon"]), lat, lon)


def session_jeton():
    jeton = os.environ.get("EARTHDATA_TOKEN", "").strip()
    if not jeton:
        raise SystemExit("EARTHDATA_TOKEN absent : verifier le secret GitHub EARTHDATA_TOKEN")
    session = requests.Session()
    session.headers.update({"Authorization": "Bearer " + jeton})
    return session


def chercher_granules(session, params):
    reponse = session.get(CMR_URL, params=params, timeout=60)
    reponse.raise_for_status()
    return reponse.json().get("feed", {}).get("entry", []) or []


def lien_https(granule):
    for lien in granule.get("links", []):
        href = lien.get("href", "")
        if lien.get("rel", "").endswith("data#") and href.startswith("https://"):
            return href
    return None


def telecharger(session, url, chemin):
    with session.get(url, stream=True, timeout=(30, 300)) as reponse:
        reponse.raise_for_status()
        with open(chemin, "wb") as fichier:
            for bloc in reponse.iter_content(chunk_size=1024 * 1024):
                fichier.write(bloc)


def gedi(session):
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
    debut = (NOW - dt.timedelta(days=GEDI_N_JOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fin = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    for h in HUBS:
        entry = {"id": h["id"], "lon": h["lon"], "lat": h["lat"]}
        try:
            print("GEDI hub " + h["id"] + " : recherche des orbites", flush=True)
            granules = chercher_granules(session, {
                "short_name": "GEDI_L4A_AGB_Density_V3_2508",
                "point": str(h["lon"]) + "," + str(h["lat"]),
                "temporal": debut + "," + fin,
                "page_size": 10,
                "sort_key": "-start_date",
            })
            empreintes = []
            utilisees = 0
            for granule in granules:
                if utilisees >= GEDI_MAX_GRANULES:
                    break
                url = lien_https(granule)
                if not url:
                    continue
                chemin = os.path.join(tmp, "granule.h5")
                try:
                    print("GEDI hub " + h["id"] + " : telechargement " + granule.get("producer_granule_id", "?"), flush=True)
                    telecharger(session, url, chemin)
                except Exception as exc:
                    print("GEDI hub " + h["id"] + " : telechargement refuse (" + str(exc)[:120] + ")", flush=True)
                    continue
                utilisees += 1
                date_granule = (granule.get("time_start") or "")[:10]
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
                                    "date": date_granule,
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
        print("GEDI hub " + h["id"] + " : " + entry["statut"], flush=True)
        out["hubs"].append(entry)
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def _index_ease_2d(f, h):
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


def smap(session):
    out = {
        "produit": "SMAP L4 Global 3-hourly 9 km (SPL4SMGP, NASA SMAP - NSIDC)",
        "genere": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "unite": "m3/m3 (volume d'eau par volume de sol)",
        "hubs": [],
    }
    tmp = "smap_tmp"
    os.makedirs(tmp, exist_ok=True)
    debut = (NOW - dt.timedelta(days=SMAP_N_JOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fin = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        print("SMAP : recherche du granule global le plus recent", flush=True)
        granules = chercher_granules(session, {
            "short_name": "SPL4SMGP",
            "temporal": debut + "," + fin,
            "page_size": 10,
            "sort_key": "-start_date",
        })
        if not granules:
            raise RuntimeError("aucun granule SMAP recent")
        granule = None
        for g in granules:
            if lien_https(g):
                granule = g
                break
        if granule is None:
            raise RuntimeError("aucun lien de telechargement HTTPS dans les granules SMAP")
        chemin = os.path.join(tmp, "smap.h5")
        print("SMAP : telechargement " + granule.get("producer_granule_id", "?"), flush=True)
        telecharger(session, lien_https(granule), chemin)
        date_granule = (granule.get("time_start") or "")[:16]
        with h5py.File(chemin) as f:
            geo_x, geo_y = None, None
            if "Geolocation/x" in f and "Geolocation/y" in f:
                geo_x = f["Geolocation/x"][:]
                geo_y = f["Geolocation/y"][:]
            rayon_sphere = 6371228.0
            sm_surface = f["Geophysical_Data/sm_surface"]
            sm_rootzone = f["Geophysical_Data/sm_rootzone"]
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
                        entry["date"] = date_granule
                        entry["sm_surface"] = round(surf, 4)
                        entry["sm_rootzone"] = round(root, 4)
                except Exception as exc:  # noqa: BLE001
                    entry["statut"] = "erreur"
                    entry["erreur"] = str(exc)[:300]
                print("SMAP hub " + h["id"] + " : " + entry["statut"], flush=True)
                out["hubs"].append(entry)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def main():
    session = session_jeton()
    os.makedirs(OUT_DIR, exist_ok=True)
    for nom, donnees in (("gedi-hubs.json", gedi(session)), ("smap-hubs.json", smap(session))):
        chemin = os.path.join(OUT_DIR, nom)
        with open(chemin, "w", encoding="utf-8") as fd:
            json.dump(donnees, fd, ensure_ascii=False, indent=1)
        print("ecrit : " + chemin, flush=True)


if __name__ == "__main__":
    main()

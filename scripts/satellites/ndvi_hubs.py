#!/usr/bin/env python3
"""
World Twin - cache NDVI Sentinel-2 Copernicus pour les 7 hubs pilotes.

Format conforme a la documentation officielle de la Statistical API :
evalscript avec sortie dataMask obligatoire, parametres resx/resy,
reponse dans data[].outputs.<nom>.bands.B0.stats.

Sortie : 02-prototypage/world-twin/cache-satellite/ndvi-hubs.json
Donnees 100 pour cent publiques (Copernicus Data Space Ecosystem).

Identifiants : secrets GitHub COPERNICUS_USERNAME et COPERNICUS_PASSWORD.
Important : ne pas activer la double authentification sur ce compte, la
demande de jeton automatisee ne passerait pas. Le jeton d'acces est
regenere a chaque execution, sa duree de vie est de quelques minutes.

Si les secrets sont absents, le script s'arrete proprement sans erreur
(le workflow reste vert tant que Copernicus n'est pas configure).
"""

import datetime as dt
import json
import os
import time

import requests

OUT_DIR = "02-prototypage/world-twin/cache-satellite"
DEMI_DEGRE_LON = 0.05   # environ 5 km a ces latitudes
DEMI_DEGRE_LAT = 0.045
JOURS_FENETRE = 90
INTERVALLE = "P10D"
NUAGE_MAX = 0.4

HUBS = [
    {"id": "fr-rhone", "lon": 4.81, "lat": 44.23},
    {"id": "ch-leman", "lon": 6.73, "lat": 46.50},
    {"id": "it-puglia", "lon": 15.54, "lat": 41.48},
    {"id": "es-extremadura", "lon": -6.97, "lat": 38.89},
    {"id": "ar-cuyo", "lon": -68.90, "lat": -32.95},
    {"id": "ar-misiones", "lon": -55.83, "lat": -27.45},
    {"id": "ma-atlas", "lon": -5.55, "lat": 33.89},
]

EVALSCRIPT = """//VERSION=3
function setup() {
  return {
    input: [{ bands: ["B04", "B08", "dataMask"] }],
    output: [
      { id: "ndvi", bands: 1, sampleType: "FLOAT32" },
      { id: "dataMask", bands: 1 }
    ]
  };
}
function evaluatePixel(samples) {
  return { ndvi: [index(samples.B08, samples.B04)], dataMask: [samples.dataMask] };
}
"""


def jeton_acces(utilisateur, mot_de_passe):
    reponse = requests.post(
        "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token",
        data={
            "client_id": "cdse-public",
            "username": utilisateur,
            "password": mot_de_passe,
            "grant_type": "password",
        },
        timeout=60,
    )
    reponse.raise_for_status()
    return reponse.json()["access_token"]


def ndvi_hub(jeton, hub, debut, fin):
    lon, lat = hub["lon"], hub["lat"]
    polygone = [
        [lon - DEMI_DEGRE_LON, lat - DEMI_DEGRE_LAT],
        [lon + DEMI_DEGRE_LON, lat - DEMI_DEGRE_LAT],
        [lon + DEMI_DEGRE_LON, lat + DEMI_DEGRE_LAT],
        [lon - DEMI_DEGRE_LON, lat + DEMI_DEGRE_LAT],
        [lon - DEMI_DEGRE_LON, lat - DEMI_DEGRE_LAT],
    ]
    corps = {
        "input": {
            "bounds": {"geometry": {"type": "Polygon", "coordinates": [polygone]}},
            "data": [
                {
                    "type": "sentinel-2-l2a",
                    "dataFilter": {
                        "timeRange": {"from": debut, "to": fin},
                        "maxCloudCoverage": NUAGE_MAX,
                    },
                }
            ],
        },
        "aggregation": {
            "timeRange": {"from": debut, "to": fin},
            "aggregationInterval": {"of": INTERVALLE},
            "width": 100,
            "height": 100,
            "evalscript": EVALSCRIPT,
        },
    }
    reponse = None
    for tentative in range(3):
        reponse = requests.post(
            "https://sh.dataspace.copernicus.eu/api/v1/statistics",
            headers={"Authorization": "Bearer " + jeton, "Content-Type": "application/json", "Accept": "application/json"},
            json=corps,
            timeout=120,
        )
        if reponse.status_code in (429, 500, 502, 503):
            print("NDVI hub " + hub["id"] + " : erreur transitoire HTTP " + str(reponse.status_code) + ", nouvelle tentative", flush=True)
            time.sleep(20)
            continue
        break
    if reponse.status_code != 200:
        raise RuntimeError("HTTP " + str(reponse.status_code) + " : " + reponse.text[:250])
    donnees = reponse.json()
    series = []
    for intervalle in donnees.get("data", []):
        sorties = intervalle.get("outputs", {}).get("ndvi", {})
        bandes = sorties.get("bands", {})
        stats = (bandes.get("B0") or {}).get("stats", {})
        moyenne = stats.get("mean")
        if moyenne is not None:
            series.append({
                "de": (intervalle.get("interval", {}).get("from") or "")[:10],
                "a": (intervalle.get("interval", {}).get("to") or "")[:10],
                "ndvi_moyen": round(float(moyenne), 4),
            })
    return series


def main():
    utilisateur = os.environ.get("COPERNICUS_USERNAME", "").strip()
    mot_de_passe = os.environ.get("COPERNICUS_PASSWORD", "").strip()
    if not utilisateur or not mot_de_passe:
        print("COPERNICUS_USERNAME/COPERNICUS_PASSWORD absents : couche NDVI ignoree pour ce passage")
        return
    maintenant = dt.datetime.now(dt.timezone.utc)
    fin = maintenant.strftime("%Y-%m-%dT%H:%M:%SZ")
    debut = (maintenant - dt.timedelta(days=JOURS_FENETRE)).strftime("%Y-%m-%dT%H:%M:%SZ")
    jeton = jeton_acces(utilisateur, mot_de_passe)
    out = {
        "produit": "NDVI Sentinel-2 L2A (Copernicus Data Space Ecosystem, Statistical API)",
        "genere": maintenant.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "intervalle": INTERVALLE,
        "nuage_max": NUAGE_MAX,
        "hubs": [],
    }
    for h in HUBS:
        entry = {"id": h["id"], "lon": h["lon"], "lat": h["lat"]}
        try:
            series = ndvi_hub(jeton, h, debut, fin)
            if series:
                entry["statut"] = "ok"
                entry["ndvi_recent"] = series[-1]
                entry["ndvi_moyen_periode"] = round(
                    sum(s["ndvi_moyen"] for s in series) / len(series), 4
                )
                entry["series"] = series[-9:]
            else:
                entry["statut"] = "aucune image exploitable dans la fenetre"
        except Exception as exc:  # noqa: BLE001
            entry["statut"] = "erreur"
            entry["erreur"] = str(exc)[:300]
        print("NDVI hub " + h["id"] + " : " + entry["statut"], flush=True)
        out["hubs"].append(entry)
    os.makedirs(OUT_DIR, exist_ok=True)
    chemin = os.path.join(OUT_DIR, "ndvi-hubs.json")
    with open(chemin, "w", encoding="utf-8") as fd:
        json.dump(out, fd, ensure_ascii=False, indent=1)
    print("ecrit : " + chemin, flush=True)


if __name__ == "__main__":
    main()

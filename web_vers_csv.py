"""Extrait les données HTML d'une URL vers un ou plusieurs CSV.

Installation : python -m pip install requests beautifulsoup4 pandas lxml
Rendu JavaScript facultatif : python -m pip install playwright
Puis : python -m playwright install chromium
"""

import argparse
import csv
from hashlib import sha256
import re
import sys
from io import StringIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pandas as pd
import requests
from bs4 import BeautifulSoup
from soupsieve.util import SelectorSyntaxError


def charger_page(url, rendu_js, attendre, contact):
    if rendu_js:
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError as exc:
            raise ValueError("Installez playwright et son navigateur Chromium.") from exc

        try:
            with sync_playwright() as navigateur:
                chromium = navigateur.chromium.launch()
                page = chromium.new_page()
                reponse = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                if reponse and not reponse.ok:
                    raise ValueError(f"Le serveur a répondu HTTP {reponse.status}.")
                if attendre:
                    page.wait_for_selector(attendre, timeout=15_000)
                return BeautifulSoup(page.content(), "html.parser"), page.url
        except Error as exc:
            raise ValueError(f"Chargement Chromium impossible : {exc}") from exc

    user_agent = "WebVersCSV/1.1"
    if contact:
        user_agent += f" ({contact})"
    with requests.get(url, headers={"User-Agent": user_agent}, timeout=(5, 25)) as reponse:
        if reponse.status_code == 403:
            page_erreur = BeautifulSoup(reponse.content, "html.parser")
            detail = " ".join(page_erreur.get_text(" ", strip=True).split())[:400]
            conseil = "Si la page s’ouvre dans ton navigateur, enregistre-la et utilise --html page.html."
            raise ValueError(f"HTTP 403 pour {reponse.url}\n{detail}\n{conseil}")
        reponse.raise_for_status()
        return BeautifulSoup(reponse.content, "html.parser"), reponse.url


def extraire_tableaux(tables):
    tableaux = []
    for numero, table in enumerate(tables, start=1):
        try:
            cadre = pd.read_html(StringIO(str(table)), keep_default_na=False)[0]
        except (ValueError, IndexError):
            continue

        entetes = []
        deja_vus = {"numero_tableau"}
        for colonne in cadre.columns:
            niveaux = colonne if isinstance(colonne, tuple) else (colonne,)
            nom = " / ".join(str(niveau) for niveau in niveaux)
            entete = nom
            suffixe = 2
            while entete in deja_vus:
                entete = f"{nom}_{suffixe}"
                suffixe += 1
            deja_vus.add(entete)
            entetes.append(entete)
        lignes = [
            {"numero_tableau": numero, **dict(zip(entetes, valeurs))}
            for valeurs in cadre.itertuples(index=False, name=None)
        ]
        if lignes:
            tableaux.append((numero, lignes))
    return tableaux


def extraire_contenu(soupe, base_url):
    zone = soupe.select_one("main, [role=main], article") or soupe.body or soupe
    lignes = []
    for element in zone.select("h1, h2, h3, h4, h5, h6, p, li, a"):
        if element.find_parent(["nav", "footer", "script", "style", "template"]):
            continue
        type_element = element.name
        valeur = element.get_text(" ", strip=True)
        href = element.get("href", "") if type_element == "a" else ""
        lien = urljoin(base_url, href) if href else ""
        if lien and urlsplit(lien).scheme not in {"", "http", "https"}:
            lien = ""
        if valeur or lien:
            lignes.append({"type": type_element, "texte": valeur, "lien": lien})
    if lignes:
        return lignes
    for element in zone.select("script, style, template, nav, footer"):
        element.decompose()
    texte = zone.get_text(" ", strip=True)
    return [{"type": "texte", "texte": texte, "lien": ""}] if texte else []


def extraire_fiches(soupe, base_url, lignes_css, champs):
    lignes = []
    for fiche in soupe.select(lignes_css):
        ligne = {}
        for nom, selecteur, attribut in champs:
            element = fiche.select_one(selecteur) if selecteur else fiche
            valeur = ""
            if element is not None:
                if attribut:
                    valeur = element.get(attribut, "")
                    if isinstance(valeur, list):
                        valeur = " ".join(valeur)
                    if valeur and attribut in {"href", "src"}:
                        valeur = urljoin(base_url, valeur)
                else:
                    valeur = element.get_text(" ", strip=True)
            ligne[nom] = valeur
        lignes.append(ligne)
    return lignes


def ecrire_csv(sortie, lignes, separateur):
    colonnes = list(dict.fromkeys(cle for ligne in lignes for cle in ligne))
    with sortie.open("w", encoding="utf-8-sig", newline="") as fichier:
        writer = csv.writer(fichier, delimiter=separateur)
        writer.writerow([cellule_csv(colonne) for colonne in colonnes])
        for ligne in lignes:
            writer.writerow([cellule_csv(ligne.get(colonne, "")) for colonne in colonnes])


def cellule_csv(valeur):
    # Empêche Excel d'interpréter le texte d'une page comme une formule.
    if isinstance(valeur, str):
        texte = valeur.lstrip()
        if texte.startswith(("=", "+", "-", "@")) and not texte.replace("-", "", 1).replace(".", "", 1).isdigit():
            return "'" + valeur
    return valeur


def nom_page(url):
    adresse = urlsplit(url)
    nom = re.sub(r"[^a-z0-9]+", "_", (adresse.hostname + adresse.path).lower())
    empreinte = sha256(url.encode("utf-8")).hexdigest()[:16]
    return f"{nom.strip('_')[:80]}_{empreinte}"


def exporter_page(url, args, champs):
    if url:
        adresse = urlsplit(url)
        if adresse.scheme not in {"http", "https"} or not adresse.hostname:
            raise ValueError("Indiquez une URL complète commençant par http:// ou https://.")

    sortie = args.sortie
    if url and (sortie is None or len(args.urls) > 1):
        nom = nom_page(url)
        sortie = sortie.with_name(f"{sortie.stem}_{nom}.csv") if sortie else Path(f"{nom}.csv")
    sortie = sortie or Path("resultats.csv")

    if args.html:
        soupe = BeautifulSoup(args.html.read_bytes(), "html.parser")
        base_url = url or ""
    else:
        soupe, base_url = charger_page(url, args.js, args.attendre, args.contact)

    if champs:
        exports = [(sortie, extraire_fiches(soupe, base_url, args.ligne, champs))]
    else:
        tableaux = extraire_tableaux(soupe.select("table")) if args.mode != "contenu" else []
        if len(tableaux) > 1:
            exports = [
                (sortie.with_name(f"{sortie.stem}_tableau_{numero}.csv"), lignes)
                for numero, lignes in tableaux
            ]
        elif tableaux:
            exports = [(sortie, tableaux[0][1])]
        elif args.mode == "tableaux":
            exports = []
        else:
            exports = [(sortie, extraire_contenu(soupe, base_url))]

    if not exports or not exports[0][1]:
        raise ValueError("Aucune ligne trouvée. Vérifiez le mode, les sélecteurs ou le rendu JavaScript.")
    sortie.parent.mkdir(parents=True, exist_ok=True)
    for chemin, lignes in exports:
        ecrire_csv(chemin, lignes, args.separateur)
        print(f"{len(lignes)} ligne(s) exportée(s) vers {chemin.resolve()}")


def main():
    parser = argparse.ArgumentParser(description="Exporte une ou plusieurs pages web en CSV.")
    parser.add_argument("urls", nargs="*", metavar="URL", help="Adresses HTTP ou HTTPS des pages")
    parser.add_argument("--html", type=Path, help="Page HTML enregistrée sur ton ordinateur")
    parser.add_argument("--contact", help="Adresse e-mail ou URL publique du projet pour le User-Agent")
    parser.add_argument(
        "-o", "--sortie", type=Path,
        help="Fichier CSV de sortie. Avec plusieurs URL, son nom sert de préfixe.",
    )
    parser.add_argument("--mode", choices=["auto", "tableaux", "contenu"], default="auto")
    parser.add_argument("--separateur", choices=[";", ","], default=";")
    parser.add_argument("--ligne", help="Sélecteur CSS de chaque fiche")
    parser.add_argument("--champ", action="append", default=[], metavar="NOM=CSS",
                        help="Colonne d'une fiche, ex. prix=.prix ou lien=a::attr(href)")
    parser.add_argument("--js", action="store_true", help="Charge la page avec Chromium")
    parser.add_argument("--attendre", help="Sélecteur CSS à attendre avec --js")
    args = parser.parse_args()

    if not args.urls and not args.html:
        parser.error("Indique une URL ou un fichier avec --html.")
    if args.html and len(args.urls) > 1:
        parser.error("--html accepte au plus une URL, utilisée comme adresse de base.")
    if args.html and args.js:
        parser.error("--html s’utilise sans --js.")
    if bool(args.ligne) != bool(args.champ):
        parser.error("--ligne et --champ s'utilisent ensemble.")
    if args.attendre and not args.js:
        parser.error("--attendre nécessite --js.")
    champs = []
    noms = set()
    for champ in args.champ:
        nom, egal, expression = champ.partition("=")
        selecteur, marqueur, attribut = expression.rpartition("::attr(")
        if marqueur and (not attribut.endswith(")") or not attribut[:-1].strip()):
            parser.error("Utilisez ::attr(nom) pour lire un attribut HTML.")
        if not egal or not nom.strip() or not expression.strip() or nom.strip() in noms:
            parser.error("Chaque --champ doit avoir la forme NOM=CSS et un nom unique.")
        noms.add(nom.strip())
        champs.append((nom.strip(), (selecteur if marqueur else expression).strip(),
                       attribut[:-1].strip() if marqueur else ""))

    echec = False
    for url in dict.fromkeys(args.urls or [None]):
        try:
            exporter_page(url, args, champs)
        except (requests.RequestException, OSError, ValueError, SelectorSyntaxError) as erreur:
            print(f"Erreur pour {url or args.html} : {erreur}", file=sys.stderr)
            echec = True
    if echec:
        parser.exit(1)


if __name__ == "__main__":
    main()

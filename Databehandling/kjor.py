#!/usr/bin/env python3
"""Kjor databehandlingen. Ett sted aa starte alt fra.

Fra terminal (i Databehandling-mappen):
    python kjor.py alt 11/09              # alle tre steg for 11/09
    python kjor.py etterbehandle 11/09    # bare Ubehandlet -> Behandlet
    python kjor.py etterbehandle 11/09 --forhandsvis   # vis hva som ville skjedd
    python kjor.py etterbehandle 11/09 --overskriv     # erstatt eksisterende filer
    python kjor.py hjorner 11             # hjorneanalyse for hele november
    python kjor.py rapport                # Sveiserapport.xlsx for alle data
    python kjor.py ir 12/18               # IR-analyse for alle kjoringer med ir1.log under 12/18

Eller trykk "Run" i VS Code: da brukes STEG og MAPPE under.

Mappen er relativ til Ubehandlet/Behandlet/Analyse_L_U, f.eks. "11/09",
"10/PL_test" eller "" (alt).
"""
import argparse

from etterbehandling import etterbehandle
from hjorneanalyse import hjorneanalyse
from ir_analyse import ir_alle
from rapport import rapport

# ==== Brukes naar skriptet kjores uten argumenter (Run-knappen) ====
STEG = "alt"        # "etterbehandle", "hjorner", "rapport", "ir" eller "alt"
MAPPE = ""
# ==================================================================


def main():
    p = argparse.ArgumentParser(description="WAAM databehandling")
    p.add_argument("steg", nargs="?", default=STEG, choices=["etterbehandle", "hjorner", "rapport", "ir", "alt"])
    p.add_argument("mappe", nargs="?", default=MAPPE, help='f.eks. "11/09" eller "" for alt')
    p.add_argument("--forhandsvis", action="store_true", help="etterbehandling: ikke skriv filer")
    p.add_argument("--overskriv", action="store_true", help="etterbehandling: erstatt eksisterende filer")
    a = p.parse_args()

    if a.steg in ("etterbehandle", "alt"):
        print("=" * 20, "1/4 ETTERBEHANDLING", "=" * 20)
        etterbehandle(a.mappe, skriv=not a.forhandsvis, overskriv=a.overskriv)
    if a.steg in ("hjorner", "alt"):
        print("\n" + "=" * 20, "2/4 HJORNEANALYSE", "=" * 20)
        hjorneanalyse(a.mappe)
    if a.steg in ("rapport", "alt"):
        print("\n" + "=" * 20, "3/4 RAPPORT (alle data)", "=" * 20)
        rapport("")   # rapporten samler alltid alle tester
    if a.steg in ("ir", "alt"):
        print("\n" + "=" * 20, "4/4 IR-ANALYSE", "=" * 20)
        ir_alle(a.mappe)


if __name__ == "__main__":
    main()

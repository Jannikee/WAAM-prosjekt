#!/usr/bin/env python3
"""Enkel varmemodell (to noder) og forslag til ventetid per lag.

Kjor fra Databehandling-mappen (mappen maa vaere etterbehandlet forst):
    python varmemodell.py 12/D1_B1_F5

Modell
  * Vegg-node:  veggen som bygges opp. Varmekapasitet vokser med avsatt masse
                (WFS x traadareal x buetid). Buen leverer eta x energi hit.
  * Plate-node: plata + plate under + blokker + bord, slaatt sammen til EN node.
                Termoparene c1..c3 (snitt) maaler denne.
  * Vegg -> plate: ledning gjennom veggen, k*A/(h/2). Blir svakere naar veggen vokser.
  * Tap: konveksjon fra veggens sider/topp og platas topp (h), ganget med VIFTE-faktor
         i pausene der viften gikk, pluss ledning fra plata til bordet.

Tilpasning: modellens plate-temperatur ved buestart mot snittet av c1..c3 ved buestart
(og med lav vekt: siste maaling etter laget). De forste lagene uten vifte vektes tyngst,
fordi plata og veggen da er naermest hverandre.

Ut: Rapport/varmemodell_<test>.csv og .png med
  * modellert vegg- og platetemperatur for kjoringen
  * forslag til pause per lag (med og uten vifte) som gir samme veggtemperatur ved
    lagstart som paa REFERANSELAG, og hva c-snittet da ventes aa vise (alarmgrense).
NB: veggtemperaturen kan ikke maales, den er et modellresultat. Bruk den som trend.
"""
import math
import sys
from pathlib import Path

import rapport as rp
from felles import BEHANDLET, RAPPORT, med, rund as r

# ======================== ENDRBARE VERDIER ========================
TRAD_MM = 1.0              # traaddiameter (mappenavnet sier ikke noe, standard i felles er 1.2)
LAGHOYDE_MM = 31.67 / 16   # maalt: 31,67 mm etter 16 lag
VEGGBREDDE_MM = 13.56      # maalt stammebredde
PLATEFLATE_M2 = 0.120 * 0.150
T_OMG = 20.0               # romtemperatur (C)
K_ALU = 160.0              # W/mK, 4043/6082
CP_ALU = 950.0             # J/kgK ved 150-250 C
RHO_ALU = 2680.0           # kg/m3
KANALER = ["c1", "c2", "c3"]
VEKT_TIDLIGE = 3.0         # vekt for lag 2-5 (uten vifte, liten vegg)
VEKT_SLUTT = 0.3           # vekt for maaling etter laget (paavirket av lokal varme)
REFERANSELAG = (3, 4, 5)   # maal = median modellert veggtemp. ved start av disse lagene
T_MAAL = None              # eller sett en fast verdi (C) for veggtemp. ved lagstart
ANTALL_LAG_PLAN = 20       # hvor mange lag forslaget skal gaa til
DT = 1.0                   # s, tidssteg (implisitt, stabilt)
# Laaste parametre: plate-dataene alene kan ikke skille dem fra de andre (de havnet paa
# grensene naar de ble tilpasset), saa de settes fra fysikk/litteratur.
FAST = {
    "eta": 0.85,   # termisk virkningsgrad CMT/GMAW, typisk 0,8-0,9
    "s_G": 1.0,    # ledning vegg -> plate = k*A/(h/2), uten justering
}
# Parametre som tilpasses: (start, min, maks)
PARAM = {
    "C_plate":  (900., 200., 5000.), # J/K, plate + underlag
    "G_bord":   (2.0, 0.05, 30.),    # W/K, ledning plate -> bord/omgivelser
    "h":        (20., 3., 80.),      # W/m2K, konveksjon + straaling uten vifte
    "f_vifte":  (3.0, 1.0, 20.),     # faktor paa h naar viften gaar
}
# ================================================================


def les_lag(mappe):
    filer = sorted(p for p in (BEHANDLET / mappe).rglob("*_Lag_*.csv"))
    rader = [q for f in filer if (q := rp.analyser(f, {}))]
    rader.sort(key=lambda q: q["Lag"])
    lag = []
    for q in rader:
        start = [q.get(f"Temp_start_C_{k}") for k in KANALER]
        slutt = [q.get(f"Temp_slutt_C_{k}") for k in KANALER]
        start = [v for v in start if v is not None]
        slutt = [v for v in slutt if v is not None]
        volum = (math.pi * (TRAD_MM / 1000) ** 2 / 4 * (q["WFS_m_min"] or 0) / 60
                 * q["Buetid_s"])                                   # m3
        lag.append(dict(
            nr=q["Lag"], test=q["Test"], E=(q["Energi_kJ"] or 0) * 1000, buetid=q["Buetid_s"],
            bue=q["_bue"], slutt_t=q["_fil_tider"][1], masse=volum * RHO_ALU,
            T_start=sum(start) / len(start) if start else None,
            T_slutt=sum(slutt) / len(slutt) if slutt else None))
    return lag


class Geometri:
    def __init__(self, lag):
        m = med([l["masse"] for l in lag if l["nr"] >= 2])
        self.m_lag = m
        self.m_lag1 = lag[0]["masse"] if lag and lag[0]["nr"] == 1 else m
        self.A_fot = m / RHO_ALU / (LAGHOYDE_MM / 1000)          # fotavtrykk (m2)
        lengde = self.A_fot / (VEGGBREDDE_MM / 1000)
        self.omkrets = 2 * lengde + 2 * VEGGBREDDE_MM / 1000

    def C_vegg(self, n):
        return CP_ALU * (self.m_lag1 + self.m_lag * max(n - 1, 0))

    def G_vegg(self, n, s_G):
        h = max(n, 1) * LAGHOYDE_MM / 1000
        return s_G * K_ALU * self.A_fot / (h / 2)

    def H_vegg(self, n, h):
        hoyde = n * LAGHOYDE_MM / 1000
        return h * (self.omkrets * hoyde + self.A_fot)

    def H_plate(self, h, G_bord):
        return h * max(PLATEFLATE_M2 - self.A_fot, 0) + G_bord


def steg(Tw, Tp, sek, Q, Cw, Cp, G, Hw, Hp):
    """Implisitt Euler over 'sek' sekunder med konstante koeffisienter."""
    n = max(1, int(round(sek / DT)))
    dt = sek / n
    a11, a12 = Cw / dt + G + Hw, -G
    a21, a22 = -G, Cp / dt + G + Hp
    det = a11 * a22 - a12 * a21
    for _ in range(n):
        b1 = Cw / dt * Tw + Q + Hw * T_OMG
        b2 = Cp / dt * Tp + Hp * T_OMG
        Tw, Tp = (b1 * a22 - a12 * b2) / det, (a11 * b2 - a21 * b1) / det
    return Tw, Tp


def bue(Tw, Tp, n, E, buetid, p, g):
    """Legg til ny (kald) masse og sveis laget. Viften er av under buen."""
    Cw_for, Cw = g.C_vegg(n - 1), g.C_vegg(n)
    Tw = (Cw_for * Tw + (Cw - Cw_for) * T_OMG) / Cw if n > 1 else T_OMG
    return steg(Tw, Tp, buetid, p["eta"] * E / buetid, Cw, p["C_plate"],
                g.G_vegg(n, p["s_G"]), g.H_vegg(n, p["h"]), g.H_plate(p["h"], p["G_bord"]))


def pause(Tw, Tp, n, sek, vifte, p, g):
    f = p["f_vifte"] if vifte else 1.0
    return steg(Tw, Tp, sek, 0.0, g.C_vegg(n), p["C_plate"], g.G_vegg(n, p["s_G"]),
                g.H_vegg(n, p["h"] * f), g.H_plate(p["h"] * f, p["G_bord"]))


def simuler(lag, p, g, vifte_fra):
    """Simuler kjoringen slik den faktisk ble gjort. Returnerer per lag (Tw, Tp) ved start og slutt."""
    T0 = lag[0]["T_start"]
    Tw = Tp = T0
    ut = []
    for i, l in enumerate(lag):
        if i > 0:
            forrige = lag[i - 1]
            sek = (l["bue"][0] - forrige["bue"][1]).total_seconds()
            Tw, Tp = pause(Tw, Tp, forrige["nr"], sek, vifte_fra is not None and l["nr"] >= vifte_fra, p, g)
        start = (Tw, Tp)
        Tw, Tp = bue(Tw, Tp, l["nr"], l["E"], l["buetid"], p, g)
        etter = (l["slutt_t"] - l["bue"][1]).total_seconds()
        _, Tp_slutt = pause(Tw, Tp, l["nr"], max(etter, 1), False, p, g)
        ut.append(dict(start=start, slutt=(Tw, Tp), Tp_fil_slutt=Tp_slutt))
    return ut


def feil(lag, p, g, vifte_fra):
    sim = simuler(lag, p, g, vifte_fra)
    s = sv = 0.0
    for l, m in zip(lag, sim):
        if l["nr"] == 1:
            continue
        v = VEKT_TIDLIGE if l["nr"] <= 5 else 1.0
        if l["T_start"] is not None:
            s += v * (m["start"][1] - l["T_start"]) ** 2
            sv += v
        if l["T_slutt"] is not None:
            s += VEKT_SLUTT * v * (m["Tp_fil_slutt"] - l["T_slutt"]) ** 2
            sv += VEKT_SLUTT * v
    return math.sqrt(s / sv) if sv else float("inf")


def nelder_mead(f, x0, iterasjoner=1500, skritt=0.25):
    n = len(x0)
    pkt = [list(x0)] + [[x + (skritt if j == i else 0) for j, x in enumerate(x0)] for i in range(n)]
    verdi = [f(x) for x in pkt]
    for _ in range(iterasjoner):
        o = sorted(range(n + 1), key=lambda i: verdi[i])
        pkt, verdi = [pkt[i] for i in o], [verdi[i] for i in o]
        if verdi[-1] - verdi[0] < 1e-6:
            break
        sentrum = [sum(x[j] for x in pkt[:-1]) / n for j in range(n)]
        refl = [c + (c - w) for c, w in zip(sentrum, pkt[-1])]
        fr = f(refl)
        if fr < verdi[0]:
            eksp = [c + 2 * (c - w) for c, w in zip(sentrum, pkt[-1])]
            fe = f(eksp)
            pkt[-1], verdi[-1] = (eksp, fe) if fe < fr else (refl, fr)
        elif fr < verdi[-2]:
            pkt[-1], verdi[-1] = refl, fr
        else:
            kontr = [c + 0.5 * (w - c) for c, w in zip(sentrum, pkt[-1])]
            fk = f(kontr)
            if fk < verdi[-1]:
                pkt[-1], verdi[-1] = kontr, fk
            else:
                pkt = [pkt[0]] + [[b + 0.5 * (x - b) for b, x in zip(pkt[0], q)] for q in pkt[1:]]
                verdi = [verdi[0]] + [f(q) for q in pkt[1:]]
    i = min(range(n + 1), key=lambda i: verdi[i])
    return pkt[i], verdi[i]


def tilpass(lag, g, vifte_fra):
    navn = list(PARAM)
    # optimaliser i log-rom innenfor grensene (sigmoid), saa ingen parameter gaar utenfor
    def til_p(z):
        p = {}
        for k, zi in zip(navn, z):
            _, lo, hi = PARAM[k]
            p[k] = math.exp(math.log(lo) + (math.log(hi) - math.log(lo)) / (1 + math.exp(-zi)))
        p.update(FAST)
        return p

    def fra_p(k, v):
        _, lo, hi = PARAM[k]
        u = (math.log(v) - math.log(lo)) / (math.log(hi) - math.log(lo))
        return math.log(u / (1 - u))

    z0 = [fra_p(k, PARAM[k][0]) for k in navn]
    best, fb = nelder_mead(lambda z: feil(lag, til_p(z), g, vifte_fra), z0)
    for _ in range(2):   # omstart for aa unngaa lokale minimum
        best, fb = nelder_mead(lambda z: feil(lag, til_p(z), g, vifte_fra), best)
    return til_p(best), fb


def foreslaa_pauser(lag, p, g, vifte, T_maal, antall):
    """Pause foer hvert lag slik at veggtemp. ved lagstart = T_maal. Bruker maalt energi/buetid
    der den finnes, ellers median av lag 2+."""
    E_med = med([l["E"] for l in lag if l["nr"] >= 2])
    t_med = med([l["buetid"] for l in lag if l["nr"] >= 2])
    data = {l["nr"]: l for l in lag}
    Tw = Tp = T_OMG
    ut = []
    for n in range(1, antall + 1):
        pause_s = None
        if n > 1:
            lo, hi = 0.0, 3600.0
            if pause(Tw, Tp, n - 1, hi, vifte, p, g)[0] > T_maal:
                pause_s = hi                     # naar ikke maalet innen en time
            elif Tw <= T_maal:
                pause_s = 0.0
            else:
                for _ in range(40):
                    mid = (lo + hi) / 2
                    if pause(Tw, Tp, n - 1, mid, vifte, p, g)[0] > T_maal:
                        lo = mid
                    else:
                        hi = mid
                pause_s = hi
            Tw, Tp = pause(Tw, Tp, n - 1, pause_s, vifte, p, g)
        start = (Tw, Tp)
        l = data.get(n)
        E = l["E"] if l else E_med
        t = l["buetid"] if l else t_med
        Tw, Tp = bue(Tw, Tp, n, E, t, p, g)
        ut.append(dict(lag=n, pause=pause_s, Tw=start[0], Tp=start[1]))
    return ut


def topp_pauser(lag, p, g, vifte, antall, ref_lag=(3, 4, 5), ref_pause=None, kriterium="start"):
    """Montevecchi-prinsippet uten FEM: en node per lag i veggen + plate-node.
    Ventetiden velges saa TOPP-noden har samme temperatur ved hver lagstart.
    Maalet er topptemperaturen ved start av ref_lag naar pausen er ref_pause (s)."""
    E_med = med([l["E"] for l in lag if l["nr"] >= 2])
    t_med = med([l["buetid"] for l in lag if l["nr"] >= 2])
    data = {l["nr"]: l for l in lag}
    Cl = CP_ALU * g.m_lag                                # J/K per lag
    Gl = K_ALU * g.A_fot / (LAGHOYDE_MM / 1000)          # W/K mellom to lag
    f = p["f_vifte"] if vifte else 1.0
    Hside = p["h"] * f * g.omkrets * LAGHOYDE_MM / 1000  # tap fra sidene per lag
    Htopp = p["h"] * f * g.A_fot

    def stegn(T, sek, Q, bue_paa):
        # T[0] = plate, T[1..n] = lag. Implisitt Euler, tridiagonal (Thomas).
        n = len(T) - 1
        ff = 1.0 if bue_paa else f
        hs, ht = Hside / f * ff, Htopp / f * ff
        Hp = g.H_plate(p["h"] * ff, p["G_bord"])
        Gp = 2 * Gl          # lag 1 -> plate (halvt lag)
        nst = max(1, int(round(sek / DT)))
        dt = sek / nst
        C = [p["C_plate"]] + [Cl] * n
        for _ in range(nst):
            a, b, c, d = [0.0] * (n + 1), [0.0] * (n + 1), [0.0] * (n + 1), [0.0] * (n + 1)
            for i in range(n + 1):
                gl = Gp if i == 1 else (Gl if i > 1 else 0.0)
                gu = (Gp if i == 0 else Gl) if i < n else 0.0
                tap = Hp if i == 0 else hs + (ht if i == n else 0.0)
                a[i], c[i] = -gl, -gu
                b[i] = C[i] / dt + gl + gu + tap
                d[i] = C[i] / dt * T[i] + tap * T_OMG + (Q if i == n else 0.0)
            for i in range(1, n + 1):
                m = a[i] / b[i - 1]
                b[i] -= m * c[i - 1]
                d[i] -= m * d[i - 1]
            T = T[:]
            T[n] = d[n] / b[n]
            for i in range(n - 1, -1, -1):
                T[i] = (d[i] - c[i] * T[i + 1]) / b[i]
        return T

    def sveis(T, n):
        l = data.get(n)
        E = l["E"] if l else E_med
        t = l["buetid"] if l else t_med
        return stegn(T + [T_OMG], t, p["eta"] * E / t, True)

    def kjor(pauser):
        T = [lag[0]["T_start"]]
        topp = {}
        for n in range(1, antall + 1):
            if n > 1:
                T = stegn(T, pauser[n], 0.0, False)
            start = T[-1] if n > 1 else T[0]
            T = sveis(T, n)
            topp[n] = (start if kriterium == "start" else T[-1], T[0])
        return topp, T

    def maal_verdi(T, n, ps):
        T2 = stegn(T, ps, 0.0, False)
        return T2[-1] if kriterium == "start" else sveis(T2, n)[-1]

    # maal: topp ved start av ref_lag med fast pause (ref_pause, ellers faktisk median pause lag 3-6)
    if ref_pause is None:
        ps = [(l["bue"][0] - lag[i - 1]["bue"][1]).total_seconds() for i, l in enumerate(lag) if 3 <= l["nr"] <= 6]
        ref_pause = med(ps)
    topp, _ = kjor({n: ref_pause for n in range(2, antall + 1)})
    T_maal = med([topp[n][0] for n in ref_lag])

    T = [lag[0]["T_start"]]
    ut = []
    for n in range(1, antall + 1):
        if n > 1:
            lo, hi = 0.0, 1800.0
            if maal_verdi(T, n, hi) > T_maal:
                ps = hi
            else:
                for _ in range(30):
                    mid = (lo + hi) / 2
                    if maal_verdi(T, n, mid) > T_maal:
                        lo = mid
                    else:
                        hi = mid
                ps = hi
            T = stegn(T, ps, 0.0, False)
            ut.append(dict(lag=n, pause=ps, topp=T[-1], plate=T[0]))
        T = sveis(T, n)
    return T_maal, ref_pause, ut


def main(mappe):
    lag = [l for l in les_lag(mappe) if l["T_start"] is not None]
    if len(lag) < 4 or lag[0]["nr"] != 1:
        print("Trenger lag 1 og minst 4 lag med temperatur.")
        return
    test = lag[0]["test"]
    oppsett = rp.oppsett_for(test, mappe)
    vifte_fra = oppsett.get("vifte_fra") if oppsett else None   # fra TERMOPAR_OPPSETT i rapport.py
    g = Geometri(lag)
    print(f"\n{test}: {len(lag)} lag, avsatt {g.m_lag * 1000:.1f} g/lag, fotavtrykk {g.A_fot * 1e6:.0f} mm2, "
          f"vifte fra lag {vifte_fra}")
    print("Tilpasser modellen ...")
    p, rms = tilpass(lag, g, vifte_fra)
    print("  " + ", ".join(f"{k} = {v:.3g}" for k, v in p.items()) + f"   (RMS {rms:.1f} C)")
    for k, v in p.items():
        if k in PARAM and (abs(v / PARAM[k][1] - 1) < 0.02 or abs(v / PARAM[k][2] - 1) < 0.02):
            print(f"  ADVARSEL: {k} ligger paa grensen, tolk resultatet forsiktig")
    sim = simuler(lag, p, g, vifte_fra)
    ref = [m["start"][0] for l, m in zip(lag, sim) if l["nr"] in REFERANSELAG]
    T_maal = T_MAAL if T_MAAL is not None else med(ref)
    kilde = "fast verdi" if T_MAAL is not None else f"median modell, start lag {REFERANSELAG}"
    print(f"  Maal: veggtemp. ved lagstart = {T_maal:.0f} C ({kilde})")

    print("\n Lag | maalt c-snitt start | modell plate | modell vegg | pause (s)")
    for l, m in zip(lag, sim):
        ps = "" if l["nr"] == 1 else f"{(l['bue'][0] - lag[lag.index(l) - 1]['bue'][1]).total_seconds():.0f}"
        print(f" {l['nr']:>3} | {l['T_start']:>18.0f}  | {m['start'][1]:>12.0f} | {m['start'][0]:>11.0f} | {ps:>8}")

    uten = foreslaa_pauser(lag, p, g, False, T_maal, ANTALL_LAG_PLAN)
    med_v = foreslaa_pauser(lag, p, g, True, T_maal, ANTALL_LAG_PLAN)
    print(f"\nForslag (samme veggtemp. {T_maal:.0f} C ved hver lagstart):")
    print(" Lag | pause uten vifte (s) | c-snitt ved start | pause med vifte (s) | c-snitt ved start")
    rader = []
    for a, b in zip(uten, med_v):
        if a["lag"] == 1:
            continue
        print(f" {a['lag']:>3} | {a['pause']:>20.0f} | {a['Tp']:>17.0f} | {b['pause']:>19.0f} | {b['Tp']:>17.0f}")
        rader.append(dict(Lag=a["lag"], Pause_uten_vifte_s=r(a["pause"], 0), Plate_C_uten_vifte=r(a["Tp"], 0),
                          Pause_med_vifte_s=r(b["pause"], 0), Plate_C_med_vifte=r(b["Tp"], 0),
                          Vegg_C=r(a["Tw"], 0)))
    print("\nListe til generatoren (uten vifte), pause foer lag 2, 3, ...:")
    print("  [" + ", ".join(f"{x['Pause_uten_vifte_s']:g}" for x in rader) + "]")

    T_topp, refp, tp = topp_pauser(lag, p, g, False, ANTALL_LAG_PLAN)
    print(f"\nTopp-styrt (en node per lag, uten vifte): maal topp ved LAGSTART = {T_topp:.0f} C "
          f"(som lag 3-5 med {refp:.0f} s pause)")
    print(" Lag | pause (s) | modell topp | plate/c-snitt ved start")
    for x in tp:
        print(f" {x['lag']:>3} | {x['pause']:>9.0f} | {x['topp']:>11.0f} | {x['plate']:>8.0f}")
    print("  Liste: [" + ", ".join(f"{x['pause']:.0f}" for x in tp) + "]")
    T_s, _, ts = topp_pauser(lag, p, g, False, ANTALL_LAG_PLAN, kriterium="slutt")
    print(f"\nTopp-styrt, lik topp ved SLUTTEN av laget (smeltebad), uten vifte:")
    print(" Lag | pause (s) | plate/c-snitt ved start")
    for x in ts:
        print(f" {x['lag']:>3} | {x['pause']:>9.0f} | {x['plate']:>8.0f}")
    print("  Liste: [" + ", ".join(f"{x['pause']:.0f}" for x in ts) + "]")
    for rad, x in zip(rader, ts):
        rad["Pause_smeltebad_s"] = r(x["pause"], 0)
        rad["Plate_C_smeltebad"] = r(x["plate"], 0)
    for rad, x in zip(rader, tp):
        rad["Pause_toppstyrt_s"] = r(x["pause"], 0)
        rad["Plate_C_toppstyrt"] = r(x["plate"], 0)

    RAPPORT.mkdir(parents=True, exist_ok=True)
    slug = "_".join(Path(mappe).parts)
    from felles import skriv_csv
    skriv_csv(RAPPORT / f"varmemodell_{slug}.csv", rader)
    tegn(lag, sim, uten, med_v, T_maal, test, RAPPORT / f"varmemodell_{slug}.png", p, rms)
    print(f"\nLagret: Rapport/varmemodell_{slug}.csv og .png")


def tegn(lag, sim, uten, med_v, T_maal, test, sti, p, rms):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(13, 4.5))
    n = [l["nr"] for l in lag]
    a1.plot(n, [l["T_start"] for l in lag], "o", label="maalt c-snitt ved start")
    a1.plot(n, [m["start"][1] for m in sim], "-", label="modell plate ved start")
    a1.plot(n, [m["start"][0] for m in sim], "--", label="modell vegg ved start")
    a1.axhline(T_maal, color="gray", linestyle=":", linewidth=1)
    a1.set_title(f"{test}: kjoringen slik den ble gjort (RMS {rms:.1f} C)", fontsize=10)
    a1.set_xlabel("Lag")
    a1.set_ylabel("C")
    a1.legend(fontsize=8)
    a1.grid(alpha=0.25)
    xs = [x["lag"] for x in uten if x["pause"] is not None]
    a2.plot(xs, [x["pause"] for x in uten if x["pause"] is not None], "o-", label="pause uten vifte")
    a2.plot(xs, [x["pause"] for x in med_v if x["pause"] is not None], "s-", label="pause med vifte")
    a2.set_title(f"Forslag: pause foer laget for vegg = {T_maal:.0f} C ved start", fontsize=10)
    a2.set_xlabel("Lag")
    a2.set_ylabel("s")
    a2.legend(fontsize=8)
    a2.grid(alpha=0.25)
    fig.text(0.01, 0.01, "  ".join(f"{k}={v:.3g}" for k, v in p.items()), fontsize=7, color="gray")
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(sti, dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "12/D1_B1_F5")

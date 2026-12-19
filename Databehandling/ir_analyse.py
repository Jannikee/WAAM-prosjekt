"""IR-analyse: Ubehandlet/<dato>/<kjoring>/ (ir1_<N>.csv + ir1.log + loggerfil) -> Rapport/IR/<kjoring>/

Hva skriptet gjor:
  1. Leser loggeren (kontinuerlig logg, en eller flere csv-filer) og finner bue paa/av fra
     RX:start / RX:stop i events-kolonnen.
  2. Merker hvert IR-bilde som "sveis" eller "pause" (+ lag og sekunder etter buestopp).
     Bare pausebilder > MIN_S_ETTER_STOPP brukes (bilder med buen paa er overstyrt).
  3. Maskerer klemmer, kabler o.l. (MASKER) og leser temperatur i OMRADER, PUNKTER og LINJER.
  4. Emissivitetskorreksjon (valgfritt):
       - "litteratur": polynommodell fra masteroppgaven med samme kamera (7075NT, eps = 1 i
         kameraet). eps_eff = T_IR/T_ref (grader C), eps = a*T^3 + b*T^2 + c*T + d.
         T_ekte loses fra a*T^4 + b*T^3 + c*T^2 + d*T - T_IR = 0. Gyldig 150-380 C.
       - "egen": rett linje T_tc = k*T_IR + m fra et IR-punkt som ser et termoelement
         (KALIBRERING). Gjelder bare samme type overflate som kalibreringspunktet.
  5. Lagrer per-bilde-tabell, tabell ved slutten av hver pause og figurer.

Koordinatene er piksler (x, y) i ir1_<N>.csv slik ir_cap1 lagrer dem (rotate=90 -> 192 x 256).
Kameraet maa ikke flyttes mellom kjoringer som deler oppsett. Sjekk alltid maske-figuren.

Kjor:  python kjor.py ir 12/18            (alle kjoringer med ir1.log under 12/18)
       python ir_analyse.py 12/16/D2_M1    (en kjoring)
Tegn masker/omraader selv (klikk i bildet):  python ir_analyse.py 12/18/D5_B1 --tegn
  -> lagres i Ubehandlet/<dato>/<kjoring>/ir_oppsett.json og brukes framfor OPPSETT under.
  Hver maske/omraade kan ha fra_lag/til_lag, f.eks. en klemme som bare synes til veggen skjuler den.
  Rektangel-masker kan ha bunn_per_lag (px per lag): nederkanten flyttes opp etter hvert som veggen
  vokser foran klemmen (brukt for venstre klemme 16.12).
"""
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.path import Path as MPath

from felles import er_loggfil, lag_buer

BASE = Path(__file__).resolve().parent
UBEHANDLET = BASE / "Ubehandlet"
UT = BASE / "Rapport" / "IR"

# ======================== ENDRBARE VERDIER ========================
MIN_S_ETTER_STOPP = 5.0       # dropp bilder de forste sekundene etter buestopp
MAKS_GYLDIG_C = 400.0         # bilder med hoyere maks i et omraade regnes som forstyrret
ROMTEMP_C = 22.0
GYLDIG_TC_C = (0.0, 800.0)    # termopar utenfor = losnet/overflow

# Former: ("sirkel", x, y, r) | ("rektangel", x0, y0, x1, y1) | ("polygon", [(x, y), ...])
# Tegnet av Jannik 18.12 paa bildene etter lag 3 og lag 16 (blaa = klemmer/kabler, rod = topp og forside).
# "per_lag": {lag: form}. Hvert bilde bruker formen fra naermeste tegnede lag.
OPPSETT_16_12 = dict(
    masker=[
        dict(navn="venstre klemme", per_lag={
            3: ("polygon", [(28, 140), (55, 140), (68, 168), (60, 173), (40, 171), (28, 158)]),
            16: ("polygon", [(22, 147), (45, 150), (62, 152), (66, 160), (45, 161), (25, 153)])}),
        dict(navn="hoyre klemme + kabler", per_lag={
            3: ("polygon", [(133, 165), (150, 155), (192, 146), (192, 156), (180, 170), (178, 182), (138, 183), (133, 172)]),
            16: ("polygon", [(140, 166), (160, 152), (192, 147), (192, 179), (178, 181), (172, 192), (147, 191)])}),
        dict(navn="kabel nede", per_lag={
            3: ("polygon", [(48, 192), (60, 187), (83, 200), (86, 256), (54, 256), (47, 210)]),
            16: ("polygon", [(18, 256), (18, 205), (35, 198), (82, 213), (72, 256)])}),
    ],
    omrader={
        "forside": dict(per_lag={  # fremre hatt: sideflate + topp
            3: ("polygon", [(28, 171), (100, 180), (152, 194), (156, 201), (146, 204), (100, 194), (28, 179)]),
            16: ("polygon", [(20, 162), (145, 173), (146, 209), (80, 199), (24, 189)])}),
        "topp": dict(per_lag={      # bakre hatt + stamme sett ovenfra
            3: ("polygon", [(85, 157), (115, 162), (126, 166), (102, 182), (95, 180), (112, 167), (86, 162)]),
            16: ("polygon", [(66, 162), (80, 152), (92, 147), (78, 146), (78, 140), (160, 142), (160, 152), (118, 151), (100, 163)])}),
    },
    punkter={"P1": (72, 193), "P2": (142, 175)},   # fra TopView-bildet (3x3 snitt)
    linjer={},
    termopar={"P1": "c1", "P2": "c2"},            # hvilket punkt ser hvilket termoelement
    # Emissivitet: None | ("litteratur", overflate, vinkel) | ("egen", "P1")
    #   overflate: "raw" | "oxidized" | "polished", vinkel 0-60 grader
    korreksjon=("litteratur", "raw", 30),
)
OPPSETT = {
    "D2_M1": OPPSETT_16_12,
    "D2_B1": OPPSETT_16_12,   # gammelt navn paa 16.12-mappa
}
# Kjoringer som ikke staar i OPPSETT og ikke har ir_oppsett.json: kameraet staar ulikt fra dag
# til dag, saa da lages bare en oversiktsfigur (<kjoring>_oversikt.png) til aa tegne fra.
# Tegn oppsettet med:  python ir_analyse.py 12/18/D5_B1 --tegn

# Modell fra masteroppgaven (Tabell 5): eps = a*T^3 + b*T^2 + c*T + d, T i grader C
LITTERATUR = {
    "polished": {0: (-5.76e-09, 5.54e-06, -1.81e-03, 4.96e-01),
                 30: (-7.15e-09, 6.79e-06, -2.18e-03, 4.50e-01),
                 60: (-7.17e-09, 6.84e-06, -2.22e-03, 5.08e-01)},
    "raw": {0: (-2.93e-09, 2.42e-06, -6.81e-04, 9.97e-01),
            30: (-2.42e-09, 2.07e-06, -6.11e-04, 9.99e-01),
            60: (-5.22e-09, 4.01e-06, -1.03e-03, 1.02e+00)},
    "oxidized": {0: (-7.67e-10, 8.87e-07, -3.41e-04, 9.86e-01),
                 30: (-1.33e-09, 1.21e-06, -4.20e-04, 9.70e-01),
                 60: (1.28e-09, -3.40e-07, -1.50e-04, 9.39e-01)},
}
LITT_GYLDIG = (150.0, 380.0)
# ==================================================================


def maske_fra_form(form, h, w):
    yy, xx = np.mgrid[0:h, 0:w]
    if form[0] == "sirkel":
        _, x, y, r = form
        return (xx - x) ** 2 + (yy - y) ** 2 <= r * r
    if form[0] == "rektangel":
        _, x0, y0, x1, y1 = form
        return (xx >= x0) & (xx <= x1) & (yy >= y0) & (yy <= y1)
    if form[0] == "polygon":
        return MPath(form[1]).contains_points(np.c_[xx.ravel(), yy.ravel()]).reshape(h, w)
    raise ValueError(f"Ukjent form {form[0]}")


def aktiv(element, lag):
    """element = form eller dict(form=..., fra_lag=..., til_lag=...). Aktiv for dette laget?"""
    if isinstance(element, dict):
        return element.get("fra_lag", 0) <= lag <= element.get("til_lag", 999)
    return True


def form_av(element, lag=None):
    if isinstance(element, dict) and "per_lag" in element:
        nokler = sorted(element["per_lag"])
        n = nokler[-1] if lag is None else min(nokler, key=lambda k: abs(k - lag))
        return element["per_lag"][n]
    return element["form"] if isinstance(element, dict) else element


def hent_oppsett(mappe, navn):
    fil = mappe / "ir_oppsett.json"
    if fil.exists():
        j = json.loads(fil.read_text(encoding="utf-8"))
        konv = lambda f: [f[0], *f[1:]] if f[0] != "polygon" else ["polygon", [tuple(p) for p in f[1]]]
        for k in ("masker",):
            j[k] = [dict(e, form=konv(e["form"])) for e in j.get(k, [])]
        j["omrader"] = {n: dict(e, form=konv(e["form"])) for n, e in j.get("omrader", {}).items()}
        j["punkter"] = {n: tuple(p) for n, p in j.get("punkter", {}).items()}
        j["linjer"] = {n: (tuple(a), tuple(b)) for n, (a, b) in j.get("linjer", {}).items()}
        j.setdefault("termopar", {}); j.setdefault("korreksjon", None)
        if isinstance(j["korreksjon"], list):
            j["korreksjon"] = tuple(j["korreksjon"])
        print(f"Bruker {fil.name}")
        return j
    return OPPSETT.get(navn)


def koeff(overflate, vinkel):
    tab = LITTERATUR[overflate]
    v = sorted(tab)
    vinkel = min(max(vinkel, v[0]), v[-1])
    for a, b in zip(v, v[1:]):
        if a <= vinkel <= b:
            f = (vinkel - a) / (b - a)
            return tuple(ka + f * (kb - ka) for ka, kb in zip(tab[a], tab[b]))
    return tab[v[0]]


def litteratur_korriger(t_ir, overflate, vinkel):
    """Ekte temperatur fra IR (grader C) med modellen fra masteroppgaven. NaN utenfor 150-380 C."""
    a, b, c, d = koeff(overflate, vinkel)
    ut = []
    for t in np.atleast_1d(t_ir):
        if not np.isfinite(t):
            ut.append(np.nan); continue
        r = np.roots([a, b, c, d, -t])
        r = [x.real for x in r if abs(x.imag) < 1e-6 and LITT_GYLDIG[0] <= x.real <= LITT_GYLDIG[1]]
        ut.append(min(r, key=lambda x: abs(x - t)) if r else np.nan)
    return np.array(ut)


def les_logger(mappe):
    """Loggerdata + bue-intervaller [(start, stopp)]. Lag nr = indeks + 1."""
    filer = sorted(f for f in mappe.glob("*.csv") if er_loggfil(f))
    if not filer:
        raise FileNotFoundError(f"Ingen loggerfil i {mappe}")
    d = pd.concat([pd.read_csv(f) for f in filer], ignore_index=True)
    d["timestamp"] = pd.to_datetime(d["timestamp"]).astype("datetime64[ns]")
    d = d.sort_values("timestamp").reset_index(drop=True)
    for kol in [k for k in d.columns if re.match(r"c\d+\.", k)]:
        navn = kol.split(".")[0]
        d[navn] = d[kol].where(d[kol].between(*GYLDIG_TC_C))
    # bue paa/av fra events: "HH:MM:SS.mmm RX:start" / "RX:stop"
    hendelser = []
    for ts, ev in zip(d["timestamp"], d["events"]):
        if isinstance(ev, str):
            for klokke, typ in re.findall(r"(\d\d:\d\d:\d\d\.\d+) RX:(start|stop)\b", ev):
                hendelser.append((pd.Timestamp(f"{ts.date()} {klokke}"), typ))
    # buer per fil (en fil kan starte/slutte midt i et lag), deretter samlet
    buer = []
    for f in filer:
        dd = pd.read_csv(f, usecols=["timestamp", "events"])
        dd["timestamp"] = pd.to_datetime(dd["timestamp"]).astype("datetime64[ns]")
        h = []
        for ts, ev in zip(dd["timestamp"], dd["events"]):
            if isinstance(ev, str):
                for klokke, typ in re.findall(r"(\d\d:\d\d:\d\d\.\d+) RX:(start|stop)\b", ev):
                    h.append((pd.Timestamp(f"{ts.date()} {klokke}"), typ))
        buer += [(a, b) for a, b, _ in lag_buer(sorted(h), dd.timestamp.min(), dd.timestamp.max())]
    return d, sorted(buer)


def fase(t, buer):
    """("sveis"/"pause"/"foer", lag, sekunder etter buestart/-stopp)."""
    for i, (a, b) in enumerate(buer):
        if a <= t <= b:
            return "sveis", i + 1, (t - a).total_seconds()
    for i in range(len(buer) - 1, -1, -1):
        if buer[i][1] < t:
            return "pause", i + 1, (t - buer[i][1]).total_seconds()
    return "foer", 0, np.nan


def analyser(rel):
    mappe = UBEHANDLET / rel
    navn = Path(rel).name
    opp = hent_oppsett(mappe, navn)
    ut = UT / navn
    ut.mkdir(parents=True, exist_ok=True)

    d, buer = les_logger(mappe)
    ir = pd.read_csv(mappe / "ir1.log")
    ir["timestamp"] = pd.to_datetime(ir["timestamp"]).astype("datetime64[ns]")
    ir[["fase", "lag", "t_rel"]] = ir["timestamp"].apply(lambda t: pd.Series(fase(t, buer)))
    # bare bilder som faktisk har en csv (ir1.log kan ha linjer for bilder som ikke ble lagret)
    ir = ir[[(mappe / str(n).replace(".png", ".csv")).exists() for n in ir.imagename]]
    if ir.empty:
        raise FileNotFoundError("ingen ir1_N.csv-filer i mappen (bare png?)")
    # pauser lengre enn en vanlig pause (etter siste lag, loggen glemt paa) tas ikke med
    pauser = [(b[0] - a[1]).total_seconds() for a, b in zip(buer, buer[1:])]
    maks_pause = 1.3 * float(np.median(pauser)) if pauser else np.inf
    ir = ir[~((ir.fase == "pause") & (ir.t_rel > maks_pause))]
    print(f"{navn}: {len(buer)} lag, {len(ir)} bilder ({(ir.fase == 'pause').sum()} i pause, "
          f"bilder senere enn {maks_pause:.0f} s etter buestopp er utelatt)")
    if opp is None:
        oversikt(mappe, navn, ir, ut)
        print(f"  Ingen oppsett for {navn}. Lagret {navn}_oversikt.png. Tegn masker og omraader med:\n"
              f"    python ir_analyse.py {Path(rel).as_posix()} --tegn")
        return None, None

    forste = np.loadtxt(mappe / ir.imagename.iloc[0].replace(".png", ".csv"), delimiter=",")
    h, w = forste.shape
    def form_for_lag(e, lag):
        f = form_av(e, lag)
        if isinstance(e, dict) and e.get("bunn_per_lag") and f[0] == "rektangel":
            _, x0, y0, x1, y1 = f
            return ("rektangel", x0, y0, x1, max(y0, y1 + e["bunn_per_lag"] * lag))
        return f

    m_form = [(e, maske_fra_form(form_av(e), h, w)) for e in opp["masker"]]
    o_form = {k: (e, maske_fra_form(form_av(e), h, w)) for k, e in opp["omrader"].items()}

    def masker_for(lag):
        maske = np.zeros((h, w), bool)
        dyn = lambda e: isinstance(e, dict) and ("bunn_per_lag" in e or "per_lag" in e)
        for e, m in m_form:
            if aktiv(e, lag):
                maske |= maske_fra_form(form_for_lag(e, lag), h, w) if dyn(e) else m
        return maske, {k: ((maske_fra_form(form_for_lag(e, lag), h, w) if dyn(e) else m) & ~maske)
                       for k, (e, m) in o_form.items() if aktiv(e, lag)}

    rader = []
    for _, r in ir[(ir.fase == "pause") & (ir.t_rel >= MIN_S_ETTER_STOPP)].iterrows():
        fil = mappe / r.imagename.replace(".png", ".csv")
        if not fil.exists():
            continue
        a = np.loadtxt(fil, delimiter=",")
        _, omr = masker_for(int(r.lag))
        rad = dict(bilde=r.imagename, timestamp=r.timestamp, lag=int(r.lag), t_etter_stopp=r.t_rel)
        for k, m in omr.items():
            v = a[m]
            if v.size == 0:
                continue
            rad[f"{k}_maks"], rad[f"{k}_p90"], rad[f"{k}_median"] = v.max(), np.percentile(v, 90), np.median(v)
        for k, (x, y) in opp["punkter"].items():
            rad[k] = a[y - 1:y + 2, x - 1:x + 2].mean()
        for k, ((x0, y0), (x1, y1)) in opp["linjer"].items():
            n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
            xs, ys = np.linspace(x0, x1, n).round().astype(int), np.linspace(y0, y1, n).round().astype(int)
            prof = a[ys, xs]
            rad[f"{k}_maks"], rad[f"{k}_median"] = prof.max(), np.median(prof)
        rader.append(rad)
    R = pd.DataFrame(rader)
    # forstyrrede bilder (f.eks. buen fortsatt synlig) ut
    maks_kol = [k for k in R.columns if k.endswith("_maks")]
    R = R[~(R[maks_kol] >= MAKS_GYLDIG_C).any(axis=1)].copy()

    # termopar paa samme tidspunkt
    tc_kol = [k for k in d.columns if re.fullmatch(r"c\d+", k)]
    R = pd.merge_asof(R.sort_values("timestamp"), d[["timestamp", *tc_kol]].sort_values("timestamp"),
                      on="timestamp", direction="nearest", tolerance=pd.Timedelta("2s"))

    # emissivitetskorreksjon
    kor = opp.get("korreksjon")
    ir_kol = [k for k in R.columns if k.endswith(("_maks", "_p90", "_median")) or k in opp["punkter"]]
    if kor and kor[0] == "litteratur":
        for k in ir_kol:
            R[f"{k}_korr"] = litteratur_korriger(R[k].values, kor[1], kor[2])
        print(f"Korreksjon: litteratur ({kor[1]}, {kor[2]} grader), gyldig {LITT_GYLDIG[0]:.0f}-{LITT_GYLDIG[1]:.0f} C")
    elif kor and kor[0] == "egen":
        p = kor[1]
        tc = opp["termopar"][p]
        par = R[[p, tc]].dropna()
        k_, m_ = np.polyfit(par[p], par[tc], 1)
        for k in ir_kol:
            R[f"{k}_korr"] = k_ * R[k] + m_
        print(f"Korreksjon: egen, {tc} = {k_:.3f} * IR({p}) + {m_:.1f}  (n = {len(par)})")

    R.to_csv(ut / f"{navn}_ir_per_bilde.csv", index=False, float_format="%.1f")
    slutt = R.sort_values("t_etter_stopp").groupby("lag").tail(1).sort_values("lag")
    slutt.to_csv(ut / f"{navn}_ir_slutt_av_pause.csv", index=False, float_format="%.1f")

    # --- figur 1: maske-sjekk paa tidlig, midt og sent pausebilde (maskene kan variere med lag)
    valg = [slutt.iloc[min(1, len(slutt) - 1)], slutt.iloc[len(slutt) // 2], slutt.iloc[-1]]
    fig, axs = plt.subplots(1, 3, figsize=(16, 7.5))
    for ax, rr in zip(axs, valg):
        b = np.loadtxt(mappe / rr.bilde.replace(".png", ".csv"), delimiter=",")
        maske, omr = masker_for(int(rr.lag))
        ax.imshow(b, cmap="inferno", vmin=np.percentile(b, 5), vmax=np.percentile(b, 99.7))
        if maske.any():
            ax.contour(maske, [0.5], colors="lime", linewidths=1)
        for k, m in omr.items():
            if m.any():
                ax.contour(m, [0.5], colors="cyan", linewidths=1.2)
                yy, xx = np.where(m); ax.text(xx.mean(), yy.min() - 2, k, color="cyan", fontsize=8, ha="center")
        for k, (x, y) in opp["punkter"].items():
            ax.plot(x, y, "o", mfc="none", mec="white", ms=8); ax.text(x + 3, y - 3, k, color="white", fontsize=8)
        for k, ((x0, y0), (x1, y1)) in opp["linjer"].items():
            ax.plot([x0, x1], [y0, y1], "w-", lw=1.5); ax.text(x1 + 2, y1, k, color="white", fontsize=8)
        ax.set_title(f"etter lag {int(rr.lag)} ({rr.bilde})", fontsize=9)
    fig.suptitle(f"{navn}: gronn = maskert, cyan = omraader", fontsize=10)
    fig.tight_layout(); fig.savefig(ut / f"{navn}_maske.png", dpi=100); plt.close(fig)

    # --- figur 2: forlop over tid
    t0 = d.timestamp.iloc[0]
    fig, ax = plt.subplots(figsize=(12, 5.5))
    for tc in tc_kol:
        if d[tc].notna().any():
            ax.plot((d.timestamp - t0).dt.total_seconds() / 60, d[tc], lw=0.8, label=f"{tc} termopar")
    tm = (R.timestamp - t0).dt.total_seconds() / 60
    suff = "_korr" if kor else ""
    for k in [f"{o}_p90" for o in opp["omrader"]] + list(opp["punkter"]):
        if k + suff in R:
            ax.plot(tm, R[k + suff], ".", ms=4, label=f"IR {k}{' (korrigert)' if kor else ''}")
    ax.set_xlabel("Tid fra start (min)"); ax.set_ylabel("Temperatur (C)"); ax.grid(alpha=0.3)
    ax.legend(fontsize=8, ncol=2); ax.set_title(f"{navn}: termopar og IR (bare pausebilder)")
    fig.tight_layout(); fig.savefig(ut / f"{navn}_forlop.png", dpi=110); plt.close(fig)

    # --- figur 3: slutt av hver pause
    fig, ax = plt.subplots(figsize=(9, 5))
    for k in [f"{o}_p90" for o in opp["omrader"]]:
        if k not in slutt:
            continue
        ax.plot(slutt.lag + 1, slutt[k], "o-", label=f"IR {k}")
        if k + "_korr" in slutt:
            ax.plot(slutt.lag + 1, slutt[k + "_korr"], "o--", label=f"IR {k} korrigert")
    for tc in tc_kol:
        if slutt[tc].notna().any():
            ax.plot(slutt.lag + 1, slutt[tc], "s-", color="k", alpha=0.6, label=f"{tc} termopar")
    ax.set_xlabel("Lag som starter"); ax.set_ylabel("C"); ax.grid(alpha=0.3); ax.legend(fontsize=8)
    ax.set_title(f"{navn}: temperatur ved slutten av hver pause")
    fig.tight_layout(); fig.savefig(ut / f"{navn}_slutt_av_pause.png", dpi=110); plt.close(fig)
    print(f"Lagret i {ut}")
    return R, slutt


def oversikt(mappe, navn, ir, ut):
    """Siste pausebilde etter lag 3, midt og siste lag, med rutenett (piksler) til aa tegne fra."""
    p = ir[ir.fase == "pause"].sort_values("t_rel").groupby("lag").tail(1).sort_values("lag")
    if p.empty:
        return
    valg = [p.iloc[min(2, len(p) - 1)], p.iloc[len(p) // 2], p.iloc[-1]]
    fig, axs = plt.subplots(1, 3, figsize=(16, 7.5))
    for ax, rr in zip(axs, valg):
        b = np.loadtxt(mappe / rr.imagename.replace(".png", ".csv"), delimiter=",")
        ax.imshow(b, cmap="inferno", vmin=np.percentile(b, 5), vmax=np.percentile(b, 99.7))
        ax.set_xticks(range(0, b.shape[1], 20)); ax.set_yticks(range(0, b.shape[0], 20))
        ax.grid(color="w", alpha=0.25); ax.tick_params(labelsize=7)
        ax.set_title(f"etter lag {int(rr.lag)} ({rr.imagename}, {rr.t_rel:.0f} s etter stopp)", fontsize=9)
    fig.suptitle(f"{navn}: uten oppsett - tegn masker/omraader med --tegn", fontsize=10)
    fig.tight_layout(); fig.savefig(ut / f"{navn}_oversikt.png", dpi=100); plt.close(fig)


def tegn(rel):
    """Klikk inn masker, omraader, punkter og linjer paa bilder fra kjoringen. Lagrer ir_oppsett.json."""
    import matplotlib as mpl
    for backend in ("TkAgg", "QtAgg"):
        try:
            mpl.use(backend, force=True); break
        except Exception:
            pass
    import matplotlib.pyplot as plt2
    mappe = UBEHANDLET / rel
    ir = pd.read_csv(mappe / "ir1.log")
    d, buer = les_logger(mappe)
    ir["timestamp"] = pd.to_datetime(ir["timestamp"]).astype("datetime64[ns]")
    ir[["fase", "lag", "t_rel"]] = ir["timestamp"].apply(lambda t: pd.Series(fase(t, buer)))
    pauser = [(b[0] - a[1]).total_seconds() for a, b in zip(buer, buer[1:])]
    if pauser:
        ir = ir[~((ir.fase == "pause") & (ir.t_rel > 1.3 * float(np.median(pauser))))]
    p = ir[ir.fase == "pause"].sort_values("t_rel").groupby("lag").tail(1).sort_values("lag")
    p = p.rename(columns={"imagename": "bilde"})
    fil = mappe / "ir_oppsett.json"
    opp = json.loads(fil.read_text(encoding="utf-8")) if fil.exists() else \
        dict(masker=[], omrader={}, punkter={}, linjer={}, termopar={}, korreksjon=None)
    print("Lag med pausebilder:", p.lag.tolist())
    while True:
        valg = input("\nNytt element: [m]aske, [o]mraade, [p]unkt, [l]inje, [k]orreksjon, [t]ermopar, [q] lagre og avslutt: ").strip().lower()
        if valg == "q":
            break
        if valg == "k":
            v = input("  None | litteratur raw 30 | egen P1: ").split()
            opp["korreksjon"] = None if not v or v[0] == "None" else ([v[0], v[1], float(v[2])] if v[0] == "litteratur" else v)
            continue
        if valg == "t":
            pkt, tc = input("  punkt termopar (f.eks. P1 c1): ").split()
            opp["termopar"][pkt] = tc
            continue
        lag = int(input(f"  Vis bildet etter lag ({p.lag.min()}-{p.lag.max()}): ") or p.lag.max())
        rr = p[p.lag == lag].iloc[0]
        b = np.loadtxt(mappe / rr.bilde.replace(".png", ".csv"), delimiter=",")
        fig, ax = plt2.subplots(figsize=(7, 9))
        ax.imshow(b, cmap="inferno", vmin=np.percentile(b, 5), vmax=np.percentile(b, 99.7))
        ax.set_xticks(range(0, b.shape[1], 20)); ax.set_yticks(range(0, b.shape[0], 20)); ax.grid(color="w", alpha=0.25)
        ax.set_title(f"etter lag {lag}: klikk punkter, Enter = ferdig, hoyreklikk = angre")
        n = {"p": 1, "l": 2}.get(valg, -1)
        pts = [(int(round(x)), int(round(y))) for x, y in plt2.ginput(n=n, timeout=0)]
        plt2.close(fig)
        navn = input("  Navn: ").strip()
        if valg == "p":
            opp["punkter"][navn] = pts[0]
            continue
        if valg == "l":
            opp["linjer"][navn] = pts[:2]
            continue
        form = ["polygon", pts]
        fra = input("  Gjelder fra lag (Enter = alle): ").strip()
        til = input("  Gjelder til og med lag (Enter = alle): ").strip()
        e = dict(form=form)
        if fra: e["fra_lag"] = int(fra)
        if til: e["til_lag"] = int(til)
        if valg == "m":
            opp["masker"].append(e)
        else:
            opp["omrader"][navn] = e
    fil.write_text(json.dumps(opp, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Lagret {fil}. Kjor uten --tegn for aa analysere, og sjekk maske-figuren.")


def ir_alle(mappe=""):
    """Kjor analyser() for alle kjoringer under Ubehandlet/<mappe> som har ir1.log."""
    kjoringer = sorted(p.parent for p in (UBEHANDLET / mappe).rglob("ir1.log"))
    if not kjoringer:
        print("Fant ingen ir1.log under", UBEHANDLET / mappe)
    for k in kjoringer:
        rel = k.relative_to(UBEHANDLET).as_posix()
        print(f"\nIR: {rel}")
        try:
            analyser(rel)
        except Exception as ex:
            print("  HOPPER OVER:", ex)


if __name__ == "__main__":
    if "--tegn" in sys.argv:
        for rel in [a for a in sys.argv[1:] if not a.startswith("--")]:
            tegn(rel)
        sys.exit(0)
    if len(sys.argv) < 2:
        print("Bruk: python ir_analyse.py <dato/kjoring>, f.eks. 12/16/D2_B1")
        sys.exit(1)
    for rel in sys.argv[1:]:
        analyser(rel)

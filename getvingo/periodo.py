"""Periodo di riferimento delle analisi (02/12/2026 notte, richiesta dell'utente): uguale in tutte le pagine di analisi
(console e Statistiche del dealer). Parametri nell'indirizzo: ?periodo=oggi|settimana|mese|3m|6m|12m|pers&dal=…&al=…"""
from datetime import date, datetime, timedelta

from .models import adesso

SCELTE = [("oggi", "Oggi"), ("settimana", "Questa settimana"), ("mese", "Questo mese"), ("3m", "Ultimi 3 mesi"),
          ("6m", "Ultimi 6 mesi"), ("12m", "Ultimi 12 mesi"), ("pers", "Personalizzato")]
NOMI = dict(SCELTE)
VECCHI = {"30": "mese", "90": "3m", "365": "12m", "tutto": "12m"}  # indirizzi di prima


def _mesi_fa(d, n):
    m = d.month - n
    a = d.year
    while m <= 0:
        m += 12
        a -= 1
    giorno = min(d.day, 28)
    return d.replace(year=a, month=m, day=giorno)


def leggi(args, predefinito="3m"):
    """Dal dizionario dei parametri: {chiave, nome, dal, al (escluso), dal_txt, al_txt, giorni, testo}."""
    k = args.get("periodo") or predefinito
    k = VECCHI.get(k, k)
    if k not in NOMI:
        k = predefinito
    ora = adesso()
    oggi = ora.replace(hour=0, minute=0, second=0, microsecond=0)
    al = ora + timedelta(seconds=1)
    if k == "oggi":
        dal = oggi
    elif k == "settimana":
        dal = oggi - timedelta(days=oggi.weekday())
    elif k == "mese":
        dal = oggi.replace(day=1)
    elif k in ("3m", "6m", "12m"):
        dal = _mesi_fa(oggi, int(k[:-1]))
    else:
        try:
            d1 = date.fromisoformat(args.get("dal") or "")
            d2 = date.fromisoformat(args.get("al") or "") if args.get("al") else oggi.date()
        except ValueError:
            d1, d2 = (oggi - timedelta(days=30)).date(), oggi.date()
        if d2 < d1:
            d1, d2 = d2, d1
        dal = datetime.combine(d1, datetime.min.time())
        al = datetime.combine(d2, datetime.min.time()) + timedelta(days=1)
    giorni = max(1, (al - dal).days)
    testo = (NOMI[k] if k != "pers" else f"dal {dal:%d/%m/%Y} al {(al - timedelta(days=1)):%d/%m/%Y}")
    return {"chiave": k, "nome": NOMI[k], "dal": dal, "al": al, "dal_txt": dal.date().isoformat(),
            "al_txt": (al - timedelta(seconds=1)).date().isoformat(), "giorni": giorni, "testo": testo}

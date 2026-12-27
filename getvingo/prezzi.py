"""Prezzo a fasce di stock (27/12/2026, scelta di Enrico): un importo fisso di attivazione e una fee mensile fissa che
dipende solo da quanti veicoli ci sono in stock. Le fasce stanno in JSON [[fino a, centesimi al mese], …] sul pacchetto
(Piano.fasce) e, copiate quando si applica, sul dealer (Organizzazione.fasce): cambiare il listino non tocca chi ha già
un prezzo. Senza fasce vale il prezzo di prima (quota per veicolo + ingressi compresi)."""
import json

FASCE_MODULO = 4  # righe nei moduli della console


def leggi(testo):
    """[(fino a, centesimi)] in ordine di stock; [] se non ci sono fasce."""
    try:
        righe = json.loads(testo) if testo else []
    except ValueError:
        return []
    return sorted((int(a), int(c)) for a, c in righe)


def scrivi(fasce):
    return json.dumps([list(f) for f in sorted(fasce)]) if fasce else None


def fascia(fasce, veicoli):
    """(fino a, centesimi) per lo stock dato. Oltre l'ultima fascia resta l'ultima: il prezzo si concorda a mano."""
    return next((f for f in fasce if (veicoli or 0) <= f[0]), fasce[-1])


def oltre(fasce, veicoli):
    return bool(fasce) and (veicoli or 0) > fasce[-1][0]


def stock_per_fascia(media, media_prima=None):
    """Si sale di fascia solo dopo due mesi di fila oltre il limite: conta il più basso degli ultimi due mesi."""
    return media or 0 if media_prima is None else min(media or 0, media_prima)


def dal_modulo(form, euro, intero, errore):
    """Fasce scritte nel modulo (fascia_1, prezzo_1, …). Una riga vuota si salta, una a metà è un errore."""
    out = []
    for n in range(1, FASCE_MODULO + 1):
        fino, cent = intero(form.get(f"fascia_{n}")), euro(form.get(f"prezzo_{n}"))
        if not fino and cent is None:
            continue
        if not fino or cent is None:
            raise errore(f"Fascia {n}: servono sia i veicoli sia l'importo al mese.")
        out.append((fino, cent))
    if len({f for f, _ in out}) != len(out):
        raise errore("Due fasce hanno lo stesso numero di veicoli.")
    return scrivi(out)

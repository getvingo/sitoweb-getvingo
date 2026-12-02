"""Verifica in due passaggi (02/12/2026): codici a 6 cifre che cambiano ogni 30 secondi (TOTP, RFC 6238),
compatibili con Password di iPhone, Google Authenticator, Microsoft Authenticator, Authy. Senza librerie."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote


def nuovo_segreto():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _codice(segreto, passo):
    chiave = base64.b32decode(segreto + "=" * (-len(segreto) % 8), casefold=True)
    h = hmac.new(chiave, struct.pack(">Q", passo), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def verifica(segreto, codice, adesso=None):
    """Vale il codice di adesso, quello di 30 s fa e quello dei prossimi 30 s (orologi non perfetti)."""
    codice = "".join(c for c in (codice or "") if c.isdigit())
    if not segreto or len(codice) != 6:
        return False
    passo = int((adesso or time.time()) // 30)
    return any(hmac.compare_digest(_codice(segreto, passo + d), codice) for d in (-1, 0, 1))


def link_app(segreto, email, emittente="Getvingo"):
    """otpauth://… : toccato dal telefono apre l'app delle password e aggiunge il codice."""
    return (f"otpauth://totp/{quote(emittente)}:{quote(email)}?secret={segreto}"
            f"&issuer={quote(emittente)}&algorithm=SHA1&digits=6&period=30")


def a_gruppi(segreto):
    return " ".join(segreto[i:i + 4] for i in range(0, len(segreto), 4))

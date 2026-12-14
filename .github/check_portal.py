"""
Prüft, ob das Online-Terminbuchungsportal wirklich funktioniert.

Ablauf:
  1. Portal im (unsichtbaren) Browser öffnen
  2. Auf "Suche" klicken - so wie ein Patient
  3. Warten, bis "Terminvorschläge" erscheinen
     -> erscheinen sie, ist das Portal ONLINE
     -> erscheint nichts, ist es OFFLINE (so verhält es sich bei Serverproblemen)

E-Mails werden nur bei einer Änderung verschickt (online -> offline und
offline -> online) sowie als Erinnerung, solange das Portal offline bleibt.
Es wird nur gesucht, niemals ein Termin gebucht.
"""

import os
import smtplib
import ssl
import sys
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

# ---------------------------------------------------------------- Einstellungen
# Die Adresse des Portals steht im GitHub-Secret PORTAL_URL (nicht öffentlich)
PORTAL_URL = os.environ.get("PORTAL_URL", "").strip()
WARTEZEIT_SEKUNDEN = 30          # so lange wird nach dem Klick auf Ergebnisse gewartet
VERSUCHE = 2                     # erst nach 2 Fehlversuchen gilt das Portal als offline
PAUSE_ZWISCHEN_VERSUCHEN = 30    # Sekunden
ERINNERUNG_NACH_STUNDEN = 2      # Erinnerungs-Mail, solange das Portal offline ist
STATUS_DATEI = "status/status.txt"
SCREENSHOT = "screenshot.png"
ZEITZONE = ZoneInfo("Europe/Berlin")


def portal_pruefen() -> tuple[bool, str]:
    """Gibt (online?, Beschreibung) zurück."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        seite = browser.new_page(locale="de-DE", viewport={"width": 1024, "height": 900})
        try:
            antwort = seite.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=45_000)
            if antwort is None or antwort.status >= 400:
                status = antwort.status if antwort else "keine Antwort"
                return False, f"Die Seite antwortet mit einem Fehler (HTTP-Status {status})."

            # Der Such-Knopf des Dampsoft-Portals (data-ds-rid="suchButton")
            such_knopf = seite.locator("button[data-ds-rid='suchButton']").first
            try:
                such_knopf.wait_for(state="visible", timeout=30_000)
            except Exception:
                return False, "Das Suchformular wurde nicht angezeigt."

            # Kurz warten, bis die Seite fertig aufgebaut ist, dann suchen
            seite.wait_for_timeout(2_000)
            such_knopf.click()

            try:
                seite.wait_for_function(
                    "() => location.hash.includes('view=ergebnis')"
                    " || document.body.innerText.includes('Terminvorschläge')",
                    timeout=WARTEZEIT_SEKUNDEN * 1000,
                )
                return True, "Die Terminsuche liefert Ergebnisse."
            except Exception:
                return False, (
                    f"Nach Klick auf 'Suche' kamen innerhalb von {WARTEZEIT_SEKUNDEN} "
                    "Sekunden keine Terminvorschläge (Portal hängt)."
                )
        except Exception as fehler:
            return False, f"Die Seite konnte nicht geladen werden ({type(fehler).__name__})."
        finally:
            try:
                seite.screenshot(path=SCREENSHOT, full_page=True)
            except Exception:
                pass
            browser.close()


def status_lesen() -> tuple[str, float]:
    """Letzter bekannter Zustand und Zeitpunkt der letzten Mail."""
    try:
        with open(STATUS_DATEI, encoding="utf-8") as f:
            zustand, letzte_mail = f.read().split()
            return zustand, float(letzte_mail)
    except Exception:
        return "online", 0.0


def status_schreiben(zustand: str, letzte_mail: float) -> None:
    os.makedirs(os.path.dirname(STATUS_DATEI), exist_ok=True)
    with open(STATUS_DATEI, "w", encoding="utf-8") as f:
        f.write(f"{zustand} {letzte_mail}")


def mail_senden(betreff: str, text: str, mit_screenshot: bool) -> None:
    fehlend = [n for n in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "MAIL_TO")
               if not os.environ.get(n, "").strip()]
    if fehlend:
        raise SystemExit("Diese Secrets fehlen oder sind leer: " + ", ".join(fehlend))
    host = os.environ["SMTP_HOST"].strip()
    port = int(os.environ.get("SMTP_PORT", "").strip() or "587")
    benutzer = os.environ["SMTP_USER"].strip()
    passwort = os.environ["SMTP_PASSWORD"]
    absender = os.environ.get("MAIL_FROM", "").strip() or benutzer
    empfaenger = [a.strip() for a in os.environ["MAIL_TO"].split(",") if a.strip()]

    nachricht = EmailMessage()
    nachricht["Subject"] = betreff
    nachricht["From"] = absender
    nachricht["To"] = ", ".join(empfaenger)
    nachricht.set_content(text)
    if mit_screenshot and os.path.exists(SCREENSHOT):
        with open(SCREENSHOT, "rb") as f:
            nachricht.add_attachment(f.read(), maintype="image", subtype="png",
                                     filename="portal.png")

    kontext = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=kontext, timeout=30) as server:
            server.login(benutzer, passwort)
            server.send_message(nachricht)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls(context=kontext)
            server.login(benutzer, passwort)
            server.send_message(nachricht)


def main() -> int:
    if not PORTAL_URL:
        raise SystemExit("Das Secret PORTAL_URL fehlt oder ist leer.")

    # Testmodus: verschickt nur eine Test-Mail
    if os.environ.get("TESTMAIL") == "true":
        mail_senden(
            "Test: Portal-Überwachung eingerichtet",
            "Diese Test-Mail zeigt, dass der E-Mail-Versand der Portal-Überwachung "
            "funktioniert.\n\nÜberwachte Adresse: " + PORTAL_URL,
            mit_screenshot=False,
        )
        print("Test-Mail verschickt.")
        return 0

    online, beschreibung = False, ""
    for versuch in range(1, VERSUCHE + 1):
        online, beschreibung = portal_pruefen()
        print(f"Versuch {versuch}: {'ONLINE' if online else 'OFFLINE'} - {beschreibung}")
        if online:
            break
        if versuch < VERSUCHE:
            time.sleep(PAUSE_ZWISCHEN_VERSUCHEN)

    jetzt = time.time()
    uhrzeit = datetime.now(timezone.utc).astimezone(ZEITZONE).strftime("%d.%m.%Y %H:%M Uhr")
    alter_zustand, letzte_mail = status_lesen()
    neuer_zustand = "online" if online else "offline"

    if neuer_zustand == "offline" and alter_zustand == "online":
        mail_senden(
            "⚠️ Terminbuchungsportal ist OFFLINE",
            f"Das Online-Terminbuchungsportal funktioniert seit ca. {uhrzeit} nicht.\n\n"
            f"Befund: {beschreibung}\n\nAdresse: {PORTAL_URL}\n\n"
            f"Sie erhalten alle {ERINNERUNG_NACH_STUNDEN} Stunden eine Erinnerung, "
            "solange das Problem besteht, und eine Nachricht, sobald es wieder läuft.\n"
            "Im Anhang: Bildschirmfoto der Seite.",
            mit_screenshot=True,
        )
        letzte_mail = jetzt
    elif neuer_zustand == "offline" and jetzt - letzte_mail >= ERINNERUNG_NACH_STUNDEN * 3600:
        mail_senden(
            "⚠️ Erinnerung: Terminbuchungsportal ist weiterhin OFFLINE",
            f"Stand {uhrzeit}: Das Portal funktioniert weiterhin nicht.\n\n"
            f"Befund: {beschreibung}\n\nAdresse: {PORTAL_URL}",
            mit_screenshot=True,
        )
        letzte_mail = jetzt
    elif neuer_zustand == "online" and alter_zustand == "offline":
        mail_senden(
            "✅ Terminbuchungsportal ist wieder ONLINE",
            f"Stand {uhrzeit}: Die Terminsuche funktioniert wieder.\n\nAdresse: {PORTAL_URL}",
            mit_screenshot=False,
        )
        letzte_mail = jetzt

    status_schreiben(neuer_zustand, letzte_mail)
    return 0


if __name__ == "__main__":
    sys.exit(main())

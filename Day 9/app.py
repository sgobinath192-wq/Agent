#!/usr/bin/env python3
"""Weather travel agent: Open-Meteo -> Gmail. Needs: pip install requests"""
import getpass, html, json, logging, os, smtplib, ssl, sys, time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import requests

# ---------------- CONFIGURATION (edit these) ----------------
LATITUDE, LONGITUDE = 8.1833, 77.4119     # replace with your exact coordinates
PLACE_NAME = "Nagercoil"
TZ_NAME = "Asia/Kolkata"
TZ = timezone(timedelta(hours=5, minutes=30))
SEND_TIME = "06:30:00"                    # 24-hour HH:MM:SS
SENDER = os.getenv("GMAIL_ADDRESS", "")
RECEIVER = os.getenv("RECEIVER_EMAIL", "")
PREPARE_SECONDS = 90                      # start fetching this long before send time
LATE_LIMIT = 600                          # skip if the PC wakes later than this

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s",
                    handlers=[logging.StreamHandler(),
                              logging.FileHandler("agent.log", encoding="utf-8")])
log = logging.info
secrets = {}

WMO = {0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog",
       48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
       56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
       65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain", 71: "Light snow",
       73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light showers",
       81: "Showers", 82: "Violent showers", 85: "Snow showers", 86: "Snow showers",
       95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}


def secret(name, label, hidden=True):
    """Read from environment, else ask once. Never written to disk."""
    if name not in secrets:
        value = os.getenv(name) or (getpass.getpass if hidden else input)(f"{label}: ")
        value = value.strip()
        if name == "GMAIL_APP_PASSWORD":
            value = value.replace(" ", "")
        if not value:
            raise ValueError(f"{label} is required")
        secrets[name] = value
    return secrets[name]


def retry(action, attempts=3):
    for i in range(attempts):
        try:
            return action()
        except requests.RequestException as error:
            if i == attempts - 1:
                raise
            log(f"Network problem, retrying: {error}")
            time.sleep(3 * (i + 1))


# ---------------- WEATHER ----------------
def fetch_weather(when):
    params = {
        "latitude": LATITUDE, "longitude": LONGITUDE, "timezone": TZ_NAME,
        "forecast_days": 2,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "precipitation,weather_code,wind_speed_10m,wind_gusts_10m",
        "hourly": "temperature_2m,precipitation_probability,precipitation,"
                  "weather_code,wind_gusts_10m,visibility,uv_index",
        "daily": "sunrise,sunset",
    }

    def call():
        r = requests.get("https://api.open-meteo.com/v1/forecast",
                         params=params, timeout=20)
        r.raise_for_status()
        return r.json()

    data = retry(call)
    h = data["hourly"]
    start = when.strftime("%Y-%m-%dT%H:00")
    first = next(i for i, t in enumerate(h["time"]) if t >= start)
    hours = [{k: v[i] for k, v in h.items()}
             for i in range(first, min(first + 12, len(h["time"])))]
    day = data["daily"]["time"].index(when.strftime("%Y-%m-%d"))
    return {"current": data["current"], "hours": hours,
            "sunrise": data["daily"]["sunrise"][day][-5:],
            "sunset": data["daily"]["sunset"][day][-5:],
            "grid": (data["latitude"], data["longitude"])}


def peak(hours, key):
    return max((h[key] for h in hours if h[key] is not None), default=0)


def decide(w):
    """Umbrella and vehicle rules."""
    hours = w["hours"]
    chance = peak(hours, "precipitation_probability")
    rain = sum(h["precipitation"] or 0 for h in hours)
    gust = peak(hours, "wind_gusts_10m")
    storm = any(h["weather_code"] >= 95 for h in hours)
    low_view = any((h["visibility"] or 99999) < 1000 for h in hours)
    umbrella = "Carry an umbrella" if chance >= 40 or rain >= 1 else "Not needed"
    if peak(hours, "uv_index") >= 8 and umbrella == "Not needed":
        umbrella = "Useful for strong sun"
    if storm or gust >= 45 or rain >= 5 or low_view:
        vehicle = "Prefer car"
    elif chance >= 50:
        vehicle = "Car preferred; bike only with rain gear"
    else:
        vehicle = "Bike is fine (wear a helmet)"
    return {"umbrella": umbrella, "vehicle": vehicle, "rain_chance": chance,
            "rain_mm": round(rain, 1), "max_gust": gust, "thunderstorm": storm}


# ---------------- ADVICE ----------------
def advice(w, d):
    hours = w["hours"]
    warmest = peak(hours, "temperature_2m")
    best = min(hours, key=lambda h: (h["weather_code"] >= 95,
                                     h["precipitation_probability"] or 0))
    if warmest >= 30:
        clothing = "Light cotton clothing; carry drinking water."
    elif warmest >= 20:
        clothing = "Comfortable light clothing."
    else:
        clothing = "Carry a light jacket."
    return {"summary": f"Up to {warmest} °C with rain chance up to {d['rain_chance']}%.",
            "clothing": clothing,
            "best_time": f"Around {best['time'][-5:]} has the lowest rain risk.",
            "caution": "Thunderstorm expected; avoid open areas." if d["thunderstorm"]
                       else "No thunderstorm in the next 12 hours of forecast."}


# ---------------- EMAIL ----------------
def plain(value):
    """Escape for HTML and drop emojis and pictographs."""
    text = "".join(c for c in str(value)
                   if ord(c) < 0x2190 and c != "\u200d")
    return html.escape(text)


def table(title, head, rows):
    cell = "border:1px solid #d9dde1;padding:8px 10px;text-align:left;"
    top = "".join(f'<th style="{cell}background:#f1f3f5">{plain(x)}</th>' for x in head)
    body = "".join("<tr>" + "".join(f'<td style="{cell}">{plain(x)}</td>' for x in row)
                   + "</tr>" for row in rows)
    return (f'<h3 style="font-size:15px;margin:20px 0 8px">{plain(title)}</h3>'
            f'<table style="border-collapse:collapse;width:100%;font-size:13px">'
            f"<tr>{top}</tr>{body}</table>")


def build_email(when):
    log("Fetching weather")
    w = fetch_weather(when)
    d = decide(w)
    log("Generating guidance")
    a = advice(w, d)
    c = w["current"]
    guide = [("Summary", a["summary"]), ("Umbrella", d["umbrella"]),
             ("Vehicle", d["vehicle"]), ("Clothing", a["clothing"]),
             ("Best time to go", a["best_time"]), ("Caution", a["caution"])]
    now = [("Condition", WMO.get(c["weather_code"], "Unknown")),
           ("Temperature", f"{c['temperature_2m']} °C (feels {c['apparent_temperature']} °C)"),
           ("Humidity", f"{c['relative_humidity_2m']}%"),
           ("Rain (current)", f"{c['precipitation']} mm"),
           ("Wind / gusts", f"{c['wind_speed_10m']} / {c['wind_gusts_10m']} km/h"),
           ("Sunrise / sunset", f"{w['sunrise']} / {w['sunset']}"),
           ("Observed at", c["time"].replace("T", " "))]
    hourly = [(h["time"][-5:], WMO.get(h["weather_code"], "Unknown"),
               f"{h['temperature_2m']} °C", f"{h['precipitation_probability']}%",
               f"{h['wind_gusts_10m']} km/h") for h in w["hours"]]
    subject = f"Travel weather: {PLACE_NAME}, {when:%d %b %Y}"
    note = (f"Coordinates {LATITUDE}, {LONGITUDE} (forecast grid {w['grid'][0]:.4f}, "
            f"{w['grid'][1]:.4f}). Weather data by Open-Meteo.com.")
    page = ('<div style="font-family:Arial,sans-serif;color:#2b2f33;max-width:640px">'
            f'<h2 style="font-size:18px">{plain(subject)}</h2>'
            + table("Travel guidance", ("Item", "Advice"), guide)
            + table("Current conditions", ("Measure", "Value"), now)
            + table("Next 12 hours", ("Time", "Sky", "Temp", "Rain", "Gusts"), hourly)
            + f'<p style="font-size:11px;color:#6b7178">{plain(note)}</p></div>')
    text = "\n".join([subject, ""] + [f"{k}: {v}" for k, v in guide + now] + ["", note])
    return subject, text, page


def send_email(content, target=None):
    subject, text, page = content
    sender = SENDER or secret("GMAIL_ADDRESS", "Your Gmail address", False)
    receiver = RECEIVER or secret("RECEIVER_EMAIL", "Receiver email", False)
    password = secret("GMAIL_APP_PASSWORD", "Gmail app password")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, receiver
    msg.set_content(text)
    msg.add_alternative(page, subtype="html")
    if target:
        wait_until(target - timedelta(seconds=8))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30,
                          context=ssl.create_default_context()) as smtp:
        smtp.login(sender, password)          # connect early, send on the second
        if target:
            wait_until(target)
        smtp.send_message(msg)
    log(f"Email sent to {receiver}")


# ---------------- SCHEDULER ----------------
def wait_until(target, show=False):
    while (left := (target - datetime.now(TZ)).total_seconds()) > 0:
        if show:
            h, rest = divmod(int(left), 3600)
            print(f"\r  Next run in {h:02}:{rest // 60:02}:{rest % 60:02} "
                  "(Ctrl+C for menu) ", end="", flush=True)
        # short sleeps near the target; re-reading the clock prevents drift
        time.sleep(min(left, 1) if left > 1 else min(left, 0.005))


def next_run(clock):
    t = datetime.strptime(clock, "%H:%M:%S").time()
    now = datetime.now(TZ)
    run = datetime.combine(now.date(), t, TZ)
    return run if run > now + timedelta(seconds=10) else run + timedelta(days=1)


def schedule(clock):
    # ask for every credential now, so the unattended run never stops to prompt
    if not SENDER:
        secret("GMAIL_ADDRESS", "Your Gmail address", False)
    if not RECEIVER:
        secret("RECEIVER_EMAIL", "Receiver email", False)
    secret("GMAIL_APP_PASSWORD", "Gmail app password")
    target = next_run(clock)
    while True:
        log(f"Scheduled for {target:%d %b %Y %H:%M:%S} {TZ_NAME}")
        wait_until(target - timedelta(seconds=PREPARE_SECONDS), show=True)
        print()
        try:
            if (datetime.now(TZ) - target).total_seconds() > LATE_LIMIT:
                log("Run missed (computer asleep?). Skipping.")
            else:
                send_email(build_email(target), target)
        except Exception as error:            # keep the daily schedule alive
            log(f"Run failed: {error}")
        target += timedelta(days=1)


# ---------------- SETUP PROMPTS ----------------
def ask_place():
    """Enter keeps the current place. Accepts a place name or exact lat,lon."""
    global PLACE_NAME, LATITUDE, LONGITUDE
    while True:
        value = input(f"Place name or lat,lon [{PLACE_NAME}]: ").strip()
        if not value:
            return
        try:
            lat, lon = (float(x) for x in value.split(","))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                LATITUDE, LONGITUDE = lat, lon
                PLACE_NAME = input("Label for this spot: ").strip() or value
                return
        except ValueError:
            pass

        def search():
            r = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                             params={"name": value, "count": 5}, timeout=20)
            r.raise_for_status()
            return r.json().get("results", [])

        found = retry(search)
        if not found:
            print("Place not found. Try the town name only, or enter lat,lon.")
            continue
        for i, p in enumerate(found, 1):
            area = ", ".join(x for x in (p.get("admin2"), p.get("admin1"),
                                         p.get("country")) if x)
            print(f"  {i}. {p['name']} ({area}) {p['latitude']}, {p['longitude']}")
        pick = input("Choose a number (Enter to search again): ").strip()
        if pick.isdecimal() and 1 <= int(pick) <= len(found):
            p = found[int(pick) - 1]
            PLACE_NAME, LATITUDE, LONGITUDE = p["name"], p["latitude"], p["longitude"]
            return


def ask_receiver():
    global RECEIVER
    while True:
        value = input(f"Receiver email [{RECEIVER or 'required'}]: ").strip() or RECEIVER
        name, _, domain = value.partition("@")
        if name and "." in domain and " " not in value:
            RECEIVER = value
            return
        print("Please enter a valid email address.")


def ask_needed():
    print("\nSETUP: choose your place. Other details are asked when needed.")
    ask_place()
    print(f"Selected: {PLACE_NAME} ({LATITUDE}, {LONGITUDE})")


# ---------------- MENU ----------------
def test_gmail():
    sender = SENDER or secret("GMAIL_ADDRESS", "Your Gmail address", False)
    password = secret("GMAIL_APP_PASSWORD", "Gmail app password")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30,
                          context=ssl.create_default_context()) as smtp:
        smtp.login(sender, password)
    log(f"Gmail login successful for {sender} (no email sent)")


def show_settings(clock):
    def saved(name):
        return "set" if os.getenv(name) or name in secrets else "not set (asked when needed)"

    rows = [("Place", PLACE_NAME), ("Coordinates", f"{LATITUDE}, {LONGITUDE}"),
            ("Time zone", TZ_NAME), ("Schedule time", clock),
            ("Sender", SENDER or secrets.get("GMAIL_ADDRESS", "not set")),
            ("Receiver", RECEIVER or secrets.get("RECEIVER_EMAIL", "not set")),
            ("App password", saved("GMAIL_APP_PASSWORD"))]
    print()
    for name, value in rows:
        print(f"  {name:<15}{value}")


def main():
    clock = SEND_TIME
    ask_needed()
    while True:
        print(f"""
==================================================
  WEATHER TRAVEL AGENT
  {PLACE_NAME}   daily at {clock}
==================================================
  1. Send weather report now
  2. Preview report (no email)
  3. Start scheduler
  4. Change place
  5. Test Gmail login
  6. Edit schedule time
  7. Edit receiver
  8. Show settings
  9. Exit""")
        try:
            choice = input("Select (1-9): ").strip()
            if choice == "1":
                send_email(build_email(datetime.now(TZ)))
            elif choice == "2":
                print("\n" + build_email(datetime.now(TZ))[1])
            elif choice == "3":
                schedule(clock)
            elif choice == "4":
                ask_place()
                log(f"Place set to {PLACE_NAME}")
            elif choice == "5":
                test_gmail()
            elif choice == "6":
                value = input("Time HH:MM:SS (24-hour): ").strip()
                next_run(value)               # validates the format
                clock = value
                log(f"Schedule time set to {clock}")
            elif choice == "7":
                ask_receiver()
                log(f"Receiver set to {RECEIVER}")
            elif choice == "8":
                show_settings(clock)
            elif choice == "9":
                return
            else:
                print("Please choose a number from 1 to 9.")
        except KeyboardInterrupt:
            print("\nBack to menu.")
        except EOFError:
            return
        except smtplib.SMTPAuthenticationError:
            secrets.pop("GMAIL_APP_PASSWORD", None)
            secrets.pop("GMAIL_ADDRESS", None)
            log("Gmail login failed. Check the address and 16-character app password.")
        except Exception as error:
            log(f"Error: {error}")


if __name__ == "__main__":
    if "--schedule" in sys.argv:
        ask_needed()
        schedule(SEND_TIME)
    else:
        main()
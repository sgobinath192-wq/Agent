#!/usr/bin/env python3
"""Daily weather + international and Indian news email for GitHub Actions."""
from dotenv import load_dotenv

load_dotenv()
import html
import logging
import os
import re
import smtplib
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import requests

# Configure these in GitHub Actions Variables (or change the defaults).
LATITUDE = float(os.getenv("LATITUDE", "8.1833"))
LONGITUDE = float(os.getenv("LONGITUDE", "77.4119"))
PLACE_NAME = os.getenv("PLACE_NAME", "Nagercoil")
TZ_NAME = os.getenv("TZ_NAME", "Asia/Kolkata")
TIMEZONE = ZoneInfo(TZ_NAME)
CITY_QUERY = os.getenv("CITY_QUERY", "").strip()

GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
INTERNATIONAL_NEWS_API_KEY = os.environ["INTERNATIONAL_NEWS_API_KEY"]
INDIA_NEWS_API_KEY = os.environ["INDIA_NEWS_API_KEY"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"].replace(" ", "")
RECEIVER_EMAIL = os.environ["RECEIVER_EMAIL"]

WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
NEWSDATA_URL = "https://newsdata.io/api/1/latest"
GNEWS_TOP_URL = "https://gnews.io/api/v4/top-headlines"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("weather-news")

WMO_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing rime fog", 51: "Light drizzle",
    53: "Drizzle", 55: "Dense drizzle", 56: "Freezing drizzle",
    57: "Freezing drizzle", 61: "Light rain", 63: "Rain",
    65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Rain showers", 81: "Rain showers", 82: "Heavy rain showers",
    85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm",
    96: "Thunderstorm with hail", 99: "Thunderstorm with hail",
}


def get_with_retries(url, *, params=None, attempts=3):
    last_error = None
    for attempt in range(attempts):
        try:
            response = requests.get(
                url, params=params, timeout=25,
                headers={"User-Agent": "WeatherNewsDigest/1.0"},
            )
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last_error = exc
            if attempt < attempts - 1:
                delay = 2 * (attempt + 1)
                log.warning("Request failed; retrying in %s seconds: %s", delay, exc)
                time.sleep(delay)
    raise last_error



def configure_location():
    """Resolve an optional city name to coordinates using Open-Meteo geocoding."""
    global LATITUDE, LONGITUDE, PLACE_NAME, TZ_NAME, TIMEZONE
    if not CITY_QUERY:
        return
    response = get_with_retries(
        GEOCODING_URL,
        params={"name": CITY_QUERY, "count": 1, "language": "en", "format": "json"},
    )
    results = response.json().get("results") or []
    if not results:
        raise ValueError(f"Could not find the city: {CITY_QUERY}. Check the spelling.")
    place = results[0]
    LATITUDE = float(place["latitude"])
    LONGITUDE = float(place["longitude"])
    PLACE_NAME = ", ".join(
        part for part in (place.get("name"), place.get("admin1"), place.get("country")) if part
    )
    TZ_NAME = place.get("timezone") or TZ_NAME
    TIMEZONE = ZoneInfo(TZ_NAME)
    log.info("Weather location selected: %s (%s, %s)", PLACE_NAME, LATITUDE, LONGITUDE)


def fetch_weather(now):
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "timezone": TZ_NAME,
        "forecast_days": 2,
        "current": (
            "temperature_2m,apparent_temperature,relative_humidity_2m,"
            "precipitation,weather_code,wind_speed_10m,wind_gusts_10m"
        ),
        "hourly": (
            "temperature_2m,precipitation_probability,precipitation,"
            "weather_code,wind_speed_10m"
        ),
        "daily": "sunrise,sunset",
    }
    data = get_with_retries(WEATHER_URL, params=params).json()
    current = data["current"]
    hourly = data["hourly"]

    # Start at the current local hour and include the next 12 hourly periods.
    current_hour = now.strftime("%Y-%m-%dT%H:00")
    start_index = next(
        (i for i, value in enumerate(hourly["time"]) if value >= current_hour),
        0,
    )
    rows = []
    for i in range(start_index, min(start_index + 12, len(hourly["time"]))):
        rows.append({
            "time": hourly["time"][i],
            "temperature": hourly["temperature_2m"][i],
            "rain_probability": hourly["precipitation_probability"][i],
            "precipitation": hourly["precipitation"][i],
            "weather_code": hourly["weather_code"][i],
            "wind_speed": hourly["wind_speed_10m"][i],
        })

    day_index = data["daily"]["time"].index(now.strftime("%Y-%m-%d"))
    return {
        "current": current,
        "hours": rows,
        "sunrise": data["daily"]["sunrise"][day_index][-5:],
        "sunset": data["daily"]["sunset"][day_index][-5:],
    }


def fetch_news(api_key, category, limit):
    """Fetch international headlines from NewsData.io and India headlines from GNews."""
    if category == "International":
        params = {
            "apikey": api_key,
            "language": "en",
            "country": "us,gb,ca,au",
            "size": limit,
        }
        url = NEWSDATA_URL
    else:
        params = {
            "country": "in",
            "lang": "en",
            "max": limit,
            "apikey": api_key,
        }
        url = GNEWS_TOP_URL

    try:
        response = get_with_retries(url, params=params)
        payload = response.json()
        if category == "International":
            if payload.get("status") != "success":
                raise ValueError(payload.get("results", {}).get("message", "NewsData.io returned an error"))
            articles = payload.get("results", [])
            title_key, link_key, source_key, date_key = "title", "link", "source_id", "pubDate"
            description_key = "description"
        else:
            articles = payload.get("articles", [])
            title_key, link_key, source_key, date_key = "title", "url", "source", "publishedAt"
            description_key = "description"

        stories = []
        for article in articles:
            title = (article.get(title_key) or "").strip()
            link = (article.get(link_key) or "").strip()
            source_value = article.get(source_key) or "News source"
            source = source_value.get("name", "News source") if isinstance(source_value, dict) else str(source_value)
            published_raw = article.get(date_key) or ""
            try:
                published = datetime.fromisoformat(
                    published_raw.replace("Z", "+00:00")
                ).astimezone(TIMEZONE).strftime("%d %b, %I:%M %p")
            except (ValueError, TypeError):
                published = "Publication time unavailable"
            if title and link:
                stories.append({
                    "title": title,
                    "link": link,
                    "source": source,
                    "published": published,
                    "description": (article.get(description_key) or "").strip(),
                    "explanation": "",
                })
            if len(stories) >= limit:
                break
        if not stories:
            raise ValueError(f"{category} provider returned no usable headlines")
        return stories
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.exception("Could not fetch %s news: %s", category, exc)
        return [{"title": f"{category} news is temporarily unavailable.", "link": "", "source": "News API unavailable", "published": "", "description": "", "explanation": ""}]



def explain_news_stories(international, india):
    """
    Build a five-line, no-cost explanation using only the headline and
    description returned by the news provider. This is a simple template,
    not an AI-generated or independently verified summary.
    """
    for story in international + india:
        if not story.get("link"):
            story["explanation"] = []
            continue

        title = (story.get("title") or "This news story").strip().rstrip(".")
        source = (story.get("source") or "the news publisher").strip()
        published = (story.get("published") or "").strip()
        description = re.sub(r"<[^>]+>", " ", story.get("description") or "")
        description = html.unescape(re.sub(r"\s+", " ", description)).strip()

        # Split the provider's description into readable sentences.
        sentences = [
            part.strip()
            for part in re.split(r"(?<=[.!?])\s+", description)
            if part.strip()
        ]

        lines = [
            f"This story is about: {title}.",
            f"It was reported by {source}" + (f" on {published}." if published else "."),
        ]

        if sentences:
            lines.append(f"The news description says: {sentences[0]}")
        else:
            lines.append("The news provider did not include an article description.")

        if len(sentences) > 1:
            lines.append(f"Another detail in the description is: {sentences[1]}")
        else:
            lines.append("The available news details do not provide another specific point.")

        lines.append("Open the source link below to read the full report and check further details.")
        story["explanation"] = lines



def esc(value):
    return html.escape(str(value), quote=True)


def make_news_section(title, stories):
    cards = []
    for story in stories:
        headline = esc(story["title"])
        if story["link"]:
            headline = f'<a href="{esc(story["link"])}">{headline}</a>'
        metadata = " · ".join(
            part for part in (story["source"], story["published"]) if part
        )
        explanation_lines = story.get("explanation") or []
        explanation_html = ""
        if explanation_lines:
            explanation_html = (
                '<ol style="margin:8px 0 0;padding-left:22px;color:#374151">'
                + "".join(
                    f'<li style="margin:0 0 5px">{esc(line)}</li>'
                    for line in explanation_lines
                )
                + "</ol>"
            )
        cards.append(
            '<li style="margin:0 0 14px;padding:0 0 12px;'
            'border-bottom:1px solid #e5e7eb">'
            f'<div style="font-weight:600;line-height:1.45">{headline}</div>'
            f'<div style="color:#6b7280;font-size:12px;margin-top:4px">'
            f'{esc(metadata)}</div>'
            f'{explanation_html}</li>'
        )
    return (
        f'<h3 style="margin:24px 0 10px">{esc(title)}</h3>'
        '<ol style="padding-left:22px;margin:0">'
        + "".join(cards)
        + "</ol>"
    )


def make_weather_section(weather, now):
    current = weather["current"]
    condition = WMO_CODES.get(current["weather_code"], "Unknown")
    current_rows = [
        ("Condition", condition),
        ("Temperature", f'{current["temperature_2m"]} °C'),
        ("Feels like", f'{current["apparent_temperature"]} °C'),
        ("Humidity", f'{current["relative_humidity_2m"]}%'),
        ("Precipitation", f'{current["precipitation"]} mm'),
        ("Wind", f'{current["wind_speed_10m"]} km/h'),
        ("Wind gusts", f'{current["wind_gusts_10m"]} km/h'),
        ("Sunrise / sunset", f'{weather["sunrise"]} / {weather["sunset"]}'),
        ("Updated", current.get("time", now.strftime("%Y-%m-%d %H:%M"))),
    ]
    style = "border:1px solid #e5e7eb;padding:8px;text-align:left"
    current_html = "".join(
        f'<tr><th style="{style};background:#f8fafc">{esc(k)}</th>'
        f'<td style="{style}">{esc(v)}</td></tr>'
        for k, v in current_rows
    )
    hourly_headers = "".join(
        f'<th style="{style};background:#f8fafc">{esc(header)}</th>'
        for header in ("Time", "Condition", "Temp", "Rain chance", "Wind")
    )
    hourly_html = "".join(
        f'<tr><td style="{style}">{esc(row["time"][-5:])}</td>'
        f'<td style="{style}">{esc(WMO_CODES.get(row["weather_code"], "Unknown"))}</td>'
        f'<td style="{style}">{esc(row["temperature"])} °C</td>'
        f'<td style="{style}">{esc(row["rain_probability"])}%</td>'
        f'<td style="{style}">{esc(row["wind_speed"])} km/h</td></tr>'
        for row in weather["hours"]
    )
    return (
        f'<h3 style="margin:18px 0 10px">Current conditions — {esc(PLACE_NAME)}</h3>'
        f'<table style="border-collapse:collapse;width:100%;font-size:13px">'
        f'{current_html}</table>'
        '<h3 style="margin:24px 0 10px">Next 12 hours</h3>'
        '<table style="border-collapse:collapse;width:100%;font-size:13px">'
        f'<tr>{hourly_headers}</tr>'
        f'{hourly_html}</table>'
    )


def build_email(now):
    log.info("Fetching weather for %s", PLACE_NAME)
    weather = fetch_weather(now)
    log.info("Fetching international and Indian headlines")
    international = fetch_news(INTERNATIONAL_NEWS_API_KEY, "International", limit=1)
    india = fetch_news(INDIA_NEWS_API_KEY, "India", limit=2)
    log.info("Creating five-line English news notes (free, no AI API)")
    explain_news_stories(international, india)

    date_label = now.strftime("%A, %d %B %Y")
    subject = f"Daily Weather & News — {PLACE_NAME} — {now:%d %b %Y}"

    html_body = (
        '<html><body style="font-family:Arial,sans-serif;color:#1f2937;'
        'max-width:700px;margin:auto;padding:16px;line-height:1.5">'
        f'<h2 style="margin-bottom:4px">{esc(subject)}</h2>'
        f'<div style="color:#6b7280;font-size:13px">{esc(date_label)} · '
        f'{esc(TZ_NAME)}</div>'
        + make_weather_section(weather, now)
        + make_news_section("International — Top 1", international)
        + make_news_section("India — Top 2", india)
        + '<p style="font-size:11px;color:#6b7280;margin-top:24px">'
        'Weather: Open-Meteo. International news: NewsData.io. India news: GNews. '
        'Follow the linked publishers for full articles.</p>'
        '</body></html>'
    )

    lines = [subject, "", f"Weather for {PLACE_NAME}"]
    for key, value in [
        ("Condition", WMO_CODES.get(weather["current"]["weather_code"], "Unknown")),
        ("Temperature", f'{weather["current"]["temperature_2m"]} °C'),
        ("Feels like", f'{weather["current"]["apparent_temperature"]} °C'),
        ("Humidity", f'{weather["current"]["relative_humidity_2m"]}%'),
        ("Sunrise / sunset", f'{weather["sunrise"]} / {weather["sunset"]}'),
    ]:
        lines.append(f"{key}: {value}")
    for heading, stories in [
        ("International — Top 1", international),
        ("India — Top 2", india),
    ]:
        lines.extend(["", heading])
        for story in stories:
            lines.append(f'- {story["title"]}')
            for explanation_line in story.get("explanation", []):
                lines.append(f"  • {explanation_line}")
            if story["link"]:
                lines.append(f'  {story["link"]}')
            if story["source"]:
                lines.append(f'  {story["source"]} · {story["published"]}')
    return subject, "\n".join(lines), html_body


def send_email(content):
    subject, plain_text, html_body = content
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = GMAIL_ADDRESS
    message["To"] = RECEIVER_EMAIL
    message.set_content(plain_text)
    message.add_alternative(html_body, subtype="html")

    log.info("Sending daily digest to %s", RECEIVER_EMAIL)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
        smtp.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        smtp.send_message(message)
    log.info("Email sent successfully")


def main():
    configure_location()
    now = datetime.now(TIMEZONE)
    log.info("Starting daily digest at %s", now.isoformat())
    content = build_email(now)
    send_email(content)


if __name__ == "__main__":
    main()

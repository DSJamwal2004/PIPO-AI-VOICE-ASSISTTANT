"""Real-time information and browser tools.

Providers are free and keyless: DuckDuckGo (via ``ddgs``) for web/news/video search, Open-Meteo for
weather and geocoding. Failures are reported honestly. Nothing is invented.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
import webbrowser

import httpx
from pydantic import BaseModel, Field

from .base import Tool, ToolContext, ToolResult

log = logging.getLogger(__name__)

HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


def _ddgs():
    from ddgs import DDGS  # imported lazily: optional at import time, slow-ish to import

    return DDGS(timeout=10)


def _open_url(url: str) -> bool:
    return webbrowser.open(url, new=2)


# --------------------------------------------------------------------- search
class SearchParams(BaseModel):
    query: str = Field(..., min_length=1, max_length=300, description="Search query.")
    max_results: int = Field(5, ge=1, le=10)


class WebSearch(Tool):
    name = "web_search"
    description = ("Search the web for current or factual information. Returns titles, snippets and URLs. "
                   "Use for anything that may have changed after your training data or that you are unsure of.")
    Params = SearchParams

    def run(self, params: SearchParams, ctx: ToolContext) -> ToolResult:
        try:
            results = list(_ddgs().text(params.query, max_results=params.max_results + 3) or [])
        except Exception as exc:
            if "no results" not in str(exc).lower():
                log.warning("web_search failed: %s", exc)
                return ToolResult(False, "I couldn't reach the search service right now.", {"error": str(exc)[:200]})
            results = []
        # Drop entries without a real http(s) URL (some backends return relative redirect links).
        results = [r for r in results if str(r.get("href", "")).startswith(("http://", "https://"))][: params.max_results]
        if not results:
            return ToolResult(True, f"I found no web results for \"{params.query}\".", {"results": []})  # empty is not a failure
        items = [{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")} for r in results]
        top = items[0]
        say = f"Top result: {top['title']}. {top['snippet']}"
        return ToolResult(True, say, {"results": items}, [{"title": i["title"], "url": i["url"]} for i in items])


class NewsParams(BaseModel):
    topic: str = Field("top headlines", max_length=200, description="News topic, or 'top headlines'.")
    max_results: int = Field(5, ge=1, le=10)


class GetNews(Tool):
    name = "get_news"
    description = "Get recent news articles about a topic (or general top headlines), with sources and dates."
    Params = NewsParams

    def run(self, params: NewsParams, ctx: ToolContext) -> ToolResult:
        topic = params.topic.strip() or "top headlines"
        try:
            results = list(_ddgs().news(topic, max_results=params.max_results, timelimit="d") or [])
            if not results:
                results = list(_ddgs().news(topic, max_results=params.max_results, timelimit="w") or [])
        except Exception as exc:
            if "no results" not in str(exc).lower():
                log.warning("get_news failed: %s", exc)
                return ToolResult(False, "I couldn't reach the news service right now.", {"error": str(exc)[:200]})
            results = []
        if not results:
            return ToolResult(True, f"I couldn't find recent news about {topic}.", {"articles": []})
        items = [{"title": r.get("title", ""), "source": r.get("source", ""), "date": r.get("date", ""),
                  "url": r.get("url", ""), "snippet": r.get("body", "")} for r in results]
        heads = "; ".join(f"{i['title']} ({i['source']})" if i["source"] else i["title"] for i in items[:3])
        return ToolResult(True, f"Here are the latest headlines: {heads}.", {"articles": items},
                          [{"title": i["title"], "url": i["url"]} for i in items])


# -------------------------------------------------------------------- weather
WMO = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
    82: "violent showers", 85: "snow showers", 86: "heavy snow showers", 95: "thunderstorm",
    96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}


class WeatherParams(BaseModel):
    location: str = Field("", max_length=100, description="City name. Empty = the user's default city.")


class GetWeather(Tool):
    name = "get_weather"
    description = "Get current weather and today's forecast for a city (live data from Open-Meteo)."
    Params = WeatherParams

    def run(self, params: WeatherParams, ctx: ToolContext) -> ToolResult:
        place = params.location.strip() or ctx.settings.default_city.strip()
        if not place:
            return ToolResult(False, "Which city? You can also set a default city in settings.")
        try:
            with httpx.Client(timeout=HTTP_TIMEOUT) as client:
                geo = client.get("https://geocoding-api.open-meteo.com/v1/search",
                                 params={"name": place, "count": 1, "language": "en", "format": "json"}).json()
                if not geo.get("results"):
                    return ToolResult(False, f"I couldn't find a place called {place}.")
                g = geo["results"][0]
                fc = client.get("https://api.open-meteo.com/v1/forecast", params={
                    "latitude": g["latitude"], "longitude": g["longitude"], "timezone": "auto",
                    "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                    "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                    "forecast_days": 1,
                })
                fc.raise_for_status()
                data = fc.json()
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("weather failed: %s", exc)
            return ToolResult(False, "I couldn't reach the weather service right now.")
        cur, daily = data["current"], data["daily"]
        name = ", ".join(x for x in (g.get("name"), g.get("admin1"), g.get("country")) if x)
        cond = WMO.get(cur.get("weather_code"), "unknown conditions")
        rain = daily.get("precipitation_probability_max", [None])[0]
        say = (f"In {g.get('name')}, it's {round(cur['temperature_2m'])}°C with {cond}, feels like "
               f"{round(cur['apparent_temperature'])}°C. Today: high {round(daily['temperature_2m_max'][0])}°C, "
               f"low {round(daily['temperature_2m_min'][0])}°C")
        say += f", {rain}% chance of rain." if rain is not None else "."
        return ToolResult(True, say, {"place": name, "current": cur, "today": daily, "observed": cur.get("time")},
                          [{"title": "Open-Meteo", "url": "https://open-meteo.com/"}])


# -------------------------------------------------------------------- browser
_URL_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(/\S*)?$", re.I)


def normalise_url(url: str) -> str | None:
    """Return an http(s) URL or None if the input is not a safe web address."""
    url = url.strip().strip("<>\"'")
    if not url:
        return None
    parsed = urllib.parse.urlparse(url if "://" in url else "https://" + url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if not _URL_RE.match(parsed.netloc.split(":")[0] + (parsed.path or "")) and parsed.netloc != "localhost":
        return None
    return parsed.geturl()


class OpenWebsiteParams(BaseModel):
    url: str = Field(..., max_length=2000, description="Website address, e.g. 'github.com' or a full https URL.")


class OpenWebsite(Tool):
    name = "open_website"
    description = "Open a website in the user's default browser (http/https only)."
    Params = OpenWebsiteParams

    def check(self, params: OpenWebsiteParams, ctx: ToolContext) -> str | None:
        return None if normalise_url(params.url) else f"\"{params.url}\" doesn't look like a valid web address."

    def run(self, params: OpenWebsiteParams, ctx: ToolContext) -> ToolResult:
        url = normalise_url(params.url)
        assert url
        _open_url(url)
        host = urllib.parse.urlparse(url).netloc
        return ToolResult(True, f"Opening {host.removeprefix('www.')}.", {"url": url})


class BrowserSearchParams(BaseModel):
    query: str = Field(..., min_length=1, max_length=300)
    site: str = Field("google", pattern="^(google|youtube|wikipedia|maps)$")


SEARCH_URLS = {
    "google": "https://www.google.com/search?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "maps": "https://www.google.com/maps/search/{}",
}


class BrowserSearch(Tool):
    name = "open_search_in_browser"
    description = "Open a search results page in the browser (Google, YouTube, Wikipedia or Maps)."
    Params = BrowserSearchParams

    def run(self, params: BrowserSearchParams, ctx: ToolContext) -> ToolResult:
        url = SEARCH_URLS[params.site].format(urllib.parse.quote_plus(params.query))
        _open_url(url)
        return ToolResult(True, f"Searching {params.site.capitalize()} for {params.query}.", {"url": url})


class PlayParams(BaseModel):
    query: str = Field(..., min_length=1, max_length=200, description="Song or video to play.")


class PlayYouTube(Tool):
    name = "play_on_youtube"
    description = "Find a video or song on YouTube and open it in the browser."
    Params = PlayParams

    def run(self, params: PlayParams, ctx: ToolContext) -> ToolResult:
        url = None
        title = params.query
        try:
            for v in _ddgs().videos(params.query + " youtube", max_results=5) or []:
                content = v.get("content", "")
                if "youtube.com/watch" in content or "youtu.be/" in content:
                    url, title = content, v.get("title", title)
                    break
        except Exception as exc:
            log.info("video lookup failed, falling back to search page: %s", exc)
        if not url:
            url = SEARCH_URLS["youtube"].format(urllib.parse.quote_plus(params.query))
            _open_url(url)
            return ToolResult(True, f"I opened YouTube results for {params.query}.", {"url": url})
        _open_url(url)
        return ToolResult(True, f"Playing {title} on YouTube.", {"url": url}, [{"title": title, "url": url}])

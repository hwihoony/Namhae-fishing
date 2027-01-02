import json
import os
import re
import sqlite3
import time
from datetime import datetime
from html import unescape
from urllib.parse import quote

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.environ.get("DATA_DIR") or BASE_DIR
DB_PATH = os.path.join(DATA_DIR, "fishing_cache.db")

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")

from spots_data import SPOTS
from live_reports import LIVE_REPORTS
SPOT_BY_ID = {s["id"]: s for s in SPOTS}

WEATHER_TTL = 20 * 60   # 20 minutes
TIDE_TTL = 3 * 60 * 60  # 3 hours

WMO_CODE_MAP = {
    0: "Clear",
    1: "Mostly Clear",
    2: "Partly Cloudy",
    3: "Cloudy",
    45: "Foggy",
    48: "Foggy",
    51: "Drizzle",
    53: "Drizzle",
    55: "Drizzle",
    56: "Freezing Drizzle",
    57: "Freezing Drizzle",
    61: "Rain",
    63: "Rain",
    65: "Heavy Rain",
    66: "Freezing Rain",
    67: "Freezing Rain",
    71: "Flurries",
    73: "Snow",
    75: "Heavy Snow",
    77: "Flurries",
    80: "Showers",
    81: "Showers",
    82: "Heavy Rain",
    85: "Flurries",
    86: "Heavy Snow",
    95: "Thunderstorm",
    96: "Thunderstorm",
    99: "Thunderstorm",
}

WEEKDAY_KO = ["월", "화", "수", "목", "금", "토", "일"]


def deg_to_dir(deg):
    if deg is None:
        return None
    dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return dirs[int((deg + 11.25) / 22.5) % 16]


def grade_pm10(v):
    if v is None:
        return None
    if v <= 30:
        return "좋음"
    if v <= 80:
        return "보통"
    if v <= 150:
        return "나쁨"
    return "매우나쁨"


def grade_pm25(v):
    if v is None:
        return None
    if v <= 15:
        return "좋음"
    if v <= 35:
        return "보통"
    if v <= 75:
        return "나쁨"
    return "매우나쁨"


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cache ("
        "  key TEXT PRIMARY KEY,"
        "  payload TEXT NOT NULL,"
        "  fetched_at REAL NOT NULL"
        ")"
    )
    return conn


def cache_get(key, ttl):
    try:
        conn = get_db()
        row = conn.execute("SELECT payload, fetched_at FROM cache WHERE key = ?", (key,)).fetchone()
        conn.close()
        if row and (time.time() - row[1]) < ttl:
            return json.loads(row[0]), row[1]
    except Exception:
        pass
    return None, None


def cache_set(key, payload):
    try:
        conn = get_db()
        now = time.time()
        conn.execute(
            "INSERT OR REPLACE INTO cache (key, payload, fetched_at) VALUES (?, ?, ?)",
            (key, json.dumps(payload, ensure_ascii=False), now),
        )
        conn.commit()
        conn.close()
        return now
    except Exception:
        return time.time()


def calc_sun_times(lat, lon, date_str):
    """Accurate pure-Python sunrise/sunset (KST HH:MM) for Korea."""
    import math
    from datetime import timedelta, timezone
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    n = dt.timetuple().tm_yday
    rad = math.pi / 180.0
    deg = 180.0 / math.pi
    def compute(is_sunrise):
        lng_hour = lon / 15.0
        t = n + ((6.0 if is_sunrise else 18.0) - lng_hour) / 24.0
        M = (0.9856 * t) - 3.289
        L = (M + (1.916 * math.sin(M * rad)) + (0.020 * math.sin(2 * M * rad)) + 282.634) % 360.0
        RA = (math.atan(0.91764 * math.tan(L * rad)) * deg) % 360.0
        RA += (math.floor(L / 90.0) * 90.0) - (math.floor(RA / 90.0) * 90.0)
        RA /= 15.0
        sin_dec = 0.39782 * math.sin(L * rad)
        cos_dec = math.cos(math.asin(sin_dec))
        cos_H = (math.cos(90.833 * rad) - (sin_dec * math.sin(lat * rad))) / (cos_dec * math.cos(lat * rad))
        if cos_H > 1 or cos_H < -1:
            return None
        H = ((360.0 - math.acos(cos_H) * deg) if is_sunrise else (math.acos(cos_H) * deg)) / 15.0
        T = H + RA - (0.06571 * t) - 6.622
        UT = (T - lng_hour) % 24.0
        kst = (UT + 9.0) % 24.0
        hh = int(kst)
        mm = int(round((kst - hh) * 60))
        if mm == 60:
            hh = (hh + 1) % 24
            mm = 0
        return f"{hh:02d}:{mm:02d}"
    return compute(True), compute(False)


def fetch_weather_metno(lat, lon):
    from datetime import timedelta, timezone
    kst = timezone(timedelta(hours=9))
    resp = requests.get(
        "https://api.met.no/weatherapi/locationforecast/2.0/compact",
        params={"lat": round(lat, 4), "lon": round(lon, 4)},
        headers={"User-Agent": "NamhaeFishingApp/1.0 github.com/hwihoony/Namhae-fishing"},
        timeout=8,
    )
    resp.raise_for_status()
    ts_list = (resp.json().get("properties") or {}).get("timeseries") or []
    if not ts_list:
        raise ValueError("Empty met.no timeseries")

    def sym_to_cond(sym):
        s = (sym or "").lower()
        if "thunder" in s: return "Thunderstorm"
        if "snow" in s or "sleet" in s: return "Flurries"
        if "heavyrain" in s: return "Heavy Rain"
        if "rain" in s or "drizzle" in s: return "Rain"
        if "fog" in s: return "Foggy"
        if "partlycloudy" in s: return "Partly Cloudy"
        if "cloudy" in s: return "Cloudy"
        if "fair" in s: return "Mostly Clear"
        return "Clear"

    hourly_7d = []
    daily_buckets = {}
    for item in ts_list:
        dt_utc = datetime.fromisoformat(item["time"].replace("Z", "+00:00"))
        dt_kst = dt_utc.astimezone(kst)
        ft = dt_kst.strftime("%Y-%m-%dT%H:%M")
        dkey = dt_kst.strftime("%Y-%m-%d")
        inst = (item.get("data") or {}).get("instant", {}).get("details") or {}
        n1 = ((item.get("data") or {}).get("next_1_hours") or {})
        n6 = ((item.get("data") or {}).get("next_6_hours") or {})
        sym = ((n1.get("summary") or {}).get("symbol_code") or (n6.get("summary") or {}).get("symbol_code") or "")
        precip = (n1.get("details") or {}).get("precipitation_amount")
        pop = 0
        if precip is not None:
            pop = min(90, int(precip * 40)) if precip > 0 else 0
        w_ms = round(float(inst["wind_speed"]), 1) if inst.get("wind_speed") is not None else None
        temp_c = round(float(inst["air_temperature"]), 1) if inst.get("air_temperature") is not None else None
        cond = sym_to_cond(sym)
        entry = {
            "time": ft[-5:],
            "full_time": ft,
            "condition": cond,
            "temp_c": temp_c,
            "pop": pop,
            "wind_ms": w_ms,
            "wind_kmh": round(w_ms * 3.6, 1) if w_ms is not None else None,
        }
        hourly_7d.append(entry)
        daily_buckets.setdefault(dkey, []).append(entry)

    first_inst = (ts_list[0].get("data") or {}).get("instant", {}).get("details") or {}
    cur_w_ms = round(float(first_inst["wind_speed"]), 1) if first_inst.get("wind_speed") is not None else None
    days = []
    for ds in sorted(daily_buckets.keys())[:7]:
        b = daily_buckets[ds]
        temps = [x["temp_c"] for x in b if x["temp_c"] is not None]
        winds = [x["wind_ms"] for x in b if x["wind_ms"] is not None]
        pops = [x["pop"] for x in b]
        try:
            wd = WEEKDAY_KO[datetime.strptime(ds, "%Y-%m-%d").weekday()]
        except Exception:
            wd = ""
        sr, ss = calc_sun_times(lat, lon, ds)
        days.append({
            "date": ds,
            "weekday": wd,
            "condition": b[len(b)//2]["condition"],
            "high_c": max(temps) if temps else None,
            "low_c": min(temps) if temps else None,
            "pop": max(pops) if pops else 0,
            "sunrise": sr,
            "sunset": ss,
            "wind_ms": max(winds) if winds else None,
        })

    return {
        "place": None,
        "time_zone": "Asia/Seoul",
        "now": {
            "time": hourly_7d[0]["full_time"],
            "condition": hourly_7d[0]["condition"],
            "temp_c": round(float(first_inst["air_temperature"]), 1) if first_inst.get("air_temperature") is not None else None,
            "feels_c": round(float(first_inst["air_temperature"]), 1) if first_inst.get("air_temperature") is not None else None,
            "humidity": round(float(first_inst["relative_humidity"])) if first_inst.get("relative_humidity") is not None else None,
            "wind_kmh": round(cur_w_ms * 3.6, 1) if cur_w_ms is not None else None,
            "wind_ms": cur_w_ms,
            "wind_dir": deg_to_dir(first_inst.get("wind_from_direction")),
            "uv": None,
        },
        "hours": hourly_7d[:24],
        "hourly_7d": hourly_7d,
        "days": days,
        "attribution": "MET Norway",
        "air_quality": fetch_air_quality_safe(lat, lon),
    }


def fetch_air_quality_safe(lat, lon):
    """Fetch PM10/PM2.5 from Open-Meteo Air Quality API with safe fallback."""
    empty = {
        "available": False,
        "station": None,
        "pm10": None,
        "pm10_grade": None,
        "pm25": None,
        "pm25_grade": None,
        "attribution": "",
    }
    try:
        aq_url = (
            f"https://air-quality-api.open-meteo.com/v1/air-quality"
            f"?latitude={lat:.4f}&longitude={lon:.4f}&current=pm10,pm2_5"
        )
        req = urllib.request.Request(aq_url, headers={"User-Agent": "NamhaeFishingApp/1.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            cur = json.loads(resp.read().decode("utf-8")).get("current") or {}
        pm10 = cur.get("pm10")
        pm25 = cur.get("pm2_5")
        if pm10 is None and pm25 is None:
            return empty
        pm10_r = round(float(pm10)) if pm10 is not None else None
        pm25_r = round(float(pm25)) if pm25 is not None else None
        return {
            "available": True,
            "station": "주변 대기",
            "pm10": pm10_r,
            "pm10_grade": grade_pm10(pm10_r),
            "pm25": pm25_r,
            "pm25_grade": grade_pm25(pm25_r),
            "attribution": "Open-Meteo Air Quality",
        }
    except Exception:
        return empty


def fetch_weather(lat, lon):
    key = f"wx7_ecmwf:{lat:.4f},{lon:.4f}"
    cached, ts = cache_get(key, WEATHER_TTL)
    if cached:
        return cached, ts, None

    try:
        w_resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": round(lat, 5),
                "longitude": round(lon, 5),
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m,wind_direction_10m",
                "hourly": "temperature_2m,precipitation_probability,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset,wind_speed_10m_max",
                "wind_speed_unit": "ms",
                "models": "ecmwf_ifs025",
                "timezone": "Asia/Seoul",
                "forecast_days": 7,
            },
            timeout=8,
        )
        w_resp.raise_for_status()
        w = w_resp.json()

        cur = w.get("current") or {}
        hr = w.get("hourly") or {}
        dy = w.get("daily") or {}

        times = hr.get("time") or []
        temps = hr.get("temperature_2m") or []
        pops = hr.get("precipitation_probability") or []
        codes = hr.get("weather_code") or []
        winds = hr.get("wind_speed_10m") or []

        hourly_7d = []
        for i, ft in enumerate(times):
            w_ms = round(float(winds[i]), 1) if i < len(winds) and winds[i] is not None else None
            hourly_7d.append({
                "time": ft[-5:],
                "full_time": ft,
                "condition": WMO_CODE_MAP.get(codes[i], "Clear") if i < len(codes) else "Clear",
                "temp_c": round(float(temps[i]), 1) if i < len(temps) and temps[i] is not None else None,
                "pop": int(pops[i]) if i < len(pops) and pops[i] is not None else 0,
                "wind_ms": w_ms,
                "wind_kmh": round(w_ms * 3.6, 1) if w_ms is not None else None,
            })

        now_str = (cur.get("time") or "")[:13]
        start_idx = 0
        for i, h in enumerate(hourly_7d):
            if h["full_time"][:13] >= now_str:
                start_idx = i
                break
        today_hours = hourly_7d[start_idx:start_idx + 24]

        d_dates = dy.get("time") or []
        d_codes = dy.get("weather_code") or []
        d_hi = dy.get("temperature_2m_max") or []
        d_lo = dy.get("temperature_2m_min") or []
        d_pop = dy.get("precipitation_probability_max") or []
        d_sr = dy.get("sunrise") or []
        d_ss = dy.get("sunset") or []
        d_wmax = dy.get("wind_speed_10m_max") or []

        days = []
        for i, ds in enumerate(d_dates[:7]):
            try:
                wd = WEEKDAY_KO[datetime.strptime(ds, "%Y-%m-%d").weekday()]
            except Exception:
                wd = ""
            days.append({
                "date": ds,
                "weekday": wd,
                "condition": WMO_CODE_MAP.get(d_codes[i], "Clear") if i < len(d_codes) else "Clear",
                "high_c": round(float(d_hi[i]), 1) if i < len(d_hi) and d_hi[i] is not None else None,
                "low_c": round(float(d_lo[i]), 1) if i < len(d_lo) and d_lo[i] is not None else None,
                "pop": int(d_pop[i]) if i < len(d_pop) and d_pop[i] is not None else 0,
                "sunrise": d_sr[i][-5:] if i < len(d_sr) and d_sr[i] else None,
                "sunset": d_ss[i][-5:] if i < len(d_ss) and d_ss[i] else None,
                "wind_ms": round(float(d_wmax[i]), 1) if i < len(d_wmax) and d_wmax[i] is not None else None,
            })

        pm10 = pm25 = None
        try:
            aq_resp = requests.get(
                "https://air-quality-api.open-meteo.com/v1/air-quality",
                params={
                    "latitude": round(lat, 5),
                    "longitude": round(lon, 5),
                    "current": "pm10,pm2_5",
                    "timezone": "Asia/Seoul",
                },
                timeout=4,
            )
            if aq_resp.status_code == 200:
                aq_cur = (aq_resp.json().get("current") or {})
                if aq_cur.get("pm10") is not None:
                    pm10 = round(float(aq_cur["pm10"]))
                if aq_cur.get("pm2_5") is not None:
                    pm25 = round(float(aq_cur["pm2_5"]))
        except Exception:
            pass

        cur_w_ms = round(float(cur["wind_speed_10m"]), 1) if cur.get("wind_speed_10m") is not None else None
        trimmed = {
            "place": None,
            "time_zone": "Asia/Seoul",
            "now": {
                "time": cur.get("time"),
                "condition": WMO_CODE_MAP.get(cur.get("weather_code"), "Clear"),
                "temp_c": round(float(cur["temperature_2m"]), 1) if cur.get("temperature_2m") is not None else None,
                "feels_c": round(float(cur["apparent_temperature"]), 1) if cur.get("apparent_temperature") is not None else None,
                "humidity": cur.get("relative_humidity_2m"),
                "wind_kmh": round(cur_w_ms * 3.6, 1) if cur_w_ms is not None else None,
                "wind_ms": cur_w_ms,
                "wind_dir": deg_to_dir(cur.get("wind_direction_10m")),
                "uv": None,
            },
            "hours": today_hours,
            "hourly_7d": hourly_7d,
            "days": days,
            "attribution": "Open-Meteo (ECMWF · Windy 동일 모델)",
            "air_quality": {
                "available": pm10 is not None or pm25 is not None,
                "station": "주변 관측",
                "pm10": pm10,
                "pm10_grade": grade_pm10(pm10),
                "pm25": pm25,
                "pm25_grade": grade_pm25(pm25),
                "attribution": "Open-Meteo Air Quality",
            },
        }
        ts = cache_set(key, trimmed)
        return trimmed, ts, None
    except Exception:
        # Automatic fallback to MET Norway (zero API key, no shared-IP rate limit)
        try:
            fallback = fetch_weather_metno(lat, lon)
            ts = cache_set(key, fallback)
            return fallback, ts, None
        except Exception as e2:
            return None, None, f"날씨 조회 지연: {type(e2).__name__}"


def parse_tide_events(cell_html):
    events = []
    for m in re.finditer(r"<b>(\d{2}:\d{2})</b>\s*<small>\((-?\d+)\)</small>(?:\s*<i>([^<]+)</i>)?", cell_html):
        events.append({
            "time": m.group(1),
            "cm": int(m.group(2)),
            "diff": unescape(m.group(3)).strip() if m.group(3) else "",
        })
    return events


def fetch_tide(station):
    key = f"tide:{station}"
    cached, ts = cache_get(key, TIDE_TTL)
    if cached:
        return cached, ts, None

    url = f"https://d5.co.kr/{quote('물때표')}/{quote(station)}/"
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; TideWeatherView/1.0)"},
            timeout=6,
        )
        if r.status_code != 200:
            return None, None, f"물때 정보 응답 오류 ({r.status_code})"

        html = r.text
        rows = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            if "ex high" not in tr and "ex low" not in tr:
                continue
            th_m = re.search(r"<th[^>]*>(.*?)</th>", tr, re.S)
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
            if not th_m or len(tds) < 5:
                continue
            date_label = re.sub(r"<[^>]+>", "", th_m.group(1)).strip()
            lunar = re.sub(r"<[^>]+>", "", tds[0]).strip()
            mul = re.sub(r"<[^>]+>", "", tds[1]).strip()
            flow = re.sub(r"<[^>]+>", "", tds[2]).strip()
            highs = parse_tide_events(tds[3])
            lows = parse_tide_events(tds[4])
            sun_m = re.findall(r"\d{2}:\d{2}", re.sub(r"<[^>]+>", " ", tds[5])) if len(tds) > 5 else []
            rows.append({
                "date": date_label,
                "lunar": lunar,
                "mul": mul,
                "flow": flow,
                "highs": highs,
                "lows": lows,
                "sunrise": sun_m[0] if len(sun_m) >= 1 else None,
                "sunset": sun_m[1] if len(sun_m) >= 2 else None,
            })
            if len(rows) >= 7:
                break

        if not rows:
            return None, None, "물때표를 파싱하지 못했어요."

        payload = {
            "station": station,
            "source_url": url,
            "source_label": "국립해양조사원 조석예보 기준 (d5.co.kr)",
            "days": rows,
        }
        ts = cache_set(key, payload)
        return payload, ts, None
    except Exception as e:
        return None, None, f"물때 조회 지연: {type(e).__name__}"


@app.get("/")
def index():
    with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    compact = [
        {
            "id": s["id"],
            "title": s["title"],
            "sea": s["sea"],
            "city": s["city"],
            "lat": round(s["lat"], 5),
            "lon": round(s["lon"], 5),
            "type": s["type"],
            "depth": s.get("depth", ""),
            "species": s.get("species", []),
        }
        for s in SPOTS
    ]
    payload_json = json.dumps(
        {"spots": compact, "default_spot_id": "geoje-jisepo", "live_reports": LIVE_REPORTS},
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("</", "<\\/")
    inject = f"<script>window.initialData={payload_json};</script>\n</head>"
    html = html.replace("</head>", inject, 1)
    return Response(html, mimetype="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/api/load")
def load():
    compact = [
        {
            "id": s["id"],
            "title": s["title"],
            "sea": s["sea"],
            "city": s["city"],
            "lat": round(s["lat"], 5),
            "lon": round(s["lon"], 5),
            "type": s["type"],
            "depth": s.get("depth", ""),
            "species": s.get("species", []),
        }
        for s in SPOTS
    ]
    return app.response_class(
        response=json.dumps(
            {"spots": compact, "default_spot_id": "geoje-jisepo", "live_reports": LIVE_REPORTS},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
        status=200,
        mimetype="application/json",
    )


@app.get("/api/conditions")
def conditions():
    spot_id = request.args.get("id", "geoje-jisepo")
    force = request.args.get("force") == "1"
    spot = SPOT_BY_ID.get(spot_id)
    if not spot:
        return jsonify(ok=False, error="포인트를 찾을 수 없어요."), 404

    if force:
        try:
            conn = get_db()
            conn.execute("DELETE FROM cache WHERE key IN (?, ?)", (
                f"wx7_om:{spot['lat']:.4f},{spot['lon']:.4f}",
                f"tide:{spot['tide_station']}",
            ))
            conn.commit()
            conn.close()
        except Exception:
            pass

    wx, wx_ts, wx_err = fetch_weather(spot["lat"], spot["lon"])
    tide, tide_ts, tide_err = fetch_tide(spot["tide_station"])

    def fmt_ts(ts):
        if not ts:
            return None
        return datetime.fromtimestamp(ts).strftime("%H:%M")

    return jsonify(
        ok=True,
        spot_id=spot_id,
        spot=spot,
        weather=wx,
        weather_updated=fmt_ts(wx_ts),
        weather_error=wx_err,
        tide=tide,
        tide_updated=fmt_ts(tide_ts),
        tide_error=tide_err,
    )


@app.get("/api/tile/<int:z>/<int:x>/<int:y>.png")
def map_tile(z, x, y):
    if z < 7 or z > 18 or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        return Response(status=400)

    tile_key = f"tile:{z}:{x}:{y}"
    try:
        conn = get_db()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS tiles ("
            "  key TEXT PRIMARY KEY,"
            "  data BLOB NOT NULL,"
            "  fetched_at REAL NOT NULL"
            ")"
        )
        row = conn.execute("SELECT data, fetched_at FROM tiles WHERE key = ?", (tile_key,)).fetchone()
        conn.close()
        if row and (time.time() - row[1]) < 7 * 86400:
            return Response(row[0], mimetype="image/png", headers={"Cache-Control": "public, max-age=604800"})
    except Exception:
        pass

    url = f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "SouthSeaTideMap/1.0"},
            timeout=6,
        )
        if r.status_code != 200 or not r.content:
            return Response(status=502)
        try:
            conn = get_db()
            conn.execute(
                "INSERT OR REPLACE INTO tiles (key, data, fetched_at) VALUES (?, ?, ?)",
                (tile_key, r.content, time.time()),
            )
            conn.commit()
            conn.close()
        except Exception:
            pass
        return Response(r.content, mimetype="image/png", headers={"Cache-Control": "public, max-age=604800"})
    except Exception:
        return Response(status=502)


@app.route("/privacy")
def privacy_policy():
    return send_from_directory(app.static_folder, "privacy.html")


@app.route("/.well-known/assetlinks.json")
def assetlinks():
    payload = [
        {
            "relation": ["delegate_permission/common.handle_all_urls"],
            "target": {
                "namespace": "android_app",
                "package_name": "com.onrender.namhae_fishing.twa",
                "sha256_cert_fingerprints": [
                    "DF:DE:85:51:4B:4E:D7:6E:9F:D4:AA:5E:A1:E3:3E:1B:83:23:29:3A:29:02:54:E8:9E:9D:8F:26:07:06:A9:A8"
                ],
            },
        }
    ]
    return Response(json.dumps(payload, indent=2), mimetype="application/json")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)

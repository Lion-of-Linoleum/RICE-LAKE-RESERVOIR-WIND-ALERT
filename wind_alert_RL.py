"""Push a phone alert when the average wind at one point is above a threshold."""
import json
import os
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

LAT, LON = 46.90500, -92.16658   # 46°54'18.0"N 92°09'59.7"W
THRESHOLD_KN = 9.0
START_HOUR = 6                   # first message of the day, local time
HOURS_BEFORE_SUNSET = 2          # no alerts this close to sunset or later
CHANGE_GAP_MINUTES = 30         # minimum time between change alerts
# Opens when you tap the alert. Replace with the share link for your own spot.
SPOT_URL = "https://windy.app/poi/46.905/-92.16658000000001"
TOPIC = os.environ["NTFY_TOPIC"]

URL = (
    "https://api.open-meteo.com/v1/forecast"
    f"?latitude={LAT}&longitude={LON}"
    "&minutely_15=wind_speed_10m,wind_gusts_10m,wind_direction_10m"
    "&past_minutely_15=4&forecast_minutely_15=0&wind_speed_unit=kn"
    "&hourly=wind_speed_10m,wind_gusts_10m&daily=sunrise,sunset&forecast_days=2"
    "&timezone=America%2FChicago&timeformat=unixtime"
)


def get(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode()


def local(t, fmt):
    return datetime.fromtimestamp(t, ZoneInfo("America/Chicago")).strftime(fmt)


def alerted(title, hours):
    """True if a message with this title went out in the last few hours."""
    lines = get(f"https://ntfy.sh/{TOPIC}/json?poll=1&since={hours}h").splitlines()
    return any(json.loads(line).get("title") == title for line in lines if line)


def asked_for_wind():
    """True if someone typed "wind" in the topic and has not had a reply."""
    lines = get(f"https://ntfy.sh/{TOPIC}/json?poll=1&since=12h").splitlines()
    asked = replied = 0
    for message in (json.loads(line) for line in lines if line):
        if message.get("title") == "Wind now":
            replied = max(replied, message["time"])
        elif not message.get("title"):
            if message.get("message", "").strip().lower() == "wind":
                asked = max(asked, message["time"])
    return asked > replied


def sent_this_hour(title):
    """True if this title already went out since the top of the hour."""
    top = int(time.time() // 3600 * 3600)
    lines = get(f"https://ntfy.sh/{TOPIC}/json?poll=1&since={top}").splitlines()
    return any(json.loads(line).get("title", "").endswith(title) for line in lines if line)


def forecast_title():
    """Name the forecast for the time of day."""
    hour = int(local(time.time(), "%H"))
    if hour < 11:
        return "Morning forecast"
    if hour < 14:
        return "Midday forecast"
    if hour < 17:
        return "Afternoon forecast"
    return "Evening forecast"


def send(title, message):
    request = urllib.request.Request(
        f"https://ntfy.sh/{TOPIC}",
        data=message.encode(),
        headers={"Title": title, "Click": SPOT_URL},
    )
    urllib.request.urlopen(request, timeout=30)
    print(f"Sent: {title}")


def cardinal(degrees):
    """Compass point the wind is coming from."""
    points = "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split()
    return points[int(degrees / 22.5 + 0.5) % 16]


def rating(average, gust):
    """Go/no-go from the gust ratio (gust divided by average)."""
    if average <= THRESHOLD_KN:
        return "⚪ LIGHT"
    ratio = gust / average
    if ratio <= 1.3:
        return "🟢 GO"
    if ratio <= 1.5:
        return "🟡 CAUTION"
    if ratio <= 2.0:
        return "🟠 HIGH RISK"
    return "🔴 NO-GO"


def outlook(forecast):
    """Average wind for each hour in the alert window, today and tomorrow."""
    times = forecast["hourly"]["time"]
    speeds = forecast["hourly"]["wind_speed_10m"]
    gusts = forecast["hourly"]["wind_gusts_10m"]
    daily = forecast["daily"]
    lines = []
    for sunrise, sunset in zip(daily["sunrise"], daily["sunset"]):
        end = sunset - HOURS_BEFORE_SUNSET * 3600
        hours = []
        for t, first, last, gust in zip(times, speeds, speeds[1:], gusts[1:]):
            if t + 3600 > max(sunrise, time.time()) and t < end and None not in (first, last, gust):
                # An hour's average is the mean of its start and end values.
                average = (first + last) / 2
                hours.append(f"{rating(average, gust)} {local(t, '%I %p').lstrip('0')}: "
                             f"{average:.0f} G{gust:.0f} kn")
        if hours:
            lines += [local(sunrise, "%A"), *hours]
    return "\n".join(lines)


def last_report():
    """(time, rating, direction) from the newest message with a "Now" line."""
    lines = get(f"https://ntfy.sh/{TOPIC}/json?poll=1&since=12h").splitlines()
    for message in reversed([json.loads(line) for line in lines if line]):
        first = message.get("message", "").split("\n")[0]
        if message.get("title") and first.startswith("Now "):
            return message["time"], first[4:].split(":")[0], first.split()[-1]
    return None


def meaningful_change(last, level, heading):
    """A new rating, or a wind shift of 45 degrees or more."""
    if not last or time.time() - last[0] < CHANGE_GAP_MINUTES * 60:
        return False
    points = "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split()
    turn = abs(points.index(heading) - points.index(last[2]))
    return level != last[1] or min(turn, 16 - turn) >= 2


def main():
    forecast = json.loads(get(URL))
    data = forecast["minutely_15"]
    speeds = [s for s in data["wind_speed_10m"][-4:] if s is not None]
    if len(speeds) < 4:
        raise SystemExit("Not enough wind data")

    average = sum(speeds) / len(speeds)
    print(f"1-hour average: {average:.1f} kn")

    test = os.environ.get("TEST") == "true"
    asked = asked_for_wind()
    sunrise = forecast["daily"]["sunrise"][0]
    cutoff = forecast["daily"]["sunset"][0] - HOURS_BEFORE_SUNSET * 3600
    day = datetime.fromtimestamp(sunrise, ZoneInfo("America/Chicago"))
    start = day.replace(hour=START_HOUR, minute=0, second=0).timestamp()
    in_window = start <= time.time() <= cutoff

    gust = max(g for g in data["wind_gusts_10m"][-4:] if g is not None)
    level = rating(average, gust)
    heading = cardinal(data["wind_direction_10m"][-1])
    now_line = f"Now {level}: {average:.0f} G{gust:.0f} kn from {heading}"
    changed = in_window and meaningful_change(last_report(), level, heading)

    if asked:
        send("Wind now", now_line)
    if test or (in_window and not sent_this_hour("forecast")):
        title = "Forecast (requested)" if test else forecast_title()
        if changed and not test:
            title = f"Wind change: {title.lower()}"
        send(title, f"{now_line}\n\n{outlook(forecast)}")
    elif changed:
        send("Wind change", now_line)


if __name__ == "__main__":
    every = float(os.environ.get("LOOP_MINUTES", 0))
    if not every:
        main()
    while every:
        try:
            main()
        except (Exception, SystemExit) as error:  # keep going after a hiccup
            print(f"Check failed: {error}")
        time.sleep(every * 60)

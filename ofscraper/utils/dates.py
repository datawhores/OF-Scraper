r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import arrow

dateNow = None
dateDict = None


def setDateNow():
    global dateNow
    dateNow = arrow.now()


def convert_local_time(date: str):
    return arrow.get(date, tzinfo="UTC").to("local").float_timestamp


def get_current_time():
    return arrow.get(tzinfo="UTC").to("local").float_timestamp


def getLogDate():
    global dateDict
    return dateDict


def setLogDate(dateDict_=None):
    global dateDict
    if dateDict_:
        dateDict = dateDict_
    elif not getLogDate():
        setDateNow()
        dateDict = {
            "day": dateNow.format("YYYY-MM-DD"),
            "now": dateNow.format("YYYY-MM-DD_HH.mm.ss"),
        }


def resetLogDate():
    global dateDict
    dateDict = None
    setLogDate()


def parse_duration(value) -> float:
    """Seconds in a duration; empty or "N/A" is 0, anything unreadable a ValueError.

    Reads a number of seconds, the database's DD:HH:MM:SS, HH:MM:SS, MM:SS,
    and str(timedelta) as Media.numeric_duration gives it: "1 day, 1:00:00"
    from 25 hours, "0:01:30.500000" for a fraction of a second.
    """
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if text in ("", "N/A", "N\\A"):
        return 0.0
    days = 0
    if "day" in text:
        day_part, _, text = text.partition(",")
        days = int(day_part.split()[0])
    parts = [float(part) for part in text.strip().split(":")]
    if len(parts) > 4:
        raise ValueError(f"not a duration: {value!r}")
    # pad to days, hours, minutes, seconds
    parts = [0.0] * (4 - len(parts)) + parts
    return (days + parts[0]) * 86400 + parts[1] * 3600 + parts[2] * 60 + parts[3]


def duration_seconds(value) -> float:
    """parse_duration, with 0 for a duration that can't be read."""
    try:
        return parse_duration(value)
    except (TypeError, ValueError, IndexError):
        return 0.0


def format_seconds(total_seconds):
    """
    Formats a given time in seconds to "dd:hh:mm:ss" format.

    Args:
        total_seconds: The total number of seconds to be formatted.

    Returns:
        A string representing the formatted time in "dd:hh:mm:ss" format.
    """
    # Calculate days
    days = total_seconds // 86400
    # Remaining seconds after days
    remaining_seconds = total_seconds % 86400
    # Calculate hours
    hours = remaining_seconds // 3600
    # Remaining seconds after hours
    remaining_seconds = remaining_seconds % 3600
    # Calculate minutes
    minutes = remaining_seconds // 60
    # Remaining seconds
    seconds = remaining_seconds % 60
    # Format the output string
    return f"{days:02d}:{hours:02d}:{minutes:02d}:{seconds:02d}"

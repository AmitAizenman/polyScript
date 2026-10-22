"""City slugs, units and timezones for Polymarket weather markets."""

# ── CITIES (all 41) ──
CITIES = [
    "london", "seoul", "paris", "chicago", "toronto",
    "miami", "sao-paulo", "buenos-aires", "dallas", "seattle", "atlanta",
    "singapore", "tokyo", "shanghai",
    "nyc", "istanbul", "wellington", "shenzhen", "hong-kong",
    "chongqing", "beijing", "ankara", "wuhan", "taipei",
    "amsterdam", "austin", "chengdu", "denver", "helsinki",
    "houston", "jakarta", "kuala-lumpur", "los-angeles", "madrid",
    "mexico-city", "moscow", "munich", "san-francisco", "tel-aviv", "warsaw", "milan",
]

# ── FAHRENHEIT CITIES ──
CITY_UNITS = {
    "chicago": "F", "miami": "F", "dallas": "F", "seattle": "F", "atlanta": "F",
    "nyc": "F", "austin": "F", "denver": "F", "houston": "F",
    "los-angeles": "F", "san-francisco": "F",
    # All others default to "C"
}

# ── CITY TIMEZONES ──
CITY_TIMEZONES = {
    "london":       "Europe/London",
    "seoul":        "Asia/Seoul",
    "paris":        "Europe/Paris",
    "chicago":      "America/Chicago",
    "toronto":      "America/Toronto",
    "miami":        "America/New_York",
    "sao-paulo":    "America/Sao_Paulo",
    "buenos-aires": "America/Argentina/Buenos_Aires",
    "dallas":       "America/Chicago",
    "seattle":      "America/Los_Angeles",
    "atlanta":      "America/New_York",
    "singapore":    "Asia/Singapore",
    "tokyo":        "Asia/Tokyo",
    "shanghai":     "Asia/Shanghai",
    "nyc":          "America/New_York",
    "istanbul":     "Europe/Istanbul",
    "wellington":   "Pacific/Auckland",
    "shenzhen":     "Asia/Shanghai",
    "hong-kong":    "Asia/Hong_Kong",
    "chongqing":    "Asia/Shanghai",
    "beijing":      "Asia/Shanghai",
    "ankara":       "Europe/Istanbul",
    "wuhan":        "Asia/Shanghai",
    "taipei":       "Asia/Taipei",
    "amsterdam":    "Europe/Amsterdam",
    "austin":       "America/Chicago",
    "chengdu":      "Asia/Shanghai",
    "denver":       "America/Denver",
    "helsinki":     "Europe/Helsinki",
    "houston":      "America/Chicago",
    "jakarta":      "Asia/Jakarta",
    "kuala-lumpur": "Asia/Kuala_Lumpur",
    "los-angeles":  "America/Los_Angeles",
    "madrid":       "Europe/Madrid",
    "mexico-city":  "America/Mexico_City",
    "moscow":       "Europe/Moscow",
    "munich":       "Europe/Berlin",
    "san-francisco":"America/Los_Angeles",
    "tel-aviv":     "Asia/Jerusalem",
    "warsaw":       "Europe/Warsaw",
    "milan":        "Europe/Rome",
}

from spotfm import utils

REDIRECT_URI = "http://127.0.0.1:9090"
SCOPE = (
    "user-library-read playlist-read-private playlist-read-collaborative playlist-modify-public playlist-modify-private"
    " user-read-recently-played"
)
TOKEN_CACHE_FILE = utils.WORK_DIR / "spotify-token-cache"
MARKET = "FR"

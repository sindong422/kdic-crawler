# robots_check.py
import requests
from urllib.robotparser import RobotFileParser
from urllib.parse import urlparse

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}

_parsers = {}

def is_blocked(url: str, user_agent: str = "*") -> bool:
    parsed = urlparse(url)
    host = f"{parsed.scheme}://{parsed.netloc}"
    if host not in _parsers:
        resp = requests.get(f"{host}/robots.txt", headers=HEADERS, timeout=10)
        rp = RobotFileParser()
        rp.parse(resp.text.splitlines())
        _parsers[host] = rp
    return not _parsers[host].can_fetch(user_agent, url)


if __name__ == "__main__":
    from inventory import PAGES
    for ua in ("*", "Googlebot", "kdic-rag-crawler"):
        print(f"=== User-agent: {ua}")
        for page in PAGES:
            blocked = is_blocked(page["url"], ua)
            print(f'  {page["id"]:15s} blocked={blocked}  {page["url"]}')
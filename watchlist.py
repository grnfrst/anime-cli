"""My list: remembers the last episode you watched of each anime (saved in watchlist.json)."""
import json
import os
from datetime import date

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json")


def load_list():
    """Return {title: {"query": ..., "episode": 4, "audio": "dub", "updated": "2026-11-10"}}."""
    try:
        with open(PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError:
        os.replace(PATH, PATH + ".bak")   # keep the damaged file instead of overwriting it
        print("watchlist.json was damaged. It was kept as watchlist.json.bak and a new list was started.")
        return {}


def save_list(items):
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2, ensure_ascii=False)


def save_progress(item, episode, audio):
    """Remember the last episode watched. `item` is a title from search_titles()."""
    items = load_list()
    items[item["title"]] = {"query": item["query"], "api": item["api"]["name"], "id": item["id"],
                            "episodes": item.get("episodes"), "episode": episode, "audio": audio,
                            "updated": date.today().isoformat()}
    save_list(items)


def remove_entry(title):
    items = load_list()
    if items.pop(title, None) is not None:
        save_list(items)

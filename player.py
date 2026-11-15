import glob
import os
import re
import shutil
import subprocess
import sys
import platform
import time

from config import (import_apis_from_file, save_streaming_api, set_streaming_api_value,
                    get_preference)
from watchlist import load_list, save_progress, remove_entry
from streaming import (load_streaming_apis, search, get_streams,
                       ensure_server, check_sources, short_error, PLAYABLE,
                       search_titles, get_episode, refresh_count, link_alive, Prefetch)

KUHI_REPO = "https://github.com/aryaniiil/kuhi-anime-api"
# Kuhi is downloaded into a "kuhi" folder next to this file
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
KUHI_DIR = os.path.join(PROJECT_DIR, "kuhi")
UPDATE_STAMP = os.path.join(PROJECT_DIR, ".last_update")   # remembers when you last updated
UPDATE_EVERY_DAYS = 7
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")



def install_hint(program):
    system = platform.system()
    if system == "Windows":
        ids = {"mpv": "shinchiro.mpv", "ffmpeg": "Gyan.FFmpeg"}
        return f"Install it with: winget install --id {ids[program]} -e"
    if system == "Darwin":
        return f"Install it with: brew install {program}"
    return (f"Install it with: sudo pacman -S {program} (Arch/CachyOS)\n"
            f"or: sudo apt install {program} (Ubuntu/Debian)")


def find_program(name):
    """Look on the PATH first, then in the folders Windows installers use."""
    found = shutil.which(name)
    if found:
        return found
    if platform.system() == "Windows":
        patterns = []
        local = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet")
        patterns.append(os.path.join(local, "Links", f"{name}.exe"))
        patterns.append(os.path.join(local, "Packages", "*", f"{name}.exe"))
        patterns.append(os.path.join(local, "Packages", "*", "*", f"{name}.exe"))
        patterns.append(os.path.join(local, "Packages", "*", "*", "*", f"{name}.exe"))
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if base:
                patterns.append(os.path.join(base, f"{name}*", f"{name}.exe"))
        for pattern in patterns:
            hits = glob.glob(pattern)
            if hits:
                return hits[0]
    return None


# Names a subtitle can use for a language: the 2-letter code, the 3-letter code, the full name
LANG_NAMES = {"en": {"en", "eng", "english"}, "ru": {"ru", "rus", "russian"},
              "ja": {"ja", "jpn", "japanese"}, "es": {"es", "spa", "spanish"},
              "fr": {"fr", "fra", "fre", "french"}, "de": {"de", "deu", "ger", "german"}}


def preferred_languages():
    """Subtitle languages from settings.xml (<subtitle_language>en,ru</subtitle_language>)."""
    raw = get_preference("subtitle_language", "en,ru")
    return [x.strip().lower() for x in raw.split(",") if x.strip()]


def lang_matches(sub, lang):
    names = LANG_NAMES.get(lang, {lang})
    code = (sub.get("lang") or "").lower().split("-")[0]
    label = (sub.get("label") or "").lower()
    # Full names are matched inside the label ("English (Full)"); short codes only exactly
    return code in names or any(n in label for n in names if len(n) > 3)


def pick_subtitles(subtitles, langs):
    """One subtitle per preferred language, in your order of preference."""
    chosen = []
    for lang in langs:
        for sub in sorted(subtitles, key=lambda s: not s.get("default")):
            if lang_matches(sub, lang) and sub not in chosen:
                chosen.append(sub)
                break
    return chosen


def play(stream):
    mpv = find_program("mpv")
    if not mpv:
        print("mpv is not installed.")
        print(install_hint("mpv"))
        return
    langs = preferred_languages()
    cmd = [mpv, stream["url"]]
    if stream.get("referer"):
        cmd.append(f"--referrer={stream['referer']}")
    for sub in pick_subtitles(stream.get("subtitles") or [], langs):
        cmd.append(f"--sub-file={sub['url']}")
    # Also prefer these languages when the video has subtitle tracks built in
    codes = []
    for lang in langs:
        codes += sorted(c for c in LANG_NAMES.get(lang, {lang}) if len(c) <= 3)
    cmd.append("--slang=" + ",".join(codes))
    subprocess.run(cmd)


def download(stream, title, episode):
    safe = re.sub(r'[\\/:*?"<>|%]', "", title)
    os.makedirs("downloads", exist_ok=True)
    out = f"downloads/{safe} - E{episode}"
    cmd = [sys.executable, "-m", "yt_dlp",
           "-N", "8",
           "--user-agent", BROWSER_UA,
           "-o", out + ".%(ext)s",
           stream["url"]]
    if stream["type"] in ("hls", "m3u8"):
        cmd += ["--remux-video", "mkv"]  # needs ffmpeg, which you already check for
    if stream.get("referer"):
        cmd += ["--referer", stream["referer"]]
    if subprocess.run(cmd).returncode == 0:
        print(f"Saved: {out}")
    else:
        print("The download failed. Stream links expire after a few minutes, "
              "so search again and download right away.")

# Asks a question. Pressing Enter gives back the [default].
def ask(prompt, default=""):
    shown = f" [{default}]" if default else ""
    return input(f"{prompt}{shown}: ").strip() or default


def describe(item):
    """One line about a title, like: Name  (TV, 2016, 10 episodes)"""
    bits = [str(item["format"]).replace("_", " ")] if item.get("format") else []
    if item.get("year"):
        bits.append(str(item["year"]))
    if item.get("episodes"):
        bits.append(f"{item['episodes']} episode{'s' if item['episodes'] != 1 else ''}")
    return item["title"] + (f"  ({', '.join(bits)})" if bits else "")


def pick_item(choices):
    """Show the titles that matched the search and let the user choose one."""
    if len(choices) == 1:
        return choices[0]
    print()
    for i, item in enumerate(choices, start=1):
        print(f"{i}. {describe(item)}")
    n = input("Pick a number (Enter for 1, q to cancel): ").strip().lower() or "1"
    if n == "q":
        return None
    if not (n.isdigit() and 1 <= int(n) <= len(choices)):
        print("Invalid choice.")
        return None
    return choices[int(n) - 1]


def pick_episode(item, default=1):
    """Show which episodes exist and let the user choose one. Returns the number, or None."""
    total = item.get("episodes")
    if item.get("format") == "MOVIE" or total == 1 or item["api"]["type"] == "python-library":
        return 1
    if total and total <= 60:
        print(f"\nEpisodes of {item['title']}:")
        numbers = [f"{n:>3}" for n in range(1, total + 1)]
        for i in range(0, len(numbers), 10):
            print(" ".join(numbers[i:i + 10]))
    elif total:
        print(f"\n{item['title']} has {total} episodes (1-{total}).")
    ep = ask("Episode", str(default))
    if not ep.isdigit() or int(ep) < 1 or (total and int(ep) > total):
        print("Choose an episode number" + (f" from 1 to {total}." if total else "."))
        return None
    return int(ep)


def pick_stream(streams, ask_user=True):
    """Return the stream to use. The default is the first one mpv can play directly."""
    default = next((i for i, s in enumerate(streams, start=1) if s["type"] in PLAYABLE), 1)
    if not ask_user:
        return streams[default - 1]
    print()
    for i, s in enumerate(streams, start=1):
        note = "" if s["type"] in PLAYABLE else "   (web page, may not play)"
        print(f"{i}. [{s['type']}] {s['url']}{note}")
    n = input(f"Pick a stream number (Enter for {default}): ").strip() or str(default)
    if not (n.isdigit() and 1 <= int(n) <= len(streams)):
        print("Invalid choice.")
        return None
    return streams[int(n) - 1]


def play_with_subtitles(stream, audio):
    langs = preferred_languages()
    subs = pick_subtitles(stream.get("subtitles") or [], langs)
    if subs:
        print("Subtitles: " + ", ".join(s["label"] or s["lang"] for s in subs))
    elif audio == "sub":
        print(f"No {' or '.join(langs)} subtitle files from this source. "
              "The video may have them built in: press j in mpv to switch.")
    play(stream)


def watch_flow(item=None, episode=1, audio=None):
    """Pick a title and an episode, play it, then offer the next one.
    Continue (my list) passes `item` so the questions are skipped."""
    apis = load_streaming_apis()
    if not apis:
        print("No streaming sources are enabled in settings.xml.")
        return
    interactive = item is None
    if interactive:
        query = input("Anime: ").strip()
        if not query:
            return
        print("Searching ...")
        choices = search_titles(apis, query)
        if not choices:
            print("No results. Use option 4 in the menu to check your sources.")
            return
        item = pick_item(choices)
        if item is None:
            return
        episode = pick_episode(item)
        if episode is None:
            return
    if audio is None:
        default_audio = get_preference("default_audio", "sub")[:1].lower()
        answer = ask("Audio: (s)ub or (d)ub", default_audio if default_audio in "sd" else "s").lower()
        audio = "dub" if answer.startswith("d") else "sub"
    prefetch_on = get_preference("prefetch", "true").lower() == "true"
    title = item["title"]
    prefetch = None

    while True:
        # Use the episode that was fetched while the last one played, if its link still works
        if prefetch and prefetch.episode == episode and prefetch.running():
            print("Getting the next episode ...")
        found = prefetch.result() if prefetch and prefetch.episode == episode else None
        prefetch = None
        if found:
            stream = pick_stream(found["streams"], False)
            if not link_alive(stream):
                print("The link fetched earlier has expired, getting a new one ...")
                found = None
        fetched_now = found is None
        if fetched_now:
            found = get_episode(item, episode, audio)
            if not found:
                print("No streams found. Use option 4 in the menu to check your sources.")
                return
        print(f"\n{title} (from {found['source']}), episode {episode}")
        if fetched_now:
            stream = pick_stream(found["streams"], interactive)
            if stream is None:
                return
        if interactive and input("(w)atch or (d)ownload? ").strip().lower() == "d":
            download(stream, title, episode)
            return
        interactive = False

        total = item.get("episodes")
        if prefetch_on and not (total and episode >= total):
            prefetch = Prefetch(item, episode + 1, audio)    # fetch the next one while mpv plays
        play_with_subtitles(stream, found.get("audio") or audio)

        saved = title in load_list()
        if saved:                                            # already on my list: keep progress up to date
            save_progress(item, episode, audio)
        has_next = not (total and episode >= total)
        while True:
            options = ((f"(n)ext episode ({episode + 1}), " if has_next else "") + "(r)eplay, "
                       + ("" if saved else "(s)ave to my list, ") + "(q)uit")
            choice = ask(options, "n" if has_next else "q").lower()[:1]
            if choice == "s" and not saved:
                save_progress(item, episode, audio)
                saved = True
                print(f"Saved: {title}, episode {episode}")
            elif choice == "n" and has_next:
                episode += 1
                break
            elif choice == "r":
                break
            elif choice == "q":
                return
            else:
                print("Invalid choice.")


def pick_saved_episode(item, last):
    """Ask which episode to watch for a saved anime: the next one, the saved one again, or a number.
    Returns the episode number, or None to go back to the list."""
    total = item.get("episodes")
    has_next = not (total and last >= total)
    while True:
        options = ((f"(n)ext episode ({last + 1}), " if has_next else "")
                   + f"(r)ewatch episode {last}, (b)ack, or type a number")
        answer = ask(options, "n" if has_next else "r").lower()
        if answer == "b":
            return None
        if answer == "r":
            return last
        if answer == "n" and has_next:
            return last + 1
        if answer == "n":
            print("That was the last episode.")
        elif answer.isdigit() and int(answer) >= 1 and not (total and int(answer) > total):
            return int(answer)
        else:
            print("Choose n, r, b or an episode number" + (f" from 1 to {total}." if total else "."))


def continue_flow():
    """Pick an anime from my list, then choose which episode to watch."""
    while True:
        items = load_list()
        if not items:
            print("Your list is empty. Watch something and press s at the end of an episode to save it.")
            return
        names = list(items)
        for i, name in enumerate(names, start=1):
            e = items[name]
            print(f"{i}. {name}  (last watched: episode {e['episode']}, {e['audio']})")
        choice = input("Pick a number, or d + number to remove it (Enter to go back): ").strip().lower()
        remove = choice.startswith("d")
        number = choice[1:] if remove else choice
        if not (number.isdigit() and 1 <= int(number) <= len(names)):
            return
        name = names[int(number) - 1]
        if remove:
            remove_entry(name)
            print(f"Removed {name}.")
            continue                                    # show the list again
        entry = items[name]
        api = next((a for a in load_streaming_apis() if a["name"] == entry.get("api")), None)
        if api is None:
            print(f"{entry.get('api')} is not enabled in settings.xml, so '{name}' cannot be continued.")
            continue
        item = refresh_count({"api": api, "id": entry["id"], "title": name,
                              "query": entry.get("query", name), "episodes": entry.get("episodes")})
        episode = pick_saved_episode(item, entry["episode"])
        if episode is None:                             # (b)ack: show the list again
            continue
        watch_flow(item, episode, entry["audio"])
        return


# Lets the user type in their own streaming API, tests it, then saves it to settings.xml
def add_streaming_api():
    print("Add your own streaming API. Press Enter to accept the [default].")
    api = {
        "name": ask("Name"),
        "url": ask("Base URL (e.g. http://127.0.0.1:8000)"),
        "type": "rest",
        "search_path": ask("Search path (e.g. /search)"),
        "query_param": ask("Search parameter name", "query"),
        "results_path": ask("Where the results list is (dot path)", "results"),
        "id_field": ask("ID field", "id"),
        "title_field": ask("Title field", "title"),
        "extract_path": ask("Stream path, {id} stands for the id (e.g. /watch/{id})"),
        "episode_param": ask("Episode parameter name", "e"),
        "audio_param": ask("Audio parameter name", "type"),
        "default_audio": "sub",
        "streams_field": ask("Where the streams list is", "streams"),
        "stream_url_field": ask("Stream URL field", "url"),
        "stream_type_field": ask("Stream type field", "type"),
        "referer_field": ask("Referer field", "referer"),
        "info_path": ask("Details path (optional, Enter to skip)"),
        "api_key_env": ask("Name of the environment variable that holds your API key (optional)"),
    }
    if api["api_key_env"]:
        api["api_key_header"] = ask("Header name for the key", "X-API-Key")
    api["enabled"] = "true"

    missing = [k for k in ("name", "url", "search_path", "extract_path") if not api[k]]
    if missing:
        print(f"Missing: {', '.join(missing)}. Nothing was saved.")
        return

    test = ask("Test search", "naruto")
    ok = False
    try:
        if not ensure_server(api):
            raise ConnectionError("could not connect (is the server running?)")
        results = search(api, test)
        if not results:
            raise ValueError(f"search for '{test}' returned no results")
        print(f"Search works: {results[0]}")
        streams = get_streams(api, results[0]["id"], 1)
        if not streams:
            raise ValueError("no streams came back for episode 1")
        print(f"Streams work: {streams[0]['url']}")
        ok = True
    except Exception as e:
        print(f"Test failed: {short_error(e)}")

    if not ok and ask("Save it anyway? (y/n)", "n").lower() != "y":
        print("Not saved.")
        return
    if save_streaming_api(api):
        print(f"Saved '{api['name']}' to settings.xml")


# Copies the <api> blocks from someone else's XML file into settings.xml
def import_flow():
    file_path = input("Path to the XML file: ").strip().strip('"')
    if not file_path:
        return
    count = import_apis_from_file(file_path)
    print(f"Imported {count} API(s). Only import files from people you trust.")
    print("Use option 4 to check that they work.")


# One-time setup: downloads Kuhi, installs its libraries, tells settings.xml where it is
def install_kuhi():
    if not shutil.which("git"):
        print("git is not installed. Install it first (winget install --id Git.Git -e), "
              "reopen the terminal and try again.")
        return
    if not os.path.isfile(os.path.join(KUHI_DIR, "api.py")):
        print("Downloading Kuhi ...")
        if subprocess.run(["git", "clone", "--depth", "1", KUHI_REPO, KUHI_DIR]).returncode != 0:
            print("The download failed. Check your internet connection and try again.")
            return
    print("Installing Kuhi's libraries ...")
    requirements = os.path.join(KUHI_DIR, "requirements.txt")
    if subprocess.run([sys.executable, "-m", "pip", "install", "-r", requirements]).returncode != 0:
        print("Installing the libraries failed. Read the message above.")
        return
    if set_streaming_api_value("Kuhi", "start_dir", KUHI_DIR):
        print("Done. Kuhi will now start by itself when you search.")
    else:
        print("Kuhi is installed, but there is no 'Kuhi' entry in <streaming_apis> in settings.xml.")
        print(f"Add this line inside it: <start_dir>{KUHI_DIR}</start_dir>")


# Updates the tools that change often. You choose when; nothing updates silently.
def update_flow():
    requirements = os.path.join(PROJECT_DIR, "requirements.txt")
    print("Updating Python libraries (requests, yt-dlp, HDrezka) ...")
    subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "-r", requirements])

    npm = shutil.which("npm")
    if npm and os.path.isdir(os.path.join(PROJECT_DIR, "node_modules")):
        print("Updating JustalK ...")
        subprocess.run([npm, "update", "@justalk/anime-api"], cwd=PROJECT_DIR)

    if os.path.isdir(os.path.join(KUHI_DIR, ".git")) and shutil.which("git"):
        print("Updating Kuhi ...")
        subprocess.run(["git", "pull", "--ff-only"], cwd=KUHI_DIR)
        subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "-r",
                        os.path.join(KUHI_DIR, "requirements.txt")])

    with open(UPDATE_STAMP, "w") as f:
        f.write(str(time.time()))
    print("\nDone. To update mpv and ffmpeg too, run: winget upgrade --all  (Windows)")


# Prints a reminder if it has been a while since the last update
def update_reminder():
    if not os.path.exists(UPDATE_STAMP):
        with open(UPDATE_STAMP, "w") as f:   # first run: start counting from now
            f.write(str(time.time()))
        return
    try:
        age = (time.time() - float(open(UPDATE_STAMP).read())) / 86400
    except ValueError:
        return
    if age >= UPDATE_EVERY_DAYS:
        print(f"Tip: tools were last updated {int(age)} days ago. "
              "Choose 6 to update yt-dlp and the rest.")


def status_flow():
    apis = load_streaming_apis()
    if not apis:
        print("No streaming sources are enabled in settings.xml.")
        return
    for name, ok, note in check_sources(apis):
        print(f"[{'OK' if ok else 'X '}] {name} - {note}")
    if any(name == "Kuhi" and not ok for name, ok, _ in check_sources(apis)) \
            and not os.path.isfile(os.path.join(KUHI_DIR, "api.py")):
        print("Kuhi is not installed yet. Choose option 5 and it is set up for you.")
    for tool in ("mpv", "ffmpeg"):
        found = "OK" if find_program(tool) else "X "
        print(f"[{found}] {tool}")


def main():
    update_reminder()
    while True:
        print("\n1. Watch or download")
        print("2. Add my own streaming API")
        print("3. Import APIs from an XML file")
        print("4. Check my sources")
        print("5. Install Kuhi (one time)")
        print("6. Update tools")
        print("c. Continue watching (my list)")
        print("q. Quit")
        choice = input("Choose: ").strip().lower()
        if choice == "1":
            watch_flow()
        elif choice == "2":
            add_streaming_api()
        elif choice == "3":
            import_flow()
        elif choice == "4":
            status_flow()
        elif choice == "5":
            install_kuhi()
        elif choice == "6":
            update_flow()
        elif choice == "c":
            continue_flow()
        elif choice == "q":
            break
        else:
            print("Invalid choice.")


if __name__ == "__main__":
    main()
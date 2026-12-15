#!/usr/bin/env python3

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.intra.42.fr"
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
# Sans User-Agent explicite, Cloudflare (devant l'API 42) bloque "Python-urllib" en 403
USER_AGENT = "42-cluster-notif/1.0 (+https://github.com)"


def env(name, required=True, default=None):
    value = os.environ.get(name, default)
    if required and not value:
        sys.exit(f"[erreur] variable d'environnement manquante : {name}")
    return value


def http(method, url, data=None, headers=None, retries=3):
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    all_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    all_headers.update(headers or {})
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, method=method, headers=all_headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            # 429 = trop de requêtes, 5xx = API 42 qui tousse -> on réessaie
            if e.code == 429 or e.code >= 500:
                time.sleep(2 * (attempt + 1))
                continue
            if e.code != 404:
                detail = e.read()[:300].decode("utf-8", "replace")
                print(f"[erreur] HTTP {e.code} sur {url.split('?')[0]} : {detail}")
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            # réseau lent / API 42 qui ne répond pas -> on réessaie
            print(f"[warn] tentative {attempt + 1}/{retries} échouée ({type(e).__name__}) : {url.split('?')[0]}")
            time.sleep(3 * (attempt + 1))
    raise NetworkError(f"échec après {retries} tentatives : {url.split('?')[0]}")


class NetworkError(Exception):
    pass


def get_token(client_id, client_secret):
    raw = http("POST", f"{API}/oauth/token", data={
        "grant_type": "client_credentials",
        "client_id": client_id,
        "client_secret": client_secret,
    })
    return json.loads(raw)["access_token"]


def active_location(token, login):
    """Renvoie le poste actuel (ex: 'c1r2p3') ou None si pas connecté."""
    url = f"{API}/v2/users/{urllib.parse.quote(login)}/locations?filter[active]=true"
    try:
        raw = http("GET", url, headers={"Authorization": f"Bearer {token}"})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"[warn] login introuvable : {login}")
            return None
        raise
    locs = json.loads(raw)
    if not locs:
        return None
    return locs[0].get("host")


def notify(topic, title, message, tags):
    http("POST", f"https://ntfy.sh/{topic}", data=message.encode("utf-8"), headers={
        "Title": title,
        "Tags": tags,
        "Priority": "default",
    })


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def main():
    client_id = env("FT_CLIENT_ID")
    client_secret = env("FT_CLIENT_SECRET")
    topic = env("NTFY_TOPIC")
    friends = [f.strip().lower() for f in env("FRIENDS").split(",") if f.strip()]
    notify_logout = env("NOTIFY_LOGOUT", required=False, default="1") != "0"

    token = get_token(client_id, client_secret)
    old = load_state()
    new = {}

    for login in friends:
        new[login] = active_location(token, login)
        time.sleep(0.6)  # limite API 42 : 2 requêtes / seconde

    for login in friends:
        before, now = old.get(login), new.get(login)
        if now and now != before:
            if before:
                notify(topic, f"{login} a change de poste", f"{login} est maintenant sur {now} (avant : {before})", "arrows_counterclockwise")
            else:
                notify(topic, f"{login} est connecte", f"{login} vient de se connecter sur {now}", "green_circle")
            print(f"[notif] {login} : {before} -> {now}")
        elif before and not now and notify_logout:
            notify(topic, f"{login} est deconnecte", f"{login} a quitte {before}", "red_circle")
            print(f"[notif] {login} : {before} -> déconnecté")
        else:
            print(f"[ok] {login} : {now or 'pas connecté'}")

    save_state(new)


if __name__ == "__main__":
    try:
        main()
    except NetworkError as e:
        # API 42 injoignable : on garde l'ancien état et on retentera au prochain run,
        # sans marquer le run en échec (pas de mail d'erreur GitHub pour rien)
        print(f"[warn] API indisponible, run ignoré : {e}")
        sys.exit(0)

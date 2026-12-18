"""Print Shop: a small made-up second website, to show one sign-in for two websites.

It has no passwords and cannot see Doc2All's database. It reads its own blockchain node, where the sign-in service
writes who was let in.   Run:  .venv/Scripts/python second_site/app.py
"""
import base64
import hashlib
import json
import os
import secrets
import sqlite3
import sys
import time
import urllib.request
from contextlib import closing
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect
from django.template import Context, Engine
from django.urls import path
from django.utils.html import format_html
from django.views.decorators.http import require_GET, require_POST

HERE = Path(__file__).resolve().parent
CHAIN = Path(os.environ.get("CHAIN_DIR", HERE.parent / "backend" / "chain_data"))
RPC = f"http://127.0.0.1:{int(os.environ.get('CHAIN_PORT', 7810)) + 21}"
DATA = Path(os.environ.get("SHOP_DATA", HERE / "data"))
DOC2ALL = os.environ.get("DOC2ALL_URL", "http://localhost:5180")
TICKET_LASTS, VISIT_LASTS = 60, 15 * 60  # seconds
ITEMS = ("A4 black and white", "A4 colour", "A3 poster")


class ChainDown(Exception):
    pass


# ---------- reading the shop's own node ----------

def node(method, *params):
    try:
        lines = (CHAIN / "node2" / "doc2all" / "multichain.conf").read_text(encoding="utf-8").splitlines()
        conf = dict(line.strip().split("=", 1) for line in lines if "=" in line)
        login = base64.b64encode(f"{conf['rpcuser']}:{conf['rpcpassword']}".encode()).decode()
        ask = urllib.request.Request(RPC, json.dumps({"method": method, "params": params, "id": 1}).encode(), {"Authorization": f"Basic {login}"})
        with urllib.request.urlopen(ask, timeout=5) as response:
            return json.load(response)["result"]
    except (OSError, ValueError, KeyError):
        raise ChainDown from None


def written(key):
    """Entries under this key that the sign-in service itself wrote. Any other writer is ignored."""
    writer = (CHAIN / "sign-in-address.txt").read_text(encoding="ascii").strip()
    return [item["data"]["json"] for item in node("liststreamkeyitems", "sessions", key, False, 1000)
            if item["publishers"] == [writer] and item.get("valid", True) and isinstance(item["data"], dict) and "json" in item["data"]]


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def ended(sid):
    return any(entry.get("type") == "end" for entry in written(sid))


UNKNOWN = "The blockchain does not know this ticket."


def check_ticket(ticket):
    """The entry for this ticket, when it is fresh, meant for this shop, and its visit has not ended."""
    entries = [e for e in written(digest(ticket)) if e.get("type") == "grant"]
    if not entries:
        return None, UNKNOWN
    entry = entries[0]
    if entry.get("site") != "shop":
        return None, "This ticket is for another website."
    if not -5 <= time.time() - entry.get("at", 0) <= TICKET_LASTS:
        return None, "This ticket is too old."
    if ended(entry["sid"]):
        return None, "This visit was ended in Doc2All."
    return entry, ""


# ---------- the shop's own small database ----------

def database():
    DATA.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATA / "shop.sqlite3", isolation_level=None, timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS used (ticket TEXT PRIMARY KEY, at REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS visit (key TEXT PRIMARY KEY, address TEXT, sid TEXT, until REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS orders (address TEXT, item TEXT, at REAL)")
    return closing(db)


def current(request):
    """The visit of this browser. It ends with its time, or at once when Doc2All's visit ends on the chain."""
    key = digest(request.COOKIES.get("shop_visit", ""))
    with database() as db:
        row = db.execute("SELECT address, sid, until FROM visit WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None, ""
        problem = ""
        if row[2] < time.time():
            problem = "Your visit took too long. Sign in again."
        elif ended(row[1]):
            problem = "Your visit in Doc2All ended, so it ended here too."
        if problem:
            db.execute("DELETE FROM visit WHERE key = ?", (key,))
            return None, problem
    return {"address": row[0], "sid": row[1]}, ""


# ---------- pages ----------

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Print Shop</title><style>
body{font:17px/1.5 system-ui,sans-serif;margin:0;background:#fbf6ee;color:#3b2a1a}header{background:#7a3e1d;color:#fff;padding:16px 24px;font-weight:800;font-size:22px}
main{max-width:640px;margin:32px auto;padding:0 20px}section{background:#fff;border:1px solid #e6d8c5;border-radius:14px;padding:22px;margin-bottom:18px}h1,h2{margin-top:0}
button,a.b{font:inherit;font-weight:700;background:#7a3e1d;color:#fff;border:0;border-radius:10px;padding:11px 18px;text-decoration:none;display:inline-block;cursor:pointer}
code{word-break:break-all;font-size:14px;background:#f6eee2;padding:3px 6px;border-radius:6px}.bad{background:#fde8e4;border-color:#e9a99a}form{display:inline-block;margin:0 8px 8px 0}small{color:#715c47}
</style><header>Print Shop</header><main>{% if problem %}<section class="bad" role="alert"><b>Not signed in.</b> {{ problem }}</section>{% endif %}
{% if visit %}<section><h1>Welcome</h1><p>You are signed in. The Print Shop asked for no password.</p><p>Your blockchain address:<br><code>{{ visit.address }}</code></p>
<small>This is all the shop knows about you: no name and no email.</small></section>
<section><h2>Order a print</h2>{% for item in items %}<form method="post" action="/order">{{ form }}<input type="hidden" name="item" value="{{ item }}"><button>{{ item }}</button></form>{% endfor %}
{% if orders %}<p><b>Your orders:</b> {{ orders|join:", " }}</p>{% endif %}</section><form method="post" action="/leave">{{ form }}<button>Leave the shop</button></form>
{% else %}<section><h1>Print your documents</h1><p>The shop has no accounts of its own. Sign in once, with Doc2All.</p><a class="b" href="/sign-in">Sign in with Doc2All</a></section>{% endif %}</main></html>"""


class Headers:
    """No script may run on these pages, and no other site may frame them."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        response["Cache-Control"] = "no-store"
        return response


def show(request, visit=None, problem="", status=200):
    orders, form = [], ""
    if visit:
        with database() as db:
            orders = [row[0] for row in db.execute("SELECT item FROM orders WHERE address = ? ORDER BY at", (visit["address"],))]
        form = format_html('<input type="hidden" name="csrfmiddlewaretoken" value="{}">', get_token(request))
    return HttpResponse(Engine().from_string(PAGE).render(Context({"visit": visit, "problem": problem, "orders": orders, "items": ITEMS, "form": form})), status=status)


def guarded(view):
    """No proof, no entrance: when the node does not answer, nobody is let in."""
    def inside(request):
        try:
            return view(request)
        except (ChainDown, FileNotFoundError):
            return show(request, problem="The blockchain is not answering. Try again later.", status=503)
    return inside


@require_GET
@guarded
def home(request):
    visit, problem = current(request)
    return show(request, visit, problem)


@require_GET
def sign_in(request):
    """Sends the browser to Doc2All with a random value that must come back, so nobody can push a sign-in on you."""
    state = secrets.token_urlsafe(32)
    response = redirect(f"{DOC2ALL}/connect/shop?state={state}")
    response.set_cookie("shop_state", state, max_age=600, httponly=True, samesite="Lax")
    return response


@require_GET
@guarded
def signed_in(request):
    ticket, state, expected = request.GET.get("ticket", ""), request.GET.get("state", ""), request.COOKIES.get("shop_state", "")
    if not expected or not secrets.compare_digest(state.encode(), expected.encode()):
        return show(request, problem="This sign-in did not start in this browser.", status=403)
    for _ in range(30):  # the entry may still be on its way to this node
        entry, problem = check_ticket(ticket)
        if problem != UNKNOWN:
            break
        time.sleep(0.1)
    if entry is None:
        return show(request, problem=problem, status=403)
    key = secrets.token_urlsafe(32)
    with database() as db:
        try:
            db.execute("INSERT INTO used VALUES (?, ?)", (digest(ticket), time.time()))  # the second time, this fails
        except sqlite3.IntegrityError:
            return show(request, problem="This ticket was used before.", status=403)
        db.execute("DELETE FROM used WHERE at < ?", (time.time() - 3600,))  # long after a ticket is too old
        db.execute("INSERT INTO visit VALUES (?, ?, ?, ?)", (digest(key), entry["address"], entry["sid"], time.time() + VISIT_LASTS))
    response = redirect("/")
    response.set_cookie("shop_visit", key, httponly=True, samesite="Lax")
    response.delete_cookie("shop_state", samesite="Lax")
    return response


@require_POST
@guarded
def order(request):
    visit, problem = current(request)
    if visit is None:
        return show(request, problem=problem or "Sign in first.", status=403)
    if request.POST.get("item") in ITEMS:
        with database() as db:
            db.execute("INSERT INTO orders VALUES (?, ?, ?)", (visit["address"], request.POST["item"], time.time()))
    return redirect("/")


@require_POST
def leave(request):
    with database() as db:
        db.execute("DELETE FROM visit WHERE key = ?", (digest(request.COOKIES.get("shop_visit", "")),))
    response = redirect("/")
    response.delete_cookie("shop_visit", samesite="Lax")
    return response


urlpatterns = [path("", home), path("sign-in", sign_in), path("signed-in", signed_in), path("order", order), path("leave", leave)]

if __name__ == "__main__":
    settings.configure(
        DEBUG=False, SECRET_KEY=secrets.token_urlsafe(50), ROOT_URLCONF=__name__, ALLOWED_HOSTS=["127.0.0.1"], USE_TZ=True,
        MIDDLEWARE=["django.middleware.security.SecurityMiddleware", f"{__name__}.Headers", "django.middleware.csrf.CsrfViewMiddleware"],
        CSRF_COOKIE_NAME="shop_form", CSRF_COOKIE_HTTPONLY=True, SECURE_REFERRER_POLICY="same-origin",
    )
    from django.core.management import execute_from_command_line
    execute_from_command_line([sys.argv[0], "runserver", sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1:8030", "--noreload", "--skip-checks"])

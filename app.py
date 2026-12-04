from __future__ import annotations

import csv
import io
import math
import threading
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, flash, g, redirect, render_template, request, session, url_for

from es.auth import ROLES, UserStore, secret_key
from es.expert_system import ExpertSystem, PlanError, fmt_time, parse_time

BASE = Path(__file__).resolve().parent
app = Flask(__name__)
app.secret_key = secret_key(BASE / "data" / ".secret_key")

ES = ExpertSystem(BASE)
STATE = {"shift": ES.new_shift()}
LOCK = threading.Lock()

DEMO_USERS = [
    {"login": "ivanova", "full_name": "Иванова Анна Сергеевна", "role": "dispatcher", "password": "dispatcher1"},
    {"login": "petrov", "full_name": "Петров Илья Андреевич", "role": "courier", "password": "courier1",
     "courier_id": "Courier_Petrov"},
    {"login": "sidorov", "full_name": "Сидоров Максим Олегович", "role": "courier", "password": "courier1",
     "courier_id": "Courier_Sidorov"},
]
USERS = UserStore(BASE / "data" / "users.json", DEMO_USERS)
PUBLIC = {"login", "register", "static"}


@app.template_filter("hhmm")
def _hhmm(m):
    return fmt_time(m)


@app.template_filter("dec")
def _dec(x, digits=1):
    if x is None:
        return ""
    x = float(x)
    if x.is_integer():
        return str(int(x))
    return ("{:." + str(digits) + "f}").format(x).replace(".", ",")


def route_map(stops, segments=(), courier_pos=None, width=520, height=360):
    lat_c = ES.depot["lat"]
    kx = 111.32 * math.cos(math.radians(lat_c))

    def km(lat, lon):
        return lon * kx, -lat * 111.0

    segs_in = [gs for gs in segments if gs.lat is not None and gs.state != "FreeFlow"]
    boxes = [km(ES.depot["lat"], ES.depot["lon"]) + (0.0,)]
    boxes += [km(s.lat, s.lon) + (0.0,) for s in stops]
    if courier_pos:
        boxes.append(km(*courier_pos) + (0.0,))
    boxes += [km(gs.lat, gs.lon) + (gs.radius_km,) for gs in segs_in]
    x0 = min(x - r for x, y, r in boxes)
    x1 = max(x + r for x, y, r in boxes)
    y0 = min(y - r for x, y, r in boxes)
    y1 = max(y + r for x, y, r in boxes)
    x0, x1, y0, y1 = x0 - 0.45, x1 + 0.45, y0 - 0.4, y1 + 0.4
    span_x = max(x1 - x0, 1.6)
    span_y = max(y1 - y0, 1.6 * height / width)
    scale = min(width / span_x, height / span_y)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2

    def xy(lat, lon):
        x, y = km(lat, lon)
        return round(width / 2 + (x - cx) * scale, 1), round(height / 2 + (y - cy) * scale, 1)

    depot = xy(ES.depot["lat"], ES.depot["lon"])
    pts = []
    for i, s in enumerate(stops, start=1):
        x, y = xy(s.lat, s.lon)
        pts.append({"x": x, "y": y, "n": i, "id": s.order_id, "status": getattr(s, "status", "pending"),
                    "urgent": s.urgent, "label": s.address})
    taken = [(p["x"] - 12, p["y"] - 12, p["x"] + 12, p["y"] + 12) for p in pts]
    taken.append((depot[0] - 10, depot[1] - 10, depot[0] + 10, depot[1] + 10))
    for p in pts:
        w = len(p["label"]) * 6.8
        cands = [(p["x"] + 16, p["y"] + 4, "start", p["x"] + 14, p["y"] - 9, p["x"] + 18 + w, p["y"] + 8),
                 (p["x"] - 16, p["y"] + 4, "end", p["x"] - 18 - w, p["y"] - 9, p["x"] - 14, p["y"] + 8),
                 (p["x"], p["y"] + 30, "middle", p["x"] - w / 2, p["y"] + 17, p["x"] + w / 2, p["y"] + 34),
                 (p["x"], p["y"] - 20, "middle", p["x"] - w / 2, p["y"] - 33, p["x"] + w / 2, p["y"] - 16),
                 (p["x"] + 12, p["y"] + 30, "end", p["x"] + 12 - w, p["y"] + 17, p["x"] + 12, p["y"] + 34),
                 (p["x"] + 12, p["y"] - 20, "end", p["x"] + 12 - w, p["y"] - 33, p["x"] + 12, p["y"] - 16),
                 (p["x"] - 12, p["y"] + 30, "start", p["x"] - 12, p["y"] + 17, p["x"] - 12 + w, p["y"] + 34),
                 (p["x"] - 12, p["y"] - 20, "start", p["x"] - 12, p["y"] - 33, p["x"] - 12 + w, p["y"] - 16)]
        best = None
        for lx, ly, anchor, bx0, by0, bx1, by1 in cands:
            inside = bx0 >= 2 and bx1 <= width - 2 and by0 >= 2 and by1 <= height - 2
            clash = any(not (bx1 < t0 or bx0 > t2 or by1 < t1 or by0 > t3) for t0, t1, t2, t3 in taken)
            if inside and not clash:
                best = (lx, ly, anchor, bx0, by0, bx1, by1)
                break
        if best is None:
            best = cands[4] if cands[4][6] <= height else cands[5]
        p["lx"], p["ly"], p["anchor"] = best[0], best[1], best[2]
        taken.append(best[3:])
    path = "M {} {} ".format(*depot) + " ".join("L {} {}".format(p["x"], p["y"]) for p in pts)
    city = [c for c in (xy(a["lat"], a["lon"]) for a in ES.geo["addresses"].values())
            if 0 <= c[0] <= width and 0 <= c[1] <= height]
    segs = []
    for gs in segs_in:
        x, y = xy(gs.lat, gs.lon)
        segs.append({"x": x, "y": y, "r": round(gs.radius_km * scale, 1), "state": gs.state, "name": gs.name})
    cur = xy(*courier_pos) if courier_pos else None
    bar_km = 1 if span_x < 6 else 2
    return {"w": width, "h": height, "depot": depot, "pts": pts, "path": path, "city": city, "segs": segs,
            "cur": cur, "bar": round(bar_km * scale, 1), "bar_km": bar_km}


@app.before_request
def _load_user():
    g.user = USERS.get(session.get("user"))
    if request.endpoint in PUBLIC or request.endpoint is None:
        return None
    if g.user is None:
        session.clear()
        return redirect(url_for("login", next=request.full_path.rstrip("?") if request.method == "GET" and request.path != "/" else None))
    return None


def dispatcher_only(f):
    @wraps(f)
    def inner(*args, **kwargs):
        if g.user.role != "dispatcher":
            flash("Этот раздел доступен только диспетчеру.", "error")
            return redirect(url_for("home"))
        return f(*args, **kwargs)
    return inner


@app.context_processor
def _globals():
    shift = STATE["shift"]
    routes = list(shift.routes.values())
    user = getattr(g, "user", None)
    if user and user.role == "courier":
        routes = [r for r in routes if r.courier_id == user.courier_id]
    return {"shift": shift, "routes": routes, "has_plan": shift.last_plan is not None, "user": user,
            "route_map": route_map, "city": ES.geo.get("city", "")}


def shift():
    return STATE["shift"]


def _safe_next(target):
    if not target:
        return None
    u = urlparse(target)
    if u.scheme or u.netloc or not target.startswith("/"):
        return None
    return target


def _courier_choices():
    taken = USERS.taken_couriers()
    return [(c.id, c.name, c.vehicle_label, taken.get(c.id)) for c in shift().couriers]


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("home"))
    form = {}
    error = None
    if request.method == "POST":
        form = request.form.to_dict()
        user = USERS.authenticate(form.get("login", ""), form.get("password", ""))
        if user is None:
            error = "Неверный логин или пароль"
        else:
            session.clear()
            session["user"] = user.login
            session.permanent = bool(form.get("remember"))
            flash("Добро пожаловать, {}!".format(user.full_name.split()[1] if len(user.full_name.split()) > 1
                                                  else user.full_name), "ok")
            return redirect(_safe_next(request.args.get("next")) or url_for("home"))
    return render_template("login.html", form=form, error=error, demo=DEMO_USERS), (401 if error else 200)


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("home"))
    form = {"role": "dispatcher"}
    errors = {}
    if request.method == "POST":
        form = request.form.to_dict()
        couriers = {c.id: c.name for c in shift().couriers}
        user, errors = USERS.register(form, couriers)
        if user:
            session.clear()
            session["user"] = user.login
            flash("Учетная запись {} создана.".format(user.login), "ok")
            return redirect(url_for("home"))
    return render_template("register.html", form=form, errors=errors, roles=ROLES,
                           couriers=_courier_choices()), (400 if errors else 200)


@app.post("/logout")
def logout():
    session.clear()
    flash("Вы вышли из системы.", "ok")
    return redirect(url_for("login"))


@app.get("/")
def home():
    if g.user.role == "courier":
        return redirect(url_for("my_route"))
    return redirect(url_for("index"))


@app.get("/my")
def my_route():
    if g.user.role != "courier":
        return redirect(url_for("index"))
    route = shift().route_of(g.user.courier_id)
    if route:
        return redirect(url_for("route_view", rid=route.id))
    done = [r for r in shift().routes.values() if r.courier_id == g.user.courier_id]
    return render_template("my.html", courier=shift().courier(g.user.courier_id), done=done)


def render_index(errors=None, form=None, status=200):
    return render_template("index.html", errors=errors or {}, form=form or {},
                           addresses=ES.known_addresses(), states=ES.traffic_states(),
                           priorities=ES.kb.slots["priority"].allowed_values,
                           kb_summary=ES.kb.summary(), rules_count=len({r.no for r in ES.engine.rules}),
                           productions=len(ES.engine.rules),
                           load_warnings=ES.load_warnings), status


@app.get("/shift")
@dispatcher_only
def index():
    return render_index()


@app.post("/orders/add")
@dispatcher_only
def add_order():
    with LOCK:
        order, errors = ES.validate_order(request.form.to_dict(), shift())
        if errors:
            return render_index(errors, request.form.to_dict(), 400)
        shift().orders.append(order)
    flash("Заказ {} добавлен.".format(order.id), "ok")
    return redirect(url_for("index"))


@app.post("/orders/<oid>/delete")
@dispatcher_only
def delete_order(oid):
    with LOCK:
        o = shift().order(oid)
        if o and o.active:
            shift().orders.remove(o)
            flash("Заказ {} удален.".format(oid), "ok")
    return redirect(url_for("index"))


@app.post("/orders/upload")
@dispatcher_only
def upload_orders():
    if request.form.get("sample"):
        text = (BASE / "data" / "sample_orders.csv").read_text(encoding="utf-8")
    else:
        f = request.files.get("file")
        if not f or not f.filename:
            flash("Выберите файл CSV.", "error")
            return redirect(url_for("index"))
        raw = f.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1251")
    dialect = ";" if text.count(";") >= text.count(",") else ","
    added, problems = [], []
    with LOCK:
        for n, row in enumerate(csv.DictReader(io.StringIO(text), delimiter=dialect), start=2):
            form = {"order_id": row.get("orderId", ""), "address": row.get("address", ""),
                    "priority": row.get("priority", ""), "weight": row.get("weightKg", ""),
                    "window_start": row.get("windowStart", ""), "window_end": row.get("windowEnd", ""),
                    "source": "CSV"}
            order, errors = ES.validate_order(form, shift())
            if errors:
                problems.append("строка {}: {}".format(n, "; ".join(errors.values())))
            else:
                shift().orders.append(order)
                added.append(order.id)
    if added:
        flash("Из CSV добавлено заказов: {} ({}).".format(len(added), ", ".join(added)), "ok")
    for p in problems:
        flash("CSV, " + p, "error")
    return redirect(url_for("index"))


@app.post("/reset")
@dispatcher_only
def reset():
    with LOCK:
        STATE["shift"] = ES.new_shift()
    flash("Данные смены загружены из Базы Знаний заново.", "ok")
    return redirect(url_for("index"))


def apply_plan_form(form) -> list:
    errors = []
    sh = shift()
    start = parse_time(form.get("start_time", ""))
    if start is None:
        errors.append("Время начала смены в формате ЧЧ:ММ")
    else:
        sh.start_min = start
    for c in sh.couriers:
        if sh.route_of(c.id):
            continue
        c.active = form.get("active_" + c.id) == "on"
        rating = (form.get("rating_" + c.id) or "").replace(",", ".")
        e = ES.kb.check_value("courierRating", rating)
        if e:
            errors.append("Рейтинг курьера {}: {}".format(c.short_name, e))
        else:
            c.rating = float(rating)
    for seg in sh.segments:
        state = form.get("state_" + seg.id, seg.state)
        if state in dict(ES.traffic_states()):
            seg.state = state
        delay = form.get("delay_" + seg.id, str(seg.delay))
        e = ES.kb.check_value("delayMin", delay)
        if e:
            errors.append("Задержка на участке «{}»: {}".format(seg.name, e))
        else:
            seg.delay = int(float(delay))
    return errors


@app.post("/plan")
@dispatcher_only
def plan():
    with LOCK:
        errors = apply_plan_form(request.form)
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("index"))
        try:
            ES.plan(shift())
        except PlanError as e:
            flash(str(e), "error")
            return redirect(url_for("index"))
    return redirect(url_for("variants"))


@app.get("/plan")
@dispatcher_only
def variants():
    if shift().last_plan is None:
        return redirect(url_for("index"))
    return render_template("plan.html", result=shift().last_plan)


@app.post("/recalculate")
@dispatcher_only
def recalculate():
    with LOCK:
        try:
            ES.plan(shift())
            flash("Варианты пересчитаны с учетом текущих данных.", "ok")
        except PlanError as e:
            flash(str(e), "error")
            return redirect(url_for("index"))
    return redirect(url_for("variants"))


@app.post("/approve")
@dispatcher_only
def approve():
    with LOCK:
        try:
            route = ES.approve(shift(), request.form["courier_id"], request.form.get("variant", "A"))
        except PlanError as e:
            flash(str(e), "error")
            return redirect(url_for("variants"))
    return redirect(url_for("route_view", rid=route.id))


def _route_allowed(route):
    return g.user.role == "dispatcher" or route.courier_id == g.user.courier_id


@app.get("/route/<rid>")
def route_view(rid):
    route = shift().routes.get(rid)
    if route is None or not _route_allowed(route):
        flash("Маршрут {} не найден.".format(rid), "error")
        return redirect(url_for("home"))
    return render_template("route.html", route=route, courier=shift().courier(route.courier_id))


@app.post("/route/<rid>/event")
def route_event(rid):
    route = shift().routes.get(rid)
    if route is None or not _route_allowed(route):
        flash("Маршрут {} не найден.".format(rid), "error")
        return redirect(url_for("home"))
    with LOCK:
        try:
            ES.handle_event(shift(), rid, request.form.get("kind", ""), request.form.to_dict())
        except (PlanError, KeyError) as e:
            flash(str(e), "error")
    return redirect(url_for("route_view", rid=rid))


if __name__ == "__main__":
    print("ЭС «Маршрут курьера»: База Знаний -", ES.kb.summary(), "| правил:", len(ES.engine.rules))
    print("Откройте в браузере: http://localhost:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)

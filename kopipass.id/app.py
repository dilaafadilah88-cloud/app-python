"""
KopiPass.id - Pesan kopi tanpa antre.
Flask + sqlite3, satu file (template HTML/CSS ada di bagian bawah).

Jalankan:  python app.py   ->   http://127.0.0.1:5000
Akun demo:
    Pelanggan : demo@kopipass.id    / demo123
    Barista   : barista@kopipass.id / barista123
"""
import base64
import io
import os
import secrets
import sqlite3
import string
from collections import OrderedDict
from datetime import datetime
from functools import wraps

import qrcode
from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from jinja2 import DictLoader
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "kopipass.db")

app = Flask(__name__)
app.secret_key = os.environ.get("KOPIPASS_SECRET", "ganti-dengan-kunci-rahasia-sendiri")

LARGE_EXTRA = 5000
CATEGORIES = ["Kopi", "Non-Kopi", "Pastry"]
STATUS_PENDING = "Menunggu Pembayaran"
STATUS_MAKING = "Sedang Dibuat"
STATUS_READY = "Siap Diambil"
STATUS_DONE = "Selesai"


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def q_all(sql, args=()):
    return get_db().execute(sql, args).fetchall()


def q_one(sql, args=()):
    return get_db().execute(sql, args).fetchone()


def run(sql, args=()):
    db = get_db()
    cur = db.execute(sql, args)
    db.commit()
    return cur


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'customer'
);
CREATE TABLE IF NOT EXISTS outlets(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL,
    brand TEXT NOT NULL,
    branch TEXT NOT NULL,
    emoji TEXT NOT NULL DEFAULT '☕'
);
CREATE TABLE IF NOT EXISTS menu(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price INTEGER NOT NULL,
    stock INTEGER NOT NULL DEFAULT 0,
    emoji TEXT NOT NULL DEFAULT '☕'
);
CREATE TABLE IF NOT EXISTS orders(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_code TEXT NOT NULL UNIQUE,
    queue_no TEXT,
    user_id INTEGER NOT NULL,
    outlet_id INTEGER NOT NULL,
    order_type TEXT NOT NULL,
    status TEXT NOT NULL,
    total INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    paid_at TEXT
);
CREATE TABLE IF NOT EXISTS order_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    menu_id INTEGER,
    name TEXT NOT NULL,
    size TEXT NOT NULL,
    temp TEXT NOT NULL,
    sugar TEXT NOT NULL,
    qty INTEGER NOT NULL,
    unit_price INTEGER NOT NULL
);
"""

SEED_OUTLETS = [
    ("T", "Toko Kopi Tuku", "Cipete", "🏠"),
    ("J", "Janji Jiwa", "Grand Indonesia", "💛"),
    ("K", "Kedai Kopi Kulo", "Sudirman", "🌿"),
    ("P", "Point Coffee", "Thamrin", "📍"),
    ("L", "Kopi Lain Hati", "Kemang", "💌"),
]

SEED_MENU = [
    ("Kopi Susu Gula Aren", "Kopi", 22000, 25, "🧋"),
    ("Americano", "Kopi", 20000, 30, "☕"),
    ("Cappuccino", "Kopi", 26000, 18, "🫖"),
    ("Caramel Macchiato", "Kopi", 30000, 12, "🍮"),
    ("Hazelnut Latte", "Kopi", 28000, 0, "🌰"),
    ("Matcha Latte", "Non-Kopi", 28000, 15, "🍵"),
    ("Cokelat Premium", "Non-Kopi", 26000, 20, "🍫"),
    ("Thai Tea", "Non-Kopi", 22000, 22, "🧡"),
    ("Strawberry Milk", "Non-Kopi", 24000, 3, "🍓"),
    ("Croissant Butter", "Pastry", 20000, 14, "🥐"),
    ("Choco Chip Cookie", "Pastry", 15000, 24, "🍪"),
    ("Donat Gula Halus", "Pastry", 12000, 0, "🍩"),
    ("Banana Bread", "Pastry", 18000, 9, "🍌"),
]


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript(SCHEMA)
    if not db.execute("SELECT 1 FROM users").fetchone():
        db.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,?)",
                   ("Dina Pelanggan", "demo@kopipass.id", generate_password_hash("demo123"), "customer"))
        db.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,?)",
                   ("Barista KopiPass", "barista@kopipass.id", generate_password_hash("barista123"), "admin"))
    if not db.execute("SELECT 1 FROM outlets").fetchone():
        db.executemany("INSERT INTO outlets(code,brand,branch,emoji) VALUES(?,?,?,?)", SEED_OUTLETS)
    if not db.execute("SELECT 1 FROM menu").fetchone():
        db.executemany("INSERT INTO menu(name,category,price,stock,emoji) VALUES(?,?,?,?,?)", SEED_MENU)
    db.commit()
    db.close()


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def rupiah(n):
    return "Rp" + f"{int(n):,}".replace(",", ".")


app.jinja_env.filters["rupiah"] = rupiah


def qr_b64(text, box=8):
    qr = qrcode.QRCode(box_size=box, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#6F4E37", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def new_booking_code():
    alphabet = string.ascii_uppercase + string.digits
    while True:
        code = "KP-" + "".join(secrets.choice(alphabet) for _ in range(6))
        if not q_one("SELECT 1 FROM orders WHERE booking_code=?", (code,)):
            return code


def current_outlet():
    oid = session.get("outlet_id")
    outlet = q_one("SELECT * FROM outlets WHERE id=?", (oid,)) if oid else None
    if not outlet:
        outlet = q_one("SELECT * FROM outlets ORDER BY id LIMIT 1")
        if outlet:
            session["outlet_id"] = outlet["id"]
    return outlet


def items_by_order(order_ids):
    result = {oid: [] for oid in order_ids}
    if not order_ids:
        return result
    marks = ",".join("?" * len(order_ids))
    for it in q_all(f"SELECT * FROM order_items WHERE order_id IN ({marks}) ORDER BY id", tuple(order_ids)):
        result[it["order_id"]].append(it)
    return result


def describe_item(it):
    if it["size"] == "-":
        return f'{it["qty"]}x {it["name"]}'
    return f'{it["qty"]}x {it["name"]} ({it["size"]}, {it["temp"]}, {it["sugar"]})'


app.jinja_env.filters["describe_item"] = describe_item


@app.before_request
def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = q_one("SELECT id,name,email,role FROM users WHERE id=?", (uid,))
        if not g.user:
            session.clear()


@app.context_processor
def inject_globals():
    ready = []
    if g.get("user") and g.user["role"] == "customer":
        ready = q_all(
            "SELECT o.queue_no, ot.brand, ot.branch FROM orders o JOIN outlets ot ON ot.id=o.outlet_id "
            "WHERE o.user_id=? AND o.status=? ORDER BY o.id", (g.user["id"], STATUS_READY))
    return dict(user=g.get("user"), ready_orders=ready)


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not g.user:
            flash("Masuk dulu ya untuk memesan kopi.", "err")
            return redirect(url_for("login"))
        return view(*a, **kw)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not g.user:
            return redirect(url_for("login"))
        if g.user["role"] != "admin":
            abort(403)
        return view(*a, **kw)
    return wrapped


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        row = q_one("SELECT * FROM users WHERE email=?", (email,))
        if row and check_password_hash(row["password_hash"], password):
            session.clear()
            session["uid"] = row["id"]
            flash(f"Halo, {row['name']}! Selamat datang di KopiPass.id.", "ok")
            return redirect(url_for("admin_orders" if row["role"] == "admin" else "index"))
        flash("Email atau kata sandi tidak cocok. Periksa lagi, lalu coba masuk.", "err")
    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or "@" not in email:
            flash("Isi nama dan email yang valid.", "err")
        elif len(password) < 6:
            flash("Kata sandi minimal 6 karakter.", "err")
        elif q_one("SELECT 1 FROM users WHERE email=?", (email,)):
            flash("Email ini sudah terdaftar. Silakan masuk.", "err")
        else:
            cur = run("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,'customer')",
                      (name, email, generate_password_hash(password)))
            session.clear()
            session["uid"] = cur.lastrowid
            flash("Akun berhasil dibuat. Yuk pilih kopi pertamamu!", "ok")
            return redirect(url_for("index"))
    return render_template("register.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Kamu sudah keluar. Sampai jumpa!", "ok")
    return redirect(url_for("login"))


# --------------------------------------------------------------------------
# Pelanggan: beranda, pesan, bayar, e-ticket
# --------------------------------------------------------------------------
@app.route("/")
@login_required
def index():
    oid = request.args.get("outlet", type=int)
    if oid and q_one("SELECT 1 FROM outlets WHERE id=?", (oid,)):
        session["outlet_id"] = oid
    outlets = q_all("SELECT * FROM outlets ORDER BY id")
    outlet = current_outlet()
    grouped = OrderedDict((c, []) for c in CATEGORIES)
    for m in q_all("SELECT * FROM menu ORDER BY id"):
        grouped.setdefault(m["category"], []).append(m)
    return render_template("index.html", outlets=outlets, outlet=outlet, grouped=grouped)


@app.route("/menu/<int:menu_id>", methods=["GET", "POST"])
@login_required
def order_item(menu_id):
    item = q_one("SELECT * FROM menu WHERE id=?", (menu_id,))
    if not item:
        abort(404)
    outlet = current_outlet()
    is_pastry = item["category"] == "Pastry"
    if request.method == "POST":
        size = "-" if is_pastry else request.form.get("size", "Regular")
        temp = "-" if is_pastry else request.form.get("temp", "Iced")
        sugar = "-" if is_pastry else request.form.get("sugar", "Normal")
        order_type = request.form.get("order_type", "Pick Up")
        try:
            qty = int(request.form.get("qty", 1))
        except ValueError:
            qty = 0
        valid = (is_pastry or (size in ("Regular", "Large") and temp in ("Iced", "Hot")
                               and sugar in ("Normal", "Less Sugar"))) and order_type in ("Dine In", "Pick Up")
        if not valid or not 1 <= qty <= 10:
            flash("Pilihan pesanan belum lengkap. Cek ukuran, suhu, gula, dan jumlah (1-10).", "err")
        elif item["stock"] < qty:
            flash(f"Stok {item['name']} tinggal {item['stock']}. Kurangi jumlahnya ya.", "err")
        else:
            unit = item["price"] + (LARGE_EXTRA if size == "Large" else 0)
            cur = run("INSERT INTO orders(booking_code,user_id,outlet_id,order_type,status,total,created_at) "
                      "VALUES(?,?,?,?,?,?,?)",
                      (new_booking_code(), g.user["id"], outlet["id"], order_type, STATUS_PENDING,
                       unit * qty, datetime.now().strftime("%Y-%m-%d %H:%M")))
            run("INSERT INTO order_items(order_id,menu_id,name,size,temp,sugar,qty,unit_price) VALUES(?,?,?,?,?,?,?,?)",
                (cur.lastrowid, item["id"], item["name"], size, temp, sugar, qty, unit))
            return redirect(url_for("pay", order_id=cur.lastrowid))
    return render_template("item.html", item=item, outlet=outlet, is_pastry=is_pastry, large_extra=LARGE_EXTRA)


def get_own_order(order_id):
    order = q_one("SELECT o.*, ot.brand, ot.branch FROM orders o JOIN outlets ot ON ot.id=o.outlet_id "
                  "WHERE o.id=? AND o.user_id=?", (order_id, g.user["id"]))
    if not order:
        abort(404)
    return order


@app.route("/bayar/<int:order_id>")
@login_required
def pay(order_id):
    order = get_own_order(order_id)
    if order["status"] != STATUS_PENDING:
        return redirect(url_for("my_orders"))
    items = items_by_order([order_id])[order_id]
    payload = f"KOPIPASS.ID|QRIS-DEMO|{order['booking_code']}|{order['total']}"
    return render_template("pay.html", order=order, items=items, qr=qr_b64(payload, 9))


@app.route("/bayar/<int:order_id>/konfirmasi", methods=["POST"])
@login_required
def confirm_payment(order_id):
    order = get_own_order(order_id)
    if order["status"] != STATUS_PENDING:
        return redirect(url_for("my_orders"))
    items = items_by_order([order_id])[order_id]
    for it in items:  # cek stok terakhir
        m = q_one("SELECT stock FROM menu WHERE id=?", (it["menu_id"],))
        if not m or m["stock"] < it["qty"]:
            flash(f"Maaf, stok {it['name']} baru saja habis. Batalkan pesanan ini dan pilih menu lain.", "err")
            return redirect(url_for("pay", order_id=order_id))
    for it in items:
        run("UPDATE menu SET stock = stock - ? WHERE id=?", (it["qty"], it["menu_id"]))
    outlet = q_one("SELECT code FROM outlets WHERE id=?", (order["outlet_id"],))
    today = datetime.now().strftime("%Y-%m-%d")
    n = q_one("SELECT COUNT(*) c FROM orders WHERE outlet_id=? AND queue_no IS NOT NULL AND paid_at LIKE ?",
              (order["outlet_id"], today + "%"))["c"] + 1
    run("UPDATE orders SET status=?, queue_no=?, paid_at=? WHERE id=?",
        (STATUS_MAKING, f"{outlet['code']}-{n:03d}", datetime.now().strftime("%Y-%m-%d %H:%M"), order_id))
    flash("Pembayaran diterima. Barista mulai membuat pesananmu!", "ok")
    return redirect(url_for("my_orders"))


@app.route("/pesanan/<int:order_id>/batal", methods=["POST"])
@login_required
def cancel_order(order_id):
    order = get_own_order(order_id)
    if order["status"] == STATUS_PENDING:
        run("DELETE FROM order_items WHERE order_id=?", (order_id,))
        run("DELETE FROM orders WHERE id=?", (order_id,))
        flash("Pesanan dibatalkan.", "ok")
    return redirect(url_for("my_orders"))


@app.route("/pesanan")
@login_required
def my_orders():
    orders = q_all("SELECT o.*, ot.brand, ot.branch, ot.emoji FROM orders o JOIN outlets ot ON ot.id=o.outlet_id "
                   "WHERE o.user_id=? ORDER BY o.id DESC", (g.user["id"],))
    items = items_by_order([o["id"] for o in orders])
    qrs = {o["id"]: qr_b64(f"KOPIPASS.ID|TICKET|{o['booking_code']}|{o['queue_no']}", 5)
           for o in orders if o["status"] != STATUS_PENDING}
    return render_template("orders.html", orders=orders, items=items, qrs=qrs,
                           STATUS_PENDING=STATUS_PENDING, STATUS_MAKING=STATUS_MAKING,
                           STATUS_READY=STATUS_READY, STATUS_DONE=STATUS_DONE)


@app.route("/api/status")
@login_required
def api_status():
    """Dipakai browser untuk memeriksa perubahan status pesanan tiap beberapa detik."""
    rows = q_all("SELECT id,status FROM orders WHERE user_id=? ORDER BY id", (g.user["id"],))
    return jsonify(sig=";".join(f"{r['id']}:{r['status']}" for r in rows))


# --------------------------------------------------------------------------
# Admin / Barista
# --------------------------------------------------------------------------
@app.route("/admin")
@admin_required
def admin_orders():
    status = request.args.get("status", "")
    sql = ("SELECT o.*, u.name AS customer, ot.brand, ot.branch FROM orders o "
           "JOIN users u ON u.id=o.user_id JOIN outlets ot ON ot.id=o.outlet_id ")
    args = ()
    if status in (STATUS_PENDING, STATUS_MAKING, STATUS_READY, STATUS_DONE):
        sql += "WHERE o.status=? "
        args = (status,)
    orders = q_all(sql + "ORDER BY o.id DESC", args)
    counts = {s: q_one("SELECT COUNT(*) c FROM orders WHERE status=?", (s,))["c"]
              for s in (STATUS_MAKING, STATUS_READY, STATUS_DONE, STATUS_PENDING)}
    return render_template("admin.html", orders=orders, items=items_by_order([o["id"] for o in orders]),
                           counts=counts, active=status, STATUS_PENDING=STATUS_PENDING,
                           STATUS_MAKING=STATUS_MAKING, STATUS_READY=STATUS_READY, STATUS_DONE=STATUS_DONE)


@app.route("/admin/order/<int:order_id>/siap", methods=["POST"])
@admin_required
def admin_ready(order_id):
    run("UPDATE orders SET status=? WHERE id=? AND status=?", (STATUS_READY, order_id, STATUS_MAKING))
    flash("Pesanan ditandai Siap Diambil. Pelanggan akan melihat notifikasinya.", "ok")
    return redirect(request.referrer or url_for("admin_orders"))


@app.route("/admin/order/<int:order_id>/diambil", methods=["POST"])
@admin_required
def admin_done(order_id):
    run("UPDATE orders SET status=? WHERE id=? AND status=?", (STATUS_DONE, order_id, STATUS_READY))
    flash("Pesanan ditandai Selesai.", "ok")
    return redirect(request.referrer or url_for("admin_orders"))


@app.route("/admin/order/<int:order_id>/hapus", methods=["POST"])
@admin_required
def admin_delete_order(order_id):
    run("DELETE FROM order_items WHERE order_id=?", (order_id,))
    run("DELETE FROM orders WHERE id=?", (order_id,))
    flash("Riwayat transaksi dihapus.", "ok")
    return redirect(request.referrer or url_for("admin_orders"))


@app.route("/admin/menu")
@admin_required
def admin_menu():
    return render_template("admin_menu.html", menu=q_all("SELECT * FROM menu ORDER BY category, id"),
                           categories=CATEGORIES)


def read_menu_form():
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "")
    emoji = request.form.get("emoji", "").strip() or "☕"
    try:
        price = int(request.form.get("price", ""))
        stock = int(request.form.get("stock", ""))
    except ValueError:
        return None
    if not name or category not in CATEGORIES or price < 0 or stock < 0:
        return None
    return name, category, price, stock, emoji


@app.route("/admin/menu/tambah", methods=["POST"])
@admin_required
def admin_menu_add():
    data = read_menu_form()
    if data:
        run("INSERT INTO menu(name,category,price,stock,emoji) VALUES(?,?,?,?,?)", data)
        flash("Menu baru ditambahkan.", "ok")
    else:
        flash("Data menu belum valid. Isi nama, kategori, harga, dan stok (angka 0 atau lebih).", "err")
    return redirect(url_for("admin_menu"))


@app.route("/admin/menu/<int:menu_id>/ubah", methods=["POST"])
@admin_required
def admin_menu_edit(menu_id):
    data = read_menu_form()
    if data:
        run("UPDATE menu SET name=?, category=?, price=?, stock=?, emoji=? WHERE id=?", data + (menu_id,))
        flash("Menu diperbarui.", "ok")
    else:
        flash("Data menu belum valid. Isi nama, harga, dan stok (angka 0 atau lebih).", "err")
    return redirect(url_for("admin_menu"))


@app.route("/admin/menu/<int:menu_id>/hapus", methods=["POST"])
@admin_required
def admin_menu_delete(menu_id):
    run("DELETE FROM menu WHERE id=?", (menu_id,))
    flash("Menu dihapus dari katalog.", "ok")
    return redirect(url_for("admin_menu"))


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", code=403, msg="Halaman ini khusus barista."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, msg="Halaman tidak ditemukan."), 404


# --------------------------------------------------------------------------
# Template (HTML + CSS terintegrasi)
# --------------------------------------------------------------------------
BASE = """<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}KopiPass.id{% endblock %} - KopiPass.id</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Baloo+2:wght@500;600;700;800&family=Nunito:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{
  --cream:#FDF8F5; --card:#FFFFFF; --caramel:#C68B59; --coffee:#6F4E37;
  --ink:#3B2A20; --muted:#8A7364; --latte:#F3E4D6; --foam:#FBEFE4; --line:#EADBCB;
  --ok-bg:#E1F0D6; --ok-tx:#2F6B1F; --warn-bg:#FFEFC7; --warn-tx:#8A5A00;
  --bad-bg:#F9DDD7; --bad-tx:#9B3B2B;
  --head:'Baloo 2','Trebuchet MS',system-ui,sans-serif; --body:'Nunito',system-ui,-apple-system,'Segoe UI',sans-serif;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--cream);color:var(--ink);font-family:var(--body);font-size:16px;line-height:1.55}
a{color:var(--coffee)}
h1,h2,h3{font-family:var(--head);line-height:1.15;margin:0 0 .4em;color:var(--coffee)}
h1{font-size:2rem} h2{font-size:1.45rem} h3{font-size:1.1rem}
:focus-visible{outline:3px solid var(--caramel);outline-offset:2px;border-radius:8px}
.wrap{max-width:1040px;margin:0 auto;padding:0 18px}
.nav{background:var(--card);border-bottom:2px solid var(--latte)}
.nav .wrap{display:flex;align-items:center;gap:14px;flex-wrap:wrap;padding-top:10px;padding-bottom:10px}
.logo{font-family:var(--head);font-weight:800;font-size:1.45rem;color:var(--coffee);text-decoration:none;margin-right:auto}
.logo b{color:var(--caramel)}
.nav a.link{text-decoration:none;font-weight:700;padding:6px 12px;border-radius:999px}
.nav a.link:hover{background:var(--latte)}
.who{color:var(--muted);font-size:.9rem}
main{padding:22px 0 70px}
.card{background:var(--card);border-radius:22px;padding:20px;border:2px solid var(--latte)}
.btn{display:inline-block;border:0;cursor:pointer;font:700 1rem var(--body);background:var(--caramel);color:#fff;
  padding:12px 22px;border-radius:999px;text-decoration:none;text-align:center}
.btn:hover{background:#B87C4C}
.btn.alt{background:var(--latte);color:var(--coffee)} .btn.alt:hover{background:#EBD5C0}
.btn.coffee{background:var(--coffee)} .btn.coffee:hover{background:#5C3F2C}
.btn.danger{background:var(--bad-bg);color:var(--bad-tx)} .btn.danger:hover{background:#F2C9C0}
.btn.sm{padding:7px 14px;font-size:.9rem}
.btn[disabled]{background:var(--line);color:var(--muted);cursor:not-allowed}
.btn.block{display:block;width:100%}
input,select{font:600 1rem var(--body);padding:11px 14px;border-radius:14px;border:2px solid var(--line);background:#fff;color:var(--ink);width:100%}
input:focus,select:focus{border-color:var(--caramel);outline:none}
label.f{display:block;font-weight:700;margin:14px 0 6px}
.flash{padding:12px 16px;border-radius:16px;margin:0 0 14px;font-weight:700}
.flash.ok{background:var(--ok-bg);color:var(--ok-tx)} .flash.err{background:var(--bad-bg);color:var(--bad-tx)}
.badge{display:inline-block;padding:4px 12px;border-radius:999px;font-weight:800;font-size:.85rem}
.badge.making{background:var(--warn-bg);color:var(--warn-tx)} .badge.ready{background:var(--ok-bg);color:var(--ok-tx)}
.badge.pending{background:var(--bad-bg);color:var(--bad-tx)} .badge.done{background:var(--latte);color:var(--coffee)}
.badge.stok-ok{background:var(--ok-bg);color:var(--ok-tx)} .badge.stok-low{background:var(--warn-bg);color:var(--warn-tx)}
.badge.stok-no{background:var(--bad-bg);color:var(--bad-tx)}
.muted{color:var(--muted)}

/* banner siap diambil */
.ready-banner{background:var(--caramel);color:#fff;border-radius:22px;padding:16px 20px;margin:0 0 18px;
  display:flex;gap:14px;align-items:center;border:3px solid var(--coffee);animation:ring 1.6s ease-in-out infinite}
.ready-banner .bell{font-size:2.4rem}
.ready-banner strong{font-family:var(--head);font-size:1.3rem;display:block}
.ready-banner a{color:#fff;font-weight:800}
@keyframes ring{0%,100%{transform:rotate(0)}10%{transform:rotate(-1.2deg)}20%{transform:rotate(1.2deg)}30%{transform:rotate(0)}}

/* hero */
.hero{background:var(--latte);border-radius:28px;padding:24px;display:flex;align-items:center;gap:18px;margin-bottom:22px}
.hero h1{font-size:2.1rem;margin-bottom:.2em}
.hero p{margin:0;color:var(--coffee);font-weight:600}
.hero svg{flex:0 0 130px;width:130px;height:auto}
.hero .tag{display:inline-block;background:var(--card);border-radius:999px;padding:5px 14px;font-weight:800;color:var(--caramel);margin-top:10px}

/* outlet */
.outlets{display:flex;gap:10px;overflow-x:auto;padding:4px 2px 12px;margin-bottom:6px;scroll-snap-type:x proximity}
.outlet{flex:0 0 auto;scroll-snap-align:start;text-decoration:none;color:var(--ink);background:var(--card);
  border:2px solid var(--latte);border-radius:20px;padding:12px 16px;min-width:172px}
.outlet .em{font-size:1.6rem}
.outlet b{display:block;font-family:var(--head);font-size:1.05rem;color:var(--coffee)}
.outlet span{color:var(--muted);font-size:.9rem}
.outlet.on{border-color:var(--caramel);background:var(--foam);box-shadow:0 4px 0 var(--caramel)}
.here{font-weight:700;margin:0 0 18px}

/* menu */
.chips{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 14px}
.chips a{background:var(--card);border:2px solid var(--latte);border-radius:999px;padding:6px 16px;font-weight:800;text-decoration:none}
.chips a:hover{background:var(--latte)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:16px;margin-bottom:28px}
.dish{display:flex;flex-direction:column;gap:6px;text-align:center}
.dish .pic{font-size:4.2rem;line-height:1;background:var(--foam);border-radius:50%;width:112px;height:112px;
  display:grid;place-items:center;margin:2px auto 6px}
.dish.out .pic{filter:grayscale(1);opacity:.55}
.dish h3{margin:0}
.dish .price{font-weight:800;color:var(--caramel);font-size:1.1rem}
.dish .act{margin-top:auto;padding-top:8px}

/* form pesan */
.order{display:grid;grid-template-columns:260px 1fr;gap:22px}
.order .big{font-size:7rem;text-align:center;background:var(--foam);border-radius:26px;padding:20px 0;line-height:1.1}
.opt{border:0;padding:0;margin:0 0 14px}
.opt legend{font-weight:800;margin-bottom:6px;color:var(--coffee)}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pills label{cursor:pointer}
.pills input{position:absolute;opacity:0;width:1px;height:1px}
.pills span{display:inline-block;padding:9px 18px;border-radius:999px;border:2px solid var(--line);font-weight:800;background:#fff}
.pills input:checked + span{background:var(--coffee);border-color:var(--coffee);color:#fff}
.pills input:focus-visible + span{outline:3px solid var(--caramel);outline-offset:2px}
.qty{display:flex;align-items:center;gap:10px}
.qty button{width:42px;height:42px;border-radius:50%;border:2px solid var(--line);background:#fff;font:800 1.3rem var(--body);cursor:pointer;color:var(--coffee)}
.qty input{width:70px;text-align:center}
.totalbar{display:flex;justify-content:space-between;align-items:center;background:var(--foam);border-radius:18px;padding:14px 18px;margin:16px 0}
.totalbar b{font-family:var(--head);font-size:1.6rem;color:var(--coffee)}

/* pembayaran */
.pay{display:grid;grid-template-columns:1fr 1fr;gap:22px;align-items:start}
.qrbox{text-align:center}
.qrbox img{width:100%;max-width:290px;border-radius:18px;border:3px solid var(--latte);padding:6px;background:#fff}
.rows{list-style:none;padding:0;margin:0}
.rows li{display:flex;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:2px dashed var(--latte)}
.rows li:last-child{border-bottom:0}

/* e-ticket */
.tickets{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:24px}
.ticket{background:var(--card);border-radius:24px;position:relative;box-shadow:0 10px 22px -14px rgba(111,78,55,.55)}
.ticket .top{background:var(--coffee);color:#fff;border-radius:24px 24px 0 0;padding:14px 20px;display:flex;justify-content:space-between;gap:10px;align-items:center}
.ticket .top b{font-family:var(--head);font-size:1.1rem;display:block;line-height:1.2}
.ticket .top small{opacity:.85}
.ticket .mid{padding:18px 20px 16px}
.queue{text-align:center}
.queue small{color:var(--muted);font-weight:700}
.queue .no{font-family:var(--head);font-weight:800;font-size:3.4rem;line-height:1;color:var(--caramel);letter-spacing:.04em}
.ticket ul{margin:12px 0 0;padding-left:18px}
.cut{border-top:3px dashed var(--latte);position:relative;margin:0 14px}
.cut::before,.cut::after{content:"";position:absolute;top:-15px;width:27px;height:27px;border-radius:50%;background:var(--cream)}
.cut::before{left:-27px} .cut::after{right:-27px}
.ticket .stub{padding:14px 20px 18px;display:flex;justify-content:space-between;align-items:center;gap:12px}
.ticket .stub img{width:96px;height:96px;border-radius:10px}
.code{font-family:var(--head);font-weight:700;font-size:1.25rem;color:var(--coffee);letter-spacing:.05em}
.ticket.is-ready{outline:4px solid var(--caramel);outline-offset:3px}

/* admin */
.stats{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:16px}
.stats a{text-decoration:none;background:var(--card);border:2px solid var(--latte);border-radius:18px;padding:8px 16px;font-weight:800;color:var(--ink)}
.stats a.on{border-color:var(--caramel);background:var(--foam)}
.agrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}
.ord .hd{display:flex;justify-content:space-between;gap:8px;align-items:flex-start}
.ord .acts{display:flex;gap:8px;flex-wrap:wrap;margin-top:12px}
.mrow{display:grid;grid-template-columns:70px 1.6fr 1fr 1fr 90px auto;gap:8px;align-items:end;padding:12px 0;border-bottom:2px dashed var(--latte)}
.mrow label{font-size:.8rem;font-weight:700;color:var(--muted)}
.mrow .btns{display:flex;gap:6px}

.auth{max-width:430px;margin:20px auto}
.auth .face{text-align:center;font-size:3.4rem}
.demo{background:var(--foam);border-radius:16px;padding:12px 16px;margin-top:16px;font-size:.92rem}

@media (max-width:760px){
  h1{font-size:1.65rem}
  .hero{flex-direction:column-reverse;text-align:center;padding:20px}
  .hero svg{width:110px;flex-basis:auto}
  .order,.pay{grid-template-columns:1fr}
  .order .big{font-size:5rem}
  .mrow{grid-template-columns:1fr 1fr}
  .mrow .btns{grid-column:1/-1}
}
@media (prefers-reduced-motion:reduce){.ready-banner{animation:none}}
</style>
</head>
<body>
<header class="nav"><div class="wrap">
  <a class="logo" href="{{ url_for('index') if user and user.role=='customer' else url_for('admin_orders') if user else url_for('login') }}">☕ Kopi<b>Pass</b>.id</a>
  {% if user %}
    {% if user.role == 'admin' %}
      <a class="link" href="{{ url_for('admin_orders') }}">Pesanan Masuk</a>
      <a class="link" href="{{ url_for('admin_menu') }}">Menu &amp; Stok</a>
    {% else %}
      <a class="link" href="{{ url_for('index') }}">Beranda</a>
      <a class="link" href="{{ url_for('my_orders') }}">Pesanan Saya</a>
    {% endif %}
    <span class="who">{{ user.name }}</span>
    <a class="link" href="{{ url_for('logout') }}">Keluar</a>
  {% endif %}
</div></header>
<main><div class="wrap">
  {% if ready_orders %}
  <div class="ready-banner" role="alert">
    <div class="bell">🔔</div>
    <div>
      <strong>Pesananmu siap diambil di kasir!</strong>
      {% for r in ready_orders %}Antrean {{ r.queue_no }} di {{ r.brand }} {{ r.branch }}{% if not loop.last %}; {% endif %}{% endfor %}.
      <a href="{{ url_for('my_orders') }}">Lihat e-ticket</a>
    </div>
  </div>
  {% endif %}
  {% for cat, msg in get_flashed_messages(with_categories=true) %}
    <div class="flash {{ cat }}">{{ msg }}</div>
  {% endfor %}
  {% block content %}{% endblock %}
</div></main>
{% if user and user.role == 'customer' %}
<script>
(function(){
  var last=null;
  function poll(){
    fetch("{{ url_for('api_status') }}",{credentials:"same-origin"}).then(function(r){return r.json()}).then(function(d){
      if(last!==null && d.sig!==last){location.reload();}
      last=d.sig;
    }).catch(function(){});
  }
  poll(); setInterval(poll,10000);
})();
</script>
{% endif %}
</body></html>"""

LOGIN = """{% extends 'base.html' %}
{% block title %}Masuk{% endblock %}
{% block content %}
<div class="auth card">
  <div class="face">☕</div>
  <h1 style="text-align:center">Masuk ke KopiPass.id</h1>
  <p class="muted" style="text-align:center;margin-top:0">Pesan kopi tanpa antre, ambil pakai e-ticket.</p>
  <form method="post">
    <label class="f" for="email">Email</label>
    <input id="email" name="email" type="email" required autocomplete="email">
    <label class="f" for="password">Kata sandi</label>
    <input id="password" name="password" type="password" required autocomplete="current-password">
    <div style="height:18px"></div>
    <button class="btn block" type="submit">Masuk</button>
  </form>
  <p style="text-align:center">Belum punya akun? <a href="{{ url_for('register') }}">Daftar dulu</a></p>
  </div>
{% endblock %}"""

REGISTER = """{% extends 'base.html' %}
{% block title %}Daftar{% endblock %}
{% block content %}
<div class="auth card">
  <div class="face">🥐</div>
  <h1 style="text-align:center">Buat akun KopiPass.id</h1>
  <form method="post">
    <label class="f" for="name">Nama</label>
    <input id="name" name="name" required autocomplete="name">
    <label class="f" for="email">Email</label>
    <input id="email" name="email" type="email" required autocomplete="email">
    <label class="f" for="password">Kata sandi (minimal 6 karakter)</label>
    <input id="password" name="password" type="password" minlength="6" required autocomplete="new-password">
    <div style="height:18px"></div>
    <button class="btn block" type="submit">Daftar dan mulai pesan</button>
  </form>
  <p style="text-align:center">Sudah punya akun? <a href="{{ url_for('login') }}">Masuk</a></p>
</div>
{% endblock %}"""

INDEX = """{% extends 'base.html' %}
{% block title %}Beranda{% endblock %}
{% block content %}
<section class="hero">
  <div>
    <h1>KopiPass.id - Pesan Kopi Tanpa Antre</h1>
    <p>Pilih outlet, bayar pakai QRIS, lalu tunjukkan e-ticket di kasir. Tidak perlu antre dan tidak perlu struk kertas.</p>
    <span class="tag">Ambil mandiri, tinggal tunjuk e-ticket</span>
  </div>
  <svg viewBox="0 0 140 140" aria-hidden="true">
    <path d="M52 22c-8 8 8 14 0 24M70 18c-8 8 8 14 0 24M88 22c-8 8 8 14 0 24" fill="none" stroke="#C68B59" stroke-width="5" stroke-linecap="round"/>
    <path d="M24 56h84v32c0 22-16 38-42 38S24 110 24 88z" fill="#fff" stroke="#6F4E37" stroke-width="5"/>
    <path d="M108 66h8c10 0 16 6 16 15s-6 15-16 15h-12" fill="none" stroke="#6F4E37" stroke-width="5" stroke-linecap="round"/>
    <path d="M28 64h76v14H28z" fill="#C68B59" opacity=".35"/>
    <circle cx="48" cy="90" r="4.5" fill="#6F4E37"/><circle cx="84" cy="90" r="4.5" fill="#6F4E37"/>
    <ellipse cx="38" cy="102" rx="7" ry="4" fill="#F4B9A8"/><ellipse cx="94" cy="102" rx="7" ry="4" fill="#F4B9A8"/>
    <path d="M58 100q8 9 16 0" fill="none" stroke="#6F4E37" stroke-width="4" stroke-linecap="round"/>
  </svg>
</section>

<h2>Pilih outlet</h2>
<div class="outlets">
  {% for o in outlets %}
  <a class="outlet {{ 'on' if o.id == outlet.id }}" href="{{ url_for('index', outlet=o.id) }}" {% if o.id == outlet.id %}aria-current="true"{% endif %}>
    <span class="em">{{ o.emoji }}</span>
    <b>{{ o.brand }}</b>
    <span>{{ o.branch }}</span>
  </a>
  {% endfor %}
</div>
<p class="here">Kamu memesan di <b>{{ outlet.brand }} - {{ outlet.branch }}</b>.</p>

<div class="chips">
  {% for cat in grouped %}<a href="#{{ cat|replace(' ','-') }}">{{ cat }}</a>{% endfor %}
</div>

{% for cat, dishes in grouped.items() %}
<h2 id="{{ cat|replace(' ','-') }}">{{ cat }}</h2>
<div class="grid">
  {% for m in dishes %}
  <article class="card dish {{ 'out' if m.stock <= 0 }}">
    <div class="pic" aria-hidden="true">{{ m.emoji }}</div>
    <h3>{{ m.name }}</h3>
    <div class="price">{{ m.price|rupiah }}</div>
    <div>
      {% if m.stock <= 0 %}<span class="badge stok-no">Habis</span>
      {% elif m.stock <= 5 %}<span class="badge stok-low">Tersedia, sisa {{ m.stock }}</span>
      {% else %}<span class="badge stok-ok">Tersedia</span>{% endif %}
    </div>
    <div class="act">
      {% if m.stock > 0 %}<a class="btn block" href="{{ url_for('order_item', menu_id=m.id) }}">Pesan</a>
      {% else %}<button class="btn block" disabled>Stok habis</button>{% endif %}
    </div>
  </article>
  {% endfor %}
  {% if not dishes %}<p class="muted">Belum ada menu di kategori ini.</p>{% endif %}
</div>
{% endfor %}
{% endblock %}"""

ITEM = """{% extends 'base.html' %}
{% block title %}{{ item.name }}{% endblock %}
{% block content %}
<p><a href="{{ url_for('index') }}">&larr; Kembali ke menu</a></p>
<form method="post" class="order" id="f" data-price="{{ item.price }}" data-extra="{{ large_extra }}">
  <div>
    <div class="big" aria-hidden="true">{{ item.emoji }}</div>
    <p class="muted" style="text-align:center">Outlet: {{ outlet.brand }} - {{ outlet.branch }}<br>
      <a href="{{ url_for('index') }}">Ganti outlet</a></p>
  </div>
  <div class="card">
    <h1>{{ item.name }}</h1>
    <p class="muted" style="margin-top:0">{{ item.price|rupiah }}{% if not is_pastry %} untuk ukuran Regular{% endif %}. Stok tersedia: {{ item.stock }}.</p>

    {% if not is_pastry %}
    <fieldset class="opt"><legend>Ukuran</legend><div class="pills">
      <label><input type="radio" name="size" value="Regular" checked><span>Regular</span></label>
      <label><input type="radio" name="size" value="Large"><span>Large (+{{ large_extra|rupiah }})</span></label>
    </div></fieldset>
    <fieldset class="opt"><legend>Suhu</legend><div class="pills">
      <label><input type="radio" name="temp" value="Iced" checked><span>Iced 🧊</span></label>
      <label><input type="radio" name="temp" value="Hot"><span>Hot ♨️</span></label>
    </div></fieldset>
    <fieldset class="opt"><legend>Level gula</legend><div class="pills">
      <label><input type="radio" name="sugar" value="Normal" checked><span>Normal</span></label>
      <label><input type="radio" name="sugar" value="Less Sugar"><span>Less Sugar</span></label>
    </div></fieldset>
    {% endif %}

    <fieldset class="opt"><legend>Tipe pesanan</legend><div class="pills">
      <label><input type="radio" name="order_type" value="Pick Up" checked><span>Pick Up</span></label>
      <label><input type="radio" name="order_type" value="Dine In"><span>Dine In</span></label>
    </div></fieldset>

    <fieldset class="opt"><legend>Jumlah</legend>
      <div class="qty">
        <button type="button" id="minus" aria-label="Kurangi jumlah">-</button>
        <input type="number" id="qty" name="qty" value="1" min="1" max="{{ [item.stock, 10]|min }}" inputmode="numeric">
        <button type="button" id="plus" aria-label="Tambah jumlah">+</button>
      </div>
    </fieldset>

    <div class="totalbar"><span>Total bayar</span><b id="total">{{ item.price|rupiah }}</b></div>
    <button class="btn coffee block" type="submit">Lanjut ke pembayaran QRIS</button>
  </div>
</form>
<script>
(function(){
  var f=document.getElementById('f'), qty=document.getElementById('qty'), total=document.getElementById('total');
  var price=+f.dataset.price, extra=+f.dataset.extra, max=+qty.max;
  function fmt(n){return 'Rp'+n.toString().replace(/\\B(?=(\\d{3})+(?!\\d))/g,'.');}
  function calc(){
    var large=f.querySelector('input[name=size][value=Large]');
    var q=Math.min(max,Math.max(1,parseInt(qty.value)||1));
    total.textContent=fmt((price+(large&&large.checked?extra:0))*q);
  }
  document.getElementById('minus').onclick=function(){qty.value=Math.max(1,(parseInt(qty.value)||1)-1);calc();};
  document.getElementById('plus').onclick=function(){qty.value=Math.min(max,(parseInt(qty.value)||1)+1);calc();};
  f.addEventListener('change',calc); qty.addEventListener('input',calc); calc();
})();
</script>
{% endblock %}"""

PAY = """{% extends 'base.html' %}
{% block title %}Pembayaran{% endblock %}
{% block content %}
<h1>Bayar dengan QRIS</h1>
<div class="pay">
  <div class="card qrbox">
    <h3>Scan untuk membayar</h3>
    <img src="{{ qr }}" alt="QR Code pembayaran QRIS untuk pesanan {{ order.booking_code }}">
    <p class="muted">Ini simulasi QRIS untuk demo. Setelah "membayar", tekan tombol konfirmasi di bawah.</p>
    <div class="totalbar"><span>Total</span><b>{{ order.total|rupiah }}</b></div>
    <form method="post" action="{{ url_for('confirm_payment', order_id=order.id) }}">
      <button class="btn coffee block" type="submit">Konfirmasi Sudah Bayar</button>
    </form>
  </div>
  <div class="card">
    <h3>Rincian pesanan</h3>
    <ul class="rows">
      <li><span>Outlet</span><b>{{ order.brand }} - {{ order.branch }}</b></li>
      <li><span>Tipe pesanan</span><b>{{ order.order_type }}</b></li>
      <li><span>Kode booking</span><b>{{ order.booking_code }}</b></li>
      {% for it in items %}<li><span>{{ it|describe_item }}</span><b>{{ (it.unit_price * it.qty)|rupiah }}</b></li>{% endfor %}
    </ul>
    <form method="post" action="{{ url_for('cancel_order', order_id=order.id) }}" style="margin-top:14px">
      <button class="btn danger sm" type="submit">Batalkan pesanan</button>
    </form>
  </div>
</div>
{% endblock %}"""

ORDERS = """{% extends 'base.html' %}
{% block title %}Pesanan Saya{% endblock %}
{% block content %}
<h1>Pesanan Saya</h1>
{% if not orders %}
  <div class="card" style="text-align:center">
    <div style="font-size:3.5rem">🫗</div>
    <p>Belum ada pesanan. Pilih kopi pertamamu dulu.</p>
    <a class="btn" href="{{ url_for('index') }}">Lihat menu</a>
  </div>
{% endif %}
<div class="tickets">
{% for o in orders %}
  {% if o.status == STATUS_PENDING %}
  <div class="card">
    <span class="badge pending">Menunggu Pembayaran</span>
    <h3 style="margin-top:8px">{{ o.brand }} - {{ o.branch }}</h3>
    <ul>{% for it in items[o.id] %}<li>{{ it|describe_item }}</li>{% endfor %}</ul>
    <p><b>{{ o.total|rupiah }}</b></p>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn sm" href="{{ url_for('pay', order_id=o.id) }}">Lanjut bayar</a>
      <form method="post" action="{{ url_for('cancel_order', order_id=o.id) }}"><button class="btn danger sm" type="submit">Batalkan</button></form>
    </div>
  </div>
  {% else %}
  <article class="ticket {{ 'is-ready' if o.status == STATUS_READY }}">
    <div class="top">
      <div><b>{{ o.brand }}</b><small>{{ o.branch }} - {{ o.order_type }}</small></div>
      <span style="font-size:1.8rem">{{ o.emoji }}</span>
    </div>
    <div class="mid">
      <div class="queue"><small>Nomor antrean</small><div class="no">{{ o.queue_no }}</div></div>
      <div style="text-align:center;margin-top:10px">
        {% if o.status == STATUS_MAKING %}<span class="badge making">Sedang Dibuat</span>
        {% elif o.status == STATUS_READY %}<span class="badge ready">🔔 SIAP DIAMBIL DI KASIR</span>
        {% else %}<span class="badge done">Selesai</span>{% endif %}
      </div>
      <ul>{% for it in items[o.id] %}<li>{{ it|describe_item }}</li>{% endfor %}</ul>
    </div>
    <div class="cut"></div>
    <div class="stub">
      <div>
        <small class="muted">Kode booking</small>
        <div class="code">{{ o.booking_code }}</div>
        <small class="muted">{{ o.paid_at }}<br>Total {{ o.total|rupiah }}</small>
      </div>
      <img src="{{ qrs[o.id] }}" alt="QR e-ticket {{ o.booking_code }}">
    </div>
  </article>
  {% endif %}
{% endfor %}
</div>
{% endblock %}"""

ADMIN = """{% extends 'base.html' %}
{% block title %}Pesanan Masuk{% endblock %}
{% block content %}
<h1>Pesanan masuk</h1>
<div class="stats">
  <a href="{{ url_for('admin_orders') }}" class="{{ 'on' if not active }}">Semua</a>
  <a href="{{ url_for('admin_orders', status=STATUS_MAKING) }}" class="{{ 'on' if active == STATUS_MAKING }}">Sedang Dibuat ({{ counts[STATUS_MAKING] }})</a>
  <a href="{{ url_for('admin_orders', status=STATUS_READY) }}" class="{{ 'on' if active == STATUS_READY }}">Siap Diambil ({{ counts[STATUS_READY] }})</a>
  <a href="{{ url_for('admin_orders', status=STATUS_DONE) }}" class="{{ 'on' if active == STATUS_DONE }}">Selesai ({{ counts[STATUS_DONE] }})</a>
  <a href="{{ url_for('admin_orders', status=STATUS_PENDING) }}" class="{{ 'on' if active == STATUS_PENDING }}">Menunggu Pembayaran ({{ counts[STATUS_PENDING] }})</a>
</div>
{% if not orders %}<div class="card"><p>Belum ada pesanan di daftar ini.</p></div>{% endif %}
<div class="agrid">
{% for o in orders %}
  <div class="card ord">
    <div class="hd">
      <div>
        <h3 style="margin:0">{{ o.queue_no or 'Belum ada antrean' }}</h3>
        <small class="muted">{{ o.booking_code }} - {{ o.created_at }}</small>
      </div>
      {% if o.status == STATUS_MAKING %}<span class="badge making">Sedang Dibuat</span>
      {% elif o.status == STATUS_READY %}<span class="badge ready">Siap Diambil</span>
      {% elif o.status == STATUS_DONE %}<span class="badge done">Selesai</span>
      {% else %}<span class="badge pending">Menunggu Pembayaran</span>{% endif %}
    </div>
    <p style="margin:8px 0 0"><b>{{ o.customer }}</b> di {{ o.brand }} - {{ o.branch }} ({{ o.order_type }})</p>
    <ul style="margin:6px 0">{% for it in items[o.id] %}<li>{{ it|describe_item }}</li>{% endfor %}</ul>
    <b>{{ o.total|rupiah }}</b>
    <div class="acts">
      {% if o.status == STATUS_MAKING %}
      <form method="post" action="{{ url_for('admin_ready', order_id=o.id) }}"><button class="btn sm" type="submit">Selesaikan Pesanan</button></form>
      {% elif o.status == STATUS_READY %}
      <form method="post" action="{{ url_for('admin_done', order_id=o.id) }}"><button class="btn alt sm" type="submit">Sudah Diambil</button></form>
      {% endif %}
      <form method="post" action="{{ url_for('admin_delete_order', order_id=o.id) }}" onsubmit="return confirm('Hapus riwayat transaksi {{ o.booking_code }}?')">
        <button class="btn danger sm" type="submit">Hapus riwayat</button></form>
    </div>
  </div>
{% endfor %}
</div>
{% endblock %}"""

ADMIN_MENU = """{% extends 'base.html' %}
{% block title %}Menu &amp; Stok{% endblock %}
{% block content %}
<h1>Menu &amp; stok</h1>
<div class="card" style="margin-bottom:20px">
  <h3>Tambah menu baru</h3>
  <form method="post" action="{{ url_for('admin_menu_add') }}" class="mrow" style="border:0">
    <div><label>Emoji</label><input name="emoji" value="☕" maxlength="4"></div>
    <div><label>Nama menu</label><input name="name" required></div>
    <div><label>Kategori</label><select name="category">{% for c in categories %}<option>{{ c }}</option>{% endfor %}</select></div>
    <div><label>Harga (Rp)</label><input name="price" type="number" min="0" step="500" required></div>
    <div><label>Stok</label><input name="stock" type="number" min="0" required></div>
    <div class="btns"><button class="btn sm" type="submit">Tambah</button></div>
  </form>
</div>
<div class="card">
  <h3>Daftar menu</h3>
  {% for m in menu %}
  <div class="mrow">
    <form method="post" action="{{ url_for('admin_menu_edit', menu_id=m.id) }}" style="display:contents">
      <div><label>Emoji</label><input name="emoji" value="{{ m.emoji }}" maxlength="4"></div>
      <div><label>Nama menu</label><input name="name" value="{{ m.name }}" required></div>
      <div><label>Kategori</label><select name="category">{% for c in categories %}<option {{ 'selected' if c == m.category }}>{{ c }}</option>{% endfor %}</select></div>
      <div><label>Harga (Rp)</label><input name="price" type="number" min="0" step="500" value="{{ m.price }}" required></div>
      <div><label>Stok {% if m.stock <= 0 %}(Habis){% endif %}</label><input name="stock" type="number" min="0" value="{{ m.stock }}" required></div>
      <div class="btns"><button class="btn sm" type="submit">Simpan</button></div>
    </form>
    <form method="post" action="{{ url_for('admin_menu_delete', menu_id=m.id) }}" style="grid-column:1/-1;margin-top:-4px"
          onsubmit="return confirm('Hapus menu {{ m.name }} dari katalog?')">
      <button class="btn danger sm" type="submit">Hapus {{ m.name }}</button>
    </form>
  </div>
  {% endfor %}
</div>
{% endblock %}"""

ERROR = """{% extends 'base.html' %}
{% block title %}{{ code }}{% endblock %}
{% block content %}
<div class="auth card" style="text-align:center">
  <div class="face">🫗</div>
  <h1>{{ msg }}</h1>
  <a class="btn" href="{{ url_for('login') }}">Kembali ke beranda</a>
</div>
{% endblock %}"""

app.jinja_loader = DictLoader({
    "base.html": BASE, "login.html": LOGIN, "register.html": REGISTER, "index.html": INDEX,
    "item.html": ITEM, "pay.html": PAY, "orders.html": ORDERS, "admin.html": ADMIN,
    "admin_menu.html": ADMIN_MENU, "error.html": ERROR,
})

init_db()

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)

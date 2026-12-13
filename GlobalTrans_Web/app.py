import os
import re
import socket
from datetime import date, datetime
from functools import wraps
import pandas as pd
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
from markupsafe import Markup

import bidding
from chatbot import reply as chat_reply, suggestions as chat_suggestions, estimate_price, ZONE_NAME

app = Flask(__name__)
app.secret_key = "globaltrans_exhibition_secret_key"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.join(APP_DIR, "Datasets")

CSV_SCHEMAS = {
    "Login_Dataset.csv": ["user_id", "username", "password", "user_role", "acc_status"],
    "Admin_Dataset.csv": ["admin_id", "admin_fname", "admin_lname", "office_email", "office_contact", "clearance_lvl", "security_pin", "emergency_contact", "assigned_region"],
    "Employee_Dataset.csv": ["emp_id", "emp_fname", "emp_lname", "emp_address", "office_location", "department", "access_tier", "office_email", "office_contact"],
    "Customer_Dataset.csv": ["cust_id", "cust_fname", "cust_lname", "cust_address", "cust_contact", "cust_email", "credit_limit", "cust_joindate", "acc_status", "join_date"],
    "Contractor_Dataset.csv": ["contr_id", "contr_fname", "contr_lname", "contr_address", "contr_contact", "contr_email", "compliance_status"],
    "Shipment_Dataset.csv": ["shipm_id", "cust_id", "contr_id", "veh_id", "receiv_name", "receiv_contact", "goods_weight", "goods_type", "service_type", "pickup_loc", "pickup_date", "delivery_loc", "delivery_date", "comp_commission", "estim_cost", "contr_payput", "shipm_status", "shipm_verification", "verification_notes", "transit_notes"],
    "Fleet_Dataset.csv": ["veh_id", "contr_id", "veh_type", "max_capacity_kg", "allowed_goods_type", "veh_status", "curr_shipm_id"],
    "Bid_Dataset.csv": bidding.BID_COLUMNS,
    "Load_Plan_Dataset.csv": bidding.LOAD_COLUMNS,
}

FARES = {
    "CITY": 45.00,
    "ICTY": 85.00,
    "ISTT": 140.00,
    "INTL": 1500.00,
    "GENERAL": 1.00,
    "EXPRESS": 1.45,
    "FRAGILE": 1.20,
    "ELECTRONICS": 1.15,
    "PERISHABLE": 1.25,
    "HEAVY": 1.15,
    "PARCEL": 0.85,
}


def _fix_cols(df, cols):
    df = df.copy()
    for c in cols:
        if c not in df.columns:
            df[c] = None
    df = df[cols]
    # a column that is empty in the CSV is read as numbers; make it text-capable so IDs/notes can be written later
    for c in cols:
        if df[c].dtype != object and df[c].isna().all():
            df[c] = df[c].astype(object)
    return df


def load_all_datasets():
    os.makedirs(BASE_DIR, exist_ok=True)
    data = {}
    for fname, cols in CSV_SCHEMAS.items():
        key = fname.replace(".csv", "")
        csv_path = os.path.join(BASE_DIR, fname)
        if os.path.exists(csv_path):
            df = _fix_cols(pd.read_csv(csv_path), cols)
        else:
            df = pd.DataFrame(columns=cols)
            df.to_csv(csv_path, index=False)
        data[key] = df
    if bidding.settle(data):          # close any bidding whose time is up
        save_all_datasets(data)
    return data


def save_all_datasets(datasets):
    os.makedirs(BASE_DIR, exist_ok=True)
    for fname, cols in CSV_SCHEMAS.items():
        key = fname.replace(".csv", "")
        df_clean = _fix_cols(datasets[key], cols)
        datasets[key] = df_clean
        df_clean.to_csv(os.path.join(BASE_DIR, fname), index=False)


def next_id(df, col, prefix):
    if len(df) == 0 or col not in df.columns:
        return f"{prefix}-00001"
    nums = []
    for item in df[col].dropna().astype(str):
        parts = item.strip().split("-")
        if parts and parts[-1].isdigit():
            nums.append(int(parts[-1]))
    return f"{prefix}-{(max(nums) + 1) if nums else 1:05d}"


def calc_shipment(ship_df, p_list, d_list, weight, service, goods):
    if p_list[2].lower() != d_list[2].lower():
        zone = "INTL"
    elif p_list[1].lower() != d_list[1].lower():
        zone = "ISTT"
    elif p_list[0].lower() != d_list[0].lower():
        zone = "ICTY"
    else:
        zone = "CITY"

    if len(ship_df) == 0:
        seq = 1
    else:
        last = str(ship_df["shipm_id"].iloc[-1])
        try:
            seq = int(last.split("-")[-1]) + 1
        except ValueError:
            seq = len(ship_df) + 1

    shipm_id = f"SHP-{zone}-{seq:05d}"
    comm_rate = 0.20 if service == "EXPRESS" else 0.15
    payout = round(FARES[zone] * float(weight) * FARES[service] * FARES[goods], 2)
    comm_amt = round(payout * comm_rate, 2)
    estim_cost = round(payout + comm_amt, 2)
    return shipm_id, payout, comm_amt, estim_cost


def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def clean_val(v, fallback="-"):
    if v is None or pd.isna(v) or str(v).strip() in ("", "None", "nan"):
        return fallback
    return str(v)


def login_required(role=None):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if role and session.get("user_role") != role:
                flash("Unauthorized portal access.", "error")
                return redirect(url_for("login"))
            return f(*args, **kwargs)
        return wrapper
    return decorator




# -------------------- DISPLAY HELPERS (used by the templates) --------------------
STATUS_LABEL = {
    "[PENDING]": "Awaiting verification",
    "FLAGGED": "On hold",
    "MARKETPLACE": "Open for contractors",
    "BOOKED": "Contractor assigned",
    "PICKED_UP": "Picked up",
    "IN_TRANSIT": "In transit",
    "DELIVERED": "Delivered",
    "CANCELLED": "Cancelled",
}
# pending = needs someone to act, info = moving, ok = done, danger = stopped
STATUS_TONE = {
    "[PENDING]": "pending",
    "FLAGGED": "danger",
    "MARKETPLACE": "pending",
    "BOOKED": "info",
    "PICKED_UP": "info",
    "IN_TRANSIT": "info",
    "DELIVERED": "ok",
    "CANCELLED": "danger",
}
STEP_LABELS = ["Booked", "Verified", "Assigned", "Picked up", "In transit", "Delivered"]
STEPS_DONE = {"[PENDING]": 1, "FLAGGED": 1, "MARKETPLACE": 2, "BOOKED": 3, "PICKED_UP": 4, "IN_TRANSIT": 4, "DELIVERED": 6}
CLOSED = ("IN_TRANSIT", "DELIVERED", "CANCELLED")  # statuses a customer can no longer cancel


def norm_status(v):
    s = clean_val(v, "[PENDING]").strip().upper()
    return s or "[PENDING]"


def status_label(v):
    s = norm_status(v)
    return STATUS_LABEL.get(s, s.replace("_", " ").title())


def status_tone(v):
    return STATUS_TONE.get(norm_status(v), "neutral")


def stepper(r):
    """Six-step progress for a shipment row: done / current / blocked / todo."""
    st = norm_status(r.get("shipm_status"))
    done = STEPS_DONE.get(st, 0)
    cancelled = st == "CANCELLED"
    steps = []
    for i, label in enumerate(STEP_LABELS):
        if cancelled:
            state = "todo"
        elif i < done:
            state = "done"
        elif i == done:
            state = "blocked" if st == "FLAGGED" else "current"
        else:
            state = "todo"
        steps.append({"label": label, "state": state})
    if cancelled:
        now = "Cancelled"
    elif done >= len(STEP_LABELS):
        now = "Delivered"
    else:
        now = STEP_LABELS[done] if st != "FLAGGED" else "On hold"
    return {"steps": steps, "cancelled": cancelled, "now": now, "count": min(done + 1, len(STEP_LABELS))}


def inr(v, decimals=2):
    """Rs. 1,23,456.00 (Indian digit grouping)."""
    try:
        n = float(v)
        if pd.isna(n):
            raise ValueError
    except (TypeError, ValueError):
        return "-"
    whole, _, frac = f"{abs(n):.{decimals}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        whole = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head) + "," + tail
    return ("-" if n < 0 else "") + "Rs. " + whole + (("." + frac) if decimals else "")


def pretty_date(v, fallback="-"):
    s = clean_val(v, "")
    if not s:
        return fallback
    try:
        return datetime.strptime(s, "%d-%m-%Y").strftime("%d %b %Y").lstrip("0")
    except ValueError:
        return s


def person(me, prefix):
    """Display name for the signed-in user (falls back to their ID)."""
    name = f"{clean_val(me.get(prefix + '_fname'), '')} {clean_val(me.get(prefix + '_lname'), '')}".strip()
    return name or session.get("user_id", "")


def initials(name):
    parts = [p for p in str(name).split() if p]
    return ("".join(p[0] for p in parts[:2]) or "?").upper()


def city_of(loc):
    return clean_val(loc, "-").split(",")[0].strip()


def region_of(loc):
    parts = [p.strip() for p in clean_val(loc, "").split(",")]
    return ", ".join(parts[1:]) if len(parts) > 1 else ""


def barcode(code):
    """A decorative barcode drawn from the characters of the shipment ID (same ID, same bars)."""
    bits = "101" + "".join(f"{ord(c):08b}" for c in str(code)) + "101"
    x, bar, rects = 0, True, []
    for b in bits:
        w = 2 if b == "1" else 1
        if bar:
            rects.append(f'<rect x="{x}" y="0" width="{w}" height="10"/>')
        x += w
        bar = not bar
    return Markup(f'<svg class="barcode" viewBox="0 0 {x} 10" preserveAspectRatio="none" aria-hidden="true" fill="currentColor">{"".join(rects)}</svg>')


app.jinja_env.filters.update(inr=inr, pretty_date=pretty_date, status_label=status_label, status_tone=status_tone,
                             city=city_of, region=region_of, clean=clean_val, initials=initials)
app.jinja_env.globals.update(barcode=barcode, stepper=stepper, norm_status=norm_status, CLOSED=CLOSED)


@app.context_processor
def inject_globals():
    return {"clean_val": clean_val, "STATUS_LABEL": STATUS_LABEL, "STATUS_TONE": STATUS_TONE}


def greeting_word():
    h = datetime.now().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 17 else "Good evening"


def own_dashboard():
    return redirect(url_for(f"{session['user_role']}_dashboard"))


def status_counts(df):
    counts = {}
    for s in df["shipm_status"]:
        k = norm_status(s)
        counts[k] = counts.get(k, 0) + 1
    return counts


# -------------------- PUBLIC PAGES --------------------
DEMO_ACCOUNTS = [
    {"role": "customer", "label": "Customer", "user": "meera.patil@example.com", "pwd": "cust123"},
    {"role": "employee", "label": "Employee", "user": "ananya.joshi@globaltrans.in", "pwd": "emp123"},
    {"role": "contractor", "label": "Contractor", "user": "rajesh.fleet@example.com", "pwd": "contr123"},
    {"role": "admin", "label": "Admin", "user": "parthppawar08@gmail.com", "pwd": "parth123"},
]


@app.route("/", methods=["GET", "POST"])
def login():
    datasets = load_all_datasets()
    if request.method == "POST":
        role = request.form.get("role", "").strip().lower()
        uname = request.form.get("username", "").strip()
        pwd = request.form.get("password", "").strip()
        users = datasets["Login_Dataset"]

        hit = users[
            (users["username"].astype(str).str.strip().str.lower() == uname.lower())
            & (users["password"].astype(str).str.strip() == pwd)
            & (users["user_role"].astype(str).str.strip().str.lower() == role)
        ]
        if hit.empty:
            flash("Invalid credentials or selected portal role.", "error")
        else:
            row = hit.iloc[0]
            if str(row.get("acc_status", "active")).strip().lower() != "active":
                flash("Account is currently inactive.", "error")
            else:
                session.clear()
                session["user_id"] = str(row["user_id"]).strip()
                session["user_role"] = role
                session["username"] = str(row["username"]).strip()
                return redirect(url_for(f"{role}_dashboard"))
    elif session.get("user_id") and session.get("user_role"):
        return own_dashboard()

    return render_template("login.html", lan_ip=get_lan_ip(), demo=DEMO_ACCOUNTS,
                           role=request.form.get("role", "customer"))


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z .'\-]{0,39}$")


def create_account(datasets, role, f):
    """Add a customer or contractor (plus login) from sign-up data `f`. Returns the new user id."""
    login_df = datasets["Login_Dataset"]
    t = date.today().strftime("%d-%m-%Y")
    if role == "customer":
        uid = next_id(login_df, "user_id", "CUST")
        row = {"cust_id": uid, "cust_fname": f["fname"], "cust_lname": f["lname"], "cust_address": f["address"],
               "cust_contact": f["contact"], "cust_email": f["email"], "credit_limit": 50000,
               "cust_joindate": t, "acc_status": "active", "join_date": t}
        datasets["Customer_Dataset"] = pd.concat([datasets["Customer_Dataset"], pd.DataFrame([row], columns=CSV_SCHEMAS["Customer_Dataset.csv"])], ignore_index=True)
    else:
        uid = next_id(login_df, "user_id", "CONTR")
        row = {"contr_id": uid, "contr_fname": f["fname"], "contr_lname": f["lname"], "contr_address": f["address"],
               "contr_contact": f["contact"], "contr_email": f["email"], "compliance_status": "PENDING"}
        datasets["Contractor_Dataset"] = pd.concat([datasets["Contractor_Dataset"], pd.DataFrame([row], columns=CSV_SCHEMAS["Contractor_Dataset.csv"])], ignore_index=True)
        if f.get("veh_capacity"):
            fleet = datasets["Fleet_Dataset"]
            vrow = {"veh_id": next_id(fleet, "veh_id", "VEH"), "contr_id": uid, "veh_type": f["veh_type"],
                    "max_capacity_kg": f["veh_capacity"], "allowed_goods_type": f["veh_goods"],
                    "veh_status": "AVAILABLE", "curr_shipm_id": None}
            datasets["Fleet_Dataset"] = pd.concat([fleet, pd.DataFrame([vrow], columns=CSV_SCHEMAS["Fleet_Dataset.csv"])], ignore_index=True)
    lrow = {"user_id": uid, "username": f["email"], "password": f["password"], "user_role": role, "acc_status": "active"}
    datasets["Login_Dataset"] = pd.concat([login_df, pd.DataFrame([lrow], columns=CSV_SCHEMAS["Login_Dataset.csv"])], ignore_index=True)
    return uid


@app.route("/signup", methods=["GET", "POST"])
def signup():
    datasets = load_all_datasets()
    form = request.form if request.method == "POST" else {}
    errors = {}
    if request.method == "POST":
        role = form.get("role", "customer").strip().lower()
        role = role if role in ("customer", "contractor") else "customer"
        f = {k: form.get(k, "").strip() for k in ("fname", "lname", "email", "contact", "address", "password")}
        f["email"] = f["email"].lower()
        digits = re.sub(r"\D", "", f["contact"])
        if not NAME_RE.match(f["fname"]): errors["fname"] = "Enter your first name (letters only)."
        if not NAME_RE.match(f["lname"]): errors["lname"] = "Enter your last name (letters only)."
        if not EMAIL_RE.match(f["email"]): errors["email"] = "Enter a valid email address, like name@example.com."
        elif (datasets["Login_Dataset"]["username"].astype(str).str.strip().str.lower() == f["email"]).any():
            errors["email"] = "This email already has an account. Sign in instead."
        if not (10 <= len(digits) <= 13): errors["contact"] = "Enter a phone number with 10 to 13 digits."
        else: f["contact"] = f["contact"] if f["contact"].startswith("+") else digits[-10:]
        if len(f["address"]) < 8: errors["address"] = "Enter your full address (street, city and state)."
        if len(f["password"]) < 6: errors["password"] = "Use at least 6 characters."
        elif f["password"] != form.get("password2", ""): errors["password2"] = "The two passwords don't match."
        if not form.get("terms"): errors["terms"] = "Tick the box to continue."
        f["veh_capacity"] = None
        if role == "contractor" and form.get("veh_capacity", "").strip():
            try:
                cap = float(form.get("veh_capacity"))
                if cap <= 0: raise ValueError
                f["veh_capacity"] = cap
                f["veh_type"] = (form.get("veh_type", "TRUCK").strip().upper().replace(" ", "_") or "TRUCK")[:30]
                f["veh_goods"] = form.get("veh_goods", "GENERAL").upper()
            except ValueError:
                errors["veh_capacity"] = "Enter the capacity in kg, above 0. Leave blank to add vehicles later."
        if not errors:
            uid = create_account(datasets, role, f)
            save_all_datasets(datasets)
            session.clear()
            session["user_id"], session["user_role"], session["username"] = uid, role, f["email"]
            if role == "contractor":
                flash(f"Welcome, {f['fname']}. Your account {uid} is created. An employee must approve your compliance status before you can accept or bid on jobs.", "ok")
            else:
                flash(f"Welcome, {f['fname']}. Your account {uid} is ready. You can book your first shipment now.", "ok")
            return redirect(url_for(f"{role}_dashboard"))
        flash("Some details need fixing. See the marked fields.", "error")
    elif session.get("user_id") and session.get("user_role"):
        return own_dashboard()
    return render_template("signup.html", form=form, errors=errors, role=(form.get("role") or request.args.get("role") or "customer"),
                           goods_types=[g for g in FARES if g not in ("CITY", "ICTY", "ISTT", "INTL", "EXPRESS")])


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/track")
def track_public():
    datasets = load_all_datasets()
    ship_df = datasets["Shipment_Dataset"]
    sid = request.args.get("shipm_id", "").strip().upper()
    record = None
    if sid:
        m = ship_df[ship_df["shipm_id"].astype(str).str.strip().str.upper() == sid]
        if not m.empty:
            record = m.iloc[-1].to_dict()
        else:
            flash(f"No shipment found with ID {sid}. Check the ID and try again.", "error")

    recent_ids = ship_df["shipm_id"].dropna().astype(str).tail(8).tolist()[::-1]
    plan = bidding.plan_for(datasets, record) if record else []
    return render_template("track.html", sid=sid, record=record, recent_ids=recent_ids, plan=plan)


# -------------------- CUSTOMER PORTAL --------------------
@app.route("/customer", methods=["GET", "POST"])
@login_required("customer")
def customer_dashboard():
    datasets = load_all_datasets()
    ship_df = datasets["Shipment_Dataset"]
    uid = session["user_id"]

    if request.method == "POST":
        action = request.form.get("action")
        if action == "book":
            service = request.form.get("service_type", "GENERAL").upper()
            goods = request.form.get("goods_type", "GENERAL").upper()
            r_name = request.form.get("receiv_name", "").strip()
            r_cont = request.form.get("receiv_contact", "").strip()
            p_loc = request.form.get("pickup_loc", "").strip()
            d_loc = request.form.get("delivery_loc", "").strip()
            p_date = request.form.get("pickup_date", "").strip()
            try:
                weight = float(request.form.get("goods_weight", 1))
                dt_fmt = datetime.strptime(p_date, "%Y-%m-%d").strftime("%d-%m-%Y")
            except ValueError:
                weight, dt_fmt = 0, None

            p_list = [x.strip() for x in p_loc.split(",")]
            d_list = [x.strip() for x in d_loc.split(",")]
            if (len(p_list) != 3 or len(d_list) != 3 or not all(p_list) or not all(d_list)
                    or not (r_cont.isdigit() and len(r_cont) == 10) or weight <= 0 or not dt_fmt
                    or service not in ("GENERAL", "EXPRESS") or goods not in FARES or not r_name):
                flash("Check the form: locations need City, State, Country, the contact needs 10 digits, and the weight must be above 0.", "error")
            else:
                shipm_id, payout, comm_amt, estim_cost = calc_shipment(ship_df, p_list, d_list, weight, service, goods)
                rec = {
                    "shipm_id": shipm_id,
                    "cust_id": uid,
                    "contr_id": None,
                    "veh_id": None,
                    "receiv_name": r_name,
                    "receiv_contact": r_cont,
                    "goods_weight": weight,
                    "goods_type": goods,
                    "service_type": service,
                    "pickup_loc": ", ".join(p_list),
                    "pickup_date": dt_fmt,
                    "delivery_loc": ", ".join(d_list),
                    "delivery_date": None,
                    "comp_commission": comm_amt,
                    "estim_cost": estim_cost,
                    "contr_payput": payout,
                    "shipm_status": "[PENDING]",
                    "shipm_verification": "NV",
                    "verification_notes": None,
                    "transit_notes": f"Booked via Web at {datetime.now().strftime('%d-%m-%Y %H:%M')}",
                }
                datasets["Shipment_Dataset"] = pd.concat(
                    [ship_df, pd.DataFrame([rec], columns=CSV_SCHEMAS["Shipment_Dataset.csv"])],
                    ignore_index=True,
                )
                save_all_datasets(datasets)
                flash(f"Shipment {shipm_id} booked. Estimated cost: {inr(estim_cost)}.", "ok")
        elif action == "cancel":
            sid = request.form.get("shipm_id", "").strip().upper()
            mask = (ship_df["shipm_id"].astype(str).str.upper() == sid) & (ship_df["cust_id"].astype(str) == uid)
            if mask.any():
                idx = ship_df[mask].index[-1]
                st = str(ship_df.loc[idx, "shipm_status"]).upper()
                if st not in CLOSED:
                    est = pd.to_numeric(ship_df.loc[idx, "estim_cost"], errors="coerce")
                    fee = round(float(est if pd.notna(est) else 0) * 0.10, 2)
                    ship_df.loc[idx, "shipm_status"] = "CANCELLED"
                    ship_df.loc[idx, "transit_notes"] = f"Cancelled via Web (Fee: Rs. {fee:.2f})"
                    bidding.release_vehicles(datasets, sid)
                    save_all_datasets(datasets)
                    flash(f"Shipment {sid} cancelled. Cancellation fee: {inr(fee)}.", "ok")
                else:
                    flash(f"{sid} is {st.replace('_', ' ').title()} and can no longer be cancelled.", "error")
            else:
                flash(f"Shipment {sid} was not found on your account.", "error")
        return redirect(url_for("customer_dashboard") + "#shipments")

    me = datasets["Customer_Dataset"]
    me = me[me["cust_id"].astype(str).str.strip() == uid]
    me = me.iloc[0].to_dict() if not me.empty else {}
    mine_df = datasets["Shipment_Dataset"][datasets["Shipment_Dataset"]["cust_id"].astype(str).str.strip() == uid]
    mine = mine_df.to_dict(orient="records")[::-1]

    open_df = mine_df[~mine_df["shipm_status"].astype(str).str.upper().isin(["DELIVERED", "CANCELLED"])]
    in_use = pd.to_numeric(open_df["estim_cost"], errors="coerce").fillna(0).sum()
    try:
        limit = float(me.get("credit_limit", 0))
    except (TypeError, ValueError):
        limit = 0.0
    bids_info = {}
    for r in mine:
        if bidding.is_open_job(r):
            sm = bidding.summary(datasets, r)
            if sm:
                bids_info[r["shipm_id"]] = sm
    stats = {
        "active": len(open_df),
        "moving": int(mine_df["shipm_status"].astype(str).str.upper().isin(["PICKED_UP", "IN_TRANSIT"]).sum()),
        "delivered": int((mine_df["shipm_status"].astype(str).str.upper() == "DELIVERED").sum()),
        "cancelled": int((mine_df["shipm_status"].astype(str).str.upper() == "CANCELLED").sum()),
        "limit": limit,
        "in_use": float(in_use),
        "left": limit - float(in_use),
        "used_pct": min(100, round(float(in_use) / limit * 100)) if limit else 0,
    }
    return render_template(
        "customer.html", mine=mine, me=me, stats=stats, bids_info=bids_info, who=person(me, "cust"), hello=greeting_word(),
        first_name=clean_val(me.get("cust_fname"), "there"),
        today_iso=date.today().isoformat(),
        default_date=date.fromordinal(date.today().toordinal() + 1).isoformat(),
        goods_types=[g for g in FARES if g not in ("CITY", "ICTY", "ISTT", "INTL", "GENERAL", "EXPRESS")],
        express_rate=FARES["EXPRESS"],
    )


# ---- customer chat assistant + live price estimate (JSON, customer only) ----
def _customer_json_guard():
    if session.get("user_role") != "customer" or "user_id" not in session:
        return jsonify(error="Please sign in as a customer to use the assistant."), 401
    return None


@app.route("/api/chat", methods=["POST"])
def api_chat():
    denied = _customer_json_guard()
    if denied:
        return denied
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("message", "")).strip()[:300]
    if not text:
        return jsonify(error="Type a message first."), 400
    state = dict(session.get("chat") or {})
    state["web"] = True
    try:
        answer = chat_reply(text, load_all_datasets(), session["user_id"], FARES, state)
    except Exception:  # never show a stack trace to a customer
        app.logger.exception("chatbot failed")
        state.pop("quote", None)
        answer = "Sorry, something went wrong on my side. Please try again."
    session["chat"] = state
    return jsonify(reply=answer, chips=chat_suggestions(state))


@app.route("/api/chat/reset", methods=["POST"])
def api_chat_reset():
    denied = _customer_json_guard()
    if denied:
        return denied
    session.pop("chat", None)
    return jsonify(ok=True, chips=chat_suggestions({}))


@app.route("/api/quote")
def api_quote():
    denied = _customer_json_guard()
    if denied:
        return denied
    p = [x.strip() for x in request.args.get("pickup", "").split(",")]
    d = [x.strip() for x in request.args.get("delivery", "").split(",")]
    service = request.args.get("service", "GENERAL").upper()
    goods = request.args.get("goods", "GENERAL").upper()
    try:
        weight = float(request.args.get("weight", ""))
    except ValueError:
        weight = 0
    if len(p) != 3 or len(d) != 3 or not all(p) or not all(d) or weight <= 0 or service not in ("GENERAL", "EXPRESS") or goods not in FARES:
        return jsonify(ok=False)
    zone, cost = estimate_price(p, d, weight, service, goods, FARES)
    return jsonify(ok=True, zone=zone, zone_name=ZONE_NAME[zone], cost=cost, cost_text=inr(cost), fee_text=inr(cost * 0.10))


# -------------------- EMPLOYEE PORTAL --------------------
@app.route("/employee", methods=["GET", "POST"])
@login_required("employee")
def employee_dashboard():
    datasets = load_all_datasets()
    ship_df = datasets["Shipment_Dataset"]
    contr_df = datasets["Contractor_Dataset"]
    uid = session["user_id"]

    if request.method == "POST":
        action = request.form.get("action")
        if action == "approve_ship":
            sid = request.form.get("shipm_id", "").upper()
            mask = ship_df["shipm_id"].astype(str).str.upper() == sid
            if mask.any() and str(ship_df.loc[ship_df[mask].index[-1], "shipm_status"]).upper() == "CANCELLED":
                flash(f"{sid} was cancelled by the customer, so it can't be verified.", "error")
            elif mask.any():
                idx = ship_df[mask].index[-1]
                ship_df.loc[idx, "shipm_verification"] = "VERIFIED"
                ship_df.loc[idx, "shipm_status"] = "MARKETPLACE"
                ship_df.loc[idx, "verification_notes"] = f"Approved by {uid}"
                save_all_datasets(datasets)
                flash(f"Shipment {sid} verified and sent to the job marketplace.", "ok")
        elif action == "flag_ship":
            sid = request.form.get("shipm_id", "").upper()
            reason = request.form.get("reason", "").strip()
            mask = ship_df["shipm_id"].astype(str).str.upper() == sid
            if mask.any() and reason:
                idx = ship_df[mask].index[-1]
                ship_df.loc[idx, "shipm_verification"] = "FLAGGED"
                ship_df.loc[idx, "shipm_status"] = "FLAGGED"
                ship_df.loc[idx, "verification_notes"] = f"Flagged by {uid}: {reason}"
                save_all_datasets(datasets)
                flash(f"Shipment {sid} flagged and put on hold.", "ok")
            else:
                flash("Add a reason before flagging a shipment.", "error")
        elif action == "verify_contr":
            cid = request.form.get("contr_id", "").upper()
            st = request.form.get("status", "APPROVED").upper()
            cmask = contr_df["contr_id"].astype(str).str.upper() == cid
            if cmask.any():
                cidx = contr_df[cmask].index[-1]
                contr_df.loc[cidx, "compliance_status"] = st
                save_all_datasets(datasets)
                flash(f"Contractor {cid} marked {st.title()}.", "ok")
        return redirect(url_for("employee_dashboard"))

    me = datasets["Employee_Dataset"]
    me = me[me["emp_id"].astype(str).str.strip() == uid]
    me = me.iloc[0].to_dict() if not me.empty else {}
    # cancelled bookings never need verifying
    pending = ship_df[(ship_df["shipm_verification"].astype(str).str.upper() == "NV")
                      & (ship_df["shipm_status"].astype(str).str.upper() != "CANCELLED")].to_dict(orient="records")
    contractors = contr_df.to_dict(orient="records")
    stats = {
        "pending": len(pending),
        "flagged": int((ship_df["shipm_verification"].astype(str).str.upper() == "FLAGGED").sum()),
        "contr_open": int((contr_df["compliance_status"].astype(str).str.upper() != "APPROVED").sum()),
        "total": len(ship_df),
    }
    return render_template("employee.html", who=person(me, "emp"), pending=pending, contractors=contractors, stats=stats, me=me,
                           hello=greeting_word(), first_name=clean_val(me.get("emp_fname"), "there"))


# -------------------- CONTRACTOR PORTAL --------------------
def read_plan(datasets, uid, job_row):
    """Read the vehicle picker from the form: ticked vehicles and (optional) typed loads in kg."""
    ids = request.form.getlist("veh_id")
    loads = {v.strip().upper(): request.form.get("load_" + v.strip().upper(), "") for v in ids}
    return bidding.build_plan(datasets, uid, ids, loads, job_row["goods_weight"])


def suggest_vehicles(vehicles, weight):
    """Pre-tick sensible vehicles: the smallest single one that fits, otherwise the biggest ones until the cargo is covered."""
    w = float(pd.to_numeric(weight, errors="coerce") or 0)
    caps = sorted(((v["spare_kg"], v["veh_id"]) for v in vehicles))
    single = [vid for c, vid in caps if c >= w]
    if single:
        return [single[0]]
    picked, total = [], 0.0
    for c, vid in reversed(caps):
        picked.append(vid)
        total += c
        if total >= w:
            return picked
    return []


def describe_plan(plan):
    if len(plan) == 1:
        return f"vehicle {plan[0][0]}"
    return f"{len(plan)} vehicles (" + ", ".join(f"{v}: {kg:g} kg" for v, kg in plan) + ")"



@app.route("/contractor", methods=["GET", "POST"])
@login_required("contractor")
def contractor_dashboard():
    datasets = load_all_datasets()
    ship_df = datasets["Shipment_Dataset"]
    fleet_df = datasets["Fleet_Dataset"]
    uid = session["user_id"]

    if request.method == "POST":
        action = request.form.get("action")
        if action == "accept_job":
            sid = request.form.get("shipm_id", "").upper()
            job = ship_df[ship_df["shipm_id"].astype(str).str.upper() == sid]
            if job.empty or not bidding.is_open_job(job.iloc[-1]):
                flash(f"{sid} is no longer open for contractors.", "error")
            elif not bidding.is_approved(datasets, uid):
                flash("An employee has to approve your compliance status before you can take jobs.", "error")
            elif not bidding.active_bids(datasets, sid).empty:
                flash(f"Bidding has started on {sid}. Place a bid instead.", "error")
            else:
                plan, err = read_plan(datasets, uid, job.iloc[-1])
                if err:
                    flash(err, "error")
                else:
                    bidding.award(datasets, sid, uid, plan, job.iloc[-1]["contr_payput"])
                    save_all_datasets(datasets)
                    flash(f"You accepted {sid} with {describe_plan(plan)}.", "ok")
        elif action == "place_bid":
            sid = request.form.get("shipm_id", "").upper()
            try:
                amount = round(float(request.form.get("bid_amount", "")), 2)
            except ValueError:
                amount = 0.0
            job = ship_df[ship_df["shipm_id"].astype(str).str.upper() == sid]
            if job.empty or not bidding.is_open_job(job.iloc[-1]):
                flash(f"{sid} is no longer open for bidding.", "error")
            elif not bidding.is_approved(datasets, uid):
                flash("An employee has to approve your compliance status before you can bid.", "error")
            else:
                jrow = job.iloc[-1]
                plan, err = read_plan(datasets, uid, jrow)
                summ = bidding.summary(datasets, jrow)
                low, high = bidding.bid_range(jrow, summ)
                if err:
                    flash(err, "error")
                elif not (low <= amount <= high):
                    flash(f"Your bid must be between {inr(low)} and {inr(high)}. Lower bids win.", "error")
                else:
                    bids = datasets["Bid_Dataset"]
                    mine = (bids["shipm_id"].astype(str).str.upper() == sid) & (bids["contr_id"].astype(str) == uid) \
                        & (bids["bid_status"].astype(str).str.upper() == "ACTIVE")
                    primary = max(plan, key=lambda p: p[1])[0]
                    if mine.any():                       # lowering your own bid keeps the original bid time
                        bids.loc[mine, "bid_amount"] = amount
                        bids.loc[mine, "veh_id"] = primary
                        bids.loc[mine, "load_plan"] = bidding.plan_to_text(plan)
                    else:
                        row = {"bid_id": next_id(bids, "bid_id", "BID"), "shipm_id": sid, "contr_id": uid, "veh_id": primary,
                               "bid_amount": amount, "bid_time": datetime.now().strftime(bidding.TS_FMT), "bid_status": "ACTIVE",
                               "load_plan": bidding.plan_to_text(plan)}
                        datasets["Bid_Dataset"] = pd.concat([bids, pd.DataFrame([row], columns=bidding.BID_COLUMNS)], ignore_index=True)
                    save_all_datasets(datasets)
                    flash(f"Bid of {inr(amount)} placed on {sid} with {describe_plan(plan)}. Bidding closes {bidding.BID_WINDOW_MINUTES:g} minute(s) after the first bid.", "ok")
            return redirect(url_for("contractor_dashboard") + "#market")
        elif action == "update_status":
            sid = request.form.get("shipm_id", "").upper()
            nxt = request.form.get("shipm_status", "").upper()
            note = request.form.get("transit_notes", "").strip()
            smask = (ship_df["shipm_id"].astype(str).str.upper() == sid) & (ship_df["contr_id"].astype(str) == uid)
            if smask.any():
                sidx = ship_df[smask].index[-1]
                ship_df.loc[sidx, "shipm_status"] = nxt
                if note:
                    ship_df.loc[sidx, "transit_notes"] = note
                if nxt == "DELIVERED":
                    ship_df.loc[sidx, "delivery_date"] = date.today().strftime("%d-%m-%Y")
                    bidding.release_vehicles(datasets, sid)
                save_all_datasets(datasets)
                flash(f"Shipment {sid} updated to {nxt.replace('_', ' ').title()}.", "ok")
        elif action == "add_vehicle":
            vid = next_id(fleet_df, "veh_id", "VEH")
            try:
                capacity = float(request.form.get("max_capacity_kg", 1000))
            except ValueError:
                capacity = 0
            if capacity <= 0:
                flash("Enter a capacity above 0 kg.", "error")
                return redirect(url_for("contractor_dashboard") + "#fleet")
            row = {
                "veh_id": vid,
                "contr_id": uid,
                "veh_type": request.form.get("veh_type", "TRUCK").strip().upper().replace(" ", "_"),
                "max_capacity_kg": capacity,
                "allowed_goods_type": request.form.get("allowed_goods_type", "GENERAL").upper(),
                "veh_status": "AVAILABLE",
                "curr_shipm_id": None,
            }
            datasets["Fleet_Dataset"] = pd.concat(
                [fleet_df, pd.DataFrame([row], columns=CSV_SCHEMAS["Fleet_Dataset.csv"])],
                ignore_index=True,
            )
            save_all_datasets(datasets)
            flash(f"Vehicle {vid} added to your fleet.", "ok")
        return redirect(url_for("contractor_dashboard"))

    me = datasets["Contractor_Dataset"]
    me = me[me["contr_id"].astype(str).str.strip() == uid]
    me = me.iloc[0].to_dict() if not me.empty else {}
    market = ship_df[
        (ship_df["shipm_verification"].astype(str).str.upper() == "VERIFIED")
        & (ship_df["contr_id"].isna() | (ship_df["contr_id"].astype(str).str.strip().isin(["", "None", "nan"])))
        & (ship_df["shipm_status"].astype(str).str.upper() == "MARKETPLACE")
    ].to_dict(orient="records")
    my_fleet = fleet_df[fleet_df["contr_id"].astype(str).str.strip() == uid].to_dict(orient="records")
    avail_vehicles = bidding.free_vehicles(datasets, uid)      # vehicles with room left, not only fully idle ones
    loads_now = bidding.active_loads(datasets)
    for v in my_fleet:
        v["spare_kg"] = bidding.spare_kg(datasets, v, loads_now)
        v["jobs_on"] = [sid for sid, _ in loads_now.get(str(v["veh_id"]).strip().upper(), [])]
    my_jobs = ship_df[ship_df["contr_id"].astype(str).str.strip() == uid]
    active_jobs = my_jobs[my_jobs["shipm_status"].astype(str).str.upper().isin(["BOOKED", "PICKED_UP", "IN_TRANSIT", "ASSIGNED"])].to_dict(orient="records")
    for j in active_jobs:
        j["plan"] = bidding.plan_for(datasets, j)
    earned = pd.to_numeric(my_jobs[my_jobs["shipm_status"].astype(str).str.upper() == "DELIVERED"]["contr_payput"], errors="coerce").fillna(0).sum()

    approved = bidding.is_approved(datasets, uid)
    market_info = {}
    for m in market:
        summ = bidding.summary(datasets, m)
        low, high = bidding.bid_range(m, summ)
        bids_now = bidding.active_bids(datasets, m["shipm_id"])
        mine_now = bids_now[bids_now["contr_id"].astype(str) == uid]
        market_info[m["shipm_id"]] = {
            "summary": summ, "low": low, "high": high,
            "vehicles": avail_vehicles,
            "fleet_cap": sum(v["spare_kg"] for v in avail_vehicles),
            "suggest": suggest_vehicles(avail_vehicles, m["goods_weight"]),
            "needs_split": not any(v["spare_kg"] >= float(pd.to_numeric(m["goods_weight"], errors="coerce") or 0) for v in avail_vehicles),
            "my_bid": float(mine_now.iloc[0]["bid_amount"]) if not mine_now.empty else None,
            "leading": bool(summ and not mine_now.empty and float(mine_now.iloc[0]["bid_amount"]) <= summ["lowest"] + 0.004),
        }
    all_bids = datasets["Bid_Dataset"]
    my_bids = []
    for _, b in all_bids[all_bids["contr_id"].astype(str) == uid].iloc[::-1].head(12).iterrows():
        jr = ship_df[ship_df["shipm_id"].astype(str) == str(b["shipm_id"])]
        jr = jr.iloc[-1].to_dict() if not jr.empty else {}
        state = str(b["bid_status"]).upper()
        if state == "ACTIVE":
            sm = bidding.summary(datasets, jr) if jr else None
            state = "LEADING" if sm and float(b["bid_amount"]) <= sm["lowest"] + 0.004 else "OUTBID"
        my_bids.append({"shipm_id": b["shipm_id"], "amount": float(b["bid_amount"]), "state": state, "job": jr})
    return render_template("contractor.html", who=person(me, "contr"), market=market, market_info=market_info,
                           my_bids=my_bids, approved=approved, bid_minutes=bidding.BID_WINDOW_MINUTES, active_jobs=active_jobs, avail_vehicles=avail_vehicles,
                           my_fleet=my_fleet, earned=float(earned), me=me, hello=greeting_word(),
                           first_name=clean_val(me.get("contr_fname"), "there"),
                           goods_types=[g for g in FARES if g not in ("CITY", "ICTY", "ISTT", "INTL", "EXPRESS")])


# -------------------- ADMIN PORTAL --------------------
@app.route("/admin", methods=["GET", "POST"])
@login_required("admin")
def admin_dashboard():
    datasets = load_all_datasets()
    ship_df = datasets["Shipment_Dataset"]

    if request.method == "POST":
        role = request.form.get("role", "customer").lower()
        fname = request.form.get("fname", "").strip()
        lname = request.form.get("lname", "").strip()
        uname = request.form.get("username", "").strip()
        pwd = request.form.get("password", "").strip()
        contact = request.form.get("contact", "").strip()
        addr = request.form.get("address", "").strip()

        if (datasets["Login_Dataset"]["username"].astype(str).str.strip().str.lower() == uname.lower()).any():
            flash(f"{uname} already has an account. Use a different email.", "error")
            return redirect(url_for("admin_dashboard") + "#register")

        if role == "customer":
            uid = next_id(datasets["Login_Dataset"], "user_id", "CUST")
            t = date.today().strftime("%d-%m-%Y")
            row = {"cust_id": uid, "cust_fname": fname, "cust_lname": lname, "cust_address": addr, "cust_contact": contact, "cust_email": uname, "credit_limit": 50000, "cust_joindate": t, "acc_status": "active", "join_date": t}
            datasets["Customer_Dataset"] = pd.concat([datasets["Customer_Dataset"], pd.DataFrame([row], columns=CSV_SCHEMAS["Customer_Dataset.csv"])], ignore_index=True)
        elif role == "employee":
            uid = next_id(datasets["Login_Dataset"], "user_id", "EMP")
            row = {"emp_id": uid, "emp_fname": fname, "emp_lname": lname, "emp_address": addr, "office_location": "Pune HQ", "department": "Operations", "access_tier": "L1", "office_email": uname, "office_contact": contact}
            datasets["Employee_Dataset"] = pd.concat([datasets["Employee_Dataset"], pd.DataFrame([row], columns=CSV_SCHEMAS["Employee_Dataset.csv"])], ignore_index=True)
        else:
            role = "contractor"
            uid = next_id(datasets["Login_Dataset"], "user_id", "CONTR")
            row = {"contr_id": uid, "contr_fname": fname, "contr_lname": lname, "contr_address": addr, "contr_contact": contact, "contr_email": uname, "compliance_status": "PENDING"}
            datasets["Contractor_Dataset"] = pd.concat([datasets["Contractor_Dataset"], pd.DataFrame([row], columns=CSV_SCHEMAS["Contractor_Dataset.csv"])], ignore_index=True)

        lrow = {"user_id": uid, "username": uname, "password": pwd, "user_role": role, "acc_status": "active"}
        datasets["Login_Dataset"] = pd.concat([datasets["Login_Dataset"], pd.DataFrame([lrow], columns=CSV_SCHEMAS["Login_Dataset.csv"])], ignore_index=True)
        save_all_datasets(datasets)
        flash(f"Registered new {role} {fname} {lname} as {uid}.", "ok")
        return redirect(url_for("admin_dashboard") + "#register")

    rev = pd.to_numeric(ship_df["estim_cost"], errors="coerce").fillna(0).sum()
    pay = pd.to_numeric(ship_df["contr_payput"], errors="coerce").fillna(0).sum()
    comm = pd.to_numeric(ship_df["comp_commission"], errors="coerce").fillna(0).sum()
    all_ships = ship_df.to_dict(orient="records")[::-1]
    me = datasets["Admin_Dataset"]
    me = me[me["admin_id"].astype(str).str.strip() == session["user_id"]]
    me = me.iloc[0].to_dict() if not me.empty else {}
    counts = status_counts(ship_df)
    order = ["[PENDING]", "MARKETPLACE", "BOOKED", "PICKED_UP", "IN_TRANSIT", "DELIVERED", "FLAGGED", "CANCELLED"]
    breakdown = [{"key": k, "count": counts[k]} for k in order if k in counts]
    breakdown += [{"key": k, "count": v} for k, v in counts.items() if k not in order]

    return render_template("admin.html", who=person(me, "admin"), all_ships=all_ships, rev=float(rev), pay=float(pay), comm=float(comm),
                           me=me, hello=greeting_word(), first_name=clean_val(me.get("admin_fname"), "there"),
                           breakdown=breakdown, total=len(all_ships))


if __name__ == "__main__":
    ip = get_lan_ip()
    print("=" * 65)
    print("GLOBALTRANS WEB PORTAL RUNNING")
    print(f"  Local URL   : http://127.0.0.1:5000")
    print(f"  Network URL : http://{ip}:5000  (Open on phones on same Wi-Fi)")
    print("=" * 65)
    app.run(host="0.0.0.0", port=5000, debug=False)

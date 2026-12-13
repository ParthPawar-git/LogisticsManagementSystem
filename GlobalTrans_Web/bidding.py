"""
Contractor bidding rules, shared by app.py (web portal) and chatbot.py (customer assistant).

How bidding works
-----------------
* Every verified job in the marketplace has a LISTED PAYOUT (the formula payout, as before).
  That is the ceiling: nobody can bid above it.
* While nobody has bid, a contractor can still accept at the listed payout straight away.
* The first bid starts a countdown (BID_WINDOW_MINUTES). Contractors can keep bidding LOWER.
  The listed payout is no longer available once bidding has started.
* When the countdown ends, the lowest valid bid wins (ties: earliest bid). The winning contractor
  gets the job and is paid their bid.
* The customer's price is the winning bid plus the SAME commission percentage as always
  (15%, or 20% for Express). So a lower bid is a lower price for the customer, and the customer
  never pays more than the estimate they were quoted.

Bids live in Datasets/Bid_Dataset.csv. The terminal app can ignore that file: once a job is awarded,
the shipment row is updated exactly as if the contractor had accepted it.
"""
import os
from datetime import datetime, timedelta

import pandas as pd

# How long bidding stays open after the FIRST bid. For an exhibition demo keep it short;
# change it here, or start the server with:  GLOBALTRANS_BID_MINUTES=10 python app.py
BID_WINDOW_MINUTES = float(os.environ.get("GLOBALTRANS_BID_MINUTES", "3"))
# Lowest allowed bid, as a share of the listed payout (stops silly lowballing).
BID_FLOOR_PCT = 0.60

TS_FMT = "%Y-%m-%d %H:%M:%S"
BID_COLUMNS = ["bid_id", "shipm_id", "contr_id", "veh_id", "bid_amount", "bid_time", "bid_status", "load_plan"]
# Who carries what. One row per vehicle on a job; a job split across 3 vehicles has 3 rows.
LOAD_COLUMNS = ["plan_id", "shipm_id", "contr_id", "veh_id", "load_kg"]
# bid_status: ACTIVE (still in play), WON, LOST, VOID (job cancelled or nobody could be awarded)


def _blank(v):
    return v is None or pd.isna(v) or str(v).strip() in ("", "None", "nan")


def _status(row):
    return str(row.get("shipm_status", "")).strip().upper()


def comm_rate(service):
    return 0.20 if str(service).strip().upper() == "EXPRESS" else 0.15


def customer_price(payout, service):
    """What the customer pays for a given contractor payout (same maths as booking)."""
    payout = round(float(payout), 2)
    return round(payout + round(payout * comm_rate(service), 2), 2)


def is_approved(datasets, contr_id):
    c = datasets["Contractor_Dataset"]
    hit = c[c["contr_id"].astype(str).str.strip() == str(contr_id).strip()]
    return (not hit.empty) and str(hit.iloc[0]["compliance_status"]).strip().upper() == "APPROVED"


def active_loads(datasets):
    """{veh_id: [(shipm_id, kg), ...]} for every job still on the road (not delivered or cancelled)."""
    ship = datasets["Shipment_Dataset"]
    live = {str(r.shipm_id).strip().upper(): float(pd.to_numeric(r.goods_weight, errors="coerce") or 0)
            for r in ship.itertuples() if str(r.shipm_status).strip().upper() not in ("DELIVERED", "CANCELLED")}
    out, planned = {}, set()
    lp = datasets.get("Load_Plan_Dataset")
    if lp is not None and len(lp):
        for r in lp.itertuples():
            sid, vid = str(r.shipm_id).strip().upper(), str(r.veh_id).strip().upper()
            planned.add((sid, vid))
            if sid in live:
                out.setdefault(vid, []).append((sid, float(pd.to_numeric(r.load_kg, errors="coerce") or 0)))
    for r in datasets["Fleet_Dataset"].itertuples():      # jobs that pre-date load plans: the vehicle carried it whole
        sid, vid = str(r.curr_shipm_id).strip().upper(), str(r.veh_id).strip().upper()
        if sid in live and (sid, vid) not in planned:
            out.setdefault(vid, []).append((sid, live[sid]))
    return out


def spare_kg(datasets, veh_row, loads=None):
    loads = active_loads(datasets) if loads is None else loads
    cap = float(pd.to_numeric(veh_row["max_capacity_kg"], errors="coerce") or 0)
    used = sum(kg for _, kg in loads.get(str(veh_row["veh_id"]).strip().upper(), []))
    return max(round(cap - used, 2), 0.0)


def free_vehicles(datasets, contr_id):
    """The contractor's vehicles that still have room, with `spare_kg` (capacity not yet promised to a job)."""
    f = datasets["Fleet_Dataset"]
    f = f[f["contr_id"].astype(str).str.strip() == str(contr_id).strip()]
    loads = active_loads(datasets)
    out = []
    for v in f.to_dict(orient="records"):
        if str(v["veh_status"]).strip().upper() not in ("AVAILABLE", "ASSIGNED"):
            continue
        sp = spare_kg(datasets, v, loads)
        if sp > 0:
            v["spare_kg"] = sp
            v["used_kg"] = round(float(pd.to_numeric(v["max_capacity_kg"], errors="coerce") or 0) - sp, 2)
            out.append(v)
    return out


# ---------- splitting one cargo across several vehicles ----------
# A "plan" is a list of (vehicle_id, kg). Stored as text "VEH-00001=1333.3;VEH-00002=666.7" on a bid.
def plan_to_text(plan):
    return ";".join(f"{v}={kg:g}" for v, kg in plan)


def text_to_plan(text, fallback_veh=None, weight=None):
    plan = []
    for part in str(text if not _blank(text) else "").split(";"):
        if "=" in part:
            v, kg = part.split("=", 1)
            try:
                plan.append((v.strip().upper(), round(float(kg), 2)))
            except ValueError:
                pass
    if not plan and fallback_veh and not _blank(fallback_veh) and weight is not None:
        plan = [(str(fallback_veh).strip().upper(), round(float(weight), 2))]   # bids made before splitting existed
    return plan


def proportional_split(caps, weight):
    """Share `weight` between vehicles in proportion to their capacity. caps = [(veh_id, capacity_kg), ...]"""
    weight = round(float(weight), 2)
    total = sum(c for _, c in caps)
    if len(caps) == 1:
        return [(caps[0][0], weight)]
    if weight >= total - 0.001:
        return [(v, round(c, 2)) for v, c in caps]
    plan = [(v, round(weight * c / total, 1)) for v, c in caps]
    big = max(range(len(caps)), key=lambda i: caps[i][1])        # the biggest vehicle takes the rounding remainder
    others = sum(kg for i, (_, kg) in enumerate(plan) if i != big)
    plan[big] = (plan[big][0], round(weight - others, 2))
    return plan


def plan_error(datasets, contr_id, plan, weight):
    """None if the plan can really be driven, otherwise a plain-language reason."""
    weight = round(float(weight), 2)
    free = {str(v["veh_id"]).upper(): v for v in free_vehicles(datasets, contr_id)}
    if not plan:
        return "Choose at least one vehicle."
    total = 0.0
    for v, kg in plan:
        if v not in free:
            return f"Vehicle {v} is not free."
        cap = free[v]["spare_kg"]
        if kg <= 0:
            return f"Give {v} a load above 0 kg, or untick it."
        if kg > cap + 0.001:
            return f"{v} has room for {cap:g} kg, but {kg:g} kg was assigned to it."
        total += kg
    if abs(total - weight) > 0.05:
        return f"The loads add up to {total:g} kg but the cargo weighs {weight:g} kg."
    return None


def build_plan(datasets, contr_id, veh_ids, raw_loads, weight):
    """Turn the vehicle picker (ticked vehicles + typed loads) into a plan. Returns (plan, error)."""
    weight = round(float(weight), 2)
    ids = []
    for v in veh_ids:
        v = str(v).strip().upper()
        if v and v not in ids:
            ids.append(v)
    if not ids:
        return None, "Choose at least one vehicle."
    free = {str(v["veh_id"]).upper(): v for v in free_vehicles(datasets, contr_id)}
    for v in ids:
        if v not in free:
            return None, f"Vehicle {v} is not free."
    caps = [(v, free[v]["spare_kg"]) for v in ids]
    typed = {}
    for v in ids:
        raw = str(raw_loads.get(v, "")).strip()
        try:
            typed[v] = round(float(raw), 2) if raw else None
        except ValueError:
            return None, f"The load for {v} must be a number."
    if all(x is None for x in typed.values()):
        if sum(c for _, c in caps) < weight - 0.001:
            return None, (f"Your selected vehicles carry {sum(c for _, c in caps):g} kg together, "
                          f"but the cargo weighs {weight:g} kg. Add another vehicle.")
        plan = proportional_split(caps, weight)
    elif any(x is None for x in typed.values()):
        return None, "Enter a load for every vehicle you ticked."
    else:
        plan = [(v, typed[v]) for v in ids]
    err = plan_error(datasets, contr_id, plan, weight)
    return (None, err) if err else (plan, None)


def plan_for(datasets, ship_row):
    """Vehicles and loads carrying a job (for display). Falls back to the shipment's own vehicle."""
    sid = str(ship_row["shipm_id"]).strip()
    lp = datasets.get("Load_Plan_Dataset")
    rows = []
    if lp is not None and len(lp):
        rows = lp[lp["shipm_id"].astype(str).str.strip() == sid].to_dict(orient="records")
    fleet = datasets["Fleet_Dataset"]
    out = []
    for r in rows:
        v = fleet[fleet["veh_id"].astype(str) == str(r["veh_id"])]
        out.append({"veh_id": r["veh_id"], "load_kg": float(pd.to_numeric(r["load_kg"], errors="coerce")),
                    "veh_type": str(v.iloc[0]["veh_type"]) if not v.empty else ""})
    if not out and not _blank(ship_row.get("veh_id")):
        v = fleet[fleet["veh_id"].astype(str) == str(ship_row["veh_id"])]
        out.append({"veh_id": ship_row["veh_id"], "load_kg": float(pd.to_numeric(ship_row.get("goods_weight"), errors="coerce")),
                    "veh_type": str(v.iloc[0]["veh_type"]) if not v.empty else ""})
    return out


def _next_plan_id(df):
    nums = [int(str(x).split("-")[-1]) for x in df["plan_id"].dropna().astype(str) if str(x).split("-")[-1].isdigit()] if len(df) else []
    return f"LP-{(max(nums) + 1) if nums else 1:05d}"


def is_open_job(ship_row):
    return (_status(ship_row) == "MARKETPLACE"
            and str(ship_row.get("shipm_verification", "")).strip().upper() == "VERIFIED"
            and _blank(ship_row.get("contr_id")))


def active_bids(datasets, shipm_id):
    b = datasets.get("Bid_Dataset")
    if b is None or len(b) == 0:
        return pd.DataFrame(columns=BID_COLUMNS)
    return b[(b["shipm_id"].astype(str).str.strip() == str(shipm_id).strip())
             & (b["bid_status"].astype(str).str.upper() == "ACTIVE")]


def summary(datasets, ship_row, now=None):
    """None if nobody has bid yet, otherwise a dict describing the auction."""
    a = active_bids(datasets, ship_row["shipm_id"])
    if a.empty:
        return None
    now = now or datetime.now()
    try:
        first = min(datetime.strptime(str(t), TS_FMT) for t in a["bid_time"])
    except ValueError:
        first = now
    closes = first + timedelta(minutes=BID_WINDOW_MINUTES)
    lowest = float(pd.to_numeric(a["bid_amount"], errors="coerce").min())
    current = pd.to_numeric(ship_row.get("estim_cost"), errors="coerce")
    price_if = customer_price(lowest, ship_row.get("service_type"))
    return {
        "count": len(a),
        "lowest": lowest,
        "closes_in": max(0, int((closes - now).total_seconds())),
        "price_if": price_if,
        "saving": max(0.0, round(float(current) - price_if, 2)) if pd.notna(current) else 0.0,
    }


def bid_range(ship_row, summ):
    """(lowest allowed bid, highest allowed bid). New bids must be strictly below the current lowest."""
    ceiling = round(float(ship_row["contr_payput"]), 2)
    floor = round(ceiling * BID_FLOOR_PCT, 2)
    upper = round(summ["lowest"] - 0.01, 2) if summ else round(ceiling - 0.01, 2)
    return floor, upper


def award(datasets, shipm_id, contr_id, plan, payout):
    """Give the job to a contractor at `payout`, carried by the vehicles in `plan`.
    Re-prices the shipment if the payout is below the listed one."""
    ship, fleet = datasets["Shipment_Dataset"], datasets["Fleet_Dataset"]
    idx = ship[ship["shipm_id"].astype(str).str.upper() == str(shipm_id).upper()].index[-1]
    old_cost = float(pd.to_numeric(ship.loc[idx, "estim_cost"], errors="coerce"))
    listed = float(pd.to_numeric(ship.loc[idx, "contr_payput"], errors="coerce"))
    payout = round(float(payout), 2)
    primary = max(plan, key=lambda p: p[1])[0]            # the shipment row keeps the main vehicle (the terminal app reads it)

    ship.loc[idx, "contr_id"] = contr_id
    ship.loc[idx, "veh_id"] = primary
    ship.loc[idx, "shipm_status"] = "BOOKED"
    lp = datasets.get("Load_Plan_Dataset")
    if lp is None:
        lp = pd.DataFrame(columns=LOAD_COLUMNS)
    lp = lp[lp["shipm_id"].astype(str).str.upper() != str(shipm_id).upper()] if len(lp) else lp
    new_rows = []
    for veh, kg in plan:
        vmask = fleet["veh_id"].astype(str).str.upper() == str(veh).upper()
        fleet.loc[vmask, "veh_status"] = "ASSIGNED"
        cur = fleet.loc[vmask, "curr_shipm_id"]
        if cur.isna().all() or cur.astype(str).str.strip().isin(["", "None", "nan"]).all():
            fleet.loc[vmask, "curr_shipm_id"] = shipm_id
        new_rows.append({"plan_id": None, "shipm_id": shipm_id, "contr_id": contr_id, "veh_id": veh, "load_kg": kg})
    for r in new_rows:
        r["plan_id"] = _next_plan_id(lp)
        lp = pd.concat([lp, pd.DataFrame([r], columns=LOAD_COLUMNS)], ignore_index=True)
    datasets["Load_Plan_Dataset"] = lp

    if payout < listed - 0.004:
        rate = comm_rate(ship.loc[idx, "service_type"])
        commission = round(payout * rate, 2)
        new_cost = round(payout + commission, 2)
        ship.loc[idx, "contr_payput"] = payout
        ship.loc[idx, "comp_commission"] = commission
        ship.loc[idx, "estim_cost"] = new_cost
        ship.loc[idx, "transit_notes"] = f"Won by bidding: your price dropped from Rs. {old_cost:,.2f} to Rs. {new_cost:,.2f}"
        return new_cost
    return old_cost


def release_vehicles(datasets, shipm_id):
    """A job ended (delivered or cancelled). Vehicles that still carry other jobs stay assigned; the rest go free."""
    fleet = datasets["Fleet_Dataset"]
    sid = str(shipm_id).strip().upper()
    ship = datasets["Shipment_Dataset"]
    ended = ship["shipm_id"].astype(str).str.upper() == sid
    saved = ship.loc[ended, "shipm_status"].copy()
    ship.loc[ended, "shipm_status"] = "CANCELLED"          # make sure this job no longer counts as live while we recount
    try:
        loads = active_loads(datasets)
    finally:
        ship.loc[ended, "shipm_status"] = saved
    touched = fleet["curr_shipm_id"].astype(str).str.upper() == sid
    lp = datasets.get("Load_Plan_Dataset")
    if lp is not None and len(lp):
        in_plan = set(lp[lp["shipm_id"].astype(str).str.upper() == sid]["veh_id"].astype(str).str.upper())
        touched = touched | fleet["veh_id"].astype(str).str.upper().isin(in_plan)
    for i in fleet[touched].index:
        rest = loads.get(str(fleet.loc[i, "veh_id"]).strip().upper(), [])
        if rest:
            fleet.loc[i, "veh_status"] = "ASSIGNED"
            fleet.loc[i, "curr_shipm_id"] = rest[0][0]
        else:
            fleet.loc[i, "veh_status"] = "AVAILABLE"
            fleet.loc[i, "curr_shipm_id"] = None


def settle(datasets, now=None):
    """Close every auction whose time is up (and void auctions on jobs that are no longer open).
    Returns True if anything changed, so the caller knows to save."""
    bids = datasets.get("Bid_Dataset")
    if bids is None or len(bids) == 0:
        return False
    now = now or datetime.now()
    ship, fleet = datasets["Shipment_Dataset"], datasets["Fleet_Dataset"]
    changed = False
    active = bids[bids["bid_status"].astype(str).str.upper() == "ACTIVE"]

    for sid in active["shipm_id"].astype(str).str.strip().unique():
        grp = active[active["shipm_id"].astype(str).str.strip() == sid]
        rows = ship[ship["shipm_id"].astype(str).str.strip() == sid]
        if rows.empty or not is_open_job(rows.iloc[-1]):
            bids.loc[grp.index, "bid_status"] = "VOID"      # cancelled, or someone else took it
            changed = True
            continue
        job = rows.iloc[-1]
        try:
            first = min(datetime.strptime(str(t), TS_FMT) for t in grp["bid_time"])
        except ValueError:
            first = now
        if now < first + timedelta(minutes=BID_WINDOW_MINUTES):
            continue

        ranked = grp.assign(_amt=pd.to_numeric(grp["bid_amount"], errors="coerce"), _t=grp["bid_time"].astype(str))
        ranked = ranked.sort_values(["_amt", "_t"])
        winner = None
        weight = float(pd.to_numeric(job["goods_weight"], errors="coerce"))
        for idx, b in ranked.iterrows():
            plan = text_to_plan(b.get("load_plan"), fallback_veh=b["veh_id"], weight=weight)
            if is_approved(datasets, b["contr_id"]) and plan_error(datasets, b["contr_id"], plan, weight) is None:
                winner = (idx, b, plan)
                break
        if winner is None:
            bids.loc[grp.index, "bid_status"] = "VOID"      # nobody could actually take it: job stays open
        else:
            widx, wb, wplan = winner
            award(datasets, sid, str(wb["contr_id"]), wplan, float(wb["bid_amount"]))
            bids.loc[grp.index, "bid_status"] = "LOST"
            bids.loc[widx, "bid_status"] = "WON"
        changed = True
    return changed

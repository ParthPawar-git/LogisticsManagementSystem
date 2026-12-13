"""
GlobalTrans customer chatbot (rule-based, offline).

How it works
------------
1. The customer is already logged in, so we know their cust_id.
2. Every question is matched to an "intent" using keywords.
3. The answer is built ONLY from the CSV data (pandas DataFrames), and ONLY from
   rows that belong to this customer. Admin / employee / login data and internal
   money fields (commission, contractor payout) are never shown.
4. If the bot does not understand, it says so instead of guessing.

Two ways to use it
------------------
* Web portal (app.py):   reply(text, datasets, cust_id, fares, state)  with state["web"] = True
* Terminal (main.py):    customer_chatbot(datasets, user_id, FARES)
* Quick test:            python chatbot.py CUST-00002

`state` is a small JSON-friendly dict that remembers the last shipment discussed and any
price quote in progress. The web portal keeps it in the user's session.
"""
import re
import sys

import pandas as pd

import bidding

LINE = "-" * 60

# Order matters: the first intent whose keyword matches wins.
INTENTS = [
    ("help", ["help", "what can you do", "options", "menu"]),
    ("quote", ["quote", "estimate", "how much will", "price for", "rate", "pricing", "charges for", "fare"]),
    ("services", ["service", "services", "express", "fragile", "perishable", "offer", "available"]),
    ("status", ["update on", "any update", "updates"]),  # must sit before "edit" ("update")
    ("bid", ["bid", "bids", "bidding", "cheaper", "discount", "lower price"]),
    ("cancel", ["cancel", "refund"]),
    ("edit", ["edit", "change", "modify", "update", "reschedule", "wrong"]),
    ("contractor", ["driver", "contractor", "vehicle", "truck", "van", "who is carrying", "carrier"]),
    ("receiver", ["receiver", "recipient", "receive"]),
    ("delivery", ["deliver", "arrive", "eta", "when will", "when is", "reach"]),
    ("cost", ["cost", "price", "paid", "pay", "bill", "amount", "fee", "charge"]),
    ("verification", ["verif", "approved", "approval"]),
    ("list", ["all my", "my shipments", "my orders", "list", "history", "how many"]),
    ("status", ["status", "where", "track", "update on", "shipment", "order", "parcel", "package", "delay", "late"]),
    ("account", ["account", "credit", "limit", "profile", "my details", "my info"]),
    ("support", ["complain", "problem", "issue", "human", "agent", "support", "contact"]),
    ("thanks", ["thank", "thanks", "bye", "ok"]),
    ("greet", ["hi", "hello", "hey"]),
]

STATUS_MEANING = {
    "[PENDING]": "Your booking is received and waiting for our team to verify it.",
    "BOOKED": "Your booking is confirmed and a contractor has been assigned.",
    "MARKETPLACE": "Your shipment is verified and is waiting for a contractor to pick it up.",
    "PICKED_UP": "Your shipment has been picked up by the contractor.",
    "IN_TRANSIT": "Your shipment has been picked up and is on its way.",
    "DELIVERED": "Your shipment has been delivered.",
    "CANCELLED": "This shipment was cancelled.",
    "FLAGGED": "Our team found a problem with this booking and is reviewing it.",
}

SERVICES = ("GENERAL", "EXPRESS")
GOODS = ("GENERAL", "FRAGILE", "ELECTRONICS", "PERISHABLE", "HEAVY", "PARCEL")
ZONE_NAME = {
    "CITY": "within the city",
    "ICTY": "between cities",
    "ISTT": "between states",
    "INTL": "international",
}


# ---------------------------------------------------------------- helpers
def _clean(v, fallback="Not available yet"):
    if v is None or pd.isna(v) or str(v).strip() in ("", "None", "nan"):
        return fallback
    return str(v).strip()


def _rs(v):
    try:
        return f"Rs. {float(v):,.2f}"
    except (TypeError, ValueError):
        return "N/A"


def _my_shipments(datasets, cust_id):
    df = datasets["Shipment_Dataset"]
    return df[df["cust_id"].astype(str).str.strip() == cust_id]


def _find_intent(text):
    for name, keys in INTENTS:
        for k in keys:
            # Keywords match from the START of a word, so "deliver" still catches "delivered",
            # but "edit" no longer fires inside "credit" and "rate" no longer fires inside
            # "calculate". Very short keywords ("hi", "ok", "eta") must be whole words.
            pattern = r"\b" + re.escape(k) + (r"\b" if len(k) <= 3 else "")
            if re.search(pattern, text):
                return name
    return None


def _find_shipment(text, mine):
    """Return (row, error). Accepts 'SHP-ISTT-00002', 'shipment 2', or none (-> latest)."""
    m = re.search(r"shp-[a-z]+-\d{5}", text, re.I)
    if m:
        sid = m.group(0).upper()
        hit = mine[mine["shipm_id"].astype(str).str.upper() == sid]
        if hit.empty:
            return None, f"I can't find shipment {sid} on your account."
        return hit.iloc[-1], None
    m = re.search(r"\b(\d{1,5})\b", text)
    if m:
        n = int(m.group(1))
        hit = mine[mine["shipm_id"].astype(str).str.endswith(f"-{n:05d}")]
        if not hit.empty:
            return hit.iloc[-1], None
    return None, None


def _shipment_or_ask(text, mine, state):
    """Pick the shipment the question is about. Remembers the last one discussed."""
    row, err = _find_shipment(text, mine)
    if err:
        return None, err
    if row is not None:
        state["last"] = str(row["shipm_id"])
        return row, None
    if len(mine) == 1:
        return mine.iloc[-1], None
    if state.get("last"):
        hit = mine[mine["shipm_id"].astype(str) == state["last"]]
        if not hit.empty:
            return hit.iloc[-1], None
    ids = ", ".join(mine["shipm_id"].astype(str).tolist())
    return None, f"Which shipment do you mean? Your shipments: {ids}. Type e.g. 'status of {mine['shipm_id'].iloc[-1]}'."


# ---------------------------------------------------------------- answers
def _card(row):
    st = _clean(row["shipm_status"], "[PENDING]").upper()
    lines = [
        f"Shipment {row['shipm_id']}",
        f"  Status      : {st} - {STATUS_MEANING.get(st, '')}",
        f"  Route       : {_clean(row['pickup_loc'])}  ->  {_clean(row['delivery_loc'])}",
        f"  Pickup date : {_clean(row['pickup_date'])}",
        f"  Delivery    : {_clean(row['delivery_date'], 'Not delivered yet')}",
        f"  Goods       : {_clean(row['goods_type'])} ({_clean(row['goods_weight'])} kg), {_clean(row['service_type'])} service",
        f"  Latest note : {_clean(row['transit_notes'], 'No updates yet')}",
    ]
    return "\n".join(lines)


def _tips(row, fares, web=False):
    """Helpful extras the customer did not ask for, based on THIS shipment's data."""
    st = _clean(row["shipm_status"], "[PENDING]").upper()
    goods = _clean(row["goods_type"]).upper()
    svc = _clean(row["service_type"]).upper()
    tips = []
    if goods == "PERISHABLE" and svc != "EXPRESS":
        tips.append("Perishable goods travel best with EXPRESS service - consider it for your next booking.")
    if st in ("[PENDING]", "BOOKED"):
        if web:
            tips.append("You can still cancel this from Your Shipments while it is pending or booked.")
        else:
            tips.append("You can still edit the receiver or pickup date, or cancel, from Order Management.")
    if st == "IN_TRANSIT":
        tips.append("Delivery date is filled in once the shipment is delivered. Ask me for the contractor's contact if you need to reach them.")
    if st == "DELIVERED":
        tips.append("Need to send something on the same route again? Ask me for a price quote.")
    if st == "MARKETPLACE":
        tips.append("Verified and waiting for a contractor. EXPRESS bookings are usually picked up first - ask me for a quote.")
    if st == "CANCELLED":
        tips.append("You can book a new shipment any time" + (" from Book a shipment." if web else " from Order Management."))
    return tips


def _mmss(sec):
    return f"{int(sec) // 60}:{int(sec) % 60:02d}"


def _answer_status(row, fares, web=False, datasets=None):
    out = [_card(row)]
    for t in _tips(row, fares, web):
        out.append("Tip: " + t)
    sm = bidding.summary(datasets or {}, row) if bidding.is_open_job(row) else None
    if sm:
        out.append(f"Tip: Contractors are bidding on this shipment. The lowest bid would cut your price to {_rs(sm['price_if'])}. Ask me about bids for details.")
    elif _clean(row["transit_notes"], "").startswith("Won by bidding"):
        out.append("Tip: " + _clean(row["transit_notes"]).replace("Won by bidding: ", "Won by bidding, so ", 1) + ".")
    return "\n".join(out)


def _answer_delivery(row):
    st = _clean(row["shipm_status"], "[PENDING]").upper()
    d = _clean(row["delivery_date"], "")
    if st == "DELIVERED":
        return f"{row['shipm_id']} was delivered on {d or 'an unrecorded date'}."
    if st == "CANCELLED":
        return f"{row['shipm_id']} was cancelled, so it will not be delivered."
    return (f"{row['shipm_id']} is {st}. I don't have an estimated delivery date in our records - "
            f"the delivery date is recorded once it is delivered. Pickup is planned for {_clean(row['pickup_date'])}.")


_BID_EXPLAIN = ("How bidding works: once our team verifies your shipment, contractors can accept it at the listed price "
                f"or bid lower. The first bid starts a {bidding.BID_WINDOW_MINUTES:g}-minute countdown and the lowest bid wins. "
                "The price you pay follows the winning bid, so a lower bid means a lower price for you. "
                "You never pay more than your original estimate.")


def _answer_bids(row, datasets):
    sid = row["shipm_id"]
    st = _clean(row["shipm_status"], "[PENDING]").upper()
    note = _clean(row["transit_notes"], "")
    if note.startswith("Won by bidding"):
        return f"{sid} was won by a bidding contractor. " + note.replace("Won by bidding: ", "", 1)[0].upper() + note.replace("Won by bidding: ", "", 1)[1:] + "."
    if st == "CANCELLED":
        return f"{sid} was cancelled, so there is no bidding."
    if st in ("[PENDING]", "FLAGGED"):
        return f"Bidding on {sid} opens after our team verifies it. Right now it is {st}."
    if st == "MARKETPLACE":
        sm = bidding.summary(datasets, row)
        est = pd.to_numeric(row["estim_cost"], errors="coerce")
        if sm:
            return (f"Contractors are bidding on {sid}.\n"
                    f"  Bids so far   : {sm['count']}\n"
                    f"  Your price now: {_rs(est)}\n"
                    f"  If lowest wins: {_rs(sm['price_if'])} (you save {_rs(sm['saving'])})\n"
                    f"  Closes in     : {_mmss(sm['closes_in'])}\n"
                    "You will never pay more than your price now.")
        return (f"No bids on {sid} yet. A contractor can accept it at the listed price or bid lower; "
                f"the first bid starts a {bidding.BID_WINDOW_MINUTES:g}-minute countdown. "
                f"If a lower bid wins, your price drops. It will never go above {_rs(est)}.")
    return f"{sid} already has a contractor ({st}), so bidding is over."


def _answer_cost(row, datasets=None):
    est = row["estim_cost"]
    out = f"Estimated cost of {row['shipm_id']}: {_rs(est)}."
    note = _clean(row["transit_notes"], "")
    if note.startswith("Won by bidding"):
        out += "\n" + note.replace("Won by bidding: ", "Won by bidding, so ", 1) + "."
    elif bidding.is_open_job(row):
        sm = bidding.summary(datasets or {}, row)
        if sm:
            out += f"\nContractors are bidding: the lowest bid so far would make it {_rs(sm['price_if'])}."
    if str(row["shipm_status"]).strip().upper() not in ("IN_TRANSIT", "DELIVERED", "CANCELLED"):
        out += f"\nIf you cancel it, the cancellation fee is 10% = {_rs(float(est) * 0.10)}."
    return out


def _answer_contractor(row, datasets):
    cid = _clean(row["contr_id"], "")
    vid = _clean(row["veh_id"], "")
    if not cid:
        return f"No contractor is assigned to {row['shipm_id']} yet. Their details will show here once one accepts the job."
    c = datasets["Contractor_Dataset"]
    c = c[c["contr_id"].astype(str).str.strip() == cid]
    out = [f"Shipment {row['shipm_id']} is handled by contractor {cid}."]
    if not c.empty:
        c = c.iloc[0]
        out.append(f"  Name   : {c['contr_fname']} {c['contr_lname']}")
        out.append(f"  Contact: {c['contr_contact']}")
    plan = bidding.plan_for(datasets, row) if vid else []
    if len(plan) > 1:
        out.append(f"  Vehicles: {len(plan)}, because the cargo is split across them")
        for p in plan:
            out.append(f"  - {p['veh_id']} ({p['veh_type']}): {p['load_kg']:g} kg")
    elif vid:
        f = datasets["Fleet_Dataset"]
        f = f[f["veh_id"].astype(str).str.strip() == vid]
        out.append(f"  Vehicle: {vid} ({f.iloc[0]['veh_type']})" if not f.empty else f"  Vehicle: {vid}")
    return "\n".join(out)


def _answer_cancel(row, web=False):
    st = str(row["shipm_status"]).strip().upper()
    if st in ("IN_TRANSIT", "DELIVERED", "CANCELLED"):
        return f"{row['shipm_id']} is {st}, so it can no longer be cancelled."
    fee = float(row["estim_cost"]) * 0.10 if pd.notna(row["estim_cost"]) else 0
    how = ("To cancel: find it in Your Shipments and press Cancel. You'll see the fee before you confirm."
           if web else "To cancel: go back to the customer menu -> Order Management -> Cancel a shipment.")
    return f"{row['shipm_id']} can be cancelled (status {st}). The fee is 10% = {_rs(fee)}.\n{how}"


def _answer_edit(row, web=False):
    st = str(row["shipm_status"]).strip().upper()
    if st not in ("[PENDING]", "BOOKED"):
        return f"{row['shipm_id']} is {st}, so it can no longer be edited."
    if web:
        return (f"{row['shipm_id']} is still {st}, but editing a booking isn't available in the web portal yet. "
                "Please contact the GlobalTrans team to change the receiver or the pickup date.")
    return (f"{row['shipm_id']} can still be edited. You can change the receiver name, receiver contact or pickup date.\n"
            "To edit: customer menu -> Order Management -> Edit / Modify a shipment.")


def _answer_receiver(row):
    return f"Receiver for {row['shipm_id']}: {_clean(row['receiv_name'])}, contact {_clean(row['receiv_contact'])}."


def _answer_verification(row):
    v = _clean(row["shipm_verification"], "NV")
    meaning = {"VERIFIED": "verified by our team", "NV": "not verified yet", "FLAGGED": "flagged by our team"}.get(v.upper(), v)
    return f"{row['shipm_id']} is {meaning}. Note: {_clean(row['verification_notes'], 'none')}."


def _answer_list(mine):
    if mine.empty:
        return "You have no shipments yet."
    lines = [f"You have {len(mine)} shipment(s):"]
    for _, r in mine.iterrows():
        lines.append(f"  {r['shipm_id']}  {_clean(r['shipm_status'], '[PENDING]'):<12} "
                     f"{_clean(r['pickup_loc']).split(',')[0]} -> {_clean(r['delivery_loc']).split(',')[0]}")
    return "\n".join(lines)


def _answer_account(datasets, cust_id, mine):
    c = datasets["Customer_Dataset"]
    c = c[c["cust_id"].astype(str).str.strip() == cust_id]
    if c.empty:
        return "I couldn't find your account details."
    c = c.iloc[0]
    active = mine[~mine["shipm_status"].astype(str).str.upper().isin(["DELIVERED", "CANCELLED"])]
    in_use = pd.to_numeric(active["estim_cost"], errors="coerce").fillna(0).sum()
    limit = float(c["credit_limit"])
    return (f"Account {cust_id} - {c['cust_fname']} {c['cust_lname']}\n"
            f"  Status        : {c['acc_status']}\n"
            f"  Member since  : {_clean(c['cust_joindate'])}\n"
            f"  Credit limit  : {_rs(limit)}\n"
            f"  Active orders : {_rs(in_use)} (estimated value of undelivered shipments)\n"
            f"  Remaining     : {_rs(limit - in_use)}")


def _answer_services(fares, web=False):
    return ("Services you can choose when booking:\n"
            "  GENERAL  - standard delivery\n"
            f"  EXPRESS  - faster handling, rate x{fares['EXPRESS']}\n"
            "Goods types: GENERAL, FRAGILE, ELECTRONICS, PERISHABLE, HEAVY, PARCEL.\n"
            "Delivery zones: within a city, between cities, between states, international.\n"
            "Ask me for a 'quote' and I'll calculate a price.")


# ---------------------------------------------------------------- price quote
# A quote is a short conversation: pickup -> delivery -> weight -> service -> goods.
# state["quote"] remembers where we are, so it works the same in the browser and the terminal.
QUOTE_PROMPTS = {
    "pickup": "Where will it be picked up? Use City, State, Country - for example: Pune, Maharashtra, India",
    "delivery": "And where should it be delivered? (City, State, Country)",
    "weight": "How heavy is it, in kg?",
    "service": "Which service - general or express?",
    "goods": "What type of goods? general, fragile, electronics, perishable, heavy or parcel.",
}
QUOTE_ORDER = ["pickup", "delivery", "weight", "service", "goods"]


def estimate_price(pickup, delivery, weight, service, goods, fares):
    """Same formula as booking in app.py. Returns (zone, estimated_cost)."""
    if pickup[2].lower() != delivery[2].lower():
        zone = "INTL"
    elif pickup[1].lower() != delivery[1].lower():
        zone = "ISTT"
    elif pickup[0].lower() != delivery[0].lower():
        zone = "ICTY"
    else:
        zone = "CITY"
    payout = round(fares[zone] * float(weight) * fares[service] * fares[goods], 2)
    commission = round(payout * (0.20 if service == "EXPRESS" else 0.15), 2)
    return zone, round(payout + commission, 2)


def _quote_start(state):
    state["quote"] = {"step": "pickup", "data": {}}
    return "Sure, I'll work out a price. " + QUOTE_PROMPTS["pickup"] + "\n(Say 'cancel' at any time to stop.)"


def _parse_place(raw):
    parts = [x.strip() for x in raw.split(",")]
    return parts if len(parts) == 3 and all(parts) else None


def _quote_step(raw, t, state, fares):
    q = state["quote"]
    step = q["step"]
    if t in ("cancel", "stop", "quit", "back", "never mind", "nevermind", "cancel quote", "exit"):
        state.pop("quote", None)
        return "No problem, I've dropped that quote. Ask me anything else."

    if step in ("pickup", "delivery"):
        place = _parse_place(raw)
        if not place:
            return "I need the place as City, State, Country - three parts separated by commas. " + QUOTE_PROMPTS[step]
        q["data"][step] = place
    elif step == "weight":
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:kg|kgs|kilo|kilos)?\s*", t)
        if not m or float(m.group(1)) <= 0:
            return "Please give the weight as a number above zero, like 12 or 7.5."
        q["data"]["weight"] = float(m.group(1))
    elif step == "service":
        if t.upper() not in SERVICES:
            return "Please choose general or express."
        q["data"]["service"] = t.upper()
    elif step == "goods":
        if t.upper() not in GOODS:
            return "Please choose one of: general, fragile, electronics, perishable, heavy, parcel."
        q["data"]["goods"] = t.upper()

    nxt = QUOTE_ORDER.index(step) + 1
    if nxt < len(QUOTE_ORDER):
        q["step"] = QUOTE_ORDER[nxt]
        return QUOTE_PROMPTS[q["step"]]

    d = q["data"]
    state.pop("quote", None)
    zone, cost = estimate_price(d["pickup"], d["delivery"], d["weight"], d["service"], d["goods"], fares)
    return (f"Estimated cost: {_rs(cost)}\n"
            f"  Route    : {', '.join(d['pickup'])}  ->  {', '.join(d['delivery'])}\n"
            f"  Zone     : {ZONE_NAME[zone]}\n"
            f"  Goods    : {d['goods'].title()}, {d['weight']:g} kg, {d['service'].title()} service\n"
            "The final price is confirmed when you book.")


def suggestions(state):
    """Quick-reply buttons the chat window can show under the latest answer."""
    q = state.get("quote")
    if q:
        if q["step"] == "service":
            return ["General", "Express", "Cancel quote"]
        if q["step"] == "goods":
            return [g.title() for g in GOODS] + ["Cancel quote"]
        return ["Cancel quote"]
    return ["My shipments", "Track a shipment", "Get a price quote", "Account & credit", "Services", "What can you do?"]


HELP = ("I can help with:\n"
        "  - Shipment status / tracking     (e.g. 'where is SHP-ISTT-00002?')\n"
        "  - Delivery date, cost, receiver, contractor & vehicle\n"
        "  - Can I edit or cancel? (and the cancellation fee)\n"
        "  - Services available and price quotes ('quote')\n"
        "  - Contractor bids on your shipment ('bids') and how they lower your price\n"
        "  - Your shipment list and account / credit limit")

FALLBACK = ("Sorry, I didn't understand that. Try asking about your shipment status, delivery date, cost, "
            "contractor, cancelling, services, or type 'help'.")


# ---------------------------------------------------------------- main API
def reply(text, datasets, cust_id, fares, state):
    """Return the bot's answer to one customer message."""
    web = bool(state.get("web"))
    raw = text.strip()
    t = raw.lower()

    # A price quote in progress takes over until it finishes or the customer drops it.
    if state.get("quote"):
        return _quote_step(raw, t, state, fares)

    intent = _find_intent(t)
    mine = _my_shipments(datasets, cust_id)

    if intent == "greet":
        return "Hello! Ask me about your shipments or our services. Type 'help' to see what I can do."
    if intent == "thanks":
        return "You're welcome! Anything else?"
    if intent == "help":
        return HELP if web else HELP + "\nType 'exit' to leave the chat."
    if intent == "services":
        return _answer_services(fares, web)
    if intent == "quote":
        return _quote_start(state)
    if intent == "bid":
        r, _ = _find_shipment(t, mine)
        if mine.empty or re.search(r"\b(how|what is|what are|explain|works?)\b", t) and r is None:
            return _BID_EXPLAIN
        if r is None and len(mine) != 1:
            # no shipment named: use the one that has live bidding, if there is exactly one
            live = [x for _, x in mine.iterrows() if bidding.is_open_job(x) and bidding.summary(datasets, x)]
            if len(live) == 1:
                state["last"] = str(live[0]["shipm_id"])
            elif not state.get("last"):
                return _BID_EXPLAIN
    if intent == "list":
        return _answer_list(mine)
    if intent == "account":
        return _answer_account(datasets, cust_id, mine)
    if intent == "support":
        if web:
            return "For complaints or issues, please contact the GlobalTrans support team. Support tickets aren't in the web portal yet."
        return "For complaints or issues, use Support in the customer menu (Shipment Support logs a ticket for our team)."
    if intent is None:
        # no keyword, but maybe they just typed a shipment ID
        row, err = _find_shipment(t, mine)
        if err:
            return err
        if row is not None:
            state["last"] = str(row["shipm_id"])
            return _answer_status(row, fares, web, datasets)
        return FALLBACK if web else FALLBACK + " For anything else, use Support in the customer menu."

    if mine.empty:
        return ("You don't have any shipments yet. You can book one from Book a shipment, or ask me for a 'quote'."
                if web else
                "You don't have any shipments yet. You can book one from Order Management, or ask me for a 'quote'.")

    row, err = _shipment_or_ask(t, mine, state)
    if row is None:
        return err
    if intent == "bid":
        return _answer_bids(row, datasets)
    if intent == "status":
        return _answer_status(row, fares, web, datasets)
    if intent == "delivery":
        return _answer_delivery(row)
    if intent == "cost":
        return _answer_cost(row, datasets)
    if intent == "contractor":
        return _answer_contractor(row, datasets)
    if intent == "cancel":
        return _answer_cancel(row, web)
    if intent == "edit":
        return _answer_edit(row, web)
    if intent == "receiver":
        return _answer_receiver(row)
    if intent == "verification":
        return _answer_verification(row)
    return FALLBACK


def greeting(datasets, cust_id):
    c = datasets["Customer_Dataset"]
    c = c[c["cust_id"].astype(str).str.strip() == cust_id]
    return c.iloc[0]["cust_fname"] if not c.empty else "there"


def customer_chatbot(datasets, cust_id, fares):
    """Terminal version (used by the CLI app)."""
    print("=" * 60)
    print("GLOBALTRANS ASSISTANT".center(60))
    print("=" * 60)
    print(f"Bot: Hi {greeting(datasets, cust_id)}! I can answer questions about your shipments and our services.")
    print("Bot: Type 'help' for ideas or 'exit' to leave.")
    state = {}
    while True:
        try:
            text = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text:
            continue
        if text.lower() in ("exit", "quit", "back", "b", "bye") and not state.get("quote"):
            print("Bot: Goodbye!")
            return
        print("Bot: " + reply(text, datasets, cust_id, fares, state).replace("\n", "\n     "))


if __name__ == "__main__":
    # Standalone test:  python chatbot.py CUST-00002
    import os
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Datasets")
    ds = {n: pd.read_csv(os.path.join(base, f"{n}.csv")) for n in
          ("Customer_Dataset", "Shipment_Dataset", "Contractor_Dataset", "Fleet_Dataset")}
    FARES = {"CITY": 45.0, "ICTY": 85.0, "ISTT": 140.0, "INTL": 1500.0, "GENERAL": 1.0, "EXPRESS": 1.45,
             "FRAGILE": 1.2, "ELECTRONICS": 1.15, "PERISHABLE": 1.25, "HEAVY": 1.15, "PARCEL": 0.85}
    customer_chatbot(ds, sys.argv[1] if len(sys.argv) > 1 else "CUST-00001", FARES)

GlobalTrans Web Portal (Multi-Device Exhibition Edition)
======================================================

1. Install dependencies (if not installed):
   pip install -r requirements.txt

2. Start the web server:
   python app.py

3. Open in browser:
   - On your laptop: http://127.0.0.1:5000
   - On any phone/tablet on the same Wi-Fi/hotspot: http://<your-laptop-IP>:5000
     (The exact Network URL is printed in your terminal when app.py starts,
      and shown on the sign-in page.)

4. All actions read/write directly to the 7 CSV files inside Datasets/, so both
   your CLI app and Web app stay 100% synchronized.

Contractor bidding
------------------
Verified jobs in the marketplace have a listed payout. A contractor can accept it at that price,
or bid lower. The first bid starts a countdown (3 minutes by default); the lowest bid wins when it
ends. The customer pays the winning bid plus the usual 15% (20% Express) commission, so a lower bid
is a lower price for the customer and never higher than the original estimate.
Only APPROVED contractors can accept or bid, and only with a free vehicle that can carry the weight.
Change the countdown for a demo, for example 1 minute:
   Windows (cmd):    set GLOBALTRANS_BID_MINUTES=1 && python app.py
   Mac / Linux:      GLOBALTRANS_BID_MINUTES=1 python app.py
Bids are stored in Datasets/Bid_Dataset.csv (the terminal app can ignore that file).

Project layout
--------------
app.py          Flask routes and business logic (same rules as before)
bidding.py      Bidding rules (window, lowest bid wins, award and re-pricing)
chatbot.py      Customer assistant. Used by the web chat window (/api/chat)
                and still runnable in the terminal: python chatbot.py CUST-00002
templates/      Page templates (base, login, track, customer, employee, contractor, admin)
static/css      Design system (light + dark theme)
static/js       app.js (shared behaviour), chat.js (assistant window)
static/fonts    Inter, bundled so the site looks right with no internet

The portal needs no internet connection: fonts, icons and scripts are all local.

SIGN-UP
-------
New customers and contractors can create an account at /signup (link on the sign-in page).
Collected: name, email (used as username), phone, address, password. Contractors can add a first vehicle.
Customers start with a Rs. 50,000 credit limit. Contractors start as PENDING and cannot accept or bid
until an employee approves them. Passwords are stored as plain text in Login_Dataset.csv, the same as
the terminal app, so use this for demos only. Employees and admins are still created by an admin.

SPLIT LOADS
-----------
When a cargo is heavier than any one free vehicle, a contractor ticks several vehicles in the job card.
Loads are shared by capacity automatically and can be edited. Each vehicle must be free, no vehicle may
exceed its capacity, and the loads must add up to the cargo weight. Works for Accept and for Bid.
The plan is saved in Datasets/Load_Plan_Dataset.csv (new file); the shipment keeps the main vehicle.
A vehicle can carry several jobs at once while it has spare capacity (the picker shows 'kg free');
it goes back to Available only when its last job is delivered or cancelled.

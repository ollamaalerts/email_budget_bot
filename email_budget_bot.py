import imaplib
import email
import re
import sqlite3
import time
import requests
from datetime import datetime

# =========================
# CONFIG
# =========================

EMAIL_USER = "budgetalerts7@gmail.com"
EMAIL_PASS = "gcbc uict vtns qtvy"
IMAP_SERVER = "imap.gmail.com"

TOKEN="8855394727:AAEznyXCLvtnUHoV3OXYQjVGN88bVAkAMaQ"
CHAT_ID="8568591831"
OLLAMA_URL = "http://localhost:11434/api/generate"
last_update_id = 0
CHECK_INTERVAL = 60

# Monthly budgets
BUDGETS = {
    "food_dining": 500,
    "transport": 200,
    "shopping": 300,
    "bills_utilities": 400,
    "entertainment": 250,
    "health": 200,
    "subscriptions": 100,
    "other": 999999
}

# =========================
# TELEGRAM
# =========================

def send_telegram(msg):
    requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": msg}
    )

# =========================
# DATABASE
# =========================

conn = sqlite3.connect("budget.db", check_same_thread=False)
c = conn.cursor()

c.execute("""
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    merchant TEXT,
    amount REAL,
    category TEXT,
    email_id TEXT UNIQUE,
    timestamp TEXT,
    month TEXT
)
""")

conn.commit()

# =========================
# MEMORY (runtime cache)
# =========================

category_memory = {}

# =========================
# PARSER
# =========================

def parse_email(subject, body):
    text = subject + " " + body

    amount_match = re.search(r"\$?(\d+\.\d{2})", text)
    if not amount_match:
        return None

    amount = float(amount_match.group(1))

    # simple merchant extraction (improves later)
    merchant = subject.split(" ")[0].strip()

    return merchant, amount

# =========================
# OLLAMA CLASSIFIER
# =========================

def ask_ollama_category(merchant, amount):
    prompt = f"""
Classify this transaction into ONE category.

Merchant: {merchant}
Amount: {amount}

Categories:
- food_dining
- transport
- shopping
- bills_utilities
- entertainment
- health
- subscriptions
- other

Return ONLY the category name.
"""

    r = requests.post(OLLAMA_URL, json={
        "model": "llama3.2:3b",
        "prompt": prompt,
        "stream": False
    })

    data = r.json()
    return data.get("response", "other").strip().lower()

# =========================
# CATEGORIZER (AI + MEMORY)
# =========================

def categorize(merchant, amount):

    # 1. memory hit
    if merchant in category_memory:
        return category_memory[merchant]

    # 2. AI fallback
    category = ask_ollama_category(merchant, amount)

    # 3. store in memory
    category_memory[merchant] = category

    return category

# =========================
# EMAIL INGESTION
# =========================

def fetch_emails():
    mail = imaplib.IMAP4_SSL(IMAP_SERVER)
    mail.login(EMAIL_USER, EMAIL_PASS)
    mail.select("inbox")

    status, messages = mail.search(None, "UNSEEN")
    email_ids = messages[0].split()

    transactions = []

    for e_id in email_ids:
        _, msg_data = mail.fetch(e_id, "(RFC822)")
        msg = email.message_from_bytes(msg_data[0][1])

        subject = msg["subject"] or ""
        body = ""

        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    body = part.get_payload(decode=True).decode(errors="ignore")
                    break
        else:
            body = msg.get_payload(decode=True).decode(errors="ignore")

        parsed = parse_email(subject, body)
        if not parsed:
            continue

        merchant, amount = parsed

        transactions.append({
            "id": e_id.decode(),
            "merchant": merchant,
            "amount": amount
        })

    mail.logout()
    return transactions

# =========================
# BUDGET ENGINE
# =========================

def get_totals():
    c.execute("""
        SELECT category, SUM(amount)
        FROM transactions
        GROUP BY category
    """)
    return dict(c.fetchall())

def check_budget_alerts():
    totals = get_totals()

    for category, spent in totals.items():
        limit = BUDGETS.get(category, 999999)
        percent = (spent / limit) * 100

        if percent >= 100:
            send_telegram(f"🚨 {category} EXCEEDED\n${spent:.2f} / ${limit}")
        elif percent >= 80:
            send_telegram(f"⚠️ {category} at {percent:.0f}%\n${spent:.2f} / ${limit}")

# =========================
# MAIN LOOP
# =========================

def handle_command(text):
    text = text.lower().strip()

    if text == "/help":
        return """Commands:
/summary - total spending by category
/food - food spending
/last - last 5 transactions"""

    if text == "/summary":
        c.execute("SELECT category, SUM(amount) FROM transactions GROUP BY category")
        rows = c.fetchall()
        return "\n".join([f"{cat}: ${amt:.2f}" for cat, amt in rows])

    if text == "/food":
        c.execute("SELECT SUM(amount) FROM transactions WHERE category='food_dining'")
        amt = c.fetchone()[0] or 0
        return f"Food spending: ${amt:.2f}"

    if text == "/last":
        c.execute("""
            SELECT merchant, amount, category
            FROM transactions
            ORDER BY id DESC
            LIMIT 5
        """)
        rows = c.fetchall()

        return "\n".join([f"{m} ${a:.2f} → {cat}" for m, a, cat in rows])

    return None


def run():
    print("🚀 Email Budget Bot running...")

    while True:
        try:
            # =========================
            # EMAIL PROCESSING
            # =========================
            emails = fetch_emails()

            for tx in emails:
                tx_id = tx["id"]
                merchant = tx["merchant"]
                amount = tx["amount"]

                category = categorize(merchant, amount)

                try:
                    c.execute("""
                        INSERT INTO transactions
                        (merchant, amount, category, email_id, timestamp)
                        VALUES (?, ?, ?, ?, ?)
                    """, (
                        merchant,
                        amount,
                        category,
                        tx_id,
                        datetime.now().isoformat()
                    ))

                    conn.commit()

                    send_telegram(
                        f"💳 {merchant}\n"
                        f"${amount:.2f} → {category}"
                    )

                except sqlite3.IntegrityError:
                    pass

            check_budget_alerts()

            # =========================
            # TELEGRAM COMMANDS
            # =========================
            global last_update_id

            updates = requests.get(
                f"https://api.telegram.org/bot{TOKEN}/getUpdates",
                params={"offset": last_update_id + 1}
            ).json()

            for result in updates.get("result", []):
                last_update_id = result["update_id"]

                msg = result.get("message", {}).get("text")

                if msg:
                    response = handle_command(msg)

                    if response:
                        send_telegram(response)

        except Exception as e:
            print("ERROR (telegram/email loop):", e)

        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    run()

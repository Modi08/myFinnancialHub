import os
import time
import jwt
import requests
import traceback
import functions_framework
from datetime import datetime, timedelta, timezone

from rules import classify_transaction
from firestore_client import get_db

APP_ID = os.environ.get("EB_APP_ID")
ACCOUNT_ID = os.environ.get("EB_ACCOUNT_ID")
PEM_KEY = os.environ.get("EB_PRIVATE_KEY", "").replace("\\n", "\n")

def get_jwt():
    now = int(time.time())
    payload = {
        "iss": "enablebanking.com",
        "aud": "api.enablebanking.com",
        "iat": now,
        "exp": now + 600
    }
    return jwt.encode(payload, PEM_KEY.encode("utf-8"), algorithm="RS256", headers={"kid": APP_ID})

def find_matching_wallet_doc(wallet_docs, party, signed_amount):
    """Find and pop a matching Google Wallet stub by amount and party name."""
    target_party = party.strip().lower()
    target_amount = round(float(signed_amount), 2)

    # 1. Exact party + amount match
    for i, entry in enumerate(wallet_docs):
        w_party = str(entry["data"].get("party", "")).strip().lower()
        w_amount = round(float(entry["data"].get("amount", 0)), 2)
        if w_amount == target_amount and w_party == target_party:
            return wallet_docs.pop(i)

    # 2. Fallback: exact amount + substring party match (handles bank suffixes like "STORE #123")
    for i, entry in enumerate(wallet_docs):
        w_party = str(entry["data"].get("party", "")).strip().lower()
        w_amount = round(float(entry["data"].get("amount", 0)), 2)
        if w_amount == target_amount and w_party and (w_party in target_party or target_party in w_party):
            return wallet_docs.pop(i)

    return None

@functions_framework.http
def sync_revolut(request):
    try:
        # 1. Fetch transactions from the last day
        token = get_jwt()
        one_day_ago = datetime.now(timezone.utc) - timedelta(days=1)
        date_from = one_day_ago.strftime("%Y-%m-%d")

        url = f"https://api.enablebanking.com/accounts/{ACCOUNT_ID}/transactions?date_from={date_from}"
        res = requests.get(url, headers={"Authorization": f"Bearer {token}"})
        res.raise_for_status()
        transactions = res.json().get("transactions", [])
        print(f"Retrieved {len(transactions)} transactions, {transactions[:3]}...")

        db = get_db()
        batch = db.batch()
        collection_ref = db.collection("transactions")

        # 2. Pull Firestore logs from the last 6 hours
        six_hours_ago = datetime.now(timezone.utc) - timedelta(hours=6)
        recent_docs = collection_ref.where("timestamp", ">=", six_hours_ago).stream()

        existing_recent_ids = set()
        wallet_docs = []

        for doc in recent_docs:
            # Wallet stubs use "party|Amount" as their document ID
            print(doc.id)
            if "@" in doc.id:
                wallet_docs.append({"ref": doc.reference, "data": doc.to_dict()})
            else:
                existing_recent_ids.add(doc.id)
        print(wallet_docs)

        sync_count = 0
        op_count = 0

        for tx in transactions:
            tx_id = tx.get("entry_reference") or tx.get("transaction_id")

            # Skip invalid IDs or transactions already synced under their bank tx_id
            if not tx_id or tx_id in existing_recent_ids:
                continue

            raw_amount = float(tx.get("transaction_amount", {}).get("amount", 0))
            currency = tx.get("transaction_amount", {}).get("currency", "EUR")
            is_credit = tx.get("credit_debit_indicator") == "CRDT"

            remittance = tx.get("remittance_information", [""])
            party = (
                tx.get("creditor", {}).get("name")
                or tx.get("debtor", {}).get("name")
                or (remittance[0] if remittance else "Unknown")
            )

            category, signed_amount, note = classify_transaction(party, raw_amount, is_credit)

            # 3. Build bank payload and merge with matching Google Wallet entry if found
            doc_data = {
                "party": party,
                "amount": signed_amount,
                "currency": currency,
                "category": category,
                "asset_note": note,
                "raw_amount": raw_amount,
                "is_credit": is_credit
            }

            matched_wallet = find_matching_wallet_doc(wallet_docs, party, signed_amount)
            if matched_wallet:
                w_data = matched_wallet["data"]
                if "timestamp" in w_data:
                    doc_data["timestamp"] = w_data["timestamp"]
                if "location" in w_data:
                    doc_data["location"] = w_data["location"]

                # Delete the old "party|Amount" document so only the tx_id document remains
                batch.delete(matched_wallet["ref"])
                op_count += 1

            doc_ref = collection_ref.document(tx_id)
            batch.set(doc_ref, doc_data, merge=True)
            op_count += 1
            sync_count += 1

            # Firestore batch limit is 500 operations (set + delete = 2 ops)
            if op_count >= 400:
                batch.commit()
                batch = db.batch()
                op_count = 0

        if op_count > 0:
            batch.commit()
            return f"Synced {sync_count} transactions to Firestore.", 200

        return "No new transactions found.", 200

    except Exception as e:
        print(f"CRITICAL ERROR REVEALED: {traceback.format_exc()}")
        return f"Sync failed: {str(e)}", 500
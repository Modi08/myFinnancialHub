import os
import time
import jwt
import requests
import traceback
import functions_framework
from datetime import datetime, timedelta, timezone
from google.cloud import firestore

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

@functions_framework.http
def sync_revolut(request):
    try:
        # 1. Fetch exactly 8 hours worth of data using ISO-8601 formatting
        token = get_jwt()
        eight_hours_ago = datetime.now(timezone.utc) - timedelta(days=1)
        date_from = eight_hours_ago.strftime("%Y-%m-%d")
        
        url = f"https://api.enablebanking.com/accounts/{ACCOUNT_ID}/transactions?date_from={date_from}"
        res = requests.get(url, headers={"Authorization": f"Bearer {token}"})
        res.raise_for_status()
        transactions = res.json().get("transactions", [])
        print(f"Retrieved {len(transactions)} transactions, {transactions[:3]}...")  # Log first 3 for debugging
        db = get_db()
        batch = db.batch()
        collection_ref = db.collection("transactions")
        
        # 2. Duplicate Check: Pull only transactions from the last 3 hours (Numeric - Seconds)
        three_hours_ago = datetime.now(timezone.utc) - timedelta(hours=3)
        three_hours_ago_sec = int(three_hours_ago.timestamp())
        
        recent_docs = collection_ref.where("timestamp", ">=", three_hours_ago_sec).stream()
        existing_recent_ids = {doc.id for doc in recent_docs}

        sync_count = 0

        for tx in transactions:
            tx_id = tx.get("entry_reference") or tx.get("transaction_id")
            
            # Skip invalid IDs or transactions we already logged in the last 3 hours
            if not tx_id or tx_id in existing_recent_ids:
                continue
                
            # 3. Extract and parse Timestamp 
            raw_time_str = (
                tx.get("booking_date_time") 
                or tx.get("value_date_time") 
                or tx.get("booking_date") 
                or tx.get("value_date", "")
            )
            
            try:
                # Convert the ISO string into a timezone-aware Python datetime
                tx_timestamp = datetime.fromisoformat(raw_time_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                # Fallback to current time if the bank's time format is unreadable
                tx_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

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

            doc_ref = collection_ref.document(tx_id)
            
            # Write the structured document
            batch.set(doc_ref, {
                "timestamp":  tx_timestamp,
                "party": party,
                "amount": signed_amount,
                "currency": currency,
                "category": category,
                "asset_note": note,
                "raw_amount": raw_amount,
                "is_credit": is_credit
            }, merge=True)
            
            sync_count += 1
            
            # Firestore batch limit is 500. Automatically commit if breached.
            if sync_count % 400 == 0:
                batch.commit()
                batch = db.batch()

        # Commit any remaining rows
        if sync_count > 0 or (sync_count % 400 != 0 and sync_count > 400):
            batch.commit()
            return f"Synced {sync_count} transactions to Firestore.", 200

        return "No new transactions found.", 200

    except Exception as e:
        print(f"CRITICAL ERROR REVEALED: {traceback.format_exc()}")
        return f"Sync failed: {str(e)}", 500
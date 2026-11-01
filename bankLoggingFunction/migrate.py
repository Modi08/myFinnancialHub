import os
import sys
from datetime import datetime, timezone
from google.cloud import firestore

from sheetClient import get_sheet
from firestore_client import get_db

DEFAULT_SPREADSHEET_ID = "1aXMltRbpBeBOJjXJCwlKIMweqg54CsCPVwtT8HrH5_Q"

def migrate_sheet_to_firestore(spreadsheet_id: str = None):
    # 1. Connect to both services
    print("Connecting to Google Sheets and Firestore...")
    sheet = get_sheet(spreadsheet_id or DEFAULT_SPREADSHEET_ID)
    db = get_db()
    
    data = sheet.get_all_values()
    if not data or len(data) < 2:
        print("Sheet has no transaction rows to migrate.")
        return

    headers = data[0]
    
    # Map column positions dynamically in case they shifted
    tx_idx = headers.index("Transaction ID") if "Transaction ID" in headers else 0
    date_idx = headers.index("Date") if "Date" in headers else 1
    party_idx = headers.index("Party") if "Party" in headers else 2
    amount_idx = headers.index("Amount") if "Amount" in headers else 3
    currency_idx = headers.index("Currency") if "Currency" in headers else 4
    cat_idx = headers.index("Category") if "Category" in headers else 5
    note_idx = headers.index("Asset Note") if "Asset Note" in headers else 6

    collection_ref = db.collection("transactions")
    batch = db.batch()
    
    migrated_count = 0

    print("Starting migration...")
    for row in data[1:]:
        # Pad row if missing trailing columns
        while len(row) <= max(note_idx, tx_idx, date_idx):
            row.append("")
            
        tx_id = row[tx_idx]
        if not tx_id:
            continue

        # Extract values
        date_str = row[date_idx].strip()
        party = row[party_idx]
        currency = row[currency_idx] or "EUR"
        category = row[cat_idx]
        note = row[note_idx]

        # Parse Amount
        try:
            signed_amount = float(str(row[amount_idx]).replace(",", ".").replace("€", "").strip())
        except ValueError:
            signed_amount = 0.0

        raw_amount = abs(signed_amount)
        is_credit = signed_amount > 0

        # Create a mock timestamp from the Sheet's Date column (defaults to 00:00:00 UTC)
        try:
            # Assumes format is YYYY-MM-DD. Change to "%d-%m-%Y" if your sheet uses DD-MM-YYYY
            tx_timestamp = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            tx_timestamp = datetime.combine(tx_timestamp.date(), datetime.time(0, 0, 0), tzinfo=timezone.utc)
            print(f"Parsed timestamp: {tx_timestamp}")
        except ValueError:
            # Fallback if the date cell is completely empty or corrupted
            tx_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


        # Structure the document
        doc_ref = collection_ref.document(tx_id)
        batch.set(doc_ref, {
            "timestamp": tx_timestamp,
            "party": party,
            "amount": signed_amount,
            "currency": currency,
            "category": category,
            "asset_note": note,
            "raw_amount": raw_amount,
            "is_credit": is_credit
        }, merge=True)
        
        migrated_count += 1
        
        # Firestore batches are capped at 500 operations
        if migrated_count % 400 == 0:
            batch.commit()
            print(f"Committed {migrated_count} documents...")
            batch = db.batch()

    # Commit any remaining operations
    if migrated_count % 400 != 0:
        batch.commit()
        
    print(f"✅ Migration complete! Successfully transferred {migrated_count} transactions to Firestore.")

if __name__ == "__main__":
    target_sheet = sys.argv[1] if len(sys.argv) > 1 else None
    migrate_sheet_to_firestore(target_sheet)
import os
from google.cloud import firestore
from rules import classify_transaction
from firestore_client import get_db

def reclassify_firestore():
    print("Connecting to Firestore...")
    db = get_db()
    collection_ref = db.collection("transactions")
    
    # Stream all transaction documents
    docs = collection_ref.stream()

    batch = db.batch()
    batch_ops = 0
    
    processed_count = 0
    updated_count = 0
    deleted_count = 0
    
    print("Starting reclassification in Firestore...")
    
    for doc in docs:
        processed_count += 1
        data = doc.to_dict()
        
        party = data.get("party", "")
        raw_amount = float(data.get("raw_amount", 0.0))
        is_credit = bool(data.get("is_credit", False))
        
        current_category = data.get("category", "")
        current_note = data.get("asset_note", "")
        
        # 1. Re-evaluate the transaction against rules
        new_cat, _, new_note = classify_transaction(party, raw_amount, is_credit)
        
        # 2. Filtering: Delete documents explicitly returning None from rules.py
        if new_cat is None:
            batch.delete(doc.reference)
            deleted_count += 1
            batch_ops += 1
            
        # 3. Categorization Update: Update Firestore if the category or note changed
        elif current_category != new_cat or current_note != new_note:
            batch.update(doc.reference, {
                "category": new_cat,
                "asset_note": new_note
            })
            updated_count += 1
            batch_ops += 1
            
        # Firestore batches are capped at 500 operations. Commit at 400 for safety.
        if batch_ops >= 400:
            batch.commit()
            print(f"  Committed batch (Updates: {updated_count}, Deletions: {deleted_count})...")
            batch = db.batch()
            batch_ops = 0

    # Commit any remaining operations in the final batch
    if batch_ops > 0:
        batch.commit()
        
    print("\nReclassification complete!")
    print(f"Processed: {processed_count} documents.")
    print(f"Updated:   {updated_count} documents.")
    print(f"Deleted:   {deleted_count} documents.")

if __name__ == "__main__":
    reclassify_firestore()
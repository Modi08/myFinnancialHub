import os
from pathlib import Path
from google.oauth2 import service_account
from google.cloud import firestore

DB_NAME = "personal-records-store"

def get_db():
    """Initializes Firestore client using local key if present, otherwise Cloud Default Credentials."""
    local_key_file = Path(__file__).parent / "local_key.json"

    # If running locally (no K_SERVICE environment variable)
    if not os.environ.get("K_SERVICE"):
        if not local_key_file.exists():
            raise FileNotFoundError(f"\n❌ STOPPING: Could not find the Service Account key at {local_key_file}.")
        
        print(f"✅ Found local_key.json. Authenticating to '{DB_NAME}'...")
        creds = service_account.Credentials.from_service_account_file(str(local_key_file))
        return firestore.Client(credentials=creds, project=creds.project_id, database=DB_NAME)
    
    # Running in Cloud Function
    return firestore.Client(database=DB_NAME)
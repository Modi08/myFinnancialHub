import functions_framework
from google.cloud import firestore
from datetime import datetime, timezone


@functions_framework.http
def googlewallet_logging_function(request):
    request_json = request.get_json(silent=True)
    if request_json is None:
        print("Request JSON(None):", request_json)
        return str(request_json), 201
    

    try:
        app = request_json.get("app")
        card = request_json.get("text").split(" ")[2]
    except IndexError:
        print(request_json.get("text"))
    

    db = firestore.Client(project="houseautomations", database="personal-records-store")

    print("Request JSON:", request_json)

    if app == "Google\xa0Wallet" and card == "Revolut":
        time = request_json.get("time")
        location = set(request_json.get("location").split(","))
        processedAmount = float(request_json.get("text").split(" ")[0][1:])
        party = request_json.get("title")
    

        timestamp = datetime.combine(
            datetime.now(timezone.utc).date(),
            datetime.strptime(time.replace(".", ":") + ":00", "%H:%M:%S").time(),
            tzinfo=timezone.utc,
        )

        doc_ref = db.collection("transactions").document(f"{party}@{processedAmount}")
        doc_ref.set(
            {
                "party": party,
                "amount": -processedAmount,
                "timestamp": timestamp,
                "location": location
            }
        )
        return "", 200

    return "", 200

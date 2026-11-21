import functions_framework

@functions_framework.http
def googlewallet_logging_function(request):
    """HTTP Cloud Function."""
    request_json = request.get_json(silent=True)
    request_args = request.args

    print("Request JSON:", request_json)
    print("Request Args:", request_args)

    return "", 200
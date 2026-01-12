import json


def extract_responses_from_newman_json(report_json):
    """
    Trả về:
    {
      "TC01_CreateTax_Valid": {
          "status": 200,
          "body": {...}
      }
    }
    """
    result = {}

    executions = report_json.get("run", {}).get("executions", [])

    for exe in executions:
        name = exe.get("item", {}).get("name")
        response = exe.get("response")

        if not name or not response:
            continue

        status = response.get("code")

        body = None
        stream = response.get("stream")

        if stream:
            try:
                if isinstance(stream, list):
                    raw = bytes(stream).decode("utf-8")
                else:
                    raw = stream
                body = json.loads(raw)
            except:
                body = raw

        result[name] = {
            "status": status,
            "body": body
        }

    return result

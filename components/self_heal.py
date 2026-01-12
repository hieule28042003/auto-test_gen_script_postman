# components/self_heal.py
import json
import copy

# Các field cực kỳ dynamic → không được assert
DYNAMIC_KEYWORDS = [
    "trace", "uuid", "token", "session", "requestid",
    "correlation", "nonce", "timestamp", "time", "id"
]


def normalize(obj):
    if isinstance(obj, dict):
        return {k: normalize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [normalize(v) for v in obj]
    return obj


def is_dynamic_key(path):
    p = path.lower()
    return any(k in p for k in DYNAMIC_KEYWORDS)


def build_assertions_from_body(body, status):
    assertions = {
        "status_code": {
            "checked": True,
            "type": "equals",
            "expected": status
        }
    }

    def walk(obj, path=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                new_path = f"{path}.{k}" if path else k
                if is_dynamic_key(new_path):
                    continue
                walk(v, new_path)

        elif isinstance(obj, list):
            assertions[path] = {
                "checked": True,
                "type": "array_length_equals",
                "expected": len(obj)
            }
            for i, v in enumerate(obj):
                walk(v, f"{path}.{i}")

        else:
            assertions[path] = {
                "checked": True,
                "type": "equals",
                "expected": obj
            }

    walk(body)
    return assertions


def self_heal_testcases_from_newman(testcases, newman_report):
    executions = newman_report.get("run", {}).get("executions", [])

    # map: request name → execution
    execution_map = {}
    for ex in executions:
        name = ex.get("item", {}).get("name", "").strip()
        execution_map[name] = ex

    healed = []

    for tc in testcases:
        tc = copy.deepcopy(tc)
        tc_name = tc.get("name")

        matched = None
        for key in execution_map:
            if tc_name in key or key in tc_name:
                matched = execution_map[key]
                break

        if not matched:
            healed.append(tc)
            continue

        response = matched.get("response", {})
        status = response.get("code", 200)
        raw_body = response.get("body", "")

        try:
            actual_body = json.loads(raw_body) if raw_body else {}
        except:
            actual_body = {"raw_text": raw_body}

        actual_body = normalize(actual_body)

        # 🔥 Heal thật sự
        tc["expected_status"] = status
        tc["expected_body"] = actual_body
        tc["assertions"] = build_assertions_from_body(actual_body, status)
        tc["_healed"] = True

        healed.append(tc)

    return healed

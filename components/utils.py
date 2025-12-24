# components/utils.py
import re
import json


def flatten_json(data, parent_key=""):
    items = {}
    if isinstance(data, dict):
        for k, v in data.items():
            new_key = f"{parent_key}.{k}" if parent_key else k
            if isinstance(v, (dict, list)):
                items.update(flatten_json(v, new_key))
            else:
                items[new_key] = v
    elif isinstance(data, list):
        for i, v in enumerate(data):
            new_key = f"{parent_key}[{i}]"
            if isinstance(v, (dict, list)):
                items.update(flatten_json(v, new_key))
            else:
                items[new_key] = v
    return items


def extract_fields(obj, prefix=""):
    fields = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            new_prefix = f"{prefix}.{key}" if prefix else key
            if isinstance(value, (dict, list)):
                fields.extend(extract_fields(value, new_prefix))
            else:
                fields.append(new_prefix)
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            new_prefix = f"{prefix}[{i}]" if prefix else f"[{i}]"
            fields.extend(extract_fields(item, new_prefix))
    return fields


def parse_headers(headers_raw, body_type):
    headers = {}
    if headers_raw and isinstance(headers_raw, str):
        try:
            headers = json.loads(headers_raw)
        except:
            pass
    return headers


def parse_body(body_type, body_raw):
    return "json", body_raw


def parse_curl_command(curl_str):
    result = {
        "method": "GET",
        "url": "",
        "headers": {},
        "json": None,
        "data": None
    }

    # Chuẩn hóa
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # Tìm method
    if re.search(r"--data-raw|--data|-d", curl_str):
        result["method"] = "POST"

    # Tìm URL - hỗ trợ cả có dấu nháy và không có
    url_match = re.search(r"curl\s+['\"]?(https?://[^'\"\s]+)['\"]?", curl_str)
    if url_match:
        result["url"] = url_match.group(1)

    # Tìm headers
    headers_matches = re.findall(r"-H\s+['\"]([^'\"]+)['\"]", curl_str)
    for h in headers_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            result["headers"][key.strip()] = value.strip()

    # Tìm body --data-raw '{...}' (hỗ trợ dấu nháy đơn/kép, ở cuối)
    body_match = re.search(
        r"--data-raw\s*['\"]({.*})['\"]$", curl_str, re.DOTALL)
    if body_match:
        body = body_match.group(1).strip()
    else:
        # Thử dấu nháy kép
        body_match = re.search(
            r"--data-raw\s*[\"]({.*})[\"]$", curl_str, re.DOTALL)
        if body_match:
            body = body_match.group(1).strip()
        else:
            body = None

    if body:
        content_type = result["headers"].get(
            "Content-Type", result["headers"].get("content-type", ""))
        if "application/json" in content_type.lower():
            try:
                result["json"] = json.loads(body)
            except json.JSONDecodeError as e:
                result["data"] = body
        else:
            result["data"] = body

    return result

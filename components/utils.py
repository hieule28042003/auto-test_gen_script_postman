# components/utils.py
import json
import os
import pandas as pd
import re


def flatten_json(data, parent_key=""):
    """
    Chuyển JSON thành dictionary phẳng với key dạng 'parent.child[0].field'
    """
    items = {}
    if isinstance(data, dict):
        for k, v in data.items():
            new_key = f"{parent_key}.{k}" if parent_key else k
            if isinstance(v, dict):
                items.update(flatten_json(v, new_key))
            else:
                items[new_key] = v
    elif isinstance(data, list):
        for i, v in enumerate(data):
            new_key = f"{parent_key}[{i}]"
            if isinstance(v, dict):
                items.update(flatten_json(v, new_key))
            else:
                items[new_key] = v
    return items


def extract_fields(obj, prefix=""):
    """
    Liệt kê tất cả các trường trong JSON (đệ quy) để hiển thị cho người dùng chọn
    """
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
    """
    Phân tích headers từ string JSON trong Excel
    """
    headers = {}
    if headers_raw and isinstance(headers_raw, str):
        try:
            headers = json.loads(headers_raw)
        except:
            pass
    if body_type == "form-data":
        headers.pop("Content-Type", None)
    return headers


def parse_body(body_type, body_raw):
    """
    Phân tích body từ string trong Excel
    Hỗ trợ JSON, form-data, urlencoded, raw
    """
    if not body_raw:
        return None, None

    if body_type == "json":
        try:
            return "json", json.loads(body_raw)
        except:
            return None, None

    if body_type == "x-www-form-urlencoded":
        try:
            return "data", json.loads(body_raw)
        except:
            return None, None

    if body_type == "raw":
        return "data", body_raw

    if body_type == "form-data":
        data = {}
        files = {}
        try:
            body = json.loads(body_raw)
            for k, v in body.items():
                if isinstance(v, str) and v.startswith("@"):
                    file_path = v[1:]
                    if not os.path.exists(file_path):
                        raise FileNotFoundError(
                            f"File không tồn tại: {file_path}")
                    files[k] = open(file_path, "rb")
                else:
                    data[k] = str(v)
            return "form-data", (data, files)
        except:
            return None, None

    return None, None


def parse_curl_command(curl_str):
    result = {
        "method": "GET",
        "url": "",
        "headers": {},
        "json": None,
        "data": None
    }

    # Chuẩn hóa cURL
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # Tìm method
    method_match = re.search(r"--request\s+['\"]?([A-Z]+)['\"]?", curl_str)
    if method_match:
        result["method"] = method_match.group(1)
    elif re.search(r"--data-raw|--data|-d", curl_str):
        result["method"] = "POST"

    # Tìm URL
    url_match = re.search(r"curl\s+['\"]?(https?://[^\s'\"]+)", curl_str)
    if url_match:
        result["url"] = url_match.group(1)
    else:
        url_match = re.search(r'(https?://[^\s]+)', curl_str)
        if url_match:
            result["url"] = url_match.group(1)

    # Tìm headers
    headers_matches = re.findall(r"-H\s+['\"]([^'\"]+)['\"]", curl_str)
    for h in headers_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            result["headers"][key.strip()] = value.strip()

    # Tìm body: --data-raw '...' (dấu nháy đơn hoặc kép)
    body_match = re.search(
        r"--data-raw\s+['\"](.*?)['\"](?:\s|$|--)", curl_str, re.DOTALL)
    if not body_match:
        body_match = re.search(
            r"--data\s+['\"](.*?)['\"](?:\s|$|--)", curl_str, re.DOTALL)
    if not body_match:
        body_match = re.search(
            r"-d\s+['\"](.*?)['\"](?:\s|$|--)", curl_str, re.DOTALL)

    if body_match:
        body = body_match.group(1).strip()
        # Nếu có Content-Type JSON → parse JSON
        content_type = result["headers"].get(
            "content-type", result["headers"].get("Content-Type", ""))
        if "application/json" in content_type.lower():
            try:
                result["json"] = json.loads(body)
            except json.JSONDecodeError as e:
                print("JSON Parse Error:", e)
                result["data"] = body
        else:
            result["data"] = body

    return result

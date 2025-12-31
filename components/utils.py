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
    # Method — match -X linh hoạt hơn: có/không dấu nháy, khoảng trắng thừa
    method_match = re.search(
        r"-X\s*['\"]?([A-Z]+)['\"]?", curl_str, re.IGNORECASE)
    if method_match:
        result["method"] = method_match.group(1).upper()
    else:
        # Chỉ fallback POST nếu không có -X
        if re.search(r"--data-raw|--data|-d", curl_str, re.IGNORECASE):
            result["method"] = "POST"
        else:
            result["method"] = "GET"
    # URL
    url_match = re.search(r"curl\s+['\"](https?://[^'\"]+)['\"]", curl_str)
    if url_match:
        result["url"] = url_match.group(1)
    else:
        url_fallback = re.search(r"curl\s+(https?://[^\s'\"]+)", curl_str)
        if url_fallback:
            result["url"] = url_fallback.group(1)
        else:
            raise ValueError("Không tìm thấy URL")

    # Headers
    header_matches = re.findall(r"-H\s+['\"]([^'\"]+?)['\"]", curl_str)
    for h in header_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            result["headers"][key.strip()] = value.strip()

    # Body — XỬ LÝ CỰC KỸ CHO TRƯỜNG HỢP PHỨC TẠP (SQL injection, $', escape)
    body = None

    # 1. Ưu tiên cao: --data-raw "..."
    match = re.search(r"--data-raw\s+[\"']({.*?})$", curl_str, re.DOTALL)
    if match:
        body = match.group(1).strip()
    else:
        # 2. --data-raw '...'
        match = re.search(r"--data-raw\s+'({.*?})'$", curl_str, re.DOTALL)
        if match:
            body = match.group(1).strip()

    # 3. Trường hợp $'...' (bash ANSI-C quoting) - phổ biến khi copy từ terminal
    if not body:
        ansi_match = re.search(
            r"--data-raw\s+\$'([\s\S]*?)'\s*(?:--|$)", curl_str)
        if ansi_match:
            body = ansi_match.group(1)

    # 4. Fallback: lấy từ sau --data-raw đến cuối hoặc --insecure
    if not body:
        pos = curl_str.rfind("--data-raw")
        if pos == -1:
            pos = curl_str.rfind("-d")
        if pos != -1:
            remaining = curl_str[pos + len(
                "--data-raw") if "--data-raw" in curl_str[pos:] else pos + len("-d"):].strip()
            # Loại bỏ dấu nháy đầu và $ nếu có
            if remaining.startswith(("$", "'", '"')):
                remaining = remaining.lstrip("$'\"")
            # Lấy đến dấu nháy đóng hoặc --insecure hoặc cuối
            quote = remaining[0] if remaining and remaining[0] in (
                "'", '"') else None
            end_pos = len(remaining)
            if quote:
                end_pos = remaining.find(quote, 1)
                if end_pos == -1:
                    end_pos = len(remaining)
            insecure_pos = remaining.find("--insecure")
            if insecure_pos != -1 and insecure_pos < end_pos:
                end_pos = insecure_pos
            body = remaining[:end_pos].strip()

    # Xử lý body
    if body:
        # Unescape bash common escapes
        body = body.replace("\\'", "'").replace('\\"', '"').replace(
            '\\n', '\n').replace('\\t', '\t').replace('\\\\', '\\')
        # Loại bỏ dấu nháy thừa đầu/cuối nếu còn
        body = body.strip("'\"")

        content_type = result["headers"].get(
            "Content-Type", result["headers"].get("content-type", "")).lower()
        if "application/json" in content_type:
            try:
                result["json"] = json.loads(body)
            except json.JSONDecodeError:
                # giữ nguyên cho negative case (SQL injection, JSON sai cố tình)
                result["data"] = body
        else:
            result["data"] = body

    return result

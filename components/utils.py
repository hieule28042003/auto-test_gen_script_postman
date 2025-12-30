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

    # Chuẩn hóa: loại bỏ xuống dòng và backslash
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # Tìm method
    if re.search(r"-X\s+POST", curl_str, re.IGNORECASE):
        result["method"] = "POST"
    elif re.search(r"--data-raw|--data|-d", curl_str, re.IGNORECASE):
        result["method"] = "POST"

    # Tìm URL
    url_match = re.search(r"curl\s+['\"](https?://[^'\"]+)['\"]", curl_str)
    if url_match:
        result["url"] = url_match.group(1)
    else:
        url_fallback = re.search(r"curl\s+(https?://[^\s'\"]+)", curl_str)
        if url_fallback:
            result["url"] = url_fallback.group(1)
        else:
            raise ValueError("Không tìm thấy URL")

    # Tìm headers
    header_matches = re.findall(r"-H\s+['\"]([^'\"]+?)['\"]", curl_str)
    for h in header_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            result["headers"][key.strip()] = value.strip()

    # Tìm body — ƯU TIÊN CAO NHẤT: regex chính xác với dấu nháy
    body = None

    # Trường hợp chuẩn: --data-raw '...' hoặc "..."
    for quote in ["'", '"']:
        pattern = fr"--data-raw\s+{quote}({{.*?}}|[\s\S]*?){quote}(?:\s|$|--)"
        match = re.search(pattern, curl_str)
        if match:
            body = match.group(1)
            break

    # Nếu không tìm thấy, thử -d
    if not body:
        for quote in ["'", '"']:
            pattern = fr"-d\s+{quote}({{.*?}}|[\s\S]*?){quote}(?:\s|$|--)"
            match = re.search(pattern, curl_str)
            if match:
                body = match.group(1)
                break

    # Fallback cuối cùng: cắt thủ công từ vị trí flag đến flag tiếp theo
    if not body:
        flags = ["--data-raw", "-d"]
        start_pos = -1
        used_flag = ""
        for flag in flags:
            pos = curl_str.find(flag)
            if pos != -1 and (start_pos == -1 or pos > start_pos):
                start_pos = pos
                used_flag = flag

        if start_pos != -1:
            remaining = curl_str[start_pos + len(used_flag):].strip()
            # Loại bỏ dấu nháy đầu nếu có
            if remaining.startswith(("'", '"')):
                remaining = remaining[1:]
            # Tìm dấu nháy đóng tương ứng hoặc flag cuối (--insecure)
            quote_char = remaining[0] if remaining and remaining[0] in (
                "'", '"') else None
            end_pos = -1
            if quote_char:
                end_pos = remaining.find(quote_char, 1)
            # Nếu không có đóng hoặc có --insecure
            insecure_pos = remaining.find("--insecure")
            if insecure_pos != -1 and (end_pos == -1 or insecure_pos < end_pos):
                end_pos = insecure_pos
            if end_pos != -1:
                body = remaining[:end_pos].strip()
            else:
                body = remaining.strip()

    # Xử lý body
    if body:
        # Loại bỏ dấu nháy thừa đầu/cuối nếu còn sót
        body = body.strip("'\"")
        content_type = result["headers"].get(
            "Content-Type", result["headers"].get("content-type", "")).lower()
        if "application/json" in content_type:
            try:
                result["json"] = json.loads(body)
            except json.JSONDecodeError:
                result["data"] = body
        else:
            result["data"] = body

    return result

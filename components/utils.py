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
        "data": None,
        "formdata": None,
        "urlencoded": None,
        "body_type": "none"
    }

    # Chuẩn hóa curl string
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # === METHOD ===
    method_match = re.search(
        r"-X\s*['\"]?([A-Z]+)['\"]?", curl_str, re.IGNORECASE)
    if method_match:
        result["method"] = method_match.group(1).upper()
    elif re.search(r"--data-raw|--data|-d", curl_str, re.IGNORECASE):
        result["method"] = "POST"

    # === URL ===
    url_match = re.search(r"curl\s+['\"](https?://[^'\"]+)['\"]", curl_str)
    if url_match:
        result["url"] = url_match.group(1).strip()
    else:
        fallback = re.search(r"curl\s+(https?://[^\s'\"]+)", curl_str)
        if fallback:
            result["url"] = fallback.group(1).strip()
        else:
            raise ValueError("Không tìm thấy URL trong cURL")

    # === HEADERS ===
    header_matches = re.findall(r"-H\s+['\"]([^'\"]+?)['\"]", curl_str)
    for h in header_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            result["headers"][key.strip()] = value.strip()

    # === LẤY CONTENT-TYPE SỚM ===
    content_type = ""
    for key, val in result["headers"].items():
        if key.lower() == "content-type":
            content_type = val.lower()
            break

    # === BODY ===
    body = None

    # Case 1: --data-raw $'content here' (phổ biến nhất khi copy từ terminal)
    ansi_match = re.search(
        r"--data-raw\s+\$'([\s\S]*?)'\s*(?:\\|$|--|$)", curl_str, re.MULTILINE)
    if ansi_match:
        body = ansi_match.group(1)
        print("DEBUG: Extracted from $'...'")

    # Case 2: --data-raw "content" hoặc 'content'
    if not body:
        quote_match = re.search(
            r"--data-raw\s+[\"']([\s\S]*?)[\"']\s*(?:\\|$|--|$)", curl_str)
        if quote_match:
            body = quote_match.group(1)

    # Case 3: Fallback – lấy phần sau --data-raw hoặc -d
    if not body:
        pos = curl_str.rfind("--data-raw")
        if pos == -1:
            pos = curl_str.rfind("-d")
        if pos != -1:
            remaining = curl_str[pos:].strip()
            remaining = re.sub(r"^--data-raw\s*|\s*-d\s*",
                               "", remaining).strip()
            remaining = remaining.strip("'\"$")
            cut_pos = remaining.find(" --")
            if cut_pos != -1:
                remaining = remaining[:cut_pos]
            body = remaining.strip()

    # Debug extract body
    print(f"DEBUG: Body extracted length: {len(body) if body else 0}")
    print(f"DEBUG: First 300 chars: {repr(body[:300]) if body else 'None'}")
    print(f"DEBUG: Content-Type: {content_type}")

    # Unescape bash escapes – quan trọng thứ tự: \r trước \n
    # Unescape + FIX rn → \r\n (bug phổ biến nhất khi copy cURL từ Chrome/Edge DevTools)
    if body:
        body = body.replace("rn", "\r\n")  # Fix chính

        body = (body.replace("\\r", "\r")
                    .replace("\\n", "\n")
                    .replace("\\t", "\t")
                    .replace("\\'", "'")
                    .replace('\\"', '"')
                    .replace('\\\\', '\\'))

        # Dòng này sẽ cho thấy \r\n thật
        print(
            f"DEBUG: After fix 'rn' -> \\r\\n - First 300 chars: {repr(body[:300])}")

        # === XỬ LÝ THEO CONTENT-TYPE ===
        if "multipart/form-data" in content_type:
            parsed_form = parse_multipart_body(body)
            if parsed_form:
                result["formdata"] = parsed_form
                result["body_type"] = "formdata"
            else:
                result["data"] = body
                result["body_type"] = "raw"

        elif "application/x-www-form-urlencoded" in content_type:
            try:
                from urllib.parse import parse_qs
                parsed = parse_qs(body)
                result["urlencoded"] = {k: v[0] if len(
                    v) == 1 else v for k, v in parsed.items()}
                result["body_type"] = "urlencoded"
            except:
                result["data"] = body
                result["body_type"] = "raw"

        elif "application/json" in content_type or body.strip().startswith(("{", "[")):
            try:
                result["json"] = json.loads(body)
                result["body_type"] = "json"
            except json.JSONDecodeError:
                result["data"] = body
                result["body_type"] = "raw"

        else:
            result["data"] = body
            result["body_type"] = "raw"

    return result


def parse_multipart_body(data_raw_content, content_type_header=""):
    """
    Parse multipart/form-data chính xác cao với boundary từ header hoặc body
    """
    import re

    if not data_raw_content or "Content-Disposition: form-data;" not in data_raw_content:
        return None

    boundary = None

    # 1. Ưu tiên lấy boundary từ Content-Type header (chính xác nhất)
    if content_type_header:
        boundary_match = re.search(
            r"boundary=(--?[^\s;]+)", content_type_header, re.IGNORECASE)
        if boundary_match:
            boundary = "--" + boundary_match.group(1).lstrip('-')

    # 2. Fallback lấy từ dòng đầu body
    if not boundary:
        first_line_match = re.search(r"^([^\r\n]+)", data_raw_content)
        if first_line_match:
            boundary = first_line_match.group(1).strip()

    if not boundary:
        return None

    print(f"DEBUG: Using boundary: {boundary}")

    parts = {}

    # Split và bỏ phần đầu + phần cuối (--\r\n)
    raw_parts = re.split(re.escape(boundary), data_raw_content)[1:-1]

    for part in raw_parts:
        # Bỏ \r\n đầu nếu có
        part = part.lstrip("\r\n")

        if "Content-Disposition: form-data;" not in part:
            continue

        # Lấy name
        name_match = re.search(r'name="([^"]+)"', part)
        if not name_match:
            continue
        name = name_match.group(1)

        # Lấy value: từ sau \r\n\r\n đến trước \r\n hoặc kết thúc
        value_match = re.search(r"\r\n\r\n(.*)", part, re.DOTALL)
        value = value_match.group(1).strip() if value_match else ""

        # Nếu value kết thúc bằng \r\n-- thì bỏ
        value = value.rstrip("\r\n-")

        parts[name] = value

    # Xem 10 field đầu
    print(f"DEBUG: Parsed {len(parts)} fields: {list(parts.keys())[:10]}...")

    return parts if parts else None

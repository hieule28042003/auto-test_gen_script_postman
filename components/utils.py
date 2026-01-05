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

    # Chuẩn hóa curl string: loại bỏ line break và backslash thừa
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # === METHOD ===
    method_match = re.search(r"-X\s*['\"]?([A-Z]+)['\"]?", curl_str, re.IGNORECASE)
    if method_match:
        result["method"] = method_match.group(1).upper()
    elif re.search(r"--data-raw|--data|-d", curl_str, re.IGNORECASE):
        result["method"] = "POST"

    # === URL ===
    # Case 1: có curl và URL trong dấu nháy đơn hoặc kép
    url_match = re.search(r"curl\s+['\"](https?://[^'\"]+)['\"]", curl_str)
    if url_match:
        result["url"] = url_match.group(1).strip()
    else:
        # Case 2: có curl nhưng URL không có dấu nháy
        fallback1 = re.search(r"curl\s+(https?://[^\s'\"]+)", curl_str)
        if fallback1:
            result["url"] = fallback1.group(1).strip()
        else:
            # Case 3: không có từ "curl" ở đầu (cURL copy từ Chrome/Edge DevTools)
            fallback2 = re.search(r"(https?://[^\s'\"]+)", curl_str)
            if fallback2:
                result["url"] = fallback2.group(1).strip("'\"")
            else:
                raise ValueError("Không tìm thấy URL trong cURL")

    # === HEADERS ===
    header_matches = re.findall(r"-H\s+['\"]([^'\"]+?)['\"]", curl_str)
    for h in header_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            key = key.strip()
            value = value.strip()
            result["headers"][key] = value

    # Xóa Content-Type để requests tự sinh boundary khi cần
    result["headers"].pop("Content-Type", None)
    result["headers"].pop("content-type", None)

    # === BODY ===
    body = None

    # Case 1: --data-raw $'content here'
    ansi_match = re.search(r"--data-raw\s+\$'([\s\S]*?)'\s*(?:\\|$|--|$)", curl_str, re.MULTILINE)
    if ansi_match:
        body = ansi_match.group(1)

    # Case 2: --data-raw "content" hoặc 'content'
    if not body:
        quote_match = re.search(r"--data-raw\s+[\"']([\s\S]*?)[\"']\s*(?:\\|$|--|$)", curl_str)
        if quote_match:
            body = quote_match.group(1)

    # Case 3: Fallback lấy sau --data-raw hoặc -d
    if not body:
        pos = curl_str.rfind("--data-raw")
        if pos == -1:
            pos = curl_str.rfind("-d")
        if pos != -1:
            remaining = curl_str[pos:].strip()
            remaining = re.sub(r"^--data-raw\s*|\s*-d\s*", "", remaining).strip()
            remaining = remaining.strip("'\"$")
            cut_pos = remaining.find(" --")
            if cut_pos != -1:
                remaining = remaining[:cut_pos]
            body = remaining.strip()

    if body:
        # Fix lỗi rn → \r\n khi copy từ Chrome
        body = body.replace("rn", "\r\n")

        # Unescape bash
        body = (body.replace("\\r", "\r")
                    .replace("\\n", "\n")
                    .replace("\\t", "\t")
                    .replace("\\'", "'")
                    .replace('\\"', '"')
                    .replace('\\\\', '\\'))

        stripped_body = body.strip()

        if stripped_body.startswith(("{", "[")):
            try:
                result["json"] = json.loads(body)
                result["body_type"] = "json"
            except json.JSONDecodeError:
                result["data"] = body
                result["body_type"] = "raw"
        elif "Content-Disposition: form-data;" in body:
            # Truyền cả header Content-Type để lấy boundary chính xác hơn
            content_type_header = result["headers"].get("Content-Type", "") or result["headers"].get("content-type", "")
            parsed_form = parse_multipart_body(body, content_type_header)
            if parsed_form:
                result["formdata"] = parsed_form
                result["body_type"] = "form-data"  # chú ý: phải đúng "form-data" (có dấu gạch ngang)
            else:
                result["data"] = body
                result["body_type"] = "raw"
        elif "=" in stripped_body and "&" in stripped_body:
            try:
                from urllib.parse import parse_qs
                parsed = parse_qs(body)
                result["urlencoded"] = {k: v[0] if len(v) == 1 else v for k, v in parsed.items()}
                result["body_type"] = "urlencoded"
            except:
                result["data"] = body
                result["body_type"] = "raw"
        else:
            result["data"] = body
            result["body_type"] = "raw"

    # Bảo vệ method cuối cùng luôn hợp lệ
    VALID_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    if result["method"] not in VALID_METHODS:
        result["method"] = "POST" if (result.get("json") or result.get("data")) else "GET"

    return result

def parse_multipart_body(data_raw_content, content_type_header=""):
    """
    Parse multipart/form-data và trả về dict với cấu trúc chuẩn cho editor:
    { "field_name": { "value": "giá trị", "type": "Text", "desc": "" } }
    """
    import re

    if not data_raw_content or "Content-Disposition: form-data;" not in data_raw_content:
        return None

    boundary = None

    # Lấy boundary từ header nếu có
    if content_type_header:
        boundary_match = re.search(r"boundary=(--?[^\s;]+)", content_type_header, re.IGNORECASE)
        if boundary_match:
            boundary = "--" + boundary_match.group(1).lstrip('-')

    # Nếu không có thì lấy từ dòng đầu của body
    if not boundary:
        first_line_match = re.search(r"^([^\r\n]+)", data_raw_content)
        if first_line_match:
            boundary = first_line_match.group(1).strip()

    if not boundary:
        return None

    parts = {}
    raw_parts = re.split(re.escape(boundary), data_raw_content)[1:-1]

    for part in raw_parts:
        part = part.lstrip("\r\n")

        if "Content-Disposition: form-data;" not in part:
            continue

        # Lấy name
        name_match = re.search(r'name="([^"]+)"', part)
        if not name_match:
            continue
        name = name_match.group(1)

        # Kiểm tra có filename không → là File
        filename_match = re.search(r'filename="([^"]*)"', part)
        if filename_match and filename_match.group(1):
            # Đây là file → để lại value rỗng, type = File
            parts[name] = {
                "value": filename_match.group(1),
                "type": "File",
                "desc": "",
                "uploaded_file": None  # sẽ được user upload sau
            }
            # Lấy nội dung file nếu cần (nhưng thường không cần vì user sẽ re-upload)
            continue

        # Không phải file → lấy value text
        value_match = re.search(r"\r\n\r\n(.*)", part, re.DOTALL)
        value = value_match.group(1).strip() if value_match else ""
        value = value.rstrip("\r\n-").strip()

        parts[name] = {
            "value": value,
            "type": "Text",
            "desc": ""
        }

    return parts if parts else None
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


def parse_multipart_body(data_raw_content, content_type_header=""):
    """
    Parse multipart/form-data và trả về dict chuẩn cho editor
    """
    import re

    if not data_raw_content or "Content-Disposition: form-data;" not in data_raw_content:
        return None

    boundary = None
    if content_type_header:
        boundary_match = re.search(r"boundary=(--?[^\s;]+)", content_type_header, re.IGNORECASE)
        if boundary_match:
            boundary = "--" + boundary_match.group(1).lstrip('-')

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

        name_match = re.search(r'name="([^"]+)"', part)
        if not name_match:
            continue
        name = name_match.group(1)

        filename_match = re.search(r'filename="([^"]*)"', part)
        if filename_match and filename_match.group(1).strip():
            parts[name] = {
                "value": filename_match.group(1).strip(),
                "type": "File",
                "desc": "",
                "uploaded_file": None
            }
            continue

        value_match = re.search(r"\r\n\r\n(.*)", part, re.DOTALL)
        value = value_match.group(1).strip() if value_match else ""
        value = value.rstrip("\r\n-").strip()

        parts[name] = {
            "value": value,
            "type": "Text",
            "desc": ""
        }

    return parts if parts else None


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

    # Chuẩn hóa dòng
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # === METHOD ===
    method_match = re.search(r"-X\s+['\"]?([A-Z]+)['\"]?", curl_str, re.IGNORECASE)
    if method_match:
        result["method"] = method_match.group(1).upper()
    elif re.search(r"--data-raw|--data|-d|--data", curl_str, re.IGNORECASE):
        result["method"] = "POST"

    # === URL ===
    url_match = re.search(r"curl\s+['\"](https?://[^'\"]+)['\"]", curl_str)
    if url_match:
        result["url"] = url_match.group(1).strip()
    else:
        fallback_url = re.search(r"curl\s+(https?://[^\s'\"]+)", curl_str)
        if fallback_url:
            result["url"] = fallback_url.group(1).strip()
        else:
            any_url = re.search(r"(https?://[^\s'\"]+)", curl_str)
            if any_url:
                result["url"] = any_url.group(1).strip("'\"")
            else:
                raise ValueError("Không tìm thấy URL trong cURL")

    # === HEADERS ===
    header_matches = re.findall(r"-H\s+['\"]([^'\"]+?)['\"]", curl_str, re.DOTALL) + \
                     re.findall(r"--header\s+['\"]([^'\"]+?)['\"]", curl_str, re.DOTALL)
    for h in header_matches:
        if ':' in h:
            key, value = h.split(':', 1)
            result["headers"][key.strip()] = value.strip()

    # === COOKIE (-b) ===
    cookie_match = re.search(r"-b\s+['\"]([^'\"]+?)['\"]", curl_str)
    if cookie_match:
        result["headers"]["Cookie"] = cookie_match.group(1).strip()

    # === BODY ===
    body = None

    # Case 1: --data-raw $'...' (Chrome)
    ansi_body = re.search(r"--data-raw\s+\$'([\s\S]*?)'\s*(?:--|$|-H|$)", curl_str)
    if ansi_body:
        body = ansi_body.group(1)

    # Case 2: --data-raw "..." hoặc '...'
    if not body:
        quote_body = re.search(r"--data-raw\s+[\"']([\s\S]*?)[\"']\s*(?:--|$|-H|$)", curl_str)
        if quote_body:
            body = quote_body.group(1)

    # Case 3: --data (Postman)
    if not body:
        pos = curl_str.find("--data")
        if pos != -1:
            remaining = curl_str[pos + len("--data"):].strip()
            remaining = re.sub(r"^['\"]", "", remaining).strip()
            cut = min([remaining.find(x) for x in [" -H ", " --header ", " --"] if remaining.find(x) != -1] or [len(remaining)])
            body = remaining[:cut].strip("'\"")

    if body:
        # Unescape
        body = body.replace("rn", "\r\n")
        body = body.replace("\\r", "\r").replace("\\n", "\n").replace("\\t", "\t") \
                   .replace("\\'", "'").replace('\\"', '"').replace('\\\\', '\\')

        stripped = body.strip()

        # Multipart
        if "Content-Disposition: form-data;" in body:
            ct_header = result["headers"].get("Content-Type", "") or result["headers"].get("content-type", "")
            parsed_form = parse_multipart_body(body, ct_header)
            if parsed_form:
                result["formdata"] = parsed_form
                result["body_type"] = "form-data"
                result["headers"].pop("Content-Type", None)
                result["headers"].pop("content-type", None)
            else:
                result["data"] = body
                result["body_type"] = "raw"

        # JSON hoặc Object Literal (từ Postman)
        elif stripped.startswith(("{", "[")):
            # Thử parse JSON chuẩn trước
            try:
                result["json"] = json.loads(body)
                result["body_type"] = "raw"
            except json.JSONDecodeError:
                # Nếu lỗi → có thể là Object Literal → tự động thêm dấu nháy quanh key
                try:
                    # Regex: thay "key: value" → "key": value
                    # Chỉ áp dụng cho key là chữ/số/gạch dưới, không có dấu nháy
                    fixed_body = re.sub(r"(\b\w+?\b)\s*:", r'"\1":', body)
                    # Thêm xử lý trường hợp có dấu cách thừa hoặc comment (nếu có)
                    fixed_body = re.sub(r",\s*}", "}", fixed_body)
                    fixed_body = re.sub(r",\s*]", "]", fixed_body)

                    result["json"] = json.loads(fixed_body)
                    result["body_type"] = "raw"
                    # Body trong editor sẽ hiển thị đẹp (có dấu nháy)
                except:
                    # Vẫn lỗi → để raw
                    result["data"] = body
                    result["body_type"] = "raw"

        # Raw khác
        else:
            result["data"] = body
            result["body_type"] = "raw"

    # Bảo vệ method
    VALID_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    if result["method"] not in VALID_METHODS:
        has_body = result.get("formdata") or result.get("json") or result.get("data")
        result["method"] = "POST" if has_body else "GET"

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

# Hàm resolve $ref trong Swagger/OpenAPI
def resolve_ref(obj, swagger_data):
    if isinstance(obj, dict) and "$ref" in obj:
        ref_path = obj["$ref"]
        if ref_path.startswith("#/"):
            parts = ref_path[2:].split("/")
            current = swagger_data
            for part in parts:
                current = current.get(part, {})
            return current  # Trả về schema thực tế
    if isinstance(obj, dict):
        return {k: resolve_ref(v, swagger_data) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_ref(item, swagger_data) for item in obj]
    return obj
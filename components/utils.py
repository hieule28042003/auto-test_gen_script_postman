# components/utils.py
import re
import json
from urllib.parse import urlparse

DEBUG_MODE = False  # Đặt thành True để bật debug


def debug_print(message):
    """In debug message nếu DEBUG_MODE là True"""
    if DEBUG_MODE:
        print(message)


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


def unflatten_dict(flat: dict) -> dict:
    """
    Chuyển dict phẳng dạng {'Category.Id': 0, 'Category.Name': 'test'}
    thành dict lồng {'Category': {'Id': 0, 'Name': 'test'}}.
    Các key không chứa dấu chấm giữ nguyên.
    """
    result = {}
    for key, value in flat.items():
        parts = key.split(".")
        node = result
        for part in parts[:-1]:
            if part not in node or not isinstance(node[part], dict):
                node[part] = {}
            node = node[part]
        node[parts[-1]] = value
    return result


def normalize_json_path(path: str) -> str:
    """Chuẩn hóa path mảng về dạng [] để dễ so sánh/merge."""
    if not isinstance(path, str):
        return path
    return re.sub(r"\[\d+\]", "[]", path)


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
        boundary_match = re.search(
            r"boundary=(--?[^\s;]+)", content_type_header, re.IGNORECASE)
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

    # Chuẩn hóa dòng: chỉ gộp các backslash xuống dòng, không xóa toàn bộ backslash trong nội dung
    curl_str = re.sub(r"\\\r?\n\s*", " ", curl_str).strip()

    # === METHOD ===
    method_match = re.search(
        r"-X\s+['\"]?([A-Z]+)['\"]?", curl_str, re.IGNORECASE)
    if method_match:
        result["method"] = method_match.group(1).upper()
    elif re.search(r"--data-raw|--data(?!-)|(?<![a-zA-Z0-9])-d(?![a-zA-Z0-9])", curl_str, re.IGNORECASE):
        result["method"] = "POST"
    elif re.search(r"(?:--form|-F)\s", curl_str, re.IGNORECASE):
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
    ansi_body = re.search(
        r"--data-raw\s+\$'([\s\S]*?)'\s*(?:--|$|-H|$)", curl_str)
    if ansi_body:
        body = ansi_body.group(1)

    # Case 2: --data-raw "..." hoặc '...'
    if not body:
        quote_body = re.search(
            r"--data-raw\s+[\"']([\s\S]*?)[\"']\s*(?:--|$|-H|$)", curl_str)
        if quote_body:
            body = quote_body.group(1)

    # Case 3: --data (Postman)
    if not body:
        pos = curl_str.find("--data")
        if pos != -1:
            remaining = curl_str[pos + len("--data"):].strip()
            remaining = re.sub(r"^['\"]", "", remaining).strip()
            cut = min([remaining.find(x) for x in [" -H ", " --header ",
                      " --"] if remaining.find(x) != -1] or [len(remaining)])
            body = remaining[:cut].strip("'\"")

    # Case 4: -F/--form (multipart form data from curl)
    if not body:
        form_fields = {}
        form_matches = re.findall(
            r"(?:-F|--form)\s+(?:'([^']*)'|\"([^\"]*)\"|([^\s]+))",
            curl_str
        )
        if form_matches:
            for m in form_matches:
                raw = next((x for x in m if x), "").strip()
                if not raw or "=" not in raw:
                    continue
                name, value = raw.split("=", 1)
                name = name.strip()
                value = value.strip()

                if value.startswith("@"):
                    file_spec = value[1:]
                    file_name = file_spec.split(";", 1)[0].strip()
                    form_fields[name] = {
                        "value": file_name,
                        "type": "File",
                        "desc": "",
                        "uploaded_file": None
                    }
                else:
                    # Strip outer double-quotes + unescape \" → " (curl JSON form field pattern)
                    if value.startswith('"') and value.endswith('"') and len(value) > 1:
                        inner = value[1:-1].replace('\\"', '"').replace('\\\\', '\\')
                        try:
                            json.loads(inner)
                            value = inner  # valid JSON inside quotes → use unquoted form
                        except json.JSONDecodeError:
                            pass  # keep original
                    form_fields[name] = {
                        "value": value,
                        "type": "Text",
                        "desc": ""
                    }

            if form_fields:
                result["formdata"] = form_fields
                result["body_type"] = "form-data"

    if body:
        # Unescape
        # Chỉ unescape các chuỗi escape hợp lệ, tránh thay thế nhầm "rn" trong từ như "username"
        body = body.replace("\\r\\n", "\r\n")
        body = body.replace("\\r", "\r").replace("\\n", "\n").replace("\\t", "\t") \
            .replace("\\'", "'").replace('\\"', '"').replace('\\\\', '\\')

        stripped = body.strip()

        # Multipart
        if "Content-Disposition: form-data;" in body:
            ct_header = result["headers"].get(
                "Content-Type", "") or result["headers"].get("content-type", "")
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
    VALID_METHODS = ["GET", "POST", "PUT",
                     "PATCH", "DELETE", "HEAD", "OPTIONS"]
    if result["method"] not in VALID_METHODS:
        has_body = result.get("formdata") or result.get(
            "json") or result.get("data")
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
        boundary_match = re.search(
            r"boundary=(--?[^\s;]+)", content_type_header, re.IGNORECASE)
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


def resolve_ref(swagger_data, ref_path):
    """Resolve $ref trong Swagger - FIXED VERSION với debug có kiểm soát"""

    if not ref_path or not isinstance(ref_path, str):
        return {}

    # Remove #/ nếu có
    if ref_path.startswith("#/"):
        ref_path = ref_path[2:]

    # Split path
    parts = ref_path.split("/")

    # Traverse swagger_data
    current = swagger_data
    for i, part in enumerate(parts):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            # Không in debug quá nhiều, chỉ in khi cần thiết
            if i == 0 and part == "components":
                # Đây là lỗi phổ biến, debug ngắn gọn
                # print(f"DEBUG resolve_ref: Cannot find '{part}' in swagger_data")
                print(
                    f"  Available top-level keys: {list(swagger_data.keys())}")
            return {}

    # Chỉ in debug ngắn gọn
    # print(f"DEBUG resolve_ref: Successfully resolved {ref_path}")
    if isinstance(current, dict):
        # Chỉ in số lượng keys, không in toàn bộ content
        # print(f"  Type: dict with {len(current)} keys")
        if len(current) < 10:  # Chỉ in keys nếu ít
            print(f"  Keys: {list(current.keys())}")

    return current


def merge_schema_and_body(swagger_data, method, url, body_example, source_preference="response"):
    """
    Merge fields với ưu tiên theo source_preference:
    - "response": Ưu tiên body thực tế trước (mặc định)
    - "swagger": Ưu tiên Swagger schema trước
    - "both": Kết hợp cả hai (Swagger metadata + body values)
    """
    print(
        f"DEBUG merge_schema_and_body: source_preference={source_preference}")

    merged = {}

    # ==================== TÌM SCHEMA CHO ENDPOINT HIỆN TẠI ====================
    request_schema_name = None
    request_schema_fields = set()

    if swagger_data:
        request_schema_name = find_request_schema_for_endpoint(
            swagger_data, method, url)
        if request_schema_name and request_schema_name != "inline_schema":
            request_schema_fields = get_all_fields_from_schema(
                swagger_data, request_schema_name)
            print(
                f"DEBUG: Found schema '{request_schema_name}' with {len(request_schema_fields)} fields: {request_schema_fields}")

    # Chuẩn hóa body để so khớp với swagger (flatten + chuẩn hóa index mảng)
    body_flat = {}
    if isinstance(body_example, dict):
        body_flat = {normalize_json_path(k): v
                     for k, v in flatten_json(body_example).items()}

    def _is_request_field(field_path: str) -> bool:
        base_field = field_path.split('.')[0].split('[')[0]
        return field_path in request_schema_fields or base_field in request_schema_fields

    # ==================== XỬ LÝ THEO SOURCE PREFERENCE ====================
    if source_preference == "swagger" and swagger_data and request_schema_name:
        # ==================== ƯU TIÊN SWAGGER TRƯỚC ====================
        print(f"DEBUG: Ưu tiên lấy từ Swagger schema '{request_schema_name}'")

        # Lấy tất cả fields từ Swagger schema
        swagger_fields = get_all_swagger_fields(swagger_data, method, url)

        for field_name, swagger_info in swagger_fields.items():
            # Kiểm tra xem field này có trong request schema không
            is_request_field = _is_request_field(field_name)

            field_info = {
                "type": swagger_info.get('type', 'unknown'),
                "required": swagger_info.get('required', False),
                "format": swagger_info.get('format', ""),
                "enum": swagger_info.get('enum', []),
                "min": swagger_info.get('min'),
                "max": swagger_info.get('max'),
                "example": swagger_info.get('example'),
                "description": swagger_info.get('description', ""),
                "ai_hint": "",
                "_in_request_schema": is_request_field,
                "_schema_name": request_schema_name if is_request_field else None,
                "_source": "swagger"
            }

            # Nếu có body example, cập nhật giá trị example
            if body_flat and field_name in body_flat:
                field_info["example"] = body_flat[field_name]
                print(f"DEBUG: Updated example for '{field_name}' from body")

            merged[field_name] = field_info

        print(f"DEBUG: Đã thêm {len(merged)} fields từ Swagger schema")

    elif source_preference == "both" and swagger_data and body_flat:
        # ==================== KẾT HỢP CẢ HAI ====================
        print(f"DEBUG: Kết hợp Swagger metadata + Body values")

        # Lấy từ Swagger trước
        swagger_fields = get_all_swagger_fields(swagger_data, method, url)

        if swagger_fields:
            for field_name, swagger_info in swagger_fields.items():
                # Kiểm tra xem field này có trong request schema không
                is_request_field = _is_request_field(field_name)

                field_info = {
                    "type": swagger_info.get('type', 'unknown'),
                    "required": swagger_info.get('required', False),
                    "format": swagger_info.get('format', ""),
                    "enum": swagger_info.get('enum', []),
                    "min": swagger_info.get('min'),
                    "max": swagger_info.get('max'),
                    "description": swagger_info.get('description', ""),
                    "ai_hint": "",
                    "_in_request_schema": is_request_field,
                    "_schema_name": request_schema_name if is_request_field else None,
                    "_source": "swagger"
                }

                # Ưu tiên example từ body thực tế
                if body_flat and field_name in body_flat:
                    field_info["example"] = body_flat[field_name]
                else:
                    field_info["example"] = swagger_info.get('example')

                merged[field_name] = field_info
                print(
                    f"DEBUG: Added Swagger field '{field_name}' (request: {is_request_field})")

            print(f"DEBUG: Đã thêm {len(swagger_fields)} fields từ Swagger")
        else:
            print("DEBUG: Không có Swagger fields, chỉ dùng body")

        # Thêm các fields có trong body nhưng không có trong Swagger
        if body_flat:
            for field_name, field_value in body_flat.items():
                if field_name not in merged:
                    # Kiểm tra xem field này có trong request schema không
                    is_request_field = _is_request_field(field_name)

                    merged[field_name] = create_field_from_value(field_value)
                    merged[field_name].update({
                        "_in_request_schema": is_request_field,
                        "_schema_name": request_schema_name if is_request_field else None,
                        "_source": "body"
                    })

                    schema_info = get_schema_info_for_field(
                        swagger_data, method, url, field_name)
                    if schema_info:
                        merged[field_name].update({
                            "type": schema_info.get('type', merged[field_name]["type"]),
                            "required": schema_info.get('required', merged[field_name]["required"]),
                            "format": schema_info.get('format', merged[field_name]["format"]),
                            "enum": schema_info.get('enum', merged[field_name]["enum"]),
                            "min": schema_info.get('min', merged[field_name]["min"]),
                            "max": schema_info.get('max', merged[field_name]["max"]),
                            "description": schema_info.get('description', merged[field_name]["description"])
                        })

                    print(
                        f"DEBUG: Added body-only field '{field_name}' (request: {is_request_field})")

            print(f"DEBUG: Đã thêm {len(body_flat)} fields từ body")

        print(f"DEBUG: Tổng cộng {len(merged)} fields (Swagger + Body)")

    else:
        # ==================== ƯU TIÊN RESPONSE THỰC TẾ (MẶC ĐỊNH) ====================
        print("DEBUG: Ưu tiên lấy từ body thực tế")

        if not body_flat:
            print("DEBUG: Không có body example từ cURL")
            return merged

        # Chỉ lấy các fields từ body_example (request thực tế)
        if body_flat:
            for field_name, field_value in body_flat.items():
                # Kiểm tra xem field này có trong request schema không
                is_request_field = _is_request_field(field_name)

                field_info = create_field_from_value(field_value)
                field_info.update({
                    "_in_request_schema": is_request_field,
                    "_schema_name": request_schema_name if is_request_field else None,
                    "_source": "body"
                })

                # Nếu có swagger, thêm thông tin từ schema
                if swagger_data:
                    schema_info = get_schema_info_for_field(
                        swagger_data, method, url, field_name)
                    if schema_info:
                        # Cập nhật thông tin từ schema
                        field_info.update({
                            "type": schema_info.get('type', field_info["type"]),
                            "required": schema_info.get('required', field_info["required"]),
                            "format": schema_info.get('format', field_info["format"]),
                            "enum": schema_info.get('enum', field_info["enum"]),
                            "min": schema_info.get('min'),
                            "max": schema_info.get('max'),
                            "description": schema_info.get('description', field_info["description"])
                        })

                merged[field_name] = field_info
                print(
                    f"DEBUG: Added body field '{field_name}' (request: {is_request_field})")

        print(f"DEBUG: Đã merge {len(merged)} fields từ body thực tế")

    # ==================== THÊM RESPONSE FIELDS (NẾU CÓ) ====================
    # Response fields luôn được thêm từ response thực tế
    # Chúng ta sẽ thêm response fields sau, khi có response

    print(f"DEBUG: Tổng fields sau merge: {len(merged)}")
    return merged


def get_all_swagger_fields_with_fallback(swagger_data, method, url):
    """Lấy fields từ Swagger với fallback methods"""
    fields = get_all_swagger_fields(swagger_data, method, url)

    # Nếu không lấy được fields, thử fallback methods
    if not fields and swagger_data:
        print(f"DEBUG: Không lấy được fields, thử fallback...")

        # Method 1: Tìm tất cả schemas và hiển thị
        if 'components' in swagger_data and 'schemas' in swagger_data['components']:
            schemas = swagger_data['components']['schemas']
            print(f"DEBUG Fallback: Có {len(schemas)} schemas")

            # Hiển thị tất cả schemas để debug
            for schema_name, schema_def in schemas.items():
                print(
                    f"DEBUG Fallback: Schema '{schema_name}': type={schema_def.get('type')}")
                if 'properties' in schema_def:
                    print(
                        f"DEBUG Fallback:   Properties: {list(schema_def['properties'].keys())}")

        # Method 2: Thử tìm schema bằng pattern matching
        endpoint_path = urlparse(url).path
        for path, methods in swagger_data.get('paths', {}).items():
            if method.lower() in methods:
                operation = methods[method.lower()]
                if 'requestBody' in operation:
                    # Tìm $ref
                    content = operation['requestBody'].get('content', {})
                    if 'application/json' in content:
                        schema = content['application/json'].get('schema', {})
                        if '$ref' in schema:
                            ref_path = schema['$ref']
                            print(
                                f"DEBUG Fallback: Found $ref in {path}: {ref_path}")

    return fields


def create_field_from_value(value):
    """Tạo field object từ giá trị - minimal"""
    if isinstance(value, bool):
        field_type = 'boolean'
    elif isinstance(value, (int, float)):
        field_type = 'number'
    elif isinstance(value, str):
        field_type = 'string'
    elif isinstance(value, list):
        field_type = 'array'
    elif isinstance(value, dict):
        field_type = 'object'
    else:
        field_type = 'unknown'

    return {
        "type": field_type,
        "required": False,
        "format": "",
        "enum": [],
        "min": None,
        "max": None,
        "example": value,
        "description": "",
        "ai_hint": ""
    }


def get_all_swagger_fields(swagger_data, method, url):
    """Lấy tất cả fields từ Swagger schema - FIXED với debug có kiểm soát"""
    fields = {}

    if not swagger_data or 'paths' not in swagger_data:
        return fields

    # Tìm path tương ứng
    from urllib.parse import urlparse
    parsed_url = urlparse(url)
    endpoint_path = parsed_url.path

    # Tìm matching path trong Swagger (xử lý basePath)
    base_path = swagger_data.get("basePath", "") if isinstance(
        swagger_data, dict) else ""
    base_path = base_path.rstrip("/") if isinstance(base_path, str) else ""
    endpoint_candidates = {endpoint_path}
    if base_path and endpoint_path.startswith(base_path):
        stripped = endpoint_path[len(base_path):]
        if not stripped.startswith("/"):
            stripped = "/" + stripped
        endpoint_candidates.add(stripped)

    matched_path = None
    for path in swagger_data['paths'].keys():
        if path in endpoint_candidates:
            matched_path = path
            break

    if not matched_path:
        # Chỉ debug khi không tìm thấy
        print(f"DEBUG: Không tìm thấy path {endpoint_path} trong Swagger")
        return fields

    # Lấy operation
    operation = swagger_data['paths'][matched_path].get(method.lower())
    if not operation:
        return fields

    def _flatten_schema(schema_dict, prefix="", required_parent=False):
        result = {}
        if not isinstance(schema_dict, dict):
            return result

        schema_type = schema_dict.get('type')
        required_fields = schema_dict.get('required', []) if isinstance(
            schema_dict.get('required', []), list) else []

        # Resolve $ref sớm nếu có
        if '$ref' in schema_dict:
            schema_dict = resolve_ref(swagger_data, schema_dict['$ref'])
            return _flatten_schema(schema_dict, prefix, required_parent)

        if schema_type == 'object' and 'properties' in schema_dict:
            for prop_name, prop_schema in schema_dict['properties'].items():
                prop_required = required_parent or (
                    prop_name in required_fields)
                prop_path = f"{prefix}.{prop_name}" if prefix else prop_name

                if isinstance(prop_schema, dict) and '$ref' in prop_schema:
                    prop_schema = resolve_ref(
                        swagger_data, prop_schema['$ref'])

                # Nếu là object lồng nhau, flatten tiếp, không thêm field cha để tránh duplicate
                if isinstance(prop_schema, dict) and prop_schema.get('type') == 'object' and 'properties' in prop_schema:
                    result.update(_flatten_schema(prop_schema,
                                                  normalize_json_path(
                                                      prop_path),
                                                  prop_required))
                    continue

                # Nếu là array, tạo field cho items và flatten tiếp nếu items là object
                if isinstance(prop_schema, dict) and prop_schema.get('type') == 'array' and 'items' in prop_schema:
                    items_schema = prop_schema.get('items', {})
                    array_path = normalize_json_path(f"{prop_path}[]")

                    item_type = items_schema.get('type', 'array') if isinstance(
                        items_schema, dict) else 'array'
                    field_info = {
                        "type": item_type,
                        "required": prop_required,
                        "format": items_schema.get('format', '') if isinstance(items_schema, dict) else '',
                        "enum": items_schema.get('enum', []) if isinstance(items_schema, dict) else [],
                        "min": items_schema.get('minimum') or items_schema.get('minLength') if isinstance(items_schema, dict) else None,
                        "max": items_schema.get('maximum') or items_schema.get('maxLength') if isinstance(items_schema, dict) else None,
                        "example": prop_schema.get('example') or (items_schema.get('example') if isinstance(items_schema, dict) else None),
                        "description": items_schema.get('description', '') if isinstance(items_schema, dict) else ''
                    }
                    result[array_path] = field_info

                    # Flatten tiếp nếu items là object/array
                    if isinstance(items_schema, dict) and (items_schema.get('type') in ['object', 'array']):
                        result.update(_flatten_schema(items_schema,
                                                      array_path,
                                                      prop_required))
                    continue

                # Field leaf (bao gồm primitive hoặc array không có items object)
                normalized_path = normalize_json_path(prop_path)
                field_info = {
                    "type": prop_schema.get('type', 'unknown') if isinstance(prop_schema, dict) else 'unknown',
                    "required": prop_required,
                    "format": prop_schema.get('format', '') if isinstance(prop_schema, dict) else '',
                    "enum": prop_schema.get('enum', []) if isinstance(prop_schema, dict) else [],
                    "min": prop_schema.get('minimum', prop_schema.get('min', None)) if isinstance(prop_schema, dict) else None,
                    "max": prop_schema.get('maximum', prop_schema.get('max', None)) if isinstance(prop_schema, dict) else None,
                    "example": prop_schema.get('example') if isinstance(prop_schema, dict) else None,
                    "description": prop_schema.get('description', '') if isinstance(prop_schema, dict) else ''
                }
                result[normalized_path] = field_info

        elif schema_type == 'array' and 'items' in schema_dict:
            array_items = schema_dict.get('items', {})
            array_path = normalize_json_path(f"{prefix}[]") if prefix else "[]"
            item_type = array_items.get('type', 'array') if isinstance(
                array_items, dict) else 'array'
            field_info = {
                "type": item_type,
                "required": required_parent,
                "format": array_items.get('format', '') if isinstance(array_items, dict) else '',
                "enum": array_items.get('enum', []) if isinstance(array_items, dict) else [],
                "min": array_items.get('minimum') or array_items.get('minLength') if isinstance(array_items, dict) else None,
                "max": array_items.get('maximum') or array_items.get('maxLength') if isinstance(array_items, dict) else None,
                "example": schema_dict.get('example') or (array_items.get('example') if isinstance(array_items, dict) else None),
                "description": array_items.get('description', '') if isinstance(array_items, dict) else ''
            }
            result[array_path] = field_info

            if isinstance(array_items, dict) and (array_items.get('type') in ['object', 'array']):
                result.update(_flatten_schema(
                    array_items, array_path, required_parent))

        return result

    # Xử lý requestBody (OAS3)
    if 'requestBody' in operation:
        request_body = operation['requestBody']

        if 'content' in request_body and 'application/json' in request_body['content']:
            json_content = request_body['content']['application/json']
            schema = json_content.get('schema', {})

            # Xử lý $ref với debug minimal
            if isinstance(schema, dict) and '$ref' in schema:
                ref_path = schema['$ref']
                print(f"DEBUG: Resolving $ref: {ref_path}")
                schema = resolve_ref(swagger_data, ref_path)

            if isinstance(schema, dict):
                fields.update(_flatten_schema(schema))

    # Xử lý Swagger 2.0 parameters (body/formData/query)
    if 'parameters' in operation:
        for param in operation.get('parameters', []):
            if not isinstance(param, dict):
                continue

            param_in = param.get('in')
            param_name = param.get('name')

            if param_in == 'body' and param.get('schema'):
                schema = param.get('schema', {})
                if isinstance(schema, dict) and '$ref' in schema:
                    schema = resolve_ref(swagger_data, schema['$ref'])
                if isinstance(schema, dict):
                    fields.update(_flatten_schema(schema))

            elif param_in == 'formData' and param_name:
                field_info = {
                    "type": param.get('type', 'unknown'),
                    "required": param.get('required', False),
                    "format": param.get('format', ''),
                    "enum": param.get('enum', []),
                    "min": param.get('minimum') or param.get('minLength'),
                    "max": param.get('maximum') or param.get('maxLength'),
                    "example": param.get('example'),
                    "description": param.get('description', '')
                }
                fields[param_name] = field_info

            elif param_in == 'query' and param_name:
                query_key = f"query.{param_name}"
                field_info = {
                    "type": param.get('type', 'unknown'),
                    "required": param.get('required', False),
                    "format": param.get('format', ''),
                    "enum": param.get('enum', []),
                    "min": param.get('minimum') or param.get('minLength'),
                    "max": param.get('maximum') or param.get('maxLength'),
                    "example": param.get('example'),
                    "description": param.get('description', '')
                }
                fields[query_key] = field_info

    return fields


def debug_swagger_structure(swagger_data):
    """Debug Swagger structure để hiểu format"""
    print("=" * 50)
    print("DEBUG SWAGGER STRUCTURE")
    print("=" * 50)

    # 1. Check components/schemas
    if 'components' in swagger_data and 'schemas' in swagger_data['components']:
        schemas = swagger_data['components']['schemas']
        print(f"Found {len(schemas)} schemas in components/schemas:")
        for schema_name, schema_def in schemas.items():
            print(f"  - {schema_name}: type={schema_def.get('type', 'unknown')}")
            if 'properties' in schema_def:
                print(
                    f"    Properties: {list(schema_def['properties'].keys())}")

    # 2. Check paths
    if 'paths' in swagger_data:
        print(f"\nFound {len(swagger_data['paths'])} paths:")
        for path, methods in swagger_data['paths'].items():
            print(f"  - {path}: {list(methods.keys())}")

            for method, operation in methods.items():
                if 'requestBody' in operation:
                    print(f"    {method.upper()}: Has requestBody")
                    # Check ref
                    content = operation['requestBody'].get('content', {})
                    if 'application/json' in content:
                        schema = content['application/json'].get('schema', {})
                        if '$ref' in schema:
                            print(f"      $ref: {schema['$ref']}")

    print("=" * 50)


def get_schema_info_for_field(swagger_data, method, url, field_name):
    """Lấy thông tin schema cho một field cụ thể từ Swagger"""
    from urllib.parse import urlparse

    if not swagger_data or 'paths' not in swagger_data:
        return None

    path = urlparse(url).path

    # Xử lý basePath (Swagger 2.0)
    base_path = swagger_data.get("basePath", "") if isinstance(
        swagger_data, dict) else ""
    base_path = base_path.rstrip("/") if isinstance(base_path, str) else ""
    path_candidates = {path}
    if base_path and path.startswith(base_path):
        stripped = path[len(base_path):]
        if not stripped.startswith("/"):
            stripped = "/" + stripped
        path_candidates.add(stripped)

    # Tìm operation
    if any(p in swagger_data['paths'] for p in path_candidates):
        matched = next(
            p for p in path_candidates if p in swagger_data['paths'])
        operation = swagger_data['paths'][matched].get(method.lower())
    else:
        # Thử tìm pattern
        for swagger_path in swagger_data['paths'].keys():
            if any(p.endswith(swagger_path.split("/")[-1]) for p in path_candidates):
                operation = swagger_data['paths'][swagger_path].get(
                    method.lower())
                break
        else:
            return None

    if not operation:
        return None

    # Swagger 2.0: parameters (formData/query/body)
    if 'parameters' in operation:
        # query.* prefix
        if field_name.startswith("query."):
            query_name = field_name.split(".", 1)[1]
            for param in operation.get('parameters', []):
                if isinstance(param, dict) and param.get('in') == 'query' and param.get('name') == query_name:
                    return {
                        "type": param.get('type', 'unknown'),
                        "required": param.get('required', False),
                        "format": param.get('format', ''),
                        "enum": param.get('enum', []),
                        "min": param.get('minimum') or param.get('minLength'),
                        "max": param.get('maximum') or param.get('maxLength'),
                        "description": param.get('description', '')
                    }

        # formData
        for param in operation.get('parameters', []):
            if isinstance(param, dict) and param.get('in') == 'formData' and param.get('name') == field_name:
                return {
                    "type": param.get('type', 'unknown'),
                    "required": param.get('required', False),
                    "format": param.get('format', ''),
                    "enum": param.get('enum', []),
                    "min": param.get('minimum') or param.get('minLength'),
                    "max": param.get('maximum') or param.get('maxLength'),
                    "description": param.get('description', '')
                }

        # body schema
        for param in operation.get('parameters', []):
            if isinstance(param, dict) and param.get('in') == 'body' and param.get('schema'):
                schema = param.get('schema', {})
                if isinstance(schema, dict) and '$ref' in schema:
                    schema = resolve_ref(swagger_data, schema['$ref'])
                break
        else:
            schema = None
    else:
        schema = None

    # OAS3: requestBody
    if schema is None and 'requestBody' in operation:
        content = operation['requestBody'].get('content', {})
        json_content = content.get(
            'application/json') or content.get('application/json; charset=utf-8')

        if not json_content or 'schema' not in json_content:
            return None

        schema = json_content['schema']

    # Resolve $ref
    if isinstance(schema, dict) and '$ref' in schema:
        schema = resolve_ref(swagger_data, schema['$ref'])

    if not isinstance(schema, dict):
        return None

    normalized_path = normalize_json_path(field_name)
    segments = [seg for seg in re.split(
        r"\.(?![^\[]*\])", normalized_path) if seg]

    current = schema
    required_chain = False

    for seg in segments:
        if not isinstance(current, dict):
            return None

        # Resolve $ref nếu có
        if '$ref' in current:
            current = resolve_ref(swagger_data, current['$ref'])

        seg_is_array = '[]' in seg
        seg_clean = re.sub(r"\[\d*\]|\[\]", "", seg)

        # Khi current là array, đi vào items trước
        if current.get('type') == 'array' and 'items' in current:
            current = current.get('items', {})

        if not isinstance(current, dict):
            return None

        required_fields = current.get('required', []) if isinstance(
            current.get('required', []), list) else []

        if current.get('type') == 'object' and 'properties' in current:
            props = current['properties']
            if seg_clean in props:
                required_chain = required_chain or (
                    seg_clean in required_fields)
                current = props[seg_clean]
            else:
                return None
        else:
            # Không có properties để đi sâu
            return None

        # Nếu segment là array hoặc schema hiện tại là array => xuống items
        if seg_is_array and isinstance(current, dict) and current.get('type') == 'array':
            current = current.get('items', {})

    if isinstance(current, dict) and '$ref' in current:
        current = resolve_ref(swagger_data, current['$ref'])

    if not isinstance(current, dict):
        return None

    return {
        "type": current.get('type', 'unknown'),
        "required": required_chain,
        "format": current.get('format', ''),
        "enum": current.get('enum', []),
        "min": current.get('minimum') or current.get('minLength'),
        "max": current.get('maximum') or current.get('maxLength'),
        "description": current.get('description', '')
    }


def detect_swagger_for_endpoint(url, method, swagger_files=None):
    """
    Tìm Swagger file phù hợp với endpoint và method
    """
    if swagger_files is None or not swagger_files:
        print("DEBUG: Không có swagger_files hoặc swagger_files rỗng")
        return None, None

    parsed_url = urlparse(url)
    endpoint_path = parsed_url.path
    base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"

    # print(f"\n{'='*60}")
    # print(f"SWAGGER DETECTION DEBUG")
    # print(f"{'='*60}")
    # print(f"Endpoint: {url}")
    # print(f"Path: {endpoint_path}")
    # print(f"Method: {method}")
    # print(f"Base URL: {base_url}")
    # print(f"Number of Swagger files: {len(swagger_files)}")

    # Chuẩn hóa path
    if endpoint_path.endswith('/'):
        endpoint_path = endpoint_path[:-1]

    method_lower = method.lower()

    match_found = False

    # Duyệt qua tất cả Swagger files
    for swagger_file, swagger_data in swagger_files.items():
        # print(f"\n--- Checking: {swagger_file} ---")

        if 'paths' not in swagger_data:
            print("  ❌ No 'paths' in this Swagger file")
            continue

        # Kiểm tra base URL từ servers
        if 'servers' in swagger_data:
            servers = swagger_data['servers']
            # print(f"  Servers in Swagger: {servers}")

        paths = swagger_data['paths']

        # Xác định các biến thể path theo basePath (Swagger 2.0)
        base_path = swagger_data.get("basePath", "") if isinstance(
            swagger_data, dict) else ""
        base_path = base_path.rstrip("/") if isinstance(base_path, str) else ""
        endpoint_candidates = {endpoint_path}
        if base_path and endpoint_path.startswith(base_path):
            stripped = endpoint_path[len(base_path):]
            if not stripped.startswith("/"):
                stripped = "/" + stripped
            endpoint_candidates.add(stripped)
        # print(f"  Number of paths: {len(paths)}")

        # Kiểm tra path trực tiếp (exact match)
        for candidate_path in endpoint_candidates:
            if candidate_path in paths:
                print(f"  ✅ Found exact path match: {candidate_path}")
                if method_lower in paths[candidate_path]:
                    print(f"  ✅ Method {method_lower} found in this path!")
                    match_found = True
                    return swagger_data, swagger_file
                else:
                    available_methods = list(paths[candidate_path].keys())
                    print(
                        f"  ❌ Method mismatch. Available methods: {available_methods}")

        # Kiểm tra path có parameters
        for swagger_path in paths.keys():
            if '{' in swagger_path:
                # Chuyển path pattern thành regex
                # Ví dụ: /users/{id} -> /users/[^/]+
                pattern = re.sub(r'\{[^}]+\}', '[^/]+', swagger_path)
                regex_pattern = f"^{pattern}$"

                for candidate_path in endpoint_candidates:
                    if re.match(regex_pattern, candidate_path):
                        print(
                            f"  ✅ Found pattern match: {swagger_path} -> {candidate_path}")
                        if method_lower in paths[swagger_path]:
                            print(
                                f"  ✅ Method {method_lower} found in this pattern!")
                            match_found = True
                            return swagger_data, swagger_file
                        else:
                            available_methods = list(
                                paths[swagger_path].keys())
                            print(
                                f"  ❌ Method mismatch. Available methods: {available_methods}")

    # if not match_found:
    #     print(f"\n❌ No Swagger match found for: {endpoint_path} ({method})")

    #     # Hiển thị một số paths mẫu từ Swagger files để so sánh
    #     print("\nSample paths from Swagger files:")
    #     for swagger_file, swagger_data in swagger_files.items():
    #         if 'paths' in swagger_data:
    #             paths = list(swagger_data['paths'].keys())[:5]
    #             print(f"  {swagger_file}: {paths}")

    print(f"{'='*60}\n")
    return None, None


def find_request_schema_for_endpoint(swagger_data, method, url):
    """Tìm request schema được dùng cho endpoint hiện tại"""
    if not swagger_data:
        return None

    from urllib.parse import urlparse
    parsed_url = urlparse(url)
    endpoint_path = parsed_url.path

    # Debug: In tất cả paths
    print(f"DEBUG find_schema: Looking for {method} {endpoint_path}")

    # Xử lý basePath (Swagger 2.0)
    base_path = swagger_data.get("basePath", "") if isinstance(
        swagger_data, dict) else ""
    base_path = base_path.rstrip("/") if isinstance(base_path, str) else ""
    endpoint_candidates = {endpoint_path}
    if base_path and endpoint_path.startswith(base_path):
        stripped = endpoint_path[len(base_path):]
        if not stripped.startswith("/"):
            stripped = "/" + stripped
        endpoint_candidates.add(stripped)

    # Tìm matching path
    for path, methods in swagger_data.get('paths', {}).items():
        # Simple exact match first
        if path in endpoint_candidates:
            print(f"DEBUG find_schema: Found exact path match: {path}")

            if method.lower() in methods:
                operation = methods[method.lower()]

                # OAS3: requestBody
                if 'requestBody' in operation:
                    content = operation['requestBody'].get('content', {})

                    if 'application/json' in content:
                        schema = content['application/json'].get('schema', {})

                        # Nếu có $ref, lấy schema name
                        if '$ref' in schema:
                            ref_path = schema['$ref']
                            if ref_path.startswith('#/components/schemas/'):
                                schema_name = ref_path.split('/')[-1]
                                print(
                                    f"DEBUG find_schema: Found $ref to schema: {schema_name}")
                                return schema_name

                        # Nếu schema có properties trực tiếp
                        elif 'properties' in schema:
                            print(f"DEBUG find_schema: Found inline schema")
                            return "inline_schema"

                # Swagger 2.0: body parameters
                if 'parameters' in operation:
                    for param in operation.get('parameters', []):
                        if not isinstance(param, dict):
                            continue
                        if param.get('in') == 'body' and param.get('schema'):
                            schema = param.get('schema', {})
                            if isinstance(schema, dict) and '$ref' in schema:
                                ref_path = schema['$ref']
                                if ref_path.startswith('#/definitions/'):
                                    schema_name = ref_path.split('/')[-1]
                                    print(
                                        f"DEBUG find_schema: Found $ref to schema: {schema_name}")
                                    return schema_name
                            elif isinstance(schema, dict) and 'properties' in schema:
                                print(f"DEBUG find_schema: Found inline schema")
                                return "inline_schema"

    # print(f"DEBUG find_schema: No request schema found for {method} {endpoint_path}")
    return None


def get_all_fields_from_schema(swagger_data, schema_name):
    """Lấy tất cả field names từ một schema"""
    fields = set()

    if not swagger_data or not schema_name:
        return fields

    # Tìm schema trong components/schemas
    if 'components' in swagger_data and 'schemas' in swagger_data['components']:
        schemas = swagger_data['components']['schemas']

        if schema_name in schemas:
            schema = schemas[schema_name]

            def _walk_schema(schema_dict, prefix=""):
                local_fields = set()
                if not isinstance(schema_dict, dict):
                    return local_fields

                if '$ref' in schema_dict:
                    schema_dict = resolve_ref(
                        swagger_data, schema_dict['$ref'])

                schema_type = schema_dict.get('type')

                if schema_type == 'object' and 'properties' in schema_dict:
                    for prop_name, prop_schema in schema_dict['properties'].items():
                        prop_path = f"{prefix}.{prop_name}" if prefix else prop_name
                        normalized_path = normalize_json_path(prop_path)

                        if isinstance(prop_schema, dict) and prop_schema.get('type') == 'object' and 'properties' in prop_schema:
                            local_fields.update(_walk_schema(
                                prop_schema, normalized_path))
                        elif isinstance(prop_schema, dict) and prop_schema.get('type') == 'array' and 'items' in prop_schema:
                            array_path = normalize_json_path(f"{prop_path}[]")
                            local_fields.add(array_path)
                            local_fields.update(_walk_schema(
                                prop_schema.get('items', {}), array_path))
                        else:
                            local_fields.add(normalized_path)

                elif schema_type == 'array' and 'items' in schema_dict:
                    array_path = normalize_json_path(
                        f"{prefix}[]") if prefix else "[]"
                    local_fields.add(array_path)
                    local_fields.update(_walk_schema(
                        schema_dict.get('items', {}), array_path))

                return local_fields

            # Lấy toàn bộ fields (bao gồm nested)
            fields = _walk_schema(schema)

            # Kiểm tra inheritance/allOf
            if 'allOf' in schema:
                for sub_schema in schema['allOf']:
                    if '$ref' in sub_schema:
                        ref_name = sub_schema['$ref'].split('/')[-1]
                        fields.update(get_all_fields_from_schema(
                            swagger_data, ref_name))

    return fields

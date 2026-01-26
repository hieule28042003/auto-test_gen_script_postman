# components/utils.py
import re
import json
from urllib.parse import urlparse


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

    # Chuẩn hóa dòng
    curl_str = curl_str.replace("\\\n", " ").replace("\\", "").strip()

    # === METHOD ===
    method_match = re.search(
        r"-X\s+['\"]?([A-Z]+)['\"]?", curl_str, re.IGNORECASE)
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

    if body:
        # Unescape
        body = body.replace("rn", "\r\n")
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


def resolve_ref(obj, swagger_data):
    """
    Resolve $ref trong Swagger/OpenAPI schema
    """
    if isinstance(obj, dict) and "$ref" in obj:
        ref_path = obj["$ref"]
        if ref_path.startswith("#/"):
            parts = ref_path[2:].split("/")
            current = swagger_data
            for part in parts:
                if isinstance(current, dict) and part in current:
                    current = current[part]
                else:
                    print(
                        f"DEBUG: Không tìm thấy phần {part} trong path {ref_path}")
                    return {}
            return current
    return obj


def merge_schema_and_body(swagger_data, method, url, body_example):
    """Chỉ merge các fields từ request body thực tế của cURL với schema tương ứng"""
    print(f"DEBUG: merge_schema_and_body - chỉ lấy fields từ body thực tế")

    merged = {}

    if not body_example:
        print("DEBUG: Không có body example từ cURL")
        return merged

    # Chỉ lấy các fields từ body_example (request thực tế)
    if isinstance(body_example, dict):
        # Lấy trực tiếp từ body_example
        for field_name, field_value in body_example.items():
            field_info = {
                "type": type(field_value).__name__.lower() if field_value is not None else "unknown",
                "required": False,  # Mặc định
                "format": "",
                "enum": [],
                "min": None,
                "max": None,
                "example": field_value,
                "description": "",
                "ai_hint": ""
            }

            # Nếu có swagger, thêm thông tin từ schema
            if swagger_data:
                # Tìm schema tương ứng
                schema_info = get_schema_info_for_field(
                    swagger_data, method, url, field_name)
                if schema_info:
                    # Cập nhật thông tin từ schema
                    field_info.update({
                        "type": schema_info.get('type', field_info["type"]),
                        "required": schema_info.get('required', field_info["required"]),
                        "format": schema_info.get('format', ""),
                        "enum": schema_info.get('enum', []),
                        "min": schema_info.get('min'),
                        "max": schema_info.get('max'),
                        "description": schema_info.get('description', "")
                    })

            merged[field_name] = field_info

    print(f"DEBUG: Đã merge {len(merged)} fields từ body thực tế")
    return merged


def get_schema_info_for_field(swagger_data, method, url, field_name):
    """Lấy thông tin schema cho một field cụ thể từ Swagger"""
    from urllib.parse import urlparse

    if not swagger_data or 'paths' not in swagger_data:
        return None

    path = urlparse(url).path

    # Tìm operation
    if path in swagger_data['paths']:
        operation = swagger_data['paths'][path].get(method.lower())
    else:
        # Thử tìm pattern
        for swagger_path in swagger_data['paths'].keys():
            if path.endswith(swagger_path.split("/")[-1]):
                operation = swagger_data['paths'][swagger_path].get(
                    method.lower())
                break
        else:
            return None

    if not operation or 'requestBody' not in operation:
        return None

    # Lấy schema
    content = operation['requestBody'].get('content', {})
    json_content = content.get(
        'application/json') or content.get('application/json; charset=utf-8')

    if not json_content or 'schema' not in json_content:
        return None

    schema = json_content['schema']

    # Resolve $ref
    if isinstance(schema, dict) and '$ref' in schema:
        schema = resolve_ref(schema, swagger_data)

    if not isinstance(schema, dict) or 'properties' not in schema:
        return None

    # Tìm field trong properties
    properties = schema.get('properties', {})
    if field_name not in properties:
        return None

    field_schema = properties[field_name]

    # Resolve nested $ref
    if isinstance(field_schema, dict) and '$ref' in field_schema:
        field_schema = resolve_ref(field_schema, swagger_data)

    # Lấy required fields
    required_fields = schema.get('required', [])

    # Trả về thông tin
    return {
        "type": field_schema.get('type', 'unknown'),
        "required": field_name in required_fields,
        "format": field_schema.get('format', ''),
        "enum": field_schema.get('enum', []),
        "min": field_schema.get('minimum') or field_schema.get('minLength'),
        "max": field_schema.get('maximum') or field_schema.get('maxLength'),
        "description": field_schema.get('description', '')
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
        # print(f"  Number of paths: {len(paths)}")

        # Kiểm tra path trực tiếp (exact match)
        if endpoint_path in paths:
            print(f"  ✅ Found exact path match: {endpoint_path}")
            if method_lower in paths[endpoint_path]:
                print(f"  ✅ Method {method_lower} found in this path!")
                match_found = True
                return swagger_data, swagger_file
            else:
                available_methods = list(paths[endpoint_path].keys())
                print(
                    f"  ❌ Method mismatch. Available methods: {available_methods}")

        # Kiểm tra path có parameters
        for swagger_path in paths.keys():
            if '{' in swagger_path:
                # Chuyển path pattern thành regex
                # Ví dụ: /users/{id} -> /users/[^/]+
                pattern = re.sub(r'\{[^}]+\}', '[^/]+', swagger_path)
                regex_pattern = f"^{pattern}$"

                if re.match(regex_pattern, endpoint_path):
                    print(
                        f"  ✅ Found pattern match: {swagger_path} -> {endpoint_path}")
                    if method_lower in paths[swagger_path]:
                        print(
                            f"  ✅ Method {method_lower} found in this pattern!")
                        match_found = True
                        return swagger_data, swagger_file
                    else:
                        available_methods = list(paths[swagger_path].keys())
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

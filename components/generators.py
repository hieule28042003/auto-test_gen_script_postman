# components/generators.py
import json
import uuid
import time
import json as json_lib
import requests
from components.utils import flatten_json


def generate_pre_request_script(
    row,
    dynamic_configs,
    header_configs=None,
    save_to_collection=False,
    collection_var_name=None
):
    lines = ["// Pre-request Script - Tự động sinh bởi tool"]

    body_raw = row.get("body")
    if dynamic_configs and body_raw:
        lines.append("// Thay thế giá trị động trong request body")
        lines.append(
            "let body = pm.request.body ? JSON.parse(pm.request.body.raw) : {};")

        for field, cfg in dynamic_configs.items():
            action = cfg["action"]
            js_path = field.replace(".", "']['").replace("[", "'][")
            if not js_path.startswith("["):
                js_path = f"['{js_path}']"

            if action in ["Timestamp", "UUID", "Today", "Random ID", "Random"]:
                var_name = f"random_{field.replace('.', '_').replace('[', '').replace(']', '')}"

                if action == "Timestamp":
                    lines.append(f"body{js_path} = Date.now();")
                elif action == "UUID":
                    lines.append(
                        f"body{js_path} = pm.variables.replaceIn('{{$guid}}');")
                elif action == "Today":
                    lines.append(
                        f"body{js_path} = new Date().toISOString().split('T')[0];")
                elif action == "Random ID":
                    lines.append(
                        f"const {var_name} = Math.random().toString(36).substring(2, 12);")
                    lines.append(f"body{js_path} = {var_name};")
                elif action == "Random":
                    if cfg["random_type"] == "String (custom ký tự)":
                        length = cfg.get("length", 10)
                        lines.append(
                            f"const {var_name} = Array({length}).fill(0).map(() => Math.random().toString(36)[2]).join('');")
                        lines.append(f"body{js_path} = {var_name};")
                    elif cfg["random_type"] == "Number (1-1000)":
                        lines.append(
                            f"const {var_name} = Math.floor(Math.random() * 1000) + 1;")
                        lines.append(f"body{js_path} = {var_name};")
                    elif cfg["random_type"] == "UUID":
                        lines.append(
                            f"const {var_name} = pm.variables.replaceIn('{{$guid}}');")
                        lines.append(f"body{js_path} = {var_name};")
                    elif cfg["random_type"] == "Timestamp":
                        lines.append(f"const {var_name} = Date.now();")
                        lines.append(f"body{js_path} = {var_name};")

                if cfg.get("save_to_collection", True):
                    var_name_custom = cfg.get("var_name", var_name)
                    lines.append(
                        f"pm.collectionVariables.set('{var_name_custom}', {var_name});")
                else:
                    lines.append(
                        f"pm.environment.set('{var_name}', {var_name});")

            elif action == "Lấy từ API khác":
                lines.append(f"// Lấy từ {cfg['prev_tc']} → {cfg['path']}")
                lines.append(
                    f"body{js_path} = pm.environment.get('{cfg['var']}');")

        lines.append(
            "pm.request.body.update({ mode: 'raw', raw: JSON.stringify(body) });")

    if header_configs:
        lines.append("")
        lines.append("// Thay đổi header động")
        for header_key, cfg in header_configs.items():
            action = cfg["action"]
            if action == "Lấy từ API khác":
                lines.append(
                    f"// Header {header_key} lấy từ {cfg['prev_tc']} → {cfg['path']}")
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: pm.environment.get('{cfg['var']}') }});")
            elif action == "Timestamp":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: Date.now().toString() }});")
            elif action == "UUID":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: pm.variables.replaceIn('{{$guid}}') }});")

    if save_to_collection and collection_var_name:
        lines.append("")
        lines.append("// Lưu response vào collection variable")
        lines.append(
            f"pm.collectionVariables.set('{collection_var_name}', pm.response.json());")

    if len(lines) == 1:
        lines.append("// Không có thay đổi động nào")

    return "\n".join(lines)


def generate_postman_test(assertions, selected_status):
    lines = ["const res = pm.response.json();", ""]

    if "status_code" in assertions and assertions["status_code"].get("checked", True):
        lines += [
            f'pm.test("Status code = {selected_status}", function () {{',
            f'    pm.response.to.have.status({selected_status});',
            '});',
            ""
        ]

    for path, rule in assertions.items():
        if path == "status_code" or not rule.get("checked", False):
            continue

        js_path = "res" + \
            "".join([f"?.{p}" if not p.startswith(
                "[") else p for p in path.split(".")])

        rule_type = rule.get("type")
        expected = rule.get("expected")

        if rule_type == "equals":
            if expected is None:
                continue
            expected_js = f'"{expected}"' if isinstance(
                expected, str) else json.dumps(expected, ensure_ascii=False)
            lines += [
                f'pm.test("{path} = giá trị mong đợi", function () {{',
                f'    pm.expect({js_path}).to.eql({expected_js});',
                "});", ""
            ]
        elif rule_type == "exists":
            lines += [
                f'pm.test("{path} tồn tại", function () {{',
                f'    pm.expect({js_path}).to.exist;',
                "});", ""
            ]
        elif rule_type == "contains":
            if expected is None:
                continue
            expected_js = f'"{expected}"' if isinstance(
                expected, str) else json.dumps(expected, ensure_ascii=False)
            lines += [
                f'pm.test("{path} chứa", function () {{',
                f'    pm.expect({js_path}).to.include({expected_js});',
                "});", ""
            ]

    has_save = False
    for path, rule in assertions.items():
        if rule.get("save_to_collection", False) and rule.get("var_name"):
            if not has_save:
                lines.append("// Lưu biến collection từ response")
                has_save = True
            var_name = rule["var_name"]
            js_path = "res" + \
                "".join([f"?.{p}" if not p.startswith(
                    "[") else p for p in path.split(".")])
            lines.append(
                f'pm.collectionVariables.set("{var_name}", {js_path});')

    if len(lines) == 2:
        lines.append("// Không có assertion nào")

    return "\n".join(lines)


def generate_postman_test_from_ai_case(ai_testcase, actual_response_json):
    lines = ["const res = pm.response.json();", ""]

    expected_status = ai_testcase.get("expected_status", 200)
    lines += [
        f'pm.test("Status code = {expected_status}", function () {{',
        f'    pm.response.to.have.status({expected_status});',
        '});',
        ''
    ]

    expected_body = ai_testcase.get("expected_body")
    if not expected_body or expected_body == {}:
        return "\n".join(lines)

    flat = flatten_json(expected_body)

    DYNAMIC_KEYWORDS = ["id", "uuid", "guid", "token", "key", "trace", "requestid",
                        "time", "date", "timestamp", "created", "updated", "modified",
                        "inserted", "last", "at", "by", "version", "_version"]

    for path, val in flat.items():
        parts = path.split(".")
        js_parts = []
        for j, part in enumerate(parts):
            if part.isdigit() or (part.startswith("[") and part.endswith("]")):
                js_parts.append(part)
            else:
                js_parts.append(f"?.{part}" if j > 0 else part)
        js_path = "pm.response.json()" + \
            ("." if js_parts and not js_parts[0].startswith(
                "[") else "") + "".join(js_parts)

        is_dynamic = any(kw in path.lower() for kw in DYNAMIC_KEYWORDS)

        if is_dynamic:
            if val is None:
                lines += [f'pm.test("{path} tồn tại (có thể null)", function () {{',
                          f'    pm.expect(res).to.have.nested.property("{path}");',
                          '});', '']
            elif isinstance(val, (bool, str, int, float)):
                lines += [f'pm.test("{path} có kiểu đúng", function () {{',
                          f'    pm.expect({js_path}).to.be.a("{type(val).__name__}");',
                          '});', '']
            else:
                lines += [f'pm.test("{path} tồn tại", function () {{',
                          f'    pm.expect({js_path}).to.exist;',
                          '});', '']
        else:
            val_js = "null" if val is None else ("true" if val is True else "false" if val is False else str(
                val) if isinstance(val, (int, float)) else json_lib.dumps(val, ensure_ascii=False))
            lines += [f'pm.test("{path} đúng giá trị", function () {{',
                      f'    pm.expect({js_path}).to.eql({val_js});',
                      '});', '']

    return "\n".join(lines)


def generate_advanced_testcases_with_ai(request, response, api_key, model="gemini-3-pro-preview"):
    """Gọi AI sinh 22 testcase – siêu bền vững với JSON bị cắt ngang"""
    if not api_key:
        return []

    prompt = f"""
Bạn là chuyên gia QA API chuyên tạo testcase chất lượng cao.

REQUEST mẫu:
- Method: {request['method']}
- URL: {request['url']}
- Headers: {json.dumps(request['headers'], indent=2, ensure_ascii=False)}
- Body: {request['body_raw'] if request['body_raw'] else 'None'}

RESPONSE mẫu (happy path):
{json.dumps(response['response_json'], indent=4, ensure_ascii=False)}

Status thành công: {response['status_code']}

Hãy sinh đúng 22 testcase đa dạng:
- Positive cases
- Negative cases (400, 401, 422, 404, 500...)
- Validation (required, type, length, format)
- Boundary, special chars, emoji
- Security attempts
- Missing optional fields

TRẢ VỀ DUY NHẤT MỘT JSON ARRAY HỢP LỆ, KHÔNG CÓ TEXT NÀO KHÁC:

[
  {{
    "name": "Tên ngắn gọn",
    "description": "Mô tả ngắn gọn hành vi",
    "type": "Positive/Negative/Validation/Edge/Security",
    "expected_status": 200,
    "modified_request": {{"body": {{...}}, "headers": {{...}}}} hoặc null,
    "expected_body": {{...}} hoặc null
  }}
]

QUAN TRỌNG: JSON phải hợp lệ 100%, đóng ngoặc đúng, có dấu phẩy đúng chỗ.
"""

    try:
        if "gemini" in model.lower():
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.5,
                    "maxOutputTokens": 8192
                }
            }
            headers = {"Content-Type": "application/json"}
        elif "grok" in model.lower():
            url = "https://api.x.ai/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.6,
                "max_tokens": 6000
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}
        else:
            url = "https://api.openai.com/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.6,
                "max_tokens": 6000
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}

        resp = requests.post(url, json=payload, headers=headers, timeout=150)
        if resp.status_code != 200:
            print(f"AI Error: {resp.status_code} - {resp.text}")
            return []

        content = resp.json()["candidates"][0]["content"]["parts"][0]["text"] if "gemini" in model.lower(
        ) else resp.json()["choices"][0]["message"]["content"]

        content = content.strip().strip("```json").strip("```").strip()

        # Tìm vị trí bắt đầu của array [
        start_idx = content.find('[')
        if start_idx == -1:
            print("Không tìm thấy array [")
            return []

        # Extract từ [ đến hết (hoặc đến khi hợp lệ)
        json_str = content[start_idx:]

        # Thử parse trực tiếp
        try:
            testcases = json_lib.loads(json_str)
            print(f"Parse thành công ngay: {len(testcases)} testcase")
            return testcases
        except json_lib.JSONDecodeError as e:
            print(f"Parse thất bại: {e}. Thử extract từng object...")

        # Fallback: extract từng testcase hoàn chỉnh bằng cách đếm ngoặc
        testcases = []
        brace_count = 0
        obj_start = None
        for i, char in enumerate(json_str):
            if char == '{':
                if brace_count == 0:
                    obj_start = i
                brace_count += 1
            elif char == '}':
                brace_count -= 1
                if brace_count == 0 and obj_start is not None:
                    obj_str = json_str[obj_start:i+1]
                    try:
                        tc = json_lib.loads(obj_str)
                        testcases.append(tc)
                    except:
                        pass
                    obj_start = None

        print(f"Extract được {len(testcases)} testcase từ response bị hỏng")
        return testcases

    except Exception as e:
        print(f"Exception khi gọi AI: {e}")
        return []


def generate_postman_collection(
    testcases,
    base_method,
    base_url,
    base_headers,
    response_sample=None,
    request_body_sample=None,
    api_key=None,
    model=None
):
    DYNAMIC_KEYWORDS = [
        "id", "uuid", "guid", "token", "key", "trace", "requestid",
        "time", "date", "timestamp",
        "created", "updated", "modified", "inserted", "last",
        "at", "by", "version", "_version"
    ]

    collection_info = {
        "id": str(uuid.uuid4()),
        "name": f"AI Generated Tests - {base_method.upper()} {base_url}",
        "description": f"Tự động sinh vào {time.strftime('%Y-%m-%d %H:%M:%S')}\nSố testcase: {len(testcases)}",
        "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
    }

    items = []

    for i, tc in enumerate(testcases):
        tc_name = tc.get("name", f"Testcase {i+1}")
        desc = tc.get("description", "")
        expected_status = tc.get("expected_status", 200)

        modified_req = tc.get("modified_request") or {}
        body_raw = modified_req.get("body", {}) or {}
        headers_update = modified_req.get("headers", {}) or {}

        headers = base_headers.copy()
        headers.update(headers_update)
        if body_raw:
            headers["Content-Type"] = "application/json"

        header_list = [{"key": k, "value": str(
            v), "type": "text"} for k, v in headers.items()]

        body_config = {
            "mode": "raw",
            "raw": json_lib.dumps(body_raw, ensure_ascii=False, separators=(',', ':')),
            "options": {"raw": {"language": "json"}}
        } if body_raw else {"mode": "raw", "raw": ""}

        # === PRE-REQUEST CHỐNG TRÙNG – CHỈ CHO POSITIVE CASE ===
        pre_request_lines = []
        tc_type = tc.get("type", "").lower()

        if "positive" in tc_type:
            pre_request_lines = [
                "// Pre-request Script - Chống trùng dữ liệu (chỉ Positive case)"]
            has_dynamic = False
            if body_raw:
                pre_request_lines += [
                    "let body = pm.request.body.raw ? JSON.parse(pm.request.body.raw) : {};", ""]
                for key in body_raw.keys():
                    lower_key = key.lower()
                    if any(k in lower_key for k in ["code", "name", "title", "email", "phone", "username"]):
                        has_dynamic = True
                        if "code" in lower_key:
                            pre_request_lines += [
                                "const guid = pm.variables.replaceIn('{{$guid}}');",
                                "const ts = pm.variables.replaceIn('{{$timestamp}}');",
                                f"body['{key}'] = ('AUTO_' + guid).toUpperCase().substring(0,10) + '_' + ts.substring(ts.length - 6);",
                                ""
                            ]
                        elif "name" in lower_key or "title" in lower_key:
                            pre_request_lines += [
                                "const ts = pm.variables.replaceIn('{{$timestamp}}');",
                                f"body['{key}'] = (body['{key}'] || '') + ' Auto ' + ts;",
                                ""
                            ]
                        elif "email" in lower_key or "username" in lower_key:
                            pre_request_lines += [
                                "const ts = pm.variables.replaceIn('{{$timestamp}}');",
                                f"body['{key}'] = 'test_' + ts + '@auto.com';",
                                ""
                            ]
                if has_dynamic:
                    pre_request_lines += [
                        "pm.request.body.update({ mode: 'raw', raw: JSON.stringify(body) });", ""]
        else:
            pre_request_lines = [
                "// Negative/Validation case - Giữ nguyên body để gây lỗi đúng"]

        pre_request_script = [{"listen": "prerequest", "script": {
            "exec": pre_request_lines, "type": "text/javascript"}}] if pre_request_lines else []

        # Test script (giữ nguyên như cũ)
        test_script_lines = [
            f'pm.test("Status code = {expected_status}", function () {{',
            f'    pm.response.to.have.status({expected_status});',
            '});',
            ''
        ]

        expected_body = tc.get("expected_body")
        if expected_body and expected_body != {}:
            flat = flatten_json(expected_body)
            for path, val in flat.items():
                parts = path.split(".")
                js_parts = []
                for j, part in enumerate(parts):
                    if part.isdigit() or (part.startswith("[") and part.endswith("]")):
                        js_parts.append(part)
                    else:
                        js_parts.append(f"?.{part}" if j > 0 else part)
                js_path = "pm.response.json()" + \
                    ("." if js_parts and not js_parts[0].startswith(
                        "[") else "") + "".join(js_parts)

                is_dynamic = any(kw in path.lower() for kw in DYNAMIC_KEYWORDS)

                if is_dynamic:
                    if val is None:
                        test_script_lines += [f'pm.test("{path} tồn tại (có thể null)", function () {{',
                                              f'    pm.expect(pm.response.json()).to.have.nested.property("{path}");',
                                              '});', '']
                    else:
                        test_script_lines += [f'pm.test("{path} tồn tại", function () {{',
                                              f'    pm.expect({js_path}).to.exist;',
                                              '});', '']
                else:
                    val_js = "null" if val is None else ("true" if val is True else "false" if val is False else str(
                        val) if isinstance(val, (int, float)) else json_lib.dumps(val, ensure_ascii=False))
                    test_script_lines += [f'pm.test("{path} đúng giá trị", function () {{',
                                          f'    pm.expect({js_path}).to.eql({val_js});',
                                          '});', '']

        test_script = [{"listen": "test", "script": {
            "exec": test_script_lines, "type": "text/javascript"}}]

        # URL parse (giữ nguyên)
        raw_url = base_url.rstrip("/")
        protocol = "https" if raw_url.startswith("https") else "http"
        if "://" in raw_url:
            no_protocol = raw_url.split("://", 1)[1]
        else:
            no_protocol = raw_url
        host = no_protocol.split("/")[0] if "/" in no_protocol else no_protocol
        path = no_protocol.split("/")[1:] if "/" in no_protocol else []

        request_item = {
            "name": tc_name,
            "description": desc,
            "request": {
                "method": base_method.upper(),
                "header": header_list,
                "body": body_config,
                "url": {
                    "raw": base_url,
                    "protocol": protocol.lower(),
                    "host": host.split("."),
                    "path": path
                }
            },
            "event": pre_request_script + test_script
        }
        items.append(request_item)

    collection = {
        "info": collection_info,
        "item": [{"name": "AI Generated Testcases", "item": items}]
    }

    return collection

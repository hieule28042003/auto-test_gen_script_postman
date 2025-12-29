import json
import re
import requests
from components.utils import flatten_json
import uuid
import time
import json as json_lib


def generate_pre_request_script(
    row,
    dynamic_configs,
    header_configs=None,
    save_to_collection=False,
    collection_var_name=None
):
    """
    Sinh Pre-request Script cho Postman
    - Hỗ trợ body động (random, timestamp, UUID, lấy từ API khác)
    - Hỗ trợ header động (lấy từ API khác, timestamp, UUID)
    - Lưu giá trị random vào collection variable (ưu tiên) hoặc environment
    - Lưu response vào collection variable nếu save_to_collection=True
    """
    lines = ["// Pre-request Script - Tự động sinh bởi tool"]

    # Xử lý body động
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

                # Lưu random value: ƯU TIÊN collection variable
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

    # Xử lý header động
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

    # Lưu response vào collection variable
    if save_to_collection and collection_var_name:
        lines.append("")
        lines.append(
            "// Lưu response vào collection variable (cho testcase sau)")
        lines.append(
            f"pm.collectionVariables.set('{collection_var_name}', pm.response.json());")

    if len(lines) == 1:
        lines.append("// Không có thay đổi động nào được cấu hình")

    return "\n".join(lines)


def generate_postman_test(assertions, selected_status):
    lines = ["const res = pm.response.json();", ""]

    # Status code
    if "status_code" in assertions and assertions["status_code"].get("checked", True):
        lines += [
            f'pm.test("Mã trạng thái HTTP = {selected_status}", function () {{',
            f'    pm.response.to.have.status({selected_status});',
            '});',
            ""
        ]

    # Assertion cho các field body
    for path, rule in assertions.items():
        if path == "status_code" or not rule.get("checked", False):
            continue

        js_path = "res" + \
            "".join([f"?.{p}" if not p.startswith(
                "[") else p for p in path.split(".")])

        rule_type = rule.get("type")
        expected = rule.get("expected")

        # Sinh assertion bình thường (không phụ thuộc lưu biến)
        if rule_type == "equals":
            if expected is None:
                continue
            expected_js = f'"{expected}"' if isinstance(
                expected, str) else json.dumps(expected, ensure_ascii=False)
            test_name = f"{path} bằng giá trị mong đợi"
            lines += [
                f'pm.test("{test_name}", function () {{',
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
            test_name = f"{path} chứa giá trị mong đợi"
            lines += [
                f'pm.test("{test_name}", function () {{',
                f'    pm.expect({js_path}).to.include({expected_js});',
                "});", ""
            ]

    # === LƯU BIẾN COLLECTION===
    has_save = False
    for path, rule in assertions.items():
        if rule.get("save_to_collection", False) and rule.get("var_name"):
            if not has_save:
                lines.append("")
                lines.append(
                    "// Lưu biến collection từ response (dùng cho request sau)")
                has_save = True
            var_name = rule["var_name"]
            js_path = "res" + \
                "".join([f"?.{p}" if not p.startswith(
                    "[") else p for p in path.split(".")])
            lines.append(
                f'pm.collectionVariables.set("{var_name}", {js_path});')

    if len(lines) == 2:
        lines.append("// Không có assertion nào được cấu hình")

    return "\n".join(lines)


def generate_advanced_testcases_with_ai(request, response, api_key, model="gemini-3-pro-preview"):
    """Gọi AI (Grok, GPT hoặc Gemini) để sinh testcase"""
    if not api_key:
        print("Error: No API key provided")
        return []

    prompt = f"""
Bạn là chuyên gia QA API cực kỳ chi tiết, chuyên tạo testcase với expected_body chính xác tuyệt đối theo format thực tế của hệ thống.

Dưới đây là thông tin CHI TIẾT từ lần chạy thành công (happy path) - đây là MẪU CHUẨN mà mọi testcase phải tuân theo:

REQUEST (happy path):
- Method: {request['method']}
- URL: {request['url']}
- Headers: {json.dumps(request['headers'], indent=2, ensure_ascii=False)}
- Body: {request['body_raw'] if request['body_raw'] else 'None'}

RESPONSE THỰC TẾ (MẪU CHUẨN - BẮT BUỘC TUÂN THEO ĐÚNG FORMAT NÀY):
{json.dumps(response['response_json'], indent=4, ensure_ascii=False)}

Status code thành công: {response['status_code']}

NHIỆM VỤ CỦA BẠN:
- Sinh ĐÚNG 22 testcase đa dạng (không ít hơn, không nhiều hơn).
- Bao phủ: Positive, Negative, Validation, Boundary, Edge, Security, Missing/Optional fields, Special chars, Emoji, Length...

QUY TẮC BẮT BUỘC VỀ EXPECTED_BODY (rất nghiêm ngặt):

1. Với Positive cases (expected_status = {response['status_code']} hoặc 201):
   - expected_body PHẢI có cùng cấu trúc chính xác như response mẫu ở trên.
   - Giữ nguyên tất cả các field có giá trị cố định (ví dụ: "status": true, "message": "Success", ...).
   - Với các field thay đổi theo input (ví dụ: data.name, data.code, data.id...), hãy để giá trị tương ứng với modified_request.body.
   - Các field động (id, createdAt, updatedAt, token, timestamp, requestId, uuid...) có thể bỏ qua hoặc để là ví dụ.

2. Với Negative cases (400, 401, 403, 404, 422, 500...):
   - expected_body PHẢI theo đúng format lỗi của hệ thống (dựa vào mẫu response nếu có, hoặc đoán logic hợp lý).
   - Ví dụ: nếu hệ thống trả về {{"status": false, "message": "CODE_EXISTED"}} thì dùng đúng như vậy.
   - Không được để expected_body = null nếu có thể đoán được message lỗi.
   - Ưu tiên dùng các message lỗi phổ biến như: REQUIRED, EXISTED, INVALID, NOT_FOUND, UNAUTHORIZED...

3. Nếu case chỉ cần kiểm tra status code mà không care body → để expected_body = null.

Trả về CHỈ JSON array hợp lệ, không thêm bất kỳ text nào khác.
Đảm bảo JSON hoàn chỉnh, đóng ngoặc đúng, không bị cắt ngang.

Format bắt buộc:
[
  {{
    "name": "Tên ngắn gọn rõ nghĩa",
    "description": "Mô tả chi tiết hành vi kiểm tra",
    "type": "Positive/Negative/Edge/Security/Validation",
    "expected_status": 200,
    "modified_request": {{"body": {{...}}, "headers": {{...}}}} hoặc null,
    "expected_body": {{...}} hoặc null
  }}
]
"""
    try:
        # Xử lý Gemini
        if "gemini" in model.lower() or "deep-research" in model.lower():
            if "gemini-2.5-pro" in model:
                base_url = "https://generativelanguage.googleapis.com/v1"
            else:
                base_url = "https://generativelanguage.googleapis.com/v1beta"
            url = f"{base_url}/models/{model}:generateContent?key={api_key}"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.6,
                    "maxOutputTokens": 8192
                }
            }
            headers = {"Content-Type": "application/json"}
        elif "grok" in model.lower():
            url = "https://api.x.ai/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.8,
                "max_tokens": 4000
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}
        else:  # GPT
            url = "https://api.openai.com/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.8,
                "max_tokens": 4000
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}

        resp = requests.post(url, json=payload, headers=headers, timeout=120)

        if resp.status_code != 200:
            print(f"AI Error: {resp.status_code} - {resp.text}")
            return []

        content = ""
        if "gemini" in model.lower() or "deep-research" in model.lower():
            content = resp.json()[
                "candidates"][0]["content"]["parts"][0]["text"]
        else:
            content = resp.json()["choices"][0]["message"]["content"]
            # PARSE JSON BỊ CẮT
        content = content.strip()
        if content.startswith("```json"):
            content = content[7:].strip()
        if content.startswith("```"):
            content = content[3:].strip()
        if content.endswith("```"):
            content = content[:-3:].strip()

        # Tìm vị trí bắt đầu của array [
        start_idx = content.find('[')
        if start_idx == -1:
            print("Không tìm thấy dấu [ mở đầu array")
            return []

        # Lấy từ [ trở đi
        json_str = content[start_idx:]

        # Dùng cách đếm ngoặc thủ công để extract từng object hoàn chỉnh
        testcases = []
        i = json_str.find('{')  # tìm object đầu tiên
        while i != -1 and i < len(json_str):
            brace_count = 0
            start_obj = i
            in_string = False
            escape_next = False

            # Duyệt từng ký tự để tìm object hoàn chỉnh (xử lý cả string có { })
            for j in range(i, len(json_str)):
                char = json_str[j]

                if escape_next:
                    escape_next = False
                    continue

                if char == '\\':
                    escape_next = True
                    continue

                if char == '"':
                    in_string = not in_string
                    continue

                if in_string:
                    continue

                if char == '{':
                    brace_count += 1
                elif char == '}':
                    brace_count -= 1
                    if brace_count == 0:
                        # Tìm thấy object hoàn chỉnh
                        obj_str = json_str[start_obj:j+1]
                        # Fix dấu phẩy thừa nếu có
                        obj_str = obj_str.rstrip().rstrip(',')
                        try:
                            tc = json.loads(obj_str)
                            testcases.append(tc)
                        except json.JSONDecodeError as e:
                            print(f"Bỏ qua object lỗi parse: {e}")
                        # Tìm object tiếp theo
                        i = json_str.find('{', j + 1)
                        break
            else:
                # Không tìm thấy đóng ngoặc → hết dữ liệu
                break
            i = json_str.find('{', j + 1)

        print(f"Parse thành công {len(testcases)} testcase từ output bị cắt")
        print(f"Parse thành công {len(testcases)} testcase từ output bị cắt")

        # ===  LOG TESTCASE ===
        print("\n" + "="*60)
        print("CHI TIẾT CÁC TESTCASE ĐÃ SINH BỞI AI")
        print("="*60)

        for idx, tc in enumerate(testcases, start=1):
            name = tc.get("name", f"Testcase {idx}")
            desc = tc.get("description", "No description")
            case_type = tc.get("type", "Unknown")
            exp_status = tc.get("expected_status", "Unknown")

            print(f"\n{idx:2d}. {name}")
            print(f"    Type       : {case_type}")
            print(f"    Description: {desc}")
            print(f"    Expected Status: {exp_status}")

            if tc.get("modified_request"):
                print("    Modified Request:")
                print(json.dumps(tc["modified_request"],
                      indent=6, ensure_ascii=False))

            if tc.get("expected_body") is not None:
                print("    Expected Body:")
                if tc["expected_body"] is None:
                    print("      null (không kiểm tra body cụ thể)")
                else:
                    print(json.dumps(tc["expected_body"],
                          indent=6, ensure_ascii=False))

        print("\n" + "="*60)
        print("Kết thúc danh sách testcase")
        print("="*60 + "\n")

        return testcases

    except Exception as e:
        print(f"Exception: {e}")
        return []


def generate_postman_test_from_ai_case(testcase, response_json):
    lines = [
        f"// AI Generated: {testcase.get('name', 'Testcase')}",
        "const res = pm.response.json();",
        ""
    ]

    status = testcase.get("expected_status", 200)
    lines += [
        f'pm.test("Status code = {status}", function () {{',
        f'    pm.response.to.have.status({status});',
        "});",
        ""
    ]

    if testcase.get("expected_body"):
        flat = flatten_json(testcase["expected_body"])
        for key, val in flat.items():
            js_path = "res" + \
                "".join([f"?.{p}" if not p.startswith(
                    "[") else p for p in key.split(".")])
            val_js = f'"{val}"' if isinstance(val, str) else json.dumps(val)
            lines += [
                f'pm.test("{key} đúng giá trị", function () {{',
                f'    pm.expect({js_path}).to.eql({val_js});',
                "});"
            ]

    return "\n".join(lines)


def classify_fields_with_ai(expected_body, request_body_sample, api_key, model="gemini-1.5-pro"):
    """
    Gọi AI để phân loại từng field trong expected_body là "dynamic" hay "fixed"
    Trả về dict: {"path.to.field": "dynamic" hoặc "fixed"}
    """
    import json as json_lib
    import requests
    import re

    if not expected_body or not api_key:
        return {}

    prompt = f"""
Bạn là chuyên gia API testing hàng đầu, cực kỳ chính xác trong việc phân biệt field động và cố định.

REQUEST BODY GỐC (happy path - các field người dùng gửi lên):
{json_lib.dumps(request_body_sample or {}, indent=2, ensure_ascii=False)}

EXPECTED RESPONSE BODY (cần phân loại):
{json_lib.dumps(expected_body, indent=2, ensure_ascii=False)}

Nhiệm vụ: Phân loại TỪNG field trong expected response là:
- "dynamic": field do server tự sinh, thay đổi mỗi lần chạy (id, uuid, created_time, updated_at, token, timestamp, generated_id, external_ref, trace_id, request_id, version...)
- "fixed": field cố định hoặc phản ánh trực tiếp input/business logic (status, message, code, name, amount, active, description, reason, errors...)

Trả về CHỈ JSON object hợp lệ (không thêm text nào khác):
{{
  "path.to.field1": "dynamic" hoặc "fixed",
  "path.to.field2": "dynamic" hoặc "fixed",
  ...
}}

Ví dụ: nếu có "data.id" → "dynamic", "data.name" → "fixed"
"""

    # === GỌI AI (tương tự generate_advanced_testcases_with_ai) ===
    try:
        if "gemini" in model.lower() or "deep-research" in model.lower():
            base_url = "https://generativelanguage.googleapis.com/v1beta" if "preview" in model else "https://generativelanguage.googleapis.com/v1"
            url = f"{base_url}/models/{model}:generateContent?key={api_key}"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.3,
                    "maxOutputTokens": 2048
                }
            }
            headers = {"Content-Type": "application/json"}
        elif "grok" in model.lower():
            url = "https://api.x.ai/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.3,
                "max_tokens": 2048
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}
        else:  # GPT
            url = "https://api.openai.com/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.3,
                "max_tokens": 2048
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}

        resp = requests.post(url, json=payload, headers=headers, timeout=60)
        if resp.status_code != 200:
            print(f"AI classify error: {resp.status_code} - {resp.text}")
            return {}

        if "gemini" in model.lower() or "deep-research" in model.lower():
            content = resp.json()[
                "candidates"][0]["content"]["parts"][0]["text"]
        else:
            content = resp.json()["choices"][0]["message"]["content"]

        # Parse JSON mạnh mẽ
        content = content.strip().strip("```json").strip("```").strip()
        json_match = re.search(r"\{[\s\S]*\}", content)
        json_str = json_match.group(0) if json_match else content

        try:
            classification = json_lib.loads(json_str)
            print(f"AI phân loại thành công {len(classification)} field")
            return classification
        except Exception as e:
            print(f"Lỗi parse classification JSON: {e}")
            return {}

    except Exception as e:
        print(f"Exception khi gọi AI classify: {e}")
        return {}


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
    import uuid
    import time
    import json as json_lib

    DYNAMIC_KEYWORDS = [
        "id", "uuid", "guid", "token", "key", "trace", "requestid",
        "time", "date", "timestamp",
        "created", "updated", "modified", "inserted", "last",
        "at", "by", "version", "_version"
    ]

    collection_info = {
        "id": str(uuid.uuid4()),
        "name": f"AI Generated Tests - {base_method.upper()} {base_url}",
        "description": f"Tự động sinh bởi tool vào {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Số lượng testcase: {len(testcases)}\n"
        f"Base URL: {base_url}",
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

        header_list = [
            {"key": k, "value": str(v), "type": "text"}
            for k, v in headers.items()
        ]

        body_config = {
            "mode": "raw",
            "raw": json_lib.dumps(body_raw, ensure_ascii=False, separators=(',', ':')),
            "options": {"raw": {"language": "json"}}
        } if body_raw else {"mode": "raw", "raw": ""}

        # Pre-request chống trùng (giữ nguyên như lần trước)
        pre_request_lines = [
            "// Pre-request Script - Tự động chống trùng lặp",
            ""
        ]
        has_dynamic = False
        if body_raw:
            pre_request_lines += [
                "let body = pm.request.body.raw ? JSON.parse(pm.request.body.raw) : {};", ""]
            for key in body_raw.keys():
                lower_key = key.lower()
                if any(k in lower_key for k in ["code", "name", "title", "email", "phone"]):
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

                    elif "email" in lower_key:
                        pre_request_lines += [
                            "const ts = pm.variables.replaceIn('{{$timestamp}}');",
                            f"body['{key}'] = 'test_' + ts + '@auto.com';",
                            ""
                        ]

            if has_dynamic:
                pre_request_lines += [
                    "pm.request.body.update({ mode: 'raw', raw: JSON.stringify(body) });", ""]

        pre_request_script = [{"listen": "prerequest", "script": {
            "exec": pre_request_lines, "type": "text/javascript"}}]

        # Test Script
        test_script_lines = [
            f'pm.test("Status code = {expected_status}", function () {{',
            f'    pm.response.to.have.status({expected_status});',
            '});',
            ''
        ]

        expected_body = tc.get("expected_body")
        if expected_body is not None and expected_body != {}:
            flat = flatten_json(expected_body)

            # === GỌI AI PHÂN LOẠI FIELD (nếu có key) ===
            field_classification = {}
            if api_key and model:
                field_classification = classify_fields_with_ai(
                    expected_body, request_body_sample or {}, api_key, model
                )

            for path, val in flat.items():
                # js_path (giữ nguyên như phiên bản hoàn chỉnh trước)
                parts = path.split(".")
                js_parts = []
                for j, part in enumerate(parts):
                    if part.isdigit():
                        js_parts.append(f"[{part}]")
                    elif "[" in part and part.endswith("]"):
                        js_parts.append(part)
                    else:
                        if j == 0:
                            js_parts.append(part)
                        else:
                            js_parts.append(f"?.{part}")

                base = "pm.response.json()"
                if js_parts:
                    if js_parts[0].startswith("["):
                        js_path = base + "".join(js_parts)
                    else:
                        js_path = base + "." + "".join(js_parts)
                else:
                    js_path = base

                # === ƯU TIÊN AI CLASSIFY → FALLBACK KEYWORD ===
                classification = field_classification.get(path, "").lower()
                if classification == "dynamic":
                    is_dynamic = True
                elif classification == "fixed":
                    is_dynamic = False
                else:
                    lower_path = path.lower()
                    is_dynamic = any(
                        kw in lower_path for kw in DYNAMIC_KEYWORDS)

                    # === XỬ LÝ ASSERTION THÔNG MINH THEO KIỂU DỮ LIỆU ===
                if is_dynamic:
                    # Field dynamic: chỉ kiểm tra kiểu hoặc sự tồn tại của key (an toàn với null/boolean)
                    if val is None:
                        # Trường có thể null → chỉ cần key tồn tại trong object (dù giá trị null)
                        test_script_lines += [
                            f'pm.test("{path} tồn tại (có thể là null)", function () {{',
                            f'    pm.expect(pm.response.json()).to.have.nested.property("{path}");',
                            '});',
                            ''
                        ]
                    elif isinstance(val, bool):
                        # Boolean: kiểm tra kiểu boolean
                        test_script_lines += [
                            f'pm.test("{path} tồn tại và là boolean", function () {{',
                            f'    pm.expect({js_path}).to.be.a("boolean");',
                            '});',
                            ''
                        ]
                        # Tùy chọn: nếu bạn muốn kiểm tra luôn giá trị (ví dụ status luôn true khi thành công)
                        # Bỏ comment 2 dòng dưới nếu cần chặt chẽ hơn
                        # test_script_lines += [
                        #     f'pm.test("{path} = {str(val).lower()}", function () {{',
                        #     f'    pm.expect({js_path}).to.eql({str(val).lower()});',
                        #     '});',
                        #     ''
                        # ]
                    elif isinstance(val, str):
                        test_script_lines += [
                            f'pm.test("{path} tồn tại và là chuỗi", function () {{',
                            f'    pm.expect({js_path}).to.be.a("string");',
                            '});',
                            ''
                        ]
                    elif isinstance(val, (int, float)):
                        test_script_lines += [
                            f'pm.test("{path} tồn tại và là số", function () {{',
                            f'    pm.expect({js_path}).to.be.a("number");',
                            '});',
                            ''
                        ]
                    elif isinstance(val, (list, dict)):
                        test_script_lines += [
                            f'pm.test("{path} tồn tại", function () {{',
                            f'    pm.expect({js_path}).to.exist;',
                            '});',
                            ''
                        ]
                    else:
                        # Các kiểu khác hiếm gặp
                        test_script_lines += [
                            f'pm.test("{path} tồn tại", function () {{',
                            f'    pm.expect({js_path}).to.exist;',
                            '});',
                            ''
                        ]

                else:
                    # Field cố định (fixed): kiểm tra giá trị chính xác như cũ
                    if val is None:
                        val_js = "null"
                    elif isinstance(val, bool):
                        val_js = "true" if val else "false"
                    elif isinstance(val, (int, float)):
                        val_js = str(val)
                    elif isinstance(val, str):
                        val_js = json_lib.dumps(val, ensure_ascii=False)
                    else:
                        val_js = json_lib.dumps(val, ensure_ascii=False)

                    test_script_lines += [
                        f'pm.test("{path} đúng giá trị mong đợi", function () {{',
                        f'    pm.expect({js_path}).to.eql({val_js});',
                        '});',
                        ''
                    ]

        test_script = [{"listen": "test", "script": {
            "exec": test_script_lines, "type": "text/javascript"}}]

        # URL chuẩn
        raw_url = base_url.rstrip("/")
        protocol = "https" if raw_url.startswith("https") else "http"
        if "://" in raw_url:
            no_protocol = raw_url.split("://", 1)[1]
        else:
            no_protocol = raw_url
        if "/" in no_protocol:
            host, path_str = no_protocol.split("/", 1)
            path = path_str.split("/")
        else:
            host = no_protocol
            path = []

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

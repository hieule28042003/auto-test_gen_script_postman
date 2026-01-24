# components/generators.py
import json as json_lib  # Đổi tên để tránh conflict với json module
from asyncio import subprocess
import json
import os
import tempfile
from turtle import st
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
    collection_var_name=None,
    # Thêm tham số mới để biết type testcase (Positive/Negative/...)
    testcase=None
):
    lines = ["// Pre-request Script - Chống trùng dữ liệu & random negative cases"]
    lines.append("// Tự động sinh bởi tool - Đã sửa lỗi trùng const ts/guid")
    lines.append("")

    # Kiểm tra nếu là negative/edge/security case (dựa trên testcase nếu có)
    is_negative = False
    if testcase:
        tc_type = testcase.get("type", "").lower()
        tc_name = testcase.get("name", "").lower()
        if any(x in tc_type for x in ["negative", "edge", "security", "invalid", "duplicate", "missing"]):
            is_negative = True
        elif any(x in tc_name for x in ["negative", "edge", "invalid", "duplicate", "unauthorized", "missing"]):
            is_negative = True

    body_raw = row.get("body")
    if dynamic_configs and body_raw:
        lines.append("// Parse body")
        lines.append("let body = {};")
        lines.append("try {")
        lines.append("    if (pm.request.body && pm.request.body.raw) {")
        lines.append("        body = JSON.parse(pm.request.body.raw);")
        lines.append("    }")
        lines.append("} catch (e) {")
        lines.append("    console.log('Body không phải JSON hợp lệ');")
        lines.append("}")
        lines.append("")

        # KHAI BÁO guid và ts CHỈ 1 LẦN DUY NHẤT
        lines.append("// Khai báo guid và timestamp chỉ 1 lần")
        lines.append("const guid = pm.variables.replaceIn('{{$guid}}');")
        lines.append("const ts = pm.variables.replaceIn('{{$timestamp}}');")
        # Mới: random ngắn gọn
        lines.append(
            "const randomSuffix = '_' + Math.random().toString(36).substring(2, 8);")
        lines.append("")

        # Duyệt tất cả field được cấu hình dynamic
        for field, cfg in dynamic_configs.items():
            action = cfg["action"]
            js_path = field.replace(".", "['").replace(
                "['[", "['").replace("]'", "']")  # hỗ trợ array
            if not js_path.startswith("["):
                js_path = f"['{js_path}']"

            if action in ["Timestamp", "UUID", "Today", "Random ID", "Random"]:
                if action == "Timestamp":
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = Date.now();")
                elif action == "UUID":
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = guid;")
                elif action == "Today":
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = new Date().toISOString().split('T')[0];")
                elif action == "Random ID":
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = Math.random().toString(36).substring(2, 12);")
                elif action == "Random":
                    if cfg["random_type"] == "String (custom ký tự)":
                        length = cfg.get("length", 10)
                        lines.append(f"if (body{js_path} !== undefined) {{")
                        lines.append(
                            f"    const randomStr = Array({length}).fill(0).map(() => Math.random().toString(36)[2]).join('');")
                        lines.append(f"    body{js_path} = randomStr;")
                        lines.append(f"}}")
                    elif cfg["random_type"] == "Number (1-1000)":
                        lines.append(
                            f"if (body{js_path} !== undefined) body{js_path} = Math.floor(Math.random() * 1000) + 1;")
                    elif cfg["random_type"] == "UUID":
                        lines.append(
                            f"if (body{js_path} !== undefined) body{js_path} = guid;")
                    elif cfg["random_type"] == "Timestamp":
                        lines.append(
                            f"if (body{js_path} !== undefined) body{js_path} = Date.now();")

            # Đặc biệt: chống trùng phổ biến (code, email, name...)
            lower_field = field.lower()
            if "code" in lower_field or "taxcode" in lower_field:
                if is_negative:
                    # Negative: random để mỗi lần khác nhau (tránh trùng lặp khi rerun)
                    lines.append(f"if (body{js_path} !== undefined) {{")
                    lines.append(
                        f"    body{js_path} = ('DUPLICATE_' + randomSuffix).toUpperCase();")
                    lines.append(f"}}")
                else:
                    lines.append(f"if (body{js_path} !== undefined) {{")
                    lines.append(
                        f"    body{js_path} = ('AUTO_' + guid).toUpperCase().substring(0,10) + '_' + ts.substring(ts.length - 6);")
                    lines.append(f"}}")
            elif "email" in lower_field:
                if is_negative:
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = 'invalid_' + randomSuffix + '@test.com';")
                else:
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = 'test_' + ts + '@auto.com';")
            elif "name" in lower_field or "buyername" in lower_field or "bankname" in lower_field:
                if is_negative:
                    # Negative: random để tránh trùng khi rerun
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = (body{js_path} || 'DuplicateName') + randomSuffix;")
                else:
                    lines.append(
                        f"if (body{js_path} !== undefined) body{js_path} = (body{js_path} || '') + ' Auto ' + ts;")

        lines.append("")
        lines.append("// Cập nhật body mới")
        lines.append("pm.request.body.update({")
        lines.append("    mode: 'raw',")
        lines.append("    raw: JSON.stringify(body)")
        lines.append("});")

    # Header động (giữ nguyên như cũ)
    if header_configs:
        lines.append("")
        lines.append("// Thay đổi header động")
        for header_key, cfg in header_configs.items():
            action = cfg["action"]
            if action == "Lấy từ API khác":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: pm.environment.get('{cfg['var']}') }});")
            elif action == "Timestamp":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: Date.now().toString() }});")
            elif action == "UUID":
                lines.append(
                    f"pm.request.headers.upsert({{ key: '{header_key}', value: guid }});")

    if len(lines) <= 3:  # Chỉ có comment đầu
        lines.append("// Không có cấu hình động nào")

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


def generate_postman_test_from_ai_case(ai_testcase, actual_response_json=None):
    """
    Generate Postman test script từ AI testcase.
    - Ưu tiên dùng actual_response_json (response thực tế từ run) nếu có
    - Fallback về expected_body từ AI nếu chưa có actual
    - Giữ nguyên logic flatten, dynamic field detection, và assertion kiểu cũ
    """
    lines = ["const res = pm.response.json();", ""]

    # Status code: ưu tiên actual nếu có, fallback về expected từ AI
    expected_status = ai_testcase.get("expected_status", 200)
    if actual_response_json and "status" in actual_response_json:
        expected_status = actual_response_json["status"]  # Heal status thực tế

    lines += [
        f'pm.test("Status code = {expected_status}", function () {{',
        f'    pm.response.to.have.status({expected_status});',
        '});',
        ''
    ]

    # Body: ưu tiên actual nếu có, fallback về expected từ AI
    expected_body = None
    if actual_response_json and "body" in actual_response_json:
        expected_body = actual_response_json["body"]  # Heal body thực tế
        lines.append(
            '// Assertion dùng actual response từ run Newman (self-healed)')
    else:
        expected_body = ai_testcase.get("expected_body")
        lines.append('// Assertion dùng expected body từ AI (chưa heal)')

    if not expected_body or expected_body == {}:
        return "\n".join(lines)

    # Flatten JSON để tạo assertion chi tiết
    flat = flatten_json(expected_body)

    DYNAMIC_KEYWORDS = [
        "id", "uuid", "guid", "token", "key", "trace", "requestid",
        "time", "date", "timestamp", "created", "updated", "modified",
        "inserted", "last", "at", "by", "version", "_version"
    ]

    for path, val in flat.items():
        # Tạo JS path an toàn với optional chaining
        parts = path.split(".")
        js_parts = []
        for j, part in enumerate(parts):
            if part.isdigit() or (part.startswith("[") and part.endswith("]")):
                js_parts.append(part)
            else:
                js_parts.append(f"?.{part}" if j > 0 else part)
        js_path = "res" + \
            ("." if js_parts and not js_parts[0].startswith(
                "[") else "") + "".join(js_parts)

        is_dynamic = any(kw in path.lower() for kw in DYNAMIC_KEYWORDS)

        if is_dynamic:
            if val is None:
                lines += [
                    f'pm.test("{path} tồn tại (có thể null)", function () {{',
                    f'    pm.expect({js_path}).to.exist;',  # Chỉ check tồn tại
                    '});', ''
                ]
            elif isinstance(val, (bool, str, int, float)):
                lines += [
                    f'pm.test("{path} có kiểu đúng", function () {{',
                    f'    pm.expect({js_path}).to.be.a("{type(val).__name__}");',
                    '});', ''
                ]
            else:
                lines += [
                    f'pm.test("{path} tồn tại", function () {{',
                    f'    pm.expect({js_path}).to.exist;',
                    '});', ''
                ]
        else:
            # Giá trị tĩnh: so sánh chính xác
            val_js = "null" if val is None else \
                     "true" if val is True else \
                     "false" if val is False else \
                     str(val) if isinstance(val, (int, float)) else \
                     json_lib.dumps(val, ensure_ascii=False)

            lines += [
                f'pm.test("{path} đúng giá trị", function () {{',
                f'    pm.expect({js_path}).to.eql({val_js});',
                '});', ''
            ]

    return "\n".join(lines)


# Thêm tham số field_intelligence
def generate_advanced_testcases_with_ai(
    request_info,
    response_info,
    api_key,
    model="gemini-3-pro-preview",
    extra_prompt="",
    field_intelligence=None,
    strict_mode=False  # Thêm tham số mới: True = chỉ dùng mô tả, False = AI được đoán
):
    """
    Sinh testcase bằng AI với 3 luồng:
    1. Có field_intelligence + strict_mode=True: CHỈ dùng mô tả, không đoán
    2. Có field_intelligence + strict_mode=False: Dùng mô tả + AI được đoán thêm
    3. Không có field_intelligence: AI phải đoán dựa trên swagger/request/response
    """
    if not api_key:
        return []

    # ==================== XÂY DỰNG FIELD SPEC THEO LUỒNG ====================
    field_spec_str = ""

    # LUỒNG 1 & 2: Có Field Intelligence
    if field_intelligence and isinstance(field_intelligence, dict) and field_intelligence:
        field_spec_str = "\n=== FIELD INTELLIGENCE (NGƯỜI DÙNG CUNG CẤP) ===\n"
        field_spec_str += "Các fields từ request body và thông tin chi tiết:\n\n"

        for field_name, spec in field_intelligence.items():
            field_spec_str += f"• {field_name}:\n"
            field_spec_str += f"  Type: {spec.get('type', 'unknown')}\n"
            if spec.get('required'):
                field_spec_str += f"  Required: YES\n"
            if spec.get('format'):
                field_spec_str += f"  Format: {spec['format']}\n"
            if spec.get('enum'):
                field_spec_str += f"  Allowed Values: {spec['enum']}\n"
            if spec.get('min') is not None:
                field_spec_str += f"  Min: {spec['min']}\n"
            if spec.get('max') is not None:
                field_spec_str += f"  Max: {spec['max']}\n"
            if spec.get('example'):
                field_spec_str += f"  Example: {spec['example']}\n"
            if spec.get('description'):
                field_spec_str += f"  Description: {spec['description']}\n"
            if spec.get('ai_hint'):
                field_spec_str += f"  AI Hint: {spec['ai_hint']}\n"
            field_spec_str += "\n"

        # THÊM HƯỚNG DẪN THEO STRICT MODE
        field_spec_str += "HƯỚNG DẪN CHO AI:\n"
        if strict_mode:
            field_spec_str += "🚫 **STRICT MODE: CHỈ dùng thông tin ở trên, KHÔNG tự đoán thêm**\n"
            field_spec_str += "- REQUIRED fields must always exist in positive cases\n"
            field_spec_str += "- Respect data types, formats, and enum values EXACTLY as described\n"
            field_spec_str += "- Negative cases should violate EXACTLY ONE constraint from the descriptions\n"
            field_spec_str += "- **DO NOT invent new fields or validation rules**\n"
            field_spec_str += "- **DO NOT add testcases based on your own experience**\n"
            field_spec_str += "- **ONLY use the field information provided above**\n"
        else:
            field_spec_str += "✅ **AI HELP ENABLED: Có thể đoán thêm dựa trên kinh nghiệm**\n"
            field_spec_str += "- REQUIRED fields must always exist in positive cases\n"
            field_spec_str += "- Respect data types, formats, and enum values\n"
            field_spec_str += "- Negative cases should violate ONE constraint at a time\n"
            field_spec_str += "- Follow business rules from descriptions/hints\n"
            field_spec_str += "- **You may suggest additional edge cases based on your experience**\n"
            field_spec_str += "- **You may propose creative testcases not explicitly mentioned**\n"

        field_spec_str += "=== END FIELD INTELLIGENCE ===\n\n"

    # LUỒNG 3: Không có Field Intelligence
    elif not field_intelligence:
        field_spec_str = "\n=== NO FIELD INTELLIGENCE PROVIDED ===\n"
        field_spec_str += "⚠️ **AI MUST GUESS request body structure based on:**\n"
        field_spec_str += "1. Sample request body (if available)\n"
        field_spec_str += "2. Sample response structure\n"
        field_spec_str += "3. Common API patterns and your experience\n\n"

        field_spec_str += "HƯỚNG DẪN CHO AI (GUESSING MODE):\n"
        field_spec_str += "- Analyze the sample request/response to infer field structure\n"
        field_spec_str += "- Guess possible fields in request body based on response\n"
        field_spec_str += "- Propose testcases based on common API validations\n"
        field_spec_str += "- Focus on required fields, data types, and format validations\n"
        field_spec_str += "- **You MUST guess since no field information is provided**\n"
        field_spec_str += "=== END NO FIELD INFO ===\n\n"

    # ==================== XÂY DỰNG PROMPT CHÍNH ====================
    prompt = f"""
Bạn là chuyên gia QA API. Sinh testcase chất lượng cao cho endpoint:

**ENDPOINT:**
- Method: {request_info['method']}
- URL: {request_info['url']}

**REQUEST MẪU (Happy Path):**
{json.dumps(request_info.get('body_parsed') or {}, indent=2) if request_info.get('body_parsed') else 'No body sample'}

**RESPONSE MẪU (Status {response_info.get('status_code', 200)}):**
{json.dumps(response_info.get('response_json') or {}, indent=2) if response_info.get('response_json') else 'No response sample'}

{field_spec_str}

{extra_prompt}

**YÊU CẦU CHUNG:**
1. Sinh đa dạng testcase: Positive, Negative, Validation, Edge cases
2. Mỗi testcase chỉ test một vấn đề cụ thể
3. Return đúng format JSON array

**FORMAT OUTPUT (JSON array - strict):**
[
  {{
    "name": "TC01_Positive_Valid",
    "description": "Mô tả ngắn gọn mục đích test",
    "type": "Positive/Negative/Validation/Edge/Security",
    "expected_status": 200/400/401/403/500,
    "modified_request": {{
      "body": {{"field1": "value1", "field2": 123}},
      "headers": {{"Content-Type": "application/json"}}
    }},
    "expected_body": {{"status": true, "message": "Success"}}
  }}
]

{"⚠️ **STRICT MODE ACTIVE**: CHỈ dùng field intelligence đã cung cấp, KHÔNG tự ý thêm fields hoặc testcase!" if strict_mode else "💡 **AI HELP ACTIVE**: Có thể đề xuất thêm testcase sáng tạo dựa trên kinh nghiệm của bạn."}
"""

    try:
        # Gọi AI API (giữ nguyên phần này)
        if "gemini" in model.lower():
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.7,
                    "maxOutputTokens": 8192
                }
            }
            headers = {"Content-Type": "application/json"}
        elif "grok" in model.lower():
            url = "https://api.x.ai/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.7,
                "max_tokens": 6000
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}
        else:
            url = "https://api.openai.com/v1/chat/completions"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.7,
                "max_tokens": 6000
            }
            headers = {"Authorization": f"Bearer {api_key}",
                       "Content-Type": "application/json"}

        resp = requests.post(url, json=payload, headers=headers, timeout=150)
        if resp.status_code != 200:
            print(f"AI Error: {resp.status_code} - {resp.text}")
            return []

        content = resp.json()
        if "gemini" in model.lower():
            text = content["candidates"][0]["content"]["parts"][0]["text"]
        else:
            text = content["choices"][0]["message"]["content"]

        text = text.strip().strip("```json").strip("```").strip()

        # Extract JSON array
        start = text.find('[')
        if start == -1:
            return []
        json_str = text[start:]

        try:
            testcases = json.loads(json_str)

            # ==================== VALIDATE TRONG STRICT MODE ====================
            if strict_mode and field_intelligence:
                validated_testcases = []
                for tc in testcases:
                    if 'modified_request' in tc and 'body' in tc['modified_request']:
                        # Lấy tất cả fields trong request body
                        request_body = tc['modified_request']['body']
                        if isinstance(request_body, dict):
                            # Flatten để kiểm tra nested fields
                            flat_request = flatten_json(request_body)

                            # Kiểm tra từng field có trong field_intelligence không
                            all_valid = True
                            for field_path in flat_request.keys():
                                # Tìm field path tương ứng trong field_intelligence
                                found = False
                                for fi_path in field_intelligence.keys():
                                    # So sánh path: field_path có bắt đầu bằng fi_path không
                                    # hoặc là field con của fi_path
                                    if field_path == fi_path or field_path.startswith(fi_path + "."):
                                        found = True
                                        break

                                if not found:
                                    print(
                                        f"Strict mode: Field '{field_path}' không có trong field intelligence")
                                    all_valid = False
                                    break

                            if all_valid:
                                validated_testcases.append(tc)
                            else:
                                print(
                                    f"Strict mode: Bỏ testcase có fields không trong mô tả")
                        else:
                            # Nếu body không phải dict, vẫn thêm vào
                            validated_testcases.append(tc)
                    else:
                        # Testcase không có modified_request, vẫn thêm vào
                        validated_testcases.append(tc)

                print(
                    f"Strict mode: Filtered {len(testcases)} → {len(validated_testcases)} testcases")
                return validated_testcases

            return testcases

        except json.JSONDecodeError as e:
            print(f"JSON parse error: {e}")
            # Fallback extract từng object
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
                            tc = json.loads(obj_str)
                            testcases.append(tc)
                        except:
                            pass
                        obj_start = None

            # Apply strict mode filter nếu cần
            if strict_mode and field_intelligence and testcases:
                validated_testcases = []
                for tc in testcases:
                    if 'modified_request' in tc and 'body' in tc['modified_request']:
                        request_body = tc['modified_request']['body']
                        if isinstance(request_body, dict):
                            flat_request = flatten_json(request_body)
                            all_valid = True
                            for field_path in flat_request.keys():
                                found = any(field_path == fi_path or field_path.startswith(fi_path + ".")
                                            for fi_path in field_intelligence.keys())
                                if not found:
                                    all_valid = False
                                    break
                            if all_valid:
                                validated_testcases.append(tc)
                        else:
                            validated_testcases.append(tc)
                    else:
                        validated_testcases.append(tc)
                return validated_testcases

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

        # === FIX: Nếu body_raw là string JSON → parse thành dict ===
        if isinstance(body_raw, str):
            try:
                # Parse JSON string thành dict
                body_raw = json_lib.loads(body_raw)
            except json_lib.JSONDecodeError as e:
                print(
                    f"Warning: Không parse được body JSON: {body_raw} - Lỗi: {e}")
                body_raw = {}  # Fallback về dict rỗng để tránh crash

        # Đảm bảo luôn là dict
        if not isinstance(body_raw, dict):
            body_raw = {}
        # === Hết fix ===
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

        # === PRE-REQUEST SCRIPT – CHỐNG TRÙNG & RANDOM CHO NEGATIVE ===
        tc_type = tc.get("type", "").lower()
        tc_name_lower = tc_name.lower()
        is_negative = any(x in tc_type for x in ["negative", "edge", "validation", "security", "invalid"]) or \
            any(x in tc_name_lower for x in [
                "negative", "edge", "invalid", "duplicate", "unauthorized", "missing"])

        pre_request_lines = []

        if body_raw:
            pre_request_lines = [
                "// Pre-request Script - Dynamic & chống trùng / random negative",
                "// Tự động sinh - Đã sửa lỗi trùng biến ts/guid",
                "",
                "let body = {};",
                "try {",
                "    body = pm.request.body.raw ? JSON.parse(pm.request.body.raw) : {};",
                "} catch (e) {",
                "    console.log('Body không phải JSON hợp lệ');",
                "}",
                "",
                "// Khai báo chung",
                "const guid = pm.variables.replaceIn('{{$guid}}');",
                "const ts = pm.variables.replaceIn('{{$timestamp}}');",
                "const randomSuffix = '_' + Math.random().toString(36).substring(2, 8);",
                ""
            ]

            has_change = False

            # Logic cho positive (giữ nguyên cũ)
            if not is_negative:
                for key in body_raw.keys():
                    lower_key = key.lower()
                    if "code" in lower_key or "taxcode" in lower_key:
                        has_change = True
                        pre_request_lines += [
                            f"if (body['{key}'] !== undefined) {{",
                            f"    body['{key}'] = ('AUTO_' + guid).toUpperCase().substring(0,10) + '_' + ts.substring(ts.length - 6);",
                            f"}}",
                            ""
                        ]
                    elif any(k in lower_key for k in ["name", "title", "buyername", "bankname"]):
                        has_change = True
                        pre_request_lines += [
                            f"if (body['{key}'] !== undefined) {{",
                            f"    body['{key}'] = (body['{key}'] || '') + ' Auto ' + ts;",
                            f"}}",
                            ""
                        ]
                    elif any(k in lower_key for k in ["email", "username"]):
                        has_change = True
                        pre_request_lines += [
                            f"if (body['{key}'] !== undefined) {{",
                            f"    body['{key}'] = 'test_' + ts + '@auto.com';",
                            f"}}",
                            ""
                        ]

            # Logic cho negative/duplicate/invalid (mới, nhưng chỉ random nếu cần tránh trùng)
            else:
                pre_request_lines += [
                    "// Negative/Edge case: Giữ nguyên body để gây lỗi đúng (không random chính field gây lỗi)",
                    "// → Chỉ random nếu testcase là duplicate để tránh 'chỉ fail lần 1'"
                ]

                for key in body_raw.keys():
                    lower_key = key.lower()
                    if "duplicate" in tc_name_lower and ("name" in lower_key or "code" in lower_key):
                        has_change = True
                        pre_request_lines += [
                            f"if (body['{key}'] !== undefined) {{",
                            f"    body['{key}'] = (body['{key}'] || 'TestDuplicate') + randomSuffix;",
                            f"    console.log('Duplicate negative random {key}: ' + body['{key}']);",
                            f"}}",
                            ""
                        ]
                    elif "unauthorized" in tc_name_lower and "authorization" in lower_key.lower():
                        has_change = True
                        pre_request_lines += [
                            "// Random invalid token cho unauthorized",
                            f"pm.request.headers.upsert({{ key: '{key}', value: 'Bearer invalid_' + Date.now() }});"
                        ]

                    # Bỏ random missing comId vì có thể làm lệch error (như bạn gặp)
                    # Nếu cần, thêm if "missing" in tc_name_lower:
                    # if "comid" in lower_key:
                    #     pre_request_lines += [f"delete body['{key}']; // Force missing comId"]

            if has_change:
                pre_request_lines += [
                    "// Cập nhật body mới",
                    "pm.request.body.update({",
                    "    mode: 'raw',",
                    "    raw: JSON.stringify(body)",
                    "});"
                ]
            else:
                pre_request_lines += [
                    "// Không cần thay đổi body cho case này"
                ]

        else:
            pre_request_lines = [
                "// Không có body → Pre-request trống"
            ]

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

# hàm gen testcase từ Swagger vào


def generate_testcases_from_swagger(swagger_data, path, method_lower):
    """
    Sinh testcase từ OpenAPI schema cho một endpoint cụ thể
    Trả về list testcase giống định dạng AI
    """
    testcases = []

    if not swagger_data or 'paths' not in swagger_data:
        return testcases

    paths = swagger_data['paths']
    if path not in paths:
        return testcases

    operation = paths[path].get(method_lower)
    if not operation:
        return testcases

    # Helper để resolve $ref
    def resolve_ref(ref):
        if not ref.startswith("#/"):
            return {}
        parts = ref[2:].split("/")
        current = swagger_data
        for part in parts:
            current = current.get(part, {})
        return current

    # Positive case
    positive_case = {
        "name": "Positive - Valid Request",
        "description": "Gửi request hợp lệ với tất cả field required",
        "type": "Positive",
        "expected_status": 200,
        "modified_request": {"body": {}, "headers": {}},
        "expected_body": None
    }

    # Xử lý requestBody
    request_body = operation.get("requestBody", {})
    if request_body.get("required") and "content" in request_body:
        content_types = request_body["content"]
        if "application/json" in content_types:
            schema = content_types["application/json"].get("schema", {})
            if "$ref" in schema:
                schema = resolve_ref(schema["$ref"])
            elif "allOf" in schema:
                # Giản lược: chỉ lấy phần properties đầu tiên
                schema = schema["allOf"][0].get(
                    "properties", {}) if schema["allOf"] else {}

            properties = schema.get("properties", {})
            required_fields = schema.get("required", [])

            body_example = {}
            for prop_name, prop_schema in properties.items():
                if "$ref" in prop_schema:
                    prop_schema = resolve_ref(prop_schema["$ref"])

                prop_type = prop_schema.get("type", "string")
                format_ = prop_schema.get("format")
                example = prop_schema.get("example")

                if example is not None:
                    value = example
                elif prop_type == "string":
                    value = "test_string" if prop_name not in [
                        "email"] else "test@example.com"
                elif prop_type == "integer" or format_ == "int32" or format_ == "int64":
                    value = 1
                elif prop_type == "number":
                    value = 1.0
                elif prop_type == "boolean":
                    value = True
                elif prop_type == "array":
                    value = []
                elif prop_type == "object":
                    value = {}
                else:
                    value = "test"

                body_example[prop_name] = value

            positive_case["modified_request"]["body"] = body_example

            # Negative: missing required fields
            for field in required_fields:
                if field in body_example:
                    missing_case = {
                        "name": f"Negative - Missing required field: {field}",
                        "description": f"Thiếu trường bắt buộc {field}",
                        "type": "Negative",
                        "expected_status": 400,
                        "modified_request": {"body": {k: v for k, v in body_example.items() if k != field}},
                        "expected_body": None
                    }
                    testcases.append(missing_case)

            # Negative: invalid type
            for field, schema in properties.items():
                prop_type = schema.get("type")
                if prop_type in ["integer", "number"]:
                    invalid_case = {
                        "name": f"Negative - Invalid type for {field}",
                        "description": f"Gửi chuỗi thay vì số cho {field}",
                        "type": "Validation",
                        "expected_status": 400,
                        "modified_request": {"body": body_example.copy()},
                        "expected_body": None
                    }
                    invalid_case["modified_request"]["body"][field] = "invalid_string"
                    testcases.append(invalid_case)

            # Boundary nếu có min/max
            for field, schema in properties.items():
                if "minimum" in schema or "maximum" in schema:
                    boundary_case = {
                        "name": f"Boundary - Out of range for {field}",
                        "description": f"Giá trị ngoài giới hạn cho {field}",
                        "type": "Validation",
                        "expected_status": 400,
                        "modified_request": {"body": body_example.copy()},
                        "expected_body": None
                    }
                    min_val = schema.get("minimum", 0)
                    boundary_case["modified_request"]["body"][field] = min_val - 1
                    testcases.append(boundary_case)

    testcases.insert(0, positive_case)  # Positive luôn ở đầu
    return testcases


def run_postman_collection(collection_json):
    """
    Chạy Postman collection sử dụng Newman và trả về report JSON.
    """
    try:
        # Lưu collection vào file tạm
        with tempfile.NamedTemporaryFile(mode="w+", suffix=".json", delete=False) as coll_file:
            json.dump(collection_json, coll_file, ensure_ascii=False, indent=2)
            coll_path = coll_file.name

        # File report tạm
        report_path = tempfile.mktemp(suffix=".json")

        # Chạy Newman
        cmd = [
            "newman", "run", coll_path,
            "--reporters", "json",
            "--reporter-json-export", report_path
        ]
        process = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300)  # Timeout 5 phút

        if process.returncode != 0:
            print(f"Newman Error: {process.stderr}")
            return None

        # Đọc report
        with open(report_path, "r", encoding="utf-8") as f:
            report = json.load(f)

        # Xóa file tạm
        os.unlink(coll_path)
        os.unlink(report_path)

        return report

    except Exception as e:
        print(f"Exception khi chạy Newman: {e}")
        return None


def build_expected_from_newman(newman_report):
    """
    Tạo expected_status + expected_body từ Newman result
    Trả về dict: { testcase_name : {status, body} }
    """
    result = {}

    executions = newman_report["run"]["executions"]

    for exe in executions:
        name = exe["item"]["name"]

        res = exe.get("response")
        if not res:
            continue

        status = res["code"]

        try:
            body = json.loads(res["stream"])
        except:
            body = None

        result[name] = {
            "status": status,
            "body": body
        }

    return result


def normalize_expected(obj):
    DYNAMIC = [
        "id", "uuid", "guid", "token", "key", "trace", "requestid",
        "time", "date", "timestamp",
        "created", "updated", "modified", "inserted", "last",
        "at", "by", "version", "_version"
    ]

    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if any(d in k.lower() for d in DYNAMIC):
                out[k] = "<exists>"
            else:
                out[k] = normalize_expected(v)
        return out

    if isinstance(obj, list):
        return [normalize_expected(obj[0])] if obj else []

    return obj

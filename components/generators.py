# components/generators.py
import datetime
import json  # Đảm bảo import json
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

# Sửa phần khai báo hàm để nhận thêm 2 tham số mới


def generate_advanced_testcases_with_ai(
    request_info,
    response_info,
    api_key,
    model,
    extra_prompt="",
    field_intelligence=None,
    strict_mode=False,
    user_requirements_are_mandatory=True,
    ai_help_enabled=True
):
    """
    Generate testcases với AI, đảm bảo mỗi testcase có đầy đủ headers
    """

    import json
    import time
    from openai import OpenAI
    import google.generativeai as genai

    print(f"DEBUG: Generating testcases with AI (model: {model})")
    print(
        f"DEBUG: Field intelligence provided: {field_intelligence is not None}")
    print(
        f"DEBUG: Request headers count: {len(request_info.get('headers', {}))}")

    # Chuẩn bị prompt
    prompt = f"""
You are an expert API QA engineer. Generate high-quality testcases for this endpoint:

Endpoint: {request_info['method'].upper()} {request_info['url']}

Request Sample:
{json.dumps(request_info.get('body_parsed') or {}, indent=2)}

Response Sample (status {response_info['status_code']}):
{json.dumps(response_info['response_json'], indent=2)}

Request Headers:
{json.dumps(request_info.get('headers', {}), indent=2)}

{extra_prompt}

IMPORTANT: Each testcase MUST include:
1. name: Short descriptive name
2. description: Detailed purpose
3. type: Positive / Negative / Validation / Edge / Security
4. expected_status: HTTP status code
5. modified_request: ONLY fields that change (body and headers)
6. expected_body: Specific error messages if any

CRITICAL RULE: Each testcase MUST preserve original request headers unless explicitly testing header changes.
If modified_request includes headers, it should ONLY include the headers being changed/tested.

Generate testcases as a JSON array.
"""

    try:
        # Call AI based on model
        if "grok" in model.lower():
            client = OpenAI(
                base_url="https://api.x.ai/v1",
                api_key=api_key
            )
            response = client.chat.completions.create(
                model="grok-beta",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                max_tokens=4000
            )
            content = response.choices[0].message.content

        elif "gemini" in model.lower():
            genai.configure(api_key=api_key)
            ai_model = genai.GenerativeModel(model)
            response = ai_model.generate_content(prompt)
            content = response.text

        elif "gpt" in model.lower():
            client = OpenAI(api_key=api_key)
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.7,
                max_tokens=4000
            )
            content = response.choices[0].message.content

        else:
            raise ValueError(f"Unsupported model: {model}")

        # Parse AI response
        print(f"DEBUG: AI response length: {len(content)} chars")

        # Extract JSON from response (handle markdown code blocks)
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        # Parse JSON
        try:
            testcases = json.loads(content)
        except json.JSONDecodeError as e:
            print(f"ERROR parsing JSON: {e}")
            print(f"Raw content: {content[:500]}...")

            # Try to find JSON array
            import re
            json_match = re.search(r'\[\s*\{.*\}\s*\]', content, re.DOTALL)
            if json_match:
                testcases = json.loads(json_match.group(0))
            else:
                raise

        # ==================== ĐẢM BẢO HEADERS TRONG MỖI TESTCASE ====================
        print(f"DEBUG: Processing {len(testcases)} testcases for headers...")

        # Lấy headers gốc từ request
        original_headers = request_info.get('headers', {}).copy()

        # Đảm bảo Content-Type nếu có body
        if request_info.get('body_parsed'):
            if 'Content-Type' not in [k.lower() for k in original_headers.keys()]:
                original_headers['Content-Type'] = 'application/json'

        for i, tc in enumerate(testcases):
            # Debug info
            print(f"DEBUG Testcase {i+1}: '{tc.get('name', 'Unnamed')}'")

            # Đảm bảo có modified_request
            if "modified_request" not in tc:
                tc["modified_request"] = {}

            modified_request = tc["modified_request"]

            # Xử lý HEADERS
            headers_in_tc = modified_request.get("headers", {})

            # Case 1: Testcase không thay đổi headers → dùng headers gốc
            if not headers_in_tc:
                modified_request["headers"] = original_headers.copy()
                print(
                    f"  → Added original headers ({len(original_headers)} headers)")

            # Case 2: Testcase chỉ thay đổi một vài headers → merge với headers gốc
            else:
                # Tạo headers mới: bắt đầu từ gốc, update với changes
                merged_headers = original_headers.copy()
                merged_headers.update(headers_in_tc)
                modified_request["headers"] = merged_headers
                print(
                    f"  → Merged headers: {len(original_headers)} original + {len(headers_in_tc)} changes = {len(merged_headers)} total")

            # Xử lý BODY
            body_in_tc = modified_request.get("body", {})

            # Case A: Testcase có body thay đổi → đảm bảo Content-Type
            if body_in_tc:
                current_headers = modified_request.get("headers", {})
                if 'Content-Type' not in [k.lower() for k in current_headers.keys()]:
                    modified_request["headers"]["Content-Type"] = 'application/json'
                    print(f"  → Added Content-Type for body")

            # Case B: Testcase test missing body → remove Content-Type
            elif "body" in modified_request and modified_request["body"] is None:
                headers = modified_request.get("headers", {})
                # Xóa Content-Type nếu body là null/empty
                content_type_keys = [
                    k for k in headers.keys() if k.lower() == 'content-type']
                for key in content_type_keys:
                    del headers[key]
                print(f"  → Removed Content-Type (no body)")

            # Log final headers
            final_headers = modified_request.get("headers", {})
            print(f"  → Final headers: {len(final_headers)} items")
            if final_headers:
                print(f"     Keys: {list(final_headers.keys())}")

        # ==================== THÊM FIELD INTELLIGENCE RULES VÀO DESCRIPTION ====================
        if field_intelligence:
            print(f"DEBUG: Adding field intelligence info to testcases")

            for tc in testcases:
                if "description" not in tc:
                    tc["description"] = ""

                # Thêm field intelligence summary
                field_summary = "\n\n=== FIELD INTELLIGENCE RULES ===\n"

                req_fields = []
                for path, data in field_intelligence.items():
                    # Chỉ lấy request fields
                    if any(prefix in path.lower() for prefix in ["response", "data.", "result.", "items.", "error."]):
                        continue

                    field_name = path.split('.')[-1]
                    rules = []

                    if data.get('required', False):
                        rules.append("REQUIRED")

                    if data.get('enum'):
                        rules.append(f"ENUM: {data['enum']}")

                    if data.get('ai_hint'):
                        rules.append(f"HINT: {data['ai_hint']}")

                    if data.get('description'):
                        rules.append(f"DESC: {data['description']}")

                    if rules:
                        req_fields.append(
                            f"- {field_name}: {', '.join(rules)}")

                if req_fields:
                    field_summary += "\n".join(req_fields)
                    tc["description"] += field_summary

        print(
            f"DEBUG: Testcase generation completed with {len(testcases)} testcases")

        # Thêm metadata
        for i, tc in enumerate(testcases):
            tc["_metadata"] = {
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "model": model,
                "has_field_intelligence": field_intelligence is not None,
                "headers_count": len(tc.get("modified_request", {}).get("headers", {})),
                "original_url": request_info['url'],
                "original_method": request_info['method']
            }

        return testcases

    except Exception as e:
        print(f"ERROR in generate_advanced_testcases_with_ai: {str(e)}")
        import traceback
        print(traceback.format_exc())

        # Fallback: create basic testcases
        basic_testcases = [
            {
                "name": "Positive_HappyPath",
                "description": "Basic positive test with all required fields",
                "type": "Positive",
                "expected_status": 200,
                "modified_request": {
                    "headers": request_info.get('headers', {}).copy(),
                    "body": request_info.get('body_parsed', {}).copy()
                },
                "_metadata": {
                    "fallback": True,
                    "error": str(e)
                }
            }
        ]

        # Ensure Content-Type
        for tc in basic_testcases:
            if tc["modified_request"].get("body"):
                headers = tc["modified_request"].get("headers", {})
                if 'Content-Type' not in [k.lower() for k in headers.keys()]:
                    headers['Content-Type'] = 'application/json'

        return basic_testcases


def generate_postman_collection(
    testcases,
    base_method,
    base_url,
    base_headers,
    response_sample=None,
    request_body_sample=None,
    api_key=None,
    model=None,
    field_intelligence=None  # THÊM THAM SỐ MỚI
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
        "description": f"Tự động sinh vào {time.strftime('%Y-%m-%d %H:%M:%S')}\nSố testcase: {len(testcases)}\nField Intelligence: {'Có' if field_intelligence else 'Không'}",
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

        # ========== PRE-REQUEST SCRIPT CẢI TIẾN VỚI FIELD INTELLIGENCE ==========
        tc_type = tc.get("type", "").lower()
        tc_name_lower = tc_name.lower()
        is_negative = any(x in tc_type for x in ["negative", "edge", "validation", "security", "invalid"]) or \
            any(x in tc_name_lower for x in [
                "negative", "edge", "invalid", "duplicate", "unauthorized", "missing"])

        # Xác định có cần pre-request không
        needs_pre_request = True

        # Nếu là testcase check duplicate thì KHÔNG thêm pre-request (giữ nguyên để test duplicate)
        if "duplicate" in tc_name_lower and any(word in tc_name_lower for word in ["check", "test", "validate"]):
            needs_pre_request = False

        # Nếu là testcase missing required field thì cũng KHÔNG thay đổi
        if "missing" in tc_name_lower and any(word in tc_name_lower for word in ["required", "field"]):
            needs_pre_request = False

        pre_request_lines = []

        if needs_pre_request and body_raw:
            pre_request_lines = [
                "// ===================================================================",
                f"// PRE-REQUEST SCRIPT: {tc_name}",
                f"// Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"// Field Intelligence: {'Enabled' if field_intelligence else 'Disabled'}",
                "// ===================================================================",
                "",
                "try {",
                "    let body = pm.request.body.raw ? JSON.parse(pm.request.body.raw) : {};",
                "",
                "    // Tạo unique identifiers để tránh trùng dữ liệu",
                "    const timestamp = Date.now().toString().slice(-6);",
                "    const randomNum = Math.floor(Math.random() * 1000);",
                "    const uniqueSuffix = timestamp + '_' + randomNum;",
                "",
                "    console.log('🔧 Pre-request: Making data unique for multiple runs');",
                "    console.log('Unique suffix:', uniqueSuffix);",
                "",
                "    // ========== RULES TỪ FIELD INTELLIGENCE ==========",
            ]

            # Thêm rules từ Field Intelligence nếu có
            if field_intelligence:
                field_rules_added = False
                pre_request_lines.append("    // Field Intelligence Rules:")

                for field_path, field_info in field_intelligence.items():
                    # Chỉ xử lý field trong request (không phải response field)
                    if any(prefix in field_path.lower() for prefix in
                           ["response", "data.", "result.", "items.", "error."]):
                        continue

                    ai_hint = field_info.get('ai_hint', '').lower()
                    description = field_info.get('description', '').lower()
                    field_name = field_path.split(
                        '.')[-1]  # Lấy tên field cuối cùng

                    # Rule 1: Field yêu cầu unique (không được trùng)
                    if any(keyword in ai_hint for keyword in
                           ['không được trùng', 'unique', 'duy nhất', 'phải khác nhau']):
                        field_rules_added = True
                        pre_request_lines.extend([
                            f"    // Field: '{field_name}' - KHÔNG ĐƯỢC TRÙNG",
                            f"    if (body['{field_name}'] !== undefined && typeof body['{field_name}'] === 'string') {{",
                            f"        // Giữ nguyên format, chỉ thêm suffix",
                            f"        const baseValue = body['{field_name}'].replace(/_[0-9]{{6}}_[0-9]{{3}}$/, '');",
                            f"        body['{field_name}'] = baseValue + '_' + uniqueSuffix;",
                            f"        console.log(`✓ Field Intelligence: Made ${{'{field_name}'}} unique: ${{body['{field_name}']}}`);",
                            f"    }}",
                            ""
                        ])

                    # Rule 2: Field bắt buộc (required) nhưng empty
                    elif field_info.get('required', False):
                        field_rules_added = True
                        pre_request_lines.extend([
                            f"    // Field: '{field_name}' - BẮT BUỘC",
                            f"    if (body['{field_name}'] === undefined || body['{field_name}'] === '' || body['{field_name}'] === null) {{",
                            f"        // Tạo giá trị mặc định dựa trên kiểu dữ liệu",
                            f"        const fieldType = '{field_info.get('type', 'string')}';",
                            f"        if (fieldType === 'string') {{",
                            f"            body['{field_name}'] = 'AUTO_' + '{field_name.upper()}' + '_' + uniqueSuffix;",
                            f"        }} else if (fieldType === 'number' || fieldType === 'integer') {{",
                            f"            body['{field_name}'] = 10000 + randomNum;",
                            f"        }} else if (fieldType === 'boolean') {{",
                            f"            body['{field_name}'] = true;",
                            f"        }}",
                            f"        console.log(`⚠️ Field Intelligence: Added required field ${{'{field_name}'}}: ${{body['{field_name}']}}`);",
                            f"    }}",
                            ""
                        ])

                if not field_rules_added:
                    pre_request_lines.append(
                        "    // No specific Field Intelligence rules found")

            # ========== RULES MẶC ĐỊNH CHO COMMON FIELDS ==========
            pre_request_lines.extend([
                "",
                "    // ========== DEFAULT RULES FOR COMMON FIELDS ==========",
                "    Object.keys(body).forEach(key => {",
                "        const lowerKey = key.toLowerCase();",
                "        const value = body[key];",
                "",
                "        // 1. SKU / CODE / ID - luôn unique",
                "        if (lowerKey.includes('sku') || lowerKey.includes('code') || ",
                "            lowerKey.includes('ma') || lowerKey === 'id') {",
                "            if (typeof value === 'string') {",
                "                const base = value.replace(/_[0-9]+_[0-9]+$/, '');",
                "                body[key] = base + '_' + uniqueSuffix;",
                "                console.log(`✓ Made ${key} unique: ${body[key]}`);",
                "            }",
                "        }",
                "",
                "        // 2. NAME - thêm timestamp để nhận diện",
                "        else if (lowerKey.includes('name') || lowerKey.includes('ten')) {",
                "            if (typeof value === 'string') {",
                "                if (!value.includes('[Auto_')) {",
                "                    body[key] = value + ' [Auto_' + timestamp + ']';",
                "                    console.log(`✓ Added auto tag to ${key}: ${body[key]}`);",
                "                }",
                "            }",
                "        }",
                "",
                "        // 3. EMAIL - thêm timestamp trước @",
                "        else if (lowerKey.includes('email')) {",
                "            if (typeof value === 'string' && value.includes('@')) {",
                "                const [localPart, domain] = value.split('@');",
                "                const cleanLocal = localPart.replace(/_[0-9]+_[0-9]+$/, '');",
                "                body[key] = cleanLocal + '_' + timestamp + '@' + domain;",
                "                console.log(`✓ Made email unique: ${body[key]}`);",
                "            }",
                "        }",
                "    });",
                "",
                "    // ========== XỬ LÝ ĐẶC BIỆT CHO NEGATIVE TESTCASES ==========",
            ])

            # Xử lý đặc biệt cho negative cases
            if is_negative:
                pre_request_lines.extend([
                    "    console.log('⚠️ Negative testcase - Limited modifications');",
                    "",
                    "    // Chỉ random nếu là duplicate test (để có thể chạy nhiều lần)",
                    "    if (body['sku'] !== undefined && tcName.includes('duplicate')) {",
                    "        body['sku'] = body['sku'] + '_' + uniqueSuffix;",
                    "        console.log('Randomized SKU for duplicate test');",
                    "    }",
                    "",
                    "    // Giữ nguyên các field gây lỗi cho negative tests",
                    "    // (ví dụ: invalid format, missing required field, etc.)",
                ])

            # Kết thúc pre-request script
            pre_request_lines.extend([
                "",
                "    // Cập nhật request body",
                "    pm.request.body.update({",
                "        mode: 'raw',",
                "        raw: JSON.stringify(body, null, 2)",
                "    });",
                "",
                "    console.log('✅ Pre-request completed successfully');",
                "    console.log('Modified body preview:', JSON.stringify(body).substring(0, 200) + '...');",
                "",
                "} catch (error) {",
                "    console.error('❌ Error in pre-request:', error.message);",
                "    console.error(error.stack);",
                "}",
                "",
                "// Lưu thông tin về Field Intelligence nếu có",
                f"const hasFieldIntel = {json_lib.dumps(bool(field_intelligence))};",
                "if (hasFieldIntel) {",
                "    pm.variables.set('field_intelligence_enabled', 'true');",
                "    pm.variables.set('generated_timestamp', Date.now());",
                "}",
            ])

            pre_request_script = [{"listen": "prerequest", "script": {
                "exec": pre_request_lines, "type": "text/javascript"}}]

        else:
            # Không có pre-request hoặc không cần
            pre_request_script = []

        # ========== TEST SCRIPT (GIỮ NGUYÊN) ==========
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
# Thêm hàm này vào components/generators.py hoặc app.py


def fix_required_fields_in_testcases(testcases, original_request_body, field_intelligence):
    if not testcases or not field_intelligence:
        return testcases

    # Parse original nếu là string
    if isinstance(original_request_body, str):
        try:
            original_request_body = json.loads(original_request_body)
        except json.JSONDecodeError:
            print("Warning: Không parse được original_request_body - fallback dict rỗng")
            original_request_body = {}

    if not isinstance(original_request_body, dict):
        original_request_body = {}

    # Lấy required fields (handle nested path như "address.street")
    required_fields = [field for field, spec in field_intelligence.items(
    ) if spec.get('required', False)]

    if not required_fields:
        return testcases

    from components.utils import flatten_json  # Giả sử bạn có flatten_json

    fixed_testcases = []

    for tc in testcases:
        if 'modified_request' not in tc or 'body' not in tc['modified_request']:
            fixed_testcases.append(tc)
            continue

        modified_body = tc['modified_request']['body']
        if not isinstance(modified_body, dict):
            fixed_testcases.append(tc)
            continue

        # Copy full original body
        fixed_body = original_request_body.copy()

        # Override với modified (bao gồm xóa nếu value=None cho missing)
        for key, value in modified_body.items():
            if value is None and 'missing' in tc.get('name', '').lower():
                if key in fixed_body:
                    del fixed_body[key]
            else:
                fixed_body[key] = value  # Override hoặc thêm

        # Đối với positive: Check và add required nếu thiếu (handle nested)
        if tc.get('type', '').lower() == 'positive':
            flat_fixed = flatten_json(fixed_body)
            for req_field in required_fields:
                # Check nếu path tồn tại (ví dụ: address.street)
                if req_field not in flat_fixed:
                    # Thêm từ original nếu có
                    if req_field in flatten_json(original_request_body):
                        # Cần set deep - nhưng đơn giản, giả sử flat path là dot notation
                        # Để set deep, dùng helper function (thêm nếu cần)
                        def set_nested(d, path, val):
                            parts = path.split('.')
                            current = d
                            for part in parts[:-1]:
                                if part not in current:
                                    current[part] = {}
                                current = current[part]
                            current[parts[-1]] = val

                        orig_flat = flatten_json(original_request_body)
                        set_nested(fixed_body, req_field,
                                   orig_flat.get(req_field))
                    # Hoặc từ example/enum
                    elif field_intelligence.get(req_field, {}).get('example'):
                        set_nested(fixed_body, req_field,
                                   field_intelligence[req_field]['example'])
                    elif field_intelligence.get(req_field, {}).get('enum'):
                        set_nested(fixed_body, req_field,
                                   field_intelligence[req_field]['enum'][0])
                    else:
                        print(
                            f"Warning: Không thể add required field {req_field} cho positive case")

        tc['modified_request']['body'] = fixed_body
        fixed_testcases.append(tc)

    return fixed_testcases


def normalize_ai_testcases(testcases, base_body):
    """
    Fix các testcase mà AI sinh sai (dùng meta như body_remove)
    base_body: dict body mẫu từ request gốc
    """
    if not testcases:
        return testcases

    fixed = []
    for tc in testcases:
        if 'modified_request' not in tc or 'body' not in tc['modified_request']:
            fixed.append(tc)
            continue

        body = tc['modified_request']['body']
        if not isinstance(body, dict):
            fixed.append(tc)
            continue

        # Phát hiện và fix kiểu sai phổ biến
        if "body_remove" in body and isinstance(body.get("body_remove"), (list, str)):
            fields_to_remove = body["body_remove"] if isinstance(
                body["body_remove"], list) else [body["body_remove"]]
            fixed_body = base_body.copy() if isinstance(base_body, dict) else {}
            for field in fields_to_remove:
                fixed_body.pop(field, None)  # xóa field
            tc['modified_request']['body'] = fixed_body

        # Các kiểu meta khác (nếu AI sinh thêm)
        for bad_key in ["remove_fields", "missing_fields", "delete", "action"]:
            if bad_key in body:
                # Bỏ qua hoặc log, nhưng ít nhất giữ body gốc
                tc['modified_request']['body'] = base_body.copy()
                break

        fixed.append(tc)

    return fixed


def generate_simple_pre_request(request_body, field_intelligence=None, testcase_name=""):
    """
    Tạo pre-request đơn giản: thêm timestamp để tránh duplicate

    Rules đơn giản:
    1. Field có 'sku', 'code', 'ma' → thêm timestamp
    2. Field 'name', 'ten' → thêm [Auto_timestamp]
    3. Field 'email' → thêm timestamp trước @
    4. Các field khác có trong field_intelligence với rule "unique" → thêm timestamp
    """

    script = f"""// AUTO PRE-REQUEST FOR UNIQUE DATA GENERATION
// Testcase: {testcase_name}
// Generated: {datetime.now().isoformat()}

try {{
    // Get current request body
    let body = JSON.parse(pm.request.body.raw || '{{}}');
    
    // Generate unique identifiers
    const timestamp = Date.now().toString().slice(-6);  // 6 chữ số cuối
    const randomNum = Math.floor(Math.random() * 1000); // số ngẫu nhiên 0-999
    const uniqueSuffix = timestamp + '_' + randomNum;
    
    console.log('🔧 Pre-request: Making data unique for re-runs');
    console.log('Unique suffix:', uniqueSuffix);
    
    // Simple rules - đơn giản, dễ hiểu
    Object.keys(body).forEach(key => {{
        const lowerKey = key.toLowerCase();
        const value = body[key];
        
        // 1. SKU / CODE / ID - luôn unique
        if (lowerKey.includes('sku') || lowerKey.includes('code') || 
            lowerKey.includes('ma') || lowerKey === 'id') {{
            if (typeof value === 'string') {{
                // Giữ nguyên phần đầu, thêm suffix
                const base = value.replace(/_[0-9]+_[0-9]+$/, '');
                body[key] = base + '_' + uniqueSuffix;
                console.log(`✓ Made ${{key}} unique: ${{body[key]}}`);
            }}
        }}
        
        // 2. NAME - thêm timestamp để nhận diện
        else if (lowerKey.includes('name') || lowerKey.includes('ten')) {{
            if (typeof value === 'string') {{
                // Chỉ thêm nếu chưa có [Auto_]
                if (!value.includes('[Auto_')) {{
                    body[key] = value + ' [Auto_' + timestamp + ']';
                    console.log(`✓ Added auto tag to ${{key}}: ${{body[key]}}`);
                }}
            }}
        }}
        
        // 3. EMAIL - thêm timestamp trước @
        else if (lowerKey.includes('email')) {{
            if (typeof value === 'string' && value.includes('@')) {{
                const [localPart, domain] = value.split('@');
                const cleanLocal = localPart.replace(/_[0-9]+_[0-9]+$/, '');
                body[key] = cleanLocal + '_' + timestamp + '@' + domain;
                console.log(`✓ Made email unique: ${{body[key]}}`);
            }}
        }}
    }});
    
    // Check field intelligence for additional unique rules
    {generate_field_intelligence_rules(field_intelligence)}
    
    // Update request body với dữ liệu đã chỉnh sửa
    pm.request.body.update({{
        mode: 'raw',
        raw: JSON.stringify(body, null, 2)
    }});
    
    console.log('✅ Pre-request completed successfully');
    console.log('Modified body:', JSON.stringify(body, null, 2));
    
}} catch (error) {{
    console.error('❌ Error in pre-request:', error.message);
    console.error(error.stack);
}}
"""
    return script


def generate_field_intelligence_rules(field_intelligence):
    """
    Tạo JavaScript code từ field intelligence rules
    """
    if not field_intelligence:
        return "    // No field intelligence provided"

    js_code = []
    js_code.append("    // Field Intelligence Rules:")

    for field_path, field_info in field_intelligence.items():
        ai_hint = field_info.get('ai_hint', '').lower()
        description = field_info.get('description', '').lower()

        # Chỉ xử lý field trong request (không phải response)
        if any(prefix in field_path.lower() for prefix in
               ["response", "data.", "result.", "items.", "error"]):
            continue

        # Rule: Field yêu cầu unique
        if ('không được trùng' in ai_hint or 'unique' in ai_hint or
                'duy nhất' in ai_hint or 'không được trùng' in description):

            # Extract field name từ path (có thể là nested: product.sku → sku)
            field_name = field_path.split('.')[-1]

            js_code.append(f"""    
        // Field Intelligence: {field_path} - Không được trùng
        if (body['{field_name}'] !== undefined) {{
            const currentValue = body['{field_name}'];
            if (typeof currentValue === 'string') {{
                // Giữ nguyên format, chỉ thêm suffix
                const baseValue = currentValue.replace(/_[0-9]+_[0-9]+$/, '');
                body['{field_name}'] = baseValue + '_' + uniqueSuffix;
                console.log(`✓ Field Intelligence: Made ${{'{field_name}'}} unique: ${{body['{field_name}']}}`);
            }}
        }}
""")

    return "\n".join(js_code)


def get_consistent_headers(editor_headers, original_tc=None):
    """
    Lấy headers nhất quán từ nhiều nguồn
    Priority:
    1. Editor headers (luôn có)
    2. Headers từ original testcase
    3. Default headers (Content-Type, etc.)
    """
    headers_list = []
    added_keys = set()

    # 1. Luôn thêm từ editor trước
    for k, v in editor_headers.items():
        if k and str(v).strip():
            headers_list.append({
                "key": k,
                "value": str(v),
                "type": "text"
            })
            added_keys.add(k.lower())

    # 2. Thêm từ original testcase nếu có
    if original_tc:
        original_request = {}
        if "request" in original_tc:
            original_request = original_tc["request"]
        elif "modified_request" in original_tc:
            original_request = original_tc["modified_request"]

        if "header" in original_request and isinstance(original_request["header"], list):
            for h in original_request["header"]:
                if isinstance(h, dict) and "key" in h:
                    key = h.get("key", "").lower()
                    if key and key not in added_keys:
                        headers_list.append({
                            "key": h.get("key", ""),
                            "value": str(h.get("value", "")),
                            "type": h.get("type", "text")
                        })
                        added_keys.add(key)

    # 3. Đảm bảo Content-Type nếu có body
    # (Logic kiểm tra body sẽ xử lý ở nơi gọi)

    return headers_list

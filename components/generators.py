# components/generators.py
import json
from turtle import st
import requests
from components.utils import flatten_json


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

    # 1. Xử lý body động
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

    # 2. Xử lý header động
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

    # 3. Lưu response vào collection variable (nếu yêu cầu)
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

    # === LƯU BIẾN COLLECTION (không ảnh hưởng assertion) ===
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
Bạn là chuyên gia QA API hàng đầu. Dựa vào request và response sau, sinh tối đa 40 testcase đa dạng nhất có thể.

REQUEST:
- Method: {request['method']}
- URL: {request['url']}
- Headers: {json.dumps(request['headers'], indent=2, ensure_ascii=False)}
- Body: {request['body_raw'] if request['body_raw'] else 'None'}

RESPONSE:
- Status: {response['status_code']}
- Body: {json.dumps(response['response_json'], indent=2, ensure_ascii=False)}

Yêu cầu:
- Mỗi testcase có request KHÁC NHAU
- Trả về CHỈ JSON list hợp lệ, KHÔNG thêm text.

Format:
[
  {{"name": "Tên ngắn", "description": "Mô tả", "type": "Positive/Negative/Edge", "expected_status": 200, "modified_request": {{"body": {{...}}, "headers": {{...}}}} hoặc null, "expected_body": {{...}} hoặc null}}
]
"""

    try:
        # Xử lý Gemini (dùng đúng link bạn cung cấp)
        if "gemini" in model.lower() or "deep-research" in model.lower():
            if "gemini-2.5-pro" in model:
                base_url = "https://generativelanguage.googleapis.com/v1"
            else:
                base_url = "https://generativelanguage.googleapis.com/v1beta"
            url = f"{base_url}/models/{model}:generateContent?key={api_key}"
            payload = {
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.8,
                    "maxOutputTokens": 4000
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

       # Xử lý JSON mạnh mẽ
        content = content.strip()
        if content.startswith("```json"):
            content = content[7:]
        if content.startswith("```"):
            content = content[3:]
        if content.endswith("```"):
            content = content[:-3]
        content = content.strip()

        # Nếu JSON bị cắt ngang (không có ] cuối), thử thêm ] và parse
        if content.count("{") > content.count("}"):
            content += "}]"  # Hoàn thiện nếu thiếu
        elif not content.endswith("]"):
            content += "]"

        import re
        json_match = re.search(r"\[[\s\S]*\]", content)
        json_str = json_match.group(0) if json_match else content

        try:
            testcases = json.loads(json_str)
            if len(testcases) == 0:
                print("AI trả về list rỗng")
                return []
            return testcases
        except json.JSONDecodeError as e:
            print(f"Lỗi parse JSON: {e}")
            print("Nội dung AI trả về:")
            print(content)
            # Fallback: thử parse từng object riêng lẻ
            objects = re.finditer(r"\{[^{}]*(\{[^{}]*\}[^{}]*)*\}", content)
            testcases = []
            for obj_match in objects:
                try:
                    obj_str = obj_match.group(0)
                    testcases.append(json.loads(obj_str))
                except:
                    continue
            return testcases if testcases else []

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
